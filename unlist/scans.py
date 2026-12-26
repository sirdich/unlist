"""Data-presence scan: does a (searchable) broker actually have the user's data?

Uses the same public people-search lookups and network options as
`unlist.verify` (curl_cffi Chrome fingerprint, optional US proxy or
FlareSolverr/Byparr solver) but parses result pages into candidate matches:

    found         a listing matched the user's name plus a strong identifier
                  (street/postal/phone) — or the user confirmed a candidate
    possible      name mentions without a strong identifier — the user is asked
                  to confirm or dismiss each candidate
    not_found     the search page shows no results for the name
    blocked       Cloudflare/WAF/geo block or HTTP error (not a finding)
    inconclusive  page neither shows nor denies a match
    no_lookup     broker has no public search (marketing data brokers …)
    override      user chose to send/queue anyway

The scan doubles as a pre-send gate: `pre_send_gate()` is consulted when an
email request is queued (cases.queue_broker) and again by the outbox worker
(mailer.process_once) right before a request email is sent. `possible` and
`not_found` hold the request (`outbox.status = 'held'`) until the user
answers on the Scan page; `blocked`/`inconclusive`/`no_lookup` cannot be
verified and let the request through.

It also feeds the privacy-health score (0-100, higher = less exposed):
    score = 100 - 70 * (found + 0.75 * possible) / max(checked, 1)
where `checked` counts found + possible + not_found (blocked/unscanned sites
are not counted either way).
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta

from . import db, verify

SCAN_TTL_DAYS = 14       # queue-time gate re-scans results older than this
MAX_CANDIDATES = 5
FOUND = "found"
POSSIBLE = "possible"
NOT_FOUND = "not_found"
BLOCKED = "blocked"
INCONCLUSIVE = "inconclusive"
NO_LOOKUP = "no_lookup"
OVERRIDE = "override"
UNSCANNED = "unscanned"
SCAN_STATUSES = (FOUND, POSSIBLE, NOT_FOUND, BLOCKED, INCONCLUSIVE, NO_LOOKUP, OVERRIDE)

_SCRIPT_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.S | re.I)


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------

def _visible(html: str) -> str:
    """Readable page text with original case (tags/scripts removed)."""
    text = _SCRIPT_RE.sub(" ", html or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&#39;", "'")
            .replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"\s+", " ", text).strip()


def name_variants(profile: dict) -> list[str]:
    """'First Last', 'Last, First' and 'Last First' for full name + aliases."""
    names: list[str] = []
    for raw in (profile.get("full_name", ""), profile.get("aliases", "")):
        for chunk in re.split(r"[\n;]+", raw or ""):
            chunk = chunk.strip()
            if chunk:
                names.append(chunk)
    out: set[str] = set()
    for name in names:
        tokens = [t for t in re.split(r"\s+", name) if t]
        if len(tokens) < 2:
            continue
        first, last = tokens[0], tokens[-1]
        out.add(f"{first} {last}")
        out.add(f"{last}, {first}")
        out.add(f"{last} {first}")
    return sorted(out)


def identifiers(profile: dict) -> dict:
    """Profile fragments used to score how likely a result snippet is the user."""
    city = (profile.get("city") or "").strip().lower()
    region = (profile.get("region") or "").strip().lower()
    postal = (profile.get("postal") or "").strip().lower()
    address = (profile.get("address") or "").strip().lower()
    tokens = [t for t in re.split(r"[\s,]+", address) if t]
    street = " ".join(tokens[:2]) if len(tokens) >= 2 else (tokens[0] if tokens else "")
    dob = (profile.get("dob") or "").strip()
    year = dob[:4] if re.match(r"^\d{4}", dob) else ""
    age = ""
    try:
        y, m, d = (int(x) for x in dob.split("-")[:3])
        today = date.today()
        age = str(today.year - y - ((today.month, today.day) < (m, d)))
    except (ValueError, TypeError):
        pass
    phone = re.sub(r"\D", "", profile.get("phone") or "")
    return {
        "city": city, "region": region, "postal": postal, "street": street,
        "dob_year": year, "age": age, "phone_tail": phone[-7:] if len(phone) >= 7 else "",
    }


def _candidates(text: str, variants: list[str], ids: dict) -> list[dict]:
    """Snippets around name mentions, scored against profile identifiers."""
    low = text.lower()
    spans: list[tuple[int, int]] = []
    for v in variants:
        vl = v.lower()
        start = 0
        while len(spans) < 60:
            i = low.find(vl, start)
            if i < 0:
                break
            spans.append((max(0, i - 30), min(len(text), i + len(vl) + 150)))
            start = i + len(vl)
    spans.sort()
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1] + 10:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    out: list[dict] = []
    for s, e in merged[:MAX_CANDIDATES]:
        snippet = text[s:e].strip()
        sn = snippet.lower()
        digits = re.sub(r"\D", "", snippet)
        reasons: list[str] = []
        strong = False
        if ids["street"] and len(ids["street"]) >= 4 and ids["street"] in sn:
            strong = True
            reasons.append("street address matches")
        if ids["postal"] and ids["postal"] in sn:
            strong = True
            reasons.append("postal code matches")
        if ids["phone_tail"] and ids["phone_tail"] in digits:
            strong = True
            reasons.append("phone matches")
        score = 4 if strong else 0
        if ids["city"] and ids["city"] in sn:
            score += 2
            reasons.append("city matches")
        if ids["region"] and re.search(rf"\b{re.escape(ids['region'])}\b", sn):
            score += 1
            reasons.append("state matches")
        if ids["dob_year"] and ids["dob_year"] in sn:
            score += 1
            reasons.append("birth year matches")
        if ids["age"] and (f"age {ids['age']}" in sn or f"{ids['age']} years" in sn):
            score += 1
            reasons.append("age matches")
        out.append({"snippet": snippet[:300], "score": score, "strong": strong,
                    "reasons": reasons, "verdict": ""})
    out.sort(key=lambda m: (-int(m["strong"]), -m["score"]))
    return out[:MAX_CANDIDATES]


def interpret_scan(http_status: int, body: str, profile: dict) -> dict:
    """Turn a fetched search page into {status, summary, matches}."""
    if http_status == 0:
        return {"status": BLOCKED, "summary": "Could not reach the search page — " + " ".join((body or "network error").split())[:90], "matches": []}
    if http_status in (401, 403, 429):
        return {"status": BLOCKED, "summary": f"The site answered HTTP {http_status} (Cloudflare / WAF / geo block) — use the search link from another connection or set a US proxy.", "matches": []}
    if http_status in (404, 410):
        return {"status": BLOCKED, "summary": f"The search page returned HTTP {http_status} — this site's search URL pattern may be out of date; open the search link yourself to check.", "matches": []}
    if http_status != 200:
        return {"status": BLOCKED, "summary": f"The search page returned HTTP {http_status}.", "matches": []}
    low = (body or "").lower()
    if any(marker in low for marker in verify._CHALLENGE_MARKERS):
        return {"status": BLOCKED, "summary": "The site served a bot/captcha challenge instead of results (Cloudflare “Just a moment…”). Open the search link from a normal browser or set a US proxy.", "matches": []}

    text = _visible(body)
    matches = _candidates(text, name_variants(profile), identifiers(profile))
    no_result = any(phrase in text.lower() for phrase in verify._NO_RESULTS)
    strong = any(m["strong"] for m in matches)
    if no_result and not strong:
        return {"status": NOT_FOUND, "summary": "The search page shows no results for your name.", "matches": []}
    if strong:
        return {"status": FOUND, "summary": "A result matches your name plus a street address, postal code or phone number — this broker appears to list you.", "matches": matches}
    if matches:
        best = matches[0]
        scored = any(m["score"] > 0 for m in matches)
        if scored:
            return {"status": POSSIBLE, "summary": f"{len(matches)} result(s) mention your name — confirm whether any of them is you.", "matches": matches}
        return {"status": POSSIBLE, "summary": f"{len(matches)} result(s) mention your name but nothing else matched — confirm whether any of them is you.", "matches": matches}
    if no_result:
        return {"status": NOT_FOUND, "summary": "The search page shows no results for your name.", "matches": []}
    return {"status": INCONCLUSIVE, "summary": "No name match found, but the page didn't say “no results” either — open the search page and check yourself.", "matches": []}


# --------------------------------------------------------------------------
# Storage / lookup
# --------------------------------------------------------------------------

def _parse(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    try:
        d["matches"] = json.loads(d.get("matches") or "[]")
    except ValueError:
        d["matches"] = []
    if not isinstance(d["matches"], list):
        d["matches"] = []
    return d


def latest(conn: sqlite3.Connection, broker_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM scans WHERE broker_id = ? ORDER BY id DESC LIMIT 1", (broker_id,)).fetchone()
    return _parse(row)


def latest_all(conn: sqlite3.Connection) -> dict[int, dict]:
    rows = conn.execute(
        "SELECT s.* FROM scans s JOIN (SELECT broker_id, MAX(id) AS mid FROM scans GROUP BY broker_id) m"
        " ON m.mid = s.id").fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        d = _parse(r)
        if d:
            out[int(d["broker_id"])] = d
    return out


def searchable_brokers(conn: sqlite3.Connection, profile: dict | None = None) -> list[dict]:
    """Active brokers that have a public search URL for this profile."""
    from . import cases
    profile = profile or cases.get_profile(conn)
    out = []
    for row in conn.execute(
            "SELECT * FROM brokers WHERE active = 1 ORDER BY priority DESC, name COLLATE NOCASE").fetchall():
        b = dict(row)
        if verify.search_url(b, profile):
            out.append(b)
    return out


def questions(conn: sqlite3.Connection, profile: dict | None = None) -> list[dict]:
    """Searchable brokers whose latest scan is `possible` (needs the user's answer)."""
    latest_map = latest_all(conn)
    out = []
    for b in searchable_brokers(conn, profile):
        s = latest_map.get(b["id"])
        if s and s["status"] == POSSIBLE:
            out.append({"broker_id": b["id"], "name": b["name"], "scan": s})
    return out


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------

def scan_broker(conn: sqlite3.Connection, broker_id: int, timeout: int = 15) -> dict:
    """Scan one broker for the user's data; stores and returns the scan row."""
    from . import cases
    row = conn.execute("SELECT * FROM brokers WHERE id = ?", (broker_id,)).fetchone()
    if row is None:
        raise ValueError("broker not found")
    broker = dict(row)
    profile = cases.get_profile(conn)
    url = verify.search_url(broker, profile)
    now = db.now_iso()
    if not url:
        status, summary, matches = NO_LOOKUP, "No public search lookup for this broker — data presence can't be checked automatically (requests are emailed as before).", []
    else:
        http_status, final_url, body = verify.fetch_page(conn, url, timeout=timeout)
        res = interpret_scan(http_status, body, profile)
        status, summary, matches = res["status"], res["summary"], res["matches"]
        url = final_url or url
    cur = conn.execute(
        "INSERT INTO scans (broker_id, status, source, url, summary, matches, matches_count, created_at, checked_at)"
        " VALUES (?, ?, 'auto', ?, ?, ?, ?, ?, ?)",
        (broker_id, status, url or "", summary[:400], json.dumps(matches, ensure_ascii=False), len(matches), now, now))
    db.add_event(conn, "scan", f"{broker['name']}: {status} — {summary[:110]}", broker_id=broker_id)
    return latest(conn, broker_id) or {"id": cur.lastrowid, "broker_id": broker_id, "status": status, "summary": summary, "matches": matches}


def run(conn: sqlite3.Connection, broker_ids: list[int] | None = None) -> list[dict]:
    """Scan the given brokers (default: every searchable broker). Returns per-broker results."""
    from . import cases
    profile = cases.get_profile(conn)
    if broker_ids is None:
        ids = [b["id"] for b in searchable_brokers(conn, profile)]
    else:
        ids = []
        for raw in broker_ids:
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
    results: list[dict] = []
    for bid in ids:
        b = conn.execute("SELECT * FROM brokers WHERE id = ?", (bid,)).fetchone()
        if b is None or not verify.search_url(dict(b), profile):
            continue
        try:
            scan = scan_broker(conn, bid)
        except Exception as exc:  # keep scanning the rest
            db.add_event(conn, "scan", f"{b['name']}: scan failed — {str(exc)[:120]}", broker_id=bid)
            continue
        results.append({"broker_id": bid, "name": b["name"], "status": scan["status"],
                        "summary": scan["summary"], "matches_count": scan["matches_count"]})
    conn.commit()
    return results


def confirm_match(conn: sqlite3.Connection, broker_id: int, index: int, verdict: str) -> dict:
    """Record the user's answer for one candidate match ('me' or 'not_me')."""
    if verdict not in ("me", "not_me"):
        raise ValueError("verdict must be 'me' or 'not_me'")
    scan = latest(conn, broker_id)
    if scan is None or not scan.get("matches"):
        raise ValueError("no scan candidates for this broker")
    matches = scan["matches"]
    if index < 0 or index >= len(matches):
        raise ValueError("candidate index out of range")
    matches[index]["verdict"] = verdict
    any_me = any(m.get("verdict") == "me" for m in matches)
    all_not = all(m.get("verdict") == "not_me" for m in matches)
    if any_me:
        status, summary = FOUND, "You confirmed that a listing at this broker is you — this broker has your data."
    elif all_not:
        status, summary = NOT_FOUND, "You reviewed every candidate and said none of them is you — nothing to remove here."
    else:
        status, summary = POSSIBLE, "Some candidates are still unanswered — is any of these you?"
    conn.execute("UPDATE scans SET status = ?, summary = ?, matches = ? WHERE id = ?",
                 (status, summary, json.dumps(matches, ensure_ascii=False), scan["id"]))
    broker = conn.execute("SELECT name FROM brokers WHERE id = ?", (broker_id,)).fetchone()
    db.add_event(conn, "scan", f"{(broker['name'] if broker else broker_id)}: candidate #{index} marked {verdict} → {status}", broker_id=broker_id)
    if status == FOUND:
        release_held(conn, broker_id)
    return latest(conn, broker_id) or scan


def release_held(conn: sqlite3.Connection, broker_id: int) -> int:
    """Move held request emails for this broker back to the queue (worker will gate again)."""
    cur = conn.execute(
        "UPDATE outbox SET status = 'queued', error = '', processed_at = ''"
        " WHERE broker_id = ? AND status = 'held' AND kind = 'request'", (broker_id,))
    n = cur.rowcount or 0
    if n:
        db.add_event(conn, "scan", f"Released {n} held request(s) for broker #{broker_id}", broker_id=broker_id)
    return n


def override(conn: sqlite3.Connection, broker_id: int) -> dict:
    """User says: send/queue anyway. Marks the scan as override, releases held mail,
    and queues a request if this broker has no case yet."""
    from . import cases
    broker = conn.execute("SELECT * FROM brokers WHERE id = ?", (broker_id,)).fetchone()
    if broker is None:
        raise ValueError("broker not found")
    broker = dict(broker)
    scan = latest(conn, broker_id)
    now = db.now_iso()
    summary = "You chose to send a request anyway — the scan did not confirm your data is at this broker."
    if scan is None:
        url = verify.search_url(broker, cases.get_profile(conn)) or ""
        cur = conn.execute(
            "INSERT INTO scans (broker_id, status, source, url, summary, matches, matches_count, created_at, checked_at)"
            " VALUES (?, ?, 'user', ?, ?, '[]', 0, ?, ?)", (broker_id, OVERRIDE, url, summary, now, now))
        scan_id = cur.lastrowid
    else:
        conn.execute("UPDATE scans SET status = ?, summary = ?, source = 'user' WHERE id = ?", (OVERRIDE, summary, scan["id"]))
        scan_id = scan["id"]
    db.add_event(conn, "scan", f"{broker['name']}: user override — send anyway", broker_id=broker_id)
    released = release_held(conn, broker_id)
    queued = False
    case = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (broker_id,)).fetchone()
    if case is None:
        profile = cases.get_profile(conn)
        if cases.profile_ready(profile):
            res = cases.queue_broker(conn, broker_id, profile, force_scan=True)
            queued = res.get("result") in ("queued_email", "queued_form")
    return {"scan": latest(conn, broker_id), "released": released, "queued": queued}


# --------------------------------------------------------------------------
# Pre-send gate
# --------------------------------------------------------------------------

def _stale(scan: dict) -> bool:
    checked = (scan.get("checked_at") or "")[:10]
    try:
        return (date.today() - date.fromisoformat(checked)).days > SCAN_TTL_DAYS
    except ValueError:
        return True


def pre_send_gate(conn: sqlite3.Connection, broker_id: int, force: bool = False) -> dict:
    """Decide whether an email request may go out for this broker.

    Returns {"allow": bool, "status": <scan status>, "reason": str}.
    - no public lookup → allow (cannot check; normal data brokers)
    - found / override → allow
    - possible → hold until the user answers on the Scan page
    - not_found → hold until the user chooses "Send anyway"
    - blocked / inconclusive → allow (cannot verify; not a finding)
    A scan is run first when none exists or the latest one is older than SCAN_TTL_DAYS.
    """
    from . import cases
    if force:
        return {"allow": True, "status": "forced", "reason": ""}
    row = conn.execute("SELECT * FROM brokers WHERE id = ?", (broker_id,)).fetchone()
    if row is None:
        return {"allow": True, "status": NO_LOOKUP, "reason": ""}
    broker = dict(row)
    profile = cases.get_profile(conn)
    if not verify.search_url(broker, profile):
        return {"allow": True, "status": NO_LOOKUP, "reason": ""}
    scan = latest(conn, broker_id)
    if scan is None or _stale(scan):
        try:
            scan = scan_broker(conn, broker_id)
        except Exception as exc:
            # Fail closed: the check itself broke, so we cannot claim anything
            # about this broker. Hold instead of letting the request out ungated.
            reason = (f"Pre-send scan failed ({type(exc).__name__}), so the request is held rather than sent "
                      f"unverified — run a scan on the Scan page or choose “Send anyway”.")
            db.add_event(conn, "gate_error", f"Pre-send gate for broker #{broker_id} failed: {str(exc)[:300]}",
                         broker_id=broker_id)
            return {"allow": False, "status": BLOCKED, "reason": reason}
    st = scan["status"]
    if st in (FOUND, OVERRIDE, BLOCKED, INCONCLUSIVE, NO_LOOKUP):
        return {"allow": True, "status": st, "reason": ""}
    if st == POSSIBLE:
        return {"allow": False, "status": st,
                "reason": "Pre-send scan found possible matches that you haven't confirmed — answer on the Scan page; the held request is released once you confirm."}
    return {"allow": False, "status": st,
            "reason": "Pre-send scan found no listing for you at this broker — open the Scan page and choose “Send anyway” if you believe it has your data."}


# --------------------------------------------------------------------------
# Privacy health summary
# --------------------------------------------------------------------------

def summary(conn: sqlite3.Connection, profile: dict | None = None) -> dict:
    from . import cases
    profile = profile or cases.get_profile(conn)
    brokers_list = searchable_brokers(conn, profile)
    latest_map = latest_all(conn)
    counts = {FOUND: 0, POSSIBLE: 0, NOT_FOUND: 0, BLOCKED: 0, INCONCLUSIVE: 0, OVERRIDE: 0, UNSCANNED: 0}
    last = ""
    for b in brokers_list:
        s = latest_map.get(b["id"])
        st = s["status"] if s else UNSCANNED
        counts[st] = counts.get(st, 0) + 1
        if s and s.get("checked_at") and s["checked_at"] > last:
            last = s["checked_at"]
    checked = counts[FOUND] + counts[POSSIBLE] + counts[NOT_FOUND]
    exposure = counts[FOUND] + 0.75 * counts[POSSIBLE]
    if checked <= 0:
        score, grade = None, "Not scanned"
    else:
        score = max(0, min(100, round(100 - 70 * exposure / checked)))
        grade = "Good" if score >= 85 else "Fair" if score >= 70 else "Poor" if score >= 50 else "High exposure"
    return {
        "score": score, "grade": grade, "checkable": len(brokers_list), "checked": checked,
        "found": counts[FOUND], "possible": counts[POSSIBLE], "not_found": counts[NOT_FOUND],
        "blocked": counts[BLOCKED], "inconclusive": counts[INCONCLUSIVE],
        "override": counts[OVERRIDE], "unscanned": counts[UNSCANNED],
        "last_scan_at": last,
    }
