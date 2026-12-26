"""Request letter templates (editable in the UI) and rendering helpers."""
from __future__ import annotations

import sqlite3
from datetime import date

from jinja2 import Environment

from . import db
from .statutes import regime as get_regime

TEMPLATE_KEYS = ("request_ccpa", "request_us", "request_gdpr", "request_uk", "request_generic", "followup")

REGIME_TEMPLATE = {
    "ccpa": "request_ccpa",
    "us": "request_us",
    "gdpr": "request_gdpr",
    "uk-gdpr": "request_uk",
    "generic": "request_generic",
}

DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "request_ccpa": {
        "subject": "California deletion and opt-out request — {{ p.full_name }}",
        "body": """To the Privacy Office, {{ broker.name }}:

I am a California resident. Under the California Consumer Privacy Act, as amended by the California Privacy Rights Act of 2020 (Cal. Civ. Code § 1798.105), I request that {{ broker.name }}:

1. Delete all personal information you hold about me, including information collected from other sources.
2. Direct your service providers and contractors to delete my personal information.
3. Stop selling or sharing my personal information, and limit the use of my sensitive personal information (Cal. Civ. Code §§ 1798.120, 1798.121).
4. Do not sell or share my personal information in the future.

Information to identify me:
{{ p.identity_block }}

Please confirm in writing that this request has been completed within 45 days, as required by Cal. Civ. Code § 1798.130(a)(2). If you refuse any part of the request, tell me which exemption you rely on and how I can appeal.

Sincerely,
{{ p.full_name }}
{{ p.address_block }}
{{ p.email }}""",
    },
    "request_us": {
        "subject": "Deletion and opt-out request — {{ p.full_name }}",
        "body": """To the Privacy Office, {{ broker.name }}:

I am a resident of {{ p.region }}, {{ p.country }}. Under the consumer privacy law of my state of residence, including any right to delete, to opt out of the sale of my personal information, targeted advertising and profiling, and to appeal a refusal, I request that {{ broker.name }}:

1. Delete all personal information you hold about me, including information obtained from other sources.
2. Opt me out of the sale or sharing of my personal information, targeted advertising, and profiling.
3. Tell me whether you have sold or shared my information and to whom, if your state's law provides that right.

Information to identify me:
{{ p.identity_block }}

Please respond within the 45-day period your state's law allows (extendable once, with notice). If you refuse any part of this request, tell me the reason and how I can appeal.

Sincerely,
{{ p.full_name }}
{{ p.address_block }}
{{ p.email }}""",
    },
    "request_gdpr": {
        "subject": "Request for erasure and objection to processing (Art. 17 and Art. 21 GDPR) — {{ p.full_name }}",
        "body": """To the Data Protection Officer, {{ broker.name }}:

I am exercising my rights under Regulation (EU) 2016/679 (GDPR):

1. Erasure (Art. 17(1)): delete all personal data you hold about me.
2. Objection (Art. 21(1)–(2)): object to any processing for direct marketing and to processing based on legitimate interests.
3. Restriction (Art. 18(1)): restrict processing while this request is handled.
4. Information (Art. 15): tell me which categories of my data you hold and to whom you have disclosed them.

Information to identify me:
{{ p.identity_block }}

You must respond without undue delay and in any event within one month (Art. 12(3)). If you do not comply, I will lodge a complaint with {{ regime.complaint }} (Art. 77).

Sincerely,
{{ p.full_name }}
{{ p.address_block }}
{{ p.email }}""",
    },
    "request_uk": {
        "subject": "Request for erasure and objection to processing (Art. 17 and Art. 21 UK GDPR) — {{ p.full_name }}",
        "body": """To the Data Protection Officer, {{ broker.name }}:

I am exercising my rights under the UK GDPR and the Data Protection Act 2018:

1. Erasure (Art. 17(1)): delete all personal data you hold about me.
2. Objection (Art. 21(1)–(2)): object to any processing for direct marketing and to processing based on legitimate interests.
3. Restriction (Art. 18(1)): restrict processing while this request is handled.
4. Information (Art. 15): tell me which categories of my data you hold and to whom you have disclosed them.

Information to identify me:
{{ p.identity_block }}

You must respond without undue delay and in any event within one month (Art. 12(3)). If you do not comply, I will complain to {{ regime.complaint }}.

Sincerely,
{{ p.full_name }}
{{ p.address_block }}
{{ p.email }}""",
    },
    "request_generic": {
        "subject": "Request to delete my personal information — {{ p.full_name }}",
        "body": """To the Privacy Office, {{ broker.name }}:

Under {{ regime.citations }}, I request that {{ broker.name }}:

1. Delete all personal information you hold about me.
2. Stop selling, sharing or otherwise disclosing my personal information.
3. Stop sending me marketing communications.
4. Confirm in writing when this has been done.

Information to identify me:
{{ p.identity_block }}

Please respond within {{ regime.deadline_days }} days. If you refuse, tell me the reason and how I can complain.

Sincerely,
{{ p.full_name }}
{{ p.address_block }}
{{ p.email }}""",
    },
    "followup": {
        "subject": "Follow-up: overdue deletion request — {{ p.full_name }}",
        "body": """To the Privacy Office, {{ broker.name }}:

On {{ case.sent_at }}, I asked you to delete my personal information and to stop selling or sharing it. The legal deadline for your response was {{ case.due_at }}, and I have not received a substantive response.

Please confirm within 10 days that my data has been deleted. If I do not hear from you, I will complain to {{ regime.complaint }} and take any other steps available to me.

For reference, my details:
{{ p.identity_block }}

Sincerely,
{{ p.full_name }}
{{ p.address_block }}
{{ p.email }}""",
    },
}


def ensure_templates(conn: sqlite3.Connection) -> None:
    for key, tpl in DEFAULT_TEMPLATES.items():
        conn.execute(
            "INSERT OR IGNORE INTO templates (key, subject, body, updated_at) VALUES (?, ?, ?, ?)",
            (key, tpl["subject"], tpl["body"], db.now_iso()),
        )


def get_template(conn: sqlite3.Connection, key: str) -> dict:
    row = conn.execute("SELECT * FROM templates WHERE key = ?", (key,)).fetchone()
    if row is None:
        tpl = DEFAULT_TEMPLATES.get(key) or DEFAULT_TEMPLATES["request_generic"]
        return {"key": key, "subject": tpl["subject"], "body": tpl["body"], "updated_at": ""}
    return dict(row)


def list_templates(conn: sqlite3.Connection) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM templates")]
    order = {k: i for i, k in enumerate(TEMPLATE_KEYS)}
    rows.sort(key=lambda r: order.get(r["key"], 99))
    return rows


def save_template(conn: sqlite3.Connection, key: str, subject: str, body: str) -> dict:
    if key not in TEMPLATE_KEYS:
        raise ValueError("unknown template")
    conn.execute(
        "INSERT INTO templates (key, subject, body, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET subject = excluded.subject, body = excluded.body, updated_at = excluded.updated_at",
        (key, subject, body, db.now_iso()),
    )
    return get_template(conn, key)


def reset_template(conn: sqlite3.Connection, key: str) -> dict:
    if key not in TEMPLATE_KEYS:
        raise ValueError("unknown template")
    tpl = DEFAULT_TEMPLATES[key]
    return save_template(conn, key, tpl["subject"], tpl["body"])


def _split(value: str) -> list[str]:
    parts = []
    for chunk in (value or "").replace(";", "\n").replace(",", "\n").splitlines():
        chunk = chunk.strip()
        if chunk:
            parts.append(chunk)
    return parts


def profile_context(p: dict) -> dict:
    """Pre-compute the profile fields templates refer to."""
    p = dict(p or {})
    aliases = _split(p.get("aliases", ""))
    emails = [e for e in [p.get("email", "")] + _split(p.get("alt_emails", "")) if e]
    phones = _split(p.get("phone", ""))
    addr = ", ".join(x for x in [p.get("address", ""), p.get("city", ""),
                                 " ".join(x for x in [p.get("region", ""), p.get("postal", "")] if x),
                                 p.get("country", "")] if x)

    lines = []
    if p.get("full_name"):
        lines.append(f"- Full name: {p['full_name']}")
    if aliases:
        lines.append("- Other names used: " + "; ".join(aliases))
    if p.get("dob"):
        lines.append(f"- Date of birth: {p['dob']}")
    if emails:
        lines.append("- Email: " + "; ".join(emails))
    if phones:
        lines.append("- Phone: " + "; ".join(phones))
    if addr:
        lines.append(f"- Address: {addr}")

    p.update({
        "aliases_list": aliases,
        "emails": emails,
        "phones": phones,
        "address_block": "\n".join(x for x in [
            p.get("address", ""),
            " ".join(x for x in [p.get("city", ""), p.get("region", ""), p.get("postal", "")] if x),
            p.get("country", ""),
        ] if x),
        "identity_block": "\n".join(lines),
        "region": p.get("region") or "",
        "country": p.get("country") or "",
    })
    return p


# Templates are editable from the UI, so they are untrusted input. A sandboxed
# environment refuses attribute access starting with "_" (no __class__ /
# __mro__ / __subclasses__ traversal), which is what turns a harmless-looking
# {{ ''.__class__ }} into arbitrary code execution in a plain Environment.
_env = Environment(autoescape=False)  # output is plain-text email, not HTML
try:
    from jinja2.sandbox import SandboxedEnvironment
    _env = SandboxedEnvironment(autoescape=False)
except ImportError:  # pragma: no cover - jinja2 always ships the sandbox
    pass


def render(conn: sqlite3.Connection, key: str, broker: dict, profile: dict, case: dict | None = None,
           subject_override: str | None = None, body_override: str | None = None) -> dict:
    """Render a template for one broker. Returns {'subject', 'body'}."""
    tpl = get_template(conn, key)
    p = profile_context(profile or {})
    reg = get_regime((profile or {}).get("regime", "generic"))
    ctx = {
        "p": p,
        "broker": broker or {},
        "regime": reg,
        "case": case or {},
        "date": date.today().strftime("%d %B %Y"),
    }
    subject_src = subject_override if subject_override is not None else tpl["subject"]
    body_src = body_override if body_override is not None else tpl["body"]
    try:
        subject = _env.from_string(subject_src).render(**ctx).strip()
        body = _env.from_string(body_src).render(**ctx).strip()
    except Exception as exc:  # user-edited template error must not 500
        return {"subject": "", "body": "", "error": f"Template error: {exc}"}
    return {"subject": subject, "body": body + "\n"}


def request_key(regime_key: str) -> str:
    return REGIME_TEMPLATE.get(regime_key or "", "request_generic")
