import os
import sys
import time
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "test-secret-key-for-unit-tests")
os.environ.setdefault("FERNET_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost:5432/test")

API_ROOT = Path(__file__).resolve().parents[1] / "api"
sys.path.insert(0, str(API_ROOT))

from app import create_app  # noqa: E402
from app.free_tier import (  # noqa: E402
    IMPLEMENTED_PROVIDERS,
    SUPPORTED_PROVIDERS,
    normalize_provider,
    validate_request,
)


def test_free_tier_allowlist():
    assert normalize_provider(" AWS ") == "aws"
    assert "aws" in IMPLEMENTED_PROVIDERS
    assert "gcp" in IMPLEMENTED_PROVIDERS
    assert "azure" in SUPPORTED_PROVIDERS
    assert "oracle" in SUPPORTED_PROVIDERS

    spec = validate_request("aws", "compute")
    assert spec["instance_type"] == "t3.micro"
    assert spec["region"] == "us-east-1"


def test_app_health_and_login_validation(monkeypatch):
    import psycopg2.pool

    monkeypatch.setattr(psycopg2.pool, "ThreadedConnectionPool", lambda *a, **kw: object())
    app = create_app()
    client = app.test_client()

    res = client.get("/health")
    assert res.status_code == 200
    assert res.get_json() == {"status": "ok"}

    bad_email = client.post("/login", data={"email": "not-an-email", "password": "password123"})
    assert bad_email.status_code == 400

    short_pw = client.post(
        "/login",
        data={"email": "user@example.com", "password": "short", "action": "register"},
    )
    assert short_pw.status_code == 400


def test_email_check_is_correct_and_linear(monkeypatch):
    import psycopg2.pool

    monkeypatch.setattr(psycopg2.pool, "ThreadedConnectionPool", lambda *a, **kw: object())
    from app.auth import EMAIL_RE

    for good in ("user@example.com", "a.b+c@mail.example.co.uk"):
        assert EMAIL_RE.match(good)
    for bad in ("no-at.com", "user@nodot", "user@example.", "user@.com", "a@b@c.com", "a b@c.com"):
        assert not EMAIL_RE.match(bad)

    start = time.perf_counter()
    assert not EMAIL_RE.match("a@" + "!." * 20_000 + "@")  # ~4 s with the old backtracking pattern
    assert time.perf_counter() - start < 1
