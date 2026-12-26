from datetime import date, timedelta

import pytest
from email.message import EmailMessage
from email.utils import formataddr

from unlist import db, inbox

TODAY = date.today().isoformat()


# --------------------------------------------------------------- classifier

@pytest.mark.parametrize("subject,body,expected", [
    ("Re: removal", "Your personal information has been removed from our site.", "removed"),
    ("Done", "We have deleted your record and you will no longer appear in searches.", "removed"),
    ("Re: request", "Please click the confirmation link below to verify your email.", "action_needed"),
    ("Verification", "We need to verify your identity. Please upload a copy of your driver's license.", "action_needed"),
    ("Re: deletion", "We cannot honor your request because we are regulated under FCRA.", "rejected"),
    ("Re: deletion", "Your request is denied. The information is exempt.", "rejected"),
    ("We got your email", "We have received your request. Your reference number is 12345 and we will process it.", "acknowledged"),
    ("hello", "Thanks for reaching out! Have a great day.", "unknown"),
    ("Re: request", "Could you please confirm your date of birth?", "action_needed"),
    ("Re: request", "We have removed your data. Thank you.", "removed"),
])
def test_classify_reply(subject, body, expected):
    assert inbox.classify_reply(subject, body) == expected


def test_sanitize_reply_strips_quotes_and_signature():
    raw = ("We have removed your listing.\n\nOn Mon, Jan 1, 2026 at 10:00 AM Jane <jane@example.com> wrote:\n"
           "> Please delete my personal data. I am a California resident.\n> verify identity\n-- \nBroker Support")
    clean = inbox.sanitize_reply(raw)
    assert clean.startswith("We have removed your listing.")
    assert "California resident" not in clean and "verify identity" not in clean
    assert "Broker Support" not in clean


# ----------------------------------------------------------- record / status

def sent_case(client, conn, ready_profile):
    b = dict(conn.execute("SELECT * FROM brokers WHERE name = 'Spokeo, Inc.'").fetchone())
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case = dict(conn.execute("SELECT * FROM cases WHERE broker_id = ?", (b["id"],)).fetchone())
    client.post(f"/api/cases/{case['id']}/status", json={"status": "sent"})
    return b, dict(conn.execute("SELECT * FROM cases WHERE id = ?", (case["id"],)).fetchone())


def test_record_reply_removed_sets_case_removed(client, conn, ready_profile):
    b, case = sent_case(client, conn, ready_profile)
    res = inbox.record_reply(conn, case_id=case["id"], subject="Re: deletion request",
                             body="Your information has been removed from our website.", from_addr=b["email"],
                             message_id="<r1@spokeo.example>")
    conn.commit()
    assert res["classification"] == "removed" and res["status"] == "removed"
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()["status"] == "removed"
    d = client.get("/api/dashboard").get_json()
    assert d["counts"]["removed"] == 1 and d["replies"] == 1


def test_record_reply_action_needed_and_ack_and_rejected(client, conn, ready_profile):
    b, case = sent_case(client, conn, ready_profile)
    r = inbox.record_reply(conn, case_id=case["id"], subject="Verify", body="Please verify your identity by clicking the confirmation link.", from_addr=b["email"], message_id="<r2@x>")
    conn.commit()
    assert r["classification"] == "action_needed" and r["status"] == "action_needed"
    row = conn.execute("SELECT * FROM cases WHERE id = ?", (case["id"],)).fetchone()
    assert row["next_followup_at"] == (date.today() + timedelta(days=3)).isoformat()

    client.post(f"/api/cases/{case['id']}/status", json={"status": "sent"})
    r = inbox.record_reply(conn, case_id=case["id"], subject="Re: request", body="We have received your request and will process it.", from_addr=b["email"], message_id="<r3@x>")
    conn.commit()
    assert r["classification"] == "acknowledged" and r["status"] == "replied"

    client.post(f"/api/cases/{case['id']}/status", json={"status": "sent"})
    r = inbox.record_reply(conn, case_id=case["id"], subject="Re: request", body="We cannot delete this record because of an exemption.", from_addr=b["email"], message_id="<r4@x>")
    conn.commit()
    assert r["classification"] == "rejected" and r["status"] == "replied"  # refused but user decides

    # duplicate Message-ID is ignored
    dup = inbox.record_reply(conn, case_id=case["id"], subject="x", body="y", message_id="<r4@x>")
    assert dup["duplicate"] is True
    assert conn.execute("SELECT COUNT(*) AS n FROM messages WHERE case_id = ? AND direction='in'", (case["id"],)).fetchone()["n"] == 3


def test_api_paste_reply(client, conn, ready_profile):
    b, case = sent_case(client, conn, ready_profile)
    res = client.post(f"/api/cases/{case['id']}/reply", json={
        "subject": "Your removal request", "body": "Your record has been deleted from our database.",
        "from_addr": b["email"]}).get_json()
    assert res["result"]["classification"] == "removed"
    assert res["case"]["status"] == "removed"
    assert any(m["direction"] == "in" and m["classification"] == "removed" for m in res["case"]["messages"])


# -------------------------------------------------------------- matching

def test_find_case_by_sender_header_and_subject(client, conn, ready_profile):
    b, case = sent_case(client, conn, ready_profile)
    # by broker email
    found = inbox._find_case_for_message(conn, b["email"].upper(), "", "", "")
    assert found and found["id"] == case["id"]
    # by In-Reply-To referencing an outbound Message-ID
    conn.execute(
        "INSERT INTO messages (case_id, direction, kind, subject, message_id, created_at)"
        " VALUES (?, 'out', 'request', 'California deletion and opt-out request — Jane A. Doe', '<abc123@example.com>', ?)",
        (case["id"], db.now_iso()))
    conn.commit()
    found = inbox._find_case_for_message(conn, "unknown@elsewhere.example", "<abc123@example.com>", "", "Re: whatever")
    assert found and found["id"] == case["id"]
    # by subject fallback
    found = inbox._find_case_for_message(conn, "other@elsewhere.example", "", "",
                                         "Re: California deletion and opt-out request — Jane A. Doe")
    assert found and found["id"] == case["id"]
    # unknown sender + unknown subject
    assert inbox._find_case_for_message(conn, "nobody@example.org", "", "", "Hello") is None


# ----------------------------------------------------------- email parsing

def test_extract_body_multipart_and_html():
    msg = EmailMessage()
    msg["Subject"] = "Re: request"
    msg["From"] = "privacy@broker.example"
    msg["To"] = "jane@example.com"
    msg.set_content("Plain text reply: your data has been removed.")
    msg.add_alternative("<html><body><p>HTML reply: your data has been removed.</p></body></html>", subtype="html")
    parsed = inbox.message_from_bytes(msg.as_bytes()) if hasattr(inbox, "message_from_bytes") else None
    import email as email_mod
    parsed = email_mod.message_from_bytes(msg.as_bytes())
    assert "Plain text reply" in inbox.extract_body(parsed)

    html_only = EmailMessage()
    html_only["Subject"] = "x"
    html_only.set_content("<html><body><p>Hello <b>there</b></p><br>Bye</body></html>", subtype="html")
    parsed2 = email_mod.message_from_bytes(html_only.as_bytes())
    text = inbox.extract_body(parsed2)
    assert "Hello there" in text and "Bye" in text and "<" not in text


# ---------------------------------------------------------------- fake IMAP

def make_raw(subject, from_addr, body, msg_id, in_reply_to=None, to_addr="jane@example.com"):
    m = EmailMessage()
    m["Subject"] = subject
    m["From"] = from_addr
    m["To"] = to_addr
    m["Message-ID"] = msg_id
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    m.set_content(body)
    return m.as_bytes()


class FakeIMAP:
    messages = {}
    search_result = b""
    fail_login = False
    # the real exception class, bound before any test stubs unlist.inbox.imaplib.IMAP4
    IMAP_ERROR = inbox.imaplib.IMAP4.error

    def __init__(self, host, port, timeout=30):
        self.host, self.port = host, port

    def login(self, user, password):
        if FakeIMAP.fail_login:
            raise FakeIMAP.IMAP_ERROR("authentication failed")
        return "OK", [b"logged in"]

    def select(self, mailbox, readonly=True):
        return "OK", [b"1"]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            return "OK", [FakeIMAP.search_result]
        if cmd == "FETCH":
            uid = int(args[0])
            raw = FakeIMAP.messages.get(uid)
            if raw is None:
                return "NO", [None]
            return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw)]
        return "NO", [None]

    def logout(self):
        return "BYE", [b""]


@pytest.fixture()
def fake_imap(monkeypatch):
    FakeIMAP.messages = {}
    FakeIMAP.search_result = b""
    FakeIMAP.fail_login = False
    monkeypatch.setattr("unlist.inbox.imaplib.IMAP4_SSL", FakeIMAP)
    return FakeIMAP


def configure_imap(client, **extra):
    data = {"imap_host": "imap.example.com", "imap_port": 993, "imap_user": "jane@example.com",
            "imap_password": "imap-app-pw", "imap_mailbox": "INBOX"}
    data.update(extra)
    assert client.put("/api/settings", json=data).status_code == 200


def test_poll_inbox_matches_and_tracks_uids(client, conn, ready_profile, fake_imap):
    b, case = sent_case(client, conn, ready_profile)
    configure_imap(client)

    fake_imap.search_result = b"42 43"
    fake_imap.messages = {
        42: make_raw("Re: California deletion request", formataddr((b["name"], b["email"])),
                     "Your personal information has been removed from our site.", "<reply-42@spokeo.example>"),
        43: make_raw("Newsletter", "news@unrelated.example", "Hello subscriber", "<reply-43@unrelated.example>"),
    }
    res = client.post("/api/inbox/poll").get_json()
    assert res["fetched"] == 2 and res["stored"] == 2 and res["matched"] == 1 and res["new"] == 1
    assert res["last_uid"] == 43

    row = conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()
    assert row["status"] == "removed"
    assert conn.execute("SELECT COUNT(*) AS n FROM messages WHERE direction='in'").fetchone()["n"] == 2
    unmatched = conn.execute("SELECT * FROM messages WHERE case_id IS NULL AND direction='in'").fetchone()
    assert unmatched["from_addr"] == "news@unrelated.example" and unmatched["classification"] == "unknown"

    # second poll: search returns the highest UID again, but it must be filtered out
    res2 = client.post("/api/inbox/poll").get_json()
    assert res2["fetched"] == 0 and res2["stored"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM messages WHERE direction='in'").fetchone()["n"] == 2

    # a new message with a higher UID is picked up; a confirmed-removed case is
    # terminal, so a later "please verify" mail must not reopen it
    fake_imap.search_result = b"44"
    fake_imap.messages[44] = make_raw("Re: request", formataddr(("Privacy", b["email"])),
                                      "Please confirm your request by clicking the link below.", "<reply-44@spokeo.example>",
                                      in_reply_to="<reply-42@spokeo.example>")
    res3 = client.post("/api/inbox/poll").get_json()
    assert res3["fetched"] == 1 and res3["matched"] == 1
    assert conn.execute("SELECT status FROM cases WHERE id = ?", (case["id"],)).fetchone()["status"] == "removed"
    last = conn.execute("SELECT classification FROM messages WHERE message_id = '<reply-44@spokeo.example>'").fetchone()
    assert last["classification"] == "action_needed"


def test_poll_inbox_not_configured_and_login_failure(client, conn, ready_profile, fake_imap):
    res = client.post("/api/inbox/poll")
    assert res.status_code == 400 and "IMAP" in res.get_json()["error"]
    configure_imap(client)
    fake_imap.fail_login = True
    res = client.post("/api/inbox/poll")
    assert res.status_code == 400 and "IMAP error" in res.get_json()["error"]


def test_extract_urls_cleans_and_filters():
    body = (
        "Please verify your request by clicking https://example.com/verify?token=abc123. "
        "More help at <https://help.example.org/faq> or (https://spokeo.example.net/optout). "
        "Markdown works too: [opt out](https://example.com/optout) and "
        "a balanced pair https://en.example.org/wiki/Foo_(bar), plus broken https://example.com/a(b)) "
        "and bare www.example.com/no-scheme, javascript:alert(1), mailto:privacy@example.com, "
        "http:// no-host. Duplicate: https://example.com/verify?token=abc123"
    )
    assert inbox.extract_urls(body) == [
        "https://example.com/verify?token=abc123",
        "https://help.example.org/faq",
        "https://spokeo.example.net/optout",
        "https://example.com/optout",
        "https://en.example.org/wiki/Foo_(bar)",
        "https://example.com/a(b)",
    ]


def test_extract_urls_limits_and_edge_cases():
    assert inbox.extract_urls("") == [] and inbox.extract_urls(None) == []
    assert inbox.extract_urls("no links here, just https:// not a url") == []
    many = " ".join(f"https://site{i}.example.com/path" for i in range(12))
    urls = inbox.extract_urls(many)
    assert len(urls) == 8 and urls[0] == "https://site0.example.com/path"
    assert inbox.extract_urls(many, limit=3) == urls[:3]
    assert inbox.extract_urls("https://example.com/" + "a" * 1600) == []  # over-long dropped
    assert inbox.extract_urls("http://localhost:8787/healthz") == ["http://localhost:8787/healthz"]


def test_classify_url_names_links_by_what_they_do():
    cases = [
        # social profiles
        ("https://www.facebook.com/acmebroker", "Facebook page", "social"),
        ("https://twitter.com/acme", "X (Twitter) profile", "social"),
        ("https://x.com/acme/status/1", "X (Twitter) profile", "social"),
        ("https://www.linkedin.com/company/acme", "LinkedIn page", "social"),
        ("https://www.instagram.com/acme", "Instagram profile", "social"),
        ("https://www.youtube.com/@acme", "YouTube page", "social"),
        # request / opt-out forms
        ("https://www.aristotle.com/privacy/delete-my-personal-information/", "Deletion request form", "form"),
        ("https://broker.example.com/do-not-sell-my-personal-info/", "Do-not-sell request form", "form"),
        ("https://broker.example.com/ccpa.php", "CCPA/CPRA request form", "form"),
        ("https://privacy.cision.com/data-subject-request", "Data subject request form", "form"),
        ("https://datasys.com/privacy/my-privacy-choices", "Privacy choices form", "form"),
        ("https://connatix.com/optout", "Opt-out / removal form", "form"),
        ("https://www.audiense.com/legal/privacy-opt-out/", "Opt-out / removal form", "form"),
        ("https://www.searchpublicrecords.com/help-center/privacy-requests", "Privacy request form", "form"),
        ("https://www.clearview.ai/privacy-and-requests", "Request form", "form"),
        ("https://www.aristotle.com/privacy/please-send-me-the-categories-and-my-personal-data/", "Data access request form", "form"),
        # portals / known vendors
        ("https://privacyportal.onetrust.com/webform/abc/def", "Privacy request form (OneTrust)", "form"),
        ("https://submit-irm.trustarc.com/services/validation/abc", "Request confirmation link (TrustArc)", "verify"),
        ("https://privacy.ca.gov/drop/", "California DROP portal (official)", "form"),
        ("https://crexi.bigidprivacy.cloud/consumer/#/abc", "Privacy request portal (BigID)", "form"),
        ("https://portals.dporganizer.com/fa778b0e", "Data request portal (DPOrganizer)", "form"),
        ("https://tally.so/r/2EZ84A", "Request form (Tally)", "form"),
        ("https://docs.google.com/forms/d/abc/viewform", "Request form (Google Forms)", "form"),
        ("https://form.bdo.com/", "Request form", "form"),
        ("https://preferences.cbinsights.com/", "Privacy preferences portal", "form"),
        ("https://privacy.adstradata.com/?multibrand-group=belardi-wong", "Privacy request portal", "form"),
        ("https://optout.networkadvertising.org/", "NAI opt-out page", "form"),
        ("https://globalprivacycontrol.org", "Global Privacy Control (GPC)", "policy"),
        # verification links
        ("https://privacy.cadent.tv/privacy/#/verify-email", "Verification / confirmation link", "verify"),
        # policies / help / misc
        ("https://www.buxtonco.com/privacy-policy", "Privacy policy", "policy"),
        ("https://dbsdata.co.uk/privacy-policy-commercial-relationships", "Privacy policy", "policy"),
        ("https://www.creditsafe.com/gb/en/legal/transparency-notice/x.html", "Privacy policy", "policy"),
        ("https://www.audiense.com/legal/privacy/", "Privacy page", "policy"),
        ("https://help.classmates.com/hc/en-us/articles/123", "Help / FAQ", "help"),
        ("https://support.google.com/mail/?p=NoSuchUser", "Gmail help (delivery error)", "help"),
        ("https://www.broker.example.com/contact-us", "Contact page", "contact"),
        ("https://www.broker.example.com/careers", "Careers page", "website"),
        ("https://www.broker.example.com/blog/post", "Blog / news", "website"),
        ("https://www.broker.example.com/terms", "Legal terms", "policy"),
        ("https://products.office.com/en-us/CMSImages/Office365Logo_Orange.png?version=1", "Image link", "image"),
        # unknown paths fall back to host/path, bare hosts to the host
        ("https://www.broker.example.com/some/page", "broker.example.com/some/page", "website"),
        ("https://broker.example.com/", "broker.example.com", "website"),
    ]
    for url, label, kind in cases:
        got = inbox.classify_url(url)
        assert (got["label"], got["kind"]) == (label, kind), f"{url}: got {got}"


def test_replies_api_and_case_api_include_labelled_links(client, conn, ready_profile):
    b, case = sent_case(client, conn, ready_profile)
    client.post(f"/api/cases/{case['id']}/reply", json={
        "subject": "Action required", "from_addr": b["email"],
        "body": ("Please submit the deletion form at https://broker.example.com/delete-my-data, "
                 "read our privacy policy https://broker.example.com/privacy-policy, "
                 "or click https://verify.example.com/confirm?id=42 to verify. "
                 "Follow us: https://www.facebook.com/acmebroker")})
    items = client.get("/api/replies").get_json()["items"]
    assert items[0]["urls"] == [
        "https://broker.example.com/delete-my-data",
        "https://broker.example.com/privacy-policy",
        "https://verify.example.com/confirm?id=42",
        "https://www.facebook.com/acmebroker",
    ]
    assert items[0]["links"] == [
        {"url": "https://broker.example.com/delete-my-data", "label": "Deletion request form", "kind": "form"},
        {"url": "https://broker.example.com/privacy-policy", "label": "Privacy policy", "kind": "policy"},
        {"url": "https://verify.example.com/confirm?id=42", "label": "Verification / confirmation link", "kind": "verify"},
        {"url": "https://www.facebook.com/acmebroker", "label": "Facebook page", "kind": "social"},
    ]
    # the same labelled links come with the case, so the drawer shows the same buttons
    detail = client.get(f"/api/cases/{case['id']}").get_json()
    inbound = [m for m in detail["messages"] if m["direction"] == "in"]
    assert inbound[0]["links"] == items[0]["links"]
    # outbound messages and notes don't carry links
    assert all("links" not in m for m in detail["messages"] if m["direction"] != "in")
    # a reply without links yields empty lists, not null
    client.post(f"/api/cases/{case['id']}/reply", json={"subject": "Done", "body": "All removed, no links here."})
    items = client.get("/api/replies").get_json()["items"]
    assert items[0]["urls"] == [] and items[0]["links"] == []


def test_replies_endpoint_lists_inbound(client, conn, ready_profile):
    b, case = sent_case(client, conn, ready_profile)
    client.post(f"/api/cases/{case['id']}/reply", json={"subject": "Done", "body": "Your data has been deleted.", "from_addr": b["email"]})
    items = client.get("/api/replies").get_json()["items"]
    assert len(items) == 1 and items[0]["classification"] == "removed" and items[0]["broker_name"] == b["name"]


# --------------------------------------------------------- STARTTLS fail-closed
def test_starttls_failure_never_sends_the_password(monkeypatch):
    attempts = []

    class NoTLS:
        def __init__(self, host, port, timeout=30):
            attempts.append("connect")
        def starttls(self):
            raise Exception("STARTTLS failed. ")
        def shutdown(self):
            pass
        def login(self, user, password):
            attempts.append(("login", user, password))
        def select(self, *a, **k):
            return "OK", [b"1"]
        def logout(self):
            return "BYE", [b""]

    monkeypatch.setattr(inbox.imaplib, "IMAP4", NoTLS)
    c = db.connect(":memory:")
    db.init_db(c)
    db.set_setting(c, "imap_host", "imap.example.com")
    db.set_setting(c, "imap_port", 143)
    db.set_setting(c, "imap_user", "jane@example.com")
    db.set_setting(c, "imap_password", "imap-app-pw")
    c.commit()
    with pytest.raises(ValueError, match="STARTTLS"):
        inbox.poll_inbox(c)
    assert attempts == ["connect"]  # login() was never reached with the stored password
    c.close()
    # the port-993 path is unchanged: implicit TLS is used directly
    attempts.clear()
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP)
    FakeIMAP.fail_login = False  # an earlier test leaves this set
    c = db.connect(":memory:")
    db.init_db(c)
    for k, v in (("imap_host", "imap.example.com"), ("imap_port", 993), ("imap_user", "jane@example.com"),
                 ("imap_password", "imap-app-pw")):
        db.set_setting(c, k, v)
    c.commit()
    inbox.poll_inbox(c)
    assert attempts == []
    c.close()
