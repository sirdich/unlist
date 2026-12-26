"""Curated overrides: URL fixes applied at startup + brand→parent coverage in the UI data."""
from unlist import brokers, db
from unlist.web import create_app


def _row(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def test_overrides_file_is_valid_and_applied_on_startup(client, conn):
    data = brokers.load_overrides()
    assert data["urls"]["clustal"] == "https://nictusa.com/privacy-control"
    assert "smartbackgroundchecks" in data["parents"][0]["brands"]
    for slug, url in data["urls"].items():
        row = _row(conn, "SELECT opt_out_url FROM brokers WHERE slug = ?", (slug,))
        assert row is not None, f"unknown broker slug in overrides: {slug}"
        assert row["opt_out_url"] == url, slug
    for group in data["parents"]:
        parent = _row(conn, "SELECT * FROM brokers WHERE slug = ?", (group["parent_slug"],))
        assert parent is not None and parent["email"], group["parent_slug"]
        for brand in group["brands"]:
            assert _row(conn, "SELECT 1 FROM brokers WHERE slug = ?", (brand,)), f"unknown brand slug: {brand}"


def test_existing_db_gets_url_fixes_at_startup(client, conn, db_file):
    conn.execute("UPDATE brokers SET opt_out_url = 'https://old.invalid/broken' WHERE slug = 'archives'")
    conn.commit()
    assert _row(conn, "SELECT opt_out_url FROM brokers WHERE slug = 'archives'")["opt_out_url"] == "https://old.invalid/broken"
    create_app(db_file=db_file, start_worker_thread=False)
    assert _row(conn, "SELECT opt_out_url FROM brokers WHERE slug = 'archives'")["opt_out_url"] == "https://www.archives.com/optout"
    ev = _row(conn, "SELECT detail FROM events WHERE kind = 'registry' AND detail LIKE '%curated opt-out URL%' ORDER BY id DESC LIMIT 1")
    assert ev is not None


def test_covered_brands_are_split_out_of_the_manual_todo(client, conn, ready_profile):
    for slug in ("mississippi-tornado-alley", "smartbackgroundchecks", "infotracer", "veripages"):
        bid = _row(conn, "SELECT id FROM brokers WHERE slug = ?", (slug,))["id"]
        res = client.post("/api/brokers/queue", json={"ids": [bid]}).get_json()
        assert res["summary"]["error"] == 0 and res["summary"]["missing"] == 0, slug
    d = client.get("/api/dashboard").get_json()
    todo_slugs = {t["broker_slug"] for t in d["todo"]}
    covered = {t["broker_slug"]: t for t in d["todo_covered"]}
    assert "smartbackgroundchecks" in covered and "infotracer" in covered
    assert "veripages" in todo_slugs and "veripages" not in covered
    assert "smartbackgroundchecks" not in todo_slugs
    c = covered["smartbackgroundchecks"]["covered_by"]
    assert c["parent_slug"] == "mississippi-tornado-alley"
    assert c["parent_name"] == "Mississippi Tornado Alley, LLC"
    assert c["parent_email"] == "privacy@mtalley.zendesk.com"
    assert c["parent_case_id"] and c["parent_case_status"] == "queued"
    assert "SmartBackgroundChecks.com" in c["note"]
    assert covered["infotracer"]["covered_by"]["parent_email"] == "compliance@infopay.com"


def test_case_detail_exposes_coverage_only_for_covered_brands(client, conn, ready_profile):
    def queue(slug):
        b = _row(conn, "SELECT * FROM brokers WHERE slug = ?", (slug,))
        client.post("/api/brokers/queue", json={"ids": [b["id"]]})
        return _row(conn, "SELECT id FROM cases WHERE broker_id = ?", (b["id"],))["id"]

    parent_case = queue("zoominfo-technologies")
    brand_case = queue("zoominfo")
    plain_case = queue("searchquarry")
    detail = client.get(f"/api/cases/{brand_case}").get_json()
    assert detail["covered_by"]["parent_slug"] == "zoominfo-technologies"
    assert detail["covered_by"]["parent_case_id"] == parent_case
    assert "covered_by" not in client.get(f"/api/cases/{plain_case}").get_json()
    assert "covered_by" not in client.get(f"/api/cases/{parent_case}").get_json()


def test_dismissing_a_covered_brand_removes_it_from_the_todo(client, conn, ready_profile):
    b = _row(conn, "SELECT * FROM brokers WHERE slug = 'cyber-background-checks'")
    client.post("/api/brokers/queue", json={"ids": [b["id"]]})
    case_id = _row(conn, "SELECT id FROM cases WHERE broker_id = ?", (b["id"],))["id"]
    res = client.post(f"/api/cases/{case_id}/status",
                      json={"status": "skipped", "note": "Covered by parent company email request"}).get_json()
    assert res["case"]["status"] == "skipped"
    d = client.get("/api/dashboard").get_json()
    assert all(t["case_id"] != case_id for t in d["todo_covered"])
    assert d["counts"]["skipped"] == 1


def test_url_overrides_only_touch_the_curated_brokers(client, conn):
    assert _row(conn, "SELECT opt_out_url FROM brokers WHERE slug = 'spokeo'")["opt_out_url"] == "https://www.spokeo.com/optout"
    row = _row(conn, "SELECT opt_out_url, privacy_url FROM brokers WHERE slug = 'archives'")
    assert row["opt_out_url"] == "https://www.archives.com/optout" and row["privacy_url"]


# ------------------------------------------------------------- broker search
def test_broker_search_treats_like_wildcards_literally(client, conn):
    total = client.get("/api/brokers?limit=1").get_json()["total"]
    # "%" and "_" alone used to match every broker
    assert client.get("/api/brokers?q=%&limit=5").get_json()["total"] < total
    assert client.get("/api/brokers?q=_&limit=5").get_json()["total"] < total
    # the escape character itself must not break the query or widen it
    res = client.get(r"/api/brokers?q=\&limit=5").get_json()
    assert res["total"] <= total
    # normal substring search is unchanged, case-insensitive
    assert any(b["name"] == "Spokeo, Inc." for b in client.get("/api/brokers?q=spokeo&limit=10").get_json()["items"])
    # a literal percent inside a name would be found as a literal
    conn.execute("INSERT INTO brokers (slug, name, email, method) VALUES ('pct-co', '100% Data Co', ?, 'email')", ("x@example.com",))
    conn.commit()
    items = client.get("/api/brokers?q=100%25&limit=5").get_json()["items"]
    names = [b["name"] for b in items]
    assert "100% Data Co" in names  # the % matched literally…
    assert all("%" in str(b) for b in items)  # …and nothing lacking a literal % slipped in
    conn.execute("DELETE FROM brokers WHERE slug = 'pct-co'")
    conn.commit()
