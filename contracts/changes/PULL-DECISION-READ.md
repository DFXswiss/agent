# PULL-DECISION-READ – the stored decision in the answer of one pull request

The stored decision of a pull request of a core repository (`hub.core_pull_decision`, [ADR-1869](../../docs/platform/adr/1869-e93-agent-db-authority-implementation.md) part 1) is served by the Agent API, as [docs/platform/pull-request-records.md](../../docs/platform/pull-request-records.md) section "The Agent API" plans it.

Additive contract change (ADR-027 section 3) behind the feature switch `pull_decision_read` (`src/agent_hub/features.json`, ADR-906 section 11), which acts only while `e93_agent_db_authority` is on as well.
While either is off the hub answers and reads exactly as before.

## API

- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`api/pull.response.json`): the new optional field `decision`, present only while both switches are on.
- It is null when no decision is stored, else `{head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at, facts_built_at, source_changed_at, on_head, covers}`.
- `verdict` is the stored word (`merge`, `person`, `wait`, `blocked`, `unknown`, `ended`); no word is added or renamed.
- `blockers` holds every stored code in stored order.
- `on_head` is true only when `head_sha` is the `head_sha` of the same answer: it says only that the stored head is the answer's head, not how fresh the decision is; the job assesses at most 100 open pull requests per pass of 60 s, so a complete cycle can take several passes; `assessed_at` gives the time of the assessment.
- `covers` is always `pull_request_rules`: the decision covers the pull request's own rules and the hub-wide gates.
- A stored `merge` means that the pull request's own rules pass and no hub-wide gate is closed (ADR-1869 section 3), never that it can merge: the conditions of one merge request (origin, the workgroup's kept constraints, grant, freeze, scope, pin) are not in it.
- The route keeps its right (`org:member`), its read log (`read.org.pull`) and its answers to a stranger (`404 not_found`).
- `GET /v1/config`: `features.pull_decision_read` (`api/config.response.json`).

## Hub

- The route's one statement joins the decision by the primary key `(repo_id, number)` (`agent_hub.pulls.read.PULL_DECISION`); with either switch off it runs `PULL` unchanged.
- The routes read with the writer role, which holds `SELECT` on `hub.core_pull_decision` (migration `20261222132748_e93_pull_decision`); no migration.
- Its timing is entry M-PR2298 of `docs/platform/hub-call-inventory.md`.
- Tests: `tests/platform/hub/pulls/routes/test_pull_decision.py`, the timing in `tests/platform/hub/pulls/routes/test_pulls_read_timing.py`.

## Clients

- No client reads the field yet.
