# Self-Healing Deployment Pipeline

A deployment pipeline that ships a new version of a web service, checks whether
the new version actually works, and — if it doesn't — puts the old working
version back automatically, without a human touching anything. Every attempt,
good or bad, is written to a log that a small dashboard draws as a timeline.

It generalizes the rollback/validation/DR automation pattern built for
production microservices at Thomson Reuters into an open, runnable demo.

---

## The idea in one picture

Think of a shop with two identical rooms and one front door.

```
            ┌──────── FRONT DOOR (127.0.0.1:8080, loopback) ─────────┐
            │                                                        │
   ┌────────▼─────────┐                              ┌───────────────▼──┐
   │  ACTIVE room     │                              │  PREVIOUS room   │
   │  the new version │                              │  the old version │
   │  customers use   │                              │  lights off, but │
   │  this one        │                              │  furniture kept  │
   └──────────────────┘                              └──────────────────┘
```

Only one room is ever open to customers. When a new version arrives:

1. The old version is moved into the **previous** room and its lights are
   switched off — but it is *not* thrown away.
2. The new version opens in the **active** room, behind the front door.
3. An inspector knocks on the front door a few times and asks "are you OK?"
4. **Good answer** → the previous room is cleared out. Done.
   **Bad answer** → the new version is thrown out, the old version is moved
   back into the active room, and its lights go back on.

That last step is the whole point of this project. Most deployment demos stop
at step 2.

---

## What each piece is

| Piece | What it is | What it does |
|---|---|---|
| `rust/` | One small Rust program, `selfheal-rs` | Three commands, below. |
| `selfheal-rs serve` | A tiny web service | The thing being deployed. Has a `/health` page that says whether it is OK. `app/Dockerfile` packs it into an image. |
| `selfheal-rs validate` | A health checker | The inspector. Knocks on `/health`, decides healthy or not, exits `0` or `1`. |
| `scripts/deploy.sh` | A shell script | Lightweight deployment mover. Starts, stops, renames, health-checks, and restores containers. |
| `ansible/` | Ansible playbook + two roles | Alternative mover. Orchestrates container transitions via Ansible. |
| `selfheal-rs log-event` | A log writer | The diary. Appends one line per deployment to a JSON file. |
| `dashboard/index.html` | A single HTML page | Draws the diary as a colour-coded timeline. |
| `.github/workflows/self-healing-deploy.yml` (monorepo root) | A GitHub Actions workflow | The button. Runs the Ansible deploy in the cloud and uploads that run's log as an artifact. |

Nothing needs to be installed locally. It all runs inside GitHub Actions.

To run it yourself you need the `selfheal-rs` binary, any of these ways:

- Download `selfheal-rs-linux-x86_64` from the
  [latest release](https://github.com/Srinivasan-78/devshed/releases/latest)
  (releases after v0.7.2) and `chmod +x` it.
- `cargo build --release --locked -p selfheal-rs` in the repository root, which writes
  `target/release/selfheal-rs`. `deploy.sh` and Ansible look there by default.
- `docker build -f self-healing-deployment/app/Dockerfile -o out .` in the repository root,
  for a static Linux binary without installing Rust.

---

## The full flow, start to finish

```mermaid
flowchart TD
    A[Push to main under self-healing-deployment/,<br/>or click Run workflow] --> B[GitHub Actions starts a fresh machine]
    B --> B2[Build job: build app/Dockerfile and push it to GHCR]
    B2 --> C[Ansible: docker pull the image on each target host]
    C -->|pull failed| Z1[Nothing was touched.<br/>Old version still serving.<br/>Log failed, fail the run]
    C -->|pull OK| D[Stop the current version<br/>and rename it previous]
    D --> E[Start the new version on 127.0.0.1:8080<br/>named active]
    E --> F[Health gate: selfheal-rs validate knocks on /health]
    F -->|HTTP 200 + status healthy + fast enough| G[Delete the previous container<br/>Log success]
    F -->|anything else, after all retries| H[Rollback role]
    H --> I{Is there a previous<br/>container to restore?}
    I -->|Yes| J[Delete the broken one,<br/>rename previous back to active,<br/>start it, wait for the port<br/>Log rollback]
    I -->|No| K[Nothing to restore.<br/>Service is down.<br/>Log failed]
    J --> L[Send webhook notification<br/>Fail the pipeline run]
    K --> L
    G --> M[Run's deployments.json uploaded as an artifact]
    L --> M
    Z1 --> M
```

The pipeline **fails on purpose** whenever a rollback happens. A rollback is a
successful recovery from a broken release, not a successful release — the red
X is the correct outcome.

---

## The health gate, explained properly

A plain `curl` check is not enough. A service can return HTTP 200 while being
completely broken, or while being so slow that it is useless. So
`selfheal-rs validate` requires **all three** of these to pass:

```mermaid
flowchart LR
    A[Request GET /health] --> B{HTTP status<br/>is 200?}
    B -->|No| F[UNHEALTHY]
    B -->|Yes| C{"Body says<br/>status: healthy?"}
    C -->|No| F
    C -->|Yes| D{Replied faster than<br/>max-response-ms?}
    D -->|No| F
    D -->|Yes| E[HEALTHY]
```

If a check fails it does not give up immediately — a service that has just
started often needs a moment. It retries, waiting a little longer each time
(this is *backoff*):

```
attempt 1  ✗   wait 2.0s
attempt 2  ✗   wait 3.0s      (2.0 × 1.5)
attempt 3  ✗   wait 4.5s      (3.0 × 1.5)
attempt 4  ✗   wait 6.75s     (capped at --max-delay, default 10s)
attempt 5  ✗   → give up, exit code 1 → rollback
```

Any attempt that passes stops the loop straight away and exits `0`.

Run it by hand against anything:

```bash
selfheal-rs validate \
  --url http://127.0.0.1:8080/health \
  --retries 5 --delay 2 --timeout 3 --backoff 1.5 --max-response-ms 1500
```

It prints a JSON report of every attempt, and its **exit code** is the answer
the pipeline acts on: `0` = healthy, `1` = unhealthy, `2` = bad arguments.
Redirects are not followed: the endpoint itself has to answer 200.

---

## How a rollback actually works

The trick is that the old version is **stopped but never deleted**.

A Docker container that is stopped keeps its filesystem and its settings. It
can be started again in a second. Two details make this work:

- The old container is stopped, not just renamed — a running container keeps
  hold of port 8080, and the new version could not bind the port otherwise.
- The container is *not* run with `--rm`, because that flag deletes a
  container the moment it stops, which would destroy the thing rollback needs.

```mermaid
sequenceDiagram
    participant P as previous slot
    participant A as active slot (port 8080)
    Note over A: v1 running, healthy
    A->>P: stop + rename to "previous"
    Note over A: v2 starts here
    Note over A: health gate fails ✗
    A->>A: delete broken v2
    P->>A: rename back to "active" + start
    Note over A: v1 running again, healthy
```

---

## The four possible endings

| What went wrong | Was anything replaced? | What happens | Logged as |
|---|---|---|---|
| Nothing — new version is healthy | Yes | Old version deleted, new one keeps serving | `success` |
| New version starts but fails the health gate | Yes | Old version restored and started | `rollback` |
| Docker image fails to pull (or, locally, to build) | No | Old version was never stopped, still serving | `failed` |
| First ever deploy fails, no old version exists | Yes | Nothing to restore — service is down, run fails loudly | `failed` |

The third row matters: a failed pull or build must never turn into an outage. The
rollback role checks whether the deploy actually touched anything before it
tears down the running container.

---

## The deployment log and the dashboard

Every ending above appends one entry to `deployment_log/deployments.json`:

```json
{
  "timestamp": "2026-08-05T11:40:00Z",
  "version": "v3-broken",
  "status": "rollback",
  "reason": "health_check_failed"
}
```

It is written atomically (to a temporary file, then renamed) so an interrupted
run can never leave a half-written log behind.

`dashboard/index.html` reads that file and draws it newest-first, green dot for
`success`, red dot for `rollback` and `failed`. It has no build step, no
framework and no dependencies — open the file and it works. If it cannot fetch
the log automatically (for example when opened straight off disk), there is a
file picker to load a `deployments.json` by hand.

---

## Running it yourself

Everything happens in GitHub Actions. No local Docker or Ansible needed.

| I want to… | Do this |
|---|---|
| Deploy normally | Push a change under `self-healing-deployment/` to `main`. The version tag becomes the commit SHA. |
| **Watch a rollback happen** | Actions tab → *Self-Healing Deploy* → **Run workflow** → set `force_fail` to `true`. |
| See a run's history | Download the run's `deployment-log-<run id>` artifact and load it with the dashboard's file picker. |

`force_fail=true` sets an environment variable on the deployed container that
makes `/health` return HTTP 500 on purpose. That is the chaos test: it proves
the recovery path works, on demand, without waiting for a real outage.

Running the service on its own, if you do have Docker:

```bash
# from the repository root
docker build -t demo-service:v1 -f self-healing-deployment/app/Dockerfile .
docker run --rm -p 8080:8080 -e APP_VERSION=v1 demo-service:v1
curl localhost:8080/health
# {"status":"healthy","uptime_seconds":3.1,"version":"v1"}

# and the broken version:
docker run --rm -p 8081:8080 -e FORCE_FAIL=true demo-service:v1
curl -i localhost:8081/health   # HTTP/1.1 500
```

The service also honours `STARTUP_DELAY` (seconds), to simulate something that
is slow to boot and exercise the health gate's retry loop.

---

## Deploying to real hosts

CI never builds on the target. The workflow has two jobs:

1. **build** (`packages: write`) builds `app/Dockerfile`, pushes it to
   `ghcr.io/<owner, lowercased>/demo-service` tagged with the commit SHA and the
   version (`target_version` input, else the SHA), and outputs the pushed digest.
2. **deploy** (`packages: read`) runs Ansible with
   `-e image_ref=ghcr.io/<owner>/demo-service@sha256:...`. On each host the role
   runs `docker pull`, then demote/start as before. Pinning the digest means every
   host runs exactly the bytes the build job pushed.

Where each step runs:

| Step | Runs on | Why |
|---|---|---|
| `docker pull` / `run` / `stop` / `rename` | target host | that is where the containers live |
| `selfheal-rs validate` (health gate) | target host, copied there by `ansible.builtin.script` | the app binds `127.0.0.1` on the host, so nothing else can reach it |
| `selfheal-rs log-event` | control node (`delegate_to: localhost`) | the log is uploaded as the run's artifact from there |

Rollback needs no image transfer: the previous container (and the image it was
created from) is still on the host, so it is renamed back and restarted.

The control node takes `selfheal-rs` from `selfheal_bin` and runs that same file on
the targets, so both must be Linux on the same CPU type. The playbook checks that it
runs on each target before it touches a container.

Requirements on each target host: Docker, `python3` (for Ansible itself), and SSH
access for the user Ansible connects as (in the `docker` group). Swap the inventory for your hosts, e.g.:

```ini
[demo]
web1 ansible_host=203.0.113.10 ansible_user=deploy
```

Registry credentials: the deploy step exports `REGISTRY_USERNAME=${{ github.actor }}`
and `REGISTRY_PASSWORD=${{ secrets.GITHUB_TOKEN }}`; the role logs in only when
both are non-empty, pulls, then logs out. The token is valid for the job's
lifetime, which covers the pull. If you make the GHCR package public, the login
is harmless and you can drop the two env lines. No extra secrets are needed for
GHCR; SSH keys for real hosts are yours to add (e.g. an `SSH_PRIVATE_KEY`
environment secret loaded into `ssh-agent` before `ansible-playbook`).

Running locally:

```bash
cargo build --release --locked -p selfheal-rs   # or pass -e selfheal_bin=/path/to/selfheal-rs
cd ansible
# Local dev: no image_ref, target is localhost -> builds app/Dockerfile on this machine
ansible-playbook -i inventory.ini deploy.yml -e target_version=v1

# Real hosts: pull a pushed image (export REGISTRY_USERNAME/PASSWORD if private)
ansible-playbook -i my-hosts.ini deploy.yml \
  -e target_version=v2 -e image_ref=ghcr.io/<owner>/demo-service:v2
```

Without `image_ref`, a run against a non-local host stops at the first task with
a message telling you to pass one.

---

## Configuration

All tunable values live in one place, `ansible/group_vars/all/vars.yml`:

| Setting | Default | Meaning |
|---|---|---|
| `app_name` | `demo-service` | Container name prefix (`-active` / `-previous`) |
| `host_port_active` | `8080` | Host port for the active container, bound to `127.0.0.1` only (put a reverse proxy in front to expose it) |
| `health_endpoint` | `/health` | What the inspector knocks on |
| `health_retries` | `5` | How many times before giving up |
| `health_delay_seconds` | `2` | Wait after the first failed attempt |
| `health_backoff` | `1.5` | Multiply the wait by this after each failure |
| `health_timeout_seconds` | `3` | Give up on a single request after this long |
| `health_max_response_ms` | `1500` | Slower than this counts as unhealthy |
| `target_version` / `force_fail` | `v1` / `false` | Defaults, overridden per run with `-e` |
| `image_ref` | `""` | Registry image every host pulls (CI passes `ghcr.io/<owner>/demo-service@sha256:...`). Empty = build `app/Dockerfile` locally, allowed only for `ansible_connection=local` hosts |
| `selfheal_bin` | `target/release/selfheal-rs` | The binary that checks health and writes the log |
| `registry_username` / `registry_password` | env `REGISTRY_USERNAME` / `REGISTRY_PASSWORD` | Optional `docker login` on each host before the pull (`no_log`), followed by `docker logout`. Leave empty for a public image |

`scripts/deploy.sh` reads the same knobs from the environment (`HOST_PORT`,
`CONTAINER_PORT`, ...) plus:

| Variable | Default | Meaning |
|---|---|---|
| `CONTAINER_MEMORY_LIMIT` | `256m` | `docker run --memory` for the active container |
| `CONTAINER_CPU_LIMIT` | `0.5` | `docker run --cpus` for the active container |
| `SELFHEAL_RS_BIN` | `selfheal-rs` on `PATH`, then `target/release/` | Path to the `selfheal-rs` binary |

Secrets are kept separately in `ansible/group_vars/all/vault.yml` (under
`all/` so they apply to every host; a top-level `group_vars/vault.yml` would
only apply to a group named `vault`). The repo ships only
`group_vars/all/vault.yml.example` with placeholder values, which Ansible
ignores. To turn on rollback alerts:

1. `cp ansible/group_vars/all/vault.yml.example ansible/group_vars/all/vault.yml`,
   set `vault_notify_webhook_url`, then `ansible-vault encrypt` it.
2. Check it starts with `$ANSIBLE_VAULT`, then `git add -f` it (the plaintext
   name is gitignored so an unencrypted copy is never committed by accident).
3. Add the vault password as the `ANSIBLE_VAULT_PASSWORD` secret on the
   `self-healing` environment. The workflow passes `--vault-password-file` only
   when `vault.yml` exists, and fails clearly if it exists without the secret.

---

## Repo layout

```
app/Dockerfile                Builds the service image (just the static binary)
rust/                         selfheal-rs: serve, validate, log-event, and their tests
scripts/deploy.sh             The shell alternative to the playbook
ansible/
  deploy.yml                  The orchestrator: deploy → health gate → rollback
  inventory.ini               Which hosts to target (localhost, for the demo)
  group_vars/all/vars.yml     All the settings above
  group_vars/all/vault.yml.example  Secrets template (copy, encrypt, commit)
  roles/deploy/               Pull (or build locally), demote the old version, start the new one
  roles/rollback/             Restore the last-known-good version
deployment_log/deployments.json  The log itself
dashboard/index.html          The timeline
../.github/workflows/
  self-healing-deploy.yml     Runs the pipeline (lives at the monorepo root)
```

---

## Known limitations

- **The committed inventory targets the Actions runner itself.** Out of the
  box, `inventory.ini` is `localhost ansible_connection=local`, so CI pulls
  the image onto the runner. Real hosts work (see *Deploying to real hosts*),
  but you have to supply the inventory and SSH access.
- **Containers do not survive between separate workflow runs.** Each run gets
  a fresh machine, so `previous` only exists within one run's lifetime. A
  single run's deploy → chaos → rollback sequence works end to end, but rolling
  back to a version deployed in an *earlier* run is only possible on a
  persistent host (where `previous` survives between runs).
- **The deployment log is not committed back to the repo.** Each run writes it
  on the runner and uploads it as an artifact. The published dashboard
  (the monorepo's Cloudflare Pages site) shows the committed
  `deployment_log/deployments.json`, which is seeded sample data — load a
  run's artifact with the file picker to see that run's timeline.
- **The notification webhook is off by default.** `vault_notify_webhook_url`
  only exists in the `.example` template, so no alert is sent until you set a
  real Slack/Teams incoming webhook URL in the vault (see above). A failed POST
  is logged but never fails the run.
- **No canary or traffic splitting.** Rollback is an instant cutover, not a
  gradual traffic shift. Fine for a demo; a real load-balanced setup would
  drain connections first.
- **No vault is committed.** Only the `.example` template is, so alerts are
  off until you follow the vault steps above. Never commit a decrypted
  `group_vars/all/vault.yml`.
