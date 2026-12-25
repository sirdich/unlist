"""Legal regimes: which request a person can make, and the clock a broker runs on.

Deadlines are the responder's outer limit in the statute/regulation:
  * CCPA/CPRA: 45 days, extendable once by 45 days with notice
    (Cal. Code Regs. tit. 11, § 7021(a)(1); Cal. Civ. Code § 1798.130(a)(2)).
  * GDPR (Art. 12(3)) and UK GDPR: one month, extendable by two further months.
  * Most other US state privacy statutes (VA, CO, CT, TX, OR, MT, ...): 45 days,
    extendable by 45.
This is informational, not legal advice.
"""
from __future__ import annotations

REGIMES: dict[str, dict] = {
    "ccpa": {
        "key": "ccpa",
        "label": "California (CCPA/CPRA)",
        "family": "us",
        "deadline_days": 45,
        "extension_days": 45,
        "citations": (
            "California Consumer Privacy Act, as amended by the California Privacy "
            "Rights Act of 2020 (Cal. Civ. Code §§ 1798.100–1798.199.100)"
        ),
        "complaint": (
            "the California Privacy Protection Agency (cppa.ca.gov) and the "
            "California Attorney General (oag.ca.gov/privacy/ccpa)"
        ),
    },
    "us": {
        "key": "us",
        "label": "Other US state privacy law",
        "family": "us",
        "deadline_days": 45,
        "extension_days": 45,
        "citations": (
            "the consumer privacy law of my state of residence, including any "
            "right to delete, to opt out of sale, targeted advertising and "
            "profiling, and to appeal a refusal"
        ),
        "complaint": "my state's Attorney General",
    },
    "gdpr": {
        "key": "gdpr",
        "label": "EU/EEA (GDPR)",
        "family": "eu",
        "deadline_days": 30,
        "extension_days": 60,
        "citations": (
            "Regulation (EU) 2016/679 (General Data Protection Regulation), in "
            "particular Articles 17 (erasure), 21 (objection) and 12(3)"
        ),
        "complaint": "my national data protection supervisory authority",
    },
    "uk-gdpr": {
        "key": "uk-gdpr",
        "label": "United Kingdom (UK GDPR)",
        "family": "uk",
        "deadline_days": 30,
        "extension_days": 60,
        "citations": (
            "the UK GDPR and the Data Protection Act 2018, in particular "
            "Articles 17 (erasure), 21 (objection) and 12(3)"
        ),
        "complaint": "the Information Commissioner's Office (ico.org.uk)",
    },
    "generic": {
        "key": "generic",
        "label": "Generic / other country",
        "family": "*",
        "deadline_days": 30,
        "extension_days": 30,
        "citations": "applicable data protection and consumer privacy law",
        "complaint": "the competent data protection authority in my country",
    },
}

REGIME_KEYS = list(REGIMES)

# Suggested regime from country + subdivision code (as typed in the profile).
EU_COUNTRIES = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR",
    "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK",
    "SI", "ES", "SE", "IS", "LI", "NO",
}


def suggest_regime(country: str, region: str = "") -> str:
    c = (country or "").strip().upper()
    r = (region or "").strip().upper()
    if c in ("US", "USA", "UNITED STATES"):
        return "ccpa" if r in ("CA", "CALIFORNIA") else "us"
    if c in ("GB", "UK", "UNITED KINGDOM"):
        return "uk-gdpr"
    if c in EU_COUNTRIES:
        return "gdpr"
    return "generic"


def regime(key: str) -> dict:
    return REGIMES.get(key or "", REGIMES["generic"])


def coverage_matches(regime_key: str, coverage: str) -> bool:
    """Does a broker's coverage list (comma-separated) cover this regime?"""
    fam = regime(regime_key)["family"]
    cov = {c.strip().lower() for c in (coverage or "").split(",") if c.strip()}
    if fam == "*" or "global" in cov:
        return True
    if "us" in cov and fam == "us":
        return True
    if "eu" in cov and fam == "eu":
        return True
    if ("uk" in cov or "eu" in cov) and fam == "uk":
        return True
    return fam in cov
