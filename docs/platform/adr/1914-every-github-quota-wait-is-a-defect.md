# ADR-1914: Every wait for a GitHub quota is a defect; the capacity of each credential is measured

Status: Proposed (2026-12-21)

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The owner's rule of 2026-12-21 makes every wait for a GitHub quota a bug.
  The hub measures the consumption of every GitHub credential per hour against the limit GitHub names and shows the margin (`GET /v1/platform/github-capacity`, the agent tool's `github capacity`).
  Every wait it learns of is recorded as a defect: an audit row `github.quota_wait`, a counter in the hub's textfile and a critical alert rule on any increase.
  The target: the peak hour of each credential stays below 60 % of its limit.
  Amends [ADR-1051](1051-github-budget-shared-across-the-executors.md).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's order of 2026-12-21, in the owner's words: "es darf nicht sein dass uns das github kontigent ausbremst, wenn das passiert ist es ein bug".
Its acceptance: no task may ever be slowed by a GitHub quota; any wait for a GitHub quota is a bug; the consumption per hour is measured against the real limit of each credential and the margin is shown; a monitoring signal reports it as a defect whenever an operation still has to wait for a quota.

What existed before this decision:

- The central executors report every ten seconds per identity and resource what they counted, held and held longest per lane (ADR-1051); the hub keeps it per minute (`hub.github_budget_count`).
- `GET /v1/platform/github-budgets` shows only the current window and the holds of the last 15 minutes.
- The alert `agent-hub-github-budget-person-held` fires on a current hold, but no record of the wait remains and nothing counts the waits.
- A runner holds an operation whose GitHub check meets a used-up quota (HOT-52) and reports the earliest end of a session's such waits to the hub (`session_wait` with `cause: github_quota`); the hub shows it as `working/github_wait` and keeps nothing else.

## Decision

### 1. The rule

Every wait for a GitHub quota is a defect, whichever credential, lane or operation it concerns.
A defect is repaired by giving the credential enough margin (spreading the load, another credential, fewer requests), never by hiding the wait.

### 2. The measurement

- The hub adds every budget report up per identity, resource and hour (`hub.github_budget_hour`, migration `20261221141500_github_capacity`), as it does per minute; the migration fills the table once from the minute rows kept since 2026-12-12.
- `GET /v1/platform/github-capacity?hours=<1-168>` (platform admins, default 168) answers per identity and resource every hour and a summary (`agent_hub.github_budgets.capacity`).
- An hour's `used` is the highest consumption GitHub itself named in a window that touched the hour: the limit minus the lowest remaining.
  It counts every consumer of the credential, also requests no executor counted, and it holds for a window of any length.
- An hour's `margin` is that lowest remaining, in requests and as a share of the limit; `counted` and `held` are the requests the executors sent and held per lane, and the held ones are unmet demand.
- The summary names the peak hour, the 95th percentile hour (nearest rank), the margin at the peak, the hours with a hold of the lane `write` or `read`, and whether the peak is above the target (`over_target`).
- The summary is per identity and resource, because GitHub's limit is per resource.
- Every change of the limit GitHub names for an identity and resource is kept (`hub.github_limit_change`, filled once from the minute rows) and listed in the view (`limits`), so a change of an installation's limit is visible over time.
- The agent tool's `github capacity [--hours N]` prints the same answer, so a local agent and the hosted orchestrator have the same action (E-91).
- The route reads at most one row per budget and hour through the index on `hour`, so a request and its statement stay within 100 ms (ADR-1191).

### 3. The target

The peak hour of each credential stays below 60 % of its limit (`capacity.TARGET_SHARE`).
Below that share a burst of the size of the measured peak still finds 40 % of the budget free, so the floors of ADR-1051 never hold a read or a write.
A credential whose summary shows `over_target` needs an action of the operator before it waits.

### 4. The signal

- A budget report that names requests held in a lane is counted in `hub.github_quota_wait` per identity, resource and lane.
- A hold of the lane `write` or `read` - a step a person waits for - also writes one audit row `github.quota_wait` per budget and lane of the report, actor the reporting executor, target `github_budget`/`<identity>.<resource>`, with the requests held and the longest hold in seconds.
- A runner's `session_wait` with `cause: github_quota` that names a new end writes one audit row for the session and its task (lane `operation`, the seconds from the report to that end) and counts in the lane `operation`.
- The hub's textfile carries `agent_hub_github_quota_waits_total` per identity, resource and lane, with a zero line for every lane of each current budget and for `operation`, so the first wait is an increase.
- The alert rule `agent-hub-github-quota-wait` (critical) fires on any increase of the lanes `write`, `read` and `operation` within 15 minutes; its text says that the wait is a defect by the owner's rule.
- The lane `background` is counted and shown as unmet demand but alarms nobody: background work yields to the steps a person waits for by design (ADR-1051 section 3).
- ADR-1191 records its violations the same way, a counter in the textfile and an alert rule per violation without a record table of its own; this signal follows that mechanism and adds the audit row the owner's rule asks for.

### 5. Where it runs

The runners only measure and report, as before (E-76); the hub stores, decides the summary and the defect and carries the signal (E-88).
No row of the new tables is deleted (E-66).

### 6. Gaps

- G1: `session_wait` names neither the operation nor the credential, so the audit row of a session's wait names the session and its task but no operation, identity or resource; carrying them needs a runner change and the runner version rule of E-89.
- G2: No page of the web client shows the capacity yet; a calm page (E-70) with an overview per credential and the hours on a sub-page is a change of its own, and until then the agent tool and the route show it.

## Addendum 2026-12-21: the consumption by endpoint, caller and task

The owner's addition of the same day: the capacity view also shows the consumption by endpoint, by caller and by task, per hour and identity, the share of background work and what the response cache already saved.

### What the executors report

- The client counts every request on the budget of its identity and resource (`quota.Budget.tally`), besides the daemon's meter: by type of work (`quota.CALLER`: an operation type, `keeper`, `outcomes`, `auto_merge`, `auto_merge_attempt`, `ci`, `other`), endpoint (`quota.endpoint_of`, a fixed set without names) and outcome (`quota.OUTCOMES`), and the counted ones per session.
- The report (`POST /v1/device/github-budgets`) carries them per budget as `calls` (at most 500, the largest first) and `session_calls` (at most 200), once the hub's answer named `breakdown: true`.
- A hub that does not name it gets reports without them, because its contract refuses unknown fields; so the hub is released first and no runner version is raised.
- The CI controller sends its own the same way, all of the type `ci`.
- The executors only count and report (E-76); the hub keeps, maps and shows (E-88).

### What the hub keeps

- `hub.github_call_hour` adds the requests up per identity, resource, hour, type, endpoint and outcome; `hub.github_task_hour` the counted ones per identity, resource, hour and task, each session mapped to its task by the hub (migration `20261221151500_github_breakdown`).
- Granularity: per hour, not per minute.
  A row per minute and label would multiply the rows about sixtyfold (an estimated 50 million a year at today's labels against under a million per hour), all kept under E-66, and the view reads hours.
  The minutes of the totals stay in `hub.github_budget_count`.
- The labels are bounded: the types of work are the operation types and five fixed names, the endpoints are `endpoint_of`'s fixed set, the outcomes six; the contract and the tables check their form.

### What the view shows

- `GET /v1/platform/github-capacity/breakdown?identity=<id>&resource=<r>&hours=<1-24>&top=<1-25>` (platform admins; defaults `core`, 24 and 10) and the agent tool's `github capacity --identity <id>` answer per hour and over the window:
  the requests per outcome with `saved` (everything but `counted`) and its share, the top endpoints and callers by counted requests, the top tasks, the counted requests of no task (`untasked`), and the share of the background lane among the counted requests.
- Each statement reads one identity and resource through the primary key's prefix and ranks in the database, so the answer holds at most `top` rows per list and hour (ADR-1191).
- The breakdown covers at most 24 hours: over 168 hours at 300 labels an hour the first, cold read took 271 ms on a work VM, so the week's trend stays with the capacity view.

### Gaps of the addendum

- G3: the hub's own GitHub requests (the pull reader, the merge writer, the DFX App's reads) do not reach these tables; they count on the hub's own guards and are a change of their own.
- G4: Git fetches (`git-upload-pack`) do not count against the REST quota and are left out.

## Consequences

- Every wait for a GitHub quota leaves a record that names who waited and for how long, and the operator is alarmed at once.
- The operator sees per credential how close its peak hour comes to the limit and acts before a wait.
- A report costs one more statement per budget for the hour, and a statement per lane with a hold.
