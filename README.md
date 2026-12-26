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

## What it does

Full details: [docs/features.md](docs/features.md)

- **Broker registry, bundled** — ~800 data brokers and people-search sites
  (California CPPA registry, BADBOOL opt-out links, EU/UK brokers), with one
  click to refresh from the live CPPA CSV.
- **Profile → legal request** — drafts a ready-to-send removal request that
  cites the right law for where you live (CCPA/CPRA, state privacy laws,
  GDPR, UK GDPR) with the correct response deadline.
- **Email queue with a brake** — requests sit in an outbox; a background
  worker sends one email at a time. **Test mode is on by default**, with an
  optional test recipient, daily send cap, and auto-pause after repeated
  failures.
- **Manual to-do for form-only sites** — people-search sites that only accept
  a web form go to a to-do list; the 45-day clock starts when you mark them
  submitted.
- **Scan & privacy health** — checks which searchable people-search sites
  actually list your data and gates request emails on the result.
- **Removal verification** — re-checks a broker's public search after they
  claim removal; "still listed" reopens the case.
- **Replies** — optional IMAP polling (or paste a reply) matches, classifies
  and updates cases automatically.
- **Follow-ups, deadlines, printable letters** — one click drafts a follow-up
  citing the missed deadline; every case has a print-formatted letter.
- **AI help (optional)** — an in-app assistant on Ollama Cloud that triages
  replies and updates cases through a small, audited tool set. It cannot
  browse the web or send email directly.

## Quick start

Requires Python 3.11+ (or Docker).

```bash
uv venv && uv pip install -e .
.venv/bin/unlist serve            # http://127.0.0.1:8787
```

```bash
docker compose up -d --build      # same address, data in the unlist-data volume
```

Then: **Profile** → **Settings → SMTP** (send a test email) → **turn test mode
off** → **Brokers** (filter, select, queue) → watch the **Outbox**.

Full setup guide, Docker/TrueNAS/Dockge deployment, systemd unit, environment
variables and troubleshooting: [docs/deployment.md](docs/deployment.md)

## Security

- The server binds to `127.0.0.1` by default and the API requires a token
  (printed at startup, or set `UNLIST_API_TOKEN`). Keep it that way: no
  port-forwarding, or put an authenticating reverse proxy / VPN (Tailscale,
  WireGuard) in front.
- Your profile and mailbox credentials live in one SQLite file
  (`~/.local/share/unlist/unlist.db`, mode 600). Back it up by copying it.
- Nothing phones home: no telemetry, no update checks, no external assets in
  the UI.

## Tests

```bash
uv pip install -e '.[dev]'
.venv/bin/python -m pytest
```

## Licence

MIT (see `LICENSE`). Bundled broker data keeps its own attribution — see
[`unlist/data/seed/ATTRIBUTION.md`](unlist/data/seed/ATTRIBUTION.md).
