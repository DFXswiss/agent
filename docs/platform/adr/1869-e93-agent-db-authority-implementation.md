# ADR-1869: E-93 Agent DB authority implementation

- **Date:** 2026-12-19
- **Status:** draft (pull request #1869)
- **KONZEPT:** [E-93](../KONZEPT.md#e-93) — only the central synchronizer reads GitHub; the Agent database is the sole source of GitHub data
- **Depends on:** #1862 (E-93 concept, merged)

## Decision

Implement KONZEPT E-93 across the platform in one implementation pull request:

1. **Inventory** every GitHub read and write path across hub, runner, guest, CLI into `docs/platform/github-call-inventory.md`.
2. **Extend central sync** coverage beyond the existing core-repo pull reader to every GitHub fact the platform needs.
3. **Create per-head decision table** `hub.core_pull_decision`: one persisted, consistent decision per pull request head with rule version and all blockers.
4. **Add periodic full evaluation** of all open PRs (`agent_hub.evaluation`), reading only the Agent DB.
5. **Add starvation tracking** with the constants: 108 candidates, old 5/pass, stale after 600 s.
6. **Add E-93 guard** (`agent_hub.e93_guard`): runtime enforcement that non-sync paths cannot access GitHub.
7. **Add feature switch** `e93_agent_db_authority`: dev on, stg/prd off until verified warm.
8. **Preserve** every existing protection: required approval, signer, review, guard, migration and merge protections.

## Scope

### What this PR implements

- Inventory document (`github-call-inventory.md`)
- DB migration: `hub.core_pull_decision`, `hub.core_repo_evaluation`, `hub.core_pull_starvation`, `hub.core_pull_evaluation`
- Feature switch `e93_agent_db_authority` in `features.json`
- Evaluation module (`agent_hub.evaluation`): periodic full evaluation job
- E-93 guard module (`agent_hub.e93_guard`): runtime access control
- Tests: evaluation unit tests, guard tests, E-93 integration tests

### What stays for follow-up PRs

- Moving runner GitHub call sites to the hub (P1–P12 coordination packages; listed in the inventory)
- Moving CLI GitHub call sites through the Agent API
- Actual runtime wiring of the guard into the GitHub App client
- Removing the runner's `github/` module tree
- Volume test with production-like data

### Coordination with existing work

- #1778 (nonprod containment): E-93 subsumes its scope — the Agent DB stores organization scope
- #1783 (merge scope by organization): E-93 reads scope from Agent DB
- #1822 (pr merge on demand): E-93 keeps merge command but reads from DB
- #1866 (webhooks delivery lock): E-93 central sync is sole webhook consumer

## Evidence

- Light consistency tests added to `tests/platform/light-consistency.json`
- Evaluation module verifies no import of GitHub client modules
- Guard module tested for activation, caller checking, and wrapping
- Feature switch off in stg and prd

## Rejected alternatives

- Staged exception list: rejected — all of E-93 implemented in one PR
- Disabled-only solution: rejected — must work when switch is on
- Separate follow-up PRs for each consumer: rejected — architectural framework in one PR, detailed moves in follow-ups