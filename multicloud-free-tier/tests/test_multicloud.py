import json
import os
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import psycopg2.pool
import pytest

os.environ.setdefault("SECRET_KEY", "test-secret-key-for-unit-tests")
os.environ.setdefault("FERNET_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost:5432/test")

API_ROOT = Path(__file__).resolve().parents[1] / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

psycopg2.pool.ThreadedConnectionPool = lambda *a, **kw: object()


def _csrf_token(client):
    res = client.get("/login")
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', res.get_data(as_text=True))
    assert match, "csrf_token hidden input not found"
    return match.group(1)


def test_free_tier_allowlist():
    from app.free_tier import (
        IMPLEMENTED_PROVIDERS,
        SUPPORTED_PROVIDERS,
        normalize_provider,
        validate_request,
    )

    assert normalize_provider(" AWS ") == "aws"
    assert "aws" in IMPLEMENTED_PROVIDERS
    assert "gcp" in IMPLEMENTED_PROVIDERS
    assert "azure" in SUPPORTED_PROVIDERS
    assert "oracle" in SUPPORTED_PROVIDERS

    spec = validate_request("aws", "compute")
    assert spec["instance_type"] == "t3.micro"
    assert spec["region"] == "us-east-1"

    gcp_spec = validate_request("GCP", "compute")
    assert gcp_spec["machine_type"] == "e2-micro"

    for unimplemented in ("azure", "oracle"):
        with pytest.raises(ValueError, match="no terraform module yet"):
            validate_request(unimplemented, "compute")

    with pytest.raises(ValueError, match="not supported"):
        validate_request("digitalocean", "compute")

    with pytest.raises(ValueError, match="not on free-tier allowlist"):
        validate_request("aws", "gpu")


def test_app_health_and_login_validation():
    from app import create_app

    app = create_app()
    client = app.test_client()

    res = client.get("/health")
    assert res.status_code == 200
    assert res.get_json() == {"status": "ok"}

    token = _csrf_token(client)

    bad_email = client.post(
        "/login",
        data={"csrf_token": token, "email": "not-an-email", "password": "password123"},
    )
    assert bad_email.status_code == 400

    short_pw = client.post(
        "/login",
        data={
            "csrf_token": token,
            "email": "user@example.com",
            "password": "short",
            "action": "register",
        },
    )
    assert short_pw.status_code == 400


def test_email_check_is_correct_and_linear():
    from app.auth import EMAIL_RE

    for good in ("user@example.com", "a.b+c@mail.example.co.uk"):
        assert EMAIL_RE.match(good)
    for bad in ("no-at.com", "user@nodot", "user@example.", "user@.com", "a@b@c.com", "a b@c.com"):
        assert not EMAIL_RE.match(bad)

    start = time.perf_counter()
    assert not EMAIL_RE.match("a@" + "!." * 20_000 + "@")
    assert time.perf_counter() - start < 1


def test_csrf_and_same_origin():
    from app import create_app

    app = create_app()
    client = app.test_client()

    # Missing CSRF token -> 403
    no_csrf = client.post("/login", data={"email": "user@example.com", "password": "password123"})
    assert no_csrf.status_code == 403

    # Wrong CSRF token -> 403
    _csrf_token(client)
    bad_csrf = client.post(
        "/login",
        data={"csrf_token": "wrong-token", "email": "user@example.com", "password": "password123"},
    )
    assert bad_csrf.status_code == 403

    # Cross-origin Origin header -> 403
    token = _csrf_token(client)
    cross_origin = client.post(
        "/login",
        headers={"Origin": "https://evil.example.com"},
        data={"csrf_token": token, "email": "user@example.com", "password": "password123"},
    )
    assert cross_origin.status_code == 403


def test_auth_register_login_logout_and_rate_limit(monkeypatch):
    import bcrypt
    from app import auth, create_app, db

    auth._LOGIN_ATTEMPTS.clear()
    app = create_app()
    client = app.test_client()
    token = _csrf_token(client)

    pw_hash = bcrypt.hashpw(b"correcthorse", bcrypt.gensalt()).decode()
    monkeypatch.setattr(db, "query_one", lambda sql, params=None: None)
    monkeypatch.setattr(
        db,
        "execute_returning",
        lambda sql, params=None: {"id": "11111111-1111-1111-1111-111111111111"},
    )

    reg = client.post(
        "/login",
        data={
            "csrf_token": token,
            "email": "new@example.com",
            "password": "correcthorse",
            "action": "register",
        },
    )
    assert reg.status_code == 302
    assert "/dashboard" in reg.headers["Location"]

    # Logout clears session (session.clear() on register rotated the CSRF token)
    with client.session_transaction() as sess:
        sess["_csrf_token"] = token
    out = client.post("/logout", data={"csrf_token": token})
    assert out.status_code == 302
    assert "/login" in out.headers["Location"]

    # Login with valid credentials
    token = _csrf_token(client)
    monkeypatch.setattr(
        db,
        "query_one",
        lambda sql, params=None: {"id": "11111111-1111-1111-1111-111111111111", "hashed_password": pw_hash},
    )
    ok = client.post(
        "/login",
        data={"csrf_token": token, "email": "new@example.com", "password": "correcthorse"},
    )
    assert ok.status_code == 302

    # Rate limit after _RATE_LIMIT_MAX attempts
    with client.session_transaction() as sess:
        sess["_csrf_token"] = token
    client.post("/logout", data={"csrf_token": token})
    token = _csrf_token(client)
    monkeypatch.setattr(db, "query_one", lambda sql, params=None: None)
    for _ in range(auth._RATE_LIMIT_MAX):
        client.post(
            "/login",
            data={"csrf_token": token, "email": "brute@example.com", "password": "wrongpassword"},
        )
    limited = client.post(
        "/login",
        data={"csrf_token": token, "email": "brute@example.com", "password": "wrongpassword"},
    )
    assert limited.status_code == 429


def test_deps_login_required(monkeypatch):
    from app import create_app, db

    app = create_app()
    client = app.test_client()

    # Unauthenticated -> redirect to /login
    res = client.get("/dashboard")
    assert res.status_code == 302
    assert "/login" in res.headers["Location"]

    # Authenticated -> 200
    monkeypatch.setattr(
        db,
        "query_one",
        lambda sql, params=None: {"id": "11111111-1111-1111-1111-111111111111", "email": "u@example.com"},
    )
    monkeypatch.setattr(db, "query_all", lambda sql, params=None: [])
    with client.session_transaction() as sess:
        sess["user_id"] = "11111111-1111-1111-1111-111111111111"
    dash = client.get("/dashboard")
    assert dash.status_code == 200


def test_credentials_validation_and_filtering(monkeypatch):
    from app import create_app, db
    from app.crypto import decrypt

    app = create_app()
    client = app.test_client()
    token = _csrf_token(client)

    monkeypatch.setattr(
        db,
        "query_one",
        lambda sql, params=None: {"id": "11111111-1111-1111-1111-111111111111", "email": "u@example.com"},
    )
    with client.session_transaction() as sess:
        sess["user_id"] = "11111111-1111-1111-1111-111111111111"
        sess["_csrf_token"] = token

    captured = {}

    def fake_execute(sql, params=None):
        captured["params"] = params
        return 1

    monkeypatch.setattr(db, "execute", fake_execute)

    # Extra keys should be stripped before encryption
    res = client.post(
        "/credentials",
        data={
            "csrf_token": token,
            "provider": "aws",
            "payload": json.dumps({
                "aws_access_key_id": "test-access-key-id",
                "aws_secret_access_key": "secret",
                "extra_unwanted": "drop-me",
            }),
        },
    )
    assert res.status_code == 302
    decrypted = json.loads(decrypt(captured["params"]["enc"]))
    assert set(decrypted.keys()) == {"aws_access_key_id", "aws_secret_access_key"}

    # GCP invalid gcp_service_account_json (not valid JSON object)
    captured.clear()
    bad_gcp = client.post(
        "/credentials",
        data={
            "csrf_token": token,
            "provider": "gcp",
            "payload": json.dumps({"project_id": "my-proj", "gcp_service_account_json": "not-json"}),
        },
    )
    assert bad_gcp.status_code == 302
    assert "params" not in captured

    # List configured credentials
    monkeypatch.setattr(
        db,
        "query_all",
        lambda sql, params=None: [{"provider": "aws", "created_at": datetime(2026, 1, 1, tzinfo=UTC)}],
    )
    listed = client.get("/credentials")
    assert listed.status_code == 200
    assert listed.get_json()["credentials"][0]["provider"] == "aws"


def test_resources_create_and_destroy(monkeypatch):
    from app import create_app, db

    app = create_app()
    client = app.test_client()
    token = _csrf_token(client)

    with client.session_transaction() as sess:
        sess["user_id"] = "11111111-1111-1111-1111-111111111111"
        sess["_csrf_token"] = token

    # Missing credentials blocks provisioning
    def query_one_no_creds(sql, params=None):
        if "FROM users" in sql:
            return {"id": "11111111-1111-1111-1111-111111111111", "email": "u@example.com"}
        return None

    monkeypatch.setattr(db, "query_one", query_one_no_creds)
    called = []
    monkeypatch.setattr(db, "execute", lambda sql, params=None: called.append(params) or 1)

    no_creds = client.post(
        "/resources",
        data={"csrf_token": token, "provider": "aws", "resource_type": " COMPUTE "},
    )
    assert no_creds.status_code == 302
    assert called == []

    # With credentials -> normalizes resource_type and sets per-resource workspace
    def query_one_with_creds(sql, params=None):
        if "FROM users" in sql:
            return {"id": "11111111-1111-1111-1111-111111111111", "email": "u@example.com"}
        return {"1": 1}

    monkeypatch.setattr(db, "query_one", query_one_with_creds)
    ok = client.post(
        "/resources",
        data={"csrf_token": token, "provider": "aws", "resource_type": " COMPUTE "},
    )
    assert ok.status_code == 302
    assert len(called) == 1
    assert called[0]["rt"] == "compute"
    assert called[0]["ws"] == f"11111111-1111-1111-1111-111111111111/aws/{called[0]['id']}"

    # Catalog endpoints
    cat = client.get("/resources/catalog")
    assert cat.status_code == 200
    assert cat.get_json()["aws"]["implemented"] is True
    assert cat.get_json()["azure"]["implemented"] is False

    est = client.get("/resources/catalog/estimate")
    assert est.status_code == 200
    assert len(est.get_json()["estimates"]) >= 2


def test_crypto_and_pricing():
    from app.crypto import decrypt, encrypt
    from app.pricing import estimate

    secret = "super-secret-payload"
    token = encrypt(secret)
    assert token != secret
    assert decrypt(token) == secret

    aws_est = estimate("aws", "compute")
    assert aws_est["hourly_usd"] == 0.0104
    assert aws_est["monthly_usd_if_paid"] == round(0.0104 * 730, 2)

    unknown_est = estimate("unknown", "compute")
    assert unknown_est["hourly_usd"] == 0.0
    assert unknown_est["monthly_usd_if_paid"] == 0.0


def test_pricing_carbon_and_egress_metadata():
    from app.pricing import (
        EGRESS_FREE_GB,
        EGRESS_RATE_PER_GB,
        REGION_CARBON_GCO2_KWH,
        clear_cache,
        estimate,
    )

    clear_cache()
    aws_est = estimate("aws", "compute")
    assert aws_est["carbon_gco2_kwh"] == REGION_CARBON_GCO2_KWH["us-east-1"]
    assert aws_est["free_egress_gb"] == EGRESS_FREE_GB["aws"] == 100
    assert aws_est["egress_rate_per_gb"] == EGRESS_RATE_PER_GB["aws"]

    gcp_est = estimate("gcp", "compute")
    assert gcp_est["carbon_gco2_kwh"] == REGION_CARBON_GCO2_KWH["us-west1"]
    assert gcp_est["free_egress_gb"] == EGRESS_FREE_GB["gcp"] == 1

    eu_est = estimate("aws", "compute", region="eu-north-1")
    assert eu_est["carbon_gco2_kwh"] == REGION_CARBON_GCO2_KWH["eu-north-1"]

    unknown_est = estimate("unknown", "compute")
    assert unknown_est["carbon_gco2_kwh"] is None
    assert unknown_est["free_egress_gb"] == 0
    clear_cache()


def test_bin_db_cli(monkeypatch, tmp_path):
    bin_db = pytest.importorskip("bin.db")

    # Arg validation
    with pytest.raises(SystemExit):
        bin_db.main([])
    with pytest.raises(SystemExit):
        bin_db.main(["get-job"])
    with pytest.raises(SystemExit):
        bin_db.main(["set-status", "id-only"])
    with pytest.raises(SystemExit):
        bin_db.main(["set-active", "id-only", "file.json"])

    fake_cur = MagicMock()
    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur
    monkeypatch.setattr(bin_db, "_connect", lambda: fake_conn)

    bin_db.set_status("res-1", "error", "something", "broke")
    sql, params = fake_cur.execute.call_args[0]
    assert "claimed_at = NULL" in sql
    assert params == ("error", "something broke", "res-1")

    out_file = tmp_path / "out.json"
    out_file.write_text('{"public_ip": {"value": "1.2.3.4"}}', encoding="utf-8")
    bin_db.set_active("res-1", str(out_file), "24")
    sql, params = fake_cur.execute.call_args[0]
    assert "claimed_at = NULL" in sql
    assert params[1] == "24"
    assert params[2] == "res-1"


def test_ttl_hours_validation_and_expires_at(monkeypatch):
    from app import create_app, db
    from app.resources import MAX_TTL_HOURS, compute_expires_at, parse_ttl_hours

    assert parse_ttl_hours(None) == 0
    assert parse_ttl_hours("") == 0
    assert parse_ttl_hours("0") == 0
    assert parse_ttl_hours("24") == 24
    assert parse_ttl_hours("72") == 72
    assert parse_ttl_hours("500") == MAX_TTL_HOURS

    for bad in ("-1", "abc", "12.5"):
        with pytest.raises(ValueError):
            parse_ttl_hours(bad)

    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert compute_expires_at(0, now=now) is None
    assert compute_expires_at(24, now=now) == now + timedelta(hours=24)
    assert compute_expires_at(168, now=now) == now + timedelta(hours=168)

    app = create_app()
    client = app.test_client()
    token = _csrf_token(client)
    with client.session_transaction() as sess:
        sess["user_id"] = "11111111-1111-1111-1111-111111111111"
        sess["_csrf_token"] = token

    monkeypatch.setattr(
        db,
        "query_one",
        lambda sql, params=None: (
            {"id": "11111111-1111-1111-1111-111111111111", "email": "u@example.com"}
            if "FROM users" in sql
            else {"1": 1}
        ),
    )
    called = []
    monkeypatch.setattr(db, "execute", lambda sql, params=None: called.append(params) or 1)

    # Valid TTL (clamped at 168h)
    res_clamped = client.post(
        "/resources",
        data={"csrf_token": token, "provider": "aws", "resource_type": "compute", "ttl_hours": "999"},
    )
    assert res_clamped.status_code == 302
    assert len(called) == 1
    assert called[0]["expires_at"] is not None
    delta = called[0]["expires_at"] - datetime.now(UTC)
    assert timedelta(hours=167, minutes=59) <= delta <= timedelta(hours=168, minutes=1)

    # Zero TTL -> no expiry
    called.clear()
    res_never = client.post(
        "/resources",
        data={"csrf_token": token, "provider": "aws", "resource_type": "compute", "ttl_hours": "0"},
    )
    assert res_never.status_code == 302
    assert len(called) == 1
    assert called[0]["expires_at"] is None

    # Invalid TTL -> rejected without DB insert
    called.clear()
    res_bad = client.post(
        "/resources",
        data={"csrf_token": token, "provider": "aws", "resource_type": "compute", "ttl_hours": "-5"},
    )
    assert res_bad.status_code == 302
    assert called == []


def test_destroy_all_resources_and_fragment_ui(monkeypatch):
    from app import create_app, db

    app = create_app()
    client = app.test_client()

    # Missing CSRF token is rejected with 403; unauthenticated with CSRF redirects to login
    no_csrf = client.post("/resources/destroy-all")
    assert no_csrf.status_code == 403

    token = _csrf_token(client)
    unauth = client.post("/resources/destroy-all", data={"csrf_token": token})
    assert unauth.status_code == 302
    with client.session_transaction() as sess:
        sess["user_id"] = "11111111-1111-1111-1111-111111111111"
        sess["_csrf_token"] = token

    monkeypatch.setattr(
        db,
        "query_one",
        lambda sql, params=None: {"id": "11111111-1111-1111-1111-111111111111", "email": "u@example.com"},
    )

    executed = []

    def fake_execute(sql, params=None):
        executed.append((sql, params))
        return 2

    monkeypatch.setattr(db, "execute", fake_execute)

    res = client.post("/resources/destroy-all", data={"csrf_token": token})
    assert res.status_code == 302
    assert len(executed) == 1
    sql, params = executed[0]
    assert "UPDATE resources" in sql
    assert "status = 'destroying'" in sql
    assert "status = 'active'" in sql
    assert params == {"uid": "11111111-1111-1111-1111-111111111111"}

    # Zero active resources still succeeds cleanly
    monkeypatch.setattr(db, "execute", lambda sql, params=None: 0)
    res_empty = client.post("/resources/destroy-all", data={"csrf_token": token})
    assert res_empty.status_code == 302

    # Fragment renders quota gauge, Destroy All Active, and SSH Quick-Connect Copy buttons
    monkeypatch.setattr(
        db,
        "query_all",
        lambda sql, params=None: [
            {
                "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "provider": "aws",
                "resource_type": "compute",
                "status": "active",
                "spec": {},
                "outputs": {"public_ip": {"value": "198.51.100.10"}},
                "error_message": None,
                "auto_destroy_at": None,
                "expires_at": None,
                "created_at": datetime(2026, 1, 1, tzinfo=UTC),
            },
            {
                "id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                "provider": "gcp",
                "resource_type": "compute",
                "status": "active",
                "spec": {},
                "outputs": {"public_ip": {"value": "203.0.113.20"}},
                "error_message": None,
                "auto_destroy_at": None,
                "expires_at": None,
                "created_at": datetime(2026, 1, 1, tzinfo=UTC),
            },
        ],
    )
    frag = client.get("/resources/fragment")
    assert frag.status_code == 200
    body = frag.get_data(as_text=True)
    assert "2 / 3 active" in body
    assert "Destroy All Active" in body
    assert 'data-ssh-cmd="ssh ec2-user@198.51.100.10"' in body
    assert 'data-ssh-cmd="ssh 203.0.113.20"' in body


def test_pricing_ttl_cache(monkeypatch):
    from app import pricing

    pricing.clear_cache()
    now = [100.0]
    monkeypatch.setattr(pricing.time, "monotonic", lambda: now[0])

    calls = [0]

    def loader():
        calls[0] += 1
        return {"count": calls[0]}

    first = pricing.get_or_set("test-key", loader, ttl_seconds=60.0)
    first["count"] = 999  # mutating returned dict must not corrupt cache
    second = pricing.get_or_set("test-key", loader, ttl_seconds=60.0)
    assert second == {"count": 1}
    assert calls[0] == 1

    # Advance past TTL -> recomputes
    now[0] = 161.0
    third = pricing.get_or_set("test-key", loader, ttl_seconds=60.0)
    assert third == {"count": 2}
    assert calls[0] == 2

    # estimate() uses cache and returns fresh copies
    compute_calls = [0]
    orig_compute = pricing._compute_estimate

    def tracked_compute(provider, resource_type):
        compute_calls[0] += 1
        return orig_compute(provider, resource_type)

    monkeypatch.setattr(pricing, "_compute_estimate", tracked_compute)
    pricing.clear_cache()
    est1 = pricing.estimate("aws", "compute")
    est2 = pricing.estimate("aws", "compute")
    assert est1 == est2
    assert compute_calls[0] == 1
    pricing.clear_cache()


def test_auth_rate_limit_evicts_stale_keys(monkeypatch):
    from app import auth

    monkeypatch.setattr(auth, "_RATE_LIMIT_MAX_KEYS", 3)
    auth._LOGIN_ATTEMPTS.clear()

    now = [100.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])

    assert auth._is_rate_limited("1.1.1.1", "a@example.com") is False
    assert auth._is_rate_limited("1.1.1.2", "b@example.com") is False
    assert auth._is_rate_limited("1.1.1.3", "c@example.com") is False

    now[0] = 200.0  # past 60s window
    assert auth._is_rate_limited("1.1.1.4", "d@example.com") is False
    assert list(auth._LOGIN_ATTEMPTS.keys()) == [("1.1.1.4", "d@example.com")]
    auth._LOGIN_ATTEMPTS.clear()


def test_bin_db_set_active_rejects_non_finite_hours(tmp_path):
    from bin import db as bin_db

    outputs_file = tmp_path / "outputs.json"
    outputs_file.write_text("{}", encoding="utf-8")

    for bad_hours in ("nan", "inf", "-inf", "0", "-5", "abc"):
        with pytest.raises(ValueError, match="hours must be"):
            bin_db.set_active("res-1", str(outputs_file), bad_hours)


def test_app_db_closes_broken_connection_on_operational_error(monkeypatch):
    import psycopg2
    from app import db as app_db

    putconn_calls = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, *_a, **_kw):
            raise psycopg2.OperationalError("connection reset by peer")

    class FakeConn:
        closed = 0

        def cursor(self, **_kw):
            return FakeCursor()

        def rollback(self):
            pass

    class FakePool:
        def getconn(self):
            return FakeConn()

        def putconn(self, conn, close=False):
            putconn_calls.append((conn, close))

    monkeypatch.setattr(app_db, "_POOL", FakePool())
    with pytest.raises(psycopg2.OperationalError):
        app_db.query_one("SELECT 1")

    assert len(putconn_calls) == 1
    assert putconn_calls[0][1] is True


@pytest.mark.parametrize("exc_name", ["QueryCanceled", "SerializationFailure", "DeadlockDetected"])
def test_app_db_keeps_healthy_connection_on_cancel_or_rollback_error(monkeypatch, exc_name):
    import psycopg2
    import psycopg2.errors
    from app import db as app_db

    exc_cls = getattr(psycopg2.errors, exc_name)
    putconn_calls = []
    rollbacks = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, *_a, **_kw):
            raise exc_cls("canceling statement")

    class FakeConn:
        closed = 0

        def cursor(self, **_kw):
            return FakeCursor()

        def rollback(self):
            rollbacks.append(True)

    class FakePool:
        def getconn(self):
            return FakeConn()

        def putconn(self, conn, close=False):
            putconn_calls.append((conn, close))

    monkeypatch.setattr(app_db, "_POOL", FakePool())
    with pytest.raises(exc_cls):
        app_db.query_one("SELECT 1")

    assert rollbacks == [True]
    assert putconn_calls[0][1] is False
