"""Reading broker replies: optional IMAP polling, manual paste, classification."""
from __future__ import annotations

import email
import imaplib
import re
from email.header import decode_header
from email.utils import parseaddr

from . import db, mailer
from .cases import _case_row, _event, add_days

CLASSIFICATIONS = [
    ("removed", "Removed / opted out"),
    ("action_needed", "Needs your action"),
    ("acknowledged", "Acknowledged"),
    ("rejected", "Refused / exemption claimed"),
    ("unknown", "Unclear"),
]

# Heuristic keyword rules, most specific outcome first. Replies vary wildly;
# treat these as a first pass and let the user override the case status.
_RULES: list[tuple[str, list[re.Pattern]]] = [
    ("removed", [
        re.compile(r"\b(?:has|have|been|is|was|are)\s+(?:now\s+)?(?:successfully\s+)?(?:removed|deleted|suppressed|unlisted|opted[\s-]?out)\b", re.I),
        re.compile(r"\b(?:removed|deleted|suppressed)\s+your\s+(?:personal\s+)?(?:information|data|record|listing|profile)", re.I),
        re.compile(r"no\s+longer\s+(?:appear|listed|show|have|display)", re.I),
        re.compile(r"opt[\s-]?out\s+(?:is\s+)?(?:complete|completed|confirmed|processed)", re.I),
        re.compile(r"record\s+(?:has\s+been|was)\s+(?:deleted|removed|suppressed)", re.I),
    ]),
    ("action_needed", [
        re.compile(r"\bverif(?:y|ication|ied)\b", re.I),
        re.compile(r"\bconfirm\s+(?:your|this)\s+(?:request|identity|email|e-mail|opt[\s-]?out|information)\b", re.I),
        re.compile(r"click\s+(?:here|the\s+link|on\s+the\s+link|below)", re.I),
        re.compile(r"\bupload\b", re.I),
        re.compile(r"\b(?:provide|send|submit)\s+(?:a\s+)?(?:copy\s+of\s+)?(?:your\s+)?(?:driver'?s?\s+licen[cs]e|passport|government[\s-]?issued|photo\s+id|identification)\b", re.I),
        re.compile(r"proof\s+of\s+(?:identity|address)", re.I),
        re.compile(r"confirmation\s+link", re.I),
        re.compile(r"respond\s+to\s+this\s+(?:e-?mail|message)\s+with", re.I),
        re.compile(r"please\s+(?:reply|confirm|provide|complete|click|verify)", re.I),
        re.compile(r"\b(?:reply|respond)\s+(?:to|with)\b.{0,60}\b(?:confirm|verif|opt[\s-]?out|remove)", re.I),
    ]),
    ("rejected", [
        re.compile(r"\b(?:cannot|can'?t|can\s+not|unable\s+to|won'?t|will\s+not)\b.{0,80}\b(?:comply|honou?r|process|delete|remove|opt)", re.I),
        re.compile(r"\b(?:deny|denied|denial|declin(?:e|ed)|refus(?:e|ed))\b", re.I),
        re.compile(r"\bexempt(?:ion|ed)?\b", re.I),
        re.compile(r"does\s+not\s+apply", re.I),
        re.compile(r"\b(?:FCRA|GLBA|HIPAA)\b"),
        re.compile(r"not\s+a\s+(?:data\s+broker|consumer\s+reporting)", re.I),
    ]),
    ("acknowledged", [
        re.compile(r"received\s+your\s+(?:request|e-?mail|inquiry|message)", re.I),
        re.compile(r"\backnowledge", re.I),
        re.compile(r"\bwill\s+(?:process|respond|review|handle|investigate)", re.I),
        re.compile(r"under\s+(?:investigation|review)", re.I),
        re.compile(r"\b(?:ticket|case|reference|request)\s*(?:number|no\.?|id|#)", re.I),
    ]),
]


def classify_reply(subject: str, body: str) -> str:
    text = f"{subject or ''}\n{body or ''}"
    for label, patterns in _RULES:
        if any(p.search(text) for p in patterns):
            return label
    return "unknown"


_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.I)
_TRAILING_PUNCT = ".,;:!?\u2026"
_CLOSERS = {")": "(", "]": "[", "}": "{", ">": "<"}


def extract_urls(text: str, limit: int = 8) -> list[str]:
    """Return the http(s) links contained in a reply, in order, de-duplicated.

    Reply bodies are untrusted text from brokers. Only http:// and https://
    URLs are returned (never mailto:, javascript:, data:, …), trailing sentence
    punctuation and unbalanced closing brackets are stripped, and overly long
    URLs are dropped. Used by the API to offer clickable links next to a reply.
    """
    urls: list[str] = []
    for raw in _URL_RE.findall(text or ""):
        url = raw.strip()
        changed = True
        while url and changed:
            changed = False
            while url and url[-1] in _TRAILING_PUNCT:
                url = url[:-1]
                changed = True
            for close, opener in _CLOSERS.items():
                if url.endswith(close) and url.count(close) > url.count(opener):
                    url = url[:-1]
                    changed = True
        rest = url.split("://", 1)[1] if "://" in url else ""
        host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split("@")[-1]
        hostname = host.split(":")[0].lower()
        if not hostname or ("." not in hostname and hostname != "localhost"):
            continue
        if len(url) > 1500:
            continue
        if url in urls:
            continue
        urls.append(url)
        if len(urls) >= limit:
            break
    return urls


def sanitize_reply(body: str, limit: int = 20000) -> str:
    """Drop quoted history and signatures so matching is not fooled by our own words."""
    out = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        if line.startswith(">"):
            continue
        if re.match(r"^\s*On .+ wrote:\s*$", line):
            break
        if line.strip() in ("-- ", "--"):
            break
        out.append(line)
    text = "\n".join(out).strip()
    return text[:limit]


def _apply_classification(conn, case: dict, classification: str) -> str:
    """Update case status from a reply. Returns the new status."""
    today = db.today_iso()
    status = case["status"]
    if status in ("removed", "skipped"):
        return status
    if classification == "removed":
        conn.execute(
            "UPDATE cases SET status='removed', next_followup_at='', updated_at=? WHERE id=?",
            (db.now_iso(), case["id"]))
        _event(conn, "reply_removed", f"{case['broker_name']} confirmed removal", case["id"], case["broker_id"])
        return "removed"
    if classification == "action_needed":
        conn.execute(
            "UPDATE cases SET status='action_needed', next_followup_at=?, updated_at=? WHERE id=?",
            (add_days(today, 3), db.now_iso(), case["id"]))
        _event(conn, "reply_action", f"{case['broker_name']} needs you to confirm or verify", case["id"], case["broker_id"])
        return "action_needed"
    if status in ("sent", "queued"):
        conn.execute("UPDATE cases SET status='replied', updated_at=? WHERE id=?", (db.now_iso(), case["id"]))
        _event(conn, "reply", f"Reply from {case['broker_name']} ({classification})", case["id"], case["broker_id"])
        return "replied"
    return status


def _find_case_for_message(conn, from_addr: str, in_reply_to: str, references: str, subject: str) -> dict | None:
    refs = f"{in_reply_to or ''} {references or ''}"
    for token in re.findall(r"<[^>]+>", refs):
        row = conn.execute(
            "SELECT case_id FROM messages WHERE message_id = ? AND direction = 'out' AND case_id IS NOT NULL LIMIT 1",
            (token.strip(),)).fetchone()
        if row:
            case = _case_row(conn, row["case_id"])
            if case:
                return case
    if from_addr:
        row = conn.execute(
            "SELECT c.id AS case_id FROM cases c JOIN brokers b ON b.id = c.broker_id"
            " WHERE lower(b.email) = lower(?) LIMIT 1", (from_addr,)).fetchone()
        if row:
            case = _case_row(conn, row["case_id"])
            if case:
                return case
    subj = (subject or "").strip()
    if subj:
        core = re.sub(r"^(re|fwd?|aw|sv)\s*:\s*", "", subj, flags=re.I).strip()
        if core:
            row = conn.execute(
                "SELECT case_id FROM messages WHERE direction = 'out' AND subject = ? AND case_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                (core,)).fetchone()
            if row:
                case = _case_row(conn, row["case_id"])
                if case:
                    return case
    return None


def record_reply(conn, *, case_id: int | None, subject: str, body: str, from_addr: str = "",
                 message_id: str = "", to_addr: str = "") -> dict:
    """Store an inbound reply (from IMAP or pasted by hand) and classify it."""
    if message_id:
        existing = conn.execute("SELECT id, case_id FROM messages WHERE message_id = ?", (message_id,)).fetchone()
        if existing:
            return {"duplicate": True, "message_id": existing["id"], "case_id": existing["case_id"]}
    case = _case_row(conn, case_id) if case_id else None
    clean = sanitize_reply(body)
    classification = classify_reply(subject, clean) if case else "unknown"
    cur = conn.execute(
        "INSERT INTO messages (case_id, direction, kind, subject, body, from_addr, to_addr, message_id, classification, created_at)"
        " VALUES (?, 'in', 'reply', ?, ?, ?, ?, ?, ?, ?)",
        (case["id"] if case else None, (subject or "")[:500], clean, from_addr, to_addr, message_id, classification, db.now_iso()))
    new_status = None
    if case:
        new_status = _apply_classification(conn, case, classification)
    return {"duplicate": False, "message_id": cur.lastrowid, "case_id": case["id"] if case else None,
            "classification": classification, "status": new_status}


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        parts = decode_header(value)
    except Exception:
        return value
    out = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            try:
                out.append(chunk.decode(charset or "utf-8", errors="replace"))
            except (LookupError, UnicodeError):
                out.append(chunk.decode("utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out)


def extract_body(msg) -> str:
    plain, html = None, None
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart" or part.get_filename():
                continue
            ctype = part.get_content_type()
            try:
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or "utf-8"
                text = payload.decode(charset, errors="replace")
            except Exception:
                continue
            if ctype == "text/plain" and plain is None:
                plain = text
            elif ctype == "text/html" and html is None:
                html = text
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload is not None:
                text = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                if msg.get_content_type() == "text/html":
                    html = text
                else:
                    plain = text
        except Exception:
            pass
    if plain is not None:
        return plain
    if html is not None:
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"&amp;", "&", text)
        return re.sub(r"[ \t]+", " ", text).strip()
    return ""


def poll_inbox(conn, limit: int = 100) -> dict:
    """Fetch unseen-by-UID mail over IMAP, store and classify replies."""
    s = mailer.settings(conn)
    host = (s.get("imap_host") or "").strip()
    user = (s.get("imap_user") or "").strip()
    if not host or not user:
        raise ValueError("IMAP is not configured. Add host, port, username and password in Settings.")
    port = int(s.get("imap_port") or 993)
    password = s.get("imap_password") or ""
    mailbox_name = s.get("imap_mailbox") or "INBOX"
    last_uid = int(s.get("imap_last_uid") or 0)

    try:
        if port == 143:
            M = imaplib.IMAP4(host, port, timeout=30)
            try:
                M.starttls()
            except Exception:
                pass
        else:
            M = imaplib.IMAP4_SSL(host, port, timeout=30)
    except OSError as exc:
        raise ValueError(f"Cannot reach IMAP server {host}:{port}: {exc}") from exc
    try:
        M.login(user, password)
        M.select(mailbox_name, readonly=True)
        typ, data = M.uid("SEARCH", None, f"UID {last_uid + 1}:*")
        if typ != "OK":
            raise ValueError("IMAP search failed")
        uids = [int(u) for u in (data[0] or b"").split() if u.isdigit()]
        uids = sorted(u for u in uids if u > last_uid)[:limit]
        result = {"fetched": 0, "stored": 0, "matched": 0, "duplicates": 0, "new": 0, "last_uid": last_uid}
        for uid in uids:
            typ, msg_data = M.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if typ != "OK" or not msg_data:
                continue
            raw = None
            for part in msg_data:
                if isinstance(part, tuple) and isinstance(part[1], bytes):
                    raw = part[1]
                    break
            if raw is None:
                continue
            msg = email.message_from_bytes(raw)
            subject = _decode(msg.get("Subject"))
            from_addr = parseaddr(msg.get("From") or "")[1].strip().lower()
            msg_id = (msg.get("Message-ID") or "").strip()
            body = extract_body(msg)
            case = _find_case_for_message(conn, from_addr, msg.get("In-Reply-To") or "",
                                          msg.get("References") or "", subject)
            res = record_reply(conn, case_id=case["id"] if case else None, subject=subject,
                               body=body, from_addr=from_addr, message_id=msg_id)
            result["fetched"] += 1
            if res["duplicate"]:
                result["duplicates"] += 1
            else:
                result["stored"] += 1
                if case:
                    result["matched"] += 1
                else:
                    result["new"] += 1
            last_uid = max(last_uid, uid)
            db.set_setting(conn, "imap_last_uid", last_uid)
            conn.commit()
        result["last_uid"] = last_uid
        if result["stored"]:
            _event(conn, "inbox", f"Inbox check: {result['stored']} new repl(ies), {result['matched']} matched to cases")
        return result
    except imaplib.IMAP4.error as exc:
        raise ValueError(f"IMAP error: {exc}") from exc
    finally:
        try:
            M.logout()
        except Exception:
            pass
