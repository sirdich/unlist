#!/usr/bin/env python3
"""Build the bundled broker seed files from public sources.

Usage:
    python scripts/build_seed.py <research-dir>

The research dir must contain:
  ca_registry.csv        CPPA data broker registry export (downloaded live)
  badbool.md             https://github.com/yaelwrites/Big-Ass-Data-Broker-Opt-Out-List
  more_brokers.json      https://github.com/gary23w/f-ck_data_brokers (MIT), src/fuck_data_brokers/data/more_brokers.json

Outputs (in unlist/data/seed/):
  ca_registry.csv
  people_search.json
  intl_brokers.json
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "unlist" / "data" / "seed"

# BADBOOL sections that are people-search / background-check sites. Everything
# else in the list (search engines, credit freezes, resources) is skipped.
SKIP_TITLES = {
    "search engines", "people search sites", "special circumstances",
    "preventing identity theft & opting out of marketing sites",
    "additional options (paid and free)", "additional resources",
}
# Sections whose removal route is another site's opt-out page (so merging them
# would just duplicate that broker's request).
SKIP_SECTIONS = {"freepeopledirectory"}

EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff\u2600-\u27bf\ufe0f\u200d]+"
)


def slugify(text: str) -> str:
    text = text.lower().replace("’", "'").replace("'", "")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")[:60] or "broker"


def clean_md(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("*", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def build_people_search(md_path: Path) -> list[dict]:
    md = md_path.read_text(encoding="utf-8")
    parts = re.split(r"(?m)^#{2,4}\s+", md)
    seen: set[str] = set()
    out: list[dict] = []
    for part in parts[1:]:
        title, _, body = part.partition("\n")
        title_raw = title.strip()
        if not title_raw or title_raw.lower().startswith(("preventing", "additional")):
            continue
        priority = 2 if "☠" in title_raw else 0
        flags = {
            "requires_phone": "📞" in title_raw,
            "paid": "💰" in title_raw,
        }
        if "🎫" in title_raw:
            # driver's-license style verification
            flags["requires_id"] = True
        name = clean_md(EMOJI_RE.sub("", title_raw)).strip(" -–—")
        if not name or name.lower() in SKIP_TITLES or slugify(name) in SKIP_SECTIONS:
            continue
        links = re.findall(r"\[([^\]]+)\]\((https?://[^)]+)\)", body)
        opt_links = [
            u for (label, u) in links
            if re.search(r"opt|remov|suppress|privacy|delete|control|ccpa|dsar", f"{label} {u}", re.I)
            and not re.search(r"axciom|acxiom\.com/privacy/(fr|it|es)/", u, re.I)
        ]
        if not opt_links:
            continue
        # Prefer the English/US page when the section lists several locales
        url = next((u for (lbl, u) in links if "optout" in u or "opt-out" in u), None) or \
              next((u for (lbl, u) in links if re.search(r"\bU\.?S\.?\b", lbl)), None) or opt_links[0]
        # Normalise the two "that's them" style apostrophes
        if "thatsthem.com" in url:
            url = "https://thatsthem.com/optout"
        slug = slugify(name)
        if slug in seen:
            continue
        seen.add(slug)
        # Short human note: first sentence(s) of the section, stripped of markup.
        note = clean_md(EMOJI_RE.sub("", body))
        note = note.split("\n")[0][:420].strip()
        website = ""
        for (_label, u) in links:
            if u != url and re.search(r"^https?://(www\.)?[a-z0-9.-]+/?$", u, re.I):
                website = u
                break
        if not website:
            m = re.match(r"https?://(?:www\.)?([^/]+)", url)
            if m:
                website = f"https://{m.group(1)}"
        emails = re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", clean_md(body))
        out.append({
            "slug": slug,
            "name": name,
            "website": website,
            "opt_out_url": url,
            "email": emails[0].lower() if emails else "",
            "method": "form",
            "category": "people-search",
            "priority": priority,
            "notes": note,
            **flags,
            "source": "BADBOOL (yaelwrites/Big-Ass-Data-Broker-Opt-Out-List)",
        })
    # Order: critical first, then alphabetical
    out.sort(key=lambda b: (-b["priority"], b["name"].lower()))
    return out


def build_intl(more_path: Path) -> list[dict]:
    data = json.loads(more_path.read_text(encoding="utf-8"))
    out: list[dict] = []
    seen: set[str] = set()

    def add(entry: dict, coverage: list[str] | None = None):
        email = (entry.get("email") or "").strip()
        if not email or "@" not in email or " " in email:
            return
        name = (entry.get("name") or "").strip()
        if not name:
            return
        slug = slugify(name)
        if slug in seen:
            return
        seen.add(slug)
        instr = entry.get("instructions")
        note = ""
        if isinstance(instr, dict):
            note = instr.get("en", "") or ""
        countries = coverage if coverage is not None else entry.get("only") or entry.get("coverage") or []
        if isinstance(countries, dict):
            countries = list(countries.keys())
        out.append({
            "slug": slug,
            "name": name,
            "email": email,
            "website": entry.get("website") or "",
            "rights_url": entry.get("rights_url") or "",
            "countries": sorted({str(c).lower() for c in countries}),
            "notes": note[:500],
            "checked": entry.get("checked") or "",
            "category": entry.get("category") or "marketing",
            "source": "f-ck_data_brokers community list (MIT)",
        })

    for entry in data.get("brokers", []):
        add(entry)
    for entry in (data.get("regional") or {}).values():
        cov = list((entry.get("coverage") or {}).keys())
        add(entry, cov)
    out.sort(key=lambda b: b["name"].lower())
    return out


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    research = Path(sys.argv[1])
    SEED.mkdir(parents=True, exist_ok=True)

    shutil.copyfile(research / "ca_registry.csv", SEED / "ca_registry.csv")
    ps = build_people_search(research / "badbool.md")
    (SEED / "people_search.json").write_text(json.dumps(ps, indent=1, ensure_ascii=False), encoding="utf-8")
    intl = build_intl(research / "more_brokers.json")
    (SEED / "intl_brokers.json").write_text(json.dumps(intl, indent=1, ensure_ascii=False), encoding="utf-8")
    print("ca_registry.csv: copied")
    print(f"people_search.json: {len(ps)} brokers")
    print(f"intl_brokers.json: {len(intl)} brokers")


if __name__ == "__main__":
    main()
