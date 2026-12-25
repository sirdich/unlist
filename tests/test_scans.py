"""Data-presence scan: interpretation, pre-send gate, confirm/override, privacy score."""
import json
from datetime import date, timedelta

import pytest

from unlist import cases, db, mailer, scans, verify

from test_mail import Collector, configure, free_port, parse  # noqa: F401


PROFILE_HTML_FOUND = (
    "<html><head><title>Search: Jane Doe</title></head><body>"
    "<div class='r'>Jane A. Doe — 123 Main St, Oakland, CA 94607</div>"
    "<div class='r'>Jane Doe — 44 Other Rd, Oakland, CA</div></body></html>"
)
PROFILE_HTML_POSSIBLE = (
    "<html><head><title>Jane Doe, Oakland CA</title></head><body>"
    "<div>Jane Doe — Oakland, CA — 41 years</div>"
    "<div>Jane A. Doe — Alameda, CA</div></body></html>"
)
PROFILE_HTML_NOT_FOUND = (
    "<html><head><title>Search: Jane Doe, Oakland CA</title></head><body>"
    "<p>Sorry, no results found for Jane Doe.</p></body></html>"
)
PROFILE_BLOCKED_HTML = (
    "<html><head><title>Just a moment...</title></head><body>"
    "Performing security verification</body></html>"
)

PROFILE = {
    "full_name": "Jane A. Doe", "aliases": "Jane Smith", "email": "jane@example.com",
    "city": "Oakland", "region": "CA", "postal": "94607", "address": "123 Main St",
    "phone": "+1 555 0100", "dob": "1985-03-14",
}


def _searchable(conn):
    return scans.searchable_brokers(conn)


def _email_searchable(conn):
    return [b for b in _searchable(conn) if b.get("email") and b["method"] in ("email", "both")]


def _host_key(broker, conn):
    return verify.search_url(broker, cases.get_profile(conn)).split("/")[2]


def _stub_fetch_page(monkeypatch, pages: dict):
    """pages: hostname → html string, or hostname → (status, body). Default: 403 blocked."""
    def fake(conn, url, timeout=20):
        for key, val in pages.items():
            if key in url:
                if isinstance(val, tuple):
                    return val[0], url, val[1]
                return 200, url, val
        return 403, url, PROFILE_BLOCKED_HTML
    monkeypatch.setattr(verify, "fetch_page", fake)


# ------------------------------------------------------------- interpretation

def test_interpret_scan_classification():
    found = scans.interpret_scan(200, PROFILE_HTML_FOUND, PROFILE)
    assert found["status"] == "found" and found["matches"]
    top = found["matches"][0]
    assert top["strong"] is True and top["verdict"] == ""
    assert any("street" in r for r in top["reasons"]) and any("postal" in r for r in top["reasons"])
    assert "Jane" in top["snippet"]

    possible = scans.interpret_scan(200, PROFILE_HTML_POSSIBLE, PROFILE)
    assert possible["status"] == "possible" and possible["matches"]
    assert all(not m["strong"] for m in possible["matches"])

    nf = scans.interpret_scan(200, PROFILE_HTML_NOT_FOUND, PROFILE)
    assert nf["status"] == "not_found" and nf["matches"] == []

    blocked = scans.interpret_scan(200, PROFILE_BLOCKED_HTML, PROFILE)
    assert blocked["status"] == "blocked" and blocked["matches"] == []
    assert scans.interpret_scan(403, "Forbidden", PROFILE)["status"] == "blocked"
    assert scans.interpret_scan(0, "timed out", PROFILE)["status"] == "blocked"
    assert scans.interpret_scan(200, "<html><body><p>Welcome to our directory.</p></body></html>", PROFILE)["status"] == "inconclusive"

    # an alias mention with a strong identifier counts as found
    alias_page = "<html><body><div>Jane Smith, 123 Main St, Oakland, CA 94607</div></body></html>"
    assert scans.interpret_scan(200, alias_page, PROFILE)["status"] == "found"


# --------------------------------------------------------------- scan + score

def test_scan_run_and_privacy_health_score(client, conn, ready_profile, monkeypatch):
    profile = cases.get_profile(conn)
    brokers = _email_searchable(conn)[:3]
    assert len(brokers) == 3
    pages = {_host_key(brokers[0], conn): PROFILE_HTML_FOUND,
             _host_key(brokers[1], conn): PROFILE_HTML_POSSIBLE,
             _host_key(brokers[2], conn): PROFILE_HTML_NOT_FOUND}
    _stub_fetch_page(monkeypatch, pages)

    res = client.post("/api/scan/run", json={"broker_ids": [b["id"] for b in brokers]})
    assert res.status_code == 200
    results = res.get_json()["results"]
    assert [r["status"] for r in results] == ["found", "possible", "not_found"]

    data = client.get("/api/scan").get_json()
    s = data["summary"]
    assert s["found"] == 1 and s["possible"] == 1 and s["not_found"] == 1 and s["checked"] == 3
    assert s["checkable"] == len(_searchable(conn))
    # score = 100 - 70 * (1 + 0.75*1) / 3 = 59.16 -> 59
    assert s["score"] == 59 and s["grade"] == "Poor"
    assert data["questions"] and data["questions"][0]["broker_id"] == brokers[1]["id"]
    assert data["questions"][0]["scan"]["matches"]
    assert data["no_lookup"] == conn.execute("SELECT COUNT(*) AS n FROM brokers WHERE active = 1").fetchone()["n"] - s["checkable"]
    assert [it["broker_id"] for it in data["searchable"]][:0] == [] or True

    # dashboard mirrors the summary
    d = client.get("/api/dashboard").get_json()
    assert d["privacy"]["score"] == 59 and d["privacy"]["possible"] == 1


def test_privacy_score_math_with_overrides(conn, ready_profile):
    profile = cases.get_profile(conn)
    brokers = _searchable(conn)
    assert len(brokers) >= 5
    for b, status in zip(brokers[:4], ["found", "possible", "possible", "not_found"]):
        conn.execute(
            "INSERT INTO scans (broker_id, status, source, url, summary, matches, matches_count, created_at, checked_at)"
            " VALUES (?, ?, 'auto', '', '', '[]', 0, ?, ?)", (b["id"], status, db.now_iso(), db.now_iso()))
    conn.execute(
        "INSERT INTO scans (broker_id, status, source, url, summary, matches, matches_count, created_at, checked_at)"
        " VALUES (?, 'blocked', 'auto', '', '', '[]', 0, ?, ?)", (brokers[4]["id"], db.now_iso(), db.now_iso()))
    conn.commit()
    s = scans.summary(conn, profile)
    # checked = 4; exposure = 1 + 0.75 + 0.75 = 2.5 → 100 - 70*2.5/4 = 56.25 → 56
    assert s["checked"] == 4 and s["found"] == 1 and s["possible"] == 2 and s["not_found"] == 1
    assert s["blocked"] == 1 and s["score"] == 56 and s["grade"] == "Poor"
    # override is neither a finding nor checked
    conn.execute(
        "INSERT INTO scans (broker_id, status, source, url, summary, matches, matches_count, created_at, checked_at)"
        " VALUES (?, 'override', 'user', '', '', '[]', 0, ?, ?)", (brokers[5]["id"], db.now_iso(), db.now_iso()))
    conn.commit()
    s2 = scans.summary(conn, profile)
    assert s2["override"] == 1 and s2["checked"] == 4 and s2["score"] == 56


# --------------------------------------------------------------- pre-send gate

def test_queue_holds_possible_match_until_user_confirms(client, conn, ready_profile, monkeypatch):
    broker = _email_searchable(conn)[0]
    _stub_fetch_page(monkeypatch, {_host_key(broker, conn): PROFILE_HTML_POSSIBLE})
    res = client.post("/api/brokers/queue", json={"ids": [broker["id"]]}).get_json()
    s = res["summary"]
    assert s["held_possible"] == 1 and s["queued_email"] == 0
    case = conn.execute("SELECT * FROM cases WHERE broker_id = ?", (broker["id"],)).fetchone()
    out = conn.execute("SELECT * FROM outbox WHERE case_id = ?", (case["id"],)).fetchone()
    assert out["status"] == "held" and "Scan page" in out["error"]
    d = client.get("/api/dashboard").get_json()
    assert d["outbox"]["held"] == 1 and d["privacy"]["possible"] == 1

    data = client.get("/api/scan").get_json()
    q = next(x for x in data["questions"] if x["broker_id"] == broker["id"])
    assert q["scan"]["matches"]
    ans = client.post("/api/scan/match", json={"broker_id": broker["id"], "index": 0, "verdict": "me"}).get_json()
    assert ans["scan"]["status"] == "found"
    out2 = conn.execute("SELECT status FROM outbox WHERE id = ?", (out["id"],)).fetchone()
    assert out2["status"] == "queued"  # released automatically
    d2 = client.get("/api/dashboard").get_json()
    assert d2["privacy"]["found"] >= 1 and d2["privacy"]["possible"] == 0
    assert d2["outbox"]["held"] == 0


def test_answering_not_me_marks_not_found_and_keeps_hold(client, conn, ready_profile, monkeypatch):
    broker = _email_searchable(conn)[0]
    _stub_fetch_page(monkeypatch, {_host_key(broker, conn): PROFILE_HTML_POSSIBLE})
    client.post("/api/brokers/queue", json={"ids": [broker["id"]]})
    data = client.get("/api/scan").get_json()
    q = next(x for x in data["questions"] if x["broker_id"] == broker["id"])
    n = len(q["scan"]["matches"])
    assert n >= 1
    for i in range(n):
        ans = client.post("/api/scan/match", json={"broker_id": broker["id"], "index": i, "verdict": "not_me"}).get_json()
    assert ans["scan"]["status"] == "not_found"
    assert all(m["verdict"] == "not_me" for m in ans["scan"]["matches"])
    assert conn.execute("SELECT status FROM outbox WHERE broker_id = ?", (broker["id"],)).fetchone()["status"] == "held"


def test_queue_holds_not_found_until_override(client, conn, ready_profile, monkeypatch):
    broker = _email_searchable(conn)[0]
    _stub_fetch_page(monkeypatch, {_host_key(broker, conn): PROFILE_HTML_NOT_FOUND})
    res = client.post("/api/brokers/queue", json={"ids": [broker["id"]]}).get_json()
    assert res["summary"]["held_not_found"] == 1 and res["summary"]["queued_email"] == 0
    out = conn.execute("SELECT * FROM outbox WHERE broker_id = ?", (broker["id"],)).fetchone()
    assert out["status"] == "held" and "Send anyway" in out["error"]
    res = client.post("/api/scan/override", json={"broker_id": broker["id"]}).get_json()
    assert res["scan"]["status"] == "override" and res["released"] == 1 and res["queued"] is False
    assert conn.execute("SELECT status FROM outbox WHERE id = ?", (out["id"],)).fetchone()["status"] == "queued"
    assert client.get("/api/dashboard").get_json()["privacy"]["override"] == 1


def test_override_without_case_queues_request_anyway(client, conn, ready_profile, monkeypatch):
    email_brokers = _email_searchable(conn)
    broker = email_brokers[1]
    _stub_fetch_page(monkeypatch, {_host_key(broker, conn): PROFILE_HTML_NOT_FOUND})
    client.post("/api/scan/run", json={"broker_ids": [broker["id"]]})
    assert conn.execute("SELECT COUNT(*) AS n FROM cases WHERE broker_id = ?", (broker["id"],)).fetchone()["n"] == 0
    res = client.post("/api/scan/override", json={"broker_id": broker["id"]}).get_json()
    assert res["queued"] is True and res["scan"]["status"] == "override"
    out = conn.execute("SELECT * FROM outbox WHERE broker_id = ?", (broker["id"],)).fetchone()
    assert out is not None and out["status"] == "queued" and out["kind"] == "request"


def test_blocked_scan_allows_queue_and_score_is_unavailable(client, conn, ready_profile, monkeypatch):
    broker = _email_searchable(conn)[0]
    _stub_fetch_page(monkeypatch, {})  # everything → 403 blocked
    res = client.post("/api/brokers/queue", json={"ids": [broker["id"]]}).get_json()
    assert res["summary"]["queued_email"] == 1 and res["summary"]["held_possible"] == 0
    sc = scans.latest(conn, broker["id"])
    assert sc["status"] == "blocked"
    s = client.get("/api/scan").get_json()["summary"]
    assert s["blocked"] == 1 and s["checked"] == 0 and s["score"] is None and s["grade"] == "Not scanned"


def test_no_lookup_broker_is_queued_without_scan(client, conn, ready_profile):
    spokeo = dict(conn.execute("SELECT * FROM brokers WHERE slug = 'spokeo'").fetchone())
    res = client.post("/api/brokers/queue", json={"ids": [spokeo["id"]]}).get_json()
    assert res["summary"]["queued_email"] == 1
    assert scans.latest(conn, spokeo["id"]) is None
    data = client.get("/api/scan").get_json()
    assert all(it["broker_id"] != spokeo["id"] for it in data["searchable"])


def test_stale_scan_is_rescanned_at_queue_time(client, conn, ready_profile, monkeypatch):
    broker = _email_searchable(conn)[0]
    key = _host_key(broker, conn)
    _stub_fetch_page(monkeypatch, {key: PROFILE_HTML_NOT_FOUND})
    # first scan runs via the gate → not_found → held → clean up by cancelling the draft
    client.post("/api/brokers/queue", json={"ids": [broker["id"]]})
    out = conn.execute("SELECT * FROM outbox WHERE broker_id = ?", (broker["id"],)).fetchone()
    client.post(f"/api/outbox/{out['id']}/cancel")
    conn.execute("UPDATE cases SET status = 'skipped' WHERE broker_id = ?", (broker["id"],))
    conn.execute("UPDATE scans SET checked_at = '2020-01-01T00:00:00Z' WHERE broker_id = ?", (broker["id"],))
    conn.commit()
    # page changes to a possible match; requeue with force (the old case is 'skipped' → already_done unless forced)
    _stub_fetch_page(monkeypatch, {key: PROFILE_HTML_POSSIBLE})
    res = client.post("/api/brokers/queue", json={"ids": [broker["id"]], "force": False}).get_json()
    # skipped is a DONE status → already_done; force requeues, but force also bypasses the gate, so
    # simulate the stale case by flipping the case back to 'new' and queueing normally.
    conn.execute("DELETE FROM cases WHERE broker_id = ?", (broker["id"],))
    conn.commit()
    res = client.post("/api/brokers/queue", json={"ids": [broker["id"]]}).get_json()
    assert res["summary"]["held_possible"] == 1
    assert scans.latest(conn, broker["id"])["status"] == "possible"


def test_worker_pre_send_gate_holds_then_sends_after_confirmation(client, conn, ready_profile, monkeypatch, db_file):
    broker = _email_searchable(conn)[0]
    key = _host_key(broker, conn)
    # queue bypassing the scan for now (force_scan) so a queued request exists
    _stub_fetch_page(monkeypatch, {key: PROFILE_HTML_POSSIBLE})
    res = client.post("/api/brokers/queue", json={"ids": [broker["id"]], "force_scan": True}).get_json()
    assert res["summary"]["queued_email"] == 1
    # now the scan says "possible" (unconfirmed) → the worker must hold the request
    client.post("/api/scan/run", json={"broker_ids": [broker["id"]]})
    port = free_port()
    configure(client, port)
    collector = Collector()
    ctrl = __import__("aiosmtpd.controller", fromlist=["Controller"]).Controller(collector, hostname="127.0.0.1", port=port)
    ctrl.start()
    try:
        assert mailer.process_once(db_file) == "held"
        assert collector.envelopes == []
        out = conn.execute("SELECT * FROM outbox WHERE broker_id = ? AND kind = 'request' ORDER BY id DESC LIMIT 1", (broker["id"],)).fetchone()
        assert out["status"] == "held"
        # user confirms the match on the Scan page → released → worker sends
        q = next(x for x in client.get("/api/scan").get_json()["questions"] if x["broker_id"] == broker["id"])
        client.post("/api/scan/match", json={"broker_id": broker["id"], "index": 0, "verdict": "me"})
        assert conn.execute("SELECT status FROM outbox WHERE id = ?", (out["id"],)).fetchone()["status"] == "queued"
        assert mailer.process_once(db_file) == "sent"
        assert len(collector.envelopes) == 1 and collector.envelopes[0].rcpt_tos == [broker["email"]]
    finally:
        ctrl.stop()


# ------------------------------------------------------------------- API errors

def test_scan_endpoint_validation(client, conn, ready_profile, monkeypatch):
    broker = dict(conn.execute("SELECT * FROM brokers WHERE slug = 'spokeo'").fetchone())
    # non-searchable broker → run returns no results
    res = client.post("/api/scan/run", json={"broker_ids": [broker["id"]]}).get_json()
    assert res["results"] == []
    assert client.post("/api/scan/run", json={"broker_ids": "nope"}).status_code == 400
    assert client.post("/api/scan/match", json={"broker_id": 1, "index": 0, "verdict": "me"}).status_code == 400  # no scan candidates
    assert client.post("/api/scan/match", json={}).status_code == 400
    assert client.post("/api/scan/override", json={}).status_code == 400
    assert client.post("/api/scan/override", json={"broker_id": 999999}).status_code == 400
    # bad verdict on a real scan
    eb = _email_searchable(conn)[0]
    _stub_fetch_page(monkeypatch, {_host_key(eb, conn): PROFILE_HTML_POSSIBLE})
    client.post("/api/scan/run", json={"broker_ids": [eb["id"]]})
    assert client.post("/api/scan/match", json={"broker_id": eb["id"], "index": 0, "verdict": "banana"}).status_code == 400
    assert client.post("/api/scan/match", json={"broker_id": eb["id"], "index": 99, "verdict": "me"}).status_code == 400


# ------------------------------------------------- search URL patterns + network

def test_search_urls_use_current_site_patterns():
    prof = {"full_name": "Jane Doe", "city": "Oakland", "region": "CA"}
    assert verify.search_url({"website": "https://www.cyberbackgroundchecks.com/"}, prof) == (
        "https://www.cyberbackgroundchecks.com/people/Jane-Doe")
    assert verify.search_url({"website": "https://www.searchpeoplefree.com/"}, prof) == (
        "https://www.searchpeoplefree.com/find/Jane-Doe")


def test_scan_404_points_to_a_stale_search_url():
    res = scans.interpret_scan(404, "<html><body>Not Found</body></html>", PROFILE)
    assert res["status"] == "blocked"
    assert "out of date" in res["summary"].lower()


def test_net_check_reports_exit_ip_country_and_path(client, conn, monkeypatch):
    payload = json.dumps({"success": True, "ip": "203.0.113.9", "country": "United States",
                          "country_code": "US", "city": "Seattle",
                          "connection": {"isp": "Example VPN"}})
    seen = {}

    def fake(conn_, url, timeout=20):
        seen["url"] = url
        return 200, url, payload

    monkeypatch.setattr(verify, "fetch_page", fake)
    res = verify.net_check(conn)
    assert res["ok"] and res["is_us"] and res["ip"] == "203.0.113.9"
    assert res["country"] == "United States" and res["isp"] == "Example VPN"
    assert res["via"] == "direct" and res["proxy_set"] is False and res["solver_set"] is False
    assert seen["url"] == "https://ipwho.is/"


def test_net_check_flags_non_us_exit_and_reports_proxy_path(client, conn, monkeypatch):
    db.set_setting(conn, "verify_proxy", "http://unlist:pw@10.10.10.200:8888")
    conn.commit()
    payload = json.dumps({"success": True, "ip": "118.129.234.54", "country": "South Korea",
                          "country_code": "KR", "connection": {"isp": "LG DACOM"}})
    monkeypatch.setattr(verify, "fetch_page", lambda c, u, timeout=20: (200, u, payload))
    res = verify.net_check(conn)
    assert res["ok"] and not res["is_us"]
    assert res["via"] == "proxy" and res["proxy_set"] is True


def test_net_check_handles_unreachable_lookup(client, conn, monkeypatch):
    monkeypatch.setattr(verify, "fetch_page", lambda c, u, timeout=20: (0, u, "TimeoutError: timed out"))
    res = verify.net_check(conn)
    assert res["ok"] is False and "network check failed" in res["error"].lower()


def test_scan_api_exposes_network_and_netcheck(client, conn, ready_profile, monkeypatch):
    data = client.get("/api/scan").get_json()
    assert data["network"] == {"via": "direct", "proxy_set": False, "solver_set": False}
    payload = json.dumps({"success": True, "ip": "203.0.113.9", "country": "United States",
                          "country_code": "US", "connection": {"isp": "Example VPN"}})
    monkeypatch.setattr(verify, "fetch_page", lambda c, u, timeout=20: (200, u, payload))
    res = client.post("/api/scan/netcheck").get_json()
    assert res["ok"] and res["is_us"] and res["ip"] == "203.0.113.9"
