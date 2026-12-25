# Bundled broker data — sources and licences

The registry that ships in `unlist/data/seed/` is assembled from public sources.
`scripts/build_seed.py` rebuilds it. Nothing here is a statement that any
broker's contact details or opt-out page are still correct today — verify
before you rely on them, and use the **Refresh CPPA registry** button (or
`unlist refresh`) to pull the latest official registry.

## `ca_registry.csv`

- **Source:** California Privacy Protection Agency, Data Broker Registry
  export — <https://cppa.ca.gov/data_broker_registry/> (`registry.csv`)
- **What:** 625 registered data brokers (as of the snapshot bundled here, Dec 2026)
  with primary contact email, website, consumer-rights page, exemption flags,
  and deletion-request statistics.
- **Licence:** public record published by a state agency.
- **Fields used:** name, DBA, website, contact email, street/city/state/zip,
  consumer-rights URL, FCRA/GLBA/IIPA/CMIA/HIPAA flags, request counts.

## `people_search.json`

- **Source:** BADBOOL — *Big Ass Data Broker Opt-Out List* by Yael Grauer,
  <https://github.com/yaelwrites/Big-Ass-Data-Broker-Opt-Out-List>
  (snapshot: 5 December 2026 update).
- **What:** ~35 people-search and background-check sites with a curated
  opt-out URL, priority flag (☠ critical), and notes extracted from the list
  (flags for phone/ID requirements and paid services).
- **Licence:** see the BADBOOL repository terms; used here with attribution.

## `intl_brokers.json`

- **Source:** `f-ck_data_brokers` by gary23w,
  <https://github.com/gary23w/f-ck_data_brokers> — file
  `src/fuck_data_brokers/data/more_brokers.json`, **MIT License**.
- **What:** ~197 brokers outside (or only partly inside) the California registry,
  mainly EU/UK, with privacy email, rights page, coverage regions and last
  checked date.
- **Licence:** MIT — copyright the f-ck_data_brokers contributors.

## How they are merged

Imports are idempotent. Records are matched by email address, then by slug,
then by website domain; missing fields are filled from other sources, the
curated people-search opt-out URL wins over a generic privacy URL, and the
California registry's deletion statistics are refreshed on every update.
