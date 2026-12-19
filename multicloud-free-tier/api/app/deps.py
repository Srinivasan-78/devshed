"""Request helpers. Replaces ``core/deps.py``, which turned a JWT bearer token
into a ``User`` row; here it is the session cookie instead.
"""
import time
from functools import wraps

from flask import current_app, redirect, session, url_for

from app import db


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    # Any session write re-signs the cookie, so the cookie's own age can't enforce the lifetime.
    login_at = session.get("login_at")
    lifetime = current_app.permanent_session_lifetime.total_seconds()
    if not isinstance(login_at, (int, float)) or time.time() - login_at > lifetime:
        session.clear()
        return None
    user = db.query_one(
        "SELECT id, email, session_version FROM users WHERE id = %(id)s", {"id": uid}
    )
    # A logout bumps session_version, so older copies of this cookie stop working.
    if user is None or user.get("session_version") != session.get("session_version"):
        session.clear()
        return None
    return user


def login_required(view):
    """Wrap a view so it only runs for a logged-in user. The user row is passed
    as the first positional argument; unauthenticated requests are redirected to
    the login page.
    """

    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("auth.login"))
        return view(user, *args, **kwargs)

    return wrapped
