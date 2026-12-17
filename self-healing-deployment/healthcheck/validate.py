#!/usr/bin/env python3
"""
Fail-fast validation framework: HTTP 200 checks, response-time thresholds,
and retry/backoff before declaring a deployment unhealthy — the same shape
as an Apache/NLB convergence check, generalized to any HTTP service.

Exit code 0 = healthy, 1 = unhealthy (caller uses this to trigger rollback).
"""
import argparse
import contextvars
import http.client
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_STDLIB_URLOPEN = urllib.request.urlopen
_CONN_POOL: contextvars.ContextVar[dict[tuple[str, str], http.client.HTTPConnection] | None] = (
    contextvars.ContextVar("validate_conn_pool", default=None)
)


def _close_pool(pool: dict[tuple[str, str], http.client.HTTPConnection]) -> None:
    for conn in pool.values():
        try:
            conn.close()
        except OSError:
            pass
    pool.clear()


def _get_connection(
    pool: dict[tuple[str, str], http.client.HTTPConnection] | None,
    scheme: str,
    netloc: str,
    timeout: float,
) -> http.client.HTTPConnection:
    key = (scheme, netloc)
    if pool is not None and key in pool:
        conn = pool[key]
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        return conn

    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = cls(netloc, timeout=timeout)
    if pool is not None:
        pool[key] = conn
    return conn


def _drop_connection(
    pool: dict[tuple[str, str], http.client.HTTPConnection] | None,
    scheme: str,
    netloc: str,
    conn: http.client.HTTPConnection,
) -> None:
    if pool is not None:
        pool.pop((scheme, netloc), None)
    try:
        conn.close()
    except OSError:
        pass


def _check_with_keepalive(url: str, timeout: float) -> dict:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    pool = _CONN_POOL.get()
    headers = {"Connection": "keep-alive", "Accept": "application/json"}

    for attempt in range(2):
        reused = pool is not None and (scheme, netloc) in pool
        conn = _get_connection(pool, scheme, netloc, timeout)
        start = time.monotonic()
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            elapsed_ms = round((time.monotonic() - start) * 1000, 1)
            status = resp.status
            conn_hdr = (resp.getheader("Connection") or "").lower()
            if conn_hdr == "close" or pool is None:
                _drop_connection(pool, scheme, netloc, conn)

            if status >= 400:
                return {
                    "ok": False,
                    "http_status": status,
                    "elapsed_ms": None,
                    "body": None,
                    "error": f"HTTP Error {status}: {resp.reason}",
                }

            body = json.loads(raw.decode("utf-8"))
            is_healthy = isinstance(body, dict) and body.get("status") == "healthy"
            return {
                "ok": status == 200 and is_healthy,
                "http_status": status,
                "elapsed_ms": elapsed_ms,
                "body": body,
            }
        except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError) as e:
            _drop_connection(pool, scheme, netloc, conn)
            if reused and attempt == 0:
                # Stale keep-alive socket; reconnect once transparently.
                continue
            return {"ok": False, "http_status": None, "elapsed_ms": None, "body": None, "error": str(e)}
        except (http.client.HTTPException, json.JSONDecodeError, OSError, TimeoutError, ValueError) as e:
            _drop_connection(pool, scheme, netloc, conn)
            return {"ok": False, "http_status": None, "elapsed_ms": None, "body": None, "error": str(e)}

    return {"ok": False, "http_status": None, "elapsed_ms": None, "body": None, "error": "connection failed"}


def check_once(url: str, timeout: float) -> dict:
    parsed = urllib.parse.urlsplit(url)
    if urllib.request.urlopen is _STDLIB_URLOPEN and parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return _check_with_keepalive(url, timeout)

    start = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            elapsed_ms = round((time.monotonic() - start) * 1000, 1)
            body = json.loads(resp.read().decode("utf-8"))
            is_healthy = isinstance(body, dict) and body.get("status") == "healthy"
            return {
                "ok": resp.status == 200 and is_healthy,
                "http_status": resp.status,
                "elapsed_ms": elapsed_ms,
                "body": body,
            }
    except urllib.error.HTTPError as e:
        code = e.code
        err_msg = str(e)
        e.close()
        return {"ok": False, "http_status": code, "elapsed_ms": None, "body": None, "error": err_msg}
    except (urllib.error.URLError, json.JSONDecodeError, OSError, TimeoutError, ValueError) as e:
        return {"ok": False, "http_status": None, "elapsed_ms": None, "body": None, "error": str(e)}


def validate(
    url: str,
    retries: int,
    delay: float,
    timeout: float,
    max_ms: float,
    backoff: float = 1.0,
    max_delay: float = 10.0,
) -> dict:
    if retries < 1:
        raise ValueError("retries must be >= 1")
    if not math.isfinite(delay) or delay < 0:
        raise ValueError("delay must be a finite number >= 0")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite number > 0")
    if not math.isfinite(max_ms) or max_ms <= 0:
        raise ValueError("max_ms must be a finite number > 0")
    if not math.isfinite(backoff) or backoff < 1.0:
        raise ValueError("backoff must be a finite number >= 1.0")
    if not math.isfinite(max_delay) or max_delay < 0:
        raise ValueError("max_delay must be a finite number >= 0")

    attempts = []
    wait = min(delay, max_delay)
    pool: dict[tuple[str, str], http.client.HTTPConnection] = {}
    token = _CONN_POOL.set(pool)
    try:
        for attempt in range(1, retries + 1):
            result = check_once(url, timeout)
            result["attempt"] = attempt
            attempts.append(result)

            if result["ok"] and result["elapsed_ms"] is not None and result["elapsed_ms"] > max_ms:
                result["ok"] = False
                result["error"] = f"response time {result['elapsed_ms']}ms exceeded threshold {max_ms}ms"

            if result["ok"]:
                return {"healthy": True, "attempts": attempts}

            if attempt < retries:
                result["retry_in_seconds"] = round(wait, 2)
                time.sleep(wait)
                wait = min(wait * backoff, max_delay)

        return {"healthy": False, "attempts": attempts}
    finally:
        _close_pool(pool)
        _CONN_POOL.reset(token)


def main():
    parser = argparse.ArgumentParser(description="Deployment health validation gate")
    parser.add_argument("--url", required=True)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--max-response-ms", type=float, default=1500.0)
    parser.add_argument(
        "--backoff",
        type=float,
        default=1.0,
        help="multiplier applied to --delay after each failed attempt (1.0 = fixed delay)",
    )
    parser.add_argument("--max-delay", type=float, default=10.0, help="cap on the backoff delay")
    args = parser.parse_args()

    if args.retries < 1:
        parser.error("--retries must be >= 1")
    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay must be a finite number >= 0")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a finite number > 0")
    if not math.isfinite(args.max_response_ms) or args.max_response_ms <= 0:
        parser.error("--max-response-ms must be a finite number > 0")
    if not math.isfinite(args.backoff) or args.backoff < 1.0:
        parser.error("--backoff must be a finite number >= 1.0")
    if not math.isfinite(args.max_delay) or args.max_delay < 0:
        parser.error("--max-delay must be a finite number >= 0")

    result = validate(
        args.url,
        args.retries,
        args.delay,
        args.timeout,
        args.max_response_ms,
        backoff=args.backoff,
        max_delay=args.max_delay,
    )
    print(json.dumps(result, indent=2))

    sys.exit(0 if result["healthy"] else 1)


if __name__ == "__main__":
    main()
