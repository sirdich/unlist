# Deployment guide

Everything needed to run unlist beyond the quick start: Docker, TrueNAS SCALE,
Dockge, systemd, the CLI, environment variables, and troubleshooting.

## Run from source

Requires Python 3.11+ and [uv](https://astral.sh/uv) (or plain pip).

```bash
cd ~/projects/unlist
uv venv && uv pip install -e .
.venv/bin/unlist serve            # http://127.0.0.1:8787
# or: .venv/bin/python -m unlist serve --port 8787
```

Open <http://127.0.0.1:8787>. Data lives in `~/.local/share/unlist/unlist.db`
(mode 600), or wherever `UNLIST_DATA_DIR` / `UNLIST_DB` point.

First-run sequence:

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

## Docker (any Docker host)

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
  `UNLIST_DISABLE_WORKER=1`, `UNLIST_API_TOKEN`; optional AI help:
  `OLLAMA_API_KEY`, `OLLAMA_MODEL`, `OLLAMA_BASE_URL`. The published port
  stays on loopback by default.
- `HEALTHCHECK` polls `/healthz` every 30 s; `docker logs unlist` shows startup
  and errors. `STOPSIGNAL SIGTERM` gives the sender thread a clean stop.
- Image builds are multi-arch friendly (pure Python): `docker buildx build
  --platform linux/amd64,linux/arm64 -t … --push .`, or `make push
  REGISTRY_IMAGE=ghcr.io/<you>/unlist`; `make build` / `make run` for local use.

## TrueNAS SCALE (24.10 “Electric Eel” or newer)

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
paste [`deploy/truenas-compose.yaml`](../deploy/truenas-compose.yaml) after setting
your image, dataset path, timezone and PUID/PGID:

```yaml
services:
  unlist:
    image: ghcr.io/sirdich/unlist:0.1.9
    restart: unless-stopped
    ports:
      - "127.0.0.1:8787:8787"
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
3. Paste [`deploy/dockge-compose.yaml`](../deploy/dockge-compose.yaml) into the
   Compose editor. Optionally copy [`deploy/dockge.env.example`](../deploy/dockge.env.example)
   into the stack’s `.env` (Dockge’s env editor) and adjust — every variable
   has a default, so an empty `.env` works too:

   | Variable | Default | Meaning |
   |---|---|---|
   | `UNLIST_DATA_PATH` | `/mnt/tank/apps/unlist` | TrueNAS host dataset mounted at `/data` — resolved by the Docker daemon, so use a `/mnt/...` host path, not a path inside the Dockge container |
   | `TZ` | `UTC` | IANA timezone for displayed dates |
   | `PUID` / `PGID` | `568` / `568` | owner of `/data` (568 = TrueNAS `apps` user); the entrypoint chowns the dataset, then drops to this uid |
   | `UNLIST_PORT` | `8787` | published port (the container port stays 8787) |
   | `UNLIST_BIND_IP` | `127.0.0.1` | loopback by default; set a LAN IP only if you understand the token-auth implications below |
   | `UNLIST_TAG` | `latest` | image tag — `latest` tracks every tested build from `main`; pin a release with `0.1.9` (or `0.1` / `main`) |
   | `OLLAMA_API_KEY` | empty | optional — Ollama Cloud API key for AI help; leave empty to set it in Settings → AI help |
   | `OLLAMA_MODEL` | empty | optional — model for AI help (e.g. `gpt-oss:120b`); empty = default or the value saved in Settings |

   The stack also sets `pull_policy: always` and defaults to `latest`, so
   Dockge’s **Deploy** pulls the newest image first — there is no separate
   *Pull* step. A plain **Restart** does not re-pull. Remove the `pull_policy`
   line if you build/pre-pull the image yourself.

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

**4. Open `http://<truenas-ip>:8787`** (or via the bind IP you configured) and
finish setup: Profile → Settings → SMTP + **Diagnose SMTP** → test recipient →
turn test mode off.

**Security:** the API requires a token (generated at first start and printed in
the container log, or set `UNLIST_API_TOKEN`). Bind to `127.0.0.1` and reach it
over an SSH tunnel or VPN, or bind to the LAN only if you keep the token
secret and the network trusted. For remote access prefer Tailscale/WireGuard
over exposing 8787. The app stores your profile plus your mailbox app password
in the SQLite file.

**Updating:** pull/build the new tag, then edit the app YAML in TrueNAS
(Apps → Installed → unlist) and redeploy; `/data` is untouched. With Dockge
the stack tracks `latest` with `pull_policy: always`, so **Deploy** pulls the
newest image; to pin a release set `UNLIST_TAG=0.1.9` in the stack’s `.env`
and **Deploy**. **Restart** alone never pulls.

**Backups:** `/mnt/tank/apps/unlist/unlist.db` is the whole app state — add the
dataset to a TrueNAS Periodic Snapshot Task, or copy the file while stopped
(`sqlite3 unlist.db ".backup bk.db"` also works while running).

## systemd (user unit)

```bash
cp deploy/unlist.service ~/.config/systemd/user/unlist.service
# edit WorkingDirectory/ExecStart if you didn't clone to ~/projects/unlist
systemctl --user daemon-reload && systemctl --user enable --now unlist
```

## CLI

```bash
unlist serve [--host 127.0.0.1] [--port 8787]   # web UI + sender (default command)
unlist refresh           # download the latest CPPA registry and merge it
unlist import-seed       # re-import bundled seed (idempotent)
unlist stats             # print case counts
```

Environment variables: `UNLIST_DATA_DIR`, `UNLIST_DB`, `UNLIST_HOST`,
`UNLIST_PORT`, `UNLIST_DISABLE_WORKER=1` (UI only, no sender thread),
`UNLIST_API_TOKEN` (API auth token; generated and persisted to
`<data dir>/api_token` when unset).

## Troubleshooting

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
| `401` from the web UI or API | The API token is required. Find it in the startup log / `<data dir>/api_token` and paste it into the UI prompt (or set `UNLIST_API_TOKEN` and restart). |

### Gmail says "Application-specific password required" (534 5.7.9)

Gmail rejects your normal account password for SMTP, and `smtplib` surfaces
that as a bare *"Connection unexpectedly closed"*. unlist turns it into an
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
