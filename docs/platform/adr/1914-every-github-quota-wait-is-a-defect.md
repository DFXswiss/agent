# ADR-1914: Every wait for a GitHub quota is a defect; the capacity of each credential is measured

Status: Proposed (2026-12-21)

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The owner's rule of 2026-12-21 makes every wait for a GitHub quota a bug.
  The hub measures the consumption of every GitHub credential per hour against the limit GitHub names and shows the margin (`GET /v1/platform/github-capacity`, the agent tool's `github capacity`).
  The hub's own GitHub clients are measured as well (section 2a).
  Every wait it learns of, in every lane, is recorded as a defect: an audit row `github.quota_wait`, a counter in the hub's textfile and an alert rule on any increase (critical, warning for background work).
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

Every wait for a GitHub quota is a defect, whichever credential, lane or operation it concerns: a central executor's, a client of the hub itself, a session's operation, a step a person waits for and background work alike.
Background work carries auto-merge and the outcomes, so its wait delays a task's merge or outcome as well.
A defect is repaired by giving the credential enough margin (spreading the load, another credential, fewer requests), never by hiding the wait.

### 2. The measurement

- The hub adds every budget report up per identity, resource and hour (`hub.github_budget_hour`, migration `20261221151506_github_capacity`), as it does per minute.
- A report's word (limit, remaining) counts for an hour only while its window touches the hour (its reset lies after the hour's start, `store.touches`): an executor reports every budget it ever saw, also one whose window ended long ago, and that word must not read as consumption of every later hour.
  An older word adds only its counts and holds, and without any it writes no hour row.
  An hour row an older word created keeps its limit only until a word whose window touches the hour arrives (`limit_live`), which replaces it, so the hour shows the limit GitHub lowered within it and that word's remaining.
  Beside that one word an hour and a minute keep the lowest share left of any live word (`share_min`, and in the hour `hub_share_min` of the hub's own clients alone, migration `20261227150750_github_quota_shares`), for `GET /v1/platform/github-quota`.
  Its figures of all identities, the held requests and the identity with the least left, are kept outside the request as well (`hub.github_held_total`, `hub.github_quota_identity`, `hub.github_quota_scarcest`, same migration; the job `github_budgets.quota`).
  The same job also keeps one free share of all identities (migration `20261228161000_github_quota_free`) and how many identities are usable of how many with a live word.
  That free share is the product of the free shares of all identities with a live word, by the rule for the one figure of a subscription ([ADR-091](091-subscriptions-at-a-glance.md) section 3).
  Each factor counts before its rounding and only the product is rounded, so the figure follows from the shares of the rows: 40.2 %, 92.6 %, 98.2 %, 99.6 %, 99.9 % and four times 100 % make 36.4 %.
  One used-up identity makes it 0 %, and an identity without a live word is no factor.
  It is not what is left of all limits added up, not the mean of the shares and not the share of the scarcest identity alone: the first two hide an identity that is nearly used up, and the last one hides every other.
  The sums of the limits and of what is left are kept beside it for information alone.
  It also keeps each identity's current share with its name (`hub.github_quota_row`, migration `20261228173500_github_quota_rows`), and per period the identities it shows in both orders (`hub.github_quota_order`, `hub.github_quota_page`), so neither a request nor the browser sorts them (E-87, E-101).
  A new generation of these orders is written only when one of them changed, and a replaced one stays for five minutes, so all pages of a read are of one order.
  Until when the figures are the current ones is kept as well (`hub.github_quota_phase`): a request selects the state of its moment and works none out.
  From that reset on, and once no pass came for a minute, the answer names no free share and says why (`kept`: `renewing` or `behind`), so an old figure is neither taken for the current one nor for the word that no identity has a live window (`none`).
  Usable is an identity with something left and not below the floor under which an executor holds a read (ADR-1051 section 3); a wait of the background lane alone does not count.
- The table starts empty: the minute rows kept since 2026-12-12 keep no reset, so they cannot tell an ended window's word from a live one and are not copied.
- `GET /v1/platform/github-capacity?hours=<1-168>` (platform admins, default 168) answers per identity and resource every hour and a summary (`agent_hub.github_budgets.capacity`).
- An hour's `used` is the highest consumption GitHub itself named in a window that touched the hour: the limit minus the remaining of that one word, so a limit GitHub raised or lowered within the hour is never set against the remaining of another window.
  It counts every consumer of the credential, also requests no executor counted, and it holds for a window of any length.
- An hour's `margin` is that word's remaining, in requests and as a share of its limit; `counted` and `held` are the requests the executors sent and held per lane, and the held ones are unmet demand.
- The summary names the peak hour, the 95th percentile hour (nearest rank), the margin at the peak, the hours with a hold of the lane `write` or `read`, and whether the peak is above the target (`over_target`).
- The summary is per identity and resource, because GitHub's limit is per resource.
- Every change of the limit GitHub names for an identity and resource is kept (`hub.github_limit_change`) and the newest 50 of the window are listed in the view (`limits`), so a change of an installation's limit is visible over time.
  Only a word of a window that has not ended counts (for the hub's meter only a reading, never a hold alone), so several reporters, one of them idle with an old word, never write rows that alternate every ten seconds.
- The agent tool's `github capacity [--hours N]` prints the same answer, so a local agent and the hosted orchestrator have the same action (E-91).
- The route reads at most one row per budget and hour through the index on `hour`, so a request and its statement stay within the maximum response time of the endpoint ([ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md), measured per ADR-1191).
- The hours, the changes of the limit, the breakdown and the defects of a report's holds are written out of its request (section 2b).

### 2a. The hub's own clients

- The hub uses GitHub credentials of its own: the pull reader (`pulls.github_app.GitHubApp`) or the reader over the DFX App (`dfx_app.reader_app.ReaderApp`), the DFX App provider (`dfx_app.provider.DfxAppProvider`, its mints and the reads of its roles) and the merge writer (`merging.github_writer.AppWriter`).
  So do the reader of the release facts (`release.facts.Reader`, a GraphQL read every 30 seconds) and the organization installation's own client (`github_access._AppHttp`: its token mints and the read of the installed repositories).
- They report no budget to themselves; the readers and the provider guard their quota themselves (`RateGuard`, ADR-1137 section 3), and a throttled reader makes auto-merge wait `read_throttled`; a refused read of the release facts shows only as `facts_missing`.
- Their requests are counted once, by ADR-2032 S0's counter of every request of the hub (`agent_hub.github_calls`, `agent_hub_github_requests_total`), never a second time (the owner's rule of 2026-12-22: one counter per fact).
  Each client names on every request the credential it spends (`github_calls.identified`, the label `identity`).
  The job below takes the requests GitHub counted (`outcome` `counted`) per credential, resource and exit from it as the change since its last pass (`github_calls.Calls.counted_by_budget`, `hub_meter.counted_lanes`); the exit gives the lane, and S0's resource `app` is the App's bucket under `core`.
  So a refusal for GitHub's rate limit, which GitHub does not deduct, counts as no request here either, as in S0.
- Each of them measures into one meter of the hub process (`agent_hub.github_budgets.hub_meter`) only what S0 cannot see: every answer's rate headers (`x-ratelimit-limit`, `-remaining`, `-reset`, `-resource`), GitHub's word.
  Limit, remaining and reset are one answer's and stay together, as an hour keeps the word with the highest consumption (`store._PEAK`): within a window the answer with the most used keeps it, and a `401` names no word of the credential (its headers may be the per-address bucket's).
  Corrected on 2026-12-27 (#3241): what this section called two overlapping windows of one budget are two separate `core` budgets per credential, split by endpoint family.
  A request lowers only its own budget, and the answers of both name `x-ratelimit-resource: core`; only the reset tells them apart.
  Measured with `gh api -i` on 24 endpoints in three passes, the same split each time, with a person's token:
  - budget 1: `GET /repos/{r}/pulls/{n}`, `/pulls`, `/commits/{sha}`, `/compare/...`, `/activity`, `/statuses/{sha}` and `/orgs/{o}`;
  - budget 2: `/commits/{sha}/check-runs`, `/commits/{sha}/status`, `/actions/runs`, `/actions/workflows`, `/issues/{n}/timeline`, `/issues/{n}/comments`, `/pulls/{n}/reviews`, `/pulls/{n}/files`, `/contents/...`, `/rules/branches/...`, `/repos/{r}`, `/git/trees`, `/git/commits`, `/branches/{b}` and `/user`.

  `GET /rate_limit` names budget 1 only.
  Production shows the same picture for the installation: at 10:01 UTC the executors reported `core` with 3,551 left (reset 10:22:12) and with 7,652 left (reset 11:00:57) at the same time.
  The reset of one and the same window differs by one second between answers.
  The meter behaves as before: while the kept word's window is live, a word of another window, earlier or later, replaces it only when that window is live too and shows more used, or as much with a higher limit; once the kept word's window ended, a later window replaces it and an earlier one changes nothing.
  So its one word per resource is that of the budget with the most used.
  Beside it the meter keeps, for each hour since its last pass, the answer of a live window that left the lowest share (`hub_meter.Low`), and the pass writes that share into the hour the answer came in.
  So a quota used up between two passes stays 0 in the chart, also when a write fails and another word replaces the zero before the next one.
  Every request its guard refused (`throttled`) or GitHub refused for its rate limit (`rate_limited`, a `403`/`429` naming it, a GraphQL `RATE_LIMITED`) is a held one with the seconds of the wait.
- The lanes follow the job a request is for: the readers, the provider and the installation's client are `read`, the merge writer is `write`.
- The identity is the bucket GitHub's answer names, in the form of the executors' reports: an answer to a request with an installation token counts for the installation (`installation:<id>`), an answer to a request with the App's JWT - every token mint and the provider's reads of `GET /app...` - for the App's own bucket (`app:<id>`).
  So the two buckets never mix in one budget's `used`, margin and peak share, and the installation's limit never flips between them.
- The job `github_budgets.hub_meter` writes the meter every 10 seconds in one transaction into the hour and the limit changes (`store.record_hub`), and every hold into the signal of section 4 with `source: hub`.
- It never writes the minute rows (`hub.github_budget_count`) or a device's word: those make the executors' view, from which the hub hands the executors the floors of their lanes (ADR-1051 section 3), the budget gauges and `GET /v1/platform/github-budgets`; the hub's own requests must not change them.
  GitHub's remaining in an executor's word already shows every consumer of a shared installation, the hub included.
- So the hub's installations appear in `GET /v1/platform/github-capacity` beside the executors' identities, and an installation that both use is one hour row with both their counts.
- No runner changes; the clients run in the hub's jobs, never in an Agent API request, and the job's statements are the report's own statements by key (ADR-1191).

### 2b. The fold out of the request

- The request of a report (`POST /v1/device/github-budgets`, `store.record`) writes only what ADR-1051 wrote - each budget's word, the minutes and the windows' sessions, the latter two in one statement each for all budgets - and, when the fold needs any of its budgets, those budgets in one row of `hub.github_budget_report` (their words, figures and breakdown in a compact list).
- The fold needs a budget that counted or held requests or carries a breakdown, or whose word the hours do not have yet: the device's first word on it, another limit in the device's window, a new window, a lower remaining, a lower share left than the hour has so far or the device's first report in the hour.
  `store._needed` reads it against the device's previous words and the hour's lowest share, both from one statement.
  A report of idle budgets keeps no row when the merged word of each (`store._merged_word`) equals the device's word before it, the hour has its share already and the device reported in this hour already.
  An idle budget whose reporter names an earlier window that is still live and shows more used than the device's word is kept with every such report until that window ends, so the kept reports stay bounded by that window.
  A kept budget carries its merged word with its own counts (`store._merged_word`): in the device's window, of the device's word and its own, the one that shows the most used, of equally used ones the one GitHub gave later; for a newer window its own word.
  For an earlier window that is still live and shows more used, or as much with a higher limit, it carries its own word, although the device's word stays at the later window (`WORD_UPSERT`); for an earlier window that ended or shows no more used, the device's word itself.
  One device can carry two reporters of a budget, and the one that is kept first in an hour then names the newest window and the lowest remaining GitHub named to the device, also when the other reports them only later and is not kept, and also when the first is an idle reporter with the word of an ended window.
- The job `github_budgets.fold` runs every second (`jobs.FOLD_SECONDS`) and folds the oldest reports not folded yet, each as of its receipt, then deletes their rows in the same transaction (`store.fold`, `store.FOLDED`).
  It writes the hours, the changes of the limit, the breakdown (`hub.github_call_hour`, `hub.github_task_hour`) and the defect signal of section 4 (the counter and an audit row per budget and lane, actor the reporting device).
- A pass gathers all its reports first and writes them in one statement per kind, its keys sorted, in a fixed order - the hours, the changes of the limit, the breakdown, the wait counters, the audit rows last (`store._Pass`); the hub's meter (section 2a) writes through the same order.
  So every pass takes its row locks in one order and takes the global audit lock (`append_audits`) only after every other lock, held until its commit (the lock order of ADR-1452), and a fold pass never waits for a row while it holds that lock.
- A step of a pass takes at most 8 reports (`store.FOLD_MAX_REPORTS`) and at most a work of 250 (`store.FOLD_MAX_WEIGHT`, counted in budgets, held lanes, labels and session counts), a quarter of the earlier 32 and 1,000, in one transaction; it always folds one report at least.
  So each step deletes and writes little, and its commit and its hold of the audit lock stay short, for each step and each statement to stay within the maximum response time (ADR-1191, M70).
  Since 2026-12-31 a pass repeats its steps until no report is left, at most for 5 seconds, and no step waits long for the audit lock ([ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 5); what this section says of a pass and its transaction holds for each step.
- The fold, with the route whose reports it folds, is the violation V65 of `hub-call-inventory.md`: on the 1-core work VM, serially under coverage, single `COMMIT`s of a pass took 104.8 to 194.0 ms in four of fourteen runs since the delete, against a median `COMMIT` under 1 ms.
  That these are stalls of the work VM's disk is a hypothesis, not proven; the open measurement is the fold timing file on a CI timing runner, and no bound was raised for it.
- The fold keeps up by the rate of its steps and not by its interval, while each active executor sends one report every 10 seconds (0.1 a second):
  - a report of production's shape (about a dozen budgets, 3 held lanes, 36 labels, 12 session counts) weighs about 63, so a step folds three;
  - a busy report (360 labels, weight about 390) or one at the contract's maximum (weight 856) is folded alone;
  - eight small reports (weight up to 31 each) go to one step.
  - The measured rates stand in [ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 5; a backlog delays only the capacity view, the breakdown and the counter, never a request, and raising the bounds of a step needs a new measurement (V65).
- A pass deletes the reports it folded in the transaction that wrote what they held, the owner's explicit exception to [KONZEPT E-66](../KONZEPT.md#e-66) of 2026-12-22 for exactly these rows (gap G6, [KONZEPT part D](../KONZEPT.md#d-offen)): a folded report is never folded again, and a failed pass rolls back its writes and its delete alike, so the next one takes the same reports.
  The table therefore holds only the reports of the last seconds, read through its primary key.
- The capacity view, the breakdown and the counter lag a report by the seconds until its fold.
- Measured as one report at the contract's maximum that wrote everything itself, single requests took up to 151 ms on a work VM of one core, so the request keeps only the work it did before (hub-call-inventory.md V65).

### 3. The target

The peak hour of each credential stays below 60 % of its limit (`capacity.TARGET_SHARE`).
Below that share a burst of the size of the measured peak still finds 40 % of the budget free, so the floors of ADR-1051 never hold a read or a write.
A credential whose summary shows `over_target` needs an action of the operator before it waits.

### 4. The signal

- A budget report that names requests held in a lane is counted in `hub.github_quota_wait` per identity, resource and lane, by the fold of the report (section 2b).
- Every such hold, in every lane, also writes one audit row `github.quota_wait` per budget and lane of the report, actor the reporting executor, target `github_budget`/`<identity>.<resource>`, with the requests held and the longest hold in seconds (`source: budget`).
- A hold of the hub's own clients (section 2a) is counted and audited the same way, actor `hub` (`source: hub`).
- A runner's `session_wait` with `cause: github_quota` that names a new end writes one audit row for the session and its task (lane `operation`, the seconds from the report to that end) and counts in the lane `operation`.
- The hub's textfile carries `agent_hub_github_quota_waits_total` per identity, resource and lane, with a zero line for every lane of each current budget, of each identity the hub's meter measured and for `operation`, so the first wait is an increase.
- The alert rule `agent-hub-github-quota-wait` (critical) fires on any increase of the lanes `write`, `read` and `operation` within 15 minutes; its text says that the wait is a defect by the owner's rule.
- The alert rule `agent-hub-github-quota-wait-background` (warning) fires on any increase of the lane `background`: background work yields to the steps a person waits for by design (ADR-1051 section 3), so its wait is less urgent, but it is a defect as well (section 1).
- The two rules replace the gauge rule `agent-hub-github-budget-person-held` of ADR-1051, which fired on the same holds of a read or a write: one hold raises one critical alert, never two.
  The gauge `agent_hub_github_budget_held` stays for the view.
- ADR-1191 records its violations the same way, a counter in the textfile and an alert rule per violation without a record table of its own; this signal follows that mechanism and adds the audit row the owner's rule asks for.

### 5. Where it runs

The runners only measure and report, as before (E-76); the hub stores, decides the summary and the defect and carries the signal (E-88).
No row of the new tables is deleted (E-66), except a folded report of `hub.github_budget_report` by the fold that folded it (section 2b, gap G6: the owner's exception of 2026-12-22).

### 6. Gaps

- G1: `session_wait` names neither the operation nor the credential, so the audit row of a session's wait names the session and its task but no operation, identity or resource; carrying them needs a runner change and the runner version rule of E-89.
- G2: Since 2026-12-27 the organization's page shows a platform admin the share of the `core` quota left over time (`GET /v1/platform/github-quota`, 06-web.md section 4.0).
  It opens with the product of the free shares of all identities (section 2) as a large figure and one row per identity, in the order the hub keeps (`GET /v1/platform/github-quota/identities` for all of them).
  No page of the web client shows the capacity per hour yet; a calm page (E-70) with an overview per credential and the hours on a sub-page is a change of its own, and until then the agent tool and the route show it.
- G5: closed by #2801 (corrected by #3056, before: no start of the hub registered a writer and its writes were not measured).
  The hub's start registers the writer of the pull request flow (`prflow.ready_writer.register`), and every request of it goes through the shared provider (`dfx_app.provider`), which gives GitHub's rate headers and each hold to the hub's meter.
  A hold of such a write is counted in the meter's lane `read`, as every hold of that provider is.

## Addendum 2026-12-21: the consumption by endpoint, caller and task

The owner's addition of the same day: the capacity view also shows the consumption by endpoint, by caller and by task, per hour and identity, the share of background work and what the response cache already saved.

### What the executors report

- The client counts every request on the budget of its identity and resource (`quota.Budget.tally`), besides the daemon's meter: by type of work (`quota.CALLER`: an operation type, `keeper`, `outcomes`, `auto_merge`, `auto_merge_attempt`, `ci`, `other`), endpoint (`quota.endpoint_of`, a fixed set without names) and outcome (`quota.OUTCOMES`), and the counted ones per session.
- The report (`POST /v1/device/github-budgets`) carries them per budget as `calls` and `session_calls`, once the hub's answer named `breakdown: true`: at most 400 labels and 200 session counts in all budgets of the report together; the hub refuses a report with more.
  The executor neither orders nor picks them (E-76, ADR-820): it sends them in the order it counted them, cuts at the bound and carries the rest on its budget to the next report, so nothing is dropped; the hub ranks.
  The job `github_budgets.fold` writes them in one statement each per report (section 2b), and at that number its pass stays within the default maximum response time of 500 ms (ADR-4525; a statement of 3,200 labels took 126 ms on a work VM); production reports about a dozen budgets with a few dozen labels each, so the maximum is not reached there.
- A hub that does not name it gets reports without them, because its contract refuses unknown fields; until then every collect drops them, so the first report that carries them names only its own interval.
- The runner carries out something an older one does not, so `RUNNER_VERSION` rises by one with a reason of the kind `rule`, as one raise file `ADR-1914.json` in `src/agent_runner/runner_raises/` and `src/agent_hub/runner_raises/` (ADR-1299 amendment of 2026-12-22, CONTRIBUTING.md).
  `MINIMUM` stays, because the hub needs nothing from it: an older runner simply sends no breakdown, and the order of a release is unchanged.
- The CI controller sends its own the same way, all of the type `ci`.
- The executors only count and report (E-76); the hub keeps, maps and shows (E-88).

### What the hub keeps

- `hub.github_call_hour` adds the requests up per identity, resource, hour, type, endpoint and outcome; `hub.github_task_hour` the counted ones per identity, resource, hour and task, each session mapped to its task by the hub (migration `20261221151507_github_breakdown`).
- Granularity: per hour, not per minute.
  A row per minute and label would multiply the rows about sixtyfold (an estimated 50 million a year at today's labels against under a million per hour), all kept under E-66, and the view reads hours.
  The minutes of the totals stay in `hub.github_budget_count`.
- The labels are bounded: the types of work are the operation types and five fixed names, the endpoints are `endpoint_of`'s fixed set, the outcomes six; the contract and the tables check their form.

### What the view shows

- `GET /v1/platform/github-capacity/breakdown?identity=<id>&resource=<r>&hours=<1-24>&top=<1-25>` (platform admins; defaults `core`, 24 and 10) and the agent tool's `github capacity --identity <id>` answer per hour and over the window:
  the requests per outcome with `saved` (everything but `counted`) and its share, the top endpoints and callers by counted requests, the top tasks, the counted requests of no task (`untasked`), and the share of the background lane among the counted requests.
- Each statement reads one identity and resource through the primary key's prefix and ranks in the database, so the answer holds at most `top` rows per list and hour (ADR-1191).
- The breakdown covers at most 24 hours: over 168 hours at 300 labels an hour the first, cold read took 271 ms on a work VM, so the week's trend stays with the capacity view.
  That overrun of earlier code makes the route the violation V63 of `hub-call-inventory.md`, although every request of the 24-hour cap stays within the maximum response time of the endpoint on the work VM ([ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md)); it stays one until a run of CI measures it within that maximum.

### Gaps of the addendum

- G3 (closed on 2026-12-26 for endpoint and caller, #3054): the hub's own GitHub requests (section 2a) are broken down in `hub.github_call_hour` beside the executors'.
  One pass writes at most `hub_meter.CALLS_PER_PASS` 100 rows, the most requested first; the rest stays in the hub's counter for the next passes.
  The source is the one counter of the hub's requests, ADR-2032 S0's (`github_calls.Calls.told_by_caller`), so nothing is counted a second time; the hub has its own fixed endpoint set there (`github_calls.endpoint_of`).
  The job `github_budgets.hub_meter` adds what came since its last pass every 10 seconds, in the transaction it writes anyway; no request path runs a statement for it, and the table and its constraints stay as they are.
  The type of a caller of the hub begins with `hub.` (`github_calls.kind_of`): `hub.<job>` for a job, for example `hub.pulls.read`, `hub.signal.<area>`, `hub.thread.<name>` and `hub.task.<name>` for other work, `hub.none` without an owner; so it never equals a type of an executor.
  Since 2026-12-27 the builds of merge facts also carry why they ran: `hub.pulls.read.<trigger>` and `hub.pulls.ready.<trigger>` ([ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md), "What a build cost and why it ran"); all requests of such a job are the sum of `hub.<job>` and of every type that begins with `hub.<job>.`.
  Kept are the outcomes `counted` and `not_modified`; a refusal for the rate limit and a request without an answer have no outcome in the table and stay in the textfile counter alone, and so does a request without a named credential.
  A restart of the hub loses at most the last 10 seconds.
  Still open: the hub's requests name no task, so they count as `untasked`.
- G4: Git fetches (`git-upload-pack`) do not count against the REST quota and are left out.
- G6 (decided): kept forever, every folded report of `hub.github_budget_report` would be a copy of what the fold wrote, which the bound rule of `agent_hub.storage.bounds` does not allow (Consequences).
  The owner decided on 2026-12-22 (option 1): the fold deletes each report row in the same transaction that folds it, an explicit exception to [KONZEPT E-66](../KONZEPT.md#e-66) for exactly these rows, recorded in [KONZEPT part D](../KONZEPT.md#d-offen) (`agent_hub.storage.history.EXEMPT`, class `owner-exception`).
  No other row of any table is covered by it; the tests `test_the_request_keeps_the_report_and_the_job_folds_it_once` and `test_a_failed_pass_neither_folds_nor_deletes_its_reports` (`tests/platform/hub/monitoring/test_github_capacity.py`) hold it.

## Consequences

- Every wait for a GitHub quota leaves a record that names who waited and for how long, and the operator is alarmed at once.
- The operator sees per credential how close its peak hour comes to the limit and acts before a wait.
- A report's request costs what it cost before (the words, the minutes and the windows), one read of the device's previous words and, when the fold needs it, one insert of the kept report; the job `github_budgets.fold` writes the rest within a second, one statement per kind for all reports of a pass and one append of the audit rows of their holds, last (section 2b, V65).
- `hub.github_budget_report` holds only the reports not folded yet: the fold deletes each row in the transaction that folds it (gap G6, the owner's exception to E-66 of 2026-12-22).
  A row of production's shape (about a dozen budgets with a few dozen labels) takes 1.9 KB stored, a busy one (360 labels) 8.1 KB, one at the contract's maximum 16.9 KB.
  At 1,000 to 2,400 GitHub operations an hour (the DFX workgroup's operation journal), 3 to 7 operations fall into each 10-second report of an active executor, so nearly every report is kept for its fold: about 8,640 rows a day per executor, which kept forever would take 16 to 70 MB a day and 6 to 26 GB a year per executor.
  Every such row is a copy of what the fold wrote into the hours, the breakdown and the defect signal, which the bound rule of `agent_hub.storage.bounds` does not allow; so the fold deletes it, and what it held stays in those tables.
- The hub's job writes its own clients' figures every 10 seconds with the same statements, one transaction per pass.
