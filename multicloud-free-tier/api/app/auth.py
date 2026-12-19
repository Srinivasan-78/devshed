"""Register / login / logout. Session cookie + bcrypt password hashing.
Replaces ``routers/auth.py``, which issued JWTs.
"""
import re
import threading
import time
from collections import defaultdict

import bcrypt
import psycopg2
from flask import Blueprint, redirect, render_template, request, session, url_for

from app import db
from app.deps import current_user

bp = Blueprint("auth", __name__)
# The domain part stops at the first inner dot, so matching stays linear on hostile input.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s][^@\s.]*\.[^@\s]+$")

# shortcut: counters live in this process's memory, so each gunicorn worker
# (WEB_CONCURRENCY) and each web replica counts separately and restarts reset
# them; move to a shared store (Postgres/Redis) before running several replicas.
_RATE_LIMIT_MAX = 10  # attempts per (client IP, email) per window
_RATE_LIMIT_MAX_PER_IP = 30  # attempts per client IP per window, any email
# Per email across all IPs: caps distributed guessing, set high so a stranger can't cheaply lock a user out.
_RATE_LIMIT_MAX_PER_EMAIL = 100
_RATE_LIMIT_WINDOW = 60.0
_RATE_LIMIT_MAX_KEYS = 10_000
_LOGIN_ATTEMPTS: dict[tuple[str, str], list[float]] = defaultdict(list)
_RATE_LIMIT_LOCK = threading.Lock()
# Checked when the email is unknown so a miss costs as much as a wrong password.
_DUMMY_HASH = bcrypt.hashpw(b"timing-equaliser", bcrypt.gensalt())


def _is_rate_limited(ip: str, email: str) -> bool:
    now = time.monotonic()
    cutoff = now - _RATE_LIMIT_WINDOW
    limits = {("ip", ip): _RATE_LIMIT_MAX_PER_IP}
    if email:  # only validated emails get keys, so junk input can't grow the table
        limits[("ip_email", f"{ip}|{email}")] = _RATE_LIMIT_MAX
        limits[("email", email)] = _RATE_LIMIT_MAX_PER_EMAIL
    with _RATE_LIMIT_LOCK:
        # Periodically prune expired keys to prevent unbounded memory growth.
        if len(_LOGIN_ATTEMPTS) >= _RATE_LIMIT_MAX_KEYS:
            stale = [
                k for k, timestamps in _LOGIN_ATTEMPTS.items()
                if not timestamps or timestamps[-1] <= cutoff
            ]
            for k in stale:
                del _LOGIN_ATTEMPTS[k]
        recent = {k: [ts for ts in _LOGIN_ATTEMPTS.get(k, ()) if ts > cutoff] for k in limits}
        limited = any(len(recent[k]) >= limit for k, limit in limits.items())
        for k, timestamps in recent.items():
            if not limited:
                timestamps.append(now)
            _LOGIN_ATTEMPTS[k] = timestamps
        return limited


def _start_session(user_row):
    session.clear()
    session.permanent = True  # expires after PERMANENT_SESSION_LIFETIME
    session["user_id"] = str(user_row["id"])
    session["session_version"] = user_row["session_version"]
    session["login_at"] = time.time()  # absolute expiry; the cookie timestamp resets on every change


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if session.get("user_id"):
            return redirect(url_for("resources.dashboard"))
        return render_template("login.html")

    email = (request.form.get("email") or "").strip().lower()
    raw_password = request.form.get("password") or ""
    password = raw_password.encode()
    want_register = request.form.get("action") == "register"
    client_ip = request.remote_addr or "unknown"

    valid_email = len(email) <= 254 and bool(EMAIL_RE.match(email))
    if _is_rate_limited(client_ip, email if valid_email else ""):
        return render_template("login.html", error="too many login attempts, please try again later"), 429

    if not email or not raw_password:
        return render_template("login.html", error="email and password required"), 400
    if not valid_email:
        return render_template("login.html", error="invalid email format"), 400

    if want_register:
        if len(raw_password) < 8:
            return render_template("login.html", error="password must be at least 8 characters"), 400
        if len(password) > 72:  # bcrypt 5 raises ValueError past 72 bytes
            return render_template("login.html", error="password must be at most 72 bytes"), 400
        # No existence pre-check and the same message on conflict, so registering
        # does not say whether an account exists beyond what success itself shows.
        pw_hash = bcrypt.hashpw(password, bcrypt.gensalt()).decode()
        try:
            row = db.execute_returning(
                "INSERT INTO users (email, hashed_password) VALUES (%(e)s, %(p)s) "
                "RETURNING id, session_version",
                {"e": email, "p": pw_hash},
            )
        except psycopg2.IntegrityError:
            return render_template(
                "login.html", error="could not register with these details; if you have an account, log in"
            ), 400
        _start_session(row)
        return redirect(url_for("resources.dashboard"))

    user = db.query_one(
        "SELECT id, hashed_password, session_version FROM users WHERE email = %(e)s", {"e": email}
    )
    hashed = user["hashed_password"].encode() if user else _DUMMY_HASH
    if len(password) > 72 or not bcrypt.checkpw(password, hashed) or not user:
        return render_template("login.html", error="invalid credentials"), 401
    _start_session(user)
    return redirect(url_for("resources.dashboard"))


@bp.post("/logout")
def logout():
    # Bumping the version kills every copy of this session cookie, not just ours.
    # Only a still-valid session may do it, so a revoked cookie can't keep logging the user out.
    user = current_user()
    if user:
        db.execute(
            "UPDATE users SET session_version = session_version + 1 WHERE id = %(id)s",
            {"id": str(user["id"])},
        )
    session.clear()
    return redirect(url_for("auth.login"))
