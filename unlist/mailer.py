"""SMTP delivery and the background outbox worker."""
from __future__ import annotations

import base64
import smtplib
import ssl
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from . import config, db
from .cases import _case_row, _event, _deadline_for, add_days, sent_today_count, trailing_failures
from .cases import get_case  # noqa: F401  (re-export for routes)
from .cases import get_profile

DEFAULT_SETTINGS = {
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_security": "starttls",  # starttls | ssl | none
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from_name": "",
    "smtp_from_email": "",
    "reply_to": "",
    "dry_run": True,
    "test_recipient": "",
    "send_interval": 4,
    "worker_paused": False,
    "daily_limit": config.DEFAULT_DAILY_LIMIT,
    "max_consecutive_failures": config.DEFAULT_MAX_CONSECUTIVE_FAILURES,
    "auto_pause_reason": "",
    "imap_host": "",
    "imap_port": 993,
    "imap_user": "",
    "imap_password": "",
    "imap_mailbox": "INBOX",
    "imap_last_uid": 0,
    "ca_last_refresh": "",
    "ai_enabled": True,
    "ai_api_key": "",
    "ai_base_url": "https://ollama.com",
    "ai_model": "gpt-oss:120b",
    "verify_delay_days": 7,
    "verify_proxy": "",
    "verify_solver_url": "",
}

SECRET_KEYS = ("smtp_password", "imap_password", "ai_api_key", "verify_proxy")


def ensure_defaults(conn) -> None:
    for key, value in DEFAULT_SETTINGS.items():
        if key.startswith("ai_"):
            # AI keys are not seeded into the database: env vars (OLLAMA_API_KEY …)
            # should work until the user saves values in Settings → AI help, and
            # mailer.settings() still merges these defaults for display.
            continue
        if db.get_setting(conn, key, None) is None:
            db.set_setting(conn, key, value)


def settings(conn) -> dict:
    s = dict(DEFAULT_SETTINGS)
    s.update(db.all_settings(conn))
    return s


def public_settings(conn) -> dict:
    s = settings(conn)
    for k in SECRET_KEYS:
        s[f"{k}_set"] = bool(s.get(k))
        s[k] = ""
    s["smtp_configured"] = bool(s.get("smtp_host") and (s.get("smtp_from_email") or s.get("smtp_user")))
    s["imap_configured"] = bool(s.get("imap_host") and s.get("imap_user"))
    return s


def save_settings(conn, data: dict) -> dict:
    allowed = set(DEFAULT_SETTINGS) - {"imap_last_uid", "ca_last_refresh", "auto_pause_reason"}
    for key, value in data.items():
        if key not in allowed:
            continue
        if key in SECRET_KEYS and (value in ("", None)):
            continue  # blank means "keep existing"
        if key in ("smtp_port", "imap_port", "send_interval", "daily_limit", "max_consecutive_failures",
                   "verify_delay_days"):
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
        if key in ("dry_run", "worker_paused"):
            value = bool(value)
            if key == "worker_paused" and not value:
                db.set_setting(conn, "auto_pause_reason", "")  # resuming clears an auto-pause reason
        if key == "smtp_security" and value not in ("starttls", "ssl", "none"):
            continue
        if key == "ai_enabled":
            value = bool(value)
        if key == "ai_base_url":
            value = str(value).strip().rstrip("/") or "https://ollama.com"
            if not value.startswith(("http://", "https://")):
                value = "https://" + value
        if key == "ai_model":
            value = str(value).strip()[:120]
        if key == "ai_api_key":
            value = str(value).strip()
        if key == "send_interval":
            value = max(0, min(int(value), 600))
        if key == "daily_limit":
            value = max(0, min(int(value), 100000))
        if key == "max_consecutive_failures":
            value = max(1, min(int(value), 100))
        if key == "verify_delay_days":
            value = max(0, min(int(value), 60))
        if key == "verify_proxy":
            value = str(value).strip()
        if key == "verify_solver_url":
            value = str(value).strip().rstrip("/")
            if value and not value.startswith(("http://", "https://")):
                value = "http://" + value
        db.set_setting(conn, key, value)
    return public_settings(conn)


def sender_address(s: dict) -> str:
    return (s.get("smtp_from_email") or s.get("smtp_user") or "").strip()


def send_via_smtp(s: dict, to_addr: str, subject: str, body: str) -> str:
    """Send one plain-text email. Returns the Message-ID. Raises on failure."""
    host = (s.get("smtp_host") or "").strip()
    from_addr = sender_address(s)
    if not host:
        raise RuntimeError("SMTP host is not configured")
    if not from_addr:
        raise RuntimeError("Sender email is not configured")
    port = int(s.get("smtp_port") or 587)
    security = s.get("smtp_security") or "starttls"

    # "none" is kept only for a plaintext relay that needs no login (e.g. a
    # local sink or a trusted LAN relay). Credentials are never sent over an
    # unencrypted connection: with security "none" and a username configured,
    # sending is refused instead of handing the password to the network in the
    # clear. Use STARTTLS or SSL/TLS to authenticate.
    if security not in ("ssl", "starttls") and (s.get("smtp_user") or s.get("smtp_password")):
        raise RuntimeError(
            "Refusing to send: SMTP security is set to \"none\" but a username/password is configured, "
            "which would transmit the password in plaintext. Set Security to STARTTLS or SSL/TLS, "
            "or clear the username to use an unauthenticated relay.")

    msg = EmailMessage()
    msg["From"] = formataddr((s.get("smtp_from_name") or "", from_addr))
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    reply_to = (s.get("reply_to") or "").strip()
    if reply_to:
        msg["Reply-To"] = reply_to
    msg_id = make_msgid(domain=from_addr.split("@")[-1] or "unlist.local")
    msg["Message-ID"] = msg_id
    msg.set_content(body, subtype="plain", charset="utf-8")

    gmail_hint = ("For Gmail this means the password is not a Google App Password: create a "
                  "16-letter App Password in Google Account → Security → 2-Step Verification → "
                  "App passwords and paste that instead of your normal account password.")
    ctx = ssl.create_default_context()
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=30, context=ctx)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
    try:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
        if s.get("smtp_user"):
            try:
                server.login(s["smtp_user"], s.get("smtp_password") or "")
            except smtplib.SMTPAuthenticationError as exc:
                reply = exc.smtp_error.decode("utf-8", "replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
                reply = " ".join(reply.split())[:200]
                app_pw = (exc.smtp_code == 534 or "Application-specific password" in reply
                          or "BadCredentials" in reply or "InvalidSecondFactor" in reply)
                raise RuntimeError(
                    f"SMTP login rejected ({exc.smtp_code}): {reply}."
                    + (" App-specific password required — " + gmail_hint if app_pw else "")
                ) from exc
            except smtplib.SMTPServerDisconnected as exc:
                raise RuntimeError("SMTP server closed the connection during login (usually a rejected password). " + gmail_hint) from exc
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass
    return msg_id


def effective_recipient(s: dict, to_addr: str) -> tuple[str, str, bool]:
    """Return (actual_to, subject_prefix, is_test)."""
    test = (s.get("test_recipient") or "").strip()
    if test:
        return test, f"[TEST → {to_addr}] ", True
    return to_addr, "", False


def _reply_text(msg) -> str:
    if isinstance(msg, bytes):
        msg = msg.decode("utf-8", "replace")
    return " ".join(str(msg).split())


def probe_smtp(conn) -> dict:
    """Step-by-step SMTP check that surfaces the server's real AUTH reply.

    smtplib's login() hides Gmail's "534 5.7.9 Application-specific password
    required" behind a disconnect; this sends AUTH PLAIN by hand so the user
    sees exactly what the server said and where it failed.
    """
    s = settings(conn)
    host = (s.get("smtp_host") or "").strip()
    port = int(s.get("smtp_port") or 587)
    security = s.get("smtp_security") or "starttls"
    user = (s.get("smtp_user") or "").strip()
    password = s.get("smtp_password") or ""
    from_addr = sender_address(s)
    gmail_hint = ("Gmail requires a 16-letter App Password: Google Account → Security → "
                  "2-Step Verification → App passwords. Your normal Gmail password (or an "
                  "account without 2-Step Verification) is rejected for SMTP.")

    steps: list[dict] = []
    out = {"ok": False, "steps": steps, "error": "", "hint": "", "server_reply": ""}

    def add(name, ok, detail=""):
        steps.append({"name": name, "ok": bool(ok), "detail": _reply_text(detail)[:300]})

    if not host:
        add("Configuration", False, "SMTP host is empty")
        out["error"] = "SMTP host is empty — enter it above and save first."
        return out
    if not from_addr:
        add("Configuration", False, "Sender email is empty")
        out["error"] = "Sender email is empty — enter it above and save first."
        return out
    add("Configuration", True, f"{host}:{port} ({security}), sender {from_addr}")

    server = None
    try:
        ctx = ssl.create_default_context()
        if security == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
        add("Connect", True, f"TCP connected to {host}:{port}")
        code, msg = server.ehlo()
        add("EHLO", code == 250, _reply_text(msg) or f"code {code}")
        if code != 250:
            out["error"] = f"Server refused EHLO ({code})."
            return out
        if security == "starttls":
            code, msg = server.starttls(context=ctx)
            add("STARTTLS", code == 220, _reply_text(msg) or f"code {code}")
            if code != 220:
                out["error"] = f"STARTTLS failed ({code}). Try SSL/TLS on port 465 instead."
                return out
            code, msg = server.ehlo()
            add("EHLO over TLS", code == 250, "TLS session ready")
        if not user:
            add("Login", True, "no username configured — skipped")
            out["ok"] = True
            return out
        if security == "none":
            # Same rule as send_via_smtp: never transmit credentials in the clear.
            add("Login", False, "skipped — security is \"none\" (plaintext), AUTH would expose the password")
            out["error"] = ("A username is configured but Security is \"none\": unlist will not send the "
                            "password over an unencrypted connection. Set Security to STARTTLS or SSL/TLS.")
            return out
        token = base64.b64encode(b"\x00" + user.encode() + b"\x00" + password.encode()).decode()
        code, msg = server.docmd("AUTH", "PLAIN " + token)
        reply = _reply_text(msg)
        if code == 235:
            add("Login", True, "AUTH PLAIN accepted")
            out["ok"] = True
            return out
        add("Login", False, f"AUTH PLAIN → {code}: {reply}")
        out["server_reply"] = f"{code} {reply}"
        out["error"] = f"The server rejected the login ({code})."
        if code == 534 or "Application-specific password" in reply or "BadCredentials" in reply or "InvalidSecondFactor" in reply:
            out["hint"] = gmail_hint
        elif code == 535:
            out["hint"] = ("Check the username and password / app password for this mail provider. "
                           "Many providers need an app password when 2-factor authentication is on.")
        elif code == 530:
            out["hint"] = "The server requires STARTTLS before login — set Security to STARTTLS or SSL/TLS."
        return out
    except smtplib.SMTPServerDisconnected as exc:
        add("Login", False, f"Server closed the connection during AUTH: {exc}")
        out["error"] = "The server closed the connection during login."
        out["hint"] = gmail_hint
    except smtplib.SMTPAuthenticationError as exc:
        add("Login", False, f"{exc.smtp_code}: {_reply_text(exc.smtp_error)}")
        out["server_reply"] = f"{exc.smtp_code} {_reply_text(exc.smtp_error)}"
        out["error"] = f"The server rejected the login ({exc.smtp_code})."
        if exc.smtp_code == 534 or "Application-specific password" in out["server_reply"]:
            out["hint"] = gmail_hint
    except Exception as exc:
        add("Connect", False, f"{type(exc).__name__}: {exc}")
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass
    return out


def send_test_email(conn) -> dict:
    s = settings(conn)
    if not (s.get("smtp_host") and sender_address(s)):
        raise RuntimeError("Configure SMTP host and sender address first")
    to_addr = (s.get("test_recipient") or sender_address(s)).strip()
    subject = "unlist test message"
    body = ("This is a test message from your self-hosted unlist instance. "
            "If you can read this, SMTP is configured correctly.\n")
    msg_id = send_via_smtp(s, to_addr, subject, body)
    _event(conn, "smtp", f"Test email sent to {to_addr}")
    return {"ok": True, "to": to_addr, "message_id": msg_id}


# --------------------------------------------------------------------------
# Outbox processing
# --------------------------------------------------------------------------

def process_once(db_file: str | None = None) -> str:
    """Process at most one queued outbox message.

    Returns 'idle' (nothing to do / paused / dry run), 'sent', 'test' or 'failed'.
    """
    conn = db.connect(db_file)
    try:
        s = settings(conn)
        if s.get("worker_paused") or s.get("dry_run"):
            return "idle"
        if not (s.get("smtp_host") and sender_address(s)):
            return "idle"
        daily_limit = int(s.get("daily_limit") or 0)
        if daily_limit > 0 and sent_today_count(conn) >= daily_limit:
            return "capped"
        row = conn.execute(
            "SELECT * FROM outbox WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
        if row is None:
            return "idle"
        item = dict(row)
        # Claim the row and COMMIT before touching the network. From here on the
        # message is 'sending', not 'queued', so a crash or restart can never
        # pick it up and send the same DSAR twice (stale claims are reconciled
        # to 'failed' on worker start, never silently resent).
        now = db.now_iso()
        today = db.today_iso()
        cur = conn.execute(
            "UPDATE outbox SET status='sending', claimed_at=?, processed_at=? WHERE id=? AND status='queued'",
            (now, now, item["id"]))
        conn.commit()
        if not cur.rowcount:
            return "idle"
        actual_to, prefix, is_test = effective_recipient(s, item["to_addr"])
        # Pre-send data-presence gate: request emails to searchable brokers are held
        # when the scan says "possible match, unconfirmed" or "no listing found".
        if item.get("kind") == "request":
            gate_error = ""
            try:
                from . import scans as scans_mod
                gate = scans_mod.pre_send_gate(conn, item["broker_id"], force=False)
            except Exception as exc:
                # Fail closed: an error inside the gate must not send ungated.
                gate_error = f"Pre-send check failed, so the message was not sent: {type(exc).__name__}: {exc}"
                gate = {"allow": False, "status": "error", "reason": gate_error}
            if not gate["allow"]:
                status = "failed" if gate_error else "held"
                conn.execute("UPDATE outbox SET status=?, error=?, claimed_at='' WHERE id=?",
                             (status, gate["reason"][:500], item["id"]))
                _event(conn, "gate_error" if gate_error else "held",
                       f"{item['to_addr']}: {gate['reason']}", item["case_id"], item["broker_id"])
                conn.commit()
                return status
        try:
            msg_id = send_via_smtp(s, actual_to, prefix + item["subject"], item["body"])
        except Exception as exc:
            conn.execute("UPDATE outbox SET status='failed', error=?, claimed_at='' WHERE id=?",
                         (str(exc)[:500], item["id"]))
            _event(conn, "send_failed", f"{item['to_addr']}: {exc}", item["case_id"], item["broker_id"])
            streak = trailing_failures(conn)
            max_fail = int(s.get("max_consecutive_failures") or 0)
            if max_fail > 0 and streak >= max_fail and not s.get("worker_paused"):
                reason = f"{streak} failures in a row — last error: {str(exc)[:240]}"
                db.set_setting(conn, "worker_paused", True)
                db.set_setting(conn, "auto_pause_reason", reason)
                _event(conn, "auto_paused", "Sending paused automatically after " + reason,
                       item["case_id"], item["broker_id"])
            conn.commit()
            return "failed"

        if is_test:
            conn.execute(
                "UPDATE outbox SET status='test', test_to=?, message_id=?, processed_at=?, error='', claimed_at='' WHERE id=?",
                (actual_to, msg_id, now, item["id"]))
            _event(conn, "test_sent", f"TEST copy of '{item['subject']}' sent to {actual_to} (not counted as sent to {item['to_addr']})",
                   item["case_id"], item["broker_id"])
            conn.commit()
            return "test"

        conn.execute(
            "UPDATE outbox SET status='sent', message_id=?, processed_at=?, error='', claimed_at='' WHERE id=?",
            (msg_id, now, item["id"]))
        case = _case_row(conn, item["case_id"]) if item["case_id"] else None
        if case:
            conn.execute(
                "INSERT INTO messages (case_id, direction, kind, subject, body, from_addr, to_addr, message_id, created_at)"
                " VALUES (?, 'out', ?, ?, ?, ?, ?, ?, ?)",
                (case["id"], item["kind"], prefix + item["subject"], item["body"],
                 sender_address(s), actual_to, msg_id, now))
            profile = get_profile(conn)
            if item["kind"] == "request":
                sent_at = case["sent_at"] or today
                due_at = case["due_at"] or _deadline_for(profile, sent_at)
                conn.execute(
                    "UPDATE cases SET status='sent', sent_at=?, due_at=?, next_followup_at='', updated_at=? WHERE id=?",
                    (sent_at, due_at, now, case["id"]))
                _event(conn, "sent", f"Request emailed to {case['broker_name']} <{item['to_addr']}>", case["id"], case["broker_id"])
            else:  # followup
                conn.execute(
                    "UPDATE cases SET followups = followups + 1, next_followup_at=?, updated_at=? WHERE id=?",
                    (add_days(today, 14), now, case["id"]))
                _event(conn, "followup_sent", f"Follow-up emailed to {case['broker_name']} <{item['to_addr']}>",
                       case["id"], case["broker_id"])
        conn.commit()
        return "sent"
    finally:
        conn.close()


STALE_CLAIM_MINUTES = 15  # a claim older than this survived any possible SMTP timeout (30 s connect + login)


def reconcile_sending(conn) -> int:
    """Settle outbox rows left in 'sending' by a crash or restart.

    A row is claimed as 'sending' before the SMTP call and finalized afterwards,
    so a stale claim means the process died mid-send. We cannot know whether the
    server accepted the message, so the row is marked FAILED with an explanation
    and an event — never silently requeued, which could send the DSAR twice.
    Safe to call at any time: only claims older than STALE_CLAIM_MINUTES count.
    """
    cutoff = _iso_minutes_ago(STALE_CLAIM_MINUTES)
    rows = conn.execute(
        "SELECT id, case_id, broker_id, to_addr, claimed_at FROM outbox WHERE status = 'sending'"
        " AND (claimed_at = '' OR claimed_at < ?)", (cutoff,)).fetchall()
    for r in rows:
        conn.execute(
            "UPDATE outbox SET status='failed', claimed_at='', error=? WHERE id=?",
            ("Interrupted: the sender stopped while this message was being sent. "
             "Check whether it arrived before retrying.", r["id"]))
        _event(conn, "send_interrupted",
               f"{r['to_addr']}: sender stopped mid-send; marked failed rather than resent automatically",
               r["case_id"], r["broker_id"])
    conn.commit()
    return len(rows)


def _iso_minutes_ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def retry_all_failed(conn) -> int:
    """Requeue every failed message (after fixing SMTP settings)."""
    cur = conn.execute(
        "UPDATE outbox SET status='queued', error='', processed_at='' WHERE status='failed'")
    n = cur.rowcount or 0
    if n:
        _event(conn, "retry_all", f"Requeued {n} failed message(s)")
    return n


CANCELABLE = ("queued", "failed", "test", "held")


def cancel_outbox(conn, outbox_id: int) -> dict:
    row = conn.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
    if row is None:
        raise ValueError("outbox item not found")
    item = dict(row)
    if item["status"] not in CANCELABLE:
        raise ValueError(f"cannot cancel an item that is {item['status']}")
    conn.execute("UPDATE outbox SET status='cancelled', processed_at=? WHERE id=?", (db.now_iso(), outbox_id))
    if item["case_id"]:
        case = conn.execute("SELECT * FROM cases WHERE id = ?", (item["case_id"],)).fetchone()
        if case and not case["sent_at"] and case["status"] in ("queued", "new"):
            in_flight = conn.execute(
                "SELECT COUNT(*) AS n FROM outbox WHERE case_id = ? AND status = 'sending'", (case["id"],)).fetchone()["n"]
            if in_flight:
                raise ValueError("a message for this case is being sent right now — wait for it to finish")
            # Never sent: drop the case so the broker returns to "not started".
            # Every non-final outbox row of the case goes with it — a held or
            # failed draft left behind would be orphaned and could still be
            # sent later by "retry all failed".
            leftovers = conn.execute(
                "SELECT id, kind, status FROM outbox WHERE case_id = ? AND status IN ('queued','held','failed','test')",
                (case["id"],)).fetchall()
            for lf in leftovers:
                _event(conn, "cancelled", f"Removed orphaned {lf['status']} {lf['kind']} draft (outbox #{lf['id']})",
                       None, item["broker_id"])
            conn.execute("DELETE FROM outbox WHERE case_id = ? AND status IN ('queued', 'held', 'cancelled', 'failed', 'test')",
                         (case["id"],))
            conn.execute("DELETE FROM cases WHERE id = ?", (case["id"],))
            _event(conn, "cancelled", f"Removed queued request for {item['to_addr']}", None, item["broker_id"])
            return {"ok": True, "case_deleted": True}
        _event(conn, "cancelled", f"Cancelled queued message to {item['to_addr']}", item["case_id"], item["broker_id"])
    return {"ok": True, "case_deleted": False}


def retry_outbox(conn, outbox_id: int) -> dict:
    row = conn.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
    if row is None:
        raise ValueError("outbox item not found")
    if row["status"] not in ("failed", "held"):
        raise ValueError("only failed or held messages can be retried")
    conn.execute("UPDATE outbox SET status='queued', error='', processed_at='' WHERE id=?", (outbox_id,))
    return {"ok": True}


class Worker(threading.Thread):
    """Single background thread that drains the outbox one email at a time."""

    def __init__(self, db_file: str | None = None):
        super().__init__(daemon=True, name="unlist-worker")
        self._stop_event = threading.Event()
        self.db_file = db_file

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            interval = 2.0
            try:
                result = process_once(self.db_file)
                if result in ("sent", "test", "failed"):
                    conn = db.connect(self.db_file)
                    try:
                        interval = max(0.0, float(settings(conn).get("send_interval") or 4))
                    finally:
                        conn.close()
                elif result == "capped":
                    interval = 10.0
                else:
                    interval = 1.5
                    # idle moment: run one due removal-verification check, if any
                    from . import verify
                    if verify.process_due_one(self.db_file) == "checked":
                        interval = 8.0
            except Exception:
                traceback.print_exc()
                interval = 5.0
            self._stop_event.wait(interval)


_worker: Worker | None = None
_worker_lock = threading.Lock()


def start_worker(db_file: str | None = None) -> Worker | None:
    global _worker
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return _worker
        # Settle claims left behind by a previous process before anything new goes out.
        conn = db.connect(db_file)
        try:
            reconcile_sending(conn)
        finally:
            conn.close()
        _worker = Worker(db_file)
        _worker.start()
        return _worker


def stop_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is not None:
            _worker.stop()
            _worker = None
