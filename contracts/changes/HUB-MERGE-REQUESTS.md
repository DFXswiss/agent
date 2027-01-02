# HUB-MERGE-REQUESTS – the clients of merge requests, merge grants and the merge freeze

ADR-027 section 3 (additive).
The routes, rights, tables, audit, JSON schemas and the switch `merge_requests` are those of ADR-1660 (pull request #1660, part 2 of the hub-only merge series), which owns them.
This file names what the web client and the agent tool (part 4, pull request #1659) read and send, and what is still open.
The hub's contract is contracts/changes/ADR-1660.md; where it decides a name or a form differently, it wins, and #1660 brought the clients in line with it.

## What the clients do and do not do

- The web client and the agent tool call the Agent API only (`/v1/...` of the hub, signed as every other call).
- They never call GitHub, never read a pull request at GitHub, and never offer a GitHub merge, approval, label or command.
- They decide nothing: every state, reason and right is the hub's answer, shown as the hub sent it (KONZEPT E-58).
- A control a person may not use is not shown; the hub refuses it again whatever a client shows.
- Everything is behind the switch `merge_requests` of ADR-1660 (`features.merge_requests` of `GET /v1/config`); a hub that names no such switch is read as off.
- A session never asks for a merge, never sets or revokes a grant and never freezes: ADR-1660 refuses the routes to an agent acting as a session (`modes.choice.session_agent`).
- The user's hosted orchestrator acts for its user there, like the user's local agents (ADR-1528, ADR-1750): the agent tool in session mode refuses none of these commands and leaves the decision to the hub.

## The card "Merge by the hub" of the web client

- The card says what the hub does and offers no control that asks for a merge: no confirmation of a merge, no button for one, no word of a request that is missing.
- It shows one line of state: the hub merges once every condition holds, the merge waits in its queue, runs, happened (with `merged_at`), or ended at this head with its reason and what happens next.
- It shows the conditions of the merge as the tree of the hub (below) while the pull request is open: how many of the points hold and which do not, one segment per point, and every point with what lies under it.
- The approval of a person is a condition only of a release into `main`: for DFXswiss/agent the card points to the production release of the page (ADR-1821), for another repository a person with write access, or an admin of the organization while the workgroup is not archived, approves the shown head there, which sends `POST /v1/workgroups/{wg}/merge-requests` for exactly that target.
- It reads the pull request, its tree and the list of the workgroup again at once on each live frame `pulls` of the organization, after a reconnect of the live stream and when the page becomes visible again (KONZEPT E-105), one read at a time.
  Every 30 seconds while the pull request is open, no merge waits or runs and the page is visible it reads them once more, only as the net for a lost frame.
- It shows the tree only while `head_sha` and `base` of the tree are those of the pull request it shows.
  After a new head or another base it says that the conditions are being read, or that they could not be read, and shows nothing of the head or base before.

## The tree of the merge conditions

- `GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions` (`wg:read`, switch `merge_requests`) answers every condition of the hub's merge of the pull request at its current head: at most three levels, at most ten entries per level.
- The points of the first level follow the stage: a pull request into `develop`, a release into `staging` or `main`, or a direct change of `main`.
- An entry has a `state`: `met`, `open`, `running`, `unknown` or `not_needed`; a group is met only when everything under it is met or not needed, and `found` of a group says how many entries are.
- The state of a rule is the outcome the hub's stored decision of exactly this head and base kept (`hub.core_pull_decision.rules`, ADR-1869); without such a decision `judged` is false and no rule is met.
- What the hub's own rows hold comes from them as they are now, also without such a decision: whether the pull request is open and a draft, its base, the conflict, the merge blockers and the checks.
- What was judged or built for another base counts for nothing, as what is of another head: a pull request moved to another base shows neither the stage and the rules of the decision before nor its view, its approvals, its merge commit's checks or a merge request into the old base, only what the hub's own rows and the name of the new base answer, until a decision on facts built for the new base.
  A decision made meanwhile on the facts of the old base, also fresh ones, stores a view without a time of facts, so the page shows nothing of them; that decision itself and the merge are unchanged by it.
  The same holds when the view could not be built and the facts are not known to be of the new base.
- What only the kept facts hold comes from one view the hub's background stored with its decision (`hub.core_pull_decision.shown_rules`, KONZEPT E-101): the outcomes on the newest facts of exactly this head and base, and the flag that the hub reads these facts again.
  With that flag the entry has `refreshing` true, keeps its finding, and is `running` where the outcome would be met or not needed, so an outdated value never stands as a met condition; the approvals say how many these facts counted (`approvals_read`) and are not judged.
  `facts_built_at` is the stored time of these facts (null: the hub never read any of this head for this base) and `facts_outdated` the stored flag; the client always shows this time.
  The background turns the flag when the facts can no longer decide, for every open pull request and not only when the job decides it again: when they reach 600 s, and when a change of the pull request or its checks, a failed build or a repository that cannot be read outdates them.
  The hub knows when the facts of each view reach 600 s: it reads these times before the first step of its process, and every later view adds its own when it is stored.
  After each single step, a look, a decision or a statement, it compares them with the clock, and when a view reached its time meanwhile, the look that marks it begins before the next step, or together with that step when a look ran right before it, at the earliest 0.05 s after the last look began.
  These 0.05 s hold within a pass alone: a pass that an event begins while a view is past its time looks at once.
  So the mark comes at most the greater of 0.05 s plus the longest step and 0.25 s plus the wait for a worker after that time, plus the look that sets it: below one second while a step and a look take at most 0.45 s each and that wait at most 0.25 s, which nothing enforces.
  The hub logs a look whose marks came more than a second late, measured from the first age it knew; a view whose age it did not know is not measured.
  What an event names while a pass runs waits for the step or look that runs and one look more, and for what other events named before it, however many views reach their time.
  After an event that outdated facts it waits, besides what runs, for the look at every view, the step that restores views and a second look, which runs when a view reached its time meanwhile or the last look began 0.5 s ago: at most 1.35 s while each takes at most 0.45 s.
  The same holds for an event that comes during the look of the pass over the open pull requests, once in 60 s.
  After a change, a failed build or an unreadable repository the look begins at most 0.25 s later, or, while a pass runs, before its next decision that no event named, or right after its last step.
  Between decisions that events named it begins once the last look is 0.5 s ago.
  A look that fails is repeated 0.25 s after it began, then after twice as long each time, at most 5 s; the first read of the times likewise, and no event brings either forward.
  After a lost wake it begins within 60 s, and after a restart of the hub with the first pass of its process.
  Until then the answer may still call these facts current, while the merge itself refuses them at once.
  A reconciliation that finds a repository readable again or a moved base begins it right after the commit of its first page, whatever its other pages take and also when they fail.
  The flag turns off with the next decision on newer facts, or on the same ones once their repository can be read again and the decision itself would take them: not while GitHub still computes the merge state.
  The entry `fresh_facts` is `running` while the flag is set.
  Every event that changes what the view would say names its pull request to the job after its commit, and the job decides it at once: a build of its facts that was kept or failed, a change of it or its checks, a review record, its end and its reopening.
  When what is shown changed, the hub sends the live frame `pulls` of the organization after the commit, so an open page reads the change in under one second after the event (KONZEPT E-105); a decision that says the same sends nothing.
  An event that concerns every pull request of a repository turns the flags of all its views in batches of 100, each told at once; the decisions follow one after the other, each told within 0.25 s of its own.
- Stored with the view and only read by the request: the outcome and word of every rule, each check the passed rule of all checks excused (its kind, GitHub ID, status and conclusion with the finding shown), the number of approvals and, with the flag, the entries of the workgroup's green checks and approvals.
  For these the request compares no age and no time; it finds an excused check by these four values, so one that changed since shows its own state.
  The view names every excused check, without a bound.
- Stored with the view as well, each as its state and finding: Review 1, Review 2, the reviews of a release as one entry of both together, and the merge blockers of a review that is missing.
  The background takes them from the review columns of the head while the switch `records_decide` is on, with the time it read them, which is the `read_at` of these entries.
  A new review record begins the job's next pass at once with its pull request, so the entries follow within that pass; a record of a pull request that is not open any more changes these entries of its kept view alone.
  Before the first decision of a head the entries of its reviews are `unknown` with `never_read`.
  When a pull request ends, the background stores its view with the flag, so one opened again at the same head shows nothing old as current before its next decision, and the rules of an ended decision count for no open pull request; one that is not open shows the view from before the last reading.
  That such a pull request shows its last state says the stored `state` of the answer (`closed` or `merged`), with the time of the facts; the client says so beside this time.
  The request gives each stored outcome its `state` and finding by a fixed table, for example `running` for a rule that failed with the word `pending`.
  Without a stored view of this head and base the request takes the decision's own rules where that judged fresh facts, excuses no check, and the approvals a link asks for are `unknown`.
- Put together by the request from the hub's rows of now, and by nothing stored:
  - the groups with their state and how many entries hold, `done`, how many checks passed of those that count, the order of the checks, and which entries stand for more than ten;
  - the stage by the name of the base alone, while neither the view nor the decision of this head names one;
  - whether the pull request is open, a draft and in conflict, the merge blockers its review records name, and the state of each check that is not excused;
  - whether the pull request or a check of GitHub's merge commit changed after the decision, which takes a passed rule on the checks or the conflict back to `facts_waiting`;
  - the workgroup's constraints by the executor's own check, which also asks whether the facts are fresh; its answer on the green checks and approvals counts only while the view is not read again;
  - a link's extra conditions: its approvals, the stored number against the setting of now, its named checks and the minutes left of its quiet time;
  - why a required check has not started, how long a check runs and usually takes, and what a person's merge order lifts;
  - the entries of the hub itself: the freeze, the fresh facts, the commit and the policy of the decision, the assessor, the queue of the base, the last merge request, the approval and what the coordinator does.
- The client works out no state and shows `done` as the hub counted it.
  It names at most four points that are not done and says how many more there are, picks the finding that holds a group, and marks a row whose state differs from the answer before.
- `refreshing` of a group is always false: its own flag would have to be worked out in the request.
- For a head the hub has no facts of, the view holds what the names of the branches and the hub's approval policy answer alone: whether the head branch may be released into the base, and that the base asks for no reviews.
  Which bases a repository allows for its other pull requests stands in its trusted configuration, which comes with the facts, so that stays `unknown`.
- `unknown` with `never_read` stays for what the hub never read for this head and base; facts of another head or base are never shown.
- The fields `refreshing`, `facts_built_at` and `facts_outdated` are additive; a client that does not know them shows such an entry as `running`.
- While the pull request or one of its checks changed after that decision, a passed rule that rests on the checks (all checks, the guard, the release gate, the migrations) is `running` with `facts_waiting`, and so is the conflict until GitHub's answer for the current base is known; a conflict the hub's row names for the current base is `open`.
- A failed rule of the conflict is `unknown` with `conflict_unjudged` unless GitHub's answer for the current base is a conflict.
- `read_at` of a check of GitHub's merge commit is the time since which the hub has read it unchanged.
- The entry of the assessor is `open` with `executor_unavailable` while the hub's executor cannot merge for the organization.
- The workgroup's constraints, its switch, the freeze, the queue of the base and the last merge request are the hub's own rows, judged by the executor's own check; the checks and the merge blockers of a review are the rows the hub keeps.
- The entry `driver` of the hub's own point says what the coordinator does or waits for to bring the pull request to its merge: `driver_job_<kind>` its current job, `driver_waits_<reason>` the named reason of its wait (ADR-1417).
  `driver_late_<cause>` says that the review of the head or its light checks did not start within 15 minutes, an error of the hub (ADR-1417, addendum "A review needs no fresh read").
  It is `open` only when a person has to act or a start is late, and no condition of the merge: once every other entry is met, or while the hub does not lead the head, it is `not_needed`.
- A running check says since when it runs and how long its last ten successful runs usually took, in minutes the hub computes, and links to its run; one that waits for a runner says that instead.
- A required check without a run is `open` and says why: Review 1 is not clean, the hub's start is still to come, sent or failed, or its run waits for earlier steps.
- A run stopped by its time limit says so and is no failed test; a skipped helper job, whose workflow the trusted configuration ignores, is no check and has no entry.
- A release that waits for the GitHub approval of its commit (`github_approval_pending`) says so as `running` under the last merge request; one whose approval failed is `open` there with the reason.
- A release that waits for the hub's facts of the release itself (`facts_pending`) says so there as well; for every other request the entry `fresh_facts` says it.
- The answer holds codes, numbers, the base branch and the names of the checks: the client has the words for each `kind` and `found.code` in German and English, computes no state and never reads GitHub.
- A rule of the hub without a place in the tree fails `tests/platform/hub/mergepolicy/test_tree.py`, and a code without words fails `tests/platform/hub/mergepolicy/test_tree_words.py`.

## The exact target

- The target a person confirms is the hub's own row of the pull request, `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (ADR-1137): `base`, `head_sha`, `state`, `draft` and `read_at`.
- The clients send a request only when the base and the full head the person confirmed are exactly that row's, the pull request is open, and a release base (`staging`, `main`) was confirmed as a release.
- The hub checks all of it again (ADR-1660 section 2) and pins the request; a moved head is `409 conflict` with the reason `stale_head`.

## Routes the clients call (ADR-1660)

- `POST /v1/workgroups/{wg}/merge-requests` with `{repo, number, base, head_sha, idempotency_key}`, answered with the request; the agent tool makes a new key per command unless `--key` repeats one, the web client keeps the key of a request whose answer was lost.
- `GET /v1/workgroups/{wg}/merge-requests`: `{requests, cut}`.
- `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` with an empty body, answered with the request.
- `GET /v1/workgroups/{wg}/merge-grants`: `{grants, cut}`.
- `POST /v1/workgroups/{wg}/merge-grants` with `{person_id, repo, base, release, until?}`.
- `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` with an empty body.
- `GET /v1/orgs/{org}/merge-freeze` and `PUT /v1/orgs/{org}/merge-freeze` with `{frozen}`: the freeze holds no text, since the hub keeps no text a person typed in the clear (ADR-1660 section 6).
- `GET /v1/orgs/{org}/merge-managers`: `{managers, cut, can_manage}`; `POST /v1/orgs/{org}/merge-managers` with `{person_id}`; `POST /v1/orgs/{org}/merge-managers/{manager}/end` with an empty body (the owner's decision of 2026-12-18, below).
- An answer wrapped in an object of its name (`{request}`, `{grant}`, `{manager}`) is read as well.
- One request is taken from the list, since ADR-1660 has no route of one request.
- Its decision history is the audit the hub writes for every transition: `GET /v1/orgs/{org}/audit?action=pr.merge_request&wg={wg}&target={request}&from={created_at}&limit=200`, filtered by the hub to the request, followed along `next_before` for at most 5 pages, the rows whose `target_id` is the request, oldest first.
- A row after a refusal of GitHub also names `github_status` and `github_cause` (`contracts/audit/pr.merge_request.json`, ADR-1660 section 4); a client that does not know them reads the row as before.
- A row about the hub's merge of the base into the pull request also names `head_sha`, `base_tip` and `base_round` (ADR-1660 section 4, "The base is taken in"); a client that does not know them reads the row as before.
- The row of the end `merge_check_red` also names `check_run`, GitHub's ID of the red run (ADR-1660 section 4, "The merge result is checked").
- A row about a check that did not come back green after the hub's merge of the base, the end `checks_not_green` or the wait before it, also names that check in `missing_check` (ADR-1660 section 4, "The base is taken in").
- When the 5 pages do not reach the end, the clients say that older transitions are not shown (`history_cut`).
- A reader the audit refuses (`forbidden`, `not_found`) still sees the request, and the clients say that the person may not read the history; a failed read is said as such, the web client with a retry.
- Every route the clients call is one the hub registers with #1660 (`tests/platform/test_agent_parity.py`).

## Fields the clients read

- A request: `id`, `repo`, `number`, `base`, `head_sha`, `reason`, `cancel_requested`, `created_at` and `updated_at`.
- Who or what started it: `actor_kind` (`user` or `hub`), `actor_id` (a person's only) and `origin` (`api`, `auto_merge`, `merge_order`, `coordinator`).
- Its `state`: `queued`, `running`, `merged`, `refused`, `failed` or `cancelled`; `merge_sha` names the merge commit of a merged one only.
- A grant: `id`, `person_id`, `repo`, `base`, `release` (true exactly for a release base), `until`, `set_by`, `set_at`, `revoked_by`, `revoked_at`.
- The freeze: `frozen`, `set_by`, `set_at`.
- A merge manager: `id`, `person_id`, `set_by`, `set_at`, `ended_by`, `ended_at` (an end names its time).
- `can_manage` of the grants, the freeze and the managers: whether the reader is an admin of the organization (since 2026-12-29) or a live merge manager; the clients show the controls of grants and the freeze exactly then, and a hub without it gives no control.
- Fields the clients do not know are kept and not shown (`grant_id`, `order_id`, `policy_version`, `attempts`, `ended_at`), so a later field of the hub breaks no client.

## Who manages grants and the freeze (the owner's decisions of 2026-12-18 and 2026-12-29)

- Every active admin of the organization sets and revokes grants and freezes merges, and so does a merge manager, a right an admin gives a member who is no admin; an admin appoints and ends merge managers, never a session.
- The hub refuses a grant or freeze change of anyone else with `403 forbidden` and the reason `not_merge_manager`; the clients say it in words.
- The agent tool: `merge managers --org`, `merge manager-set --org --person`, `merge manager-end <manager> --org`; the hub refuses the last two only to an agent acting as a session (`mode_needs_instruction`), and the user's hosted orchestrator has them like the user's local agents (ADR-1750).
- The web client: the section "Merge managers" in the merge part of the workgroup settings, the list for every reader, appointing and ending for an admin, ending confirmed in the shared dialog of destructive changes.

## What is still open

- The reason codes of ADR-1660 as a closed list in `contracts/enums/`; the clients have words for each, and an unknown code is shown as "another reason" with the code on request.
  - Before a request is taken: `no_grant`, `stale_head`, `base_mismatch`, `not_open`, `frozen`, `duplicate`, `idempotency_mismatch`.
  - Before the write: `rights_lost`, `grant_revoked`, `switch_off`, `order_ended`, `opt_out`, `task_closed` (only for the origin `coordinator`), `no_merge_account` and `link_conditions` (only for the origins `coordinator` and `owner`), `link_opened` (only for the origin `owner`), `pull_unknown`, `policy_changed`, `assessment_unavailable`, `assessment_failed`, `cancelled`.
    The workgroup's own criteria refusing exactly the head (ADR-1316 D-7): `branch_protected`, `checks_not_green`, `approvals_missing`.
  - While it waits or fails: `lease_expired`, `enqueued` (it waits in its base's merge queue), `owner_changed`, `review_rule_changed`, `writer_unavailable` (the credential provider gave no GitHub token, so nothing was written), `read_failed` (GitHub gave no answer whether it merged), `unclear`, `github_refused`, `merge_unconfirmed`, `merge_unconfirmed_workflows`, `attempts_exhausted`.
    A request waits without a reason while the hub has no writer (ADR-1660 section 7).
    `superseded`: a cancel stopped the request while it waited with `merge_unconfirmed` or `merge_unconfirmed_workflows`, and the merge a person's own account writes ended it `cancelled` and took its place (ADR-1660 section 4).
    It also ends every `queued` request of the hub when a person asks for the merge, except one in GitHub's merge queue and one that waits with `merge_unconfirmed` or `merge_unconfirmed_workflows`.
    Such an end refuses nothing about the head: the hub may ask again once the person's request ended without the merge.
    The hub takes the base in first (ADR-1660 section 4, "The base is taken in"), only for its own automatic requests.
    While it waits, `queued`: `base_taking` (the base is merged into this head), `base_place` (another pull request of the same base goes first: its base merge holds the place, or it has waited longer), `base_session` (a session or a conflict order works on the branch), `base_unread` (whether the head is behind its base did not read) and `base_unconfirmed` (no new head came within 10 minutes).
    Its ends, `refused`: `base_rounds` (three base merges in a row), `base_unwritable` (the head is behind and the hub does not write the branch: a fork, another author or a release branch of the organization), `base_unverified` (GitHub did not verify the merge commit) and `base_refused` (GitHub refused, for example for a conflict).
    After 30 minutes of waiting, also `refused`: `base_unknown` (whether the head is behind its base did not read), `base_occupied` (a session or a conflict order still worked on the branch), `checks_not_green` (a check did not come back after the base merge), `base_unsent` (the call was not sent or GitHub did not take it) and `base_lost` (the call may have been made, and no new head came).
    Where the merge rule of the repository and base says so (`merge_result`), the light checks run on the merge result instead (ADR-1660 section 4, "The merge result is checked"), also only for the hub's own automatic requests.
    While it waits, `queued`: `merge_check`.
    Its end, `refused`: `merge_check_red` (red on this pull request together with the newest base, and green on the base without it); its audit row names the red run in `check_run`.
    `owner_changed`: a merge owner's exemption its assessment lifted no longer holds, so the request goes back to `queued` and is assessed again (ADR-695, addendum of 2026-12-29).
    `review_rule_changed`: it was assessed to merge before its Review 2, and no release and no setting says so any more; likewise (ADR-1153, amendment of 2026-12-30).
    `merge_unconfirmed` and `merge_unconfirmed_workflows`: GitHub refused after an earlier write or out of the merge queue, so the merge may have gone through.
    The request waits up to 10 minutes for the hub's synced facts (KONZEPT E-93), also while the organization is frozen or no writer is available, then ends `merged`, or `failed` with `merge_unconfirmed`, never `refused`; after `failed` auto-merge may ask again with a new request.
    A cancel only marks such a request: it still ends `merged` where the facts show the merge within the 10 minutes, and `cancelled` with the reason `cancelled` instead of `failed` without them.
    The merge a person's own account writes in its place carries that wait on: a cancel before the person's write only marks it as well, and it ends `merged` by the facts or `cancelled` after the same 10 minutes (ADR-1660 section 4, "The states of a request that may hide a merge").
    It also fails with `workflows_permission_missing`: GitHub refused a merge that changes or may change a workflow file for the missing permission `workflows`, or the installation does not grant it for good for a head whose facts name a workflow change (ADR-1759 section 3).
    That request stays ended.
    Once the organization grants `workflows`, a new request follows by itself only for a request auto-merge ordered (origin `auto_merge` or `merge_order`) whose link is still a candidate and not stopped, while the hub's shared provider serves the organization.
    A request a person made (origin `api`) has to be made again; the merge coordinator (origin `coordinator`) asks once per head, so only a new head brings a new request.
  - `facts_pending`: the hub has no fresh facts of the head yet, so the request waits without an attempt and is assessed again once the facts of its head are fresh.
    It ends at once when its head, base, state or authority changed, and after 30 minutes without facts it ends `assessment_failed` with the blocker `facts_pending`.
- The live request's ID in the detail of `409 conflict` with the reason `duplicate`: ADR-1660 sends none (the error detail has no such key), so the clients point to the workgroup's list of requests.

## Live progress

- Live progress is the client reading the workgroup's list again while the request is `queued` or `running`, every 5 seconds, only while the page is visible, and never GitHub.
- The web client reads the history again when the request's state changed; the agent tool reads it once, at the end of `merge show --follow`.
- Every route answers within 100 ms at the hub (ADR-1191), measured there; a client never waits inside an answer for GitHub.
