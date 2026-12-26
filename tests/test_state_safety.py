"""State-consistency guarantees: no wedged cases, no duplicate sends, one attention rule."""
from datetime import date, timedelta

import pytest

from unlist import cases, db, mailer, scans

from test_cases import add_days, pick_email_broker
from test_mail import Collector, configure, free_port  # noqa: F401

TODAY = date.today().isoformat()


@pytest.fixture(autouse=True)
def _initialised_db(client):
    """The bare `conn` fixture has no schema; `client` boots the app, which creates it."""
    return client


def _profile(conn):
    return cases.get_profile(conn)


def save_profile(conn):
    p = dict(full_name="Jane A. Doe", email="jane@example.com", address="123 Main St", city="Oakland",
             region="CA", postal="94607", country="US", regime="ccpa")
    cases.save_profile(conn, p)
    conn.commit()
    return _profile(conn)


def break_template(conn, monkeypatch):
    """Make request rendering fail without touching the user's template table."""
    monkeypatch.setattr("unlist.letters.render",
                        lambda *a, **k: {"subject": "", "body": "", "error": "Template error: boom"})


def test_queue_broker_render_failure_leaves_case_untouched(conn, monkeypatch):
    save_profile(conn)
    b = pick_email_broker(conn)
    # no case yet: a render failure must not create a caseless/queued case
    break_template(conn, monkeypatch)
    res = cases.queue_broker(conn, b["id"])
    assert res["result"] == "error" and res["case_id"] is None
    assert conn.execute("SELECT COUNT(*) AS n FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM events WHERE kind = 'queue_failed'").fetchone()["n"] == 1

    # existing sent case, forced restart: the live case must be exactly as it was
    monkeypatch.undo()
    res = cases.queue_broker(conn, b["id"], force=True)
    assert res["result"] == "queued_email"
    conn.commit()
    case = dict(conn.execute("SELECT * FROM cases WHERE broker_id = ?", (b["id"],)).fetchone())
    conn.execute("UPDATE cases SET status='sent', sent_at=?, due_at=? WHERE id=?",
                 (add_days(-10), add_days(35), case["id"]))
    conn.commit()
    break_template(conn, monkeypatch)
    res = cases.queue_broker(conn, b["id"], force=True)
    assert res["result"] == "error"
    after = dict(conn.execute("SELECT * FROM cases WHERE id = ?", (case["id"],)).fetchone())
    assert after["status"] == "sent" and after["sent_at"] == add_days(-10) and after["due_at"] == add_days(35)
    assert conn.execute("SELECT status FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()["status"] == "queued"


def test_queue_broker_gate_exception_holds_instead_of_passing(conn, monkeypatch):
    save_profile(conn)
    b = pick_email_broker(conn)

    def boom(*a, **k):
        raise RuntimeError("scan subsystem down")

    monkeypatch.setattr(scans, "pre_send_gate", boom)
    res = cases.queue_broker(conn, b["id"])
    conn.commit()
    assert res["result"] == "held_error"  # held, not queued
    out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (res["case_id"],)).fetchone()
    assert out["status"] == "held" and "scan subsystem down" in out["error"]


def test_pre_send_gate_scan_exception_fails_closed(conn, monkeypatch):
    save_profile(conn)
    searchable = scans.searchable_brokers(conn, _profile(conn))
    if not searchable:
        import pytest
        pytest.skip("no searchable broker in registry")
    bid = searchable[0]["id"]

    def boom(*a, **k):
        raise RuntimeError("fetch exploded")

    monkeypatch.setattr(scans, "scan_broker", boom)
    gate = scans.pre_send_gate(conn, bid)
    assert gate["allow"] is False and "RuntimeError" in gate["reason"]
    ev = conn.execute("SELECT detail FROM events WHERE kind = 'gate_error'").fetchone()
    assert ev and "fetch exploded" in ev["detail"]


def test_mark_status_backwards_clears_stale_deadlines(conn):
    save_profile(conn)
    b = pick_email_broker(conn)
    res = cases.queue_broker(conn, b["id"], force=True)
    conn.commit()
    cid = res["case_id"]
    cases.mark_status(conn, cid, "sent")
    cases.mark_status(conn, cid, "action_needed")
    conn.commit()
    row = dict(conn.execute("SELECT * FROM cases WHERE id = ?", (cid,)).fetchone())
    assert row["due_at"] and row["next_followup_at"] and row["sent_at"]

    for back in ("new", "queued"):
        before = dict(conn.execute("SELECT * FROM cases WHERE id = ?", (cid,)).fetchone())
        assert before["due_at"]  # stale deadline present before the backwards move
        cases.mark_status(conn, cid, back)
        conn.commit()
        row = dict(conn.execute("SELECT * FROM cases WHERE id = ?", (cid,)).fetchone())
        assert row["status"] == back
        assert row["sent_at"] == "" and row["due_at"] == "" and row["next_followup_at"] == ""
        assert cases.get_case(conn, cid)["overdue"] is False
        cases.mark_status(conn, cid, "sent")
        conn.commit()

    # a stale due date in the past is no longer "overdue" after moving back to new
    conn.execute("UPDATE cases SET status='sent', sent_at=?, due_at=? WHERE id=?", (add_days(-50), add_days(-5), cid))
    conn.commit()
    assert cases.get_case(conn, cid)["overdue"] is True
    cases.mark_status(conn, cid, "new")
    conn.commit()
    assert conn.execute("SELECT due_at, sent_at FROM cases WHERE id = ?", (cid,)).fetchone()["due_at"] == ""


def test_attention_predicate_is_shared_by_badge_list_and_filter(client, conn):
    save_profile(conn)
    brokers = [pick_email_broker(conn)]
    brokers += [dict(r) for r in conn.execute(
        "SELECT * FROM brokers WHERE email != '' AND method IN ('email','both') AND id != ? LIMIT 4", (brokers[0]["id"],))]
    ids = []
    for b in brokers:
        res = cases.queue_broker(conn, b["id"], force=True)
        conn.commit()
        ids.append(res["case_id"])
    # one action_needed, one overdue sent, one replied, one followup due, one quiet sent
    c = ids
    conn.executescript(f"""
        UPDATE cases SET status='action_needed', next_followup_at='' WHERE id={c[0]};
        UPDATE cases SET status='sent', due_at='{add_days(-1)}', next_followup_at='' WHERE id={c[1]};
        UPDATE cases SET status='replied', due_at='{add_days(30)}', next_followup_at='' WHERE id={c[2]};
        UPDATE cases SET status='sent', due_at='{add_days(30)}', next_followup_at='{TODAY}' WHERE id={c[3]};
        UPDATE cases SET status='sent', due_at='{add_days(30)}', next_followup_at='' WHERE id={c[4]};
    """)
    conn.commit()
    dashboard = client.get("/api/dashboard").get_json()
    listed = {a["case_id"] for a in dashboard["attention"]}
    filtered = {i["id"] for i in client.get("/api/cases?status=attention&limit=200").get_json()["items"]}
    assert listed == filtered == {c[0], c[1], c[2], c[3]}
    assert c[4] not in listed
    assert len(listed) == len(dashboard["attention"])  # the badge count is the list length


def test_dashboard_survives_unknown_case_status(client, conn):
    save_profile(conn)
    b = pick_email_broker(conn)
    res = cases.queue_broker(conn, b["id"], force=True)
    conn.commit()
    conn.execute("UPDATE cases SET status='weird' WHERE id=?", (res["case_id"],))
    conn.commit()
    d = client.get("/api/dashboard").get_json()
    assert d["counts"].get("weird") == 1 and d["counts"]["queued"] == 0
    assert client.get("/api/cases?status=weird").get_json()["total"] == 0  # unknown filter matches nothing


def test_cancel_never_sent_case_removes_orphaned_outbox_rows(client, conn):
    save_profile(conn)
    b = pick_email_broker(conn)
    res = cases.queue_broker(conn, b["id"], force=True)
    conn.commit()
    cid = res["case_id"]
    # a held draft and a failed draft for the same never-sent case
    conn.execute("INSERT INTO outbox (case_id, broker_id, kind, to_addr, subject, body, status, created_at)"
                 " VALUES (?, ?, 'followup', 'x@example.com', 's', 'b', 'held', 't')", (cid, b["id"]))
    conn.execute("UPDATE outbox SET status='failed', error='old' WHERE case_id=? AND kind='request'", (cid,))
    conn.commit()
    held_id = conn.execute("SELECT id FROM outbox WHERE case_id=? AND status='held'", (cid,)).fetchone()["id"]
    out = client.post(f"/api/outbox/{held_id}/cancel")
    assert out.status_code == 200 and out.get_json()["case_deleted"] is True
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE case_id = ?", (cid,)).fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM cases WHERE id = ?", (cid,)).fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM events WHERE kind='cancelled'").fetchone()["n"] == 2
    conn.commit()
    # nothing orphaned for retry-all to pick up later
    assert mailer.retry_all_failed(conn) == 0


# ------------------------------------------------------ claim before SMTP send

def test_worker_claims_row_before_smtp_and_finalizes_after(client, conn, ready_profile, db_file):
    port = free_port()
    collector = Collector()
    ctrl = __import__("aiosmtpd.controller", fromlist=["Controller"]).Controller(collector, hostname="127.0.0.1", port=port)
    ctrl.start()
    try:
        configure(client, port)
        b = pick_email_broker(conn)
        client.post("/api/brokers/queue", json={"ids": [b["id"]]})
        seen = {}
        real_send = mailer.send_via_smtp

        def spying_send(*a, **k):
            c = db.connect(db_file)
            try:
                seen["status_during_send"] = c.execute("SELECT status FROM outbox ORDER BY id LIMIT 1").fetchone()["status"]
            finally:
                c.close()
            return real_send(*a, **k)

        import unlist.mailer as m
        m.send_via_smtp = spying_send
        try:
            assert mailer.process_once(db_file) == "sent"
        finally:
            m.send_via_smtp = real_send
        assert seen["status_during_send"] == "sending"
        assert len(collector.envelopes) == 1
        assert conn.execute("SELECT status, claimed_at FROM outbox").fetchone()["status"] == "sent"
    finally:
        ctrl.stop()


def test_crash_mid_send_marks_failed_never_resent(client, conn, ready_profile, db_file):
    port = free_port()
    collector = Collector()
    ctrl = __import__("aiosmtpd.controller", fromlist=["Controller"]).Controller(collector, hostname="127.0.0.1", port=port)
    ctrl.start()
    try:
        configure(client, port)
        b = pick_email_broker(conn)
        client.post("/api/brokers/queue", json={"ids": [b["id"]]})
        out_id = conn.execute("SELECT id FROM outbox").fetchone()["id"]

        def crash(*a, **k):
            raise KeyboardInterrupt  # simulates the process dying after the claim

        import unlist.mailer as m
        real = m.send_via_smtp
        m.send_via_smtp = crash
        try:
            try:
                mailer.process_once(db_file)
            except KeyboardInterrupt:
                pass
        finally:
            m.send_via_smtp = real
        # row is stuck in 'sending' with a fresh claim: not touched yet, not resent
        assert mailer.process_once(db_file) == "idle"
        assert collector.envelopes == []
        assert mailer.reconcile_sending(conn) == 0
        # after the claim is stale (previous process is gone), reconcile → failed + event
        stale = (date.today() - timedelta(days=1)).isoformat() + "T00:00:00Z"
        conn.execute("UPDATE outbox SET claimed_at=? WHERE id=?", (stale, out_id))
        conn.commit()
        assert mailer.reconcile_sending(conn) == 1
        row = conn.execute("SELECT * FROM outbox WHERE id=?", (out_id,)).fetchone()
        assert row["status"] == "failed" and "Interrupted" in row["error"] and row["claimed_at"] == ""
        assert conn.execute("SELECT COUNT(*) AS n FROM events WHERE kind='send_interrupted'").fetchone()["n"] == 1
        # startup reconciliation runs through start_worker and finds nothing more
        mailer.start_worker(db_file)
        mailer.stop_worker()
        assert mailer.process_once(db_file) == "idle"
    finally:
        ctrl.stop()


def test_gate_exception_in_worker_fails_closed(client, conn, ready_profile, db_file, monkeypatch):
    configure(client, free_port())  # port has nothing listening; a send attempt must never happen
    b = pick_email_broker(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})

    def boom(*a, **k):
        raise RuntimeError("gate database locked")

    monkeypatch.setattr(scans, "pre_send_gate", boom)
    assert mailer.process_once(db_file) == "failed"
    row = conn.execute("SELECT * FROM outbox").fetchone()
    assert row["status"] == "failed" and "gate database locked" in row["error"]
    assert conn.execute("SELECT COUNT(*) AS n FROM events WHERE kind='gate_error'").fetchone()["n"] == 1


def test_legacy_database_without_claimed_at_gets_migrated(tmp_path):
    from unlist import db as dbmod
    legacy = tmp_path / "legacy.db"
    c = dbmod.connect(legacy)
    c.executescript(dbmod.SCHEMA.replace("    claimed_at TEXT NOT NULL DEFAULT '',\n", ""))
    c.commit()
    assert "claimed_at" not in {r["name"] for r in c.execute("PRAGMA table_info(outbox)")}
    c.close()
    c = dbmod.connect(legacy)
    dbmod.init_db(c)
    assert "claimed_at" in {r["name"] for r in c.execute("PRAGMA table_info(outbox)")}
    c.close()
