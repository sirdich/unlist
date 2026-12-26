import email
import socket
import time
from email.utils import parseaddr

import pytest
from aiosmtpd.controller import Controller

from unlist import db, mailer

TODAY = __import__("datetime").date.today().isoformat()


class Collector:
    def __init__(self):
        self.envelopes = []

    async def handle_DATA(self, server, session, envelope):
        self.envelopes.append(envelope)
        return "250 Message accepted for delivery"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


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


def configure(client, port, **extra):
    data = {
        "smtp_host": "127.0.0.1", "smtp_port": port, "smtp_security": "none",
        "smtp_user": "", "smtp_password": "", "smtp_from_email": "jane@example.com",
        "smtp_from_name": "Jane Doe", "reply_to": "", "dry_run": False,
        "test_recipient": "", "send_interval": 0, "worker_paused": False,
    }
    data.update(extra)
    res = client.put("/api/settings", json=data)
    assert res.status_code == 200, res.get_json()
    return res.get_json()["settings"]


def spokeo(conn):
    return dict(conn.execute("SELECT * FROM brokers WHERE name = 'Spokeo, Inc.'").fetchone())


def queue_spokeo(client, conn, ready_profile):
    b = spokeo(conn)
    res = client.post("/api/brokers/queue", json={"ids": [b["id"]]}).get_json()
    assert res["summary"]["queued_email"] == 1
    case = dict(conn.execute("SELECT * FROM cases WHERE broker_id = ?", (b["id"],)).fetchone())
    return b, case


def parse(envelope):
    return email.message_from_bytes(envelope.content, policy=email.policy.default)


# ------------------------------------------------------------------ settings

def test_settings_public_hides_and_preserves_secrets(client, conn, ready_profile):
    res = configure(client, 587, smtp_password="app-password-123", imap_password="imap-secret-pw",
                    imap_host="imap.example.com", imap_user="jane@example.com")
    assert res["smtp_password"] == "" and res["smtp_password_set"] is True
    assert res["imap_password"] == "" and res["imap_password_set"] is True
    assert res["imap_configured"] is True and res["smtp_configured"] is True
    assert db.get_setting(conn, "smtp_password") == "app-password-123"

    # saving other fields with blank passwords keeps the stored secrets
    res2 = configure(client, 587, smtp_password="", imap_password="", smtp_from_name="Jane D.")
    assert res2["smtp_password_set"] is True and db.get_setting(conn, "smtp_password") == "app-password-123"
    assert db.get_setting(conn, "imap_password") == "imap-secret-pw"
    assert "app-password-123" not in str(client.get("/api/state").get_json())


# ----------------------------------------------------------------- SMTP flow

def test_smtp_end_to_end_send(client, conn, ready_profile, smtp_server, db_file):
    collector, port = smtp_server
    configure(client, port)
    b, case = queue_spokeo(client, conn, ready_profile)

    assert mailer.process_once(db_file) == "sent"
    assert len(collector.envelopes) == 1
    env = collector.envelopes[0]
    assert env.mail_from == "jane@example.com"
    assert env.rcpt_tos == [b["email"]]
    msg = parse(env)
    assert b["email"] in msg["To"]
    subject = str(msg["Subject"])
    assert "California deletion" in subject and "Jane A. Doe" in subject
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "Jane A. Doe" in body and "California" in body and "123 Main St" in body
    assert msg["Message-ID"] and msg["Message-ID"].startswith("<")
    assert msg["Reply-To"] is None

    row = conn.execute("SELECT * FROM cases WHERE id = ?", (case["id"],)).fetchone()
    assert row["status"] == "sent" and row["sent_at"] == TODAY
    assert row["due_at"] == (__import__("datetime").date.today() + __import__("datetime").timedelta(days=45)).isoformat()
    out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert out["status"] == "sent" and out["message_id"] == msg["Message-ID"]
    sent_msg = conn.execute("SELECT * FROM messages WHERE case_id = ? AND direction = 'out'", (case["id"],)).fetchone()
    assert sent_msg["to_addr"] == b["email"] and sent_msg["message_id"] == msg["Message-ID"]
    assert sent_msg["kind"] == "request"

    # nothing left to do
    assert mailer.process_once(db_file) == "idle"
    assert len(collector.envelopes) == 1

    # a second broker goes next, and the worker thread drains queued mail on its own
    other = conn.execute(
        "SELECT * FROM brokers WHERE id != ? AND email != '' AND method IN ('email','both') ORDER BY name LIMIT 1",
        (b["id"],)).fetchone()
    client.post("/api/brokers/queue", json={"ids": [other["id"]]})
    mailer.start_worker(db_file)
    try:
        deadline = time.time() + 8
        while len(collector.envelopes) < 2 and time.time() < deadline:
            time.sleep(0.05)
    finally:
        mailer.stop_worker()
    assert len(collector.envelopes) == 2
    assert collector.envelopes[1].rcpt_tos == [other["email"]]
    row2 = conn.execute("SELECT status FROM cases WHERE broker_id = ?", (other["id"],)).fetchone()
    assert row2["status"] == "sent"


def test_test_recipient_redirect_does_not_advance_case(client, conn, ready_profile, smtp_server, db_file):
    collector, port = smtp_server
    configure(client, port, test_recipient="tester@example.com")
    b, case = queue_spokeo(client, conn, ready_profile)
    out_id = conn.execute("SELECT id FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()["id"]

    assert mailer.process_once(db_file) == "test"
    env = collector.envelopes[0]
    assert env.rcpt_tos == ["tester@example.com"]
    msg = parse(env)
    assert b["email"] in msg["Subject"] and msg["Subject"].startswith("[TEST")
    out = conn.execute("SELECT * FROM outbox WHERE id = ?", (out_id,)).fetchone()
    assert out["status"] == "test" and out["test_to"] == "tester@example.com"
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()["status"] == "queued"
    assert conn.execute("SELECT COUNT(*) AS n FROM messages WHERE case_id = ?", (case["id"],)).fetchone()["n"] == 0
    # second run is idle: the test item is not queued any more
    assert mailer.process_once(db_file) == "idle"

    # cancel the test draft, re-queue, and send for real with the redirect removed
    res = client.post(f"/api/outbox/{out_id}/cancel").get_json()
    assert res["case_deleted"] is True
    configure(client, port, test_recipient="")
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    assert mailer.process_once(db_file) == "sent"
    assert collector.envelopes[1].rcpt_tos == [b["email"]]
    assert conn.execute("SELECT status FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["status"] == "sent"


def test_followup_goes_out_and_resets_clock(client, conn, ready_profile, smtp_server, db_file):
    collector, port = smtp_server
    configure(client, port)
    b, case = queue_spokeo(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "sent"
    conn.execute("UPDATE cases SET due_at = '2020-01-01' WHERE id = ?", (case["id"],))
    conn.commit()
    res = client.post(f"/api/cases/{case['id']}/followup", json={}).get_json()
    assert res["mode"] == "email" and res["queued"] is True
    assert mailer.process_once(db_file) == "sent"
    assert len(collector.envelopes) == 2
    msg = parse(collector.envelopes[1])
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "2020-01-01" in body and "Jane A. Doe" in body
    row = conn.execute("SELECT * FROM cases WHERE id = ?", (case["id"],)).fetchone()
    assert row["followups"] == 1 and row["next_followup_at"] > TODAY
    assert conn.execute("SELECT kind FROM messages WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case["id"],)).fetchone()["kind"] == "followup"


def test_failed_send_is_recorded_and_can_be_retried(client, conn, ready_profile, db_file):
    dead_port = free_port()  # nothing is listening here
    configure(client, dead_port)
    b, case = queue_spokeo(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "failed"
    out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert out["status"] == "failed" and out["error"]
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()["status"] == "queued"
    d = client.get("/api/dashboard").get_json()
    assert d["outbox"]["failed"] == 1

    res = client.post(f"/api/outbox/{out['id']}/retry").get_json()
    assert res["ok"] is True
    assert conn.execute("SELECT status FROM outbox WHERE id = ?", (out["id"],)).fetchone()["status"] == "queued"


def test_send_test_email_endpoint(client, conn, ready_profile, smtp_server):
    collector, port = smtp_server
    configure(client, port, test_recipient="tester@example.com")
    res = client.post("/api/settings/test-email").get_json()
    assert res["ok"] is True and res["to"] == "tester@example.com"
    assert len(collector.envelopes) == 1
    msg = parse(collector.envelopes[0])
    assert "unlist test message" in msg["Subject"]


def test_paused_worker_sends_nothing(client, conn, ready_profile, smtp_server, db_file):
    collector, port = smtp_server
    configure(client, port, worker_paused=True)
    queue_spokeo(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "idle"
    assert collector.envelopes == []
    configure(client, port, worker_paused=False)
    assert mailer.process_once(db_file) == "sent"
    assert len(collector.envelopes) == 1


def test_missing_smtp_config_is_idle(client, conn, ready_profile, db_file):
    # defaults: dry_run True and no SMTP host
    b, case = queue_spokeo(client, conn, ready_profile)
    assert mailer.process_once(db_file) == "idle"
    configure(client, 2525, smtp_host="")
    assert mailer.process_once(db_file) == "idle"
    err = client.post("/api/settings/test-email")
    assert err.status_code == 400


# ------------------------------------------------------------- template safety
def test_templates_are_sandboxed_against_ssti(conn, ready_profile):
    from unlist import letters
    b = spokeo(conn)
    profile = __import__("unlist.cases", fromlist=["get_profile"]).get_profile(conn)
    payload = "{{ ''.__class__.__mro__[1].__subclasses__() }}"
    conn.execute("UPDATE templates SET subject = ?, body = ? WHERE key = 'request_ccpa'", (payload, payload))
    conn.commit()
    out = letters.render(conn, "request_ccpa", b, profile)
    assert out.get("error") and "__subclasses__" not in (out["subject"] + out["body"])
    assert "security" in out["error"].lower() or "inaccessible" in out["error"].lower() or "unsafe" in out["error"].lower()
    # a payload that tries to escape via config/global reach is equally refused
    for key in ("request_us", "request_gdpr", "request_uk", "request_generic", "followup"):
        conn.execute("UPDATE templates SET subject = '{{ cycler.__init__.__globals__.os.popen(\"id\").read() }}',"
                     " body = '{{ p.__class__ }}' WHERE key = ?", (key,))
    conn.commit()
    for key in ("request_us", "request_gdpr", "request_uk", "request_generic", "followup"):
        out = letters.render(conn, key, b, profile, case={"sent_at": TODAY, "due_at": TODAY})
        assert out.get("error"), key
    # saving through the API is also inert, and the defaults still render identically
    letters.reset_template(conn, "request_ccpa")
    conn.commit()
    out = letters.render(conn, "request_ccpa", b, profile)
    assert not out.get("error") and "Jane A. Doe" in out["body"] and "Cal. Civ. Code" in out["body"]


# --------------------------------------------------------- plaintext + AUTH
def test_smtp_none_refuses_to_send_credentials_in_the_clear(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            calls.append("connect")
        def ehlo(self):
            return 250, b"ok"
        def starttls(self, context=None):
            return 220, b"ready"
        def login(self, u, p):
            calls.append("login")
        def send_message(self, m):
            calls.append("send")
        def quit(self):
            pass

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    s = {"smtp_host": "smtp.example.com", "smtp_port": 587, "smtp_security": "none",
         "smtp_user": "user@example.com", "smtp_password": "secret", "smtp_from_email": "jane@example.com"}
    with pytest.raises(RuntimeError, match="none"):
        mailer.send_via_smtp(s, "to@example.com", "s", "b")
    assert calls == []  # never even connected with credentials in the clear
    # no credentials → the unauthenticated relay path still works
    s2 = dict(s, smtp_user="", smtp_password="")
    mailer.send_via_smtp(s2, "to@example.com", "s", "b")
    assert "login" not in calls and "send" in calls


def test_probe_smtp_none_with_user_does_not_send_auth(client, conn, ready_profile, monkeypatch):
    docmd_calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            pass
        def ehlo(self):
            return 250, b"ok"
        def docmd(self, *a):
            docmd_calls.append(a)
            return 235, b"ok"
        def quit(self):
            pass

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    configure(client, 587, smtp_security="none", smtp_user="user@example.com", smtp_password="app-password-123")
    res = client.post("/api/settings/probe-smtp").get_json()
    assert res["ok"] is False and "STARTTLS" in res["error"]
    assert docmd_calls == []
    # with TLS configured, AUTH goes through as before
    configure(client, 587, smtp_security="starttls", smtp_user="user@example.com", smtp_password="app-password-123")

    class TlsSMTP(FakeSMTP):
        def starttls(self, context=None):
            return 220, b"ready"
    monkeypatch.setattr(mailer.smtplib, "SMTP", TlsSMTP)
    res = client.post("/api/settings/probe-smtp").get_json()
    assert res["ok"] is True and len(docmd_calls) == 1
