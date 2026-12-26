# Features in detail

The short version lives in the [README](../README.md); this page documents how
each part works.

## Broker registry and data sources

| Source | What it gives | Licence |
|---|---|---|
| [CPPA Data Broker Registry](https://cppa.ca.gov/data_broker_registry/) CSV | Name, contact email, consumer-rights URL, postal address, FCRA/GLBA/IIPA/CMIA/HIPAA flags, deletion request counts & median response days | public record |
| [BADBOOL](https://github.com/yaelwrites/Big-Ass-Data-Broker-Opt-Out-List) (Yael Grauer, Dec 2026 update) | People-search opt-out URLs, priority, phone/ID/paid flags, notes | see repo terms |
| [f-ck_data_brokers](https://github.com/gary23w/f-ck_data_brokers) (`more_brokers.json`) | EU/UK/international brokers with privacy email + coverage | MIT |

Details in [`unlist/data/seed/ATTRIBUTION.md`](../unlist/data/seed/ATTRIBUTION.md).
`scripts/build_seed.py` regenerates the seed files from source material;
`unlist refresh` re-downloads the live registry and updates contacts and
statistics in place (it does not delete brokers you already have cases for).

Region filtering uses each broker's `coverage` (`us`, `eu`, `uk`, `global`, or
country/state names). A broker appears for your regime when its coverage
includes your region family; US people-search and registry entries are tagged
`us`, so a UK user does not get 600 US email requests.

`unlist/data/seed/overrides.json` holds canonical opt-out URLs for
people-search sites whose old pages redirect (e.g. Clustal → nictusa.com, the
`privacy.*` hosts) and the brand→parent mappings taken from the CPPA registry
DBA fields. They are re-applied to the database on every start, so existing
installs get the fixes too. Brands of a parent company that already has a
removal email in your tracker are grouped under **Covered by a parent-company
email request** with a link to the parent's case.

## Legal regimes

| Regime | Law cited | Response deadline |
|---|---|---|
| California | CCPA/CPRA (Cal. Civ. Code § 1798.105, § 1798.120, § 1798.121) | 45 days (+45) |
| Other US states | Your state's consumer privacy law (delete, opt out, appeal) | 45 days (+45) |
| EU/EEA | GDPR Art. 17 erasure, Art. 21 objection, Art. 12(3) | 1 month (+2) |
| United Kingdom | UK GDPR + DPA 2018 | 1 month (+2) |
| Elsewhere | Generic deletion & opt-out request | 30 days |

## How delivery works (and stays safe)

- Queueing a broker with an email address creates a **case** (`queued`) and an
  **outbox** draft rendered from the template for your regime.
- A single background worker sends the oldest queued draft, waits
  `send_interval` seconds (default 4), and repeats. A draft is only marked
  sent after the SMTP server accepts it; the `Message-ID` is stored.
- On a real send the case gets `sent_at = today` and
  `due_at = today + regime deadline`. SMTP failures stay in the outbox as
  `failed` with the error and can be **retried**.
- While **Test mode** is on, nothing sends — drafts simply wait. With a **test
  recipient** set, mail goes there with a `[TEST → broker@…]` subject prefix,
  is logged as `test`, and the case does **not** advance.
- Cancelling a never-sent draft deletes the case, returning the broker to
  *not started*. Marking a case removed/rejected/skipped cancels pending
  drafts for it.
- Sending pauses instantly via **Pause sending** (also respected by the
  worker thread).

### Is it actually sending?

The app answers that question on every screen, not just in a log:

- **Dashboard → Sending status** card: mode (Live / Test / Paused / Auto-paused /
  Failing), **last successful send**, last attempt and its result, queue counts
  (queued · sent · failed), **sent today / daily limit**, and the **last
  error** with the address it happened on. It refreshes every 4 s while live.
- **Red banner** at the top whenever the latest attempt failed or sending was
  auto-paused. The **Outbox** page shows the same summary, per-message errors,
  and a **↻ Retry all failed (N)** button.
- **Daily send limit** (default **75** emails per UTC day, editable, 0 =
  unlimited): protects a personal Gmail account and pauses the queue
  automatically until the next day.
- **Auto-pause after N failures in a row** (default **5**): the worker stops
  instead of burning through hundreds of drafts when SMTP is misconfigured.
  Fix the cause, then **Resume** (clears the auto-pause) and **Retry all
  failed**.
- **Settings → Diagnose SMTP**: runs connect → EHLO → STARTTLS → AUTH and shows
  the server's exact reply. This is the fastest way to tell a wrong password
  from a blocked port. See the [deployment guide](deployment.md#gmail-says-application-specific-password-required-534-579)
  for the Gmail app-password fix.
- **Re-render on change**: saving your profile or a template re-renders every
  *queued* (unsent) draft — the toast tells you how many — so nothing waiting
  in the outbox still carries an old address or the wrong law. Sent messages
  are never rewritten.

## Reply handling

- **IMAP polling** fetches mail read-only (`BODY.PEEK`), tracks the last UID
  per mailbox, and ignores already-processed UIDs and duplicate `Message-ID`s.
  Matches are by `In-Reply-To`/`References` → broker address → subject.
- **Without IMAP**, paste a reply (or a forwarded confirmation) into the case
  drawer — same classifier, same status updates.
- **Classifier** is keyword heuristics, most-specific first: *removed* →
  *action needed* → *rejected/exemption* → *acknowledged* → *unknown*.
  - `removed` → case `removed` (terminal; later "verify" mail won't reopen it)
  - `action_needed` → case `action_needed`, follow-up reminder in 3 days
  - `rejected` / `acknowledged` / `unknown` → case `replied` for your review
  - Unmatched mail appears in **Inbox** with no case attached.
  - **Links in replies** are detected server-side (http/https only) and shown
    as clickable buttons labelled by what the link does (deletion request
    form, opt-out form, privacy policy, verification link, …). Links open in a
    new tab with `rel="noopener noreferrer"`.
- Treat the classification as a first pass; the reply text and a status
  selector are right there.

## Scan & privacy health

A **Scan** page in the sidebar (`#/scan`) checks whether searchable brokers
actually list your data — and gates request emails on the result.

Only brokers with a public people-search lookup can be scanned
(`SEARCH_TEMPLATES` in `unlist/verify.py`: Whitepages, Radaris, ThatsThem,
Nuwber, PeopleFinders, TruePeopleSearch, CyberBackgroundChecks,
SearchPeopleFree). The scan fetches the prepared search URL for your name
(Chrome TLS fingerprint via `curl_cffi`, plus the optional US proxy or
FlareSolverr/Byparr solver) and parses it into candidate matches:

| Result | Meaning |
|---|---|
| **Listed — found** | a result matched your name **plus** a strong identifier (street address, postal code or phone) |
| **Possible match — confirm** | results mention your name with only weak signals — **you are asked** whether each candidate is you |
| **Not listed** | the search page says “no results” for your name |
| **Blocked** | Cloudflare/WAF/geo block or HTTP error — not a finding |
| **Inconclusive** | the page neither shows nor denies a match |
| **Override** | you chose to send anyway |

### Pre-send gate — before any email goes out

When an email-capable searchable broker is queued — and again in the outbox
worker right before a request email is sent — `scans.pre_send_gate()` is
consulted (a scan runs first when none exists or the latest is older than
14 days):

- **found** / **override** → the request goes out normally;
- **possible** → the draft is **held** (`outbox.status = 'held'`) until you
  answer on the Scan page; confirming “that’s me” releases it automatically;
- **not listed** → the draft is held until you click **Send anyway** on the
  Scan page;
- **blocked / inconclusive** → cannot be verified, so the request proceeds as
  before (the scan is recorded, never treated as a finding).

Held items appear in the Outbox with the reason and a link to the Scan page.
API: `GET /api/scan`, `POST /api/scan/run {broker_ids?}`,
`POST /api/scan/match {broker_id, index, verdict: me|not_me}`,
`POST /api/scan/override {broker_id}`, `POST /api/scan/netcheck`.

### Verification network — what IP do the scans leave from?

The Scan page has a **Verification network** card: it says whether checks go
through the in-app solver, a configured proxy, or **direct from the container**,
and a **Test exit IP** button fetches `ipwho.is` through the exact same path as
scans/verification and reports the exit IP, country, city and ISP. Use it to
confirm a VPN is actually carrying the traffic. A US exit lifts geo-blocks; a
US datacenter VPN range can still be refused by Cloudflare on some sites —
rotate the VPN region/server, use a residential proxy, or fall back to the
manual Yes / Not me buttons from a browser on the VPN.

### Privacy health score

0–100, shown on the Scan page and as a chip on the dashboard (higher = less
exposed):

    score = 100 − 70 × (found + 0.75 × possible) / max(checked, 1)
    checked = found + possible + not_found

- 100 = nothing found; 30 = listed at every site we could check.
- Unconfirmed “possible” matches count ¾ until you answer them.
- Grades: ≥ 85 Good · 70–84 Fair · 50–69 Poor · < 50 High exposure.

## Verifying removals

A broker's "we removed your data" email is a claim, not proof. When a case
becomes `removed` — from a reply classified *removed* or when you mark it — a
verification record is created automatically:

| Broker type | What happens |
|---|---|
| People-search site with a known public search URL | a **check is scheduled** for `verify_delay_days` after the confirmation (default 7). When due, the worker fetches the prepared search URL and stores the outcome: **not found** (*absent*), **still listed** (reopens the case as *action needed*), or **blocked** when the site serves a Cloudflare/WAF challenge. |
| Any other broker | recorded as **confirmed in writing** — there is no public listing to re-check. |

Each case drawer shows a **Removal verification** section: current status,
method (automated / manual / broker confirmation), date, the prepared **Open
search page** link, and three buttons — **Check now**, **I checked — not
listed**, **Still listed**. This is best-effort, not proof: the page parsing is
heuristic, a block is never treated as a finding, and sites change their
markup. API: `POST /api/cases/<id>/verify` with
`{"mode": "auto" | "absent" | "still_listed"}`.

### Getting past the Cloudflare blocks

People-search opt-out **and search** pages are protected by Cloudflare / other
WAFs. What we found probing them (Dec 2026):

- Plain HTTP, a real Chrome TLS/HTTP2 fingerprint (`curl_cffi`) **and** a real
  Chromium browser from a non-US connection all got blocked on FastPeopleSearch,
  TruePeopleSearch, ThatsThem and Nuwber, and a JS challenge loop on
  Whitepages/Radaris — so the block is placed on the **network/region**, not on
  the user agent.
- **cloudflared is not a Cloudflare bypass.** It is Cloudflare's own tunnel
  daemon: it neither changes your country nor solves challenges.
- Headless-browser solvers (FlareSolverr / Byparr) can get through pure
  **JavaScript challenges** on some sites, but not through IP/geo blocks; they
  are slow, and defeating bot protection may breach a site's terms — use them
  only if you accept that.
- The reliable fix is a **US-based egress**: do the manual check in a browser
  on a US VPN/phone, or give the app a US proxy for its automated checks —
  best as a VPN sidecar sharing the container's network namespace
  (`network_mode: service:gluetun`) or via `verify_proxy`.

Settings → **Removal verification — network** (environment variables also
work):

| Setting | Env | What it does |
|---|---|---|
| `verify_proxy` | `UNLIST_VERIFY_PROXY` | HTTP/SOCKS proxy applied **only** to automated removal checks (never to mail), e.g. `socks5://user:pass@us-host:1080`. |
| `verify_solver_url` | `UNLIST_VERIFY_SOLVER` | FlareSolverr / Byparr base URL (`http://flaresolverr:8191`). |

The Docker image bundles `curl_cffi` (the `net` extra in `pyproject.toml`), so
automated checks present a Chrome TLS/HTTP2 fingerprint by default and fall
back to plain `urllib` if the package is missing.

## AI help (Ollama Cloud)

An optional in-app assistant on its own **AI help** page (`#/ai`), backed by
[Ollama Cloud](https://ollama.com)'s hosted API and your API key. It can **act
on items that need attention** through a small tool set — the same moves you
would make by hand in the UI:

- read the tracker (`overview`, `list_attention`, `get_case`, `list_cases`);
- **set a case status with a note** — auto-acknowledgement → back to *sent*;
  “no data held” / not a data broker → *removed*; refusal → *rejected*;
  bounced/blocked mailbox → *skipped*; “use our web form” → keep
  *action_needed* and note the form URL;
- add notes, **queue follow-ups** for overdue email cases (they still go through
  the outbox — test mode, daily limit and auto-pause apply), mark a manual
  follow-up as sent, or a web-form opt-out as submitted (only when you confirm
  you did it — enforced in code, not just the prompt).

![AI help](ai-help.png)

**What it cannot do:** browse websites, fill external opt-out forms, click
email verification links or read your mailbox; it also cannot send arbitrary
email (`queue_followup` is the only outgoing action and uses the normal
outbox). The system prompt encodes the triage policy, requires a quoted note
with every status change, and forbids inventing facts, links or legal advice.
A model that keeps working through long batches gets up to 30 tool steps; an
identical tool call repeated in the same turn is refused. Every tool call is
written to the Activity log (`ai` events), and the chat history lives in the
local database (`ai_messages`) until you clear it.

### Setup

1. Create an API key at **ollama.com → API keys**.
2. **Settings → AI help — Ollama Cloud**: paste the key, **Save settings**, click
   **Load models** (lists what your key can call), pick a model, **Save**.
3. Open **AI help** in the sidebar. Choose *Whole tracker* or a single case,
   then use a quick action or type your own instruction.

Or configure it with environment variables: `OLLAMA_API_KEY`, `OLLAMA_MODEL`,
and `OLLAMA_BASE_URL` for a compatible endpoint. Values saved in the app win.

**Privacy:** your message, the recent chat turns and the tracker data the
assistant reads (case counts, broker replies, case details, a profile summary
without email addresses or secrets) are sent to Ollama Cloud to generate the
answer. Your SMTP/IMAP passwords and the API key are never put in a prompt.

## What unlist deliberately does *not* do

- **No browser automation / no captcha solving.** unlist links you to the page
  and tracks it; you click through.
- **It does not guarantee removal.** Brokers can ignore requests, claim
  exemptions (FCRA, GLBA, HIPAA), or ask for ID. Escalating to a regulator is
  still manual.
- **It is not legal advice.** The letters are templates citing the statutes.
- **No multi-user accounts, no hosted sync.** One person, one copy.

## Alternatives worth knowing

- **Free and official (California residents):** the CPPA
  [DROP portal](https://consumer.drop.privacy.ca.gov) sends one deletion and
  opt-out request to 500+ registered brokers. If you live in California, do
  that first; unlist is for the people-search forms, non-registry brokers,
  follow-ups and tracking that DROP doesn't cover.
- **Also free, open source:** [Doaky/optout](https://github.com/Doaky/optout),
  [gary23w/f-ck_data_brokers](https://github.com/gary23w/f-ck_data_brokers),
  [digisamroc/eraser](https://github.com/digisamroc/eraser).
- **Commercial:** Incogni, DeleteMe, Optery, Kanary.

## Project layout

```
unlist/
  unlist/
    __main__.py       CLI: serve, refresh, import-seed, stats
    web.py            Flask app factory + JSON API
    db.py             SQLite schema, settings/events helpers
    brokers.py        seed import, CPPA CSV parser/refresh, search
    cases.py          queueing, statuses, deadlines, follow-ups, dashboard
    letters.py        request/follow-up templates + Jinja rendering
    mailer.py         SMTP delivery, outbox worker thread
    ai.py             AI help: Ollama Cloud client, tools, triage prompt, agent loop
    verify.py         removal verification: search URLs, page checks, manual recording
    scans.py          data-presence scan, pre-send gate, privacy-health score
    inbox.py          IMAP polling, reply matching + classification
    statutes.py       legal regimes, deadlines, coverage matching
    templates/        index.html (SPA shell), letter.html (print letter)
    static/           app.js, style.css
    data/seed/        bundled registry + ATTRIBUTION.md
  scripts/build_seed.py
  docs/                       this file, deployment.md, screenshots
  docker/entrypoint.sh        PUID/PGID chown, then drops privileges
  deploy/                     TrueNAS / Dockge compose templates, systemd unit
  .github/workflows/          tests + lint → multi-arch image → GHCR
  tests/              pytest suite
  Dockerfile, docker-compose.yml, .dockerignore, Makefile, pyproject.toml
```
