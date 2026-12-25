"""Sending safeguards + visibility: auth-error hints, auto-pause, daily cap, draft re-render."""
import email
import smtplib
import socket

import pytest
from aiosmtpd.controller import Controller

from unlist import db, mailer

from test_mail import Collector, configure, free_port, parse, queue_spokeo, spokeo  # noqa: F401


@pytest.fixture()
def smtp_server():
    collector = Collector()
    port = free_port()
    ctrl = Controller(collector, hostname="127.0.0.1", port=port)
    ctrl.start()
    try:
        yield collector, port
    finally:
        ctrl.stop()


def queue_two(client, conn, ready_profile):
    b = spokeo(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    other = conn.execute(
        "SELECT * FROM brokers WHERE id != ? AND email != '' AND method IN ('email','both') ORDER BY name LIMIT 1",
        (b["id"],)).fetchone()
    client.post("/api/brokers/queue", json={"ids": [other["id"]]})
    return b, other


# ------------------------------------------------------- SMTP error messages

class _FakeSMTPBase:
    def __init__(self, host, port, timeout=30):
        self.host, self.port = host, port

    def ehlo(self):
        return 250, b"ok"

    def starttls(self, context=None):
        return 220, b"ready"

    def quit(self):
        pass


def _smtp_settings(**over):
    s = {"smtp_host": "smtp.example.com", "smtp_port": 587, "smtp_security": "starttls",
         "smtp_user": "user@example.com", "smtp_password": "secret",
         "smtp_from_email": "user@example.com", "smtp_from_name": "U"}
    s.update(over)
    return s


def test_gmail_app_password_534_produces_actionable_error(monkeypatch):
    class FakeSMTP(_FakeSMTPBase):
        def login(self, user, password):
            raise smtplib.SMTPAuthenticationError(
                534, b"5.7.9 Application-specific password required. For more information, go to\n"
                     b"5.7.9  https://support.google.com/mail/?p=InvalidSecondFactor abc - gsmtp")

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    with pytest.raises(RuntimeError) as exc:
        mailer.send_via_smtp(_smtp_settings(), "broker@example.com", "Subject", "Body")
    msg = str(exc.value)
    assert "534" in msg and "App Password" in msg and "2-Step Verification" in msg
    assert "5.7.9" in msg


def test_login_disconnect_produces_app_password_hint(monkeypatch):
    class FakeSMTP(_FakeSMTPBase):
        def login(self, user, password):
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    with pytest.raises(RuntimeError) as exc:
        mailer.send_via_smtp(_smtp_settings(), "broker@example.com", "Subject", "Body")
    assert "App Password" in str(exc.value)


def test_other_auth_error_has_no_gmail_app_password_claim(monkeypatch):
    class FakeSMTP(_FakeSMTPBase):
        def login(self, user, password):
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted. BadCredentials")

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    with pytest.raises(RuntimeError) as exc:
        mailer.send_via_smtp(_smtp_settings(), "broker@example.com", "Subject", "Body")
    msg = str(exc.value)
    assert "SMTP login rejected (535)" in msg and "BadCredentials" in msg


def test_probe_smtp_reports_gmail_534_reply(client, conn, ready_profile, monkeypatch):
    configure(client, 587, smtp_security="starttls", smtp_user="user@example.com", smtp_password="app-password-123")

    class FakeSMTP(_FakeSMTPBase):
        def docmd(self, cmd, args=""):
            assert cmd == "AUTH" and args.startswith("PLAIN ")
            return 534, (b"5.7.9 Application-specific password required. For more information, go to\n"
                         b"5.7.9  https://support.google.com/mail/?p=InvalidSecondFactor abc - gsmtp")

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    res = client.post("/api/settings/probe-smtp").get_json()
    assert res["ok"] is False
    names = [s["name"] for s in res["steps"]]
    assert names[:4] == ["Configuration", "Connect", "EHLO", "STARTTLS"]
    login = [s for s in res["steps"] if s["name"] == "Login"][0]
    assert login["ok"] is False and "534" in login["detail"] and "Application-specific password" in login["detail"]
    assert res["server_reply"].startswith("534 ") and "5.7.9" in res["server_reply"]
    assert "App Password" in res["hint"]
    assert "534" in res["error"]


def test_probe_smtp_success_and_configuration_errors(client, conn, ready_profile, monkeypatch):
    # nothing configured yet
    res = client.post("/api/settings/probe-smtp").get_json()
    assert res["ok"] is False and "SMTP host is empty" in res["error"]

    configure(client, 587, smtp_security="starttls", smtp_user="user@example.com", smtp_password="app-password-123")

    class FakeSMTP(_FakeSMTPBase):
        def docmd(self, cmd, args=""):
            return 235, b"2.7.0 Accepted"

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    res = client.post("/api/settings/probe-smtp").get_json()
    assert res["ok"] is True and res["hint"] == "" and res["server_reply"] == ""
    names = [s["name"] for s in res["steps"]]
    assert names == ["Configuration", "Connect", "EHLO", "STARTTLS", "EHLO over TLS", "Login"]
    assert all(s["ok"] for s in res["steps"])
    # the password never appears in the diagnosis output
    assert "app-password-123" not in str(res)


# ----------------------------------------------------------- auto-pause / retry

def test_auto_pause_after_consecutive_failures_and_retry_all(client, conn, ready_profile, db_file):
    dead_port = free_port()
    configure(client, dead_port, max_consecutive_failures=2, daily_limit=0)
    queue_two(client, conn, ready_profile)

    assert mailer.process_once(db_file) == "failed"
    d = client.get("/api/dashboard").get_json()
    assert d["sending"]["consecutive_failures"] == 1 and d["sending"]["failed_total"] == 1
    assert client.get("/api/state").get_json()["settings"]["worker_paused"] is False  # not yet

    assert mailer.process_once(db_file) == "failed"
    state = client.get("/api/state").get_json()
    assert state["settings"]["worker_paused"] is True
    assert "2 failures in a row" in state["dashboard"]["sending"]["auto_pause_reason"]
    assert state["dashboard"]["sending"]["consecutive_failures"] == 2
    assert state["dashboard"]["sending"]["failed_total"] == 2
    assert state["dashboard"]["sending"]["queued_total"] == 0
    # paused: nothing more is attempted, the third draft is untouched
    assert mailer.process_once(db_file) == "idle"
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status='failed'").fetchone()["n"] == 2

    # resuming clears the auto-pause reason
    res = client.post("/api/worker/pause", json={"paused": False}).get_json()
    assert res["settings"]["worker_paused"] is False
    assert db.get_setting(conn, "auto_pause_reason") == ""
    assert res["dashboard"]["sending"]["auto_pause_reason"] == ""

    # retry all failed requeues both failures
    res = client.post("/api/outbox/retry_failed").get_json()
    assert res["requeued"] == 2
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status='queued'").fetchone()["n"] == 2
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status='failed'").fetchone()["n"] == 0
    # requeued rows carry no stale error
    assert all(r["error"] == "" for r in conn.execute("SELECT error FROM outbox WHERE status='queued'"))


# ---------------------------------------------------------------- daily limit

def test_daily_limit_stops_sending_until_raised(client, conn, ready_profile, smtp_server, db_file):
    collector, port = smtp_server
    configure(client, port, daily_limit=1)
    queue_spokeo(client, conn, ready_profile)
    other = conn.execute(
        "SELECT * FROM brokers WHERE email != '' AND method IN ('email','both') AND name != 'Spokeo, Inc.' ORDER BY name LIMIT 1"
    ).fetchone()
    client.post("/api/brokers/queue", json={"ids": [other["id"]]})

    assert mailer.process_once(db_file) == "sent"
    assert mailer.process_once(db_file) == "capped"
    assert len(collector.envelopes) == 1

    d = client.get("/api/dashboard").get_json()["sending"]
    assert d["sent_today"] == 1 and d["daily_limit"] == 1 and d["daily_limit_reached"] is True
    assert d["sent_total"] == 1 and d["queued_total"] == 1 and d["consecutive_failures"] == 0

    configure(client, port, daily_limit=5)
    assert mailer.process_once(db_file) == "sent"
    assert len(collector.envelopes) == 2
    d = client.get("/api/dashboard").get_json()["sending"]
    assert d["sent_today"] == 2 and d["daily_limit"] == 5 and d["daily_limit_reached"] is False


def test_daily_limit_zero_means_unlimited(client, conn, ready_profile, smtp_server, db_file):
    collector, port = smtp_server
    configure(client, port, daily_limit=0)
    queue_two(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "sent"
    assert mailer.process_once(db_file) == "sent"
    assert len(collector.envelopes) == 2
    d = client.get("/api/dashboard").get_json()["sending"]
    assert d["daily_limit"] == 0 and d["daily_limit_reached"] is False


def test_sending_health_tracks_attempts_and_success(client, conn, ready_profile, smtp_server, db_file):
    # before anything is sent
    h = client.get("/api/dashboard").get_json()["sending"]
    assert h["last_success_at"] == "" and h["last_attempt_at"] == "" and h["last_error"] == ""
    assert h["consecutive_failures"] == 0 and h["sent_total"] == 0 and h["failed_total"] == 0
    assert h["auto_pause_reason"] == "" and h["daily_limit"] == 75

    collector, port = smtp_server
    configure(client, port)
    b, case = queue_spokeo(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "sent"
    h = client.get("/api/dashboard").get_json()["sending"]
    assert h["last_success_to"] == b["email"] and h["last_success_at"]
    assert h["last_attempt_status"] == "sent" and h["last_attempt_to"] == b["email"]
    assert h["sent_today"] == 1 and h["sent_total"] == 1 and h["failing"] is False
    # state endpoint exposes the same block
    assert client.get("/api/state").get_json()["dashboard"]["sending"]["sent_today"] == 1


def test_failed_send_updates_last_error_in_health(client, conn, ready_profile, db_file):
    configure(client, free_port(), max_consecutive_failures=5)
    b, case = queue_spokeo(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "failed"
    h = client.get("/api/dashboard").get_json()["sending"]
    assert h["consecutive_failures"] == 1 and h["failing"] is True
    assert h["last_error"] and h["last_error_to"] == b["email"]
    assert h["last_attempt_status"] == "failed" and h["last_success_at"] == ""


def test_sending_settings_are_clamped_and_validated(client, conn, ready_profile):
    configure(client, 587, daily_limit=10, max_consecutive_failures=3)
    s = client.get("/api/state").get_json()["settings"]
    assert s["daily_limit"] == 10 and s["max_consecutive_failures"] == 3
    configure(client, 587, daily_limit=-5, max_consecutive_failures=0)
    s = client.get("/api/state").get_json()["settings"]
    assert s["daily_limit"] == 0 and s["max_consecutive_failures"] == 1
    configure(client, 587, daily_limit="abc", max_consecutive_failures=500)
    s = client.get("/api/state").get_json()["settings"]
    assert s["daily_limit"] == 0 and s["max_consecutive_failures"] == 100


# ------------------------------------------------ queued drafts follow changes

def test_profile_change_rerenders_queued_drafts(client, conn, ready_profile):
    b, case = queue_spokeo(client, conn, ready_profile)
    out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert out["status"] == "queued" and "California" in out["body"]

    # move to Germany → GDPR should be cited in the waiting draft
    res = client.put("/api/profile", json={"country": "DE", "region": "", "regime": ""}).get_json()
    assert res["profile"]["regime"] == "gdpr"
    assert res["rerendered"] == 1
    out2 = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert out2["status"] == "queued" and out2["id"] == out["id"]
    assert "GDPR" in out2["subject"] and "Regulation (EU) 2016/679" in out2["body"]
    assert "California" not in out2["body"]
    # case stays queued, not sent
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()["status"] == "queued"
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()["n"] == 1
    # an audit event records the re-render
    assert conn.execute("SELECT COUNT(*) AS n FROM events WHERE kind = 'drafts'").fetchone()["n"] == 1


def test_template_change_rerenders_queued_drafts_but_not_sent_ones(client, conn, ready_profile, smtp_server, db_file):
    # one draft left queued, one already sent
    collector, port = smtp_server
    configure(client, port)
    b, case = queue_spokeo(client, conn, ready_profile)
    other = conn.execute(
        "SELECT * FROM brokers WHERE email != '' AND method IN ('email','both') AND name != 'Spokeo, Inc.' ORDER BY name LIMIT 1"
    ).fetchone()
    client.post("/api/brokers/queue", json={"ids": [other["id"]]})
    assert mailer.process_once(db_file) == "sent"  # Spokeo (lowest outbox id) goes out
    sent_out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert sent_out["status"] == "sent" and "California" in sent_out["body"]

    res = client.put("/api/templates/request_ccpa", json={
        "subject": "CUSTOM {{ p.full_name }}",
        "body": "Custom delete request for {{ broker.name }} from {{ p.full_name }}"}).get_json()
    assert res["rerendered"] == 1
    queued = conn.execute("SELECT * FROM outbox WHERE case_id != ? AND status = 'queued'", (case["id"],)).fetchone()
    assert queued["subject"] == "CUSTOM Jane A. Doe"
    assert queued["body"].startswith("Custom delete request for " + other["name"])
    # the sent message keeps its original text (only queued drafts are re-rendered)
    sent_after = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert sent_after["body"] == sent_out["body"]
    assert "California" in conn.execute("SELECT body FROM messages WHERE case_id = ? AND direction='out'", (case["id"],)).fetchone()["body"]

    # resetting the template puts the built-in text back into the waiting draft
    res = client.post("/api/templates/request_ccpa/reset").get_json()
    assert res["rerendered"] == 1
    queued = conn.execute("SELECT * FROM outbox WHERE case_id != ? AND status = 'queued'", (case["id"],)).fetchone()
    assert "California Consumer Privacy Act" in queued["body"]


def test_rerender_skips_broken_template(client, conn, ready_profile):
    b, case = queue_spokeo(client, conn, ready_profile)
    before = conn.execute("SELECT body FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()["body"]
    client.put("/api/templates/request_ccpa", json={"subject": "x", "body": "{% if p.full_name %}broken"})
    res = client.put("/api/profile", json={"full_name": "Jane B. Doe"}).get_json()
    assert res["rerendered"] == 0
    after = conn.execute("SELECT body FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()["body"]
    assert after == before  # draft untouched rather than broken
