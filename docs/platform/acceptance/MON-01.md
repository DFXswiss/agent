# MON-01 acceptance (Grafana dashboards, alert rules, infrastructure patch, monitoring test stack)

Unit tests in `tests/platform/monitoring/`; stack runs on the runner device with
`deploy/monitoring/test-stack/up.sh --prefix <work-package prefix> --textfile-dir <dir> --forward-port <port> --check
--expect-active agent-runner-capacity-low --expect-active agent-runner-vm-probe-failed` after
`python -m agent_monitoring.sample --dir <dir> --capacity-low` (decisions MON-01 for every choice named here).

- Criterion: Dashboards of 08 §5 (UIDs, `label_values` variables, panels per level, provisioning format and folder)
  - Evidence: `test_assets.py::test_dashboard_schema_and_layout` (JSON schema, unique ids, grid, every query restricted by every variable), `test_dashboards_cover_the_levels_of_section_5`, `test_dashboard_files_are_canonical_json`;
    stack: all three dashboards provisioned in folder `Agent platform`, every panel and variable query returns data through Grafana 12.4.2 (`agent_monitoring.stack`, `problems: []`)
- Criterion: Exactly the seven rules of 08 §5 (labels, `apiVersion: 1`, folder `Infrastructure`, 1m, `execErrState`/`noDataState` OK, header comment, absence with own zero fallback)
  - Evidence: `test_alert_file_schema_and_rules_of_section_5` (schema, UIDs, `for` per rule, comment per rule), `test_rule_expressions_follow_the_sketches_of_section_5`, `test_absence_rule_has_its_own_zero_fallback_per_device`; stack: seven rules provisioned in `Infrastructure` and evaluated without error, no provisioning error in Grafana's journal
- Criterion: `promtool check rules` / `promtool test rules` with a case per rule, `agent-runner-capacity-low` fires
  - Evidence: stack (Prometheus 3.11.0 `promtool`): `SUCCESS: 7 rules found`, `promtool test rules: SUCCESS`; `test_promtool_test_file_covers_every_rule`, `test_promtool_cases_check_the_end_of_every_for_window`; in Grafana the capacity-low and probe-failed rules are pending on the capacity-low sample (`--expect-active`)
- Criterion: `promtool check metrics` on the runner's sample output
  - Evidence: stack: `promtool check metrics: ok (38 metrics)` on the file node_exporter reads through the symlink; the file is written by the runner's renderer (`agent_monitoring.sample`, `test_sample.py`)
- Criterion: Every metric of dashboards and rules exists in the RUN-15 table
  - Evidence: `test_spec_table_matches_the_runner_renderer` (08 §3 table with ADR-042 = renderer output), `test_every_metric_used_exists_in_the_metric_table`, `test_every_label_used_exists`; stack: Prometheus has a series with the `server` label for each of the 38 textfile metrics
- Criterion: Test stack in the versions of the existing stack, pinned with SHA-256
  - Evidence: `test-stack/versions.env` (Prometheus v3.11.0, node_exporter v1.8.2, Grafana 12.4.2, linux-arm64), `test_versions_are_the_ones_of_the_existing_stack`; `provision.sh` refuses another digest; downloads verified in every fresh stack run
- Criterion: node_exporter reads the runner textfile, Prometheus scrapes, Grafana provisions dashboards and alert file
  - Evidence: stack: symlink `agent_runner.prom` → mounted runner `TEXTFILE_DIR`, `node_textfile_scrape_error 0`, Prometheus series with `server=runner-device`, Grafana API checks green; host loopback forward answers (Prometheus `/-/ready` 200, Grafana `/api/health` 200), default admin login refused (random password)
- Criterion: `up.sh` / `down.sh` with prefix parameter (for E2E-17)
  - Evidence: `test_scripts.py` (recording `limactl` double: create/start/record/provision/check, forwards, reuse only with the recorded mounts, argument checks, `down.sh` idempotent); stack: reuse with the same configuration accepted, with another refused
- Criterion: Patch for the infrastructure repository, applies cleanly, repository untouched
  - Evidence: `test_patch.py` (synthetic checkout: new files, absence rule and tile only when missing, hand-edit notes, idempotence, refusals, `git apply --check` on a fresh clone, source unchanged, infrastructure-side regression test passes);
    against the real checkout: rendered, `git apply --check` passed, the infrastructure repository's monitoring-stack tests and its UID-length guard pass with the patch applied, its working tree stays clean
- Criterion: No host names in this repository
  - Evidence: `<runner-device>` placeholder; `test_hygiene.py` scans `deploy/monitoring`
- Criterion: Python helpers 100 % lines and branches
  - Evidence: `.coveragerc-platform` source `deploy/monitoring/agent_monitoring`; `make platform-ci`
- Criterion: E2E-17
  - Evidence: not yet written (SCN-07); `up.sh`/`down.sh` take prefix and textfile directory for it
