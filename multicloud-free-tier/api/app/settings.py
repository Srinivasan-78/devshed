"""Environment configuration.

Every value is required unless a default is shown; importing this module raises
``KeyError`` otherwise, so the process refuses to start with a half-filled
``.env`` — the same contract the old ``pydantic`` ``Settings`` class enforced.
"""
import os

DATABASE_URL = os.environ["DATABASE_URL"]
SECRET_KEY = os.environ["SECRET_KEY"]
FERNET_KEY = os.environ["FERNET_KEY"]

_INSECURE_SECRET_KEYS = {"", "change-me-to-a-long-random-string"}
if not SECRET_KEY or SECRET_KEY in _INSECURE_SECRET_KEYS:
    raise RuntimeError("SECRET_KEY must be set to a secure random value")

MAX_RESOURCES_PER_PROVIDER = int(os.environ.get("MAX_RESOURCES_PER_PROVIDER", "1"))
