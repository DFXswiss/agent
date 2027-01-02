# ADR-018: Monitoring reuses the existing stack (KONZEPT §7)

Status: Accepted (2026-11-21)
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) and DFXswiss/agent#3088 (2026-12-27, `contracts/changes/VM-SLOTS.md`): the warning `capacity_low` reads the free RAM, never a number of free slots.

- [KONZEPT](../KONZEPT.md): §7
- Deviates from DESIGN.md: no
- Summary: Monitoring reuses the existing stack

## Context
- KONZEPT §7: full resource monitoring device → Lima VM → AI session (CPU, RAM, storage, network, runtime, reachability, state, free capacity), historised; reuse the monitoring stack of the private server repository (Grafana and proven components); separate operation allowed but technologically consistent; relevant metrics also in the web UI;
  optional: bottleneck warnings and capacity-based task distribution.
- Infrastructure conventions: node_exporter + Alloy (Homebrew, LaunchDaemon) pushing via `remote_write` with a `server` label; own host metrics via the textfile collector with atomic writes, `*_timestamp_seconds` and `probe_ok`; Grafana dashboards/alerts as provisioned files; no cgroup exporter in use; metric stores are treated as personal data (IDs only).
- Spike A: VM metrics readable from the host (`limactl list --json`, VZ process via `lsof` on the disk file); session metrics need an in-VM agent (cgroups).

## Decision
- The runner samples every 15 s: device (host), VMs (host side + guest `/v1/metrics`), sessions (cgroup values of the transient units).
- Two sinks from the same sampler: (a) Prometheus text files in the node_exporter textfile directory (prefix `agent_runner_`, labels pseudonymous IDs only), pushed by the existing Alloy agent; (b) `metrics` outbox items to the hub for the web UI (raw 48 h, 5-min rollups 90 days).
- Dashboards, alert rules (absence, stale, capacity low, VM unreachable) and the launchd plist live in `agent/deploy/monitoring/` and are delivered to the infrastructure repository as a **prepared patch** (no push there).
- Optional §7 points included in v1: capacity-based device selection (ADR-013) and a `capacity_low` warning (< 10 % free slots) in UI and Grafana.

## Consequences
- Same technology as the fleet; user-owned devices without the DFX Prometheus still show metrics in the web UI via the hub.
- Session-level series in Prometheus increase cardinality (bounded by 15-day retention; IDs only).

## Alternatives considered
Hub querying Prometheus (unavailable for user hardware, extra read login), a new exporter daemon with a port (textfile pattern is the convention), cAdvisor (dropped in the fleet).

## Deviation from DESIGN.md
None (DESIGN §25.12 "monitoring adapters" is compatible).

## Addendum (2026-12-04, M6): the hub computes what the web UI shows
The raw samples are kept 7 h since HOT-37 (`RAW_RETENTION`), not 48 h; since rule [E-66](../KONZEPT.md#e-66)
(2026-12-08) that is the span of the live table the charts read, and older samples move into
`hub.metric_sample_removed` ([ADR-111](111-bounded-hub-storage.md) §7).
Amended 2026-12-14 (the owner's decision B, migration `20261214164822_narrow_archives`, ADR-111 addendum B): a sample
its bucket's rollup took in is deleted without a copy; only the others move into `hub.metric_sample_removed`.
Amended 2027-01-01 ([ADR-3022](3022-what-the-hub-stops-keeping.md) point 9): no sample is copied any more.
Owner's decision of 2026-12-04 ("Kann nicht
sein, dass irgendwas im Frontend berechnet wird, was ins Backend gehört."): the figures the web UI and the agent tool
show are computed once, by the hub (`08-monitoring.md` §6, `contracts/changes/M6-FIGURES.md`) - the network rates of
a sample and of a series, the VM of each session, the counts of the monitoring and fleet warnings, the VM groups and
the CPU share of the fleet, and the window of a chart range (`range=`).
The rates are computed when a sample is read
and never stored, so the samples stored before have them as well.
