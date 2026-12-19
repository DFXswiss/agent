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

These five are pure: no database, no GitHub call, no clock of its own.

- `store`, `assessors`, `jobs`: the shadow of ADR-1661 step 2. The job `prflow.shadow` runs only while the switch
  `hub_pr_orchestration` is on and the hub is PRD's or a local one (`live.ORCHESTRATED_ENVIRONMENTS`); it reads the
  hub's own tables, plans with the modules above and records the intents in `hub.core_pull_intent`. It writes nothing
  on GitHub itself, tells no device and starts no session.
- `facts`: step 3, the shipped assessor (`FactsAssessor`): the assessment of a head from the hub's own facts of it,
  decided as auto-merge decides.
- `handoff`: step 4. While the switch `hub_pr_merge_handoff` is on as well, a merge request the job has just recorded
  enters the hub's merge queue of ADR-1660 with the origin `coordinator`; the queue's executor revalidates it.
- `live`: step 5. While the switch `hub_pr_live` is on as well, the hub is PRD's (`live.LIVE_ENVIRONMENTS`) and its
  start handed it the call of the agent's one existing GitHub App installation (`dfx-agent`, its own operation scope),
  the job `prflow.live` carries out each recorded GitHub write at most once (a claim before the call, the outcome after
  it), revalidated against the reader's newest row and the assessment of the head right before the call.
"""
