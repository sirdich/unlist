"""Flask app: JSON API + single-page UI, plus the background worker lifecycle."""
from __future__ import annotations

import atexit
import hmac
import sqlite3
import urllib.error
from datetime import date

from flask import Flask, g, jsonify, render_template, request

from . import __version__, ai, brokers, cases, config, db, inbox, letters, mailer, scans, statutes, verify

TEMPLATE_LABELS = {
    "request_ccpa": "Request — California (CCPA/CPRA)",
    "request_us": "Request — other US states",
    "request_gdpr": "Request — EU/EEA (GDPR)",
    "request_uk": "Request — United Kingdom (UK GDPR)",
    "request_generic": "Request — generic / other countries",
    "followup": "Follow-up — overdue request",
}
SECRET_DELETE = "__delete__"  # PUT /api/settings value that clears a stored secret


def create_app(db_file: str | None = None, start_worker_thread: bool | None = None) -> Flask:
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config["DB_FILE"] = str(db_file) if db_file else str(config.db_path())
    app.json.sort_keys = False

    conn = db.connect(app.config["DB_FILE"])
    try:
        db.init_db(conn)
        letters.ensure_templates(conn)
        mailer.ensure_defaults(conn)
        brokers.ensure_seeded(conn)
        verify.ensure_scheduled(conn)
        conn.commit()
    finally:
        conn.close()

    if start_worker_thread is None:
        start_worker_thread = config.workers_enabled()
    if start_worker_thread:
        mailer.start_worker(app.config["DB_FILE"])
        atexit.register(mailer.stop_worker)

    # ------------------------------------------------------------- access
    # Every /api route needs the token (UNLIST_API_TOKEN, else generated and
    # persisted 0600 in the data dir). No allowlist: a custom header or Bearer
    # token cannot be sent cross-origin without a CORS preflight, which we
    # never answer, so browsers block the call before it reaches us.
    token = config.api_token(create=not app.config.get("TESTING"))
    app.config["API_TOKEN"] = token
    app.config["TOKEN_PATH"] = str(config.token_path())
    if not app.config.get("TESTING"):
        app.logger.warning("unlist API token: %s (also saved to %s; Settings → API access shows it again)",
                            token or "(none — API disabled?)", app.config["TOKEN_PATH"])
    allowed_hosts = {"localhost", "127.0.0.1", "::1"}
    bind = config.host().strip("[]").lower()
    if bind not in ("", "0.0.0.0", "::", "[::]"):
        allowed_hosts.add(bind)
    allowed_hosts |= config.allowed_hosts()

    def _presented_token() -> str:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        else:
            supplied = request.headers.get(config.TOKEN_HEADER, "").strip()
        return supplied if token and hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")) else ""

    @app.before_request
    def _api_access_guard():
        # DNS-rebinding guard: a page on evil.tld resolving to 127.0.0.1 sends
        # Host: evil.tld — refuse before touching any data.
        host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in allowed_hosts and not host.endswith(".localhost"):
            return bad("host not allowed (set UNLIST_ALLOWED_HOSTS)", 403)
        if request.path.startswith("/api/") and not _presented_token():
            return bad("missing or invalid API token — send it as X-Unlist-Token or "
                       "Authorization: Bearer (it is printed in the server startup log)", 401)
        return None

    # ------------------------------------------------------------------ db
    def conn_() -> sqlite3.Connection:
        if "conn" not in g:
            g.conn = db.connect(app.config["DB_FILE"])
        return g.conn

    @app.teardown_appcontext
    def _close(_exc):
        c = g.pop("conn", None)
        if c is not None:
            c.close()

    def body(required: bool = False) -> dict:
        """JSON object body. Malformed JSON (or a non-object) is a 400, never {}."""
        raw = request.get_data()
        if not raw.strip():
            if required:
                raise ValueError("request body must be a JSON object") from None
            return {}
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError("request body must be a valid JSON object") from None
        return data

    def bad(msg: str, status: int = 400):
        return jsonify({"error": msg}), status

    @app.errorhandler(ValueError)
    def _value_error(exc):
        return bad(str(exc), 400)

    @app.errorhandler(ai.AIError)
    def _ai_error(exc):
        return bad(str(exc), getattr(exc, "status", 502))

    @app.errorhandler(404)
    def _not_found(_exc):
        if request.path.startswith("/api/"):
            return bad("not found", 404)
        return render_template("index.html"), 404

    @app.errorhandler(405)
    def _method_not_allowed(_exc):
        if request.path.startswith("/api/"):
            return bad("method not allowed", 405)
        return "method not allowed", 405

    @app.errorhandler(500)
    def _server_error(_exc):
        if request.path.startswith("/api/"):
            return bad("internal error (see server log)", 500)
        return "internal error", 500

    # --------------------------------------------------------------- pages
    @app.get("/")
    def index():
        return render_template("index.html", version=__version__)

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True, "version": __version__})

    # --------------------------------------------------------------- state
    @app.get("/api/state")
    def api_state():
        c = conn_()
        p = cases.get_profile(c)
        settings = mailer.public_settings(c)
        return jsonify({
            "version": __version__,
            "profile": p,
            "profile_ready": cases.profile_ready(p),
            "regime": statutes.regime(p.get("regime", "generic")),
            "regimes": [statutes.REGIMES[k] for k in statutes.REGIME_KEYS],
            "statuses": cases.STATUSES,
            "classifications": inbox.CLASSIFICATIONS,
            "settings": settings,
            "dashboard": cases.dashboard(c),
            "facets": brokers.facets(c),
            "seed": db.get_setting(c, "seed_loaded"),
            "identity_block": letters.profile_context(p)["identity_block"],
            "ai": ai.config(c)["public"],
            "template_keys": [{"key": k, "label": TEMPLATE_LABELS.get(k, k)} for k in letters.TEMPLATE_KEYS],
        })

    @app.get("/api/dashboard")
    def api_dashboard():
        return jsonify(cases.dashboard(conn_()))

    # -------------------------------------------------------------- profile
    @app.put("/api/profile")
    def api_profile_save():
        c = conn_()
        p = cases.save_profile(c, body())
        db.add_event(c, "profile", "Profile updated")
        rerendered = cases.rerender_queued(c)
        c.commit()
        return jsonify({"profile": p, "profile_ready": cases.profile_ready(p),
                        "rerendered": rerendered,
                        "regime": statutes.regime(p.get("regime", "generic")),
                        "dashboard": cases.dashboard(c)})

    # -------------------------------------------------------------- brokers
    @app.get("/api/brokers")
    def api_brokers():
        c = conn_()
        a = request.args
        limit = max(1, min(int(a.get("limit") or 50), 200))
        offset = max(0, int(a.get("offset") or 0))
        res = brokers.list_brokers(
            c,
            q=(a.get("q") or "").strip(),
            regime=a.get("regime") or "",
            channel=a.get("channel") or "",
            method=a.get("method") or "",
            category=a.get("category") or "",
            status=a.get("status") or "",
            sort=a.get("sort") or "default",
            limit=limit, offset=offset,
        )
        res["broker_count"] = brokers.broker_count(c)
        return jsonify(res)

    @app.get("/api/brokers/ids")
    def api_broker_ids():
        c = conn_()
        a = request.args
        res = brokers.list_brokers(
            c, q=(a.get("q") or "").strip(), regime=a.get("regime") or "",
            channel=a.get("channel") or "", method=a.get("method") or "",
            category=a.get("category") or "", status=a.get("status") or "",
            sort=a.get("sort") or "default", limit=100000, offset=0)
        return jsonify({"ids": [r["id"] for r in res["items"]], "total": res["total"]})

    @app.post("/api/brokers/queue")
    def api_brokers_queue():
        c = conn_()
        data = body()
        ids = data.get("ids") or []
        if not isinstance(ids, list) or not ids:
            raise ValueError("no brokers selected") from None
        if len(ids) > 2000:
            raise ValueError("too many brokers in one request (max 2000)") from None
        clean_ids = []
        for i in ids:
            try:
                clean_ids.append(int(i))
            except (TypeError, ValueError):
                raise ValueError("invalid broker id") from None
        summary = cases.queue_many(c, clean_ids, force=bool(data.get("force")),
                                   force_scan=bool(data.get("force_scan")))
        c.commit()
        return jsonify({"summary": summary, "dashboard": cases.dashboard(c),
                        "outbox_queued": c.execute("SELECT COUNT(*) AS n FROM outbox WHERE status='queued'").fetchone()["n"]})

    @app.post("/api/brokers/refresh")
    def api_brokers_refresh():
        c = conn_()
        try:
            counts = brokers.refresh_ca_registry(c)
        except urllib.error.URLError as exc:
            c.rollback()
            return bad(f"Could not download the CPPA registry: {exc}", 502)
        except TimeoutError:
            c.rollback()
            return bad("Timed out downloading the CPPA registry", 502)
        c.commit()
        return jsonify({"counts": counts, "broker_count": brokers.broker_count(c),
                        "dashboard": cases.dashboard(c),
                        "ca_last_refresh": db.get_setting(c, "ca_last_refresh")})

    # ---------------------------------------------------------------- cases
    @app.get("/api/cases")
    def api_cases():
        c = conn_()
        a = request.args
        limit = max(1, min(int(a.get("limit") or 200), 500))
        offset = max(0, int(a.get("offset") or 0))
        return jsonify(cases.list_cases(c, status=(a.get("status") or ""), limit=limit, offset=offset))

    def enrich_case(case: dict) -> dict:
        """Attach extracted links to inbound messages so the UI can render them."""
        for m in case.get("messages", []):
            if m.get("direction") == "in":
                m["urls"] = inbox.extract_urls(m.get("body", ""))
                m["links"] = inbox.extract_links(m.get("body", ""))
        return case

    @app.get("/api/cases/<int:case_id>")
    def api_case(case_id: int):
        c = conn_()
        case = cases.get_case(c, case_id)
        if case is None:
            return bad("case not found", 404)
        profile = cases.get_profile(c)
        broker = dict(c.execute("SELECT * FROM brokers WHERE id = ?", (case["broker_id"],)).fetchone())
        preview = letters.render(c, letters.request_key(profile.get("regime", "generic")), broker, profile)
        case["preview"] = preview
        case["regime"] = statutes.regime(profile.get("regime", "generic"))
        case["verification"] = verify.latest(c, case_id)
        return jsonify(enrich_case(case))

    @app.post("/api/cases/<int:case_id>/status")
    def api_case_status(case_id: int):
        c = conn_()
        data = body()
        case = cases.mark_status(c, case_id, data.get("status", ""), data.get("note", ""))
        if data.get("status") == "removed":
            case["verifications"] = verify.schedule_after_removal(c, case_id)
            case["verification"] = verify.latest(c, case_id)
        c.commit()
        return jsonify({"case": case, "dashboard": cases.dashboard(c)})

    @app.post("/api/cases/<int:case_id>/verify")
    def api_case_verify(case_id: int):
        c = conn_()
        data = body()
        mode = str(data.get("mode") or "auto")
        if mode == "auto":
            result = verify.check_case(c, case_id)
        elif mode in ("absent", "still_listed"):
            result = verify.record_manual(c, case_id, mode, str(data.get("note") or ""))
        else:
            raise ValueError("mode must be auto, absent or still_listed") from None
        c.commit()
        case = cases.get_case(c, case_id)
        if case is None:
            return bad("case not found", 404)
        case["verification"] = verify.latest(c, case_id)
        return jsonify({"verification": result, "case": enrich_case(case), "dashboard": cases.dashboard(c)})

    @app.post("/api/cases/<int:case_id>/submit")
    def api_case_submit(case_id: int):
        c = conn_()
        case = cases.mark_form_submitted(c, case_id, body().get("note", ""))
        c.commit()
        return jsonify({"case": case, "dashboard": cases.dashboard(c)})

    @app.post("/api/cases/<int:case_id>/followup")
    def api_case_followup(case_id: int):
        c = conn_()
        res = cases.queue_followup(c, case_id)
        c.commit()
        return jsonify({**res, "dashboard": cases.dashboard(c)})

    @app.post("/api/cases/<int:case_id>/followup_done")
    def api_case_followup_done(case_id: int):
        c = conn_()
        res = cases.followup_done(c, case_id, body().get("note", ""))
        c.commit()
        return jsonify({"case": cases.get_case(c, case_id), **res, "dashboard": cases.dashboard(c)})

    @app.post("/api/cases/<int:case_id>/note")
    def api_case_note(case_id: int):
        c = conn_()
        case = cases.add_note(c, case_id, body().get("text", ""))
        c.commit()
        return jsonify({"case": case})

    @app.post("/api/cases/<int:case_id>/reply")
    def api_case_reply(case_id: int):
        c = conn_()
        data = body()
        case = cases.get_case(c, case_id)
        if case is None:
            return bad("case not found", 404)
        res = inbox.record_reply(c, case_id=case_id, subject=data.get("subject", ""),
                                 body=data.get("body", ""), from_addr=data.get("from_addr", ""))
        c.commit()
        return jsonify({"result": res, "case": enrich_case(cases.get_case(c, case_id) or {}),
                        "dashboard": cases.dashboard(c)})

    @app.get("/api/cases/<int:case_id>/letter")
    def api_case_letter(case_id: int):
        c = conn_()
        case = cases.get_case(c, case_id)
        if case is None:
            return bad("case not found", 404)
        profile = cases.get_profile(c)
        broker = dict(c.execute("SELECT * FROM brokers WHERE id = ?", (case["broker_id"],)).fetchone())
        rendered = letters.render(c, letters.request_key(profile.get("regime", "generic")), broker, profile)
        return render_template(
            "letter.html",
            broker=broker, profile=cases.get_profile(c), body=rendered.get("body", ""),
            date=date.today().strftime("%d %B %Y"),
        )

    # --------------------------------------------------------------- outbox
    @app.get("/api/outbox")
    def api_outbox():
        c = conn_()
        rows = c.execute(
            "SELECT o.*, b.name AS broker_name, c.status AS case_status FROM outbox o"
            " LEFT JOIN brokers b ON b.id = o.broker_id LEFT JOIN cases c ON c.id = o.case_id"
            " ORDER BY o.id DESC LIMIT 200").fetchall()
        return jsonify({"items": [dict(r) for r in rows]})

    @app.post("/api/outbox/<int:outbox_id>/cancel")
    def api_outbox_cancel(outbox_id: int):
        c = conn_()
        res = mailer.cancel_outbox(c, outbox_id)
        c.commit()
        return jsonify({**res, "dashboard": cases.dashboard(c)})

    @app.post("/api/outbox/<int:outbox_id>/retry")
    def api_outbox_retry(outbox_id: int):
        c = conn_()
        res = mailer.retry_outbox(c, outbox_id)
        c.commit()
        return jsonify(res)

    @app.post("/api/outbox/retry_failed")
    def api_outbox_retry_failed():
        c = conn_()
        n = mailer.retry_all_failed(c)
        c.commit()
        return jsonify({"requeued": n, "dashboard": cases.dashboard(c)})

    @app.post("/api/worker/pause")
    def api_worker_pause():
        c = conn_()
        data = body(required=True)
        if not isinstance(data.get("paused"), bool):
            raise ValueError("paused must be an explicit boolean (true to pause, false to resume)") from None
        paused = data["paused"]
        db.set_setting(c, "worker_paused", paused)
        if not paused:
            db.set_setting(c, "auto_pause_reason", "")
        db.add_event(c, "worker", "Sending paused" if paused else "Sending resumed")
        c.commit()
        return jsonify({"settings": mailer.public_settings(c), "dashboard": cases.dashboard(c)})

    # -------------------------------------------------------------- replies
    @app.get("/api/replies")
    def api_replies():
        c = conn_()
        rows = c.execute(
            "SELECT m.*, c.status AS case_status, b.name AS broker_name FROM messages m"
            " LEFT JOIN cases c ON c.id = m.case_id LEFT JOIN brokers b ON b.id = c.broker_id"
            " WHERE m.direction = 'in' ORDER BY m.id DESC LIMIT 200").fetchall()
        items = []
        for r in rows:
            item = dict(r)
            item["urls"] = inbox.extract_urls(item.get("body", ""))
            item["links"] = inbox.extract_links(item.get("body", ""))
            items.append(item)
        return jsonify({"items": items})

    @app.post("/api/inbox/poll")
    def api_inbox_poll():
        c = conn_()
        res = inbox.poll_inbox(c)
        c.commit()
        return jsonify({**res, "dashboard": cases.dashboard(c)})

    # ----------------------------------------------------------------- scan
    @app.get("/api/scan")
    def api_scan():
        c = conn_()
        profile = cases.get_profile(c)
        latest_map = scans.latest_all(c)
        items = []
        for b in scans.searchable_brokers(c, profile):
            case = c.execute("SELECT id, status FROM cases WHERE broker_id = ?", (b["id"],)).fetchone()
            items.append({
                "broker_id": b["id"], "name": b["name"], "slug": b["slug"],
                "website": b.get("website") or "", "opt_out_url": b.get("opt_out_url") or "",
                "method": b.get("method") or "", "email": b.get("email") or "",
                "case_id": case["id"] if case else None, "case_status": case["status"] if case else None,
                "scan": latest_map.get(b["id"]),
            })
        summary = scans.summary(c, profile)
        question_items = [it for it in items if it["scan"] and it["scan"]["status"] == "possible"]
        net = verify.net_options(c)
        return jsonify({
            "summary": summary, "searchable": items, "questions": question_items,
            "no_lookup": max(0, brokers.broker_count(c) - len(items)),
            "scan_ttl_days": scans.SCAN_TTL_DAYS,
            "network": {
                "via": "solver" if net["solver"] else ("proxy" if net["proxy"] else "direct"),
                "proxy_set": bool(net["proxy"]), "solver_set": bool(net["solver"]),
            },
        })

    @app.post("/api/scan/netcheck")
    def api_scan_netcheck():
        c = conn_()
        res = verify.net_check(c)
        if res["ok"]:
            detail = f"exit IP {res['ip']} ({res['country'] or res['country_code']}) via {res['via']}"
        else:
            detail = res["error"]
        db.add_event(c, "scan", f"Verification network check: {detail}")
        c.commit()
        return jsonify(res)

    @app.post("/api/scan/run")
    def api_scan_run():
        c = conn_()
        data = body()
        ids = data.get("broker_ids")
        if ids is not None and not isinstance(ids, list):
            raise ValueError("broker_ids must be a list") from None
        results = scans.run(c, ids)
        db.add_event(c, "scan", f"Scanned {len(results)} searchable site(s)")
        c.commit()
        return jsonify({"results": results, "dashboard": cases.dashboard(c)})

    @app.post("/api/scan/match")
    def api_scan_match():
        c = conn_()
        data = body()
        try:
            index = int(data.get("index"))
            broker_id = int(data.get("broker_id"))
        except (TypeError, ValueError):
            raise ValueError("broker_id and index are required") from None
        scan = scans.confirm_match(c, broker_id, index, str(data.get("verdict") or ""))
        c.commit()
        return jsonify({"scan": scan, "dashboard": cases.dashboard(c)})

    @app.post("/api/scan/override")
    def api_scan_override():
        c = conn_()
        try:
            broker_id = int(body().get("broker_id"))
        except (TypeError, ValueError):
            raise ValueError("broker_id is required") from None
        res = scans.override(c, broker_id)
        c.commit()
        return jsonify({**res, "dashboard": cases.dashboard(c)})

    # ------------------------------------------------------------------- ai
    @app.get("/api/ai/chat")
    def api_ai_chat_get():
        c = conn_()
        cfg = ai.config(c)
        return jsonify({**cfg["public"], "messages": ai.history(c)})

    @app.post("/api/ai/chat")
    def api_ai_chat():
        data = body(required=True)
        try:
            res = ai.start_job(app.config["DB_FILE"], data.get("message", ""), data.get("case_id"))
        except ai.AIError as exc:
            return bad(str(exc), getattr(exc, "status", 502))
        return jsonify(res), 202

    @app.get("/api/ai/chat/status")
    def api_ai_chat_status():
        job_id = request.args.get("job_id") or request.args.get("job") or ""
        if not job_id:
            raise ValueError("job_id is required") from None
        status = ai.job_status(job_id)
        if status is None:
            return bad("unknown or expired job", 404)
        status["dashboard"] = cases.dashboard(conn_())
        return jsonify(status)

    @app.post("/api/ai/confirm")
    def api_ai_confirm():
        """The user clicks Confirm on a pending mark_* action: record it server-side."""
        data = body(required=True)
        if not data.get("confirmation"):
            raise ValueError("confirmation (the token shown on the pending action) is required")
        try:
            return jsonify(ai.confirm_pending(str(data.get("confirmation") or "")))
        except KeyError:
            return bad("unknown, expired or already-confirmed confirmation", 404)

    @app.post("/api/ai/clear")
    def api_ai_clear():
        c = conn_()
        ai.clear_history(c)
        c.commit()
        return jsonify({"ok": True, "messages": []})

    @app.post("/api/ai/models")
    def api_ai_models():
        c = conn_()
        names = ai.list_models(c)
        return jsonify({"models": names, "count": len(names)})

    # ------------------------------------------------------------- settings
    @app.put("/api/settings")
    def api_settings():
        c = conn_()
        data = body()
        # Secret deletion: null or the "__delete__" sentinel clears a stored
        # secret; "" keeps it. Secrets are never echoed back.
        deletes = [k for k in mailer.SECRET_KEYS if data.get(k) is None or data.get(k) == SECRET_DELETE]
        for k in deletes:
            data.pop(k, None)
        settings = mailer.save_settings(c, data)
        for k in deletes:
            if db.get_setting(c, k):
                db.set_setting(c, k, "")
                db.add_event(c, "settings", f"{k} deleted")
        settings = mailer.public_settings(c) if deletes else settings
        db.add_event(c, "settings", "Settings updated")
        c.commit()
        return jsonify({"settings": settings})

    @app.get("/api/onboarding")
    def api_onboarding():
        return jsonify(onboarding(conn_()))

    def onboarding(c) -> dict:
        """First-run checklist derived from the current profile/settings state."""
        p = cases.get_profile(c)
        s = mailer.settings(c)
        test_sent = c.execute(
            "SELECT 1 FROM events WHERE kind = 'smtp' AND detail LIKE 'Test email sent%' LIMIT 1").fetchone()
        steps = [
            {"key": "profile", "label": "Complete your profile", "done": cases.profile_ready(p)},
            {"key": "test_mode", "label": "Test mode on — nothing is really sent until you have tested SMTP",
             "done": bool(s.get("dry_run")) or bool(test_sent)},
            {"key": "smtp", "label": "Configure SMTP",
             "done": bool(s.get("smtp_host") and (s.get("smtp_from_email") or s.get("smtp_user")))},
            {"key": "test_email", "label": "Send yourself a test email", "done": bool(test_sent)},
            {"key": "live", "label": "Go live: turn test mode off and un-pause sending",
             "done": not s.get("worker_paused") and not s.get("dry_run")},
        ]
        return {"steps": steps, "done": all(st["done"] for st in steps),
                "dismissed": db.get_setting(c, "onboarding_dismissed", False) is True}

    @app.post("/api/onboarding/dismiss")
    def api_onboarding_dismiss():
        c = conn_()
        db.set_setting(c, "onboarding_dismissed", True)
        c.commit()
        return jsonify({"ok": True})

    @app.get("/api/token")
    def api_token_value():
        """Show the API token to an already-authenticated client (Settings → About)."""
        return jsonify({"token": app.config["API_TOKEN"], "token_file": app.config["TOKEN_PATH"]})

    @app.post("/api/settings/probe-smtp")
    def api_settings_probe_smtp():
        c = conn_()
        res = mailer.probe_smtp(c)
        db.add_event(c, "smtp", "SMTP diagnosis: " + ("login accepted" if res["ok"] else (res.get("server_reply") or res.get("error") or "failed")))
        c.commit()
        return jsonify(res)

    @app.post("/api/settings/test-email")
    def api_settings_test_email():
        c = conn_()
        try:
            res = mailer.send_test_email(c)
        except Exception as exc:
            c.rollback()
            return bad(f"Test email failed: {exc}", 400)
        c.commit()
        return jsonify(res)

    # ------------------------------------------------------------ templates
    @app.get("/api/templates")
    def api_templates():
        return jsonify({"items": letters.list_templates(conn_()),
                        "labels": TEMPLATE_LABELS,
                        "defaults": letters.DEFAULT_TEMPLATES})

    @app.put("/api/templates/<key>")
    def api_template_save(key: str):
        c = conn_()
        data = body()
        tpl = letters.save_template(c, key, data.get("subject", ""), data.get("body", ""))
        db.add_event(c, "template", f"Template {key} updated")
        tpl["rerendered"] = cases.rerender_queued(c)
        c.commit()
        return jsonify(tpl)

    @app.post("/api/templates/<key>/reset")
    def api_template_reset(key: str):
        c = conn_()
        tpl = letters.reset_template(c, key)
        tpl["rerendered"] = cases.rerender_queued(c)
        c.commit()
        return jsonify(tpl)

    @app.post("/api/templates/preview")
    def api_template_preview():
        c = conn_()
        data = body()
        key = data.get("key") or "request_ccpa"
        if key not in letters.TEMPLATE_KEYS:
            raise ValueError("unknown template") from None
        broker_id = data.get("broker_id")
        broker = {"name": "Example Broker Inc.", "email": "privacy@example.com", "website": "example.com"}
        if broker_id:
            row = c.execute("SELECT * FROM brokers WHERE id = ?", (int(broker_id),)).fetchone()
            if row:
                broker = dict(row)
        case = None
        if data.get("case_id"):
            case = cases.get_case(c, int(data["case_id"]))
        rendered = letters.render(c, key, broker, cases.get_profile(c), case=case,
                                  subject_override=data.get("subject"), body_override=data.get("body"))
        return jsonify({"subject": rendered.get("subject", ""), "body": rendered.get("body", ""),
                        "error": rendered.get("error", ""), "broker": broker.get("name", "")})

    # --------------------------------------------------------------- events
    @app.get("/api/events")
    def api_events():
        c = conn_()
        limit = max(1, min(int(request.args.get("limit") or 50), 200))
        rows = c.execute(
            "SELECT e.*, b.name AS broker_name FROM events e LEFT JOIN brokers b ON b.id = e.broker_id"
            " ORDER BY e.id DESC LIMIT ?", (limit,)).fetchall()
        return jsonify({"items": [dict(r) for r in rows]})

    return app
