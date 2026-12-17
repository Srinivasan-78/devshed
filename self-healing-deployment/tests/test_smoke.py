"""Smoke and unit tests for self-healing-deployment."""
import importlib
import importlib.util
import io
import json
import pathlib
import sys
import urllib.error

import pytest
from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "healthcheck"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))

CLOSED = "http://127.0.0.1:9/"  # discard port, nothing listening


def test_modules_import():
    importlib.import_module("validate")
    importlib.import_module("log_event")


def test_check_once_reports_unreachable_host_as_not_ok():
    validate = importlib.import_module("validate")
    res = validate.check_once(CLOSED, 0.5)
    assert res["ok"] is False
    assert res["http_status"] is None
    assert "error" in res


def test_validate_gives_up_after_the_configured_retries():
    validate = importlib.import_module("validate")
    out = validate.validate(CLOSED, retries=3, delay=0, timeout=0.5, max_ms=1000)
    assert out["healthy"] is False
    assert len(out["attempts"]) == 3
    assert all(a["ok"] is False for a in out["attempts"])


def test_app_endpoints(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("self_healing_main", ROOT / "app" / "main.py")
    app_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app_mod)
    client = TestClient(app_mod.app)

    assert client.get("/version").status_code == 200
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "healthy"

    monkeypatch.setattr(app_mod, "FORCE_FAIL", True)
    failing = client.get("/health")
    assert failing.status_code == 500

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert root_resp.json()["service"] == "demo-service"


def test_app_startup_delay_parsing(monkeypatch):
    def load_with_delay(raw_value):
        if raw_value is None:
            monkeypatch.delenv("STARTUP_DELAY", raising=False)
        else:
            monkeypatch.setenv("STARTUP_DELAY", raw_value)
        monkeypatch.setattr("time.sleep", lambda _secs: None)
        spec = importlib.util.spec_from_file_location("self_healing_main_delay", ROOT / "app" / "main.py")
        app_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app_mod)
        return app_mod.STARTUP_DELAY

    assert load_with_delay("") == 0.0
    assert load_with_delay("not-a-number") == 0.0
    assert load_with_delay("-5") == 0.0
    assert load_with_delay("nan") == 0.0
    assert load_with_delay("0.25") == 0.25


def test_check_once_healthy_and_non_dict_and_http_error(monkeypatch):
    validate = importlib.import_module("validate")

    class FakeResp:
        def __init__(self, status, payload):
            self.status = status
            self._payload = payload

        def read(self):
            return json.dumps(self._payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(validate.urllib.request, "urlopen", lambda url, timeout: FakeResp(200, {"status": "healthy"}))
    ok_res = validate.check_once("http://localhost:8080/health", 1.0)
    assert ok_res["ok"] is True
    assert ok_res["http_status"] == 200

    monkeypatch.setattr(validate.urllib.request, "urlopen", lambda url, timeout: FakeResp(200, ["healthy"]))
    list_res = validate.check_once("http://localhost:8080/health", 1.0)
    assert list_res["ok"] is False

    closed = {"called": False}

    class TrackingHTTPError(urllib.error.HTTPError):
        def close(self):
            closed["called"] = True
            super().close()

    def raise_http_error(url, timeout):
        raise TrackingHTTPError(url, 503, "Service Unavailable", {}, io.BytesIO(b""))

    monkeypatch.setattr(validate.urllib.request, "urlopen", raise_http_error)
    err_res = validate.check_once("http://localhost:8080/health", 1.0)
    assert err_res["ok"] is False
    assert err_res["http_status"] == 503
    assert closed["called"] is True


def test_validate_backoff_and_latency_threshold(monkeypatch):
    validate = importlib.import_module("validate")
    sleeps = []
    monkeypatch.setattr(validate.time, "sleep", lambda s: sleeps.append(s))

    monkeypatch.setattr(
        validate,
        "check_once",
        lambda url, timeout: {"ok": True, "http_status": 200, "elapsed_ms": 2500.0, "body": {"status": "healthy"}},
    )
    out = validate.validate("http://localhost:8080/health", retries=3, delay=1.0, timeout=1.0, max_ms=500.0, backoff=2.0)
    assert out["healthy"] is False
    assert len(out["attempts"]) == 3
    assert "exceeded threshold" in out["attempts"][0]["error"]
    assert sleeps == [1.0, 2.0]


def test_validate_cli_bounds(monkeypatch):
    validate = importlib.import_module("validate")
    monkeypatch.setattr(sys, "argv", ["validate.py", "--url", "http://localhost:8080/health", "--retries", "0"])
    with pytest.raises(SystemExit) as exc:
        validate.main()
    assert exc.value.code == 2


def test_log_event_appends_json_array(tmp_path, monkeypatch):
    log_event = importlib.import_module("log_event")
    log_file = tmp_path / "deployments.json"
    monkeypatch.setattr(sys, "argv", ["log_event.py", "--status", "success", "--version", "v1", "--log-path", str(log_file)])
    log_event.main()
    monkeypatch.setattr(sys, "argv", ["log_event.py", "--status", "rollback", "--version", "v2", "--log-path", str(log_file), "--reason", "health_check_failed"])
    log_event.main()
    entries = json.loads(log_file.read_text(encoding="utf-8"))
    assert len(entries) == 2
    assert entries[0]["status"] == "success"
    assert entries[1]["status"] == "rollback"
    assert entries[1]["reason"] == "health_check_failed"


def test_log_event_backs_up_and_fails_on_corrupt_or_non_list_json(tmp_path, monkeypatch):
    log_event = importlib.import_module("log_event")

    corrupt_file = tmp_path / "corrupt.json"
    corrupt_file.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["log_event.py", "--status", "success", "--version", "v1", "--log-path", str(corrupt_file)])
    with pytest.raises(SystemExit) as exc:
        log_event.main()
    assert exc.value.code == 1
    assert corrupt_file.read_text(encoding="utf-8") == "{not valid json"
    assert list(tmp_path.glob("corrupt.json.corrupt.*"))

    non_list_file = tmp_path / "non_list.json"
    non_list_file.write_text('{"status": "success"}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["log_event.py", "--status", "success", "--version", "v1", "--log-path", str(non_list_file)])
    with pytest.raises(SystemExit) as exc2:
        log_event.main()
    assert exc2.value.code == 1
    assert list(tmp_path.glob("non_list.json.corrupt.*"))


def test_validate_rejects_nan_and_caps_initial_delay(monkeypatch):
    validate_mod = importlib.import_module("validate")
    with pytest.raises(ValueError):
        validate_mod.validate("http://127.0.0.1:8080/health", 1, float("nan"), 1.0, 100.0)

    slept = []
    monkeypatch.setattr(validate_mod, "check_once", lambda url, timeout: {"ok": False, "http_status": 500, "elapsed_ms": 1.0, "body": None})
    monkeypatch.setattr(validate_mod.time, "sleep", lambda s: slept.append(s))
    res = validate_mod.validate("http://127.0.0.1:8080/health", 2, 20.0, 1.0, 100.0, backoff=2.0, max_delay=5.0)
    assert res["healthy"] is False
    assert slept == [5.0]
