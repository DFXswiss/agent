# Monitoring assets of the agent platform

Grafana dashboards, alert rules and installation steps for the runner's Prometheus textfile
(`docs/platform/spec/08-monitoring.md` sections 3, 5 and 7, ADR-018).
They follow the conventions of the existing
DFX monitoring stack (node_exporter textfile collector + host Alloy push with a `server` label, Grafana provisioning
files) and are delivered to the infrastructure repository as a **prepared patch**; nothing here is pushed there.
This repository is public: no machine is named, the runner device is the placeholder `<runner-device>`.

- Path: `dashboards/agent-platform-{devices,vms,sessions}.json`
  - Content: uids `agent-platform-*`, variables from `label_values(…)`; device (free RAM, CPU and disk, pool, VM memory budget, VMs and sessions by state, outbox backlog, hub connection, sync state, capacity low), VM (CPU, memory and disk against the limit, network, uptime, sessions, probe), session (CPU, memory against the limit, workspace, IO, OOM kills, hook and egress denies, model tokens)
  - Target in the infrastructure repository: `…/monitoring-stack/grafana/provisioning/dashboards/json/Agent platform/`
- Path: `dashboards/agent-platform-hub.json`
  - Content: the hub's requests and statements over their maximum (ADR-1191 section 7, 08 §3.1), from the hub's textfile `agent_hub.prom`; variable `server` of the hub host; not checked for data by the test stack, which reads the runner's textfile only
  - Target in the infrastructure repository: the same folder
- Path: `alerting/agent-platform.yaml`
  - Content: the nine rules of 08 §5 (`apiVersion: 1`, folder `Infrastructure`, 1m, `execErrState`/`noDataState` OK, labels `severity` and `component="agent-platform"`, header comment per rule)
  - Target in the infrastructure repository: `…/grafana/provisioning/alerting/`
- Path: `alerting/agent-platform.test.yaml`
  - Content: `promtool test rules` cases: every rule fires in its failure case and stays silent when healthy
  - Target in the infrastructure repository: – (run by the test stack)
- Path: `alerting/ci-queue.yaml`, `alerting/ci-queue.test.yaml`
  - Content: ADR-817: the GitHub Actions queue of the watched public repositories, the platform CI's checks that wait for room and its controller (six rules, folder `Infrastructure`, `component="ci"`), with their `promtool test rules` cases
  - Target in the infrastructure repository: `…/grafana/provisioning/alerting/` (the patch copies it as it is)
- Path: `agent_monitoring/actions_queue.py`
  - Content: ADR-817: `python -m agent_monitoring.actions_queue --repo DFXswiss/agent --dir <textfile dir>` on a timer of the monitoring host (every 5 minutes; one public repository needs at most 48 reads an hour, within GitHub's 60 without a token; more repositories or a shorter interval need a read-only token, `--token-file`) writes `agent_ci_github_actions.prom`
  - Target in the infrastructure repository: a timer of the monitoring host (hand step)
- Path: `textfile-dir.md`
  - Content: install step: the runner's own textfile directory and one root-owned symlink in the node_exporter textfile directory
  - Target in the infrastructure repository: section of the host README
- Path: `inventory-tile.toml`
  - Content: `[[servers]]` tile for a runner device that has none
  - Target in the infrastructure repository: `dashboard-inventory.toml`
- Path: `patch/`
  - Content: patch renderer instructions and the infrastructure-side regression test
  - Target in the infrastructure repository: see `patch/README.md`
- Path: `test-stack/`
  - Content: Lima VM with Prometheus v3.11.0, node_exporter v1.8.2, Grafana 12.4.2 (pinned archives; `fetch.sh` + `up.sh --archives` for the hermetic offline mode)
  - Target in the infrastructure repository: –
- Path: `agent_monitoring/`
  - Content: helpers: placeholder rendering, Grafana → Prometheus rules, patch renderer, sample textfile, stack checks
  - Target in the infrastructure repository: –

The absence of a device's samples is watched twice, both with a zero fallback per device (a bare `or vector(0)`
would fire forever): the device's host series in the fleet rule `fleet-host-memory-absent` (added by the patch when
missing) and the runner textfile in `agent-runner-textfile-absent`.

A device's room is its RAM, CPU and disk, never a number of VMs: the RAM comes from the runner's textfile, the host's CPU
and disk from node_exporter, whose values the textfile does not repeat (08 §3).
The metric names and
labels used here are checked against the table of 08 §3 and against the runner's renderer
(`tests/platform/monitoring/test_assets.py`).

## Test stack

On the runner device (prefix `wp-<tag>-` in work packages, see ADR-027 §7):

```bash
mkdir -p "$PWD/.monitoring-textfile"
PYTHONPATH=deploy/monitoring .venv/bin/python -m agent_monitoring.sample --dir "$PWD/.monitoring-textfile" --capacity-low
deploy/monitoring/test-stack/up.sh --prefix "$AGENT_RUNNER_VM_PREFIX" --textfile-dir "$PWD/.monitoring-textfile" \
  --check --expect-active agent-runner-capacity-low
deploy/monitoring/test-stack/down.sh --prefix "$AGENT_RUNNER_VM_PREFIX"
```

`up.sh` creates `<prefix>monitoring` from `test-stack/lima.yaml`, mounts this directory and the runner's
`TEXTFILE_DIR` read-only and runs `provision.sh` in the VM: archives checked against `versions.env`, node_exporter
reading the textfile through the symlink of `textfile-dir.md`, Prometheus scraping it every 15 s with
`server=<--server>`, Grafana provisioning the data source `prometheus`, the three dashboards and the alert file.
Guest ports stay in the VM unless `--forward-port PORT` (Prometheus on `127.0.0.1:PORT`, Grafana on `PORT+1`).
`--check` runs `check.sh`: `promtool check metrics` on the textfile, `promtool check rules` and `promtool test rules`
on the converted rules, no provisioning error in Grafana's journal, and `agent_monitoring.stack` (series of every
textfile metric in Prometheus; dashboards in folder `Agent platform` with data for every panel and variable query
through Grafana; nine rules in folder `Infrastructure`, evaluated without error; the `--expect-active` rules pending
or firing).
E2E-17 runs the same scripts against the textfile of a real runner.

Offline mode (hermetic E2E runs, `07-testing.md` §5.2): `test-stack/fetch.sh DIR` downloads the pinned archives once
on the host (checked by `archive.sh`); `up.sh --archives DIR` mounts DIR read-only at `/mnt/agent-monitoring-archives`,
`provision.sh` copies the archives from there and never downloads, and the boot script of `lima.yaml` (parameter
`AGENT_MONITORING_OFFLINE=1`) drops every packet the VM opens itself from its first boot on except loopback, name
lookups and NTP (answers on connections the host opened pass) – a plain Ubuntu image otherwise contacts Canonical's
servers at boot (pollinate, snapd, motd, apt).
`check.sh` fails when the drop is missing.

```bash
deploy/monitoring/test-stack/fetch.sh "$HOME/monitoring-archives"
deploy/monitoring/test-stack/up.sh --prefix "$AGENT_RUNNER_VM_PREFIX" --textfile-dir "$PWD/.monitoring-textfile" \
  --archives "$HOME/monitoring-archives" --check
```
