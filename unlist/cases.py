"""Case workflow: queueing requests, deadlines, statuses, follow-ups, dashboard."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from . import brokers as brokers_mod
from . import config, db, letters
from .statutes import coverage_matches, suggest_regime
from .statutes import regime as get_regime

STATUSES = [
    {"key": "new", "label": "To do (manual)", "hint": "Needs a form or a letter you send yourself"},
    {"key": "queued", "label": "Queued", "hint": "Request drafted, waiting in the outbox"},
    {"key": "sent", "label": "Sent", "hint": "Waiting for the broker's reply or the deadline"},
    {"key": "action_needed", "label": "Action needed", "hint": "The broker asked you to confirm or verify"},
    {"key": "replied", "label": "Replied", "hint": "They answered; review and decide"},
    {"key": "removed", "label": "Removed", "hint": "Confirmed deleted or opted out"},
    {"key": "rejected", "label": "Rejected", "hint": "They refused or claimed an exemption"},
    {"key": "skipped", "label": "Skipped", "hint": "You decided not to pursue this one"},
]
STATUS_KEYS = [s["key"] for s in STATUSES]
ACTIVE_STATUSES = ("new", "queued", "sent", "action_needed", "replied")
DONE_STATUSES = ("removed", "rejected", "skipped")
WAITING_STATUSES = ("sent", "replied", "action_needed")

# The ONE definition of "needs attention", shared by the dashboard list, the
# dashboard's attention count and the Cases page filter so they can never
# disagree. Placeholders (in order): today, today.
ATTENTION_CLAUSES = (
    "c.status = 'action_needed'",
    "(c.status IN ('sent', 'replied') AND c.due_at != '' AND c.due_at < ?)",
    "c.status = 'replied'",
    "(c.next_followup_at != '' AND c.next_followup_at <= ? AND c.status IN ('sent', 'action_needed', 'replied'))",
)
ATTENTION_WHERE = "(" + " OR ".join(ATTENTION_CLAUSES) + ")"


def attention_args(today: str) -> list[str]:
    """Positional parameters for ATTENTION_WHERE."""
    return [today, today]


# --------------------------------------------------------------------------
# Profile
# --------------------------------------------------------------------------

PROFILE_FIELDS = ("full_name", "aliases", "email", "alt_emails", "phone", "dob",
                  "address", "city", "region", "postal", "country", "regime")


def get_profile(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM profile WHERE id = 1").fetchone()
    p = dict(row) if row else {"id": 1}
    for f in PROFILE_FIELDS:
        p.setdefault(f, "")
    return p


def save_profile(conn: sqlite3.Connection, data: dict) -> dict:
    p = get_profile(conn)
    for f in PROFILE_FIELDS:
        if f in data and data[f] is not None:
            p[f] = str(data[f]).strip()
    if not p.get("regime"):
        p["regime"] = suggest_regime(p.get("country", ""), p.get("region", ""))
    if p["regime"] not in ("ccpa", "us", "gdpr", "uk-gdpr", "generic"):
        raise ValueError("unknown legal regime")
    conn.execute(
        "UPDATE profile SET full_name=?, aliases=?, email=?, alt_emails=?, phone=?, dob=?, address=?, "
        "city=?, region=?, postal=?, country=?, regime=?, updated_at=? WHERE id = 1",
        (p["full_name"], p["aliases"], p["email"], p["alt_emails"], p["phone"], p["dob"], p["address"],
         p["city"], p["region"], p["postal"], p["country"], p["regime"], db.now_iso()),
    )
    return p


def profile_ready(p: dict) -> bool:
    return bool(p.get("full_name") and p.get("email") and (p.get("address") or p.get("city")))


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def add_days(day: str, days: int) -> str:
    base = date.fromisoformat(day)
    return (base + timedelta(days=days)).isoformat()


def _case_row(conn: sqlite3.Connection, case_id: int) -> dict | None:
    row = conn.execute(
        "SELECT c.*, b.name AS broker_name, b.email AS broker_email, b.website AS broker_website,"
        " b.slug AS broker_slug, b.opt_out_url AS broker_opt_out_url, b.privacy_url AS broker_privacy_url,"
        " b.id AS broker_id, b.method AS broker_method, b.category AS broker_category, b.coverage AS broker_coverage"
        " FROM cases c JOIN brokers b ON b.id = c.broker_id WHERE c.id = ?", (case_id,)).fetchone()
    return dict(row) if row else None


def get_case(conn: sqlite3.Connection, case_id: int) -> dict | None:
    c = _case_row(conn, case_id)
    if c is None:
        return None
    c["messages"] = [dict(r) for r in conn.execute(
        "SELECT * FROM messages WHERE case_id = ? ORDER BY id", (case_id,))]
    c["outbox"] = [dict(r) for r in conn.execute(
        "SELECT * FROM outbox WHERE case_id = ? ORDER BY id DESC", (case_id,))]
    c["events"] = [dict(r) for r in conn.execute(
        "SELECT * FROM events WHERE case_id = ? ORDER BY id DESC LIMIT 50", (case_id,))]
    c["overdue"] = bool(c["due_at"] and c["due_at"] < db.today_iso() and c["status"] in WAITING_STATUSES)
    cover = brokers_mod.parent_map(conn).get(c.get("broker_slug") or "")
    if cover:
        c["covered_by"] = cover
    return c


def _event(conn, kind, detail, case_id=None, broker_id=None):
    db.add_event(conn, kind, detail, case_id=case_id, broker_id=broker_id)


# --------------------------------------------------------------------------
# Queueing requests
# --------------------------------------------------------------------------

def _deadline_for(profile: dict, sent_day: str) -> str:
    reg = get_regime(profile.get("regime", "generic"))
    return add_days(sent_day, reg["deadline_days"])


def queue_broker(conn: sqlite3.Connection, broker_id: int, profile: dict | None = None,
                 force: bool = False, force_scan: bool = False) -> dict:
    """Create (or restart) a case for one broker and draft its request.

    Email-capable brokers get a queued outbox row; form-only brokers get a
    'new' case that shows up in the manual to-do list. Before an email request
    is queued the pre-send scan checks whether the broker appears to have the
    user's data: `possible` / `not_found` results hold the draft
    (outbox.status = 'held') until the user answers on the Scan page;
    `force` or `force_scan` bypass the gate.
    """
    profile = profile or get_profile(conn)
    b = conn.execute("SELECT * FROM brokers WHERE id = ?", (broker_id,)).fetchone()
    if b is None:
        return {"id": broker_id, "result": "missing"}
    b = dict(b)
    existing = conn.execute("SELECT * FROM cases WHERE broker_id = ?", (broker_id,)).fetchone()
    if existing and existing["status"] in ACTIVE_STATUSES and not force:
        return {"id": broker_id, "name": b["name"], "result": "already_active", "case_id": existing["id"]}
    if existing and existing["status"] in DONE_STATUSES and not force:
        return {"id": broker_id, "name": b["name"], "result": "already_done", "case_id": existing["id"]}

    now = db.now_iso()
    can_email = bool(b["email"]) and b["method"] in ("email", "both")
    channel = "email" if can_email else "form"
    status = "queued" if can_email else "new"
    existing_case_id = existing["id"] if existing else None

    if can_email:
        # Render and gate FIRST, before any row is touched: a broken template or
        # a failing gate must leave the case exactly as it was (a reset case with
        # no outbox row would be wedged — queued, yet invisible to the worker).
        rendered = letters.render(conn, letters.request_key(profile.get("regime", "generic")), b, profile)
        if rendered.get("error"):
            _event(conn, "queue_failed", f"{b['name']}: request not queued — {rendered['error']}",
                   existing_case_id, broker_id)
            return {"id": broker_id, "name": b["name"], "result": "error", "error": rendered["error"],
                    "case_id": existing_case_id}
        gate = {"allow": True, "status": "", "reason": ""}
        try:
            from . import scans as scans_mod
            gate = scans_mod.pre_send_gate(conn, broker_id, force=force or force_scan)
        except Exception as exc:
            # Fail closed: if the check itself breaks, hold rather than queue ungated.
            gate = {"allow": False, "status": "error",
                    "reason": f"Pre-send check failed, so the request was held: {type(exc).__name__}: {exc}"}
        out_status = "queued" if gate["allow"] else "held"

    # Case status + outbox row change together, in this one transaction.
    if existing:
        case_id = existing["id"]
        conn.execute(
            "UPDATE cases SET status=?, channel=?, sent_at='', due_at='', next_followup_at='',"
            " followups=0, updated_at=? WHERE id=?",
            (status, channel, now, case_id))
        conn.execute("UPDATE outbox SET status='cancelled' WHERE case_id=? AND status IN ('queued','held')", (case_id,))
    else:
        cur = conn.execute(
            "INSERT INTO cases (broker_id, status, channel, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (broker_id, status, channel, now, now))
        case_id = cur.lastrowid

    if can_email:
        conn.execute(
            "INSERT INTO outbox (case_id, broker_id, kind, to_addr, subject, body, status, error, created_at)"
            " VALUES (?, ?, 'request', ?, ?, ?, ?, ?, ?)",
            (case_id, broker_id, b["email"], rendered["subject"], rendered["body"], out_status,
             "" if gate["allow"] else gate["reason"][:500], now))
        if gate["allow"]:
            _event(conn, "queued", f"Request drafted for {b['name']} <{b['email']}>"
                   + (f" (pre-send scan: {gate['status']})" if gate["status"] not in ("", "no_lookup") else ""),
                   case_id, broker_id)
            result = "queued_email"
        else:
            _event(conn, "held", f"{b['name']}: request held — {gate['reason']}", case_id, broker_id)
            result = "held_error" if gate["status"] == "error" else "held_possible" if gate["status"] == "possible" else "held_not_found"
    else:
        if not b["email"] and not b["opt_out_url"] and not b["privacy_url"]:
            _event(conn, "queued", f"{b['name']}: no email or opt-out page on file — add one or skip", case_id, broker_id)
            result = "needs_contact"
        else:
            _event(conn, "queued", f"{b['name']}: manual opt-out added to your to-do list", case_id, broker_id)
            result = "queued_form"
    return {"id": broker_id, "name": b["name"], "result": result, "case_id": case_id}


def queue_many(conn: sqlite3.Connection, broker_ids: list[int], profile: dict | None = None,
               force: bool = False, force_scan: bool = False) -> dict:
    profile = profile or get_profile(conn)
    if not profile_ready(profile):
        raise ValueError("Complete your profile (name, email, address) before queueing requests")
    summary: dict = {"queued_email": 0, "queued_form": 0, "held_possible": 0, "held_not_found": 0, "held_error": 0,
                     "needs_contact": 0, "already_active": 0, "already_done": 0, "error": 0,
                     "missing": 0, "errors": []}
    for bid in broker_ids:
        try:
            res = queue_broker(conn, int(bid), profile, force=force, force_scan=force_scan)
        except Exception as exc:  # keep going; report at the end
            summary["error"] += 1
            summary["errors"].append({"id": bid, "error": str(exc)})
            continue
        key = res["result"]
        summary[key] = summary.get(key, 0) + 1
        if key == "error":
            summary["errors"].append({"id": bid, "error": res.get("error", "")})
    return summary


# --------------------------------------------------------------------------
# Follow-ups
# --------------------------------------------------------------------------

def followup_for_case(conn: sqlite3.Connection, case_id: int) -> dict:
    """Return the rendered follow-up for a case (does not queue anything)."""
    case = _case_row(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    broker = conn.execute("SELECT * FROM brokers WHERE id = ?", (case["broker_id"],)).fetchone()
    profile = get_profile(conn)
    rendered = letters.render(conn, "followup", dict(broker), profile, case=case)
    rendered["to"] = broker["email"]
    rendered["channel"] = case["channel"]
    return rendered


def queue_followup(conn: sqlite3.Connection, case_id: int) -> dict:
    case = _case_row(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    if case["status"] in ("removed", "skipped"):
        raise ValueError(f"case is already {case['status']}")
    rendered = followup_for_case(conn, case_id)
    if rendered.get("error"):
        raise ValueError(rendered["error"])
    if not (rendered.get("to") and case["channel"] == "email"):
        return {"mode": "manual", **{k: rendered[k] for k in ("subject", "body")}}
    now = db.now_iso()
    existing = conn.execute(
        "SELECT id FROM outbox WHERE case_id = ? AND kind = 'followup' AND status = 'queued'", (case_id,)).fetchone()
    if existing:
        return {"mode": "email", "queued": True, "already": True, "subject": rendered["subject"], "body": rendered["body"]}
    conn.execute(
        "INSERT INTO outbox (case_id, broker_id, kind, to_addr, subject, body, status, created_at)"
        " VALUES (?, ?, 'followup', ?, ?, ?, 'queued', ?)",
        (case_id, case["broker_id"], rendered["to"], rendered["subject"], rendered["body"], now))
    _event(conn, "followup_queued", f"Follow-up drafted for {case['broker_name']}", case_id, case["broker_id"])
    return {"mode": "email", "queued": True, "subject": rendered["subject"], "body": rendered["body"]}


def followup_done(conn: sqlite3.Connection, case_id: int, note: str = "") -> dict:
    """Record that the user sent a follow-up themselves (form/letter channel)."""
    case = _case_row(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    today = db.today_iso()
    conn.execute(
        "UPDATE cases SET followups = followups + 1, next_followup_at = ?, updated_at = ? WHERE id = ?",
        (add_days(today, 14), db.now_iso(), case_id))
    _event(conn, "followup_sent", note or f"Follow-up sent manually to {case['broker_name']}", case_id, case["broker_id"])
    return {"ok": True}


# --------------------------------------------------------------------------
# Status changes
# --------------------------------------------------------------------------

def mark_status(conn: sqlite3.Connection, case_id: int, status: str, note: str = "") -> dict:
    if status not in STATUS_KEYS:
        raise ValueError("unknown status")
    case = _case_row(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    profile = get_profile(conn)
    now = db.now_iso()
    today = db.today_iso()
    sent_at = case["sent_at"]
    due_at = case["due_at"]
    next_followup = case["next_followup_at"]

    if status in ("sent", "action_needed", "replied") and not sent_at:
        sent_at = today
        due_at = _deadline_for(profile, today)
    if status == "sent" and not due_at:
        due_at = _deadline_for(profile, sent_at or today)
    if status == "action_needed":
        next_followup = add_days(today, 3)
    if status in ("removed", "rejected", "skipped"):
        conn.execute("UPDATE outbox SET status = 'cancelled' WHERE case_id = ? AND status IN ('queued','held')", (case_id,))
        next_followup = ""
    if status in ("new", "queued"):
        # Moving backwards restarts the case: the old send date and deadlines no
        # longer describe anything, and a stale due_at would keep it "overdue".
        sent_at, due_at, next_followup = "", "", ""
    if status in ("removed",):
        # nothing else to track
        pass
    conn.execute(
        "UPDATE cases SET status=?, sent_at=?, due_at=?, next_followup_at=?, updated_at=? WHERE id=?",
        (status, sent_at, due_at, next_followup, now, case_id))
    if note:
        conn.execute(
            "INSERT INTO messages (case_id, direction, kind, body, created_at) VALUES (?, 'out', 'note', ?, ?)",
            (case_id, note, now))
    _event(conn, "status", f"{case['broker_name']} → {status}" + (f": {note}" if note else ""), case_id, case["broker_id"])
    return get_case(conn, case_id) or {}


def mark_form_submitted(conn: sqlite3.Connection, case_id: int, note: str = "") -> dict:
    case = _case_row(conn, case_id)
    if case is None:
        raise ValueError("case not found")
    profile = get_profile(conn)
    today = db.today_iso()
    now = db.now_iso()
    sent_at = case["sent_at"] or today
    due_at = case["due_at"] or _deadline_for(profile, sent_at)
    conn.execute(
        "UPDATE cases SET status='sent', channel='form', sent_at=?, due_at=?, updated_at=? WHERE id=?",
        (sent_at, due_at, now, case_id))
    conn.execute(
        "INSERT INTO messages (case_id, direction, kind, subject, body, created_at) VALUES (?, 'out', 'form', ?, ?, ?)",
        (case_id, "Manual opt-out submitted", note or "Submitted through the broker's opt-out page or letter.", now))
    _event(conn, "form_submitted", f"Manual opt-out submitted to {case['broker_name']}", case_id, case["broker_id"])
    return get_case(conn, case_id) or {}


def list_cases(conn: sqlite3.Connection, status: str = "", limit: int = 200, offset: int = 0) -> dict:
    where, args = "", []
    if status == "active":
        where = " WHERE c.status IN ('new', 'queued', 'sent', 'action_needed', 'replied')"
    elif status == "done":
        where = " WHERE c.status IN ('removed', 'rejected', 'skipped')"
    elif status == "attention":
        where = " WHERE " + ATTENTION_WHERE
        args += attention_args(db.today_iso())
    elif status in STATUS_KEYS:
        where = " WHERE c.status = ?"
        args.append(status)
    elif status:
        # Unknown filter: match nothing rather than fall through to "everything".
        where = " WHERE 0"
    base = (" FROM cases c JOIN brokers b ON b.id = c.broker_id" + where)
    total = conn.execute("SELECT COUNT(*) AS n" + base, args).fetchone()["n"]
    rows = conn.execute(
        "SELECT c.*, b.name AS broker_name, b.email AS broker_email, b.opt_out_url AS broker_opt_out_url,"
        " b.website AS broker_website, b.method AS broker_method, b.category AS broker_category,"
        " b.priority AS broker_priority,"
        " (SELECT classification FROM messages m WHERE m.case_id = c.id AND m.direction = 'in' ORDER BY m.id DESC LIMIT 1) AS last_classification,"
        " (SELECT substr(body, 1, 300) FROM messages m WHERE m.case_id = c.id AND m.direction = 'in' ORDER BY m.id DESC LIMIT 1) AS last_reply"
        + base + " ORDER BY c.id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    today = db.today_iso()
    items = []
    for r in rows:
        d = dict(r)
        d["overdue"] = bool(d["due_at"] and d["due_at"] < today and d["status"] in WAITING_STATUSES)
        d["followup_due"] = bool(d["next_followup_at"] and d["next_followup_at"] <= today
                                 and d["status"] in WAITING_STATUSES)
        items.append(d)
    return {"total": total, "items": items}


def add_note(conn: sqlite3.Connection, case_id: int, text: str) -> dict:
    if not text.strip():
        raise ValueError("note is empty")
    conn.execute(
        "INSERT INTO messages (case_id, direction, kind, body, created_at) VALUES (?, 'out', 'note', ?, ?)",
        (case_id, text.strip(), db.now_iso()))
    conn.execute("UPDATE cases SET updated_at = ? WHERE id = ?", (db.now_iso(), case_id))
    return get_case(conn, case_id) or {}


# --------------------------------------------------------------------------
# Sending health
# --------------------------------------------------------------------------

def trailing_failures(conn: sqlite3.Connection) -> int:
    """How many of the most recently processed messages failed in a row."""
    rows = conn.execute(
        "SELECT status FROM outbox WHERE status IN ('failed', 'sent', 'test')"
        " ORDER BY processed_at DESC, id DESC LIMIT 25").fetchall()
    n = 0
    for row in rows:
        if row["status"] != "failed":
            break
        n += 1
    return n


def sent_today_count(conn: sqlite3.Connection) -> int:
    """Real emails delivered today (UTC day, matching processed_at timestamps)."""
    return conn.execute(
        "SELECT COUNT(*) AS n FROM outbox WHERE status = 'sent' AND substr(processed_at, 1, 10) = ?",
        (db.now_iso()[:10],)).fetchone()["n"]


def sending_health(conn: sqlite3.Connection) -> dict:
    """Everything the UI needs to answer 'are my requests actually going out?'."""
    s = db.all_settings(conn)
    daily_limit = int(s.get("daily_limit", config.DEFAULT_DAILY_LIMIT) or 0)
    max_fail = int(s.get("max_consecutive_failures", config.DEFAULT_MAX_CONSECUTIVE_FAILURES) or 0)
    last = conn.execute(
        "SELECT status, processed_at, to_addr FROM outbox WHERE processed_at != ''"
        " ORDER BY processed_at DESC, id DESC LIMIT 1").fetchone()
    ok = conn.execute(
        "SELECT processed_at, to_addr FROM outbox WHERE status = 'sent'"
        " ORDER BY processed_at DESC, id DESC LIMIT 1").fetchone()
    err = conn.execute(
        "SELECT processed_at, to_addr, error FROM outbox WHERE status = 'failed'"
        " ORDER BY processed_at DESC, id DESC LIMIT 1").fetchone()
    def count(sql):
        return conn.execute(sql).fetchone()["n"]
    sent_today = sent_today_count(conn)
    consec = trailing_failures(conn)
    return {
        "last_attempt_at": last["processed_at"] if last else "",
        "last_attempt_status": last["status"] if last else "",
        "last_attempt_to": last["to_addr"] if last else "",
        "last_success_at": ok["processed_at"] if ok else "",
        "last_success_to": ok["to_addr"] if ok else "",
        "last_error": err["error"] if err else "",
        "last_error_at": err["processed_at"] if err else "",
        "last_error_to": err["to_addr"] if err else "",
        "consecutive_failures": consec,
        "max_consecutive_failures": max_fail,
        "failing": consec > 0,
        "sent_today": sent_today,
        "daily_limit": daily_limit,
        "daily_limit_reached": bool(daily_limit > 0 and sent_today >= daily_limit),
        "failed_total": count("SELECT COUNT(*) AS n FROM outbox WHERE status = 'failed'"),
        "sent_total": count("SELECT COUNT(*) AS n FROM outbox WHERE status = 'sent'"),
        "test_total": count("SELECT COUNT(*) AS n FROM outbox WHERE status = 'test'"),
        "queued_total": count("SELECT COUNT(*) AS n FROM outbox WHERE status = 'queued'"),
        "auto_pause_reason": s.get("auto_pause_reason", "") or "",
    }


def rerender_queued(conn: sqlite3.Connection) -> int:
    """Re-render every queued draft from the current profile + templates.

    Called after the profile or a template changes, so nothing waiting in the
    outbox still carries an old name, address or legal citation. Drafts that
    fail to render (broken template) are left untouched.
    """
    profile = get_profile(conn)
    rows = conn.execute("SELECT id, kind, case_id, broker_id FROM outbox WHERE status = 'queued'").fetchall()
    changed = 0
    for row in rows:
        if not row["broker_id"]:
            continue
        broker_row = conn.execute("SELECT * FROM brokers WHERE id = ?", (row["broker_id"],)).fetchone()
        if broker_row is None:
            continue
        broker = dict(broker_row)
        if not broker.get("email"):
            continue
        if row["kind"] == "followup":
            case = _case_row(conn, row["case_id"]) if row["case_id"] else None
            if case is None:
                continue
            rendered = letters.render(conn, "followup", broker, profile, case=case)
        else:
            rendered = letters.render(conn, letters.request_key(profile.get("regime", "generic")), broker, profile)
        if rendered.get("error"):
            continue
        conn.execute(
            "UPDATE outbox SET to_addr = ?, subject = ?, body = ? WHERE id = ? AND status = 'queued'",
            (broker["email"], rendered["subject"], rendered["body"], row["id"]))
        changed += 1
    if changed:
        _event(conn, "drafts", f"Re-rendered {changed} queued draft(s) from the current profile and templates")
    return changed


def _verification_summary(conn: sqlite3.Connection) -> dict:
    from . import verify as verify_mod  # local import: verify imports cases lazily
    return verify_mod.summary(conn)


def _privacy_summary(conn: sqlite3.Connection) -> dict:
    from . import scans as scans_mod  # local import: scans imports cases lazily
    return scans_mod.summary(conn)


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

def dashboard(conn: sqlite3.Connection) -> dict:
    profile = get_profile(conn)
    today = db.today_iso()
    reg = get_regime(profile.get("regime", "generic"))

    counts = {k: 0 for k in STATUS_KEYS}
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM cases GROUP BY status"):
        # A status key that is not in STATUSES (hand-edited DB) is counted, not KeyError'd.
        counts[row["status"]] = counts.get(row["status"], 0) + row["n"]

    total_brokers = conn.execute("SELECT COUNT(*) AS n FROM brokers WHERE active = 1").fetchone()["n"]
    coverages = [r["coverage"] for r in conn.execute("SELECT coverage FROM brokers WHERE active = 1")]
    relevant = sum(1 for c in coverages if coverage_matches(profile.get("regime", "generic"), c))

    overdue_rows = conn.execute(
        "SELECT c.id AS case_id, c.status, c.sent_at, c.due_at, c.channel, c.next_followup_at,"
        " b.id AS broker_id, b.name AS broker_name, b.email AS broker_email, b.opt_out_url"
        " FROM cases c JOIN brokers b ON b.id = c.broker_id"
        " WHERE c.status IN ('sent', 'replied', 'action_needed') AND c.due_at != '' AND c.due_at < ?"
        " ORDER BY c.due_at", (today,)).fetchall()
    overdue_ids = {r["case_id"] for r in overdue_rows}

    attention_rows = conn.execute(
        "SELECT c.id AS case_id, c.status, c.sent_at, c.due_at, c.channel, c.next_followup_at,"
        " b.id AS broker_id, b.name AS broker_name, b.email AS broker_email, b.opt_out_url,"
        " (SELECT classification FROM messages m WHERE m.case_id = c.id AND m.direction = 'in' ORDER BY m.id DESC LIMIT 1) AS last_classification,"
        " (SELECT substr(body, 1, 280) FROM messages m WHERE m.case_id = c.id AND m.direction = 'in' ORDER BY m.id DESC LIMIT 1) AS last_reply"
        " FROM cases c JOIN brokers b ON b.id = c.broker_id"
        " WHERE " + ATTENTION_WHERE +
        " ORDER BY CASE c.status WHEN 'action_needed' THEN 0 WHEN 'replied' THEN 1 ELSE 2 END, c.due_at",
        attention_args(today)).fetchall()
    attention = []
    for r in attention_rows:
        d = dict(r)
        d["overdue"] = d["case_id"] in overdue_ids
        d["followup_due"] = bool(d["next_followup_at"] and d["next_followup_at"] <= today)
        attention.append(d)

    todo_rows = conn.execute(
        "SELECT c.id AS case_id, c.channel, b.id AS broker_id, b.slug AS broker_slug, b.name AS broker_name,"
        " b.opt_out_url, b.email AS broker_email FROM cases c JOIN brokers b ON b.id = c.broker_id"
        " WHERE c.status = 'new' ORDER BY b.priority DESC, b.name LIMIT 80"
    ).fetchall()
    pm = brokers_mod.parent_map(conn)
    todo_items, todo_covered = [], []
    for r in todo_rows:
        row = dict(r)
        cover = pm.get(row.get("broker_slug") or "")
        if cover:
            row["covered_by"] = cover
            todo_covered.append(row)
        else:
            todo_items.append(row)
    todo_items = todo_items[:25]

    outbox = {
        "queued": conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status = 'queued'").fetchone()["n"],
        "failed": conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status = 'failed'").fetchone()["n"],
        "held": conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status = 'held'").fetchone()["n"],
        "sent": conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE status IN ('sent', 'test')").fetchone()["n"],
    }
    replies = conn.execute("SELECT COUNT(*) AS n FROM messages WHERE direction = 'in'").fetchone()["n"]
    removed = counts.get("removed", 0)
    in_flight = sum(counts.get(s, 0) for s in ("queued", "sent", "action_needed", "replied"))
    todo_count = counts.get("new", 0)
    events = [dict(r) for r in conn.execute(
        "SELECT e.*, b.name AS broker_name FROM events e LEFT JOIN brokers b ON b.id = e.broker_id"
        " ORDER BY e.id DESC LIMIT 20")]

    return {
        "profile_ready": profile_ready(profile),
        "regime": reg,
        "today": today,
        "brokers": {"total": total_brokers, "relevant": relevant},
        "counts": counts,
        "progress": {"removed": removed, "in_flight": in_flight, "todo": todo_count,
                     "not_started": max(relevant - (removed + in_flight + todo_count), 0), "relevant": relevant},
        "overdue": len(overdue_ids),
        "outbox": outbox,
        "sending": sending_health(conn),
        "verification": _verification_summary(conn),
        "privacy": _privacy_summary(conn),
        "replies": replies,
        "attention": attention,
        "todo": todo_items,
        "todo_covered": todo_covered,
        "events": events,
    }
