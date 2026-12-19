"""Flask application factory. Replaces the FastAPI app that lived in
``app/main.py``.

The app is server-rendered (Jinja2) — there is no separate frontend. Auth is a
signed session cookie (Flask's built-in ``session``), not a JWT, so there is no
token for a browser to hold and no cross-origin surface: the pages and the JSON
endpoints are one origin, which is why there is no CORS config here.
"""
import hmac
import os
import secrets
from datetime import timedelta

import psycopg2
from flask import Flask, abort, redirect, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from app import settings

# Templates load only same-origin CSS/JS; the quota bar uses an inline style attribute.
_CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _get_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def create_app():
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=settings.SECRET_KEY,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Fail closed: only an explicit false/0/no (local HTTP dev) drops the Secure flag.
        SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "true").strip().lower() not in {"0", "false", "no"},
        PERMANENT_SESSION_LIFETIME=timedelta(hours=float(os.getenv("SESSION_LIFETIME_HOURS", "12"))),
        # Absolute lifetime from login: don't slide the expiry forward on every request.
        SESSION_REFRESH_EACH_REQUEST=False,
        JSON_SORT_KEYS=False,
        MAX_CONTENT_LENGTH=256 * 1024,
    )
    app.jinja_env.globals["csrf_token"] = _get_csrf_token

    # Behind N reverse proxies, take client IP / scheme / host from their X-Forwarded-* headers.
    # 0 (default) trusts none, so a direct client cannot spoof remote_addr.
    proxy_hops = int(os.getenv("TRUST_PROXY_HOPS", "0"))
    if proxy_hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops, x_proto=proxy_hops, x_host=proxy_hops)

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("Content-Security-Policy", _CSP)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if app.config["SESSION_COOKIE_SECURE"]:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.before_request
    def _check_same_origin():
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("Origin")
            if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                abort(403, description="cross-origin state-changing request rejected")

    @app.before_request
    def _check_csrf():
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and app.config.get("CSRF_ENABLED", True):
            expected = session.get("_csrf_token") or ""
            submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
            if not expected or not hmac.compare_digest(expected, submitted):
                abort(403, description="invalid or missing CSRF token")

    from app import auth, credentials, db, resources

    app.register_blueprint(auth.bp)
    app.register_blueprint(credentials.bp)
    app.register_blueprint(resources.bp)

    @app.get("/health")
    def health():
        """Liveness: the process answers. Cheap; no DB, so a DB blip doesn't flap it."""
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        """Readiness: the process can reach Postgres."""
        try:
            db.query_one("SELECT 1")
        except psycopg2.Error:
            return {"status": "unavailable"}, 503
        return {"status": "ok"}

    @app.get("/")
    def index():
        target = "resources.dashboard" if session.get("user_id") else "auth.login"
        return redirect(url_for(target))

    return app
