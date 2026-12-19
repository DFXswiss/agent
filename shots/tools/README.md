# Proof screenshots of the DFX Work design: tools

The scripts that made the screenshots in `shots/` of this branch: the web client of a checkout on a seeded test hub,
the approved prototype from disk at the same widths and themes, and develop's web client as "before".
The data set is invented; nothing comes from production.

## Files

- `seed/shots_seed.py`: the data set. It replaces the volume data set of `scripts/hub_test_volume.py` in the
  suite's device double and writes the way the clients and the outbox write: sealed events through `append_events`,
  log entries through `append_batch`, rows without content directly, the task states derived by the hub's own
  `attention.store.refresh`.
  It holds one org with four workgroups, nine people and three org devices (online, limited, offline).
  It has tasks in all five task states (several finished today), a running task with a subagent tree four levels
  deep, and questions and approvals.
  It also holds pull requests (open, merged, closed, core pull requests with stages), credit history, daily charges,
  token hours and subscription usage, audit rows, whiteboard, community and direct messages, and the platform fleet.
  `POST /volume/seed` of the double seeds it once per hub; a repeat answers the finished seed.
- `seed/director.py`, `seed/server.py`: the suite's `scripts/hub_test_director.py` and `scripts/hub_test_server.py`
  of the checkout with that data set. Every start has a fresh throwaway database, dropped when the server stops.
- `hub.sh <checkout> [port]`: builds the checkout's web client into its hub, starts the checkout's own hub
  (`PYTHONPATH=<checkout>/src`) with the double on port+2, and seeds it.
- `run.sh app|proto ...`: one set of screenshots with Playwright (`e2e/shots.spec.ts`, `e2e/shots.config.ts`, copied
  into `<checkout>/web/e2e/shots/`). `app` onboards an invented user with a virtual passkey, joins the seeded org as
  admin, writes its own subscriptions as the web client does, then opens every page in the app.
  `proto` opens the prototype's hash routes from disk; it first copies the logos the bundle lacks
  (`projects/dfx/assets/*.svg` into `bundle/projects/dfx/assets/` of that copy).
  Long pages are shot whole.
- `pack.py shrink <dir>...`: 256-colour PNGs. `pack.py pair <app> <proto> <out> [names]`: app | prototype sheets.
- `index.py <shots dir> <app sha> <develop sha> <prototype sha>`: `index.md`.
- `ocr_check.py <dir>...`: reads every image with tesseract and lists text that looks like a secret or personal data (e-mail outside the example domains, keys, tokens, long hex or base64 runs, IBANs, phone numbers, IP addresses); exit code 1 on a finding.

## Commands

Ubuntu work VM, PostgreSQL 16 in Docker, the repository's Python and web set-up
(`docs/platform/runbooks/local-development-and-tests.md`); one checkout per side, e.g. a clone of the pull request's
head in `/root/head` and develop in `/root/base`, and the prototype pod at its commit in `/root/proto`.

```bash
docker run -d --name pg -e POSTGRES_PASSWORD=<local password> -p 127.0.0.1:5432:5432 postgres:16 \
  -c max_locks_per_transaction=512                       # after a restart of the VM: docker start pg
export AGENT_HUB_TEST_POSTGRES="host=127.0.0.1 port=5432 user=postgres password=<local password> dbname=postgres"
uv venv --python 3.12 /root/venv && . /root/venv/bin/activate
(cd /root/head && uv pip install -e ".[platform,hub,platform-test]" && uv pip install ./native/opaque pillow)
(cd /root/head/web && npm ci && npx playwright install chromium); (cd /root/base/web && npm ci)

bash tools/run.sh app   /root/head /root/out/app    8790
SHOTS_WIDTHS=1470 SHOTS_THEMES=light bash tools/run.sh app /root/base /root/out/before 8800
bash tools/run.sh proto /root/head /root/out/proto  /root/proto

python tools/pack.py shrink /root/out/app /root/out/proto /root/out/before
python tools/index.py <dir with app/ proto/ before/> <head sha> <develop sha> <prototype sha>
```

`SHOTS_WIDTHS` (default `1470,1100,820,390`), `SHOTS_THEMES` (`light,dark`) and `SHOTS_ONLY` (page ids) narrow a run.
Each run writes `report.tsv` next to the images: `ok`, `failed: <reason>`, or `skipped: <reason>`. A skipped shot is a
page state that does not exist at that width, e.g. a sort without sort buttons on the phone; no image is written.
The theme is the browser's colour scheme: the app follows the device while the person chose nothing, and the
prototype reads `localStorage['proto-theme']`. The app's theme needs the hub's `work_management` switch, which the
test hub has on.

## Pages

`home` (the hub's start page of net free, on as in production), `home-net-free-off` (the same Home with the switch
off), `tasks`, `tasks-all`, `tasks-sorted`, `task-details` and the task tabs, `task-label-dialog`, `session`,
`members`, `members-invite-dialog`, `members-confirm-dialog`, `workgroups`, `devices`, `platform-fleet`,
`platform-fleet-sorted`, `pulls`, `open-pulls` (the prototype's Repositories), `audit`, `credit-usage` (Billing),
`costs`, `subscriptions`, `monitoring`, `community`, `orchestrator`, `starts`, `notifications`, `settings-account`,
`settings-preferences`, `settings-connections`, `settings-vault`, `security`, `repos`, `platform-invites`,
`github-accounts`, `wg-settings`, `milestones`, `monitors`, `messages`, `whiteboard`, `support`, `account-menu`.
The sub-states (task tabs, dialogs, sorted tables, the account menu) are shot at 1470 and 390 px only.
The app run also writes the shooting user's own subscriptions and three vault items (invented, no real secret).
