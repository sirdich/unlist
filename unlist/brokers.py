"""Broker registry: seed import, live CPPA registry refresh, search."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import urllib.request
from collections import defaultdict
from datetime import date

from . import config, db
from .statutes import coverage_matches

CA_REGISTRY_URL = "https://cppa.ca.gov/data_broker_registry/registry.csv"

_SUFFIXES = {"inc", "llc", "corp", "corporation", "co", "ltd", "lp", "llp", "company", "limited", "gmbh", "bv", "srl", "plc", "ag", "sa"}
_US_STATES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
    "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky",
    "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico",
    "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania",
    "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming", "us", "usa",
}
_PEOPLE_SEARCH_RE = re.compile(r"people|background|search|lookup|find|reverse|public\s*record|verify", re.I)

METHODS = ("email", "form", "both", "postal")
CATEGORIES = ("people-search", "marketing", "risk", "credit", "platform", "other")


def slugify(name: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split()
    while len(text) > 1 and text[-1] in _SUFFIXES:
        text.pop()
    return "-".join(text)[:60].strip("-") or "broker"


def _find(row: dict, pred) -> str:
    for key, value in row.items():
        if key and pred(re.sub(r"\s+", " ", key.strip().lower())):
            return (value or "").strip()
    return ""


def _to_int(value: str) -> int | None:
    value = (value or "").replace(",", "").strip()
    try:
        return int(float(value))
    except ValueError:
        return None


def _to_float(value: str) -> float | None:
    value = (value or "").replace(",", "").strip()
    try:
        return float(value)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Parsing the California registry CSV
# --------------------------------------------------------------------------

def _first_url(value: str) -> str:
    """Registry free-text URL fields sometimes hold several hosts ('a.com; b.com')."""
    value = (value or "").strip()
    if not value:
        return ""
    m = re.search(r"https?://[^\s;,]+", value)
    if m:
        return m.group(0).rstrip(".,);'\"")
    for part in re.split(r"[;,\n]|\s{2,}", value):
        part = part.strip()
        if re.match(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$", part, re.I):
            return "https://" + part
    return value.split()[0]


def parse_ca_registry(raw: bytes) -> list[dict]:
    """Turn a CPPA registry CSV export into broker dicts, grouped by contact email."""
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    today = date.today().isoformat()
    groups: dict[str, list[dict]] = defaultdict(list)

    for row in rows:
        name = _find(row, lambda k: k.startswith("data broker name"))
        if not name:
            continue
        email = _find(row, lambda k: k.startswith("data broker primary contact email")).lower()
        key = email or f"name:{slugify(name)}"
        groups[key].append(row)

    out: list[dict] = []
    for email, group in groups.items():
        first = group[0]
        name = _find(first, lambda k: k.startswith("data broker name"))
        aka = sorted({_find(r, lambda k: k.startswith("data broker name")) for r in group} - {name})
        website = _first_url(_find(first, lambda k: k.startswith("data broker primary website")))
        rights_url = _first_url(_find(first, lambda k: "primary website that contains details" in k))
        dba = _find(first, lambda k: k.startswith("doing business as"))

        exemptions = []
        for label, pred in (
            ("FCRA", lambda k: "federal fair credit reporting act" in k and k.startswith("the data broker")),
            ("GLBA", lambda k: "gramm" in k and k.startswith("the data broker")),
            ("IIPPA", lambda k: "insurance information and privacy protection" in k),
            ("CMIA", lambda k: "confidentiality of medical information" in k),
            ("HIPAA", lambda k: "hipaa privacy" in k and k.startswith("the data broker")),
        ):
            if _find(first, pred).lower().startswith("yes"):
                exemptions.append(label)

        total = sum((_to_int(_find(r, lambda k: k.startswith("requests to delete - total requests received") and "complied" not in k and "denied" not in k)) or 0) for r in group)
        complied = sum((_to_int(_find(r, lambda k: k.startswith("requests to delete - total requests received - complied in whole"))) or 0) for r in group)
        part = sum((_to_int(_find(r, lambda k: k.startswith("requests to delete - total requests received - complied in part"))) or 0) for r in group)
        denied = sum((_to_int(_find(r, lambda k: k.startswith("requests to delete - total requests received - denied"))) or 0) for r in group)
        medians = [_to_float(_find(r, lambda k: k.startswith("requests to delete - the number of days") and "median" in k)) for r in group]
        medians = [m for m in medians if m is not None]
        context = _find(first, lambda k: k.startswith("additional context"))

        notes = []
        if dba:
            notes.append(f"DBA: {dba}.")
        if context:
            notes.append(context[:400])
        if aka:
            notes.append("")  # aka shown separately
        category = "people-search" if _PEOPLE_SEARCH_RE.search(name) else "marketing"
        out.append({
            "slug": slugify(name),
            "name": name,
            "aka": ", ".join(aka),
            "website": website,
            "email": email,
            "privacy_url": rights_url,
            "opt_out_url": rights_url,
            "address": _find(first, lambda k: k.startswith("data broker primary street address")),
            "city": _find(first, lambda k: k.startswith("data broker city")),
            "region": _find(first, lambda k: k.startswith("data broker state")),
            "postal": _find(first, lambda k: k.startswith("data broker zip code")),
            "country": _find(first, lambda k: k.startswith("data broker country")),
            "method": "email",
            "category": category,
            "coverage": "us",
            "notes": " ".join(n for n in notes).strip(),
            "exemptions": ", ".join(sorted(exemptions)),
            "source": "CPPA data broker registry",
            "checked_at": today,
            "ca_delete_total": total or None,
            "ca_delete_complied": (complied + part) if (complied + part) else (0 if total else None),
            "ca_delete_denied": denied if total else None,
            "ca_delete_median_days": (sum(medians) / len(medians)) if medians else None,
        })
    return out


# --------------------------------------------------------------------------
# Upsert
# --------------------------------------------------------------------------

def _merge_list(old: str, new: str) -> str:
    parts = {p.strip() for p in (old or "").split(",") if p.strip()} | {p.strip() for p in (new or "").split(",") if p.strip()}
    return ",".join(sorted(parts))


def _merge_method(old: str, new: str) -> str:
    if old == new or not old:
        return new or old or "email"
    return "both"


def _domain(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?([a-z0-9.\-]+)", (url or "").strip().lower())
    return m.group(1) if m else ""


def upsert_broker(conn: sqlite3.Connection, b: dict) -> str:
    """Insert or merge one broker. Returns 'added' or 'updated'."""
    now = db.now_iso()
    existing = None
    if b.get("email"):
        existing = conn.execute("SELECT * FROM brokers WHERE lower(email) = lower(?)", (b["email"],)).fetchone()
    if existing is None:
        existing = conn.execute("SELECT * FROM brokers WHERE slug = ?", (b["slug"],)).fetchone()
    if existing is None and b.get("website"):
        dom = _domain(b["website"])
        if dom and dom not in ("facebook.com", "twitter.com", "linkedin.com", "instagram.com"):
            existing = conn.execute(
                "SELECT * FROM brokers WHERE lower(website) LIKE ? ORDER BY (email = '') ASC LIMIT 1",
                (f"%//{dom}%",)).fetchone() or conn.execute(
                "SELECT * FROM brokers WHERE lower(website) LIKE ? ORDER BY (email = '') ASC LIMIT 1",
                (f"%{dom}%",)).fetchone()
    if existing is None:
        cols = {k: b.get(k) for k in (
            "slug", "name", "aka", "website", "email", "privacy_url", "opt_out_url", "address", "city",
            "region", "postal", "country", "method", "category", "coverage", "priority", "notes",
            "exemptions", "source", "checked_at", "ca_delete_total", "ca_delete_complied",
            "ca_delete_denied", "ca_delete_median_days") if b.get(k) is not None}
        cols.setdefault("slug", slugify(b.get("name", "")))
        # make slug unique if a different broker already owns it
        base = cols["slug"]
        n = 2
        while conn.execute("SELECT 1 FROM brokers WHERE slug = ?", (cols["slug"],)).fetchone():
            cols["slug"] = f"{base}-{n}"
            n += 1
        cols["created_at"] = now
        cols["updated_at"] = now
        names = ", ".join(cols)
        marks = ", ".join("?" for _ in cols)
        conn.execute(f"INSERT INTO brokers ({names}) VALUES ({marks})", tuple(cols.values()))
        return "added"

    old = dict(existing)
    upd: dict = {"updated_at": now}
    for field in ("name", "website", "privacy_url", "opt_out_url", "address", "city", "region", "postal", "country"):
        if b.get(field) and not old.get(field):
            upd[field] = b[field]
    if b.get("email") and not old.get("email"):
        upd["email"] = b["email"]
    if b.get("aka") and not old.get("aka"):
        upd["aka"] = b["aka"]
    is_people_search = (b.get("source") or "").startswith("BADBOOL")
    if b.get("notes") and (is_people_search or (old.get("notes") != b["notes"] and b.get("source") == "CPPA data broker registry")):
        upd["notes"] = b["notes"]
    if is_people_search and b.get("opt_out_url"):
        # the curated people-search page is more specific than the registry's generic privacy URL
        upd["opt_out_url"] = b["opt_out_url"]
    if is_people_search and b.get("email") and not old.get("email"):
        upd["email"] = b["email"]
    if b.get("exemptions"):
        upd["exemptions"] = _merge_list(old.get("exemptions", ""), b["exemptions"])
    if b.get("coverage"):
        upd["coverage"] = _merge_list(old.get("coverage", ""), b["coverage"])
    if b.get("method"):
        upd["method"] = _merge_method(old.get("method", ""), b["method"])
    if b.get("priority") and (b["priority"] or 0) > (old.get("priority") or 0):
        upd["priority"] = b["priority"]
    if b.get("category") == "people-search":
        upd["category"] = "people-search"
    if b.get("source") and not old.get("source"):
        upd["source"] = b["source"]
    if b.get("checked_at"):
        upd["checked_at"] = max(old.get("checked_at") or "", b["checked_at"])
    for stat in ("ca_delete_total", "ca_delete_complied", "ca_delete_denied", "ca_delete_median_days"):
        if b.get(stat) is not None and old.get(stat) is None:
            upd[stat] = b[stat]
    if b.get("source", "").startswith("CPPA"):
        # registry stats are refreshed on each live import
        for stat in ("ca_delete_total", "ca_delete_complied", "ca_delete_denied", "ca_delete_median_days"):
            if b.get(stat) is not None:
                upd[stat] = b[stat]

    sets = ", ".join(f"{k} = ?" for k in upd)
    conn.execute(f"UPDATE brokers SET {sets} WHERE id = ?", (*upd.values(), old["id"]))
    return "updated"


def _load_json(path) -> list[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def import_people_search(conn: sqlite3.Connection, path=None) -> int:
    path = path or config.SEED_DIR / "people_search.json"
    n = 0
    for b in _load_json(path):
        b = dict(b)
        b.setdefault("privacy_url", b.get("opt_out_url", ""))
        b.setdefault("coverage", "us")
        b["email"] = (b.get("email") or "").lower()
        b["method"] = "both" if b.get("email") else "form"
        upsert_broker(conn, b)
        n += 1
    return n


def _coverage_from_countries(countries) -> str:
    cov = set()
    for c in countries or []:
        c = str(c).lower().strip()
        if not c:
            continue
        key = c.replace("_", " ")
        if key in ("eu", "eea", "europe"):
            cov.add("eu")
        elif key in ("uk", "united kingdom", "great britain"):
            cov.add("uk")
        elif key in _US_STATES or key in ("us other", "us_other"):
            cov.add("us")
        elif key == "canada other":
            cov.add("canada")
        elif key in ("global", "worldwide", "*"):
            cov.add("global")
        else:
            cov.add(key.replace(" ", "_"))
    return ",".join(sorted(cov)) or "global"


def import_intl(conn: sqlite3.Connection, path=None) -> int:
    path = path or config.SEED_DIR / "intl_brokers.json"
    n = 0
    for b in _load_json(path):
        b = dict(b)
        b["coverage"] = _coverage_from_countries(b.get("countries"))
        b["email"] = (b.get("email") or "").lower()
        b["method"] = "email"
        upsert_broker(conn, b)
        n += 1
    return n


def import_ca_bytes(conn: sqlite3.Connection, raw: bytes, source: str = "CPPA data broker registry") -> dict:
    counts = {"added": 0, "updated": 0}
    for b in parse_ca_registry(raw):
        if source != "CPPA data broker registry":
            b["source"] = source
        counts[upsert_broker(conn, b)] += 1
    return counts


def refresh_ca_registry(conn: sqlite3.Connection, url: str = CA_REGISTRY_URL, timeout: int = 40) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "unlist/0.1 (self-hosted data broker removal)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    counts = import_ca_bytes(conn, raw)
    db.set_setting(conn, "ca_last_refresh", db.now_iso())
    db.add_event(conn, "registry", f"CPPA registry refreshed: {counts['added']} added, {counts['updated']} updated")
    return counts


def load_seed(conn: sqlite3.Connection) -> dict:
    """Import all bundled seed sources once (idempotent)."""
    out = {"ca": 0, "people_search": 0, "intl": 0}
    ca_path = config.SEED_DIR / "ca_registry.csv"
    if ca_path.exists():
        out["ca"] = sum(import_ca_bytes(conn, ca_path.read_bytes()).values())
    out["people_search"] = import_people_search(conn)
    out["intl"] = import_intl(conn)
    db.set_setting(conn, "seed_loaded", {**out, "at": db.now_iso()})
    db.add_event(conn, "registry", f"Seeded registry: {out['ca']} registry rows, {out['people_search']} people-search, {out['intl']} international")
    return out


def load_overrides() -> dict:
    """Curated corrections shipped in data/seed/overrides.json (URLs, brand→parent)."""
    path = config.SEED_DIR / "overrides.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def apply_overrides(conn: sqlite3.Connection) -> dict:
    """Apply curated URL corrections to existing databases (idempotent).

    Existing installs keep their broker rows when a new image is deployed, so
    fixes shipped in seed/overrides.json are applied at startup instead of
    relying on a fresh seed import. Returns {"urls": n_updated}.
    """
    stats = {"urls": 0}
    now = db.now_iso()
    for slug, url in (load_overrides().get("urls") or {}).items():
        row = conn.execute("SELECT id, opt_out_url FROM brokers WHERE slug = ?", (slug,)).fetchone()
        if row is None or row["opt_out_url"] == url:
            continue
        conn.execute(
            "UPDATE brokers SET opt_out_url = ?, privacy_url = CASE WHEN privacy_url = '' THEN ? ELSE privacy_url END,"
            " updated_at = ? WHERE id = ?", (url, url, now, row["id"]))
        stats["urls"] += 1
    if stats["urls"]:
        db.add_event(conn, "registry", f"Applied {stats['urls']} curated opt-out URL fix(es)")
    return stats


def parent_map(conn: sqlite3.Connection) -> dict:
    """brand slug → parent-company info and the parent's own case (from overrides).

    Brands of a parent company that already has a removal email case are usually
    redundant as manual web-form opt-outs — the parent is asked to cover all its
    DBAs. The UI lists them separately so users don't fight a blocked form.
    """
    out: dict[str, dict] = {}
    for group in (load_overrides().get("parents") or []):
        pslug = group.get("parent_slug")
        if not pslug:
            continue
        parent = conn.execute("SELECT id, name, email, slug FROM brokers WHERE slug = ?", (pslug,)).fetchone()
        if parent is None:
            continue
        case = conn.execute(
            "SELECT id, status, sent_at, due_at FROM cases WHERE broker_id = ?", (parent["id"],)).fetchone()
        info = {
            "parent_slug": pslug,
            "parent_name": parent["name"],
            "parent_email": parent["email"] or "",
            "parent_broker_id": parent["id"],
            "parent_case_id": case["id"] if case else None,
            "parent_case_status": case["status"] if case else None,
            "parent_sent_at": case["sent_at"] if case else "",
            "note": group.get("note", ""),
        }
        for brand in group.get("brands") or []:
            out[brand] = dict(info)
    return out


def ensure_seeded(conn: sqlite3.Connection) -> None:
    if db.get_setting(conn, "seed_loaded") is None:
        load_seed(conn)
        conn.commit()
    apply_overrides(conn)
    conn.commit()


# --------------------------------------------------------------------------
# Reporting / search
# --------------------------------------------------------------------------

def escape_like(text: str) -> str:
    """Escape LIKE wildcards so `text` matches literally (use with ESCAPE '\\')."""
    return str(text).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def broker_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM brokers WHERE active = 1").fetchone()["n"]


def list_brokers(conn: sqlite3.Connection, *, q: str = "", regime: str = "",
                 channel: str = "", method: str = "", category: str = "", status: str = "", sort: str = "default",
                 limit: int = 50, offset: int = 0) -> dict:
    sql = [
        "SELECT b.id, b.slug, b.name, b.aka, b.website, b.email, b.privacy_url, b.opt_out_url,",
        " b.address, b.city, b.region, b.postal, b.country, b.method, b.category, b.coverage,",
        " b.priority, b.notes, b.exemptions, b.source, b.checked_at,",
        " b.ca_delete_total, b.ca_delete_complied, b.ca_delete_denied, b.ca_delete_median_days,",
        " c.id AS case_id, c.status AS case_status, c.channel AS case_channel, c.sent_at, c.due_at,",
        " c.followups, c.next_followup_at",
        " FROM brokers b LEFT JOIN cases c ON c.broker_id = b.id",
        " WHERE b.active = 1",
    ]
    args: list = []
    if q:
        # Treat the query literally: without escaping, "%" / "_" / "\" in user
        # input act as (or break) LIKE wildcards. Still fully parameterized.
        like = "%" + escape_like(q.lower()) + "%"
        sql.append(" AND (lower(b.name) LIKE ? ESCAPE '\\' OR lower(b.email) LIKE ? ESCAPE '\\' OR lower(b.website) LIKE ? ESCAPE '\\'"
                   " OR lower(b.aka) LIKE ? ESCAPE '\\' OR lower(b.notes) LIKE ? ESCAPE '\\')")
        args += [like, like, like, like, like]
    if method and method in ("email", "form", "both", "postal") and method != channel:
        if method == "email":
            sql.append(" AND b.method IN ('email', 'both')")
        elif method == "form":
            sql.append(" AND b.method IN ('form', 'both')")
        else:
            sql.append(" AND b.method = ?")
            args.append(method)
    if category:
        sql.append(" AND b.category = ?")
        args.append(category)
    if status:
        if status == "none":
            sql.append(" AND c.id IS NULL")
        elif status == "active":
            sql.append(" AND c.status IN ('queued', 'sent', 'action_needed', 'replied')")
        elif status == "done":
            sql.append(" AND c.status IN ('removed', 'rejected', 'skipped')")
        elif status == "open":
            sql.append(" AND c.id IS NOT NULL AND c.status IN ('new', 'queued', 'sent', 'action_needed', 'replied')")
        elif status == "todo":
            sql.append(" AND c.id IS NOT NULL AND c.status IN ('new', 'action_needed', 'queued')")
        else:
            sql.append(" AND c.status = ?")
            args.append(status)
    sql.append(" ORDER BY b.name COLLATE NOCASE")
    rows = [dict(r) for r in conn.execute(" ".join(sql), args).fetchall()]

    total_scope = len(rows)
    if regime:
        rows = [r for r in rows if coverage_matches(regime, r["coverage"])]
    if channel == "email":
        rows = [r for r in rows if r["method"] in ("email", "both") and r["email"]]
    elif channel == "form":
        rows = [r for r in rows if r["method"] in ("form", "both", "postal")]

    if sort == "priority":
        rows.sort(key=lambda r: (-r["priority"], r["name"].lower()))
    elif sort == "status":
        order = {"action_needed": 0, "replied": 1, "sent": 2, "queued": 3, "new": 4, None: 5, "rejected": 6, "skipped": 7, "removed": 8}
        rows.sort(key=lambda r: (order.get(r["case_status"], 5), r["name"].lower()))
    elif sort == "deletions":
        rows.sort(key=lambda r: (-(r["ca_delete_total"] or 0), r["name"].lower()))

    total = len(rows)
    items = rows[offset:offset + limit]
    return {"total": total, "total_available": total_scope, "offset": offset, "limit": limit, "items": items}


def facets(conn: sqlite3.Connection) -> dict:
    cats = [r["category"] for r in conn.execute("SELECT DISTINCT category FROM brokers WHERE active = 1 ORDER BY category")]
    return {"categories": cats, "methods": list(METHODS)}
