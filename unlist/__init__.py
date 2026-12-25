"""unlist — self-hosted data-broker removal desk."""
from .config import PACKAGE_DIR, SEED_DIR, data_dir, db_path, host, port

__version__ = "0.1.0"

__all__ = ["__version__", "PACKAGE_DIR", "SEED_DIR", "data_dir", "db_path", "host", "port", "create_app"]


def create_app(*args, **kwargs):
    from .web import create_app as _create_app
    return _create_app(*args, **kwargs)
