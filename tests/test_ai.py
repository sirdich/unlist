"""AI help: Ollama Cloud settings, tool calling loop, tools, error mapping."""
import io
import json
import urllib.error

import pytest
from test_inbox import sent_case  # noqa: F401

from unlist import ai, db


def chat(client, json=None, **kw):
    """POST /api/ai/chat starts a background job; poll it to completion like app.js."""
    import time

    from conftest import TEST_TOKEN

    res = client.post("/api/ai/chat", json=json, **kw)
    if res.status_code != 202:
        return res
    job = res.get_json()["job_id"]
    for _ in range(300):
        st = client.get(f"/api/ai/chat/status?job_id={job}", headers={"X-Unlist-Token": TEST_TOKEN})
        if st.status_code != 200 or st.get_json()["status"] != "running":
            break
        time.sleep(0.01)
    assert st.status_code == 200, st.get_json()
    body = st.get_json()
    assert body["status"] == "done", body.get("error")
    return st


def _configure(client, **over):
    data = {"ai_enabled": True, "ai_api_key": "ol-key-123", "ai_base_url": "https://ollama.com", "ai_model": "gpt-oss:120b"}
    data.update(over)
    res = client.put("/api/settings", json=data)
    assert res.status_code == 200, res.get_json()
    return res.get_json()["settings"]


def test_ai_settings_hide_key_and_state_reports_configuration(client, conn, ready_profile):
    s = _configure(client, ai_base_url="https://ollama.com/", ai_model="gpt-oss:20b")
    assert s["ai_api_key"] == "" and s["ai_api_key_set"] is True
    assert s["ai_base_url"] == "https://ollama.com" and s["ai_model"] == "gpt-oss:20b" and s["ai_enabled"] is True
    assert db.get_setting(conn, "ai_api_key") == "ol-key-123"
    st = client.get("/api/state").get_json()
    assert st["ai"]["configured"] is True and st["ai"]["model"] == "gpt-oss:20b"
    assert "ol-key-123" not in json.dumps(st)
    # blank password field keeps the stored key
    client.put("/api/settings", json={"ai_api_key": "", "ai_model": "gpt-oss:120b"})
    assert db.get_setting(conn, "ai_api_key") == "ol-key-123"
    # disabling turns the feature off
    _configure(client, ai_enabled=False)
    assert chat(client, json={"message": "hi"}).status_code == 400


def test_ai_endpoints_require_a_key(client, ready_profile):
    r = chat(client, json={"message": "hi"})
    assert r.status_code == 400 and "Ollama Cloud API key" in r.get_json()["error"]
    assert client.post("/api/ai/models").status_code == 400
    g = client.get("/api/ai/chat").get_json()
    assert g["configured"] is False and g["messages"] == []
    assert chat(client, json={"message": "  "}).status_code == 400


def test_env_vars_work_before_settings_are_saved(client, ready_profile, monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "env-key-789")
    monkeypatch.setenv("OLLAMA_MODEL", "gemma4:31b")
    st = client.get("/api/state").get_json()
    assert st["ai"]["configured"] is True and st["ai"]["model"] == "gemma4:31b" and st["ai"]["key_set"] is True
    assert "env-key-789" not in json.dumps(st)
    # an explicitly saved model wins over the env var
    _configure(client, ai_model="gpt-oss:120b")
    assert client.get("/api/state").get_json()["ai"]["model"] == "gpt-oss:120b"


def test_agent_loop_runs_tools_then_answers(client, conn, ready_profile, monkeypatch):
    _configure(client)
    b, case = sent_case(client, conn, ready_profile)
    client.post(f"/api/cases/{case['id']}/reply", json={
        "subject": "Re: your request", "from_addr": b["email"],
        "body": "We searched our records and found no data matching you. We added you to our do-not-sell list."})
    script = [
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "list_attention", "arguments": "{}"}}]}},
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "set_case_status", "arguments": {
                "case_id": case["id"], "status": "removed", "note": "Broker: \"found no data matching you. We added you to our do-not-sell list.\""}}},
            {"function": {"name": "add_case_note", "arguments": {"case_id": case["id"], "text": "Audited by assistant"}}}]}},
        {"message": {"role": "assistant", "content": "Marked Spokeo, Inc. as removed — no data held."}},
    ]
    calls = []

    def fake_chat(cfg, messages, tools):
        calls.append({"cfg": cfg, "messages": json.loads(json.dumps(messages)), "tools": tools})
        return script[len(calls) - 1]

    monkeypatch.setattr(ai, "_ollama_chat", fake_chat)
    res = chat(client, json={"message": "Handle the needs-attention items."}).get_json()
    assert res["reply"] == "Marked Spokeo, Inc. as removed — no data held."
    assert [a["tool"] for a in res["actions"]] == ["list_attention", "set_case_status", "add_case_note"]
    assert all(a["ok"] for a in res["actions"])

    # the tool calls really changed the tracker
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()["status"] == "removed"
    notes = [m["body"] for m in conn.execute(
        "SELECT body FROM messages WHERE case_id = ? AND kind = 'note' ORDER BY id", (case["id"],)).fetchall()]
    assert any("do-not-sell list" in n for n in notes) and "Audited by assistant" in notes
    assert conn.execute("SELECT COUNT(*) AS n FROM events WHERE kind = 'ai'").fetchone()["n"] >= 4

    # request payload: model + key from settings, live context + tool schemas
    first = calls[0]
    assert first["cfg"]["model"] == "gpt-oss:120b" and first["cfg"]["api_key"] == "ol-key-123"
    assert first["cfg"]["base_url"] == "https://ollama.com"
    sysmsg = first["messages"][0]["content"]
    assert first["messages"][0]["role"] == "system"
    assert "Current tracker context" in sysmsg and "Needs attention:" in sysmsg
    assert "Needs attention: 1 items" in sysmsg
    names = {t["function"]["name"] for t in first["tools"]}
    assert {"overview", "list_attention", "get_case", "list_cases", "set_case_status", "add_case_note",
            "queue_followup", "mark_followup_sent", "mark_form_submitted"} <= names
    # the tool result went back to the model as a tool message with the tool name
    second = calls[1]["messages"]
    assert second[-1]["role"] == "tool" and second[-1]["tool_name"] == "list_attention"
    assert "manual_opt_outs" in second[-1]["content"]
    assert any(m["role"] == "assistant" and m.get("tool_calls") for m in second)
    # the tool result of the first call is visible in the attention payload
    assert "Spokeo" in second[-1]["content"]

    # history persisted & returned by GET
    assert [m["role"] for m in res["history"]] == ["user", "assistant"]
    h = client.get("/api/ai/chat").get_json()
    assert h["configured"] is True and len(h["messages"]) == 2 and h["messages"][1]["content"].startswith("Marked Spokeo")
    # a second ask includes the previous turns in the request
    monkeypatch.setattr(ai, "_ollama_chat", lambda cfg, messages, tools: (calls.append({"messages": messages}) or
                                                                         {"message": {"role": "assistant", "content": "ok"}}))
    chat(client, json={"message": "and next?"})
    roles = [m["role"] for m in calls[-1]["messages"]]
    assert roles[:2] == ["system", "user"] and "Handle the needs-attention items." in calls[-1]["messages"][1]["content"]


def test_agent_reports_tool_errors_and_respects_step_limit(client, ready_profile, monkeypatch):
    _configure(client)
    script = [
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "set_case_status", "arguments": {"case_id": 99999, "status": "removed", "note": "x"}}},
            {"function": {"name": "set_case_status", "arguments": {"case_id": 1, "status": "banana", "note": "x"}}},
            {"function": {"name": "no_such_tool", "arguments": {}}}]}},
        {"message": {"role": "assistant", "content": "That case does not exist."}},
    ]
    calls = []
    monkeypatch.setattr(ai, "_ollama_chat", lambda cfg, messages, tools: (calls.append(messages) or script[len(calls) - 1]))
    res = chat(client, json={"message": "mark 99999 removed"}).get_json()
    assert res["reply"] == "That case does not exist."
    assert [a["ok"] for a in res["actions"]] == [False, False, False]
    tool_msgs = [m for m in calls[1] if m["role"] == "tool"]
    assert len(tool_msgs) == 3 and "not found" in tool_msgs[0]["content"] and "unknown status" in tool_msgs[1]["content"]

    # A model that keeps calling tools is stopped at MAX_STEPS, then asked once more
    # WITHOUT tools so the user still gets a real summary instead of a canned line.
    calls = []

    def loop_chat(cfg, messages, tools):
        calls.append(tools)
        if tools is None:
            return {"message": {"role": "assistant", "content": "Summary: checked everything, nothing changed."}}
        # vary the arguments each step so the repeated-call guard does not fire
        return {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "list_cases", "arguments": {"status": "attention", "limit": len(calls) + 1}}}]}}

    monkeypatch.setattr(ai, "_ollama_chat", loop_chat)
    res = chat(client, json={"message": "loop forever"}).get_json()
    assert res["reply"] == "Summary: checked everything, nothing changed."
    assert len(calls) == ai.MAX_STEPS + 1 and calls[-1] is None and all(c is not None for c in calls[:-1])
    assert len(res["actions"]) == ai.MAX_STEPS

    # If the no-tools follow-up also fails or comes back empty, fall back to the canned note.
    def loop_empty(cfg, messages, tools):
        if tools is None:
            return {"message": {"role": "assistant", "content": ""}}
        return {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "overview", "arguments": {}}}]}}

    monkeypatch.setattr(ai, "_ollama_chat", loop_empty)
    res = chat(client, json={"message": "loop forever again"}).get_json()
    assert "stopped after several tool steps" in res["reply"]
    assert len(res["actions"]) == ai.MAX_STEPS


def test_repeated_identical_tool_calls_are_guarded(client, conn, ready_profile, monkeypatch):
    """A model repeating the exact same call is told to reuse the result, not re-run it."""
    _configure(client)
    b, case = sent_case(client, conn, ready_profile)
    script = [
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "get_case", "arguments": {"case_id": case["id"]}}},
            {"function": {"name": "get_case", "arguments": {"case_id": case["id"]}}},
            {"function": {"name": "set_case_status", "arguments": {"case_id": case["id"], "status": "removed", "note": "dup test"}}},
            {"function": {"name": "set_case_status", "arguments": {"case_id": case["id"], "status": "removed", "note": "dup test"}}}]}},
        {"message": {"role": "assistant", "content": "Done once."}},
    ]
    calls = []
    monkeypatch.setattr(ai, "_ollama_chat", lambda cfg, messages, tools: (calls.append(messages) or script[len(calls) - 1]))
    res = chat(client, json={"message": "handle it"}).get_json()
    assert res["reply"] == "Done once."
    # 4 calls attempted, second of each pair refused by the guard
    assert [a["ok"] for a in res["actions"]] == [True, False, True, False]
    tool_msgs = [m for m in calls[1] if m["role"] == "tool"]
    assert "already called this tool" in tool_msgs[1]["content"] and "already called this tool" in tool_msgs[3]["content"]
    # the duplicate set_case_status really ran only once (one note logged, one status event)
    notes = [m["body"] for m in conn.execute(
        "SELECT body FROM messages WHERE case_id = ? AND kind = 'note'", (case["id"],)).fetchall()]
    assert notes.count("dup test") == 1


def test_tools_cover_manual_optouts_followups_and_case_context(client, conn, ready_profile, monkeypatch):
    _configure(client)
    # manual (form) opt-out: the assistant can only record it after the user says it is done
    form_b = dict(conn.execute(
        "SELECT * FROM brokers WHERE method = 'form' AND email = '' AND opt_out_url != '' ORDER BY priority DESC LIMIT 1").fetchone())
    client.post("/api/brokers/queue", json={"ids": [form_b["id"]]})
    cid = conn.execute("SELECT id FROM cases WHERE broker_id = ?", (form_b["id"],)).fetchone()["id"]
    # two-step: the first call only opens a confirmation, the case is untouched
    r = ai.execute_tool(conn, "mark_form_submitted", {"case_id": cid, "note": "submitted on the broker's site"})
    conn.commit()
    assert r["confirmation_required"] and not r.get("ok")
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (cid,)).fetchone()["status"] == "new"
    token = r["confirmation"]
    # the model cannot finish it on its own: no server-side user confirmation yet
    r = ai.execute_tool(conn, "mark_form_submitted", {"case_id": cid, "note": "x", "confirmation": token})
    conn.commit()
    assert "NOT confirmed" in r["error"]
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (cid,)).fetchone()["status"] == "new"
    # the user confirms in the UI (POST /api/ai/confirm), then the second call completes it
    assert client.post("/api/ai/confirm", json={"confirmation": token}).get_json()["ok"] is True
    assert client.post("/api/ai/confirm", json={"confirmation": token}).status_code == 404  # single use
    r = ai.execute_tool(conn, "mark_form_submitted", {"case_id": cid, "note": "submitted on the broker's site", "confirmation": token})
    conn.commit()
    assert r["ok"] and r["status"] == "sent" and r["due_at"]
    # overdue email case → follow-up is queued in the outbox (nothing bypasses the queue)
    b, case = sent_case(client, conn, ready_profile)
    conn.execute("UPDATE cases SET due_at = '2020-01-01' WHERE id = ?", (case["id"],))
    conn.commit()
    r = ai.execute_tool(conn, "queue_followup", {"case_id": case["id"]})
    conn.commit()
    assert r["mode"] == "email" and r["queued"] is True
    assert conn.execute("SELECT COUNT(*) AS n FROM outbox WHERE case_id = ? AND kind = 'followup' AND status = 'queued'",
                        (case["id"],)).fetchone()["n"] == 1
    # manual follow-up for a form case returns the text; mark_followup_sent records it
    r = ai.execute_tool(conn, "queue_followup", {"case_id": cid})
    assert r["mode"] == "manual" and "not sent automatically" in r["hint"].lower()
    r = ai.execute_tool(conn, "mark_followup_sent", {"case_id": cid, "note": "sent via their form"})
    conn.commit()
    assert r["confirmation_required"]
    ai.confirm_pending(r["confirmation"])
    r = ai.execute_tool(conn, "mark_followup_sent", {"case_id": cid, "note": "sent via their form",
                                                     "confirmation": r["confirmation"]})
    conn.commit()
    assert r["ok"] and conn.execute("SELECT followups FROM cases WHERE id = ?", (cid,)).fetchone()["followups"] == 1
    # inbox/todo/overview reads
    client.post(f"/api/cases/{case['id']}/reply", json={
        "subject": "Verify", "body": "Please confirm by clicking https://verify.example.com/x?t=1."})
    detail = ai.execute_tool(conn, "get_case", {"case_id": case["id"]})
    inb = [m for m in detail["messages"] if m["direction"] == "in"]
    assert inb[-1]["urls"] == ["https://verify.example.com/x?t=1"]
    assert detail["broker"]["name"] == b["name"]
    ov = ai.execute_tool(conn, "overview", {})
    assert ov["counts"]["removed"] == 0 and ov["sending"]["dry_run_test_mode"] is True
    att = ai.execute_tool(conn, "list_attention", {})
    assert any(i["case_id"] == case["id"] for i in att["items"])
    assert any(t["case_id"] == cid for t in att["manual_opt_outs"]) or conn.execute(
        "SELECT status FROM cases WHERE id = ?", (cid,)).fetchone()["status"] == "sent"
    listed = ai.execute_tool(conn, "list_cases", {"status": "sent"})
    assert listed["total"] >= 1 and any(c["case_id"] == cid for c in listed["items"])


def test_case_context_models_and_clear(client, conn, ready_profile, monkeypatch):
    _configure(client)
    b, case = sent_case(client, conn, ready_profile)
    captured = {}

    def fake_chat(cfg, messages, tools):
        captured["messages"] = messages
        return {"message": {"role": "assistant", "content": "ok"}}

    monkeypatch.setattr(ai, "_ollama_chat", fake_chat)
    chat(client, json={"message": "what should I do with this one?", "case_id": case["id"]})
    sysmsg = captured["messages"][0]["content"]
    assert f"case #{case['id']}" in sysmsg and "Focus on that case" in sysmsg
    # unknown case_id is ignored rather than failing
    chat(client, json={"message": "hello", "case_id": 424242})
    assert "Focus on that case" not in captured["messages"][0]["content"]

    def fake_http(url, api_key, payload=None, timeout=180):
        assert url == "https://ollama.com/api/tags" and api_key == "ol-key-123" and payload is None
        return {"models": [{"name": "gpt-oss:120b"}, {"name": "gemma4:31b"}, {"name": "gpt-oss:120b"}]}

    monkeypatch.setattr(ai, "_http_json", fake_http)
    m = client.post("/api/ai/models").get_json()
    assert m["models"] == ["gemma4:31b", "gpt-oss:120b"] and m["count"] == 2

    assert client.post("/api/ai/clear").get_json()["ok"] is True
    assert client.get("/api/ai/chat").get_json()["messages"] == []


def test_http_error_messages(monkeypatch):
    def raise_http(code, body=b"{}"):
        def _f(req, timeout=180):
            raise urllib.error.HTTPError(req.full_url, code, "err", {}, io.BytesIO(body))
        return _f

    monkeypatch.setattr(ai.urllib.request, "urlopen", raise_http(401, b'{"error":"unauthorized"}'))
    with pytest.raises(ai.AIError) as exc:
        ai._http_json("https://ollama.com/api/chat", "bad-key", {"model": "x"})
    assert "rejected the API key" in str(exc.value) and exc.value.status == 502

    monkeypatch.setattr(ai.urllib.request, "urlopen", raise_http(404, b'{"error":"model not found"}'))
    with pytest.raises(ai.AIError) as exc2:
        ai._http_json("https://ollama.com/api/chat", "k", {"model": "nope"})
    assert "Load models" in str(exc2.value)

    def raise_net(req, timeout=180):
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(ai.urllib.request, "urlopen", raise_net)
    with pytest.raises(ai.AIError) as exc3:
        ai._http_json("https://ollama.com/api/chat", "k", {"model": "x"})
    assert "Could not reach Ollama Cloud" in str(exc3.value)
