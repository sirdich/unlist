"""unlist — a self-hosted data-broker removal desk."""
from __future__ import annotations

import os
from pathlib import Path

__version__ = "0.1.5"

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
