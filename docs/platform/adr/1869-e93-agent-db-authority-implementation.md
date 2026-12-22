# ADR-1869: E-93 part 1 - the hub keeps one stored decision per open pull request, read only from the Agent DB

Status: Proposed (2026-12-22, pull request #1869). Part 1 of [KONZEPT E-93](../KONZEPT.md#e-93); the later parts are listed in section 4, each a pull request of its own.
It weakens no condition of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) or [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) and changes no behaviour while its switch is off.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Behind the switch `e93_agent_db_authority` (its environments in `src/agent_hub/features.json`) the hub keeps one stored decision per open pull request of the coordinated core repositories in `hub.core_pull_decision`, assessed with the merge executor's rules of the pull request and its hub-wide gates from the Agent DB only, and re-assesses every open pull request in bounded cycles; the conditions of a single merge request are not part of it yet, and the inventory of the GitHub call sites names what the later parts move.

(Numbered after its pull request, `adr/README.md`.)

## 1. Context

- E-93 requires that only the central synchronizer reads GitHub, that the Agent DB is the one source of GitHub data, that every open pull request is re-assessed periodically and on change (point 5), and that the database keeps exactly one stored decision per pull request with the assessed commit, the rule version and every blocker (point 6).
- `develop` already has the central synchronizer of the core repositories (E-83, `agent_hub.pulls`), the kept facts of a head (`hub.core_pull_facts`, built in the reader's job) and the merge assessment that the executor takes from the Agent DB only (`agent_hub.mergepolicy.engine`, ADR-1688).
  It keeps no decision per pull request: the assessment runs per merge request, right before the executor's write, and is not stored.
- Many other paths still read GitHub themselves; [github-call-inventory.md](../github-call-inventory.md) lists them.

## 2. Decision (part 1)

1. **One stored decision per pull request.**
   Hub migration `20261222132748_e93_pull_decision` adds `hub.core_pull_decision`, one row per pull request by `(repo_id, number)`: the head it is for, the head the kept facts named (`assessed_sha`, null when no fresh facts of the head were kept), the verdict in the words of `agent_hub.mergepolicy.contract.VERDICTS` or `ended`, every failing rule in the order of its stage (`blockers`), the policy version the executor pins (`rule_version`, `engine.VERSION`) and the times it read.
   A `merge` must name exactly the head and no blocker (a CHECK).
   The hub does not delete (E-66): the writer holds no DELETE, `hub.keep_row()` keeps every overwritten row, and a pass that changes only the times keeps no version.
2. **The job `evaluation.decide`** (`agent_hub.evaluation.decide`), every 60 s while the switch is on:
   at most 100 open pull requests of the listed, coordinated core repositories per pass, after the cycle's position on the partial index `core_pull_open_number`, so every open pull request is re-assessed in every cycle, without a selection;
   each by one read by its key and the executor's own `inputs_of`, `assess` and `failing`, so the decision applies exactly the executor's rules of the pull request, with no rule set of its own;
   the hub-wide gates of the executor's assessor that refuse every request whatever the pull request come first among the blockers and turn `merge` and `person` into `blocked` (`decide.gates`, from develop's own switches and `engine.keeps_criteria`): `assessment_unavailable` while `merge_executor` is off, and `merge_criteria` while `merge_criteria_hub` is off or the hub has no check of the kept constraints (ADR-1316 D-7);
   missing, stale or failed facts are blockers and never trigger a read (point 4); a failed assessment is `unknown` with `assessment_failed`, a `merge` that names another head or a blocker is `unknown` with `decision_contradictory` (fail closed);
   one write by the key; and at most 100 decisions of pull requests that are no longer open per pass are ended, on the partial index `core_pull_decision_live`.
   Nothing in the job reads GitHub.
3. **The switch** `e93_agent_db_authority`; its value per environment is in `src/agent_hub/features.json`.
   Off, the job reads and writes nothing; no route and no other job reads the table.
4. **Every statement stays within 100 ms** (E-87, ADR-1191): each is a point read or write by a key, or bounded by `LIMIT` on a partial index, in a transaction of its own pull request; `tests/platform/hub/evaluation/test_decide_timing.py` measures each call at 3 000 open and 20 000 closed pull requests.
5. **The inventory** [github-call-inventory.md](../github-call-inventory.md) lists the call sites of GitHub on `develop` and the part that moves each.

## 3. What part 1 does not cover or change

- The decision covers the pull request, not a merge request: the conditions the executor checks per request are not in it - the request's origin (a person's request, a merge order, the hub's own paths, `engine.passes`), the workgroup's own kept constraints while `merge_criteria_hub` is on (ADR-1316 D-7, `engine.HubAssessor.criteria`) and the grant, freeze, scope and pin checks of the executor (ADR-1660).
  A stored `merge` therefore means "the pull request's own rules pass and no hub-wide gate is closed", never "a request would be merged"; part 4 adds these conditions before any consumer treats a stored `merge` as mergeable.
- No consumer reads the decision yet: the executor still assesses every request itself right before its write (ADR-1688), auto-merge, the orchestration and the coordinator decide as before.
- The merge executor is untouched: its look after a write (`merged_at`, `queued`, `dequeue`) still reads GitHub; part 2 replaces it.
- No route of the Agent API is added; part 3 serves the decision.
- No runner, CLI or guest code changes, and no guard blocks a GitHub call yet.

## 4. Later parts

1. **Part 2 - success only through the database (point 8).**
   The reader also keeps the merge commit of a merged pull request and its merge queue entry; the executor confirms a merge only when the synced row shows exactly the pinned head merged, settles a queued request only on the synced queue state, and never repeats a write while the confirmation is missing.
2. **Part 3 - the Agent API serves the decision.**
   Routes for the decision of a pull request and the blocked ones of a repository, declared with their rights and read log, answered from the table within 100 ms, with a contract.
3. **Part 4 - the hub's consumers and remaining readers.**
   First the decision gains the request-level conditions of section 3 (per origin and per workgroup's kept constraints, or a consumer joins them itself from the Agent DB), so a stored `merge` never stands where the executor would refuse on the same data; only then do auto-merge, the orchestration, the coordinator and the executor's pre-write check read the stored decision; `glance`, `coordinator/carry.py`, `coordinator/scope.py`, `centralbuilds`, `dfx_app` and `release/facts.py` read through the synchronizer; it is confirmed that the reads of the facts build (`automerge/hubfacts.py`, `automerge/rules`, `mergepolicy/inputs.py`, `automerge/declared.py`, `coordinator/basemerge.py`, `coordinator/checks.py`) are reached only from the reader's job; an event of the reader re-assesses a pull request at once where one cycle is too slow; the repositories of the overview only get decisions too.
4. **Part 5 - the runner and the shared clients.**
   The runner's reads move to the Agent API, its writes to the hub's central executors; `agent_platform/githubapp.py`, `prwho.py` and `agent_core/github.py` follow.
5. **Part 6 - the CLI.**
   `a38_guard.py`, the coordinator commands and the other CLI call sites read through the Agent API.
6. **Part 7 - enforcement.**
   Once no other reader is left, a guard refuses every GitHub call outside the synchronizer and the central executors.

## 5. Rejected alternatives

- **Rules of its own for the decision:** a second rule set beside the executor's assessment would disagree with it on the same data; part 1 calls the executor's assessment.
- **A trigger on `hub.core_pull` that marks a decision stale:** it would run on every write of the reader also while the switch is off; the cycle re-assesses every open pull request instead.
- **Reading the executor's confirmation from columns nothing fills yet:** a merge could never be confirmed, or a queued request could be settled on a stale row; part 2 first lets the reader keep them.
- **Redirecting the CLI's and the runner's GitHub calls to the hub in one change:** the guard of A38 and the runner would read data nothing fills; parts 5 and 6 move them one path at a time.

## 6. Evidence

- `tests/platform/hub/evaluation/test_decide.py`: off reads and writes nothing; the decision equals the executor's assessment with every blocker; missing, stale, failed and contradictory data block; one write per open pull request; the cycle's position; a failing pull request never stops the pass.
  The hub-wide gates follow the executor's switches, and a closed gate never leaves `merge` or `person`.
- `tests/platform/hub/evaluation/test_decide_db.py`: the job with a real pool on the migrated schema - the stored rows, the verdict CHECK, the gate `merge_criteria`, a history version on a verdict change and none on a pass that changes only the times, and the end of the decision of a closed pull request.
- `tests/platform/hub/evaluation/test_decide_timing.py`: every statement within 100 ms per call, on the partial indexes.
- The table is registered in `storage/bounds.py`, `storage/history.py`, `backup/tables.py` and the schema tests; the switch in `features.json`, `features.py`, the config contract and the feature tests.
