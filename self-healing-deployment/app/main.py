import math
import os
import time

from fastapi import FastAPI, Response

app = FastAPI(title="demo-service")


def _parse_startup_delay() -> float:
    raw = (os.environ.get("STARTUP_DELAY") or "0").strip()
    try:
        delay = float(raw)
    except ValueError:
        return 0.0
    if not math.isfinite(delay) or delay < 0:
        return 0.0
    return delay


VERSION = os.environ.get("APP_VERSION", "unknown")
FORCE_FAIL = os.environ.get("FORCE_FAIL", "false").lower() == "true"
STARTUP_DELAY = _parse_startup_delay()

# Simulated slow start, before the uptime clock starts, so uptime_seconds
# reports time since the service was actually ready to serve.
if STARTUP_DELAY > 0:
    time.sleep(STARTUP_DELAY)

_started_at = time.time()


@app.get("/")
def root():
    return {"service": "demo-service", "version": VERSION}


@app.get("/health")
def health(response: Response):
    """Mirrors the Apache/service validation pattern: HTTP 200 + service-state check."""
    if FORCE_FAIL:
        response.status_code = 500
        return {"status": "unhealthy", "reason": "forced failure (chaos injection)", "version": VERSION}
    uptime = time.time() - _started_at
    return {"status": "healthy", "version": VERSION, "uptime_seconds": round(uptime, 2)}


@app.get("/version")
def version():
    return {"version": VERSION}
