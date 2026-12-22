# ADR-1911: The gate record of a further agent program needs no committed run report

Status: Accepted (2026-12-21).
Amends the acceptance procedure of [ADR-021](021-single-agent-software-v1.md) as amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (`docs/platform/atk/PROGRAMS.md`, "The gate record" and steps 5 and 6 of "The acceptance run"); keeps [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) section 2.
Amended on 2026-12-22 by pull request #1986: the acceptance alone does not make Review 2 into `develop` require the preferred model; [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) section 2 holds as well.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-81](../KONZEPT.md#e-81)
- Deviates from DESIGN.md: no
- Summary: The gate record `images/atk-gate.json` of a further agent program no longer depends on a committed run report.
  Its `run` names the run without a file, and the first program record passed under this rule is `codex-app-server-0.166.0`.

## Context

The acceptance procedure asked to commit the report of each person-run acceptance as `docs/platform/atk/runs/<program>-<version>.md` and to point `run` of the gate record at that file, in a pull request that names the report.
No code reads the report: the golden build compares only `capability`, `sha256` and `passed` (`agent_runner.vm.golden.gate_passed`), and the hub's artifact follows that check (`scripts/acceptance_record.py`).
The report stays on the runner device where the person ran the suite, so the gate of a passed run could not be recorded without moving that file.

## Decision

1. **No committed report.**
   The owner decided on 2026-12-21, in the owner's words: "nein es braucht keine berecihtsdatei, entferne diese anforderung!" (no report file is needed, remove this requirement).
   The acceptance run still writes `report.md` and `results.json` into its output directory for the person who ran it; neither is committed, and no change of the gate record names or needs a file.
2. **The record of the run.**
   A passed entry names its run as `run: {commit, date, decision}`: the commit the person ran the complete acceptance on, the UTC day of the record and the ADR that records the decision to pass it.
   An entry that is not passed keeps `run: null`.
   No code reads `run`; it is the record for people, and `passed`, `capability` and `sha256` stay the only facts the device and the hub decide from.
3. **Everything else stays.**
   A program passes only with a complete person-run acceptance of both forms of exactly its pinned capability and archive digest, with the hermetic gate on the same commit, and only after the test plan's maintainers accepted the counterparts the run used (`PROGRAMS.md`, ATK-38 and ATK-39).
   The same change regenerates `src/agent_hub/agents/acceptance.json` with `scripts/acceptance_record.py` (ADR-1882 section 2).
4. **The first record under this rule.**
   `codex_app_server` (`codex-app-server-0.166.0`, the archive digest as `images/versions.json` pins it) is recorded `passed: true` with `run: {"commit": "6d9ffc6a2029f0e97123de919244bba8111f6a19", "date": "2026-12-21", "decision": "ADR-1911"}`.
   The basis is what the task owner reported, not evidence this change verified: a person ran the complete isolated TEST_MODE acceptance on that commit and it passed, the task owner confirmed it, and the task owner, as the person responsible for the test plan, accepted the counterparts of ATK-38 and ATK-39 introduced by pull request #1883.
   `antigravity_cli` stays `passed: false`.

## Consequences

- The golden built from a release with this record names `codex_app_server` in `atk_passed`, and devices announce `agent.codex-app-server` from it.
- The hub's artifact names `codex-app-server` accepted, so Review 2 into `develop` requires the preferred model of ADR-1882 once every device the hub gives gate work also takes the decision (ADR-1932 section 2); until then it requires the base's `review2_model`.
- A later pin of the program fails the record again until its own acceptance passed and its entry names the new capability, digest and run (ADR-021: a gate for every upgrade).
