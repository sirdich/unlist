"""unlist — a self-hosted data-broker removal desk."""
from __future__ import annotations

import os
from pathlib import Path

__version__ = "0.1.9"

PACKAGE_DIR = Path(__file__).resolve().parent
SEED_DIR = PACKAGE_DIR / "data" / "seed"

# Sending safeguards (overridable in Settings → stored in the settings table)
DEFAULT_DAILY_LIMIT = 75          # real emails per UTC day; 0 = unlimited
DEFAULT_MAX_CONSECUTIVE_FAILURES = 5  # auto-pause sending after this many failures in a row


def data_dir() -> Path:
    d = Path(os.environ.get("UNLIST_DATA_DIR", Path.home() / ".local" / "share" / "unlist"))
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d


def db_path() -> Path:
    return Path(os.environ.get("UNLIST_DB", data_dir() / "unlist.db"))


def host() -> str:
    return os.environ.get("UNLIST_HOST", "127.0.0.1")


def port() -> int:
    return int(os.environ.get("UNLIST_PORT", "8787"))


def workers_enabled() -> bool:
    return os.environ.get("UNLIST_DISABLE_WORKER", "") not in ("1", "true", "yes")


# ------------------------------------------------------------------ API access
TOKEN_FILE = "api_token"
TOKEN_HEADER = "X-Unlist-Token"


def token_path() -> Path:
    return Path(os.environ.get("UNLIST_TOKEN_FILE", data_dir() / TOKEN_FILE))


def api_token(create: bool = True) -> str:
    """Token every /api request must present (Authorization: Bearer or X-Unlist-Token).

    UNLIST_API_TOKEN wins; otherwise a random token is generated on first start and
    persisted 0600 next to the database. Returns "" when there is none and `create`
    is False. Never log this value outside the one-time startup line.
    """
    env = os.environ.get("UNLIST_API_TOKEN", "").strip()
    if env:
        return env
    path = token_path()
    try:
        stored = path.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    except OSError:
        pass
    if not create:
        return ""
    import secrets

    token = secrets.token_urlsafe(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
    except OSError:
        return token  # still protect the API for this process lifetime
    return token


def allowed_hosts() -> set[str]:
    """Hostnames accepted in the Host header, besides the loopback names."""
    return {h.strip().strip("[]").lower() for h in os.environ.get("UNLIST_ALLOWED_HOSTS", "").split(",") if h.strip()}
