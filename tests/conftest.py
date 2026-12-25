import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["UNLIST_DISABLE_WORKER"] = "1"


@pytest.fixture()
def db_file(tmp_path):
    return str(tmp_path / "unlist-test.db")


@pytest.fixture()
def app(db_file):
    from unlist.web import create_app

    application = create_app(db_file=db_file, start_worker_thread=False)
    application.config["TESTING"] = True
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def conn(db_file):
    from unlist import db

    c = db.connect(db_file)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _offline_verify_fetch(monkeypatch):
    """No test may hit real people-search sites: default fetch is a Cloudflare-style 403.
    Tests needing other page content monkeypatch verify._fetch / verify.fetch_page themselves."""
    from unlist import verify

    def fake_fetch(url, timeout=20, proxy=""):
        return 403, url, "<html><head><title>Just a moment...</title></head><body>Performing security verification</body></html>"

    monkeypatch.setattr(verify, "_fetch", fake_fetch)


@pytest.fixture()
def ready_profile(client):
    res = client.put("/api/profile", json={
        "full_name": "Jane A. Doe",
        "aliases": "Jane A. Smith\nJ. Doe",
        "email": "jane@example.com",
        "alt_emails": "jane.alt@example.com",
        "phone": "+1 555 0100",
        "dob": "1985-03-14",
        "address": "123 Main St",
        "city": "Oakland",
        "region": "CA",
        "postal": "94607",
        "country": "US",
        "regime": "ccpa",
    })
    assert res.status_code == 200, res.get_json()
    return res.get_json()
