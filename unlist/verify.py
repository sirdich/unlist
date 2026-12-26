"""Verify that a broker really removed the data after it confirmed removal.

When a case becomes `removed` (usually from a broker's confirmation email), a
verification is recorded:

* people-search brokers with a known public search URL get a **scheduled check**
  (`pending`, due `verify_delay_days` after the confirmation). When it is due
  the background worker fetches the broker's public search page for the
  person's name and records the outcome: `absent` (looks removed) or
  `still_listed` (reopens the case as `action_needed`).
* most people-search sites sit behind Cloudflare / WAF bot checks, so an
  automated fetch is often answered with HTTP 403 / a challenge page → the
  result is `blocked`, and the UI offers the prepared search link plus
  one-click "not listed" / "still listed" buttons for a manual check.
* brokers with no public search listing (marketing data brokers, etc.) are
  recorded as `confirmed` — the broker's written confirmation is the evidence.

This is a best-effort signal, not proof: search-page parsing is heuristic and
a block is not a finding. Never treat `blocked`/`inconclusive` as removed.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from . import db

# Public search URL templates, keyed by broker domain (suffix match). Only
# patterns that answered as real search pages (not 404) when built.
SEARCH_TEMPLATES: dict[str, str] = {
    "fastpeoplesearch.com": "https://www.fastpeoplesearch.com/results?name={name_dash}&citystatezip={citystate_plus}",
    "truepeoplesearch.com": "https://www.truepeoplesearch.com/results?name={name_dash}&citystatezip={citystate_plus}",
    "thatsthem.com": "https://thatsthem.com/search?name={name_plus}&city={city_plus}&state={state}",
    "cyberbackgroundchecks.com": "https://www.cyberbackgroundchecks.com/people/{name_dash}",
    "usphonebook.com": "https://www.usphonebook.com/search?name={name_dash}&city={citystate_plus}",
    "nuwber.com": "https://nuwber.com/search?name={name_plus}&location={citystate_plus}",
    "whitepages.com": "https://www.whitepages.com/name/{name_dash}/{city_dash}-{state}",
    "radaris.com": "https://radaris.com/p/{name_dash}/{city_dash}-{state}/",
    "searchpeoplefree.com": "https://www.searchpeoplefree.com/find/{name_dash}",
    "peoplefinders.com": "https://www.peoplefinders.com/people/{name_dash}/{state}/{city_dash}",
    "ussearch.com": "https://www.ussearch.com/people/{name_dash}/{city_dash}-{state}",
}

STATUSES = ("pending", "confirmed", "absent", "still_listed", "blocked", "manual_needed", "inconclusive")

_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/131.0 Safari/537.36")
_CHALLENGE_MARKERS = (
    "just a moment", "attention required", "checking your browser", "cf-chl",
    "captcha", "security challenge", "access denied",
    "request could not be satisfied", "enable javascript and cookies",
    "verify you are human", "are you a robot", "ddos-guard",
)
_NO_RESULTS = (
    "no results", "no records found", "we couldn't find", "couldn't find any",
    "did not find", "no matches", "no people found", "0 results", "no listings",
)
_TAG_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.S | re.I)


# --------------------------------------------------------------------------
# Search URL building
# --------------------------------------------------------------------------

def _name_parts(profile: dict) -> tuple[str, str]:
    tokens = [t for t in re.split(r"\s+", (profile.get("full_name") or "").strip()) if t]
    if not tokens:
        return "", ""
    return tokens[0], (tokens[-1] if len(tokens) > 1 else "")


def _broker_host(broker: dict) -> str:
    for field in ("website", "opt_out_url", "privacy_url"):
        value = (broker.get(field) or "").strip().lower()
        if not value:
            continue
        try:
            host = urllib.parse.urlsplit(value if "//" in value else "//" + value).hostname or ""
        except ValueError:
            continue
        host = host[4:] if host.startswith("www.") else host
        if host:
            return host
    return ""


def search_url(broker: dict, profile: dict) -> str:
    """Prepared public-search URL for this broker + person, or "" if unknown."""
    first, last = _name_parts(profile)
    if not first or not last or not _broker_host(broker):
        return ""
    template = ""
    host = _broker_host(broker)
    for domain, tpl in SEARCH_TEMPLATES.items():
        if host == domain or host.endswith("." + domain):
            template = tpl
            break
    if not template:
        return ""
    city = (profile.get("city") or "").strip()
    state = (profile.get("region") or "").strip()
    citystate = f"{city}, {state}" if city and state else (city or state)
    values = {
        "name_dash": urllib.parse.quote(f"{first}-{last}"),
        "name_plus": urllib.parse.quote_plus(f"{first} {last}"),
        "city_plus": urllib.parse.quote_plus(city),
        "city_dash": urllib.parse.quote(city.title()),
        "citystate_plus": urllib.parse.quote_plus(citystate),
        "state": urllib.parse.quote(state),
    }
    return template.format(**values)


# --------------------------------------------------------------------------
# Page evaluation
# --------------------------------------------------------------------------

def _visible_text(html: str) -> str:
    text = _TAG_RE.sub(" ", html or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&#39;", "'")
            .replace("&quot;", '"'))
    return re.sub(r"\s+", " ", text).strip().lower()


def net_options(conn) -> dict:
    """Optional network overrides for automated checks (never used for mail).

    verify_proxy       HTTP/SOCKS proxy URL, e.g. a US egress so people-search
                       sites don't block/geo-block the check. Env: UNLIST_VERIFY_PROXY
    verify_solver_url  FlareSolverr / Byparr base URL for headless-browser JS
                       challenges. Env: UNLIST_VERIFY_SOLVER
    """
    proxy = db.get_setting(conn, "verify_proxy", "") or os.environ.get("UNLIST_VERIFY_PROXY", "") or ""
    solver = db.get_setting(conn, "verify_solver_url", "") or os.environ.get("UNLIST_VERIFY_SOLVER", "") or ""
    return {"proxy": str(proxy).strip(), "solver": str(solver).strip().rstrip("/")}


def _resolve_ips(host: str) -> list[str]:
    """All addresses a host name resolves to (literal IPs resolve to themselves)."""
    try:
        return [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        pass
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    except (OSError, ValueError):
        return []


METADATA_HOSTS = {"metadata.google.internal", "metadata.goog"}
MAX_REDIRECTS = 5
_REDIRECT_CODES = (301, 302, 303, 307, 308)


def _ip_blocked(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return not addr.is_global or str(addr) in ("100.100.100.200", "fd00:ec2::254")


def _check_url(url: str) -> str:
    """Reject anything that is not an http(s) URL on a public host; returns the host.

    Blocks non-http schemes (file://, gopher://, ...), loopback, link-local
    (169.254.169.254 cloud metadata), unique-local (fd00:ec2::254), private
    ranges and the metadata host names — on every redirect hop, not just the
    first URL. Raises ValueError with the reason.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"scheme {parsed.scheme or '(none)'} not allowed")
    host = (parsed.hostname or "").strip("[]").lower()
    if not host:
        raise ValueError("missing host")
    if host in METADATA_HOSTS or host.endswith(".internal"):
        raise ValueError(f"host {host} is a metadata address")
    ips = _resolve_ips(host)
    if not ips:
        raise ValueError(f"host {host} does not resolve")
    for ip in ips:
        if _ip_blocked(ip):
            raise ValueError(f"host {host} resolves to a non-public address ({ip})")
    return host


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # 3xx surfaces as HTTPError; _fetch validates the Location itself


def _fetch(url: str, timeout: int = 20, proxy: str = "") -> tuple[int, str, str]:
    """GET a search page, following at most MAX_REDIRECTS http(s) hops on public hosts.

    Returns (http_status, final_url, body); status 0 on network error or a
    blocked redirect target (link-local / metadata / private addresses).

    Uses curl_cffi with a Chrome TLS/HTTP2 fingerprint when it is installed (the
    Docker image installs the "net" extra), which gets past Cloudflare's simple
    bot checks on some sites; otherwise falls back to urllib. `proxy` is an
    http(s):// or socks5:// URL applied to this request only.
    """
    try:
        _check_url(url)
    except ValueError as exc:
        return 0, url, f"blocked: {exc}"
    try:
        from curl_cffi import requests as cffi_requests  # optional dependency ("net" extra)
    except Exception:
        cffi_requests = None
    current = url
    for _hop in range(MAX_REDIRECTS + 1):
        if cffi_requests is not None:
            try:
                kwargs = {
                    "impersonate": "chrome",
                    "timeout": timeout,
                    "allow_redirects": False,
                    "headers": {"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                                "Accept-Language": "en-US,en;q=0.8"},
                }
                if proxy:
                    kwargs["proxies"] = {"http": proxy, "https": proxy}
                r = cffi_requests.get(current, **kwargs)
                status, body = int(r.status_code), (r.text or "")
                location = r.headers.get("location") or ""
                r_url = str(r.url)
            except Exception as exc:
                return 0, current, f"{type(exc).__name__}: {exc}"
        else:
            req = urllib.request.Request(current, headers={
                "User-Agent": _UA,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                "Accept-Language": "en-US,en;q=0.8",
            })
            try:
                if proxy:
                    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy}), _NoRedirect()]
                    opener = urllib.request.build_opener(*handlers)
                    open_fn = opener.open
                else:
                    open_fn = urllib.request.build_opener(_NoRedirect()).open
                with open_fn(req, timeout=timeout) as resp:
                    raw = resp.read(400_000)
                    charset = resp.headers.get_content_charset() or "utf-8"
                    status, body, location, r_url = resp.status, raw.decode(charset, errors="replace"), "", resp.geturl()
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read(200_000).decode("utf-8", "replace")
                except Exception:
                    body = ""
                status, location, r_url = exc.code, exc.headers.get("Location") or "", current
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                return 0, current, str(exc)
        if status in _REDIRECT_CODES and location:
            nxt = urllib.parse.urljoin(r_url or current, location)
            try:
                _check_url(nxt)
            except ValueError as exc:
                return 0, nxt, f"blocked redirect: {exc}"
            current = nxt
            continue
        return status, (r_url or current), body
    return 0, current, f"too many redirects (more than {MAX_REDIRECTS})"


def fetch_page(conn, url: str, timeout: int = 20) -> tuple[int, str, str]:
    """Fetch a search page using the configured network options.

    solver configured → FlareSolverr/Byparr; proxy configured → _fetch(proxy=…);
    otherwise the built-in _fetch (curl_cffi Chrome fingerprint or urllib).
    Shared by removal verification and the data-presence scan.
    """
    opts = net_options(conn)
    if opts["solver"]:
        return _solver_fetch(opts["solver"], url)
    if opts["proxy"]:
        return _fetch(url, timeout=timeout, proxy=opts["proxy"])
    return _fetch(url, timeout=timeout)


def net_check(conn, timeout: int = 12) -> dict:
    """Report the exit IP/country that automated checks actually use.

    Goes through the same path as scan/verification fetches (solver → proxy → direct),
    so it shows what people-search sites see — e.g. a US VPN sidecar (gluetun) that
    shares the container's network namespace, or a verify_proxy. Never used for mail.
    """
    opts = net_options(conn)
    via = "solver" if opts["solver"] else ("proxy" if opts["proxy"] else "direct")
    out = {"ok": False, "ip": "", "country": "", "country_code": "", "city": "", "isp": "",
           "is_us": False, "via": via, "proxy_set": bool(opts["proxy"]),
           "solver_set": bool(opts["solver"]), "checked_at": db.now_iso(), "error": ""}
    status, _url, body = fetch_page(conn, "https://ipwho.is/", timeout=timeout)
    data = None
    try:
        parsed = json.loads(body or "")
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict) and parsed.get("ip"):
        data = parsed
    elif isinstance(parsed, dict) and parsed.get("success") is False:
        out["error"] = str(parsed.get("message") or "ipwho.is refused the lookup")
    if data is None:
        if not out["error"]:
            detail = " ".join((body or "no response").split())[:90]
            out["error"] = f"network check failed (HTTP {status}) — {detail}" if status else f"network check failed — {detail}"
        return out
    connection = data.get("connection") if isinstance(data.get("connection"), dict) else {}
    cc = str(data.get("country_code") or "").upper()
    out.update({
        "ok": True,
        "ip": str(data.get("ip") or ""),
        "country": str(data.get("country") or ""),
        "country_code": cc,
        "city": str(data.get("city") or ""),
        "isp": str(connection.get("isp") or connection.get("org") or ""),
        "is_us": cc == "US",
    })
    return out


def _solver_fetch(solver_url: str, url: str, timeout: int = 70) -> tuple[int, str, str]:
    """Fetch a page through a FlareSolverr / Byparr instance (real headless browser).

    POST {solver}/v1 {"cmd": "request.get", "url": ..., "maxTimeout": ms}
    → {"status": "ok", "solution": {"status": 200, "url": ..., "response": html}}.
    Can get past JavaScript challenges ("Just a moment…") on some sites; it does
    NOT get past IP/geo WAF blocks ("Sorry, you have been blocked") and each
    call can take 30-60 s.
    """
    payload = {"cmd": "request.get", "url": url, "maxTimeout": timeout * 1000}
    req = urllib.request.Request(
        solver_url + "/v1", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout + 15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        return 0, url, f"solver request failed: {type(exc).__name__}: {exc}"
    if not isinstance(data, dict) or data.get("status") != "ok":
        message = data.get("message") if isinstance(data, dict) else "invalid solver response"
        return 0, url, f"solver could not fetch the page: {message}"
    solution = data.get("solution") or {}
    try:
        status = int(solution.get("status") or 0)
    except (TypeError, ValueError):
        status = 0
    return status, str(solution.get("url") or url), str(solution.get("response") or "")


def interpret_page(http_status: int, body: str, first: str, last: str) -> tuple[str, str]:
    """Turn a fetched search page into (status, note). Heuristic — see module docstring."""
    if http_status == 0:
        return "blocked", ("Could not reach the search page (" + " ".join((body or "network error").split())[:80]
                           + "). Open the search page yourself to check.")
    if http_status in (401, 403, 429):
        return "blocked", f"The site answered HTTP {http_status} (bot protection) — it blocks automated checks. Open the search page yourself to check."
    if http_status != 200:
        return "blocked", f"The search page returned HTTP {http_status}. Open it yourself to check."
    low = (body or "").lower()
    if any(marker in low for marker in _CHALLENGE_MARKERS):
        return "blocked", "The site served a bot/captcha challenge instead of results. Open the search page yourself to check."
    text = _visible_text(body)
    first_l, last_l = first.lower(), last.lower()
    full = f"{first_l} {last_l}".strip()
    occurrences = text.count(full) + text.count(f"{last_l}, {first_l}") + text.count(f"{last_l} {first_l}")
    if occurrences < 1 and len(last_l) >= 3:
        occurrences = text.count(last_l)
    no_result = any(phrase in text for phrase in _NO_RESULTS)
    if no_result and occurrences <= 1:
        return "absent", "Search page shows no results for your name."
    if occurrences >= 2:
        return "still_listed", f"Your name appears {occurrences} times on the search page — the listing may still be live."
    if no_result:
        return "absent", "Search page shows no results for your name."
    return "inconclusive", "Could not tell from the page whether your listing is still there — open the search page and check."


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def latest(conn, case_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM verifications WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
    return dict(row) if row else None


def _insert(conn, case_id: int, status: str, method: str, url: str, note: str,
            due_at: str = "", checked_at: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO verifications (case_id, status, method, url, note, due_at, created_at, checked_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (case_id, status, method, url or "", (note or "")[:600], due_at, db.now_iso(), checked_at))
    return cur.lastrowid


def _store(conn, case_id: int, status: str, method: str, url: str, note: str,
           checked_at: str = "") -> int:
    cur = latest(conn, case_id)
    if cur and cur["status"] == "pending":
        conn.execute(
            "UPDATE verifications SET status=?, method=?, url=?, note=?, due_at='', checked_at=? WHERE id=?",
            (status, method, url or "", (note or "")[:600], checked_at, cur["id"]))
        return cur["id"]
    return _insert(conn, case_id, status, method, url, note, checked_at=checked_at)


# --------------------------------------------------------------------------
# Workflow
# --------------------------------------------------------------------------

def _delay_days(conn) -> int:
    value = db.get_setting(conn, "verify_delay_days", 7)
    try:
        return max(0, min(int(value), 60))
    except (TypeError, ValueError):
        return 7


def schedule_after_removal(conn, case_id: int) -> dict | None:
    """Called when a case becomes 'removed'. Schedules a check, or records the
    broker's written confirmation when no public lookup exists. Idempotent."""
    from . import cases

    if latest(conn, case_id) is not None:
        return latest(conn, case_id)
    case = cases.get_case(conn, case_id)
    if case is None:
        return None
    broker = dict(conn.execute("SELECT * FROM brokers WHERE id = ?", (case["broker_id"],)).fetchone())
    profile = cases.get_profile(conn)
    url = search_url(broker, profile)
    if url:
        due = cases.add_days(db.today_iso(), _delay_days(conn))
        _insert(conn, case_id, "pending", "automated", url,
                f"Removal check scheduled for {due}: the broker's public search will be checked for your name.", due_at=due)
        db.add_event(conn, "verify", f"Removal check scheduled for {case['broker_name']} on {due}", case_id, broker["id"])
    else:
        _insert(conn, case_id, "confirmed", "broker_confirmation",
                broker.get("website") or broker.get("privacy_url") or "",
                "Broker confirmed the removal in writing; no public search listing is known for this broker to re-check.", checked_at=db.now_iso())
        db.add_event(conn, "verify", f"Removal recorded as confirmed in writing for {case['broker_name']} (no public lookup)", case_id, broker["id"])
    return latest(conn, case_id)


def _reopen_if_listed(conn, case_id: int, broker: dict) -> None:
    from . import cases

    row = latest(conn, case_id)
    cases.mark_status(
        conn, case_id, "action_needed",
        f"Removal check on {db.today_iso()}: your name still appears on {broker['name']}'s public search "
        f"({row['url'] if row else ''}) — follow up with the broker.")


def check_case(conn, case_id: int, method: str = "automated") -> dict:
    """Run (or re-run) the verification for a removed case. Returns the stored row."""
    from . import cases

    case = cases.get_case(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    broker = dict(conn.execute("SELECT * FROM brokers WHERE id = ?", (case["broker_id"],)).fetchone())
    profile = cases.get_profile(conn)
    url = search_url(broker, profile)
    now = db.now_iso()
    if not url:
        status = "manual_needed"
        note = ("No automated lookup is known for this broker — open its site and search for your name, "
                "or rely on its written confirmation.")
        url = broker.get("opt_out_url") or broker.get("website") or broker.get("privacy_url") or ""
    else:
        first, last = _name_parts(profile)
        http_status, final_url, body = fetch_page(conn, url)
        status, note = interpret_page(http_status, body, first, last)
        url = final_url or url
    _store(conn, case_id, status, method, url, note, checked_at=now)
    row = latest(conn, case_id)
    if status == "still_listed":
        _reopen_if_listed(conn, case_id, broker)
    db.add_event(conn, "verify", f"{broker['name']}: {status} — {note[:110]}", case_id, broker["id"])
    return row


def record_manual(conn, case_id: int, result: str, note: str = "") -> dict:
    """Record what the user saw after opening the search page themselves."""
    from . import cases

    if result not in ("absent", "still_listed"):
        raise ValueError("result must be 'absent' or 'still_listed'")
    case = cases.get_case(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    broker = dict(conn.execute("SELECT * FROM brokers WHERE id = ?", (case["broker_id"],)).fetchone())
    profile = cases.get_profile(conn)
    url = (search_url(broker, profile) or broker.get("website") or broker.get("opt_out_url") or "")
    default_note = ("Manually verified: not found in the broker's public search." if result == "absent"
                    else "Manually verified: still appears in the broker's public search.")
    _store(conn, case_id, result, "manual", url, note or default_note, checked_at=db.now_iso())
    row = latest(conn, case_id)
    if result == "still_listed":
        _reopen_if_listed(conn, case_id, broker)
    db.add_event(conn, "verify", f"{broker['name']}: {result} (manual check)", case_id, broker["id"])
    return row


def summary(conn) -> dict:
    """Counts of the latest verification per case, plus removed cases not yet scheduled."""
    removed = conn.execute("SELECT COUNT(*) AS n FROM cases WHERE status = 'removed'").fetchone()["n"]
    rows = conn.execute(
        "SELECT v.case_id, v.status FROM verifications v"
        " JOIN (SELECT case_id, MAX(id) AS mid FROM verifications GROUP BY case_id) m ON m.mid = v.id").fetchall()
    out = {s: 0 for s in STATUSES}
    for r in rows:
        if r["status"] in out:
            out[r["status"]] += 1
    out["removed_cases"] = removed
    out["unscheduled"] = max(0, removed - sum(out[s] for s in ("pending", "confirmed", "absent",
                                                                 "still_listed", "blocked", "manual_needed", "inconclusive")))
    return out


def ensure_scheduled(conn) -> int:
    """Schedule/confirm verification for removed cases that have no record yet (run at startup)."""
    rows = conn.execute(
        "SELECT c.id FROM cases c WHERE c.status = 'removed'"
        " AND NOT EXISTS (SELECT 1 FROM verifications v WHERE v.case_id = c.id)").fetchall()
    for r in rows:
        schedule_after_removal(conn, r["id"])
    return len(rows)


def process_due_one(db_file: str | None = None) -> str:
    """Background worker hook: run one pending check whose date has come. Returns 'checked'|'idle'."""
    conn = db.connect(db_file)
    try:
        row = conn.execute(
            "SELECT * FROM verifications WHERE status = 'pending' AND due_at != '' AND due_at <= ?"
            " ORDER BY id LIMIT 1", (db.today_iso(),)).fetchone()
        if row is None:
            return "idle"
        check_case(conn, row["case_id"])
        conn.commit()
        return "checked"
    finally:
        conn.close()
