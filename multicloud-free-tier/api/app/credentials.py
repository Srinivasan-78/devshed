"""Store and list cloud credentials.

The payload is Fernet-encrypted before it touches the database; the plaintext is
only ever re-derived by the Ansible playbooks at provision/destroy time. Listing
returns the provider names only, never the blob. Replaces
``routers/credentials.py``.
"""
import json

from flask import Blueprint, abort, flash, redirect, request, url_for

from app import db
from app.crypto import encrypt
from app.deps import login_required
from app.free_tier import IMPLEMENTED_PROVIDERS, normalize_provider

bp = Blueprint("credentials", __name__)

REQUIRED_CREDENTIAL_KEYS = {
    "aws": {"aws_access_key_id", "aws_secret_access_key"},
    "gcp": {"project_id", "gcp_service_account_json"},
}
GCP_SA_REQUIRED_FIELDS = ("project_id", "private_key", "client_email", "token_uri")
# Google's token endpoints (older keys carry the accounts.google.com one); nosec B105 - URLs, not secrets.
GCP_TOKEN_URIS = ("https://oauth2.googleapis.com/token", "https://accounts.google.com/o/oauth2/token")  # nosec B105


@bp.post("/credentials")
@login_required
def store(user):
    raw_provider = request.form.get("provider") or ""
    provider = normalize_provider(raw_provider)
    if provider not in IMPLEMENTED_PROVIDERS:
        flash(f"provider '{raw_provider}' is not implemented for provisioning", "error")
        return redirect(url_for("resources.dashboard"))

    try:
        payload = json.loads(request.form.get("payload") or "")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        flash("credential payload must be a JSON object", "error")
        return redirect(url_for("resources.dashboard"))

    # Strings only: every value lands in an env var or tfvars, never a path or URL lookup.
    missing = [
        k for k in sorted(REQUIRED_CREDENTIAL_KEYS.get(provider, set()))
        if not isinstance(payload.get(k), str) or not payload[k].strip()
    ]
    if missing:
        flash(f"missing or non-string credential keys for {provider}: {', '.join(missing)}", "error")
        return redirect(url_for("resources.dashboard"))
    if provider == "gcp":
        try:
            sa_obj = json.loads(payload["gcp_service_account_json"])
        except ValueError:
            sa_obj = None
        if not isinstance(sa_obj, dict):
            flash("gcp_service_account_json must contain a valid JSON object", "error")
            return redirect(url_for("resources.dashboard"))
        # Only plain service-account keys: other ADC types (external_account,
        # impersonated_service_account, ...) can make the worker read local files
        # or call arbitrary URLs while it holds FERNET_KEY / DATABASE_URL.
        if (
            sa_obj.get("type") != "service_account"
            or any(not isinstance(sa_obj.get(k), str) or not sa_obj[k].strip() for k in GCP_SA_REQUIRED_FIELDS)
            or sa_obj["token_uri"] not in GCP_TOKEN_URIS
        ):
            flash(
                "gcp_service_account_json must be a service_account key with "
                f"{', '.join(GCP_SA_REQUIRED_FIELDS)} and a Google token_uri",
                "error",
            )
            return redirect(url_for("resources.dashboard"))

    filtered_payload = {k: payload[k] for k in REQUIRED_CREDENTIAL_KEYS[provider]}

    db.execute(
        """
        INSERT INTO cloud_credentials (user_id, provider, encrypted_payload)
        VALUES (%(uid)s, %(provider)s, %(enc)s)
        ON CONFLICT (user_id, provider)
        DO UPDATE SET encrypted_payload = EXCLUDED.encrypted_payload
        """,
        {"uid": user["id"], "provider": provider, "enc": encrypt(json.dumps(filtered_payload))},
    )
    flash(f"stored credentials for {provider}", "ok")
    return redirect(url_for("resources.dashboard"))


@bp.get("/credentials")
@login_required
def list_configured(user):
    rows = db.query_all(
        "SELECT provider, created_at FROM cloud_credentials "
        "WHERE user_id = %(uid)s ORDER BY provider",
        {"uid": user["id"]},
    )
    return {
        "credentials": [
            {"provider": r["provider"], "created_at": r["created_at"].isoformat()}
            for r in rows
        ]
    }


@bp.delete("/credentials/<provider>")
@bp.post("/credentials/<provider>/delete")  # HTML forms cannot send DELETE
@login_required
def delete(user, provider):
    provider = normalize_provider(provider)
    params = {"uid": user["id"], "p": provider}
    # Refuse while anything could still need these keys for terraform destroy,
    # otherwise the user is left with unmanaged (billable) cloud resources.
    deleted = db.execute(
        "DELETE FROM cloud_credentials WHERE user_id = %(uid)s AND provider = %(p)s "
        "AND NOT EXISTS (SELECT 1 FROM resources WHERE user_id = %(uid)s "
        "AND provider = %(p)s AND status <> 'destroyed')",
        params,
    )
    if deleted:
        flash(f"deleted credentials for {provider}", "ok")
    elif db.query_one(
        "SELECT 1 FROM cloud_credentials WHERE user_id = %(uid)s AND provider = %(p)s", params
    ):
        flash(f"destroy your {provider} resources before deleting its credentials", "error")
    else:
        abort(404)
    return redirect(url_for("resources.dashboard"))
