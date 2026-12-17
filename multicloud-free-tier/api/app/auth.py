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

bp = Blueprint("auth", __name__)
# The domain part stops at the first inner dot, so matching stays linear on hostile input.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s][^@\s.]*\.[^@\s]+$")

_RATE_LIMIT_MAX = 10
_RATE_LIMIT_WINDOW = 60.0
_RATE_LIMIT_MAX_KEYS = 10_000
_LOGIN_ATTEMPTS: dict[tuple[str, str], list[float]] = defaultdict(list)
_RATE_LIMIT_LOCK = threading.Lock()


def _is_rate_limited(ip: str, email: str) -> bool:
    now = time.monotonic()
    cutoff = now - _RATE_LIMIT_WINDOW
    key = (ip, email)
    with _RATE_LIMIT_LOCK:
        # Periodically prune expired keys to prevent unbounded memory growth.
        if len(_LOGIN_ATTEMPTS) >= _RATE_LIMIT_MAX_KEYS:
            stale = [
                k for k, timestamps in _LOGIN_ATTEMPTS.items()
                if not timestamps or timestamps[-1] <= cutoff
            ]
            for k in stale:
                del _LOGIN_ATTEMPTS[k]
        recent = [ts for ts in _LOGIN_ATTEMPTS.get(key, ()) if ts > cutoff]
        if len(recent) >= _RATE_LIMIT_MAX:
            _LOGIN_ATTEMPTS[key] = recent
            return True
        recent.append(now)
        _LOGIN_ATTEMPTS[key] = recent
        return False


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

    if _is_rate_limited(client_ip, email):
        return render_template("login.html", error="too many login attempts, please try again later"), 429

    if not email or not raw_password:
        return render_template("login.html", error="email and password required"), 400
    if not EMAIL_RE.match(email):
        return render_template("login.html", error="invalid email format"), 400

    if want_register:
        if len(raw_password) < 8:
            return render_template("login.html", error="password must be at least 8 characters"), 400
        if len(password) > 72:  # bcrypt 5 raises ValueError past 72 bytes
            return render_template("login.html", error="password must be at most 72 bytes"), 400
        if db.query_one("SELECT 1 FROM users WHERE email = %(e)s", {"e": email}):
            return render_template("login.html", error="email already registered"), 400
        pw_hash = bcrypt.hashpw(password, bcrypt.gensalt()).decode()
        try:
            row = db.execute_returning(
                "INSERT INTO users (email, hashed_password) VALUES (%(e)s, %(p)s) RETURNING id",
                {"e": email, "p": pw_hash},
            )
        except psycopg2.IntegrityError:
            return render_template("login.html", error="email already registered"), 400
        session.clear()
        session["user_id"] = str(row["id"])
        return redirect(url_for("resources.dashboard"))

    user = db.query_one(
        "SELECT id, hashed_password FROM users WHERE email = %(e)s", {"e": email}
    )
    if not user or len(password) > 72 or not bcrypt.checkpw(password, user["hashed_password"].encode()):
        return render_template("login.html", error="invalid credentials"), 401
    session.clear()
    session["user_id"] = str(user["id"])
    return redirect(url_for("resources.dashboard"))


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
