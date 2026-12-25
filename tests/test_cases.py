import json
import sqlite3
from datetime import date, timedelta

import pytest

from unlist import brokers, cases, db, letters, statutes

TODAY = date.today().isoformat()


def add_days(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def pick_email_broker(conn, name="Spokeo, Inc."):
    row = conn.execute("SELECT * FROM brokers WHERE name = ?", (name,)).fetchone()
    assert row is not None
    assert row["email"] and row["method"] in ("email", "both")
    return dict(row)


def pick_form_only_broker(conn):
    row = conn.execute(
        "SELECT * FROM brokers WHERE method = 'form' AND email = '' AND opt_out_url != ''"
        " ORDER BY priority DESC, name LIMIT 1").fetchone()
    assert row is not None
    return dict(row)


# --------------------------------------------------------------------- seeds

def test_seed_loaded_and_merged(conn, client):
    total = conn.execute("SELECT COUNT(*) AS n FROM brokers").fetchone()["n"]
    assert total > 700
    # Spokeo merged from CPPA registry + BADBOOL: has email, opt-out page, critical flag
    sp = pick_email_broker(conn)
    assert sp["opt_out_url"] == "https://www.spokeo.com/optout"
    assert sp["priority"] == 2 and sp["category"] == "people-search"
    assert sp["ca_delete_total"] is not None
    # International brokers exist and are tagged by region
    eu = conn.execute("SELECT COUNT(*) AS n FROM brokers WHERE coverage LIKE '%eu%'").fetchone()["n"]
    uk = conn.execute("SELECT COUNT(*) AS n FROM brokers WHERE coverage LIKE '%uk%'").fetchone()["n"]
    assert eu > 50 and uk > 20
    seed = db.get_setting(conn, "seed_loaded")
    assert seed["ca"] > 500 and seed["people_search"] >= 30 and seed["intl"] > 150


def test_coverage_filtering(client, conn):
    # EU-only brokers must not show when filtering for CCPA/US
    us_ca = client.get("/api/brokers?regime=ccpa&limit=200&q=").get_json()
    all_b = client.get("/api/brokers?regime=&limit=200").get_json()
    assert us_ca["total"] < all_b["total"]
    names = {b["name"] for b in us_ca["items"]}
    assert "Acxiom Limited" not in names  # UK-only entry
    # UK-only broker shows for UK GDPR, not for EU GDPR
    gdpr_acxiom = client.get("/api/brokers?regime=gdpr&limit=200&q=acxiom").get_json()["items"]
    assert all("Acxiom Limited" != b["name"] for b in gdpr_acxiom)
    uk = client.get("/api/brokers?regime=uk-gdpr&limit=200&q=192").get_json()["items"]
    assert any(b["name"] == "192.com Ltd" for b in uk), uk
    gdpr = client.get("/api/brokers?regime=gdpr&limit=200&q=avanci").get_json()["items"]
    assert any(b["name"] == "AVANCI" for b in gdpr)
    eu = client.get("/api/brokers?regime=gdpr&limit=200").get_json()
    assert eu["total"] < all_b["total"]


def test_channel_filter_and_search(client):
    email_only = client.get("/api/brokers?channel=email&limit=200").get_json()
    assert email_only["items"] and all(b["method"] in ("email", "both") and b["email"] for b in email_only["items"])
    form_only = client.get("/api/brokers?channel=form&limit=200").get_json()
    assert form_only["items"] and all(b["method"] in ("form", "both", "postal") for b in form_only["items"])
    res = client.get("/api/brokers?q=spokeo&limit=10").get_json()
    assert any(b["name"] == "Spokeo, Inc." for b in res["items"])
    ids = client.get("/api/brokers/ids?channel=form&limit=9999").get_json()
    assert len(ids["ids"]) == ids["total"] == form_only["total"]


def test_import_ca_bytes_updates_stats(client, conn):
    raw = (brokers.config.SEED_DIR / "ca_registry.csv").read_text(encoding="utf-8-sig")
    assert "01Advertising" in raw
    # double the first row's delete total to prove refresh overwrites stats
    lines = raw.splitlines()
    header = lines[0]
    import csv, io
    rows = list(csv.DictReader(io.StringIO(raw)))
    target = next(r for r in rows if r["Data broker name:"] == "01Advertising Inc.")
    target["Requests to delete - Total requests received"] = "4242"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    counts = brokers.import_ca_bytes(conn, buf.getvalue().encode("utf-8"))
    assert counts["updated"] > 500
    row = conn.execute("SELECT ca_delete_total FROM brokers WHERE name = ?", ("01Advertising Inc.",)).fetchone()
    assert row["ca_delete_total"] == 4242


# ------------------------------------------------------------------- profile

@pytest.mark.parametrize("country,region,expected", [
    ("US", "CA", "ccpa"),
    ("US", "NY", "us"),
    ("DE", "", "gdpr"),
    ("FR", "", "gdpr"),
    ("GB", "", "uk-gdpr"),
    ("BR", "", "generic"),
])
def test_regime_suggestion(client, country, region, expected):
    res = client.put("/api/profile", json={"full_name": "X Y", "email": "x@example.com",
                                            "country": country, "region": region, "regime": ""}).get_json()
    assert res["profile"]["regime"] == expected
    assert res["regime"]["key"] == expected


def test_profile_not_ready_blocks_queue(client, conn):
    res = client.post("/api/brokers/queue", json={"ids": [1]})
    assert res.status_code == 400
    assert "profile" in res.get_json()["error"].lower()


def test_profile_ready_after_save(ready_profile):
    assert ready_profile["profile_ready"] is True
    assert ready_profile["profile"]["regime"] == "ccpa"
    assert ready_profile["regime"]["deadline_days"] == 45


# --------------------------------------------------------------------- cases

def test_queue_email_then_dry_run_keeps_draft(client, conn, ready_profile):
    b = pick_email_broker(conn)
    res = client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    assert res.status_code == 200
    summary = res.get_json()["summary"]
    assert summary["queued_email"] == 1
    assert res.get_json()["outbox_queued"] == 1

    case = conn.execute("SELECT * FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()
    assert case["status"] == "queued" and case["channel"] == "email" and case["sent_at"] == ""
    out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert out["status"] == "queued" and out["to_addr"] == b["email"]
    assert "Jane A. Doe" in out["body"] and "California" in out["body"]
    assert "Jane A. Smith" in out["body"]  # aliases included

    from unlist import mailer
    # test mode is the default: worker must not send anything
    assert mailer.process_once(conn.execute("PRAGMA database_list").fetchone()["file"]) == "idle"
    assert conn.execute("SELECT status FROM outbox WHERE id = ?", (out["id"],)).fetchone()["status"] == "queued"

    # re-queueing the same broker is a no-op
    res2 = client.post("/api/brokers/queue", json={"ids": [b["id"]]}).get_json()
    assert res2["summary"]["already_active"] == 1
    assert res2["summary"]["queued_email"] == 0

    # canceling the draft removes the case entirely
    res3 = client.post(f"/api/outbox/{out['id']}/cancel").get_json()
    assert res3["case_deleted"] is True
    assert conn.execute("SELECT COUNT(*) AS n FROM cases").fetchone()["n"] == 0


def test_queue_form_broker_and_submit(client, conn, ready_profile):
    b = pick_form_only_broker(conn)
    res = client.post("/api/brokers/queue", json={"ids": [b["id"]]}).get_json()
    assert res["summary"]["queued_form"] == 1
    case = conn.execute("SELECT * FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()
    assert case["status"] == "new" and case["channel"] == "form" and case["sent_at"] == ""
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox").fetchone()["n"] == 0

    d = client.get("/api/dashboard").get_json()
    assert any(t["case_id"] == case["id"] for t in d["todo"])

    res = client.post(f"/api/cases/{case['id']}/submit", json={"note": "Submitted form on site"}).get_json()
    c2 = res["case"]
    assert c2["status"] == "sent" and c2["sent_at"] == TODAY and c2["due_at"] == add_days(45)
    assert any(m["kind"] == "form" for m in c2["messages"])


def test_bulk_queue_mixed(client, conn, ready_profile):
    email_b = pick_email_broker(conn, "Spokeo, Inc.")
    form_b = pick_form_only_broker(conn)
    other = conn.execute(
        "SELECT * FROM brokers WHERE id NOT IN (?, ?) AND email != '' AND method IN ('email','both') LIMIT 1",
        (email_b["id"], form_b["id"])).fetchone()
    res = client.post("/api/brokers/queue", json={"ids": [email_b["id"], form_b["id"], other["id"], 999999]}).get_json()
    s = res["summary"]
    assert s["queued_email"] == 2 and s["queued_form"] == 1 and s["missing"] == 1


def test_status_changes_and_cancellation(client, conn, ready_profile):
    b = pick_email_broker(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["id"]

    d = client.post(f"/api/cases/{case_id}/status", json={"status": "sent", "note": "First-class mail"}).get_json()
    c = d["case"]
    assert c["status"] == "sent" and c["sent_at"] == TODAY and c["due_at"] == add_days(45)
    assert any(m["kind"] == "note" for m in c["messages"])

    # a form-submitted case whose status is moved back to sent keeps its deadline
    d2 = client.post(f"/api/cases/{case_id}/status", json={"status": "removed"}).get_json()
    assert d2["case"]["status"] == "removed"
    # removing cancels any still-queued draft
    assert conn.execute("SELECT status FROM outbox WHERE case_id = ?", (case_id,)).fetchone()["status"] == "cancelled"
    d3 = client.get("/api/dashboard").get_json()
    assert d3["counts"]["removed"] == 1

    bad = client.post(f"/api/cases/{case_id}/status", json={"status": "banana"})
    assert bad.status_code == 400
    missing = client.post("/api/cases/99999/status", json={"status": "removed"})
    assert missing.status_code == 400


def test_overdue_and_followup_queue(client, conn, ready_profile, monkeypatch):
    b = pick_email_broker(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["id"]
    conn.execute("UPDATE cases SET status='sent', sent_at=?, due_at=? WHERE id=?",
                 (add_days(-50), add_days(-5), case_id))
    conn.commit()

    d = client.get("/api/dashboard").get_json()
    assert d["overdue"] == 1
    att = [a for a in d["attention"] if a["case_id"] == case_id]
    assert att and att[0]["overdue"] is True

    res = client.post(f"/api/cases/{case_id}/followup", json={}).get_json()
    assert res["mode"] == "email" and res["queued"] is True
    row = conn.execute("SELECT * FROM outbox WHERE case_id = ? AND kind = 'followup'", (case_id,)).fetchone()
    assert row is not None and "overdue" in row["subject"].lower() or "Follow-up" in row["subject"]
    assert "was " + add_days(-5) in row["body"] or add_days(-5) in row["body"]
    # asking twice does not duplicate the queued follow-up
    res2 = client.post(f"/api/cases/{case_id}/followup", json={}).get_json()
    assert res2.get("already") is True
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE case_id = ? AND kind='followup'", (case_id,)).fetchone()["n"] == 1


def test_manual_followup_for_form_case(client, conn, ready_profile):
    b = pick_form_only_broker(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["id"]
    client.post(f"/api/cases/{case_id}/submit", json={})
    conn.execute("UPDATE cases SET due_at=? WHERE id=?", (add_days(-3), case_id))
    conn.commit()

    res = client.post(f"/api/cases/{case_id}/followup", json={}).get_json()
    assert res["mode"] == "manual" and "Jane A. Doe" in res["body"] and b["name"] in res["body"]
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE kind='followup'").fetchone()["n"] == 0

    res = client.post(f"/api/cases/{case_id}/followup_done", json={"note": "sent via contact form"}).get_json()
    assert res["case"]["followups"] == 1
    assert res["case"]["next_followup_at"] == add_days(14)


def test_notes_and_case_list(client, conn, ready_profile):
    b = pick_email_broker(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["id"]
    res = client.post(f"/api/cases/{case_id}/note", json={"text": "Called them, no answer"}).get_json()
    assert any(m["kind"] == "note" and "Called them" in m["body"] for m in res["case"]["messages"])
    assert client.post(f"/api/cases/{case_id}/note", json={"text": "  "}).status_code == 400

    listing = client.get("/api/cases?status=queued").get_json()
    assert listing["total"] == 1 and listing["items"][0]["broker_name"] == b["name"]
    assert client.get("/api/cases?status=active").get_json()["total"] == 1
    assert client.get("/api/cases?status=done").get_json()["total"] == 0
    assert client.get("/api/cases/99999").status_code == 404


# ----------------------------------------------------------------- templates

def test_templates_render_and_reset(client, conn, ready_profile):
    tpls = client.get("/api/templates").get_json()
    keys = {t["key"] for t in tpls["items"]}
    assert {"request_ccpa", "request_gdpr", "request_uk", "request_us", "request_generic", "followup"} <= keys

    b = pick_email_broker(conn)
    pv = client.post("/api/templates/preview", json={"key": "request_gdpr", "broker_id": b["id"]}).get_json()
    assert "Jane A. Doe" in pv["body"] and b["name"] in pv["body"]
    assert "GDPR" in pv["subject"]

    saved = client.put("/api/templates/request_ccpa", json={
        "subject": "Please delete {{ p.full_name }}",
        "body": "Hello {{ broker.name }}, this is {{ p.full_name }} at {{ p.email }}.\n{{ p.identity_block }}",
    }).get_json()
    pv = client.post("/api/templates/preview", json={"key": "request_ccpa", "broker_id": b["id"]}).get_json()
    assert pv["subject"] == "Please delete Jane A. Doe"
    assert "Hello " + b["name"] in pv["body"] and "jane@example.com" in pv["body"]
    assert "123 Main St" in pv["body"]

    # a broken template is reported, not a crash
    client.put("/api/templates/request_ccpa", json={"subject": "x", "body": "{% if p.full_name %}oops"})
    pv = client.post("/api/templates/preview", json={"key": "request_ccpa", "broker_id": b["id"]}).get_json()
    assert pv["error"]

    reset = client.post("/api/templates/request_ccpa/reset").get_json()
    assert "California Consumer Privacy Act" in reset["body"]
    assert client.put("/api/templates/nope", json={"subject": "x", "body": "y"}).status_code == 400


def test_all_regime_templates_render(client, conn, ready_profile):
    p = cases.get_profile(conn)
    b = pick_email_broker(conn)
    for key in statutes.REGIME_KEYS:
        out = letters.render(conn, letters.request_key(key), b, {**p, "regime": key})
        assert not out.get("error")
        assert "Jane A. Doe" in out["body"] and b["name"] in out["body"]
        assert out["subject"].strip() and out["body"].strip()


def test_letter_endpoint(client, conn, ready_profile):
    b = pick_email_broker(conn)
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()["id"]
    res = client.get(f"/api/cases/{case_id}/letter")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert b["name"] in html and "Jane A. Doe" in html and "123 Main St" in html and "Print letter" in html
    assert client.get("/api/cases/99999/letter").status_code == 404
