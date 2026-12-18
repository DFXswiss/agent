"""The hub's own pull request orchestration for the hub-only merge (ADR-1661).

The package is the event and coordination adapter between what GitHub tells the hub and what the hub does about it.
It owns neither the policy assessment of a head (the decision engine) nor the merge itself (the single merge
executor): it consumes the one and hands intents to the other.

- `triggers`: every GitHub comment, label, bot record and event that carries authority today, and what each one is
  once a repository is migrated: no command authority, evidence only after validation, holds only restrict.
- `events`: the fold of webhook deliveries and reconciliation snapshots into one view per pull request, robust
  against duplicate, out-of-order, lost and hostile input.
- `routes`: the release chain of a repository from its listed branches (`agent_hub.pulls.core_repos`), so repositories
  without `staging` and an internal repository that works on `main` only follow their own path.
- `plan`: the pure planner that turns one view and one assessment into idempotent intents - review orders, CI
  dispatch, its recovery after `CI_WAIT_SECONDS`, cancellation, Ready, draft holds, release routing, the
  explaining status and the merge request handed to the executor.
- `writepath`: the policy of the employee write path: a Triage employee creates a signed draft and updates a feature
  branch through the Agent, never with a write token of their own and never on a protected ref.

Everything here is pure: no database, no GitHub call, no clock of its own. Nothing calls it yet; the hub reaches it
only through the switch `hub_pr_orchestration` once the shadow comparison of ADR-1661 section 6 shows parity.
"""
