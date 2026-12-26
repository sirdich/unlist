"""API access: token auth, Host-header validation, strict JSON bodies, pause guard,
secret deletion, generated token persistence and the onboarding checklist."""
import os
import stat

import pytest
from conftest import TEST_TOKEN

from unlist import config, db, web

# ------------------------------------------------------------------- token auth

def test_api_requires_the_token(raw_client):
    for path in ("/api/state", "/api/cases", "/api/brokers", "/api/events", "/api/settings", "/api/onboarding"):
        res = raw_client.get(path)
        assert res.status_code == 401, path
        assert "token" in res.get_json()["error"]
    # a write without the token is refused before anything runs
    assert raw_client.post("/api/worker/pause", json={"paused": False}).status_code == 401
    assert raw_client.put("/api/settings", json={"dry_run": False}).status_code == 401
    # no CORS allowlist needed: the page and health check are the only open routes
    assert raw_client.get("/healthz").status_code == 200
    assert raw_client.get("/").status_code == 200
    assert raw_client.get("/api/does-not-exist").status_code == 401  # auth before 404


def test_api_accepts_header_or_bearer_and_rejects_wrong_token(raw_client):
    res = raw_client.get("/api/state", headers={"X-Unlist-Token": TEST_TOKEN})
    assert res.status_code == 200
    res = raw_client.get("/api/state", headers={"Authorization": f"Bearer {TEST_TOKEN}"})
    assert res.status_code == 200
    for bad in ({"X-Unlist-Token": "wrong"}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"},
                {"X-Unlist-Token": TEST_TOKEN[:-1]}, {"X-Unlist-Token": TEST_TOKEN + "x"}):
        res = raw_client.get("/api/state", headers=bad)
        assert res.status_code == 401, bad
    # the token itself is only shown to an authenticated client
    assert raw_client.get("/api/token").status_code == 401
    shown = raw_client.get("/api/token", headers={"X-Unlist-Token": TEST_TOKEN}).get_json()
    assert shown["token"] == TEST_TOKEN


# ------------------------------------------------------------- Host header check

def test_unknown_host_header_is_rejected_even_with_the_token(raw_client):
    res = raw_client.get("/api/state", headers={"Host": "evil.example", "X-Unlist-Token": TEST_TOKEN})
    assert res.status_code == 403 and "UNLIST_ALLOWED_HOSTS" in res.get_json()["error"]
    # DNS rebinding style names that merely contain localhost are not accepted either
    assert raw_client.get("/healthz", headers={"Host": "localhost.evil.example"}).status_code == 403
    for ok in ("localhost", "localhost:8787", "127.0.0.1:8787", "[::1]:8787", "myapp.localhost:8787"):
        assert raw_client.get("/api/state", headers={"Host": ok, "X-Unlist-Token": TEST_TOKEN}).status_code == 200, ok


def test_allowed_hosts_env_and_bind_host_are_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("UNLIST_ALLOWED_HOSTS", "nas.local, 192.168.1.10 ,MYBOX")
    monkeypatch.setenv("UNLIST_HOST", "10.0.0.5")
    app = web.create_app(db_file=str(tmp_path / "h.db"), start_worker_thread=False)
    client = app.test_client()
    for host in ("nas.local", "192.168.1.10:8787", "mybox", "10.0.0.5", "localhost"):
        res = client.get("/healthz", headers={"Host": host})
        assert res.status_code == 200, host
    assert client.get("/healthz", headers={"Host": "192.168.1.11"}).status_code == 403


# ------------------------------------------------------------ strict JSON body

def test_malformed_json_body_is_400_not_an_empty_object(client, conn):
    ready = client.put("/api/profile", json={"full_name": "Jane A. Doe", "email": "jane@example.com"}).status_code
    assert ready == 200
    for payload in ('{"paused": ', "[1, 2]", '"text"', "{"):
        res = client.post("/api/cases/1/note", data=payload, content_type="application/json")
        assert res.status_code == 400, payload
        assert "JSON object" in res.get_json()["error"]
    # nothing was recorded from the malformed bodies
    assert conn.execute("SELECT COUNT(*) AS n FROM messages WHERE kind = 'note'").fetchone()["n"] == 0
    # an absent body is still fine where the endpoint does not need one
    assert client.post("/api/ai/models").status_code == 400  # ai error, not body error
    assert client.post("/api/onboarding/dismiss").status_code == 200


# -------------------------------------------------------------- pause guard

def test_pause_requires_an_explicit_boolean_and_never_unpauses_on_empty(client, conn):
    # live sending, paused by the user
    client.put("/api/settings", json={"dry_run": False, "worker_paused": True})
    assert db.get_setting(conn, "worker_paused") is True
    for payload in ({}, {"paused": None}, {"paused": "false"}, {"paused": 0}, {"paused": "true"}):
        res = client.post("/api/worker/pause", json=payload)
        assert res.status_code == 400, payload
        assert "explicit boolean" in res.get_json()["error"]
        assert db.get_setting(conn, "worker_paused") is True, payload  # a crash-retry / empty POST must never resume
    assert client.post("/api/worker/pause").status_code == 400
    assert db.get_setting(conn, "worker_paused") is True
    assert client.post("/api/worker/pause", data="", content_type="application/json").status_code == 400
    assert db.get_setting(conn, "worker_paused") is True
    # only an explicit false resumes
    res = client.post("/api/worker/pause", json={"paused": False})
    assert res.status_code == 200 and res.get_json()["settings"]["worker_paused"] is False
    assert client.post("/api/worker/pause", json={"paused": True}).get_json()["settings"]["worker_paused"] is True


# ----------------------------------------------------------- secret deletion

def test_secret_deletion_via_null_or_sentinel_but_blank_keeps(client, conn):
    client.put("/api/settings", json={"smtp_password": "smtp-secret", "imap_password": "imap-secret",
                                      "ai_api_key": "ai-key-secret", "verify_proxy": "http://proxy:1"})
    keys = ("smtp_password", "imap_password", "ai_api_key", "verify_proxy")
    for k in keys:
        assert db.get_setting(conn, k)
    # blank keeps the stored secret
    res = client.put("/api/settings", json={"smtp_password": "", "imap_password": "", "ai_api_key": "", "verify_proxy": ""})
    for k in keys:
        assert db.get_setting(conn, k), k
    assert all(res.get_json()["settings"][f"{k}_set"] is True for k in ("smtp_password", "imap_password", "ai_api_key"))
    # null deletes
    res = client.put("/api/settings", json={"smtp_password": None})
    assert db.get_setting(conn, "smtp_password") == "" and res.get_json()["settings"]["smtp_password_set"] is False
    # the sentinel deletes
    res = client.put("/api/settings", json={"ai_api_key": web.SECRET_DELETE})
    assert db.get_setting(conn, "ai_api_key") == "" and res.get_json()["settings"]["ai_api_key_set"] is False
    res = client.put("/api/settings", json={"imap_password": web.SECRET_DELETE, "verify_proxy": None})
    assert db.get_setting(conn, "imap_password") == "" and db.get_setting(conn, "verify_proxy") == ""
    # masked in every response, and the deletion is audited without the value
    assert "smtp-secret" not in res.get_data(as_text=True) and "imap-secret" not in res.get_data(as_text=True)
    events = " ".join(r["detail"] for r in conn.execute("SELECT detail FROM events WHERE kind = 'settings'").fetchall())
    assert "smtp_password deleted" in events and "ai_api_key deleted" in events
    assert "secret" not in events


# ------------------------------------------------- generated token persistence

def test_generated_token_is_random_persisted_0600_and_env_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("UNLIST_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UNLIST_TOKEN_FILE", str(tmp_path / "data" / "api_token"))
    monkeypatch.delenv("UNLIST_API_TOKEN", raising=False)
    assert config.api_token(create=False) == ""
    tok = config.api_token()
    assert len(tok) >= 32 and tok != TEST_TOKEN
    path = tmp_path / "data" / "api_token"
    assert path.read_text().strip() == tok
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert config.api_token() == tok  # stable across restarts
    monkeypatch.setenv("UNLIST_API_TOKEN", "fixed-from-env")
    assert config.api_token() == "fixed-from-env"


# -------------------------------------------------------------- onboarding

def test_onboarding_checklist_tracks_setup_state(client, conn):
    ob = client.get("/api/onboarding").get_json()
    assert [s["key"] for s in ob["steps"]] == ["profile", "test_mode", "smtp", "test_email", "live"]
    assert ob["dismissed"] is False and ob["done"] is False
    assert ob["steps"][0]["done"] is False and ob["steps"][1]["done"] is True  # test mode on by default
    client.put("/api/profile", json={"full_name": "Jane A. Doe", "email": "jane@example.com", "city": "Oakland",
                                     "region": "CA", "postal": "94607", "country": "US", "regime": "ccpa"})
    client.put("/api/settings", json={"smtp_host": "smtp.example.com", "smtp_user": "jane@example.com"})
    conn.execute("INSERT INTO events (kind, detail, at) VALUES ('smtp', 'Test email sent to jane@example.com', 'now')")
    conn.commit()
    ob = client.get("/api/onboarding").get_json()
    assert [s["done"] for s in ob["steps"]] == [True, True, True, True, False]
    assert ob["done"] is False  # setup complete, but the deliberate "go live" step remains
    # going live (test mode off, unpaused) ticks the last step too
    client.put("/api/settings", json={"dry_run": False, "worker_paused": False})
    ob = client.get("/api/onboarding").get_json()
    assert ob["steps"][4]["done"] is True and all(s["done"] for s in ob["steps"])
    # the panel can be dismissed and stays dismissed
    assert client.post("/api/onboarding/dismiss").get_json()["ok"] is True
    assert client.get("/api/onboarding").get_json()["dismissed"] is True


@pytest.mark.parametrize("path", ["/api/state", "/api/dashboard"])
def test_state_still_masks_secrets_and_hides_token(client, path):
    client.put("/api/settings", json={"ai_api_key": "very-secret-ai-key"})
    text = client.get(path).get_data(as_text=True)
    assert "very-secret-ai-key" not in text and TEST_TOKEN not in text
