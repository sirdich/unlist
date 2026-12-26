"""Removal verification: scheduled re-checks after a removal confirmation."""
import email
import io
import json
import urllib.error
from datetime import date, timedelta

import pytest

from unlist import cases, db, inbox, verify
from unlist.web import create_app

REAL_FETCH = verify._fetch  # the autouse offline fixture stubs verify._fetch; the redirect tests exercise the real one


def _template_brokers(conn, profile, n=4):
    out = []
    for row in conn.execute("SELECT * FROM brokers WHERE active = 1 ORDER BY id").fetchall():
        b = dict(row)
        if verify.search_url(b, profile):
            out.append(b)
        if len(out) >= n:
            break
    assert len(out) == n, "seed should contain brokers with public search templates"
    return out


def _queue_and_remove(client, conn, broker):
    client.post("/api/brokers/queue", json={"ids": [broker["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (broker["id"],)).fetchone()["id"]
    res = client.post(f"/api/cases/{case_id}/status", json={"status": "removed", "note": "broker confirmed"})
    assert res.status_code == 200
    return case_id


# ------------------------------------------------------------------ building

def test_search_url_templates(ready_profile, conn):
    row = conn.execute("SELECT * FROM brokers WHERE lower(website) LIKE '%whitepages.com%' LIMIT 1").fetchone()
    wb = dict(row)
    p = cases.get_profile(conn)  # Jane A. Doe, Oakland CA
    url = verify.search_url(wb, p)
    # The exact path depends on the template, but must include the name and location
    assert url.startswith("https://www.whitepages.com/name/Jane-Doe/")
    assert "Oakland" in url and url.endswith("-CA")
    assert " " not in url
    # template rendering for a known domain
    fake = {"website": "https://www.fastpeoplesearch.com"}
    assert verify.search_url(fake, p) == (
        "https://www.fastpeoplesearch.com/results?name=Jane-Doe&citystatezip=Oakland%2C+CA")
    assert verify.search_url({"website": "https://thatsthem.com"}, p) == (
        "https://thatsthem.com/search?name=Jane+Doe&city=Oakland&state=CA")
    # unknown broker / incomplete name → no automated URL
    assert verify.search_url({"website": "https://www.spokeo.com"}, p) == ""
    assert verify.search_url(fake, {**p, "full_name": "Jane"}) == ""


@pytest.mark.parametrize("http_status,body,expected", [
    (403, "blocked", "blocked"),
    (429, "slow down", "blocked"),
    (0, "timed out", "blocked"),
    (500, "error", "blocked"),
    (200, "<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>", "blocked"),
    (200, "<html><body>Attention Required! | Cloudflare</body></html>", "blocked"),
    (200, "<html><body><h1>Search results</h1><p>Sorry, no results found for Jane Doe.</p></body></html>", "absent"),
    (200, "<html><body><p>We couldn't find any records for Jane Doe. No results.</p></body></html>", "absent"),
    (200, "<html><title>Jane Doe, Oakland CA</title><body><div>Jane Doe 55 Oak St Oakland CA</div>"
          "<div>Jane Doe 12 Pine St Oakland CA</div></body></html>", "still_listed"),
    (200, "<html><body><p>About our services and pricing.</p></body></html>", "inconclusive"),
])
def test_interpret_page(http_status, body, expected):
    status, note = verify.interpret_page(http_status, body, "Jane", "Doe")
    assert status == expected and note


# ---------------------------------------------------------------- scheduling

def test_removal_confirmation_schedules_a_check(client, conn, ready_profile):
    prof = cases.get_profile(conn)
    broker = _template_brokers(conn, prof, 1)[0]
    case_id = _queue_and_remove(client, conn, broker)
    v = verify.latest(conn, case_id)
    assert v is not None and v["status"] == "pending" and v["method"] == "automated"
    assert v["due_at"] == (date.today() + timedelta(days=7)).isoformat()
    assert verify.search_url(broker, prof) in v["url"]
    # only one row even if called again (idempotent)
    verify.schedule_after_removal(conn, case_id)
    conn.commit()
    assert conn.execute("SELECT COUNT(*) AS n FROM verifications WHERE case_id = ?", (case_id,)).fetchone()["n"] == 1
    d = client.get("/api/dashboard").get_json()
    assert d["verification"]["pending"] == 1 and d["verification"]["removed_cases"] == 1
    # case detail carries the verification
    detail = client.get(f"/api/cases/{case_id}").get_json()
    assert detail["verification"]["status"] == "pending"


def test_removal_reply_schedules_a_check(client, conn, ready_profile):
    prof = cases.get_profile(conn)
    broker = _template_brokers(conn, prof, 1)[0]
    client.post("/api/brokers/queue", json={"ids": [broker["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (broker["id"],)).fetchone()["id"]
    client.post(f"/api/cases/{case_id}/status", json={"status": "sent"})
    res = inbox.record_reply(conn, case_id=case_id, subject="Re: your request",
                             body="Your personal information has been removed from our website.",
                             from_addr=broker["email"], message_id="<removed-1@x>")
    conn.commit()
    assert res["status"] == "removed"
    v = verify.latest(conn, case_id)
    assert v and v["status"] == "pending" and v["due_at"] == (date.today() + timedelta(days=7)).isoformat()


def test_broker_without_public_lookup_is_confirmed_in_writing(client, conn, ready_profile):
    broker = dict(conn.execute("SELECT * FROM brokers WHERE slug = 'spokeo'").fetchone())
    case_id = _queue_and_remove(client, conn, broker)
    v = verify.latest(conn, case_id)
    assert v["status"] == "confirmed" and v["method"] == "broker_confirmation" and v["checked_at"]
    d = client.get("/api/dashboard").get_json()
    assert d["verification"]["confirmed"] == 1 and d["verification"]["pending"] == 0


def test_verify_delay_setting_is_used_and_clamped(client, conn, ready_profile):
    s = client.put("/api/settings", json={"verify_delay_days": 0}).get_json()["settings"]
    assert s["verify_delay_days"] == 0
    prof = cases.get_profile(conn)
    broker = _template_brokers(conn, prof, 1)[0]
    case_id = _queue_and_remove(client, conn, broker)
    assert verify.latest(conn, case_id)["due_at"] == date.today().isoformat()
    assert client.put("/api/settings", json={"verify_delay_days": 500}).get_json()["settings"]["verify_delay_days"] == 60
    assert client.put("/api/settings", json={"verify_delay_days": -3}).get_json()["settings"]["verify_delay_days"] == 0


def test_startup_schedules_removed_cases_that_have_no_verification(client, conn, ready_profile, db_file):
    prof = cases.get_profile(conn)
    broker = _template_brokers(conn, prof, 1)[0]
    client.post("/api/brokers/queue", json={"ids": [broker["id"]]})
    case_id = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (broker["id"],)).fetchone()["id"]
    # simulate a case removed before this feature existed
    conn.execute("UPDATE cases SET status = 'removed' WHERE id = ?", (case_id,))
    conn.execute("DELETE FROM verifications WHERE case_id = ?", (case_id,))
    conn.commit()
    create_app(db_file=db_file, start_worker_thread=False)
    v = verify.latest(conn, case_id)
    assert v is not None and v["status"] == "pending"


# -------------------------------------------------------------------- checks

def test_automated_check_outcomes(client, conn, ready_profile, monkeypatch):
    prof = cases.get_profile(conn)
    brokers = _template_brokers(conn, prof, 3)

    # 1) absent
    case_absent = _queue_and_remove(client, conn, brokers[0])
    monkeypatch.setattr(verify, "_fetch", lambda url, timeout=20: (
        200, url, "<html><body><h1>Search results</h1><p>No results found for Jane Doe.</p></body></html>"))
    res = client.post(f"/api/cases/{case_absent}/verify", json={"mode": "auto"}).get_json()
    assert res["verification"]["status"] == "absent" and res["verification"]["method"] == "automated"
    assert res["case"]["status"] == "removed"
    assert res["case"]["verification"]["status"] == "absent"
    assert res["dashboard"]["verification"]["absent"] == 1

    # 2) still listed → case reopened as action_needed with a note
    case_listed = _queue_and_remove(client, conn, brokers[1])
    monkeypatch.setattr(verify, "_fetch", lambda url, timeout=20: (
        200, url, "<html><title>Jane Doe, Oakland CA</title><body>"
                  "<div>Jane Doe, 55 Oak St, Oakland CA</div><div>Jane Doe, 12 Pine St, Oakland CA</div></body></html>"))
    res = client.post(f"/api/cases/{case_listed}/verify", json={"mode": "auto"}).get_json()
    assert res["verification"]["status"] == "still_listed"
    assert res["case"]["status"] == "action_needed"
    notes = [m["body"] for m in res["case"]["messages"] if m["kind"] == "note"]
    assert any("still appears" in n for n in notes)
    assert any(a["case_id"] == case_listed for a in res["dashboard"]["attention"])

    # 3) bot wall → blocked, case stays removed
    case_blocked = _queue_and_remove(client, conn, brokers[2])
    monkeypatch.setattr(verify, "_fetch", lambda url, timeout=20: (403, url, "Attention Required! | Cloudflare"))
    res = client.post(f"/api/cases/{case_blocked}/verify", json={"mode": "auto"}).get_json()
    assert res["verification"]["status"] == "blocked"
    assert res["case"]["status"] == "removed"
    assert res["dashboard"]["verification"]["blocked"] == 1


def test_manual_check_recording_and_reopen(client, conn, ready_profile):
    prof = cases.get_profile(conn)
    brokers = _template_brokers(conn, prof, 2)
    case_ok = _queue_and_remove(client, conn, brokers[0])
    res = client.post(f"/api/cases/{case_ok}/verify", json={"mode": "absent", "note": "checked at 10:00"}).get_json()
    assert res["verification"]["status"] == "absent" and res["verification"]["method"] == "manual"
    assert res["verification"]["note"] == "checked at 10:00"
    assert res["case"]["status"] == "removed"

    case_bad = _queue_and_remove(client, conn, brokers[1])
    res = client.post(f"/api/cases/{case_bad}/verify", json={"mode": "still_listed"}).get_json()
    assert res["verification"]["status"] == "still_listed" and res["verification"]["method"] == "manual"
    assert res["case"]["status"] == "action_needed"

    assert client.post(f"/api/cases/{case_bad}/verify", json={"mode": "banana"}).status_code == 400
    assert client.post("/api/cases/999999/verify", json={"mode": "auto"}).status_code == 400


def test_due_checks_are_processed_by_the_worker_hook(client, conn, ready_profile, db_file, monkeypatch):
    prof = cases.get_profile(conn)
    broker = _template_brokers(conn, prof, 1)[0]
    case_id = _queue_and_remove(client, conn, broker)
    # not due yet (default 7 days) → idle, nothing fetched
    monkeypatch.setattr(verify, "_fetch", lambda url, timeout=20: (_ for _ in ()).throw(AssertionError("should not fetch")))
    assert verify.process_due_one(db_file) == "idle"
    # make it due and let the worker hook run the check
    conn.execute("UPDATE verifications SET due_at = ? WHERE case_id = ? AND status = 'pending'",
                 (date.today().isoformat(), case_id))
    conn.commit()
    monkeypatch.setattr(verify, "_fetch", lambda url, timeout=20: (
        200, url, "<html><body><p>No results found for Jane Doe.</p></body></html>"))
    assert verify.process_due_one(db_file) == "checked"
    v = verify.latest(conn, case_id)
    assert v["status"] == "absent" and v["checked_at"]
    assert verify.process_due_one(db_file) == "idle"


def test_manual_needed_when_no_template(client, conn, ready_profile):
    broker = dict(conn.execute("SELECT * FROM brokers WHERE slug = 'spokeo'").fetchone())
    case_id = _queue_and_remove(client, conn, broker)
    res = client.post(f"/api/cases/{case_id}/verify", json={"mode": "auto"}).get_json()
    assert res["verification"]["status"] == "manual_needed"
    assert res["verification"]["url"]  # falls back to the broker's site/opt-out page
    assert res["case"]["status"] == "removed"


# ------------------------------------------------- network options / solvers

def test_verification_network_settings_hidden_and_normalized(client, conn, ready_profile):
    s = client.put("/api/settings", json={
        "verify_proxy": "socks5://u:p@us-host:1080", "verify_solver_url": "flaresolverr:8191/"}).get_json()["settings"]
    assert s["verify_proxy"] == "" and s["verify_proxy_set"] is True  # proxy may hold credentials → hidden
    assert s["verify_solver_url"] == "http://flaresolverr:8191"
    assert verify.net_options(conn) == {"proxy": "socks5://u:p@us-host:1080", "solver": "http://flaresolverr:8191"}
    # a blank proxy field keeps the stored value
    s = client.put("/api/settings", json={"verify_proxy": ""}).get_json()["settings"]
    assert db.get_setting(conn, "verify_proxy") == "socks5://u:p@us-host:1080"
    assert "socks5://u:p" not in json.dumps(client.get("/api/state").get_json())


def test_env_fallbacks_for_verify_proxy_and_solver(conn, ready_profile, monkeypatch):
    monkeypatch.setenv("UNLIST_VERIFY_PROXY", "http://env-proxy:8080")
    monkeypatch.setenv("UNLIST_VERIFY_SOLVER", "http://byparr:8191/")
    assert verify.net_options(conn) == {"proxy": "http://env-proxy:8080", "solver": "http://byparr:8191"}


def test_solver_fetch_protocol(monkeypatch):
    captured = {}

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def read(self):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        captured["timeout"] = timeout
        return FakeResp(json.dumps({"status": "ok", "solution": {
            "status": 200, "url": "https://x.test/final",
            "response": "<html><body>No results found for Jane Doe.</body></html>"}}).encode())

    monkeypatch.setattr(verify.urllib.request, "urlopen", fake_urlopen)
    status, final, body = verify._solver_fetch("http://flaresolverr:8191", "https://x.test/search?q=Jane")
    assert captured["url"] == "http://flaresolverr:8191/v1"
    assert captured["body"] == {"cmd": "request.get", "url": "https://x.test/search?q=Jane", "maxTimeout": 70000}
    assert status == 200 and final == "https://x.test/final" and "No results" in body

    monkeypatch.setattr(verify.urllib.request, "urlopen", lambda req, timeout=0: FakeResp(
        json.dumps({"status": "error", "message": "Challenge not solved"}).encode()))
    status, _, body = verify._solver_fetch("http://flaresolverr:8191", "https://x.test/q")
    assert status == 0 and "Challenge not solved" in body

    def boom(req, timeout=0):
        raise OSError("connection refused")

    monkeypatch.setattr(verify.urllib.request, "urlopen", boom)
    status, _, body = verify._solver_fetch("http://flaresolverr:8191", "https://x.test/q")
    assert status == 0 and "solver request failed" in body


def test_check_case_uses_solver_then_proxy(client, conn, ready_profile, monkeypatch):
    prof = cases.get_profile(conn)
    brokers = _template_brokers(conn, prof, 2)

    # 1) solver configured → _solver_fetch is used and _fetch is never called
    client.put("/api/settings", json={"verify_solver_url": "http://flaresolverr:8191", "verify_proxy": ""})
    seen = {}

    def fake_solver(solver, url, timeout=70):
        seen["solver"] = solver
        return 200, url, "<html><body>No results found for Jane Doe.</body></html>"

    monkeypatch.setattr(verify, "_solver_fetch", fake_solver)
    monkeypatch.setattr(verify, "_fetch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("_fetch must not be used with a solver")))
    case1 = _queue_and_remove(client, conn, brokers[0])
    res = client.post(f"/api/cases/{case1}/verify", json={"mode": "auto"}).get_json()
    assert res["verification"]["status"] == "absent" and seen["solver"] == "http://flaresolverr:8191"

    # 2) no solver, proxy set → _fetch receives the proxy argument
    client.put("/api/settings", json={"verify_solver_url": "", "verify_proxy": "socks5://u:p@us-host:1080"})
    case2 = _queue_and_remove(client, conn, brokers[1])
    seen2 = {}

    def fake_fetch(url, timeout=20, proxy=""):
        seen2.update({"proxy": proxy, "url": url})
        return 200, url, ("<html><title>Jane Doe, Oakland</title><body>"
                          "<div>Jane Doe, 1 A St, Oakland</div><div>Jane Doe, 2 B St, Oakland</div></body></html>")

    monkeypatch.setattr(verify, "_fetch", fake_fetch)
    res = client.post(f"/api/cases/{case2}/verify", json={"mode": "auto"}).get_json()
    assert seen2["proxy"] == "socks5://u:p@us-host:1080" and seen2["url"].startswith("https://")
    assert res["verification"]["status"] == "still_listed"


# ----------------------------------------------------- redirect / SSRF guards

def _msg(**headers):
    m = email.message.Message()
    for k, v in headers.items():
        m[k] = v
    return m


def test_check_url_blocks_metadata_link_local_private_and_non_http(monkeypatch):
    for url in ("http://169.254.169.254/latest/meta-data/", "http://100.100.100.200/latest/",
                "http://metadata.google.internal/computeMetadata/v1/", "http://metadata.goog/x",
                "http://[fd00:ec2::254]/latest/", "http://[::1]/", "http://127.0.0.1:8787/api/state",
                "http://10.0.0.5/", "http://192.168.1.10/", "http://172.16.0.1/", "http://0.0.0.0/",
                "file:///etc/passwd", "gopher://example.com/", "ftp://example.com/", "http:///x"):
        with pytest.raises(ValueError):
            verify._check_url(url)
    # a hostname that resolves to a link-local / metadata address is refused too
    monkeypatch.setattr(verify, "_resolve_ips", lambda host: ["169.254.169.254"])
    with pytest.raises(ValueError, match="non-public"):
        verify._check_url("https://www.fastpeoplesearch.com/results?name=x")
    with pytest.raises(ValueError, match="metadata"):
        verify._check_url("https://metadata.google.internal/")
    # a public host passes
    monkeypatch.setattr(verify, "_resolve_ips", lambda host: ["93.184.216.34"])
    assert verify._check_url("https://www.fastpeoplesearch.com/results?name=x") == "www.fastpeoplesearch.com"


def _fake_response(status, url, body="", headers=None):
    class R:
        def __init__(self):
            self.status_code = status
            self.url = url
            self.status = status
            self._url = url
            self.text = body
            self.headers = _msg(**(headers or {}))
            self._b = body.encode()

        def read(self, n=-1):
            b = self._b
            return b
        def geturl(self):
            return self._url

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    return R()


def _install_urllib_routes(monkeypatch, routes):
    """routes: url -> (status, body, headers). Redirects are raised like urllib does."""
    calls = []

    class Opener:
        def open(self, req, timeout=0):
            url = req.full_url
            calls.append(url)
            status, body, headers = routes[url]
            if status in (301, 302, 303, 307, 308):
                raise urllib.error.HTTPError(url, status, "redirect", _msg(**headers), io.BytesIO(b""))
            return _fake_response(status, url, body, headers)

    monkeypatch.setattr(verify.urllib.request, "build_opener", lambda *handlers: Opener())
    # offline: every name resolves to a public address; literal IPs keep the real check
    monkeypatch.setattr(verify, "_resolve_ips", lambda host: ["93.184.216.34"] if not host[0].isdigit() and ":" not in host
                        else ["169.254.169.254"] if host == "metadata.google.internal" else [host])
    return calls


def test_fetch_blocks_redirect_to_cloud_metadata_urllib_path(monkeypatch):
    calls = _install_urllib_routes(monkeypatch, {
        "https://search.example/people?q=x": (302, "", {"Location": "http://169.254.169.254/latest/meta-data/"}),
    })
    status, final, body = REAL_FETCH("https://search.example/people?q=x")
    assert status == 0 and "blocked redirect" in body and "169.254.169.254" in body
    assert calls == ["https://search.example/people?q=x"]  # the metadata URL was never requested
    for target in ("http://100.100.100.200/", "http://[fd00:ec2::254]/", "http://metadata.google.internal/",
                   "http://127.0.0.1:8787/api/state", "file:///etc/passwd"):
        _install_urllib_routes(monkeypatch, {"https://search.example/": (302, "", {"Location": target})})
        status, _f, body = REAL_FETCH("https://search.example/")
        assert status == 0 and "blocked" in body, target


def test_fetch_follows_safe_redirects_and_caps_hops_urllib_path(monkeypatch):
    routes = {
        "https://search.example/a": (301, "", {"Location": "https://www.search.example/b"}),
        "https://www.search.example/b": (302, "", {"Location": "/c?x=1"}),
        "https://www.search.example/c?x=1": (200, "<html>results</html>", {}),
    }
    calls = _install_urllib_routes(monkeypatch, routes)
    status, final, body = REAL_FETCH("https://search.example/a")
    assert (status, final, body) == (200, "https://www.search.example/c?x=1", "<html>results</html>")
    assert len(calls) == 3
    # relative Location resolved against the current URL; a loop stops at MAX_REDIRECTS
    loop = {f"https://h{i}.example/": (302, "", {"Location": f"https://h{i + 1}.example/"}) for i in range(8)}
    _install_urllib_routes(monkeypatch, loop)
    status, _f, body = REAL_FETCH("https://h0.example/")
    assert status == 0 and "too many redirects" in body
    # a non-redirect error status is returned as before (403 challenge page)
    _install_urllib_routes(monkeypatch, {"https://search.example/403": (403, "Just a moment...", {})})
    assert REAL_FETCH("https://search.example/403") == (403, "https://search.example/403", "Just a moment...")
    # a redirect to a private/link-local host is blocked even mid-chain
    mid = {"https://a.example/": (302, "", {"Location": "https://b.example/"}),
          "https://b.example/": (302, "", {"Location": "http://169.254.169.254/creds"})}
    calls = _install_urllib_routes(monkeypatch, mid)
    status, _f, body = REAL_FETCH("https://a.example/")
    assert status == 0 and "blocked redirect" in body and len(calls) == 2
    # the direct target itself is refused before any request
    blocked = _install_urllib_routes(monkeypatch, {})
    monkeypatch.setattr(verify, "_check_url", lambda url: (_ for _ in ()).throw(ValueError("host metadata.google.internal is a metadata address")))
    assert REAL_FETCH("http://metadata.google.internal/")[2] == "blocked: host metadata.google.internal is a metadata address"
    assert blocked == []


def test_fetch_blocks_metadata_redirect_curl_cffi_path(monkeypatch):
    """The curl_cffi path (Docker "net" extra) must not follow redirects itself."""
    import sys
    import types

    requests = types.ModuleType("curl_cffi.requests")
    requests.__dict__["__name__"] = "curl_cffi.requests"
    gets = []

    def fake_get(url, **kwargs):
        gets.append((url, kwargs))
        if url == "https://search.example/":
            return _fake_response(302, url, "", {"Location": "http://169.254.169.254/latest/"})
        if url == "https://ok.example/":
            return _fake_response(200, "https://www.ok.example/final", "done", {})
        raise AssertionError(f"unexpected request {url}")

    requests.get = fake_get
    monkeypatch.setitem(sys.modules, "curl_cffi", types.ModuleType("curl_cffi"))
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", requests)
    monkeypatch.setattr(verify, "_resolve_ips", lambda host: ["93.184.216.34"] if not host[0].isdigit() and ":" not in host else [host.strip("[]")])
    status, _f, body = REAL_FETCH("https://search.example/")
    assert status == 0 and "blocked redirect" in body
    assert [u for u, _k in gets] == ["https://search.example/"]  # never fetched the metadata URL
    assert gets[0][1]["allow_redirects"] is False  # redirects are validated hop by hop instead
    status, final, body = REAL_FETCH("https://ok.example/")
    assert (status, final, body) == (200, "https://www.ok.example/final", "done")


def test_initial_url_is_blocked_before_any_request(monkeypatch):
    for url in ("http://169.254.169.254/", "http://[fd00:ec2::254]/", "http://127.0.0.1:8787/", "file:///etc/passwd"):
        status, _f, body = REAL_FETCH(url)
        assert status == 0 and body.startswith("blocked:"), url
