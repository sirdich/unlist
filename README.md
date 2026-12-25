# unlist

**A self-hosted Incogni.** A small web app that runs on your own machine and
chases data brokers to delete your personal information — it keeps the broker
registry, drafts the legal removal requests, sends them from your mailbox,
tracks every deadline, reads the replies, and tells you what needs you.

Incogni, DeleteMe and Optery charge $100+/year to do this. unlist is free,
open source, single-user, and keeps your profile and mailbox credentials in a
local SQLite file — nothing is sent anywhere except the emails you explicitly
queue to brokers.

![unlist dashboard](docs/dashboard.png)

---

## What it does

- **Broker registry, bundled** — ~800 data brokers and people-search sites:
  - 600+ from the official **California Privacy Protection Agency** registry
    export (contact email, consumer-rights page, exemption flags, and how many
    deletion requests each broker received and complied with), including 35
    brokers that share one inbox collapsed into a single request;
  - 35 US people-search / background-check sites with curated, verified
    opt-out links from **BADBOOL**;
  - ~200 EU/UK/international brokers with privacy emails and coverage regions.
  - One click pulls the latest CPPA registry CSV and updates contacts + stats.
- **Profile → legal request** — fills your name, aliases, DOB, emails, phones
  and address into a ready-to-send request that cites the right law for where
  you live:
  | Regime | Law cited | Response deadline |
  |---|---|---|
  | California | CCPA/CPRA (Cal. Civ. Code § 1798.105, § 1798.120, § 1798.121) | 45 days (+45) |
  | Other US states | Your state's consumer privacy law (delete, opt out, appeal) | 45 days (+45) |
  | EU/EEA | GDPR Art. 17 erasure, Art. 21 objection, Art. 12(3) | 1 month (+2) |
  | United Kingdom | UK GDPR + DPA 2018 | 1 month (+2) |
  | Elsewhere | Generic deletion & opt-out request | 30 days |
- **Email queue with a brake** — requests sit in an outbox; a background
  worker sends one email at a time with a configurable delay. **Test mode is
  on by default** (nothing sends), and an optional *test recipient* redirects
  every email to you without advancing any case.
- **Manual to-do for form-only sites** — people-search sites that only accept
  a web form go to a to-do list: open the opt-out page, copy your details,
  mark submitted, and the 45-day clock starts. Many of those pages sit behind
  Cloudflare/AWS WAF bot checks, so the list carries a “Blocked at the site?”
  hint (normal browser window, no VPN/ad-blockers, cookies on, or use the
  printable letter). Brands of a parent company that already has a removal
  email in your tracker (e.g. Mississippi Tornado Alley’s five people-search
  sites, InfoPay’s InfoTracer, ZoomInfo) are moved to a separate **Covered by
  a parent-company email request** group with a link to the parent’s case —
  you can skip their blocked forms entirely.
- **Curated opt-out corrections** — `unlist/data/seed/overrides.json` holds
  canonical opt-out URLs for people-search sites whose old pages redirect
  (e.g. Clustal → nictusa.com, the `privacy.*` hosts) and the brand→parent
  mappings taken from the CPPA registry DBA fields. They are re-applied to the
  database on every start, so existing installs get the fixes too.
- **Sending you can see** — a Sending status card (last success, last attempt,
  sent today / daily limit, last error), a red banner when sends fail,
  auto-pause after 5 consecutive failures, a daily send cap, retry-all-failed,
  and a one-click SMTP diagnosis that shows the mail server's exact reply.
- **AI help (Ollama Cloud)** — optional assistant that doesn't just chat: it
  reads the tracker and **acts on items that need attention** through tools —
  triage replies, set case statuses with quoted notes, add notes, queue
  follow-ups, and record manual submissions you confirm. No web browsing and
  no direct email; every action is logged and reversible in the UI.
- **Deadline tracking** — every sent request gets a legal deadline; overdue
  cases and replies that need action surface on the dashboard.
- **Scan & privacy health** — a **Scan** page checks which searchable
  people-search sites actually list your data, asks you to confirm ambiguous
  name matches, gates request emails on the result (held until confirmed when
  a match is possible, held when nothing is found unless you choose *Send
  anyway*), and turns the findings into a 0–100 privacy-health score shown on
  the dashboard.
- **Removal verification** — when a broker confirms removal (a reply
  classified *removed*, or you mark it), unlist schedules a re-check of the
  broker's public search for your name (default 7 days, configurable). The
  worker runs due checks and records *not found* / *still listed*; a
  "still listed" result reopens the case as *action needed* with the search
  URL. People-search sites usually block automated checks (Cloudflare), so
  the case drawer also gives you the prepared search link plus one-click
  **I checked — not listed** / **Still listed** buttons. Brokers with no
  public listing are recorded as *confirmed in writing*.
- **Replies** — optional IMAP polling (or paste a reply into a case) matches
  replies to cases by `In-Reply-To` header, broker address, or subject, and
  classifies them: *removed*, *needs your action* (verification/ID), *refused /
  exemption*, *acknowledged*, *unclear*. A confirmed "removed" sets the case
  done; "verify" flips it to action-needed; everything else is shown for you
  to decide.
- **Follow-ups** — one click drafts a follow-up citing the missed deadline
  (emailed for email brokers, copyable text for form brokers).
- **Editable templates** — every request and the follow-up are Jinja
  templates you can edit in the UI, preview against a real broker, and reset.
- **Printable letter** — a print-formatted letter per case with the broker's
  postal address from the registry.

## What it deliberately does *not* do

- **No browser automation / no captcha solving.** Most people-search sites put
  their opt-out behind a profile search, a captcha, or email/SMS confirmation.
  unlist links you to the page and tracks it; you click through. That keeps it
  reliable and boring, and avoids pretending to be you on third-party sites.
- **It does not guarantee removal.** Brokers can ignore requests, claim
  exemptions (FCRA, GLBA, HIPAA), or ask for ID. unlist shows the exemption a
  broker claims and the deadline; escalating to a regulator is still manual.
- **It is not legal advice.** The letters are templates citing the statutes;
  check them if your situation is unusual.
- **No multi-user accounts, no hosted sync.** One person, one copy.

---

## Quick start

Requires Python 3.11+ and [uv](https://astral.sh/uv) (or plain pip).

```bash
cd ~/projects/unlist
uv venv && uv pip install -e .
.venv/bin/unlist serve            # http://127.0.0.1:8787
# or: .venv/bin/python -m unlist serve --port 8787
```

Open <http://127.0.0.1:8787>. Data lives in `~/.local/share/unlist/unlist.db`
(mode 600), or wherever `UNLIST_DATA_DIR` / `UNLIST_DB` point.

Then:

1. **Profile** — name, aliases, email(s), phone, address, country/state. The
   legal regime is auto-detected from location (override it if needed).
2. **Settings → SMTP** — your sender mailbox. Gmail needs an *App Password*
   (2FA → Security → App passwords); Fastmail, Proton Bridge, Mailcow and any
   SMTP server work the same. Use STARTTLS/587 or SSL/465. Click
   **Send test email** — it goes to the *test recipient* if set, else to your
   own sender address.
3. **Turn it on safely** — leave *Test mode* on, set *Test recipient* to your
   own address, turn *Test mode* off: the sender will now email one broker at
   a time, redirected to you, and cases won't advance. Check a few in your
   inbox, then clear the test recipient.
4. **Brokers** — filter (e.g. *My region*, *Email-ready*, *Not started*), tick
   some or **Select all N matching**, then **Queue**. Email-ready brokers get
   a drafted request in the outbox; form-only sites land in the manual to-do.
5. **Outbox** — watch pending/failed drafts, pause sending, cancel drafts.
6. **Inbox** (optional) — add IMAP credentials in Settings and click
   **Check inbox now**; or paste a reply into a case's drawer.
7. **Cases** — deadlines, replies, follow-ups, notes, printable letters.

### Docker (any Docker host)

```bash
docker compose up -d --build        # http://127.0.0.1:8787, data in the unlist-data volume
# or without compose:
docker build -t unlist:0.1.9 .
docker run -d --name unlist -p 127.0.0.1:8787:8787 -v unlist-data:/data unlist:0.1.9
```

- The container starts as root only long enough to `chown /data` to **PUID:PGID**
  (default `1000:1000`) and then drops privileges with `setpriv`; your profile
  and mailbox credentials live in `unlist.db` inside that volume (mode 600).
  If you start the container with a non-root `user:`, the entrypoint skips the
  chown and expects `/data` to be writable already.
- Environment: `TZ` (IANA name), `PUID`, `PGID`, `UNLIST_PORT`,
  `UNLIST_DISABLE_WORKER=1`; optional AI help: `OLLAMA_API_KEY`, `OLLAMA_MODEL`,
  `OLLAMA_BASE_URL`. The published port stays on loopback by default — the UI
  has no login.
- `HEALTHCHECK` polls `/healthz` every 30 s; `docker logs unlist` shows startup
  and errors. `STOPSIGNAL SIGTERM` gives the sender thread a clean stop.
- Image builds are multi-arch friendly (pure Python): `docker buildx build
  --platform linux/amd64,linux/arm64 -t … --push .`, or `make push
  REGISTRY_IMAGE=ghcr.io/<you>/unlist`; `make build` / `make run` for local use.

### TrueNAS SCALE (24.10 “Electric Eel” or newer)

TrueNAS 24.10+ runs apps as Docker containers, so unlist installs as a
**custom app from YAML** (option A) or as a **Dockge stack** (option B) if you
already run Dockge on the NAS. (24.04 “Dragonfish” and older run Kubernetes
apps — this compose file does not apply there.)

**1. Create a dataset for the database.** For example pool `tank`, dataset
`apps/unlist` → mount path `/mnt/tank/apps/unlist`. An “Apps”-type dataset is
owned by the built-in `apps` account (UID/GID **568**). The container’s
entrypoint chowns `/data` to `PUID:PGID` on every start (568:568 in the
template), so you don’t need to touch ACLs. Alternative: `chown -R 568:568` the
dataset yourself and add `user: "568:568"` to the YAML so the container never
starts as root.

**2. Get the image somewhere TrueNAS can pull it** — custom apps cannot `build:`:

| Route | How |
|---|---|
| **Registry (recommended)** | From any machine with Docker: `docker buildx build --platform linux/amd64,linux/arm64 -t ghcr.io/sirdich/unlist:0.1.9 --push .` (or `make push`). Or push the repo to GitHub and tag `v0.1.9` — the included workflow `.github/workflows/docker-publish.yml` runs the tests and publishes a multi-arch image to `ghcr.io/<owner>/unlist` (this repo: `ghcr.io/sirdich/unlist`). Make the GHCR package public, or add registry credentials in TrueNAS under **Apps → Settings → Registries** for a private one. |
| **Build on the NAS over SSH** | Copy/clone the repo onto the NAS and run `sudo docker build -t unlist:0.1.9 .` (the Docker CLI is present on 24.10+ once Apps are enabled). Then use `image: unlist:0.1.9` in the YAML. |
| **Load a tarball** | `docker save unlist:0.1.9 \| gzip > unlist-0.1.9.tar.gz`, `scp` it to the NAS, `sudo docker load -i unlist-0.1.9.tar.gz`, then use `image: unlist:0.1.9`. |

Only `linux/amd64` matters for x86-64 NAS boxes; include `linux/arm64` if you
also run it on ARM.

**3. Install the app — option A: TrueNAS Apps “Install via YAML”.**
**Apps → Discover → ⋮ → Install via YAML**, Application Name `unlist`, and
paste [`deploy/truenas-compose.yaml`](deploy/truenas-compose.yaml) after setting
your image, dataset path, timezone and PUID/PGID:

```yaml
services:
  unlist:
    image: ghcr.io/sirdich/unlist:0.1.9
    restart: unless-stopped
    ports:
      - "8787:8787"
    volumes:
      - /mnt/tank/apps/unlist:/data
    environment:
      - UNLIST_DATA_DIR=/data
      - TZ=America/Los_Angeles
      - PUID=568
      - PGID=568
```

**Option B — Dockge.** If you already run [Dockge](https://github.com/louislam/dockge)
on TrueNAS (stack directory on a dataset, Docker socket mounted), unlist is a
normal Dockge stack:

1. Create the data dataset from step 1, e.g. `/mnt/tank/apps/unlist`.
2. In Dockge click **+** (New Stack), name it `unlist`.
3. Paste [`deploy/dockge-compose.yaml`](deploy/dockge-compose.yaml) into the
   Compose editor. Optionally copy [`deploy/dockge.env.example`](deploy/dockge.env.example)
   into the stack’s `.env` (Dockge’s env editor) and adjust — every variable
   has a default, so an empty `.env` works too:

   | Variable | Default | Meaning |
   |---|---|---|
   | `UNLIST_DATA_PATH` | `/mnt/tank/apps/unlist` | TrueNAS host dataset mounted at `/data` — resolved by the Docker daemon, so use a `/mnt/...` host path, not a path inside the Dockge container |
   | `TZ` | `UTC` | IANA timezone for displayed dates |
   | `PUID` / `PGID` | `568` / `568` | owner of `/data` (568 = TrueNAS `apps` user); the entrypoint chowns the dataset, then drops to this uid |
   | `UNLIST_PORT` | `8787` | published port (the container port stays 8787) |
   | `UNLIST_BIND_IP` | `0.0.0.0` | `127.0.0.1` or a LAN IP narrows exposure |
   | `UNLIST_TAG` | `latest` | image tag — `latest` tracks every tested build from `main`; pin a release with `0.1.9` (or `0.1` / `main`) |
   | `OLLAMA_API_KEY` | empty | optional — Ollama Cloud API key for AI help; leave empty to set it in Settings → AI help |
   | `OLLAMA_MODEL` | empty | optional — model for AI help (e.g. `gpt-oss:120b`); empty = default or the value saved in Settings |

   The stack also sets `pull_policy: always` and defaults to `latest`, so
   Dockge’s **Deploy** pulls the newest image first — there is no separate
   *Pull* step. A plain **Restart** does not re-pull. Remove the `pull_policy`
   line if you build/pre-pull the image yourself (see below).

4. **Deploy.** The stack runs `ghcr.io/sirdich/unlist:${UNLIST_TAG:-latest}`
   with `pull_policy: always`: every **Deploy** in Dockge checks the registry
   and pulls the newest image for that tag (`latest` is rebuilt on every push
   to `main`, only when the CI tests pass; **Restart** doesn’t pull).
   The GHCR package is **public** for this repo; if you made your own fork
   private, pick one of the image-access routes below. Note
   that making the *repository* public does not change the package —
   visibility is a package-level setting. A `401 UNAUTHORIZED — authentication
   required` from `https://ghcr.io/token?service=ghcr.io&scope=repository:sirdich/unlist:pull`,
   or `unauthorized` in Dockge, means the package is still private.

   - **Make the package public (simplest):** while logged in as `sirdich`, open
     **Your packages** (`https://github.com/sirdich?tab=packages`) → `unlist`
     → **Package settings** → **Danger Zone → Change visibility → Public**
     (direct link while logged in:
     `https://github.com/users/sirdich/packages/container/package/unlist/settings`).
     Dockge then pulls without credentials. Verify from any machine:

     ```bash
     curl -s -o /dev/null -w "%{http_code}\n" \
       "https://ghcr.io/token?service=ghcr.io&scope=repository:sirdich/unlist:pull"
     # 200 = public, 401 = still private
     ```
   - **Pull once with a token; Dockge then uses the local image:** create a
     GitHub PAT with `read:packages` and, on the NAS over SSH, run
     `echo <TOKEN> | sudo docker login ghcr.io -u sirdich --password-stdin && sudo docker pull ghcr.io/sirdich/unlist:latest`,
     and delete `pull_policy: always` from the Compose file so Deploy uses the
     local image instead of trying to pull again.
   - **Build on the NAS with the same tag:** in a checkout of this repo run
     `sudo docker build -t ghcr.io/sirdich/unlist:latest .` (then remove
     `pull_policy: always`) — no registry needed.

   The stack definition (already in `deploy/dockge-compose.yaml`):

   ```yaml
   services:
     unlist:
       image: ghcr.io/sirdich/unlist:${UNLIST_TAG:-latest}
       container_name: unlist
       restart: unless-stopped
       pull_policy: always        # every Deploy pulls the tag above
       ports:
         - "${UNLIST_BIND_IP:-0.0.0.0}:${UNLIST_PORT:-8787}:8787"
       volumes:
         - "${UNLIST_DATA_PATH:-/mnt/tank/apps/unlist}:/data"
       environment:
         - UNLIST_DATA_DIR=/data
         - TZ=${TZ:-UTC}
         - PUID=${PUID:-568}
         - PGID=${PGID:-568}
   ```

**4. Open `http://<truenas-ip>:8787`** from your LAN and finish setup: Profile →
Settings → SMTP + **Diagnose SMTP** → test recipient → turn test mode off.

**Security:** the UI has no authentication and stores your profile plus your
mailbox app password. Keep the port on your LAN (no port-forward), or put an
authenticating reverse proxy in front (Caddy/nginx basic auth, Authelia, or a
TrueNAS app such as Nginx Proxy Manager). For remote access prefer
Tailscale/WireGuard over exposing 8787.

**Updating:** pull/build the new tag, then edit the app YAML in TrueNAS
(Apps → Installed → unlist) and redeploy; `/data` is untouched. With Dockge
the stack tracks `latest` with `pull_policy: always`, so **Deploy** pulls the
newest image; to pin a release set `UNLIST_TAG=0.1.9` in the stack’s `.env`
and **Deploy**. **Restart** alone never pulls.

**Backups:** `/mnt/tank/apps/unlist/unlist.db` is the whole app state — add the
dataset to a TrueNAS Periodic Snapshot Task, or copy the file while stopped
(`sqlite3 unlist.db ".backup bk.db"` also works while running).

**Troubleshooting on TrueNAS**

| Symptom | Cause / fix |
|---|---|
| `unable to open database file` | `/data` is not writable: the chown to PUID failed. Make the dataset an Apps/Generic dataset owned by 568:568, or set PUID/PGID to its owner; if you added `user:`, pre-chown the dataset instead. |
| App stuck deploying / image pull error | Image not reachable: private GHCR package (add registry credentials), wrong tag, or a locally built image with a different tag (`sudo docker images` shows what is present). |
| Port already in use | Change the host side: `- "8087:8787"`. |
| App reported unhealthy | `sudo docker logs <container>` — the healthcheck hits `/healthz` in the container; common causes are a DB path/permission problem. |
| Sending does nothing | Expected until SMTP is configured in the app: the dashboard banner and **Sending status** card say why (test mode, paused, auto-paused after failures, daily limit). |
| Dockge: `pull access denied` / `unauthorized` for `ghcr.io/sirdich/unlist` | The GHCR package is private. Make it public in Package settings, or `docker login ghcr.io` + `docker pull` on the NAS so the image is local, or build locally with the same tag. |
| Dockge: cannot write `unlist.db` / permission denied | Dataset owner doesn’t match `PUID`/`PGID`. Set them in the stack `.env` (568 = `apps` user) or `chown -R 568:568 /mnt/tank/apps/unlist` over SSH. |
| Dockge: stack uses the wrong path | Volumes in the compose are TrueNAS host paths (`/mnt/...`), not paths inside the Dockge container. |

### systemd (user unit)

```bash
cp deploy/unlist.service ~/.config/systemd/user/unlist.service
# edit WorkingDirectory/ExecStart if you didn't clone to ~/projects/unlist
systemctl --user daemon-reload && systemctl --user enable --now unlist
```

### CLI

```bash
unlist serve [--host 127.0.0.1] [--port 8787]   # web UI + sender (default command)
unlist refresh           # download the latest CPPA registry and merge it
unlist import-seed       # re-import bundled seed (idempotent)
unlist stats             # print case counts
```

Environment variables: `UNLIST_DATA_DIR`, `UNLIST_DB`, `UNLIST_HOST`,
`UNLIST_PORT`, `UNLIST_DISABLE_WORKER=1` (UI only, no sender thread).

---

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

## Is it actually sending?

The app answers that question on every screen, not just in a log:

- **Dashboard → Sending status** card: mode (Live / Test / Paused / Auto-paused /
  Failing), **last successful send**, last attempt and its result, queue counts
  (queued · sent · failed), **sent today / daily limit**, and the **last
  error** with the address it happened on. It refreshes every 4 s while live.
- **Red banner** at the top whenever the latest attempt failed ("Emails are NOT
  sending: the last N attempts failed … <server error>") or sending was
  auto-paused. The **Outbox** page shows the same summary, per-message errors,
  and a **↻ Retry all failed (N)** button.
- **Daily send limit** (default **75** emails per UTC day, editable, 0 =
  unlimited): protects a personal Gmail account (free accounts allow roughly
  500 recipients/day) and pauses the queue automatically until the next day.
- **Auto-pause after N failures in a row** (default **5**): the worker stops
  instead of burning through hundreds of drafts when SMTP is misconfigured.
  Fix the cause, then **Resume** (clears the auto-pause) and **Retry all
  failed**.
- **Settings → Diagnose SMTP**: runs connect → EHLO → STARTTLS → AUTH and shows
  the server's exact reply. This is the fastest way to tell a wrong password
  from a blocked port.
- **Re-render on change**: saving your profile or a template re-renders every
  *queued* (unsent) draft — the toast tells you how many — so nothing waiting
  in the outbox still carries an old address or the wrong law. Sent messages
  are never rewritten.

![SMTP diagnosis](docs/smtp-diagnosis.png)

### Troubleshooting: Gmail says "Application-specific password required" (534 5.7.9)

Gmail rejects your normal account password for SMTP, and `smtplib` surfaces
that as a bare *"Connection unexpectedly closed"*. unlist now turns it into an
actionable error and the **Diagnose SMTP** button shows the server's reply:

```
✗ FAILED  Login — AUTH PLAIN → 534: 5.7.9 Application-specific password required.
```

Fix:

1. Google Account → **Security** → turn on **2-Step Verification** (required
   for app passwords).
2. Google Account → **Security** → **2-Step Verification** → **App passwords**
   → create one (16 letters, shown as four groups).
3. Paste it into **Settings → SMTP → Password / app password**, **Save
   settings**, then click **Diagnose SMTP** — it should end with
   `✓ ok Login — AUTH PLAIN accepted`.
4. Back on the Outbox: **↻ Retry all failed (N)**, then **Resume sending**.
5. Send one real email first (*Settings → test recipient* = your own address)
   before unleashing the whole queue.

Other common causes: `SSL/TLS` chosen on port 587 (should be STARTTLS) or
`STARTTLS` on port 465 (should be SSL/TLS); provider requires an app password
even without Gmail; egress port 587 blocked on the network (then try 465).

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
  - **Links in replies** are detected server-side (http/https only, trailing
    punctuation/brackets stripped, deduplicated) and shown as clickable
    buttons right next to **Open case** in the Inbox (and under the reply in
    the case drawer). Each button is **labelled by what the link does** —
    e.g. *Deletion request form*, *Opt-out / removal form*, *Privacy
    policy*, *Verification / confirmation link*, *Privacy request form
    (OneTrust)*, *California DROP portal (official)*, *Facebook page*,
    *Help / FAQ* — with the full URL in the tooltip; unrecognised links fall
    back to `host/path`. Links open in a new tab with
    `rel="noopener noreferrer"`; no other URL scheme is ever turned into a
    link.
- Treat the classification as a first pass; the reply text and a status
  selector are right there.

## Scan & privacy health

A **Scan** page in the sidebar (`#/scan`) checks whether searchable brokers
actually list your data — and gates request emails on the result.

### What it checks

Only brokers with a public people-search lookup can be scanned (`SEARCH_TEMPLATES`
in `unlist/verify.py`: Whitepages, Radaris, ThatsThem, Nuwber, PeopleFinders,
TruePeopleSearch, CyberBackgroundChecks, SearchPeopleFree — 8 in the bundled
registry). The scan fetches the prepared search URL for your name (same fetch
path as removal verification: Chrome TLS fingerprint via `curl_cffi`, plus the
optional US proxy or FlareSolverr/Byparr solver) and parses it into candidate
matches:

| Result | Meaning |
|---|---|
| **Listed — found** | a result matched your name **plus** a strong identifier (street address, postal code or phone) |
| **Possible match — confirm** | results mention your name with only weak signals (city / state / age) — **you are asked** whether each candidate is you |
| **Not listed** | the search page says “no results” for your name |
| **Blocked** | Cloudflare/WAF/geo block or HTTP error — not a finding (a 404 also says the search URL pattern may be out of date) |
| **Inconclusive** | the page neither shows nor denies a match |
| **Override** | you chose to send anyway |

Each candidate shows a text snippet and the identifiers that matched, with
**Yes, that’s me** / **Not me** buttons. Confirming one marks the broker
*found*; dismissing all marks it *not listed*. The registry’s other ~800
brokers have no public search to check (marketing data brokers, credit
bureaus, platforms).

### Pre-send gate — before any email goes out

When an email-capable searchable broker is queued — and again in the outbox
worker right before a request email is sent — `scans.pre_send_gate()` is
consulted (a scan runs first when none exists or the latest is older than
14 days):

- **found** / **override** → the request goes out normally;
- **possible** → the draft is **held** (`outbox.status = 'held'`) until you
  answer on the Scan page; confirming “that’s me” releases it automatically;
- **not listed** → the draft is held until you click **Send anyway** on the
  Scan page (marks an override, releases the held draft, and queues the
  broker if it had no case yet);
- **blocked / inconclusive** → cannot be verified, so the request proceeds as
  before (the scan is recorded, never treated as a finding).

Held items appear in the Outbox with the reason and a link to the Scan page;
emails that were queued before this feature are gated the same way when the
worker reaches them. API: `GET /api/scan`, `POST /api/scan/run {broker_ids?}`,
`POST /api/scan/match {broker_id, index, verdict: me|not_me}`,
`POST /api/scan/override {broker_id}`, `POST /api/scan/netcheck`.

### Verification network — what IP do the scans leave from?

The Scan page has a **Verification network** card: it says whether checks go
through the in-app solver, a configured proxy, or **direct from the container**,
and a **Test exit IP** button (`POST /api/scan/netcheck`) fetches
`ipwho.is` through the exact same path as scans/verification and reports the
exit IP, country, city and ISP. Use it to confirm a VPN is actually carrying
the traffic:

- running unlist in a VPN sidecar's network namespace (e.g. the Dockge
  `unlist` + `gluetun` stack with `network_mode: service:gluetun`) shows
  *via direct* but the **VPN's** IP and country — that is expected and fine;
- **US exit ✓** → geo-blocks are lifted for the sites that only block by region;
- **not a US IP** → people-search sites will keep answering *Blocked*;
- a US **datacenter VPN** range (PIA, NordVPN…) can still be refused by
  Cloudflare on some sites (observed Dec 2026: ThatsThem became scannable
  through a US PIA exit while Whitepages, Radaris, TruePeopleSearch, Nuwber and
  PeopleFinders still returned 403). Rotate the VPN region/server, use a
  residential proxy, or fall back to the manual Yes / Not me buttons from a
  browser on the VPN.

### Privacy health score

0–100, shown on the Scan page and as a chip on the dashboard (higher = less
exposed):

    score = 100 − 70 × (found + 0.75 × possible) / max(checked, 1)
    checked = found + possible + not_found

- 100 = nothing found; 30 = listed at every site we could check.
- Unconfirmed “possible” matches count ¾ until you answer them.
- Blocked, inconclusive, override and unscanned sites count neither way —
  the coverage line (“N of M searchable sites checked”) tells you how
  complete the picture is; with nothing checked the score shows `—`.
- Grades: ≥ 85 Good · 70–84 Fair · 50–69 Poor · < 50 High exposure.

## Verifying removals

A broker's "we removed your data" email is a claim, not proof. When a case
becomes `removed` — from a reply classified *removed* or when you mark it — a
verification record is created automatically:

| Broker type | What happens |
|---|---|
| People-search site with a known public search URL (`SEARCH_TEMPLATES` in `unlist/verify.py`: FastPeopleSearch, TruePeopleSearch, ThatsThem, CyberBackgroundChecks, USPhonebook, Nuwber, Whitepages, Radaris, SearchPeopleFree, PeopleFinders, USSearch) | a **check is scheduled** for `verify_delay_days` after the confirmation (default 7; Settings → Sending mode). When it is due the background worker fetches the prepared search URL (`/results?name=…&citystatezip=…` etc.), looks for your name and stores the outcome: **not found** (*absent*), **still listed** (reopens the case as *action needed* with a note + the URL), or **blocked** when the site serves a Cloudflare/WAF challenge (common — most people-search sites answer 403 to non-browser requests). |
| Any other broker (marketing data brokers, credit, platforms) | recorded as **confirmed in writing** — there is no public listing to re-check. |

Each case drawer (status *Removed*, or any case with a check) shows a
**Removal verification** section: current status, method (automated / manual /
broker confirmation), date, the prepared **Open search page** link, and three
buttons — **Check now** (run the automated attempt immediately), **I checked —
not listed**, **Still listed**. Manual results are recorded with method
*manual*; "still listed" always reopens the case and puts it in *Needs
attention*.

This is best-effort, not proof: the page parsing is heuristic (name
occurrence + "no results" wording), a block is never treated as a finding, and
sites change their markup. A search page that says "no results" is good
evidence; anything unclear is recorded as *inconclusive* and left to you.
The dashboard's **Confirmed removed** card summarises: verified not listed /
checks pending / still listed / checks blocked. API: `POST
/api/cases/<id>/verify` with `{"mode": "auto" | "absent" | "still_listed"}`;
`GET /api/cases/<id>` includes `verification`.

### Getting past the Cloudflare blocks

People-search opt-out **and search** pages are protected by Cloudflare / other
WAFs. What we found probing them (Dec 2026):

- Plain HTTP, a real Chrome TLS/HTTP2 fingerprint (`curl_cffi`) **and** a real
  Chromium browser from a non-US connection all got **“Sorry, you have been
  blocked — You are unable to access fastpeoplesearch.com”** (Cloudflare WAF
  IP/geo rule) on FastPeopleSearch, TruePeopleSearch, ThatsThem and Nuwber,
  and a JS challenge loop on Whitepages/Radaris — so the block is placed on
  the **network/region**, not on the user agent.
- **cloudflared is not a Cloudflare bypass.** It is Cloudflare's own tunnel
  daemon (expose a local service, or WARP egress): it neither changes your
  country nor solves challenges, so it cannot help here.
- Headless-browser solvers (FlareSolverr / Byparr, undetected-chromedriver)
  can get through pure **JavaScript challenges** (“Just a moment…”) on some
  sites, but not through IP/geo blocks; they are slow (30–60 s per page), and
  defeating bot protection may breach a site's terms — use them only if you
  accept that.
- The reliable fix is a **US-based egress**: do the manual check in a browser
  on a US VPN/phone, or give the app a US proxy for its automated checks —
  best as a VPN sidecar sharing the container's network namespace
  (`network_mode: service:gluetun`) or via `verify_proxy`. Datacenter VPN IPs
  are themselves often flagged by Cloudflare on the biggest people-search
  sites, so a VPN gets some sites working rather than all of them; confirm
  which by pressing **Test exit IP** on the Scan page.

Settings → **Removal verification — network** (environment variables also
work):

| Setting | Env | What it does |
|---|---|---|
| `verify_proxy` | `UNLIST_VERIFY_PROXY` | HTTP/SOCKS proxy applied **only** to automated removal checks (never to mail), e.g. `socks5://user:pass@us-host:1080`. Lets a scheduled check run from a US IP. |
| `verify_solver_url` | `UNLIST_VERIFY_SOLVER` | FlareSolverr / Byparr base URL (`http://flaresolverr:8191`). When set, checks go through it instead of the built-in fetch. |

The Docker image bundles `curl_cffi` (the `net` extra in `pyproject.toml`), so
automated checks present a Chrome TLS/HTTP2 fingerprint by default and fall
back to plain `urllib` if the package is missing. None of this is required for
the manual “I checked — not listed / Still listed” buttons, which always work.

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
  you did it).

![AI help](docs/ai-help.png)

**What it cannot do:** browse websites, fill external opt-out forms, click
email verification links or read your mailbox — the app runs in a container and
the assistant has no browser; it also cannot send arbitrary email
(`queue_followup` is the only outgoing action and uses the normal outbox). The
system prompt encodes the triage policy, requires a quoted note with every
status change, and forbids inventing facts, links or legal advice. A model that
keeps working through long batches gets up to 30 tool steps; if it is still
going at the limit it is asked once more **without tools** to write its summary,
and an identical tool call repeated in the same turn is refused with a hint to
reuse the earlier result (so nothing runs twice). Every tool call is written to
the Activity log (`ai` events), and the chat history lives in the local database
(`ai_messages`) until you clear it.

### Setup

1. Create an API key at **ollama.com → API keys**.
2. **Settings → AI help — Ollama Cloud**: paste the key, **Save settings**, click
   **Load models** (lists what your key can call), pick a model, **Save**.
3. Open **AI help** in the sidebar. Choose *Whole tracker* or a single case (the
   case drawer has **Ask AI about this case**), then use a quick action —
   **Handle needs-attention items**, **What needs attention?**, **Explain this
   case** — or type your own instruction (“queue follow-ups for anything
   overdue”, “mark case 175 as no data held”).

Or configure it with environment variables instead of the UI (handy for
Docker/TrueNAS): `OLLAMA_API_KEY`, `OLLAMA_MODEL`, and `OLLAMA_BASE_URL` for a
compatible endpoint. The Dockge stack passes `OLLAMA_API_KEY` / `OLLAMA_MODEL`
from its `.env` through to the container; values saved in the app win.

**Privacy:** your message, the recent chat turns and the tracker data the
assistant reads (case counts, broker replies, case details, a profile summary
without email addresses or secrets) are sent to Ollama Cloud to generate the
answer. Your SMTP/IMAP passwords and the API key are never put in a prompt. The
key is stored in the local SQLite database (mode 600) like the mailbox password.

## Brokers and data sources

| Source | What it gives | Licence |
|---|---|---|
| [CPPA Data Broker Registry](https://cppa.ca.gov/data_broker_registry/) CSV | Name, contact email, consumer-rights URL, postal address, FCRA/GLBA/IIPA/CMIA/HIPAA flags, deletion request counts & median response days | public record |
| [BADBOOL](https://github.com/yaelwrites/Big-Ass-Data-Broker-Opt-Out-List) (Yael Grauer, Dec 2026 update) | People-search opt-out URLs, priority, phone/ID/paid flags, notes | see repo terms |
| [f-ck_data_brokers](https://github.com/gary23w/f-ck_data_brokers) (`more_brokers.json`) | EU/UK/international brokers with privacy email + coverage | MIT |

Details in [`unlist/data/seed/ATTRIBUTION.md`](unlist/data/seed/ATTRIBUTION.md).
`scripts/build_seed.py` regenerates the seed files from source material;
`unlist refresh` re-downloads the live registry and updates contacts and
statistics in place (it does not delete brokers you already have cases for).

Region filtering uses each broker's `coverage` (`us`, `eu`, `uk`,
`global`, or country/state names). A broker appears for your regime when its
coverage includes your region family; US people-search and registry entries
are tagged `us`, so a UK user does not get 600 US email requests.

## Data, privacy and backup

- Everything is in one SQLite file (`~/.local/share/unlist/unlist.db`, mode
  600, WAL journal). It holds your profile, SMTP/IMAP passwords in plain text,
  cases, messages and the registry.
- You can back it up by copying the file while the app is stopped
  (`sqlite3 unlist.db ".backup backup.db"` works while running).
- Nothing phones home: no telemetry, no update checks, no external assets in
  the UI. The only outbound connections are URLs you trigger — the CPPA
  registry download, SMTP sends, and IMAP fetches.
- The UI has no authentication. Keep it on `127.0.0.1` or behind an
  authenticating reverse proxy / VPN.

## Tests

```bash
uv pip install -e '.[dev]'
.venv/bin/python -m pytest        # 129 tests
```

The suite (129 tests) covers seed import and merging, region filtering,
profile/regime suggestion, queueing (email + manual), dry-run/test-recipient/
failure paths, real SMTP delivery through an in-process `aiosmtpd` server, the
worker thread, follow-ups, deadline/overdue calculation, status changes,
template rendering and reset, the printable letter, reply classification, IMAP
polling against a fake IMAP server, reply-link extraction + purpose labels, curated overrides and brand→parent coverage, secret handling, sending-health reporting,
the daily cap, auto-pause after repeated failures + retry-all, actionable
Gmail 534 errors, the SMTP probe, draft re-rendering on profile/template
changes, the data-presence scan and privacy-health score (candidate parsing,
pre-send gate at queue and worker time, hold/confirm/override, score maths),
removal verification (scheduling on removal, page interpretation,
automated/manual checks, reopen-on-still-listed, worker hook, proxy/solver
network options), the AI help agent (Ollama Cloud settings/env fallback, tool-calling
loop with repeated-call guard and a final no-tools summary, every tool, error
mapping, history), and the container packaging
(entrypoint PUID/PGID behaviour, Dockerfile contract, compose + TrueNAS +
Dockge YAML shape, GitHub Actions workflow).

**Verified in a browser** (Chrome, desktop + narrow viewport): dashboard,
broker filters/search/bulk-select/queueing, case drawer (follow-up, preview,
paste-reply, status updates, manual opt-out submit, manual follow-up), outbox,
inbox, templates editor/preview, profile and settings save, live CPPA refresh,
sending-status card, failure/auto-pause banner, and the SMTP diagnosis panel
against smtp.gmail.com.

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
  docs/                       screenshots (dashboard, scan, AI help, reply links, opt-out coverage, verification, …)
  docker/entrypoint.sh        PUID/PGID chown, then drops privileges
  deploy/truenas-compose.yaml TrueNAS SCALE 24.10+ "Install via YAML" template
  deploy/dockge-compose.yaml  Dockge stack for TrueNAS (env-var driven)
  deploy/dockge.env.example   sample .env for the Dockge stack
  deploy/unlist.service
  .github/workflows/docker-publish.yml   tests → multi-arch image → GHCR
  tests/              129 pytest tests (incl. scan, AI help, verification, entrypoint + packaging checks)
  Dockerfile, docker-compose.yml, .dockerignore, Makefile, pyproject.toml
```

## Alternatives worth knowing

- **Free and official (California residents):** the CPPA
  [DROP portal](https://consumer.drop.privacy.ca.gov) sends one deletion and
  opt-out request to 500+ registered brokers. If you live in California, do
  that first; unlist is for the people-search forms, non-registry brokers,
  follow-ups and tracking that DROP doesn't cover.
- **Also free, open source:** [Doaky/optout](https://github.com/Doaky/optout)
  (self-hosted, Gmail-centric, reads replies, AGPL),
  [gary23w/f-ck_data_brokers](https://github.com/gary23w/f-ck_data_brokers)
  (registry-driven letters in many languages),
  [digisamroc/eraser](https://github.com/digisamroc/eraser) (Go, browser form
  filling).
- **Commercial:** Incogni, DeleteMe, Optery, Kanary — recurring removal across
  hundreds of sites for a yearly fee.

## Licence

MIT (see `LICENSE`). Bundled broker data keeps its own attribution — see
`unlist/data/seed/ATTRIBUTION.md`.
