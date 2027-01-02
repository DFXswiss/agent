# ADR-1660: Merge requests, merge grants and one merge executor per base

Status: Proposed (2026-12-18), on the owner's mandate "DFX Hub alone coordinates and executes all normal PR merges, including releases"; staged behind the switches `merge_requests` and `merge_executor` of `features.json`.
Extends [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merge orders, sessions never merge) and [ADR-695](695-auto-merge-per-task-and-pull-request.md) (auto-merge).
It weakens no condition of [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) or [ADR-1065](1065-a38-test-and-review-protocol.md).
Follows [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (rule E-88: coordination runs on the hub only) and carries out its decision D-1 (section 7); this decision builds no GitHub write credential of its own.
Amended on 2026-12-19 by the owner's decision on D-1 ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): the executor writes with the one existing App "DFX Agent" (6080269) through the hub's shared credential provider, and the separate merge App of 2026-12-18 is not created.
[ADR-1759](1759-one-github-app-for-dfx-agent.md) carries it out: the executor's writer merges through the role `writer` of the hub's shared credential provider of that App.
Amended on 2026-12-21 by the owner's decision on D-1 for the process writes (section 7): besides merges the hub also writes the review comments, the label `ci`, the closing comment and Ready of the working mode `coordinator` itself.
It makes them on the executor's credential path (section 7), while the executor itself sends only the merge and, since 2026-12-31, the base merge of section 4.
Every route answers within 100 ms at the hub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); the executor's external work runs outside every request.
Status note of 2026-12-21 (WP-29a, item RG-04 of the runner logic inventory, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): the device path of ADR-695 section 10 has ended.
The hub orders no device to merge; an attempt goes only to this executor, and a link it cannot hand over waits `executor_unavailable`, `out_of_scope` or `constraints_unjudged` and is decided again at its next report.
Where this decision says a link "keeps the device's way" or "the device gets the order", read since then: it waits with one of these reasons.
Amended by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21, the owner's decision): a platform session asks for the merge of its own task's pull request through its operation `github.merge` (`requests.for_task`), as its task owner under that person's grant.
The routes of section 2 stay refused to an agent acting as a session (`mode_needs_instruction`), as grants, managers and the freeze do.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person may merge through their own GitHub account past these conditions ([amendment](#amendment-2026-12-28-a-persons-own-act-beside-the-merge-request)).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28, [amendment](#amendment-of-2026-12-28-adr-3765)): a merge grant names person, repository and base without the workgroup, and the merge constraints are rules of the repository instead of a published copy per workgroup.
The executor also checks that the session's workgroup or the asking person may write to the repository.
Amended on 2026-12-29 by the owner's decision that every admin has the same means: an admin manages merges by the role and needs no merge grant for a base that is no release branch ([amendment](#amendment-of-2026-12-29-every-admin-has-the-same-means)).
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): where only the author of a settings event sets the copy of the merge constraints, an event the author's own agent with full access wrote counts as the author's.
Pull request #4743 built it.
Amended on 2026-12-31 (#4680, section 4, "The base is taken in"): beside the merge the executor sends one more write, GitHub's merge of the base into the head of a finished pull request that is only behind.
Amended on 2027-01-02 (#5748, section 4): the hub takes the base into every head that is behind, not only where both changed one file, and a merge rule can ask for the light checks on the merge result instead.
Amended by [ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md) (2026-12-31): no grant covers a change of rules documents, and the executor asks for the two conditions on them by itself before every write.
Amended on 2027-01-02, on the owner's order of that day: a merge never waits, and every wait inside the merge process is a priority 1 defect ([amendment](#amendment-of-2027-01-02-a-merge-never-waits)).

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: A person asks the hub to merge exactly one pull request at exactly one head, and the hub does it only when a merge grant of an admin names that person, repository and base.
  Automatic paths (auto-merge, merge orders, the coordinator) enter the same queue as the hub itself.
  One executor per base revalidates the person, the grant, the freeze, the trusted policy version and the pull request's facts right before each write, the merge or the base merge before it, and only the hub's isolated installation may write.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's mandate of 2026-12-18, verbatim in its core sentences:

> DFX Hub alone coordinates and executes all normal PR merges, including releases, across DFXswiss/{agent,app,backend,front-api,wallet-api,packages,docs,intern}.

> Employees use Agent with scoped internal authority, or explicit policy permits unattended merge.

> No GitHub commands, direct employee writes, session merges or independent automation.

What existed before this decision:

- ADR-695 and ADR-1276: the hub decides auto-merge of a link and the watching device carries out the merge call with the organization's merge account.
- ADR-1433: an admin's merge order lifts `not_eligible` for a person's pull requests into `develop`; no session merges; `staging` and `main` are never a base of an order.
- ADR-1316 D-1: the hub held no GitHub write credential; P6 (the hub merges itself) waited for the owner, who decided it on 2026-12-18: "ich will das vollständig umgesetzt haben, nichts anderes, jetzt umsetzen! so wie ich es verlangt habe, nichts anderes!!!".
  On 2026-12-19 the owner decided that the hub merges with the one existing App of DFX Agent, with no separate merge App (section 7).
- ADR-1471: a base with a merge queue needs the hub's own enqueue, which waited for P6 as well (section 4 now does it).
- Nothing let a person ask the hub for one merge, and nothing gave a person a scoped right to do so: a person with write on GitHub merged by hand.

## Decision

### 1. Deny by default: a merge grant names person, repository and base

- A merge grant (`hub.merge_grant`) of a workgroup names one person, one repository (`owner/name`, lower case) and one base branch, and an optional end (`until`).
  It lets exactly that person request merges of pull requests of that repository into exactly that base.
- Nothing else grants it: no role, no membership, no GitHub permission, no wildcard and no other grant.
  A person without a grant that covers the request is refused `403 forbidden` with the reason `no_grant`.
- Access to a repository is a decision of the organization (the owner's clarification of 2026-12-19): a grant is a person's permission for a repository of the form `owner/name` (else `request_invalid` `/repo`), and it is used only within the organization's authorized scope, which every request and the executor check (section 2).
  No list of repositories or tenants in the merge path or its schema decides (migration `20261219110644_merge_repo_scope`).
  The organization's scope is the set of repositories the hub keeps for it, listed and coordinated; the reader of ADR-1137 keeps that set, today the core repositories of its inventory `pulls/core_repos.json` for the one organization of its connection (`AGENT_HUB_CORE_REPOS_ORG`).
  Deriving the set from the organization's own installation is the shared provider's and the reader's later work; until then no second organization holds a coordinated repository.
- A release base (`staging`, `main`) is an explicit release route: a grant for it is set only with `release: true`, and a grant with `release: true` names only a release base.
  A request into a release base needs a release grant of its own; a grant for `develop` never covers it.
- Only an admin of the organization sets and revokes a grant (`org:admin`), never a session (`403 mode_needs_instruction`); the admin's hosted orchestrator acts for its admin ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md)).
- The person must be an active member of the organization when the grant is set, and again at every check (section 4).
- A grant is revoked, never deleted (rule E-66); setting and revoking are audited (`workgroup.merge_grant`, `workgroup.merge_grant_revoke`).
- An automatic rule (an order of ADR-1433, a link's auto-merge of ADR-695) stays what it is and never covers `staging` or `main`: there is no blanket automatic merge into a release base.

### 2. A merge request pins exactly one merge

- `POST /v1/workgroups/{wg}/merge-requests` (`wg:write`) with `{repo, number, base, head_sha, idempotency_key}` asks the hub to merge pull request `number` of `repo` into `base` at exactly `head_sha`.
- The request is pinned to the organization and workgroup of the route, the repository, the number, the base, the head, the acting person (`actor_id`), the grant that covered it (`grant_id`) and the trusted policy version the hub held at that moment (`policy_version`, section 5).
- It is accepted only when every fact holds in the hub's own records, read without GitHub (ADR-1137):
  - the repository is in the organization's authorized scope: the hub keeps it for the organization of the workgroup (`hub.core_repo.org_id`), listed and coordinated; another organization's repository is `not_found`, never a hint that it exists;
  - the pull request is linked to a task of this workgroup (`hub.core_pull_task`); otherwise `not_found`;
  - it is open and its base is `base` (`conflict` reason `not_open` or `base_mismatch`);
  - its head in the hub's reader is `head_sha` (`conflict` reason `stale_head`): a request for a head the hub has not seen, or no longer holds, is refused;
  - a grant covers person, repository and base (section 1), and the organization is not frozen (`conflict` reason `frozen`).
- A session never requests a merge (`403 mode_needs_instruction`); the person's hosted orchestrator requests it for its person (ADR-1528).
- `idempotency_key` (8 to 64 characters of `[A-Za-z0-9_-]`) makes a repetition safe: the same person with the same key and the same pinned fields answers the first request unchanged; the same key with other fields is `conflict` reason `idempotency_mismatch`.
- At most one live request (`queued` or `running`) of an organization exists per pull request: a second one is `conflict` reason `duplicate`, whoever of the organization asks.
- Every key of the queue names the organization (the unique indexes, the locks, the claim), so one tenant never blocks another tenant's requests and never learns of them.
- `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` (`wg:write`): the requesting person or an admin cancels a queued request that cannot have been merged at once; a running one, and one that waits in its base's merge queue (section 4), is marked `cancel_requested`, and the executor honours that before its write or by taking it out of the merge queue first.
  One that waits after a refusal that may hide a merge (`merge_unconfirmed`, `merge_unconfirmed_workflows`) is marked as well and keeps waiting for the hub's facts: `merged` where they show the merge, else `cancelled` at the latest after 10 minutes (`CONFIRM_SECONDS`), also behind a freeze and without a writer, since it writes nothing to GitHub (follow-up of #4428, Review 1 of #4445).
  One without a cancel is settled the same way, behind a freeze and without a writer, and ends `failed` instead (Review 2 of #4445).
  The merge a person's own account writes in its place inherits this uncertainty: a cancel before its act is written only marks it, it keeps `queued` and ends `merged` on proof, else `cancelled` after 10 minutes, or `cancelled` with reason `superseded` by the person's next own merge (section 4).
  A cancel after its act was written only marks it as well, and it ends like every written act: `merged` on proof, else `refused` with GitHub's reason, or `act_unconfirmed` after 30 minutes where GitHub reported the merge; the person's next own merge ends a refused one `refused`, not `superseded` (section 4).
  Meanwhile a new request for the pull request is refused `duplicate`, but the merge a person's own account writes (ADR-3726) ends such a stopped request `cancelled` with the reason `superseded` and takes its place at once, since GitHub would let the person merge; GitHub then judges the write.
  The person's request is marked (`unconfirmed_at`): where GitHub refuses the write, it waits up to 10 minutes after GitHub's answer for the hub's facts, ends `merged` where they show a merge of the head, else `refused` with GitHub's reason; every other refusal of a person's merge ends it at once (Review 1 of #4445 at 3807646f).
  The person's next own merge of the pull request never waits for that: it ends the waiting request `refused` with GitHub's reason and carries the mark on to its own request.
  A cancel of the person's request before its write only marks it, since it carries the uncertainty on: it ends `merged` by the facts or `cancelled` after the same 10 minutes, and the person's next own merge ends it `cancelled` with `superseded` at once (Review 2 of #4445 at 3f45d4e5; the table of section 4, "The states of a request that may hide a merge").
- `GET /v1/workgroups/{wg}/merge-requests` (`wg:read`): the newest 500 live requests of the workgroup and its newest 100 ended ones, newest first, with `cut`.

### 3. Automatic paths enter the same queue

- Auto-merge (ADR-695), a merge order (ADR-1433) and the coordinator (ADR-1417) do not call a merge of their own once the executor is on: they enqueue a merge request with `actor_kind` `hub` and their `origin` (`auto_merge`, `merge_order`, `coordinator`) through `agent_hub.merging.requests.enqueue_automatic`, pinned the same way, and the executor treats it like a person's.
- The API, the agent tool, the web client and the hosted orchestrator all use the route of section 2 (`origin` `api`); there is no second door.
- Until the switches `merge_executor` and `merge_criteria_hub` (sections 5 and 7) are on, the hub has the shared provider of DFX Agent's one App (section 7) and it keeps the workgroups' own merge constraints (section 5, `mergepolicy.engine.keeps_criteria`), nothing enqueues automatically.
  Since WP-29a no device carries the automatic merges out either, so every finished link then waits `executor_unavailable` (before WP-29a the device path of ADR-695 section 10 carried them out).
- With all four, auto-merge hands an attempt it orders for a repository of the organization's authorized scope (`hubfacts.Kept.in_scope`) to the executor when the link's workgroup is judged (`automerge.store`, "Executed by the hub"; pull request #1689): the device gets no order, and the executor's outcome settles the link at its next report.
  Judged (`constraints.judged`, section 5): kept, current, undisputed constraints without passed verdicts and without separate duties.
  The link's organization must also be one the merge writer can write for now (`merging.policy.hand_over_orgs`: the shared provider's organization while it is ready, read from memory once per report), since the executor claims only their requests (`executor._BASES`); a link of another organization, and every link while the provider is not ready, waits `executor_unavailable` (WP-29a).
  A repository outside the organization's authorized scope waits `out_of_scope`, a workgroup that is not judged `constraints_unjudged`; each is decided again at its next report, and no device gets the order.
  Only a refusal of exactly the head and a person's cancel count as `refused` (a request that gave way to a person's, and one whose head the hub itself moved with its base merge, is `outdated`, section 4), and a refusal or end of the executor never gives the attempt to a device instead.
  A freeze, any other live request on the pull request (a person's, another workgroup's, or one of the hub's own still being let go or from another path), or a pull request whose lock the report cannot take within 20 ms (a report waits so at most once) orders nothing that round; every other refusal or end of the hub's side counts as unclear.
  One report tries at most two hand-overs; its later ordered links order nothing and are decided at their next report, so a report of many finished links keeps its cost.
  A report reads its organization's freeze and the live requests on its pull requests at most once each; a link of a held pull request is taken back without a try and uses no turn, so held pull requests never starve a report's later links, and every try counts, a refused one as well.
  While the freeze holds, a link whose order the hub took back is not decided again as long as its head stays, and nothing is tried; a new head is decided.
  A report with a handed link reads the executor's requests of all its handed attempts in one statement, not one per link, also while the hand-over is off and its requests are drained; a report without one reads nothing for them, and a request it read as marked already costs no stop statement.
  A handed attempt is stopped (`automerge.store._stopped`) when its ground went: the hand-over is off, the link is no candidate any more, a person's setting restarted it, the hub's facts of the link moved, or (amendment of 2026-12-19, section 5) its workgroup is no longer judged - no current or a disputed kept row, passed verdicts or separate duties (`_judged`, the report's one read).
  It is stopped the same way when the merge writer can no longer write for its organization (`_writable`).
  Such a stop ends `outdated` and counts nothing against the head, also when the executor refused the request `assessment_failed` on the workgroup's constraints first; the link is then decided again and waits with its reason (WP-29a: no device gets the order).
  At once only for a request never written (`queued`, not in a merge queue, no attempt; `_STOP_QUEUED`): a written one is only marked (`_STOP_LIVE`), and its link stays `merging` until the executor lets it go or GitHub reports the merge from its queue.
  For an organization the writer can no longer write for that happens only once the provider is ready for it again, since the executor claims nothing of it meanwhile.
  The executor merges such an attempt with the hub's one merge writer of section 7; auto-merge has no writer, token or variable of its own.
  Every process of the hub knows from its configuration whether it hands over (`merging.policy.hands_over`), whether or not it runs the executor's job.

### 4. One executor per base revalidates everything right before the write

- The executor runs on the hub only (E-88), outside every request, in passes.
- It serializes per base: at most one request of an organization's repository and base is `running` (a partial unique index), and a pass claims the oldest queued request of a base under a transaction-scoped advisory lock with `FOR UPDATE SKIP LOCKED`, so two hub processes never run two merges into one base.
- A pass takes the bases with the oldest queued request first and leaves out the bases of a frozen organization and the bases with a running request, so no base starves and no tenant blocks another.
- An error of one request never stops the pass: the request stays `running` until its lease returns it to the queue.
- A claim holds a lease (`lease_until`, 120 s) and a fencing token (`claim_id`); every later write of the claim matches the token, so a worker whose lease ran out and whose request another worker claimed again writes nothing.
- A running request whose lease ran out returns to `queued` with one more attempt.
- The executor checks everything once before the assessment and once after it, right before the write; the second check also needs the lease to still hold and renews it, and the assessor and the writer each answer within 30 s (`policy.ANSWER_SECONDS`).
- The checks run in this order:
  - a requested cancellation ends the request `cancelled`, after an attempt only once the hub's facts settled it: `merged` with their proof, else `cancelled` after the wait (`executor._unsettled_end`, note 18);
  - a freeze puts it back to `queued` without an attempt (section 6);
  - every other failed check ends it `refused` with its reason;
  - `rights_lost` when a person actor is no longer an active member of the organization or no longer has `wg:write`;
  - `grant_revoked` when the covering grant was revoked or ended, or no longer covers the request;
  - `switch_off` when the workgroup's auto-merge switch of ADR-695 is off for a request of the hub's own paths (a workgroup that never set it has it on, ADR-695 "merge by default"), and `order_ended` when the merge order of such a request ended;
  - `opt_out` when any link of the pull request is set `off` for auto-merge, for a request of auto-merge's paths (`auto_merge`, `merge_order`, `coordinator`): an opt-out holds for the pull request across every link of every session and task (amendment of 2026-12-22, ADR-695 section 1);
  - for a request of the origin `coordinator` (ADR-1661 step 4), whose assessor reads no link (amendment of 2026-12-27):
    `task_closed` when the workgroup has no link of the pull request that auto-merge would still take (owned by an open task, without an outcome, not ended; a task that only read the pull request owns none), `no_merge_account` when the workgroup has no merge account.
    `link_conditions` when a link of the pull request has conditions of its own (approvals, named checks, a quiet time).
    The executor does not judge those conditions: auto-merge decides such a link of an open task at every report;
  - for a request of the origin `owner`, a merge owner's pull request without a link (ADR-695 addendum of 2026-12-29), the same probes: `link_opened` when a link of any workgroup that auto-merge would take is open again (that link decides then), `no_merge_account` if the default workgroup has no merge account, `link_conditions` when a link of the pull request has conditions of its own;
  - `owner_changed` puts a request back to `queued` without an attempt when its assessment lifted a merge owner's exemption and that person's authority no longer holds the pull request right before the write or at a look in GitHub's merge queue (ADR-695 addendum of 2026-12-29); its next claim assesses the head again under the rules of everybody else;
  - `review_rule_changed` does the same when its assessment let Review 2 follow the merge and neither a release nor the organization's setting says so any more, right before every send or at such a look (ADR-1153, amendment of 2026-12-30);
  - `pull_unknown` when the hub's reader no longer holds the pull request linked to the workgroup;
  - `not_open` or `base_mismatch` when the pull request closed, merged by someone else or changed its base;
  - `stale_head` when the pull request's head in the hub's reader is no longer the pinned head;
  - `assessment_unavailable` while the hub knows no trusted policy version (section 5);
  - `policy_changed` when the trusted policy version is no longer the pinned one;
  - `assessment_failed` when the decision engine does not pass exactly this head under the pinned version; its own reasons stay the decision engine's record.
    A refusal of the workgroup's own criteria of exactly the head is recorded with its own reason instead (`branch_protected`, `checks_not_green`, `approvals_missing`; amendment of 2026-12-19 on ADR-1316 D-7).
    An assessment that has no fresh facts of the head yet refuses nothing (amendment of 2026-12-22 below).
- Only then it calls the writer once with the pinned head as GitHub's expected head SHA (`sha`), so GitHub itself refuses a moved head, and records the merge commit.
- A base that requires GitHub's merge queue (ADR-1471) refuses the direct merge; the writer then enqueues the pull request with the pinned head as its expected head, and the request waits `queued` with the reason `enqueued`, the time `enqueued_at` and no attempt.
  - It is looked at again at most once a minute (at once after a cancel), never ahead of a request of its base that does not wait there; a look reads first whether GitHub merged it (`merged`), then runs every check but the assessment.
  - While they hold and GitHub still holds it in the queue, it goes back unchanged and unaudited; when GitHub dropped it unmerged (its queue check failed), it is assessed and written again.
  - When a check fails - a cancel, a freeze, lost authority, a moved head, a new policy version - the writer first takes it out of the merge queue (`dequeuePullRequest`), and the request is settled only once GitHub no longer holds it there and has not merged it; while that is not known it stays enqueued.
    A look that found the pull request no longer open is settled by the hub's facts instead, as a request that may hide a merge (below).
    So is every look whose writer found the entry gone before it took it out: the queue may have merged it while GitHub's read lags behind, whichever check stopped it (amended after the reviews of #5035 and #5144).
    It waits with `merge_unconfirmed` without an attempt, also where the check would only have put it back (a freeze, a changed exemption, missing facts of a release), and GitHub is not read for it again ([E-93](../KONZEPT.md#e-93)).
    Ended `failed`, auto-merge orders it again like every request of its own without that proof, at most as often as `MAX_REFUSALS` allows for one head; the request of a person or a coordinator is not ordered again by itself.
    Only where the hub's row of the pull request names another, later head by then is that doubt over (note 21): the pinned head was not merged and no fact can prove it, so the request ends at once, whichever check stopped it, and the new head can be ordered.
    An entry counts as taken out by the writer only where GitHub's answer names exactly that entry; after any other answer, also where GitHub names an entry without its ID, the request stays enqueued until the next look, and nothing is read for it in between (follow-up of #5209; before, the writer read the pull request again).
    A freeze therefore still claims the enqueued requests of its organization, only to take them out.
  - A cancel of an enqueued request marks it `cancel_requested` instead of ending it at once.
- A refusal of GitHub first reads whether an earlier unclear write of the request merged it, then ends the request `merged` or `refused` with `github_refused`.
  Amended on 2026-12-28: a refusal for the missing permission `workflows`, and a token of `merge.workflows` the installation does not grant for good for a head whose facts name a workflow change, end it `refused` with `workflows_permission_missing` instead ([ADR-1759](1759-one-github-app-for-dfx-agent.md) section 3).
  That token refused for good where the second write is sent, also after a `401`, ends it the same way; a refused token sent nothing, so it never counts as unwritten or as enqueued.
  The ended request stays.
  Only a request auto-merge ordered (origin `auto_merge` or `merge_order`) is ordered again by itself once the installation grants `workflows`, and only while its link is still a candidate and not stopped and its attempts go to this executor with the shared provider (ADR-1759 section 3).
  A request a person made (origin `api`) has to be made again; the merge coordinator (origin `coordinator`) plans its request once per head, so only a new head orders it again.
- A revoke or a freeze that arrives between the second check and the write is not honoured for that write; GitHub's expected head still refuses a moved head.
  A cancellation in that moment is honoured where a check still follows: for a request of the hub's own paths in the core repositories, and not into a release base, the check of the base (`executor._based`, `basetake.applies`) reads it and nothing is written (since #4997).
  A request of a person, one outside the core repositories and one into a release base has no such check.
  The check right before the send (`executor._proof`) does not read it: where that check stops the write for another reason, the cancellation then settles the request (note 18).
  One that arrives after the last of these checks is not honoured for that write.
- An unclear answer (a timeout, a lost response) and a lost lease are never written again blindly: the request returns to `queued`, and every later attempt first reads whether the pull request is merged at the pinned head and then ends `merged` without a second write.
- After an unclear answer the request waits longer with every attempt before it is taken again: 1, 2 and 4 minutes (`executor._LONGER`, amended by #4697), so an outage of some minutes does not use up its attempts within seconds.
- After three attempts, and only after that read found no merge, the request ends `failed`: with `unclear` when GitHub gave the last write no clear answer, with `read_failed` when the reads after that write failed until the last one, else with `attempts_exhausted`.
- When that read itself fails (GitHub does not answer, or the App cannot see the repository), the request is never written again.
  The first of these that applies decides it: with the proof of the hub's facts it ends `merged`; with a cancel mark it waits for those facts (`S` in the table below), at every attempt; else it returns to `queued` with the reason `read_failed` and is taken again after the same wait, and after three attempts it ends `failed` with `read_failed`.
- When that read cannot begin because the hub does not know the repository scope yet (`scope_unknown`, after a restart), the request returns to `queued` without an attempt and keeps the reason `unclear` or `read_failed` it waited with; every other reason becomes `writer_unavailable`.
  So a restart of the hub during an outage does not turn its end into `attempts_exhausted`, which counts against the head.
- A request whose worker stopped while it ran (its lease ran out) keeps the reason `unclear` or `read_failed` it waited with as well, with one more attempt (`executor._EXPIRED`).
  Without such a reason it waits with `lease_expired`: the stopped worker recorded nothing, so the hub cannot know more.
- The last counted attempt the hub learned something from names the end: two drops of the merge queue and then one failed read end with `read_failed`.
- An end with `unclear` or `read_failed` says nothing about the head, so auto-merge does not count it and orders the head again (`requests.PASSING_ENDS`, [ADR-695](695-auto-merge-per-task-and-pull-request.md) section 10 point 6).
- A refusal of a first write is recorded at once; the read before `refused` is needed only after an earlier write of the same request.
  Amended after Review 2 of #4187 at 515e2272 ([E-93](../KONZEPT.md#e-93) points 3 and 8): no refusal reads GitHub, neither where no write was sent nor after one.
  A refusal that cannot hide a merge - the first write's definite refusal, or one before any write - is recorded at once.
  One that may hide a merge - an earlier write of the request may still have merged, or the answer to a sent enqueue was unclear and GitHub's queue no longer held it (`queue_refused`) - is decided by the hub's own synced facts alone: the reader's row merged at exactly the pinned head and the mirror of GitHub's deliveries with its merge commit (`hub.core_pull`, `hub.gh_pull`) end it `merged`.
  Outside the core repositories it is the hub's own read of the pull request, merged at the pinned head with its merge commit (`hub.pull_record_pull`, `records.outside_read`; follow-up of #5209): before, that commit was not kept, and such a merge ended `failed` or `cancelled`.
  Where that read shows the merge before GitHub names its commit, it is repeated every minute while the request waits, for at most 30 minutes after the row changed (`outside_read.DUE`, follow-up of #5291); before, a merged row was never read again.
  Each of these facts begins the executor's next pass after its commit, which looks at the requests that wait for them within the bounds of note 17, also one looked at a moment ago ([E-105](../KONZEPT.md#e-105)); the look every five seconds only recovers an event that was lost.
  Until they do it waits `queued` with `merge_unconfirmed` (`merge_unconfirmed_workflows` for a refusal for `workflows`), without an attempt and without a write.
  After ten minutes without them it ends `failed` with `merge_unconfirmed`, never `refused`, whatever the facts show (Review 1 of #4332 at c75779de): the hub keeps the time it wrote a pull request's facts (`read_at`), not the time GitHub was asked, so an open row read before the merge may look newer than GitHub's answer, and no read of the facts at the pinned head rules a merge out.
  A later head in the reader's row does (note 21).
  `refused` stays only where no write was sent, or where GitHub's answer is the clear refusal of exactly the write just sent with no earlier unclear one.
  Auto-merge counts such an end as unclear against the head (`automerge.store._against_head`) and orders the open head again, so `MAX_REFUSALS` bounds its requests; a merge the facts show later leaves the pull request closed, and nothing is ordered for it.
  Amended after Review 2 of #4332 at ac68ad7f: one rule decides every end of a request that may hide a merge (`executor._conclude`, `executor._unsettled_end`).
  A request may hide a merge when it has an attempt (an unclear answer, a lease that ran out, an enqueue GitHub dropped), already waits with `merge_unconfirmed` (also because GitHub no longer held its enqueue when a check stopped it), or GitHub's queue no longer held an enqueue whose answer was unclear.
  So does a first enqueue, without an attempt, whose look finds the pull request no longer open (`not_open`, `executor.MERGED_BY_QUEUE`) while GitHub's read does not show the merge yet: its queue may have merged it, and GitHub's reads lag behind (Review 1 of #4418, to-do 1).
  A cancel of such a request keeps the rule of note 18.
  Every refusal of such a request is decided by this table, whichever check names it: a check right before the write (also `not_open` after the synchronizer recorded its own merge), the release's review, the scope (`not_found`) or GitHub.
  The wait counts from `unconfirmed_at` (hub migration `20261229183000_merge_request_unconfirmed_at`), set once when the wait begins and never moved by a claim, a lease that runs out or a restart of the hub.

  | Situation of a request that may hide a merge | What it comes to |
  | --- | --- |
  | A refusal of a check, of the scope or of GitHub, while the hub's facts already show the merge with its commit | `merged` with that commit at once, also after a cancel (Review 2 of #4418 at fb803c50) |
  | A refusal of a check, of the scope or of GitHub, without those facts | waits `queued` with `merge_unconfirmed`, no attempt, no read, no write |
  | It waits; the hub's facts show the merge at the pinned head with its commit | `merged` with that commit |
  | It waits; a cancel was asked | waits on, also frozen or without a writer (Review 1 of #4445) |
  | At a refusal or while it waits, the hub's row names a later head | `cancelled` after a cancel, else `refused` with `stale_head`, at once (note 21) |
  | It waits; 600 seconds passed since `unconfirmed_at` without that merge | `cancelled` after a cancel, else `failed` with `merge_unconfirmed` |
  | Claimed on facts that showed the merge, gone at the second read | waits on, until one of the rows above |
  | Facts that showed the merge at a refusal, gone before the end, or the lease ran out | waits with its waiting reason, no attempt, no read or write at GitHub (Review 1 of #4428) |
  | The hub stops while it holds the claim; its lease runs out | `queued` with its waiting reason and no attempt |
  | The hub starts again | the same, read from the database alone |

  Only the row of a later head ends `refused`, and none of them reads GitHub or writes to it again.

  **The states of a request that may hide a merge** (Review 2 of #4445 at 3f45d4e5; this table is the rule, `agent_hub.merging.executor`, `agent_hub.merging.requests` and `agent_hub.personacts.settle` carry it out, and `tests/platform/hub/merging/test_uncertain_table.py` drives every order of its events against a model of this table alone).
  The states: `W` waits `queued` with `merge_unconfirmed` or `merge_unconfirmed_workflows` (the rows above); `S` is `W` that a cancel marked.
  `P` is the request of a person's own account (ADR-3726) that took the place of `S` or of another `P` and carries their uncertainty on (`unconfirmed_at`), its act not written.
  `P+c` is `P` that a cancel marked; `Pw` is `P` whose act was written, with GitHub's answer.
  `L` is an ordinary request of the executor whose lease was taken back after its worker stopped (`lease_expired`, or the `unclear` or `read_failed` it waited with; an attempt counted), or that went back after another attempt (an unclear answer, a failed read): GitHub may have merged it before the worker recorded that.
  `R` is a running request of the executor that a cancel marked while it ran and whose worker stopped before its lease was taken back.
  The wait is 600 seconds: from `unconfirmed_at` for `W`, `S` and `P+c` (`executor.CONFIRM_SECONDS`, `personacts.settle.UNCLEAR`), from GitHub's answer for `Pw` (`settle.UNCLEAR`, `settle.CONFIRM` after a reported merge).
  Proof is the hub's own facts of a merge at exactly the pinned head with its merge commit ([E-93](../KONZEPT.md#e-93)): the reader's row of the pull request merged at that head and the mirror's merge commit for that same head; a merge commit the mirror names for another head is no proof (note 7).
  GitHub's own answer is read only for a request the executor takes again after an attempt (`executor._retried`), never for one that waits; nothing else ever ends a request `merged`.
  Next to each request stands the approval that ordered it (`hub.release_request`): `ordered` while the request decides; no row of this table changes it, also not a refused approval after the proof.

  | State | Event | The one outcome |
  | --- | --- | --- |
  | `W`, `S`, `L`, `P`, `P+c`, `Pw` | proof, before the request ended | `merged` with that commit at the first pass that reaches it (note 17), `L` also without a writer (notes 1 and 12) |
  | `W`, `S`, `L` at its refusal | no proof, and the hub's row names a later head | `refused` with `stale_head`, with a cancel `cancelled`, at once (note 21) |
  | `W` | the wait passed without proof | `failed` with `merge_unconfirmed` |
  | `S` | the wait passed without proof | `cancelled` with `cancelled` |
  | `W` | a cancel | `S`; nothing ends before the wait |
  | `W`, `S` | the organization is frozen, or no writer is available | settled all the same, since no write reaches them (`_settle_waiting`, note 2) |
  | `W`, `S` | the hub stops while it holds the claim, the lease runs out, the hub starts | back with its waiting reason and no attempt, then the rows above |
  | `W`, `S` | another request of its base runs under a lease that holds | waits until that request ends, or until the first pass after its last lease ran out takes it back (note 17) |
  | `W`, `S` | another request of its base crashed and its lease ran out | the next pass takes the lease back, also without a writer (`_EXPIRED`, note 3) |
  | `W` | a person's own merge of the pull request is ordered | refused `key_used` (same key) or `request_ordered`; `duplicate` as a merge request of its own; `W` stays (note 11) |
  | `S` | a person's own merge is ordered, also by approving the same release text again | `S` ends `cancelled` with `superseded`; `P` takes its place (note 4) |
  | `P` | a cancel before the act is written | `P+c`: only marked; the act is never written (note 5) |
  | `P+c` | the wait passed without proof | `cancelled` with `cancelled` |
  | `P+c` | the person orders their own merge again | `cancelled` with `superseded`; the new `P` carries the uncertainty on (note 5) |
  | `Pw` refused by GitHub | the person orders their own merge again | `refused` with GitHub's reason; the new `P` carries the uncertainty on |
  | `P`, unwritten and not marked | the person orders again | refused - `key_used` with the same key, `request_ordered` with another (note 11): the act may still be written |
  | `Pw` refused or unclear | the wait passed without proof | `refused` with GitHub's reason (`act_refused`, `act_unclear`, ...) |
  | `Pw` reported merged | `settle.CONFIRM` passed without proof | `refused` with `act_unconfirmed` |
  | `P` | no answer of the act within `store.ANSWER_WITHIN` | the wait from then, then `refused` with `act_unanswered` |
  | `Pw` | a cancel | only marked; the rows of `Pw` decide |
  | `P+c` | the executor reports an outcome after the cancel (`act_stale`, ...) | still `P+c`: nothing was written; the person's next own order ends it `cancelled` with `superseded` (note 9) |
  | `L` | a cancel | `S`: only marked, it waits from the cancel for the facts, also without a writer (note 6) |
  | `L` | a writer is available | the next claim reads GitHub's answer first and ends it `merged` where GitHub merged it, never a second write |
  | `L` | no writer is available, no cancel, no proof | waits like every ordinary request; the proof ends it `merged` (first row, note 12) |
  | `L` not marked, without proof | the claim's read of GitHub fails at the third attempt or later | `failed` with `read_failed` at once, no wait; at an earlier attempt back with `read_failed` |
  | `L` marked by a cancel, also while the read runs | the claim's read of GitHub fails, or the writer does not know the scope yet (`scope_unknown`) | `merged` where the proof is there; else `S`, from then (notes 12 and 16) |
  | `L` marked by a cancel, also while the read runs | the claim's read of GitHub at the third attempt or later finds no merge | `merged` where the proof is there; else `S`, from then (note 19) |
  | `R` | the lease is taken back, with or without a writer | `S`: it waits from then for the facts, `merged` with them, `cancelled` after the wait, never read at GitHub (note 12) |
  | a request a cancel marked while it ran | the write's answer is unclear | `S` with one more attempt, from then; never written again (note 12) |
  | a request without an attempt that a cancel marked after the last check of its claim saw none | the claim stops before a send (failed check, writer cannot begin, the writer takes it out of the queue unmerged) | `cancelled` at once, as that check would have ended it (note 18) |
  | a request that waits in GitHub's merge queue, marked or not | a check stops it, and the queue no longer holds its entry before the writer takes it out | `merged` with the proof; else `W`, with a cancel `S`, no attempt (notes 20 and 21) |
  | a request with an attempt that a cancel marked during its claim, after the claim's read of GitHub found no merge | a check of the claim sees the cancel, or the claim stops before a send | `merged` where the proof is there; else `S`, from then (note 18) |
  | a request with an attempt that a cancel marked while the claim's read of GitHub runs, before the third attempt | that read finds no merge, so the next check of the claim sees the cancel | `merged` where the proof is there; else `S`, from then (note 18) |
  | a request with an attempt that waits in GitHub's merge queue | a cancel the look sees, or one that comes while the writer takes it out; GitHub did not merge it | `merged` where the proof is there; else `S`, from when GitHub holds it no more (note 18) |
  | any | the reader shows the merge at the pinned head, the mirror a merge commit of another head | no proof: nothing ends `merged` from it (note 7) |
  | `S`, `P+c`, `Pw` refused | proof, then the person's own order before any settlement | refused, nothing written and the approval stays `ordered`; the facts end the waiting request `merged` |
  | `S`, `P+c`, `Pw` refused | proof, then the rollout of that merge before any settlement | the waiting request ends `merged` with that commit now and is the rollout's record; no second request (note 8) |
  | `S`, `P+c`, `Pw` refused | proof, then the rollout, while the settlement commits that merge between the rollout's read and its insert | the settled request is the rollout's record; no second request (note 13) |
  | `L`, `W`, `S`, a queued one, `P`, `P+c`, `Pw` or a merged one, ordered by text A | proof, then the rollout with another valid text B | A valid: refused `request_ordered`, nothing written; A expired: one record, B refers to it (note 14) |
  | a running request of the head | proof, then the rollout with any text, also beside an older `merged` record of that head | refused `duplicate` for now, nothing written; its end gives the record (note 13) |
  | `P` unwritten and not marked, `Pw` unanswered, a merged request | proof, then the rollout with the same text | refused (`request_ordered`, `key_used`); the facts end a waiting request `merged` |
  | the last request ended without a merge | proof, then the rollout | one new request, `merged` from the start: the one record |
  | any | the same approval gesture again, in any encoding | refused `key_used`, nothing written (note 10) |

  Note 1: the proof ends the request through a freeze, without a writer and after a cancel alike.
  Note 2: new for `W` without a cancel with Review 2 of #4445; before, it waited for ever without a writer.
  Note 3: before Review 2 of #4445 such a lease held the base for ever without a writer.
  Note 4: also the text and with the key whose order `S` is; before Review 2 of #4445 that approval was refused `key_used` or `request_ordered`.
  Note 5: new with Review 2 of #4445; before, a cancel ended `P` at once and the uncertainty was lost.
  Note 6: new with Review 2 of #4452 (finding 3); before, a cancel ended `L` at once although its worker may have merged it (`requests._tried`).
  Note 7: new with Review 2 of #4452 (finding 4); before, the settlement of `P` and the rollout took the mirror's merge commit of any head; the rollout is now refused `facts_missing`.
  Note 8: new with Review 2 of #4452 (finding 2); before, the rollout inserted a `merged` request of its own and the waiting one ended `merged` as well, two records of one merge (`requests._end_proven`).
  Note 9: new with Review 2 of #4452 (finding 5); before, the next order ended it `refused` with the executor's outcome.
  Note 10: new with Review 2 of #4452 (finding 1): a gesture is its key and the ECDSA value `r` of its assertion, which no encoding changes (`hub.release_gesture`); before, another encoding of a stored signature counted as a new gesture.
  Note 11: corrected with Review 2 of #4452; the table said `duplicate`, the refusal of a merge request of its own, but the release approval refuses the key or the ordered request first.
  Note 12: new with the follow-up of #4452 (point 2).
  Before, `R` went back as `L` with its mark (`lease_expired`) and waited for a writer for ever, a failed read ended it `cancelled` at once without looking at the proof, and `L` with proof but without a writer stayed open; the table permitted the last.
  Now `executor._EXPIRED` stops `R` (`merge_unconfirmed`, `unconfirmed_at`), `executor._unread` and `executor._back` look at the facts and stop a marked request instead of ending it, and a pass ends `L` `merged` from the proof once its window of note 17 reaches it (`executor._settle_tried`), not always the next pass.
  `executor._unread` reads the cancel from the request as it stands after the failed read (`_fresh`), not from the claim, so a cancel that came while the read ran stops it as well.
  Note 13: new with the follow-up of #4452 (point 1), corrected with its second analysis (points 1 and 2).
  The rollout locks the live request of the pull request before it decides (`requests._LIVE_LOCK`).
  It ends every queued request the facts prove at its head `merged` as the one record, whatever it waits for (`requests._PROVEN_WAITING`), and reads a merge a settlement committed before that lock as the one record (`requests._MERGED_AT`).
  A running request of the rollout's head refuses it `duplicate` for the moment, since its worker decides it.
  This comes before the read of `_MERGED_AT`, so an older `merged` record of that head (note 15) is never the answer while such a request lives; before the follow-up of #4614 and #4730 that record was returned first, the rollout was ordered with it, and the running request then ended `merged` beside it.
  The one lock order: an advisory lock of the pull request or its base first, then the rows of merge requests (and the approval's own rows), the global audit lock last.
  One pass goes the other way: `personacts.settle.collect` audits the unanswered acts first (`store.unanswered`) and only then locks rows of merge requests (`settle.DUE`), which closes no circle only because `DUE` reads `FOR UPDATE SKIP LOCKED`; a waiting row lock there would create a deadlock (Review 2 of #4464, finding 3).
  The settlements take a request's row (`personacts.settle` skips a locked one) and then audit; the release approval keeps every audit row back until its order took its row locks (`audit.chain.held`, also the rows of the device request, the exception and the person's act), so no wait closes a circle.
  Before, the settlement could commit between the rollout's reads and its insert, and the rollout wrote a second `merged` record.
  Before the second analysis, the rollout did not end a request whose lease was taken back, an uncancelled `W`, an ordinary queued one or a `P` that may still be written, and wrote a second record beside them.
  And the approval held the audit lock from its first audit row while it waited for the request's row, which a settlement held while it waited for the audit lock: a deadlock.
  Until Review 1 of #4464 the same circle stayed open where the approval's device request expired an older request of the person or replaced an unwritten one: their rows were appended at once (`requests.store.audit_state`), and now they are kept back as well.
  Note 14: new with the follow-up of #4452 (point 3), decided anew with its second analysis (point 3).
  Decision: one merge has exactly one record, owned by exactly one release text (the unique index `release_request_merge` over the owners, `merge_owner`); a later valid text of the same pull request and head that rolls the merge out refers to that record without owning it (`merge_owner` false, migration `20261230120000_release_request_refers`).
  It is refused `request_ordered` while the owning text can still be carried out - its merge still decides, or its text is still valid for the rollout of the merge - and while a text that refers to it is still valid (`approvals._order`, `_HOLDING`); the release page offers the rollout again once every text that ordered it expired (`personacts.release._ORDERED`).
  A valid text of another record of the same merge (note 15) holds it alike, in the approval and in the trigger below (Review 2 of #4614).
  The trigger holds the write that makes a text the owner of a record as well: a record no text owns may stand beside one with a valid text (migration `20261231094851_release_request_one_rollout_every_record`, Reviews of #4730).
  The job `personacts.offers` works a merged release out again while a release text of the workgroup expired within two days or is still valid (`offers._TEXT_RECENT`), not only for two days after GitHub's row of the pull request last changed; before (Review 2 of #4464), a text issued a day after the merge expired after the release had left the job, and the page named `request_ordered` for ever.
  It also works out again every release whose stored offer names `request_ordered` (`offers._ORDERED_KEPT`), a refusal that ends for certain once its texts expired; before the follow-up of #4614 and #4730, such an offer kept while the job stood still for more than two days beyond the texts' end, or stored before the change above, was in neither of the job's reads and stayed for ever.
  The same holds for a stored offer that names `facts_missing` because the mirror names no merge commit of the head yet (`offers._MISSING_KEPT`, follow-up of #4837): before, a merge commit the mirror named only after those two days was never worked out, and the page refused the rollout for ever.
  It is due for that only once the mirror names the merge commit of its head; before the follow-up of #4907 (point 3), a release merged before its deliveries were stored, whose commit the mirror never names, was worked out again in every workgroup in every pass.
  An open release stores `facts_missing` as well, while its facts are not fresh or its draft cannot be marked ready (`personacts.release.conditions`, `release.offer`).
  One that then closes unmerged, without a recent text, while the job stands still for more than two days is read by no clause and keeps `facts_missing` instead of `not_merged`; both refuse the rollout.
  So one valid approval allows exactly one rollout, whatever text asks (follow-up of #4464); before, the approval read the owner alone, and a third text was ordered beside a valid one that referred to the merge.
  The trigger `release_request_one_rollout` (migration `20261230215000_release_request_one_rollout`) refuses the same write of a hub that still reads the owner alone, during a rolling start or after a way back.
  Reason: the device refuses an update under an expired approval and the stale sweep voids only open requests, so with a refusal for ever a merge whose rollout did not end within its text's validity could never be rolled out again.
  Referring keeps both texts' records true and the merge's record single, and the device updates under the valid text that ordered the rollout (`release.update`).
  The refusal rolls the approval back whole.
  Before, the approval failed with the database's unique violation of `release_request_merge`, and then every later text was refused for ever.
  Note 15: decided with the second analysis of the follow-up of #4452 (point 1): no unique index on the `merged` requests of a pull request and head.
  The rows of earlier hub code may already hold two records of one merge (the defects of notes 8 and 13), and such an index would stop the migration and with it the start of the hub; a partial one over new rows alone would not hold either, since an older live request may end `merged` after a newer one.
  The rule above is the safety: one transaction decides under the pull request's advisory lock and the live request's row lock, ends that request or refuses, and reads the record a settlement committed first (`merge_request_merged_head`, an index that is not unique).
  A hub from before that rule reads without the row lock; the trigger `merge_request_one_rollout_record` (migration `20261230215100_merge_request_one_rollout_record`, follow-up of #4464) refuses its rollout record, a `merged` request of the origin `release` beside a record or a live request of the same head, so it writes no second record during a rolling start or after a way back either.
  The two triggers (`merge_request_one_rollout_record` and `release_request_one_rollout` of note 14) take no lock of their own and do not see a row another transaction has not committed yet.
  So they rely on both hubs taking the pull request's advisory lock (`requests.lock_pull`, which `release.approvals` takes before `requests.insert_release`) before they write; two writes that both skipped that lock could each pass them (Review 2 of the follow-up of #4464).
  An older hub does not expect their refusal: its write ends as the database's error (`unique_violation` or `check_violation`), which that code does not handle, so its approval fails as an error of the hub, the transaction rolls back and nothing is written.
  Their migrations are on the base branch and are never edited; a change of either trigger is a new migration.
  Note 16: new with the second analysis of the follow-up of #4452 (point 4); before, `executor._back` put a request whose writer did not know the scope yet back without an attempt before it looked at the cancel, and the request never ended.
  Note 17: new with the second analysis of the follow-up of #4452 (point 5): the work of a pass and of an approval is bounded.
  A pass looks at `executor.TRIED_WINDOW` (200) requests with an attempt for their proof, a window that moves on from pass to pass (`_TRIED_AFTER`, index `merge_request_tried` in its order).
  So the proof ends a request at the next pass only within these bounds (the first row of the table, note 12; Review 2 of the follow-up of #4464).
  The executor's pass runs every 10 seconds (`merging.jobs.INTERVAL_SECONDS`) and at once when woken, `personacts.settle` every 10 seconds (`personacts.jobs.SETTLE_SECONDS`).
  - `L`: of its window a pass ends at most `executor.BASES_PER_PASS` (20) proven requests, the oldest first (`_TRIED_PROVEN`).
    With `N` requests with an attempt the window first reaches each after at most `ceil(N / 200)` passes.
    A proven request that a pass reaches but skips - beyond the first 20 proven ones of its window, of a base with a running request, or one a claim or a cancel holds locked (`_TRIED_ONE`, `SKIP LOCKED`) - waits a further whole round of up to `ceil(N / 200)` passes until the window reaches it again, and once more for every pass that skips it (Review 2 of #4464, finding 5).
    The window's place is kept in the process's memory, so a new process begins again at the oldest.
  - `W`, `S`: the waiting phase of a pass (`_settle_waiting`) takes at most `executor.BASES_PER_PASS` (20) bases with a due waiting request, the base of the oldest first (`_WAITING_BASES`).
    Of each base a claim looks at up to `WAITING_PER_BASE` (50) due waiting requests, the oldest first, and takes the first one that the proof, a later head or its passed wait lets end (`_claim`, `_OLDEST_WAITING`).
    It looks at them in transactions of at most `LOOKS` (6) each, so a cancel waits for at most six looks (follow-up of #5291); before, one transaction held all 50 rows.
    The base is claimed again until none is left that can end, at most `PENDING_PER_BASE` + 1 (6) times; a request looked at without a result is not looked at twice in one pass.
    Where a pass stopped at the 6 of a base or at the 20 bases and ended some, the next pass begins at once (`basewait.moved`).
    Before the follow-up of #5251 a claim looked at 6 requests, and a pass ended one per base.
    One looked at without a result is due again 5 seconds later (`FACTS_RECHECK_SECONDS`), and at once in a pass that an event began ([E-105](../KONZEPT.md#e-105)); the bounds above hold for that pass as well.
    So only a proven request behind 50 older unproven ones of its base may wait for more than one pass, while those stay due before it.
    Each of them may be ended once its wait of 600 seconds passed (`CONFIRM_SECONDS`); that time is when a pass may end it, not a promise that one ends it then, since the 20 bases and the order above still apply.
    With a writer the ordinary phase of the same pass (`_BASES`, `_claim` without `waiting`) may claim the proven one too, since the older ones were just looked at and are not due there.
    Beyond 20 bases a base waits for the passes of the older ones.
  - `P`, `P+c`, `Pw`: a pass of `personacts.settle` reads at most `PER_PASS` (50) waiting requests of a person's act, the lowest ID first, whether proven or not, and skips a row another transaction holds (`settle.DUE`, `FOR UPDATE SKIP LOCKED`), so a request beyond the 50th can be read while a locked lower one stays open.
    A request beyond the first 50 unlocked ones is looked at only once enough of those ended, each within its own wait: 10 minutes from `unconfirmed_at` or from GitHub's answer (`settle.UNCLEAR`), 30 minutes after a reported merge (`settle.CONFIRM`), and for an act without an answer the 16 minutes of `store.ANSWER_WITHIN` and then those 10 minutes (`act_unanswered`), 26 minutes in all.
  - A base with a running request takes no place for `L`, `W` and `S` (`_NOT_RUNNING`): its requests wait until that request ends or is taken back.
    `_NOT_RUNNING` reads only the state `running`, not the lease.
    A lease holds 120 seconds (`executor.LEASE_SECONDS`) from its claim, and its worker sets it anew before its write, so a working request can hold its base for more than one lease, 120 seconds per lease.
    The lease is not the end of the hold: a crashed request stays `running` until a pass takes it back (`_EXPIRED`, `lease_until < now`), the first step of every pass, also without a writer.
    So a crashed one holds its base until the first pass that starts after its last lease ran out: while the hub runs, that is up to one interval of the pass (10 seconds, `merging.jobs.INTERVAL_SECONDS`) beyond the lease, plus what a pass still running then takes; where no hub runs, until the first pass after the next start.
  An approval reads at most `approvals.UNPARSED_BOUND` (16) stored signatures of the key the database could not read and refuses the key `key_used` beyond them.
  The record of a merge at a head is read by `merge_request_merged_head`; `tests/platform/hub/merging/test_volume_timing.py` measures all three at volume.
  Note 18: new with the follow-up of #4837 (point 1).
  `executor._settle` reads the cancel from the request as its caller locked it, and a cancel comes first there, as in `executor.revalidate`, also where the reason was found before the cancel came.
  Without an attempt no write of the request can have merged: its claim sent nothing, or only what GitHub definitely refused - a merge call GitHub refused for its merge queue or for the permission `workflows` before the check of the next send stopped it (`github_writer._answered`) -, and the writer took it out of the merge queue unmerged, so it ends `cancelled`.
  Where the queue no longer held it before that, note 20 decides.
  The same holds where its writer could not begin (`writer_unavailable`, `executor._back`): before the follow-up of #4907 (point 2) such a request went back with its mark, and without a writer it never ended.
  With an attempt, the claim read GitHub's answer and found no merge (`_retried`), but an earlier write may still merge after that read, or a person by hand, and the merge itself then moves the facts and stops the send.
  So the hub's facts settle it (`_unsettled_end`, Review 1 of #4907): `merged` with the proof, else `S` from then, also where a condition on rules documents stopped the send.
  The same holds where a check of the claim itself sees the cancel: the earlier write may land after the claim's read, and the hub's reader may learn of it only after that check (follow-up of #4907, point 1); before, GitHub's answer of that claim ended the request `cancelled` at once for good unless the reader's row showed the merge by then.
  The check of the base before the write (`executor._based`) settles a cancel that came after the second check in the same way, with or without an attempt, before it judges the base; before the review of #4997 (point 2), the request went back to wait for the base or as `facts_pending` with its mark, and without a writer no pass ended it.
  Before, the check right before the send (`_proof`, `_proof_lost`) put such a request back to `queued` with its mark when the kept facts moved or the merge owner's authority went, and so did `_out_of_queue` for a freeze, a gone authority or missing facts of a release that the look found; without a writer and without proof it never ended.
  Note 19: new with Review 2 of #4825; before, `executor._exhausted` judged the claim's row from before the cancel and ended the request `failed`.
  With `unclear` or `read_failed` auto-merge counts that end nowhere, so it ordered the head again although it was cancelled.
  Note 20: new with the follow-up of #5144.
  Before, such a look counted an attempt: a request a freeze put back then read GitHub at its next claim, and one whose head had moved kept its pull request for the ten minutes of a proof that could not come, so the new head was refused `duplicate`.
  The wait is written in the transaction that ends the request's stay in the queue, and nothing is read at GitHub between the writer's answer and that transaction, so neither a failed read nor a stop of the hub loses it.
  Since the follow-up of #5291 nothing is read there either where the writer took the entry out itself (`policy.REMOVED`): the entry was still in the queue, so the queue did not merge it, and the request ends as the check that stopped it says.
  Note 21: new with the follow-up of #5209 (`executor._head_moved`).
  A request is created only for the head the hub's row names, GitHub keeps the head of a merged pull request and refuses a write pinned to another one, so a row with another head shows that no write of the request merged the pinned one, provided that head is the later one.
  It counts as later only where GitHub's time of the row (`hub.core_pull.updated_at`) is more than 5 seconds after the request was created (`LATER_SECONDS`; Review 2 of #5251): of two pushes in one second a late delivery may leave the earlier head in the row.
  Since the follow-up of #5291 it must also be more than 5 seconds after the last write of the request went out (`written_at`, kept right before every send, `executor._proof`): where another head was pushed and the pinned one put back before that write, the write may have merged the pinned head although the row still names the other one.
  The check right before every send locks the request first, then asks what the write rests on, and keeps that time last in the same transaction, committed before the send (`executor._proof`; follow-up of #5402).
  So whatever it waits for, a connection or the request's row, it waits for before it asks.
  A request whose write kept no time, as one a hub before the column wrote, ends no doubt by a later head: it waits for the proof or the end of its wait.
  Since the follow-up of #5562 the first claim of a request nothing changed since its creation sets `written_at` to that creation (`executor._UNTOUCHED`).
  So a request the executor stopped with before its first send counts from its creation, and a later head ends it at once.
  One with any change between its creation and its first claim, or in place of a request with an attempt, keeps no time and waits as above.
  The limit: `written_at` holds only the writes of hubs that know the column.
  Where a hub from before the column runs beside this one while a release starts, or comes back after it, and claims and writes the request after this one claimed it, its write leaves the earlier time.
  A head pushed between the two and taken back before that write can then count as later and end the request `stale_head` although its merge went through.
  The pull request itself stays merged and the hub's row of it says so; only the request names the wrong end.
  This holds only for the requests such a hub writes, so it ends with the last of these hubs.
  The comment of the migration `20270101221700_merge_request_written_at` still says that every request without a time counts from its creation; this note holds instead.
  A push in the seconds around the write therefore leaves the request waiting for the proof, for at most its 10 minutes.
  Any other row leaves the request waiting for the proof or the end of its wait, as before note 21.
  Before, only an entry gone from the merge queue without an earlier attempt ended so; every other request held the new head back for up to ten minutes.
  A row outside the core repositories ends no doubt this way, since its head may be a push a session registered.
  Note 22: new with the follow-up of #5402.
  The proof of a merge may become known while its writer still waits for GitHub's answer, when no request waits yet and the event begins no pass.
  So an unclear answer reads the hub's facts under the claim before the request goes back (`executor._unclear`), and so does its last attempt before it ends `failed` (`executor._exhausted`): with the proof it ends `merged` in that pass.
  The first pass of a process looks at every request that waits for the hub's facts, as a pass an event began does, and an event during it begins the next pass (`basewait.news`).

  Properties that hold for every order of these events:

  - a merge proven before the request ended is recorded `merged` on exactly one request of the pull request, at exactly its pinned head, also where the proof arrives before the settlement and the person approves again, and where the settlement and the approval run at the same moment;
  - without proof no request is ever recorded `merged`;
  - the uncertainty of a request ends only by the proof, by GitHub's own answer read at a claim (`executor._retried`), by its deadline or by the person's next own order, never at once by a cancel alone, also one that came while its worker ran, with or without a writer;
    after GitHub's answer showed no merge, an `L` without a cancel mark goes on as an ordinary request and may end at once: `failed` with `attempts_exhausted` (or `unclear` or `read_failed`) at its last attempt (`_exhausted`);
    a cancel during that claim ends it `merged` at once where the proof is there and else makes it `S`: where a check of the claim sees the cancel, where the claim stops before a send (note 18) and, at the last attempt, where the cancel came while that read ran (note 19);
    a cancel of a request with an attempt that waits in GitHub's merge queue does the same once the writer took it out unmerged (note 18);
    without proof and without GitHub's answer, an `L` without a cancel mark whose claim's read of GitHub fails at its third attempt or later ends `failed` with `read_failed` at once, without a wait (`executor._unread`, the rule of `read_failed` above; Review 2 of #4464);
  - every state of `W`, `S`, `R`, `P`, `P+c` and `Pw`, and every marked `L`, may be ended once its wait passed, without a writer and through a freeze, once no lease that holds blocks it:
    from then a pass may end it, but the bounds and the order of note 17 decide which pass does;
    so it is eligible after the wait, not done at its end (with 21 bases due and no writer, the pass at the deadline ends at most 20);
    the exceptions, none of which ends without a writer and without proof:
    - an `L` without a cancel mark: it waits like every ordinary request (the row of `L` without a writer above) until the proof ends it `merged` (`_settle_tried`) or a writer's claim reads GitHub;
    - a request with an attempt that waits in GitHub's merge queue, marked or not: GitHub still holds it, so of the executor's passes only a writer's look ends it `merged` or takes it out of the queue, also where the proof is there (`executor.TRIED` leaves it out);
      a person's own order or rollout that finds the proof ends it `merged` as well (`requests._end_proven`, note 13);
    - a request an earlier hub put back with its cancel mark - as `lease_expired` by the former `_EXPIRED` (before the follow-up of #4452, note 12), as `read_failed` or `writer_unavailable`, or, before the follow-up of #4837, as `facts_pending`, `owner_changed` or `frozen` after a cancel that came after the last check of its claim (note 18) - is not converted;
      the proof ends one with an attempt `merged` (`_settle_tried`), and with a writer its next claim decides it, after an attempt by reading GitHub first, which ends it or turns it into `S` (Review 2 of #4464, finding 4; follow-up of #4614 and #4730);
  - the executor sends no second write for a request that may have merged;
  - no approval gesture counts twice, in no encoding;
  - a valid release text can always roll a recorded merge out once every text that ordered it expired, and it adds no record;
  - no wait of a rollout and a settlement closes a circle (one lock order, note 13).


  The person's own write in place of `S` is the person's own act through their own account, which the owner's rule of 2026-12-28 allows wherever GitHub does: GitHub's expected head and its refusal of a merged pull request judge it, so a pull request is never merged twice.
  A proof that arrives only after the request ended is no longer recorded on a request: the reader keeps the pull request merged, and auto-merge orders nothing for it (above).
- A writer that cannot begin (its token does not come) writes nothing: a request no cancel marked returns to `queued` with the reason `writer_unavailable`, without an attempt, and is taken again after `RECHECK_SECONDS` (one minute), so a revoked or broken key never loops every pass.
  A marked one does not return: its first write ends `cancelled`, a retry ends `merged` where the proof is there and else waits for the hub's facts as `S` (note 18).
- Every transition is audited (`pr.merge_request`) with the request, the origin, the state, the reason and the attempt; a person's own steps name the person as actor, the executor's steps name the hub, and the request's record keeps the person who asked.
- A row that follows a refusal of GitHub, of the merge call or of the enqueue, also keeps GitHub's HTTP status (`github_status`) and the class of its reason (`github_cause`, addendum of 2026-12-29).
  The class comes from GitHub's own words, from a closed list (`github_writer.CAUSES`): `workflows`, `queue`, `draft`, `head_moved`, `base_moved`, `review_required`, `required_check`, `merge_method`, `not_mergeable`, `forbidden`, `not_found`, `silent` (no message) and `other`.
  GitHub's text itself is never kept, as it may name a file or a branch; no decision reads either field, so every outcome stays as it was.
  The rows that carry them: `refused`, `cancelled` and `failed` right after such a refusal, `requeued` after an unclear answer (a moved base), at the begin of the wait for the facts and after an enqueue GitHub refused once sent (a `4xx` that is no rate limit, still `enqueued`), and `merged` where the facts prove the merge at the refusal.
  None carry them after a stop of the hub (`lease_expired`), a token never given (`writer_unavailable`), a refused read of GitHub, or a later pass.
- A read that fails in a look at an enqueued request leaves the request to its lease (`lease_expired`) or to its next look; the log line `merging.execute request failed` is the alarm for it (since Review 2 of #4187 at 515e2272 no read comes before a refusal is recorded).

**The base is taken in** (amendment of 2026-12-31, #4680; for every head behind its base since 2027-01-02, #5748; `agent_hub.merging.basetake`, `agent_hub.automerge.basestate`).
The waits named below describe the built state; since the [amendment of 2027-01-02](#amendment-of-2027-01-02-a-merge-never-waits) they are defects and no permission.

- **The rule**: light checks hold for the state of the base their head contains.
  Where the base has any commit the head does not contain, whatever files it changed, the hub does not merge on them: it merges the base into the head, the light checks of the new head run, and that head is merged.
  The head is behind when its merge base with the base is not the tip of the base (`basestate.Known.behind`); one that contains the tip is merged at once.
  Where the merge result is checked (below), that rule takes the place of this one.
- **Why for every moved base**: until 2027-01-02 the base was taken in only where it had changed a file the pull request changes too.
  On that day the hub merged DFXswiss/backend#7613 with green light checks, 19 commits behind and with no file in common, and the light checks of `develop` were red at the merge commit.
  Two changes of different files can break together, for example a renamed function and a new call of it elsewhere, and only checks on both show it.
- **What it costs**: one pull request of a base after the other, each with one run of the light checks.
  From a new head to its merge pass about 7.5 to 10 minutes, so about 6 to 8 such merges an hour into one base.
  A base that needs more turns the check of the merge result on, one run for up to 30 pull requests; `develop` of this repository has it.
- **What stays possible**: a base the hub has not heard of yet when it sends the merge, a check of the head before that the hub's mirror does not hold (below), and a merge a person makes or requests, which is checked against nothing here.
  Nothing else of the hub's own paths merges a head that is behind its base as the hub knows it, in any coordinated repository and whoever opened the pull request.
  The next checks of the base show it ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), consequences).
- **For which requests**: those of the hub's own paths in the core repositories, for pull requests the platform itself or a merge owner opened, never into `staging`, `main` or another release branch of the organization.
  What the hub keeps says which those are (`basestate.COVERED`), so no account and no branch is named in the code and nobody fills in a setting for it:
  - a task created the pull request (its row of the role `created`), whatever GitHub account its session acted with, so another account changes nothing;
    the row counts only while it is proven to be the creation of the present pull request (`admins.creation_counts`), so a foreign author stays foreign when the repository was replaced under the same name;
  - or its author is the platform's own App (`dfx_app.json`), or the confirmed account of a merge owner ([ADR-695](695-auto-merge-per-task-and-pull-request.md), `owners.AUTHOR`);
  - and its base is no release branch of the organization (`hub.org_release_branches`; without that row every branch counts as one).

  The repositories outside the core list keep the rule of before.
- **Where the hub may not write** (since 2027-01-02): a pull request of another author, or one into a base the organization names a release branch, reaches the hub's own paths too, for example by the link of a task.
  The hub writes nothing into it, so it cannot catch up by itself: behind its base its request ends `refused` with `base_unwritable`, and the guard of open pull requests may tell a session.
  Once somebody else took the base in, the new head is asked for and merged as every finished one.
  It holds no place and no other request up, and it waits for no place either, since nobody would take the base in again for it; its merge may cost the holder of the place one more round.
  The hub keeps the state of the base for these as well (`basestate.STATED`), at three reads of GitHub per build of the facts.
- **An organization without the row of its release branches**: the migration `20261229000500_org_release_branches` wrote one for every organization and the transaction that creates an organization writes it, so only a hub of before could have left one out during that deploy.
  For it the point above holds for every base.
- **No release waits for it**: `staging` and `main` are left out, and the merge assessment leaves a pull request from `develop`, `staging` or `main` of the same repository to a person, into whatever base (`release_base`).
  What the hub cannot tell apart is a release from a branch of another name into another base the organization names a release branch: it keeps release branches by name and no list of the branches they are released from.
  Such a pull request ends `base_unwritable` while it is behind, and a person's merge is not held.
- **The same checks again** (`basetake._MISSING`, since 2027-01-02): GitHub lists the checks of a new head one by one, and where a repository names no required workflow, the first green ones look like all.
  So the hub's own base merge is merged only once every automatic check that was green on the head before it is there again and green:
  - the workflows that `push`, `pull_request` or `pull_request_target` started, each by its event and its file, never by the names of its jobs;
  - the check runs of other Apps by App and name, and the commit statuses of other Apps by context.

  Left out are runs somebody started by hand, statuses of a person's account or of GitHub Actions, and the platform's own checks, which the kept facts already ask for.
  Meanwhile the request waits with `facts_pending`; after 30 minutes it ends `refused` with `checks_not_green`, never with a merge; during a freeze that end comes with the first pass after it.
  Its audit rows name the missing check (`missing_check`), since GitHub shows every check of the new head green then.
  The check is asked for before the place, so the 30 minutes run on also when the place ran out meanwhile and a younger request took it.
  The wait is one `claimed` and one `requeued` row: a pass only looks at the request, when new facts of the pull request are kept ([E-105](../KONZEPT.md#e-105)) and once a minute as the net (`executor._look_again`).
  It is claimed once the check is there, its time ran out, or facts kept since say that a check of the head failed.
  The end with `checks_not_green` also comes where the base renamed or removed a check, where its run is skipped on the new head, or where only a label starts it; the next push is compared with nothing.
  Compared is what the hub's mirror of GitHub's deliveries holds ([E-93](../KONZEPT.md#e-93)), without a read of GitHub; what it lacks of the head before is not missed.
- **A person's merge goes first**: a request of a person is never held by any of this.
  It takes the place of every request the hub itself asked for that is `queued`, whatever that one waits for; the hub's ends `cancelled` with `superseded`.
  That end says nothing about the head: the link's attempt is `outdated`, no refusal is counted, and the same facts may be ordered again (`automerge.store._executed`).
  While the person's request lives the hub orders nothing beside it; once it ended without the merge, for example because its grant ended, the hub's next pass orders the head again.
  A link is ordered again also after the person cancelled that request, as a link beside a person's cancelled request always was.
  A pull request without a link (origin `owner`) is not: a person's cancel, or a refusal of exactly the head, leaves its head to a person, as before (`merging.requests.GAVE_WAY`, `automerge.unlinked.head_asked`).
  A person's cancel of the hub's own request stays a refusal of the head, also where a person's own merge then ends that request `superseded`.
  Where the hub's request had an attempt, the person's begins with one too, so the executor first reads at GitHub whether that attempt merged the head.
  Three requests of the hub are not replaced, because a write of them may still take effect: one that runs, one in GitHub's merge queue, and one that waits with `merge_unconfirmed` or `merge_unconfirmed_workflows`.
  The person's request is then refused `duplicate`; such a request ends by itself, after 10 minutes at the latest where it waits for the facts.
- **When**: right before the write, after every other check of this section held, so no condition is weakened and nothing is written into a head that may not be merged.
  That includes the check `heavy test rows` ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)): while it is red, open or not judged, the assessment refuses the merge before the base is looked at.
- **The rows of the heavy runs stay valid**: a base merge by itself makes no run due again.
  `scripts/due_tests.py` counts the files the head changes against its merge base with the base, which is the taken tip afterwards, so only the pull request's own files touch a run, and the rows its commits entered still count.
  What the base brings can hold the new head for a reason of its own, and that check is not weakened for it:
  - the base has a newer row of the same run that failed (`state_of`);
  - the base changed the definition of the runs, so the pull request's files touch a run without a row (`touched`);
  - the base has a run without any row, which holds every pull request that contains it (`scripts/list_checks.py`, `own`).

  Such a head waits like every other head with that check, with its visible reason and the job that exists for it.
- **A lost start of the light checks** of a head the hub made this way gets the one recovery every head gets, on the proof that nothing ran (#4696, [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)); the base merge needs no rule of its own for it.
- **From the hub's own rows** ([E-93](../KONZEPT.md#e-93)): the pull reader keeps, with the facts of a head, the tip of the base, the merge base, the files both sides changed, the head's parents and whether GitHub verified its commit (`base_state`).
  GitHub cuts the files of a comparison at 300; a list that long is not used, and the directories of the pull request's own files at both commits decide.
  A directory GitHub says a commit does not have is an answer; a missing field, an entry out of form, a renamed file without its old path, a file with neither a status nor an old path and a part GitHub reported an error for are none, nor is a directory without a file the pull request changed there.
  A state that does not read is never taken for an answer: the request waits and shows it.
  A state older than the hub's newest merge into the base, or than the tip the reader saw, is read again first.
  Facts from before this rule reached the pull request have no state, so they are built once more instead of renewed without a build (`basestate.owed`).
  So is one older than a merge into the base whose answer was lost, since GitHub may have made it and its push event may be late.
  Such a merge still counts when its retry went back without a writer, and when a person's request took the place of its request.
  The mark for the new read is set in a transaction of its own, so the row of a pull request is never locked before the audit lock.
- **The call**: `PUT /repos/{r}/pulls/{n}/update-branch` with the judged head as `expected_head_sha`, through the operation `pull.base` ([ADR-1759](1759-one-github-app-for-dfx-agent.md) section 3).
  GitHub makes and signs the merge commit with the parents head and base tip, so [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) carries the clean reviews over.
  A base merge whose commit GitHub did not verify is never merged.
  GitHub merges the tip of the moment of the call, which may be newer than the judged one.
  So the hub knows its merge by the first parent, the head it sent a call for, and by a second parent on the base, never by the judged tip.
- **A merge owner's pull request keeps its exemption** over the hub's own base merge, where the hub proves the commit to be its own ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-31; `agent_hub.automerge.takenin`).
  An order that was never released for the send (no `sent_at`) proves nothing.
- **An admin's release of rules documents ends** with the base merge ([ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md)): the release names exactly one head, and the base merge makes a new one.
  The pull request then waits with `rules_release` until an admin releases the new head, also where the base merge is the hub's own.
  Since a base merge follows every move of the base, a released head that is behind always needs that second release; the new head keeps its place meanwhile, for 30 minutes at most.
- **Once**: the row of the base merge (`hub.base_take`) and the request's return to the queue commit before the call, and no lock and no claim is held during it.
  An answer that says nothing counts as sent, so there is one call per pair of head and base tip, whatever crashes or gets lost.
  Only a call that provably wrote nothing is sent again: one that never left the hub, or one GitHub turned away with a rate limit, a refused token or another `4xx` that names no refusal of this merge.
- **Checked again right before the send**: the provider mints a token between the order and the call, and meanwhile the pull request may be retargeted, become a draft or get a hold, and its request may be cancelled or replaced.
  So the call takes the way of the merge write (`policy.ProofLost`): once the token is there, the executor assesses the head again and checks in one transaction that the request still waits for exactly this call, that its authority, its head, its base and the rule above hold, and that nobody else works on the branch.
  The facts may have been built anew meanwhile, so it also judges them once more: where the head is behind no more, or where they are old or do not read, nothing is sent.
  The same transaction marks the row of `hub.base_take` used (`sent_at`), so one order allows one send; the provider refuses a call of `pull.base` without such a check.
  After a `401` the provider does not send it once more as it does other requests, since that would be a second send on one check: nothing was written, so the request is judged and ordered anew.
  What no longer holds sends nothing: the row becomes `unsent` with the reason, and the request is judged from the start.
  The window that remains lies between the commit of that check and GitHub taking the call: what changes in it is not seen.
  GitHub still refuses a head that moved (`expected_head_sha`), and the call merges only the base GitHub has for the pull request into its head, so it never moves a base.
  A call refused for a moved head ends the request `stale_head` as every moved head does, not `base_refused`: the head may be the hub's own base merge whose answer was lost and whose push event is late.
- **At most three in a row** until somebody pushes; then the pull request is not merged on the old result and shows the reason.
  The place below keeps the hub's own merges away, so only a person's merge, a push to the base or a place that ran out overtakes a pull request and costs it a round.
  After the third round its request ends `refused` with `base_rounds`, its place is free for the next one, and the guard of open pull requests may tell a session, whose push begins anew.
  An unsent order that is used again takes the next number after the calls made meanwhile.
- **Place** (built, and a defect since the amendment of 2027-01-02): while a pull request takes the base in and its checks run, every other waiting request of the same base waits with `base_place`.
  That holds also for one whose head contains the base: its merge would move the base and put the first one behind again.
  The older base merge goes first, so two never wait for each other, and each pull request reaches its merge after one base merge as long as only the hub merges.
  The place is held for 30 minutes at most, and it is free at once when the checks of the new head fail, the pull request closes or becomes a draft, or its request ends here.
  It is free too as soon as the facts of a head pushed since say that it is not the base merge: one with two parents, the ordered head and a commit of the base.
- **Order**: a free place goes to the request that was created first of those that wait for the base, and a later one never takes it before (`basetake._OLDER`).
  The executor claims in that order already, but only requests that are due: right after a merge the older one waits for new facts of its head, and a younger one with fresh facts could take the place each time.
  So while an older one that came as far as the base can go on, a younger one waits with `base_place` too, whether its own head is behind or not.
  An older one that cannot go on holds nobody: a draft, a failed check, a conflict, a moved head or base, a closed pull request, or work of a session or a conflict order on it.
  Facts that do not come hold the others for 10 minutes, counted from the begin of that wait or from their newest read.
  A person's merge waits for no place and no order.
- **How long a request waits for its place at most**: each pull request that goes first costs the run of its light checks, a few minutes as a rule.
  Its place is bounded by 30 minutes, and by three of them only where merges from outside the queue overtake it twice, with up to 10 minutes for its facts before.
  So with n older requests the wait is n runs of the light checks as a rule, and about n times 40 minutes at most, or n times 100 where others keep moving the base.
  The place of a pull request whose checks outlast it goes to the next one, and its new head then waits as a new request.
- **A wait that does not advance shows**: every view shows `base_place` with the time the request was created.
  Once it is 30 minutes old, the hub logs a warning with the repository, the pull request and the minutes each time the request is put behind another base merge (`executor._told_long`), so one line per place and none per pass.
- **Never beside other work**: not while a push or a rebase stands for a task that works on the pull request, nor while an order to fix its conflict stands ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md)).
  A task that only read the pull request or commented on it does not count.
  The parameters of an operation are sealed for the hub, so it cannot tell a push of such a task to another repository; the bound below limits that wait.
  A conflict GitHub finds at the call ends the request, and the existing order for a conflict follows from the facts read again.
- **No wait without an end**: a state that does not read, other work on the branch and a call GitHub does not take hold a request for 30 minutes at most (`base_since`), and a call without a new head for 30 minutes from its order (`taken_at`), whether the hub keeps a row of the base branch or only the facts of the head say where it is.
  Then it ends with its reason, the same head and base tip are never tried again, and the guard of open pull requests may tell a session.
  These ends also come during a freeze and while the writer is unavailable, when no pass claims the request (`executor._settle_overdue`); what it waited for and no longer does leaves it queued.
  Whether such a request ends and with which reason is decided under the lock of its base, on the facts kept by then (`basetake.OVERDUE_NOW`), so one that recovered since it was found stays queued.
  A state that is older than the base counts as one that does not read once it was itself read 30 minutes ago or earlier, in every pass and for every wait; one that became old only just now is read again first.
  A request whose head contains the base by its newest facts is not ended either.
  A call whose answer was lost ends there after its 30 minutes also where the base moved meanwhile, since no pass can order the next one.
  A wait that is over leaves no mark: once the base holds the request no more, or the rule no longer covers its pull request, `base_since` is empty again.
  So it is after a base merge that a freeze stopped right before the send: the time of the freeze does not count against the call, which is judged and ordered anew once the freeze is over.
  A request that waits for the end of a freeze is no wait for the base, and no pass asks the database for one because of it.
- **Nobody waits for one that waits**: after a request that only waits here the same pass takes the next one of the base, six at most.
- **It goes on at once**: the end of an operation or of a conflict order, new facts of a head and a place that becomes free begin the executor's next pass while a request waits, for the base or for the hub's facts of a merge (`merging.basewait`, in memory).
  Since the follow-up of #5291 a request with an attempt (`executor.TRIED`) counts as waiting for the hub's facts here too, since the proof ends it also without a writer, and a pass says that a request waits before it reads the facts of one.
  Without a waiting request nothing begins: each pass asks the database whether one still waits, and stops asking when none does.
  The first pass after a restart asks as well, and for ten minutes one pass a minute asks again, since during a deploy the process before may still put a request back.
- **No model turn**: the new head ends the old request `stale_head`, which tells nobody, and the guard of open pull requests leaves the pull request alone meanwhile ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 11).
  For auto-merge that end is no refusal where the hub sent its call for exactly this request and head (the row `sent` with `sent_at`; `automerge.store._BASE_TAKEN`): the attempt is `outdated`, no refusal is counted, and the new head is decided as every other.
  A call whose answer was lost stays `sent`, so it counts here as well, although GitHub may have refused it.
  The old head is not ordered again, also by a report that read its facts before the new head came.
  The link then shows `outdated` and never a refusal, also after a report without fresh facts or another wait in between.
  Every other `stale_head`, for example after a person's push or a call GitHub refused, still refuses the head and tells the task.
- **Audit**: each base merge is a row `pr.merge_request` with its reason, the head, the base tip and its count (`head_sha`, `base_tip`, `base_round`).

  | Reason | The request | What the hub does |
  | --- | --- | --- |
  | `base_taking` | waits | the base merge is ordered; the new head ends the request `stale_head` |
  | `base_place` | waits | the base merge of another pull request holds the place of the base, or an older request is next |
  | `base_session` | waits | a session or a conflict order works on the head; due again as soon as that work ended |
  | `base_unread` | waits | whether the head is behind did not read; it is read again |
  | `base_unconfirmed` | waits | no new head after 10 minutes; nothing is sent until the head or the base moves, for 30 minutes at most |
  | `base_rounds` | ends `refused` | three base merges in a row; a push begins anew |
  | `base_unwritable` | ends `refused` | behind its base, and a fork, a head the App may not write, another author or a release branch of the organization |
  | `checks_not_green` | ends `refused` | a check of the head before the hub's base merge did not come back green within 30 minutes |
  | `base_unverified` | ends `refused` | GitHub did not verify the commit of the base merge |
  | `base_refused` | ends `refused` | GitHub refused the base merge, for example for a conflict |
  | `base_unknown` | ends `refused` | whether the head is behind did not read for 30 minutes |
  | `base_occupied` | ends `refused` | a session or a conflict order worked on the head for 30 minutes |
  | `base_unsent` | ends `refused` | the call was not sent or GitHub did not take it for 30 minutes; nothing was written |
  | `base_lost` | ends `refused` | the call may have been made, and no new head came within 30 minutes of its order |

  A request that may hide a merge is never recorded `refused` here either; the table above decides it.

- **Load**: no new job and no statement while nothing waits, but at most eleven in the first ten minutes of a process; while a request waits, each pass asks whether one still does and which waits ran out.
  A request about to be merged costs four statements more at most, a fifth for the checks of the hub's own base merge, and one more where it waited for the base before; one that waits for a place or for its new head costs none, because the row it waits for leaves it out of the pass (`waits_for`).
  The order adds no statement: the one that reads the place also asks for an older request where the place is free.
  One that waits for an older request without a row is claimed again in a later pass, as one that waits for its facts is looked at again.
  An ordered base merge costs one assessment and the check right before its send besides, and a pass claims at most six requests of a base, the later ones only behind some that wait.

**The merge result is checked** (`agent_hub.merging.mergecheck`, amended on 2027-01-02 with #5748).
Two pull requests can each be green and turn the base red together: their light checks never saw each other.
So the hub's own automatic requests merge only where the light checks were green on the content the base will have.
Where this holds, it takes the place of the base merge above, so nothing is merged into the head and no new head has to be checked.

- **Where it holds is a setting**: the field `merge_result` of the organization's merge rule per repository and base ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), `hub.core_merge_rule`), no constant of the code and no feature switch.
  It is false without a row, kept by a save that does not name it, refused for `main`, audited in `org.merge_rule` with the values before and after, and set by an admin on the page "When the hub merges" or with `agent-platform repo merge-rule set --merge-result on|off`; `staging` takes no rule at all.
  The migration `20270102130500_merge_rule_merge_result` sets it for `develop` of DFXswiss/agent.
  The executor and the job read it with every decision, so a change counts at once; where it is off now, the group ends and the requests that wait for it go on under the base merge above.
  A repository without a light workflow the hub knows (`agent_hub.coordinator.light`) has nothing that could turn green: a save that turns it on there is refused, and a stored value counts as off, so no request waits without an end.
- **When a request merges**: it is in a group whose merge result was green, also when its head contains the newest base.
  The light checks of a head judge only what the head itself brings to the two lists of the release gate, and may be hours old; #5541 merged so and develop was red.
  Every other request waits `queued` with `merge_check`, and the guard of open pull requests wakes no session for it.
- **One run for several**: the job `merging.check` merges up to 30 waiting requests, the oldest first, into the branch `merge-check/<base>` at the newest base it knows, and starts the light workflows there once.
  A fresh group begins every six minutes at most, so the number of runs does not follow the number of pull requests.
  The job looks at once when a request begins to wait, a run on the group or the base ended, or the base moved ([E-105](../KONZEPT.md#e-105)); its interval is the safety net.
  The branch is deleted and created, never moved by force, and its merges carry GitHub's mark that starts no workflow.
- **Judged as the base judges**: on the branch of a group every reason of the two lists of the release gate fails the run, as on the base, at the time of the run and 45 minutes later (`scripts/list_checks.py --ahead`, `mergecheck.AHEAD_MINUTES`).
  So a row that gets too old before the base's own run ends shows before the merge.
  Until such a row is renewed the hub merges nothing but its renewal; nobody is blamed for it, because the hub counts a base with such a row as red itself (`mergecheck.AGED`).
- **The result ends when the base moves**: the hub follows the heads of the base back to the commit the group began at (`hub.core_branch_head`).
  Only merges of the group's own members may lie between; any other head, a head it cannot follow back, or a member that ended without its merge voids the result, and the rest is checked again.
- **Red**: the next group is the first half of the red one, and a green half merges.
  A head is the cause only when it was red alone in two runs, while the light checks of the base itself are green; then its request ends `refused` with `merge_check_red`, and the audit row names the run.
  So a test that is red only sometimes blames nobody for one red run, also not a head that was red before only beside another one.
  A base that is exactly a group the check found green counts as green although its own run was cancelled or still goes on.
  While the base has no result otherwise, such a head rests until the base has one or moves, and the others go on.
- **A red base** blames no head: the waiting heads are tried together, so several renewals that are green only with each other merge, and then each alone, the newest first, so one repair merges beside heads that are red by themselves.
  A head that comes later begins a new group of all, and 30 minutes after the last one everything is tried again, so a repair that was red by chance gets another run.
  Two repairs that are green only together are not found while a third waiting head is red by itself; a person merges one of them then.
- **A conflict inside a group** leaves that member out for the next group; one with the base itself has its facts built again, and the existing order for a conflict follows.
- **A merge GitHub refuses** (`403`, `404`, `422`) leaves that member out and the others go on; after three builds its request ends `refused` with `github_refused`.
  Any other answer, or a branch another process created anew meanwhile, fails the build, which is done again after a minute.
- **Nobody is held who was not before**: a person's own request, on the platform or on GitHub, is never held by this rule, and neither is a release base.
  A merge by hand ends the result of a running group; replayed on the merges of seven days with half of them by hand, a request then waits 8 minutes as a rule and 21 minutes at most for nine of ten.
- **What it does not see**: a merge by hand whose push event did not arrive when the write is sent, and the states between the merges of one group, of which only the last was checked.
  The heavy runs are not part of it.
- **Kept** in `hub.core_branch.merge_check`, one value per base, without a table or an index of its own; each write names the value it was decided on, so two processes never build the same group.
  Each change keeps the row with its old value in `hub.row_history`, as every change of that table does.
- **Load**: one statement every ten seconds and per announced change of a branch while nothing waits, and about ten for a look at a base with a group.
  A group costs at GitHub two calls for the branch, one per member and one per light workflow, and for each of the first ones a new token; the result is read from the mirror of GitHub's deliveries ([E-93](../KONZEPT.md#e-93)).
  A request that waits is left out of the executor's pass, so it costs none there.

### 5. The decision engine decides, the executor obeys

- The executor asks one assessor (`agent_hub.merging.policy.Assessor`) whether exactly this pull request at exactly this head may merge now, and with which policy version and method.
- The assessor is `agent_hub.mergepolicy.engine.HubAssessor` of [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md), the hub's one merge assessment of ADR-1658 over the hub's own fresh facts and kept inputs of the head; the hub's start puts it in place.
- The policy version a request is pinned to is its `VERSION`, computed without a read and pinned also while the executor is off or its assessor not yet in place (`requests._insert`); a deployment with other rules refuses older requests with `policy_changed`.
- The trusted configuration is the one the hub's reader keeps with the facts (`mergepolicy.inputs`, ADR-1688); the writer reads nothing for the assessment.
- The condition `criteria` (ADR-1316 D-7: the workgroup's merge criteria, protected branches and separate duties) lives in the device-held workgroup settings, which the hub cannot read.
  The hub's merges keep every one of these constraints as the workgroup set them; the hub's own conditions (A38 reviews, checks, explicit grants, a merger App that is no author) never stand for them (the owner's order of 2026-12-19).
  Until the owner switches `merge_criteria_hub` on the assessment fails on `merge_criteria` and the hub merges nothing; with it on, the assessor applies the workgroup's constraints as the hub keeps them (`HubAssessor.criteria`) and fails on `merge_criteria` while it keeps none of the request's workgroup.
- A person's request (under a grant) passes on the verdict `merge` or `person`: the person asked through the Agent, which is what `person` asks for.
  A request of the hub's own paths passes only on `merge`.
  Every other verdict fails with its first failing rule.
- `HubAssessor` is put in place at the hub's start whenever `merge_executor` is on (`engine.install`); without it the assessor is `Unassessed`, which knows no policy version, so the executor refuses every request with `assessment_unavailable`, fail-closed.
- The executor never runs code of the pull request and never weakens a condition: an assessment that is missing, unreadable or of another head fails.

### 6. Emergency freeze

- `PUT /v1/orgs/{org}/merge-freeze` (`org:admin`, never a session) with `{frozen}` freezes or thaws every merge of the organization at once; `GET /v1/orgs/{org}/merge-freeze` (`org:member`) shows it with who set it and when.
- The freeze holds no free text: the hub keeps no text a person typed in the clear, so why it was frozen is said where people talk.
- While frozen, the executor claims nothing of the organization but its requests that wait in a merge queue, which it takes out of the queue (section 4), and those that wait for the hub's facts after a refusal that may hide a merge, a cancel marked or not, settled without a write (section 4).
  A wait for the base that lasted 30 minutes ends during a freeze too (section 4).
  New requests are refused `conflict` reason `frozen`, and queued requests wait; a running request checks the freeze right before its write.
- Freezing and thawing are audited (`org.merge_freeze`); the workgroup switch of ADR-695 stays the emergency stop of auto-merge as well, and the executor checks it for every request of the hub's own paths (section 4).

### 7. Staged behind safe defaults

- The executor runs only while the switch `merge_executor` of `features.json` is on for the hub's environment, and the routes exist only while the switch `merge_requests` is on.
- Its writer is `agent_hub.merging.github_writer.AppWriter` with the one existing GitHub App of DFX Agent (`dfx-agent`, App 6080269; the owner's decision of 2026-12-19, superseding a separate merge App of D-1 of ADR-1316).
  It holds no key and exchanges no token: it asks the hub's shared credential provider (`merging.policy.TokenSource`, `merging.jobs.tokens_of`; without it the writer stays fail-closed) for a token of exactly the request's repository and exactly the operation's permissions.
  `READ` serves its reads, `WRITE` (`contents` and `pull_requests` write) the merge and the merge queue's mutations; never an installation-wide token, also not as a fallback.
  The job wires the writer once at its first pass; without the shared provider it stays fail-closed (`Unconfigured`): the executor claims and changes nothing, and every queued request waits as it is.
  Three kinds of work need no write and go on without it: a request that waits for the hub's facts after a refusal that may hide a merge, which it settles (section 4), a wait for the base that lasted 30 minutes, which it ends (section 4), and a running request whose lease ran out, which it returns to the queue, since such a lease holds its base for nobody (Review 2 of #4445 at 3f45d4e5).
- It is the hub's one GitHub merge writer: a person's request, auto-merge, a merge order and the coordinator reach GitHub only through the executor and this writer (section 3).
  No other module of the hub holds a merge writer, a merge token or a variable of its own for one, and there is no App, installation or key of its own for merging: the provider holds the hub's key of App 6080269.
- The process writes of the working mode `coordinator` (the owner's decision of 2026-12-21 that the header names, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6) take this credential path - the hub's shared credential provider of App 6080269 - but not this writer:
  by [E-93](../KONZEPT.md#e-93) point 7 the merge executor sends only the approved merge of the checked head and the merge of the base into it (section 4).
  The review comments, the label `ci` and the closing comment are written by the hub's coordination executor, the job `coordinator.writes` (`agent_hub.coordinator.writes.Coordination`), through the provider's role `coordinator` and its operation `pull.comment` (`pull_requests` write, `metadata` read, the paths of a comment and an added label; no `contents`, so it moves no ref);
  it only adds a comment or a label, never deletes, edits or pushes, and only what a job of the coordinator's state machine produced, each write at most once, outside every request and transaction.
  Ready comes with the open pull request #1939 (WP-29b).
- Only the hub's shared provider holds the App's signing key; a token lives in the hub's memory only and is never handed to a device, a session, a work VM, a log line or an answer.
- While the executor is off, requests and grants are recorded and shown, so the web client, the agent tool and the orchestration can be built and tested against them (sibling tasks 3, 4 and 6), and nothing merges through them.

## Consequences

- A person merges only through the hub and only what an admin granted them, at the head they saw.
  Since 2026-12-28 a person also merges through the platform with their own GitHub account what GitHub lets them merge (amendment of that day).
- Releases (`staging`, `main`) have an explicit route with grants of their own; nothing automatic reaches them.
- Losing rights, a revoked grant, a moved head, a new policy version or a freeze stops a queued merge before its write.
- Until the shared provider is in place and the switches are on, nothing changes in production: auto-merge still runs through the device, and people with write on GitHub still merge what stays with a person.

## Alternatives considered

- **Reuse the merge orders for single requests**: an order covers every pull request of a person and lifts only `not_eligible`; a request is a single, pinned act with its own authority, and mixing both would blur who decided a merge.
- **Grant by role (every write member may merge)**: an implicit grant, which the mandate excludes.
- **Hand the merge account's token to the device for requests**: general token delegation, which the mandate excludes.

## Amendment of 2027-01-02: a merge never waits

The owner's rule of 2027-01-02 for every merge the hub makes:

- A pull request that fulfils the merge conditions is merged in the pass that sees the last one fulfilled.
- When the hub has to take the base in first (section 4), it does so at once, and it merges as soon as the light checks of that head are green.
  The reviews hold over that merge ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md#amendment-of-2027-01-02-every-clean-merge-keeps-the-reviews)), and none is asked for again.
- No merge request waits in a queue until the base has moved on and its head is stale.
  That covers the place of another pull request (`base_place`) and every other wait of section 4 whose cause lies in the merge process.
- Every wait inside the merge process is a priority 1 defect.
  The Agent API reports it with its cause and its beginning, and it is repaired, never accepted; a bound such as the 30 minutes of section 4 limits the harm and permits nothing.
- No such wait are the light checks that run at the new head, and a merge condition that is not fulfilled: a missing release, a freeze, a hold or an opt-out a person set, or a conflict.
- No condition of the merge is weakened: the executor still judges the head right before its write.

## Amendment (2026-12-18): Owner decision of 2026-12-18: a dedicated right

The owner, 2026-12-18, verbatim: "ich will das vollständig umgesetzt haben, nichts anderes, jetzt umsetzen! so wie ich es verlangt habe, nichts anderes!!!"
The orchestration of the hub-only merge series read it as: who sets and revokes merge grants and freezes merges gets a dedicated right, not every admin of the organization.
It amends sections 1 and 6; every other section stays as it is.

- A merge manager (`hub.merge_manager`, migration `20261218190121_merge_managers`) names one person of an organization; at most one live row per organization and person, at most 100 live per organization.
  A manager is ended, never deleted (rule E-66), and the table keeps its old values in `hub.row_history`.
- `GET /v1/orgs/{org}/merge-managers` (`org:member`, read log `org.merge_managers`) answers `{managers, cut, can_manage}`: every live manager and the newest 100 ended ones, newest first; `can_manage` is true when the caller is a live manager and an active member.
- `POST /v1/orgs/{org}/merge-managers` with `{person_id}` and `POST /v1/orgs/{org}/merge-managers/{manager}/end` (`org:admin`, never a session: `403 mode_needs_instruction`) appoint and end a manager and answer the manager.
  The person must be an active member (`400 request_invalid` at `/person_id`); the same live manager again and ending an ended one change nothing; audit `org.merge_manager` and `org.merge_manager_end` `{person_id}`.
- Setting and revoking a grant (section 1) and freezing and thawing (section 6) need an active member of the organization who is a live merge manager; an admin who is no manager is refused `403 forbidden` with the reason `not_merge_manager`.
  A session stays refused (`403 mode_needs_instruction`), and every other check stays.
- Ending a manager takes the right at once and ends no grant the manager set: the executor's checks of a queued request (section 4) do not change, so a grant stays valid when its setter stops being a manager.
- `GET /v1/workgroups/{wg}/merge-grants` and `GET /v1/orgs/{org}/merge-freeze` gain `can_manage` (additive), so a client shows the controls exactly to whom the hub allows them.
- `GET /v1/orgs/{org}/audit` gains the filter `target` (a `target_id`, printable ASCII up to 128 characters), combinable with every other filter, so the history of one merge request is read without paging through the workgroup's audit.
  A target can hold millions of rows (every read of an org route names the org), so a list with `target` reads at most 250 of the target's newest rows per request and filters only them (Review 2 of #1687); a page the window does not fill names in `next_before` where the next one goes on, and `next_before` null is still the end.
  The window orders by `(- seq)`, an order only the expression indexes `audit_org_target_newest` (`org_id`, `target_id`, `(- seq)`) and `audit_org_target_action_newest` (`org_id`, `target_id`, `action`, `(- seq)`) return (migration `20261218203702_audit_target_action`, built concurrently), so no custom or generic plan walks `audit_pkey` over other organizations' rows (Review 2 of #1709).
  Each index holds a predicate only its own window proves (`seq > 0`, `action IS NOT NULL`), and a cursor above 2^53 - 1 is `400 request_invalid`, so every bound is a bigint of the index.
  An `action` that names one action without dotted children narrows the window through the second index, so such a page fills; the index `audit_org_target` of migration `20261218190123_audit_target` serves no read any more and is dropped; every combination holds 100 ms per request and statement (hub-call inventory M52).
  Since migration `20261228204042_audit_target_ranges` this window is an admin's alone: where it ended told a member of rows this member may not read, so a member's list with `target` goes down ranges of readable rows (`agent_hub.audit.walk`).
- The new routes and the filter exist only while the switch `merge_requests` is on.
- Measured in `tests/platform/hub/merging/test_merge_managers_timing.py` (ADR-1191).

## Amendment (2026-12-19): the hub keeps every workgroup's merge constraints (section 5, ADR-1316 D-7)

The owner's order (ADR-1316 D-7): the hub keeps every existing merge constraint of a workgroup itself and applies it to its own merges; it never substitutes weaker criteria.
It amends section 5; every other section stays as it is.

- The constraints - the merge criteria (`passed_verdicts`, `verdict_profile`, `checks_green`, `github_approvals`), `separate_duties` and `protected_branches` - live in the workgroup's `settings.workgroup` events, sealed with the workgroup key, which the hub never gets.
  A holder of that key publishes them in the clear, with the `scope_seq` and ID of the settings event they mirror (`hub.wg_merge_constraints`, migration `20261219132049_wg_merge_constraints`, one row per workgroup, its old values in `hub.row_history`):
  - a person with `wg:write`, never a session: `PUT /v1/workgroups/{wg}/merge-constraints`, sent through the Agent API by the web client and `agent-platform wg settings` right after every save (a workgroup without any settings event publishes `scope_seq` 0, the defaults);
  - never a device: a device coordinates nothing ([E-88](../KONZEPT.md#e-88), ADR-1316; [E-78](../KONZEPT.md#e-78): runner devices get no new functions), so neither a runner step nor a device route publishes them.
  A workgroup no person published has no kept row: the hub never hands its merges over, and its finished links wait `constraints_unjudged` (fail-safe; WP-29a: no device merges them).
- The hub keeps a publication only when it names exactly the newest `settings.workgroup` event of the workgroup scope it holds (`409 conflict` `settings_stale` otherwise; index `event_wg_settings`, migration `20261219132050_event_wg_settings`).
- The clear copy is bound to the sealed settings by their author, the `author_kind` and `author_id` the hub verified with the settings event:
  - a person sets the row of an event only when that person or a connected agent of theirs wrote the event (amendment of D-7 of 2026-12-31 in [ADR-1316](1316-hub-work-runs-only-on-the-hub.md)); any other publication only confirms a kept row, and without one it is `409 conflict` `not_settings_author`;
  - the same constraints again change nothing; other constraints for the same event, from anyone, dispute the row (`disputed_at`) and are answered `409 conflict` `constraints_mismatch`.
  A disputed row is never set again for its event, and the check refuses the workgroup's merges with `merge_criteria` until the next settings event is published: the hub cannot tell which publication is true, so it trusts neither and never merges on values that may be weaker than the sealed ones.
  Every kept publication is audited (`workgroup.merge_constraints`, actor the person, the patterns only by their number), a dispute as a `rejected` row with `disputed`; `GET /v1/workgroups/{wg}/merge-constraints` (`wg:read`) shows them with `newest_seq`, `current`, `disputed` and, as `state`, what they mean for the workgroup's merges (`current`, `stale`, `disputed`, `unpublished`).
  A person's request refused only because they were not current goes back to `queued` after the publication that makes them current; every other refusal stays final (amendment of D-7 of 2026-12-31 in [ADR-1316](1316-hub-work-runs-only-on-the-hub.md), "Resume").
- The module seam `engine.WORKGROUP_CRITERIA` is `KeptCriteria`, so `engine.keeps_criteria()` is true; `install` binds it to the hub's clock, and the executor runs it in `HubAssessor.assess` right before every write under its lease (`no_kept_criteria` stays the fail-closed default of the assessor).
- With the switch `merge_criteria_hub` on, the assessment's seam `criteria` is `agent_hub.mergepolicy.constraints.KeptCriteria`, which refuses a request, never treating a missing fact as met:
  - `merge_criteria` when the workgroup has no kept constraints, they mirror an older settings event than the newest the hub holds, or they are disputed;
  - `branch_protected` when the base matches a protected-branch pattern, as the device matches it or without case: the hub never merges a protected base;
  - `merge_verdicts_unread` when the criteria ask for passed verdicts: the parameters and results of `review.verdict` are sealed for the hub and it keeps no verdict of its own, so it counts none;
  - `separate_duties_unread` when `separate_duties` is on (below);
  - `facts_unread` when checks or approvals are asked for and the hub's kept facts are not fresh for exactly the pinned head, or its checks did not read in the build;
  - `checks_not_green` when `checks_green` and the state of every check run and status of exactly the head (`hub.core_check`, the device's rule, the hub's own status left out) is not `success`, also for a head without any check;
  - `approvals_missing` when fewer approving GitHub reviews of exactly the head than `github_approvals` are kept (the hub counts only approvers who may write the repository and no App; for the release of DFXswiss/agent alone also the App's review a person's passkey approval ordered, [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 7).
- `separate_duties` asks that no identity that made, pushed or rebased a commit of the head merges it.
  Since the owner's decision on one App (section 7) the hub merges as the same App of DFX Agent that also authors and pushes the agents' commits, and the hub keeps no record of who made or pushed the commits of a head, so it cannot show that the rule holds.
  It fails closed: a workgroup with `separate_duties` on is refused (`separate_duties_unread`), and its finished links wait `constraints_unjudged` for a person's merge (WP-29a).
- Auto-merge hands an attempt to the executor per link (section 3, `agent_hub.automerge.store._hand_over`): only for a link whose workgroup has kept, current, undisputed constraints without passed verdicts and without separate duties (`constraints.judged`, one statement per report for every workgroup of its links).
  Every other link waits `constraints_unjudged`, so the executor never receives a link it would refuse whatever the head is; nor a link of an organization its writer cannot write for now (section 3, `_writable`), which it would never claim and which waits `executor_unavailable`.
- A refusal of a judged workgroup's criteria of exactly the head (`branch_protected`, `checks_not_green`, `approvals_missing`; `merging.policy.HEAD_CRITERIA`) is the request's reason itself, not `assessment_failed` (section 4).
  Auto-merge takes it as a refusal of the head (`refused`, the facts kept) and orders again on new facts, an approval or a green check, as it did for a device's refusal before WP-29a (`agent_hub.automerge.store._executed`).
  `facts_unread`, `merge_criteria` and every other failed assessment stay `assessment_failed`, counted as unclear; `facts_unread` of facts that are not fresh is no refusal since the amendment of 2026-12-22.
- What a person decides: a workgroup whose criteria ask for passed verdicts stays refused (`merge_verdicts_unread`) until the hub keeps verdict records of its own or the workgroup drops the criterion.
- The owner's decision (2026-12-19, fail closed): a workgroup with `separate_duties` on stays refused on the hub (`separate_duties_unread`) until the hub keeps who made and pushed each head's commits and merges as an identity that made none of them, or the workgroup drops the rule; since WP-29a its finished links wait `constraints_unjudged`, and a person merges them.
- Every route and statement holds 100 ms (ADR-1191, hub-call inventory M60, `tests/platform/hub/merging/test_merge_constraints_timing.py`).

## Amendment (2026-12-22): a request without fresh facts waits for them (section 4)

On 2026-12-22 agent#2035 was refused three times and agent#1980 and #1811 once with `assessment_failed`, blocker `facts`, although each was finished: the hub had no fresh facts of the head, and a person merged #2035 by hand.
No fact of a head fails while the hub has no fresh facts of it, so such an assessment refuses nothing.
The assessor answers `facts_pending` (`merging.policy.FACTS_PENDING`), also where the workgroup's kept criteria found no facts to judge (`facts_unread` with an assessment of verdict `unknown` on the rule `facts`).
The executor puts the request back to `queued` without an attempt, with the reason `facts_pending`, audited `requeued` once.
It then only moves its `looked_at` in the executor's passes (every 10 seconds, `merging.jobs.INTERVAL_SECONDS`; at least `FACTS_RECHECK_SECONDS`, 5 seconds, apart) until the kept facts of its head are fresh as the assessor judges them (`hubfacts.fresh`), and claims and assesses it again then.
A waiting request holds back no younger request of its base: the same pass takes the next one (up to `PENDING_PER_BASE` waiting requests per base and pass).
It claims it at once, so that `revalidate` ends it, when the reader's row no longer holds its head, base or open state or its authority ends.
After 30 minutes from its creation (`FACTS_WAIT_SECONDS`) it is refused `assessment_failed` with the blocker `facts_pending`.
A request whose assessed facts moved before its write waits in the same way: the second check and the check right before every send ask for exactly the facts assessed (#4601, [ADR-3826](3826-the-hub-judges-the-database-change-notice.md), second amendment of 2026-12-30).
The reader builds the facts of a pull request a live request names first (ADR-695, addendum of 2026-12-15, amendment of 2026-12-22).

## Amendment (2026-12-28): a person's own act beside the merge request

[ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) (rule [E-102](../KONZEPT.md#e-102)) amends sections 1, 2, 4, 5, 6 and 7 for one case: a person who merges through their own connected GitHub account, in the browser or with a confirmed request of their own agent ([ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md)).
A merge request of the hub, whoever asked for it, keeps every condition of this decision.

- Section 1: such an act needs no merge grant.
  GitHub judges the right of the person's account at the write, and the page offers the act by the role GitHub gives that account.
- Section 2: it is an act of the organization (`POST /v1/orgs/{org}/person-acts`) and needs no task that links the pull request.
- Sections 4 and 5: this executor and its assessment do not judge it.
  The person names every open condition of the platform instead, and the hub refuses a list that leaves one out.
  An open check in that list covers every check ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
- Section 6: a freeze holds the hub's merges and those of agents; for the person's own act it is one of the named conditions.
- Section 7: the hub's merge writer stays the one that merges for the hub.
  The person's merge is written by the central executor of [ADR-538](538-a-runner-is-only-hardware.md) with the person's account, once and with the head pinned.
- The act is audited as `pr.person_act`.
- A release of DFXswiss/agent into `main` goes with its approval ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 16).
  Its merge request names the act (`person_act`), this executor never claims it, and the job `personacts.settle` ends it by the hub's own facts.

## Amendment of 2026-12-28 (ADR-3765)

[ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) assigns repositories to workgroups and moves the rules of a repository out of the workgroup.
Nothing of it is built yet; until its packages are deployed, the sections above describe the built state.

- **Grants** (section 1): a merge grant names person, repository and base; the workgroup only says where it came from.
  It has effect only while the person may write to the repository (see the executor below).
  Who sets and revokes one stays as decided on 2026-12-18.
  Every open grant is kept; two of the same person, repository and base become one with the later end, and admins see each whose effect gets wider.
- **Constraints** (amendment of 2026-12-19): the merge criteria, separate duties and protected branches are rules of the repository, which an admin of the organization sets and the hub holds in the clear.
  The publication by a member, its binding to the sealed settings event and the dispute decide nothing from the cutover (package RA-05) on and are removed afterwards, because there is no sealed original any more.
  What each criterion checks and how it refuses stays as it is.
- **The executor** (section 4) also makes the write decision for the repository when it takes a request and again right before the write.
  A request of a session is judged for the workgroup of its task.
  A request a person makes, whichever link it was opened from, needs one workgroup, not archived, that holds the repository's assignment and in which that same person has write access.
  Reading there is not enough, also not together with write access in another workgroup.
  An admin of the organization passes by role, so an admin's own merge needs no assignment.
  A person's own act ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)), also the merge request of a release that names one, needs only that the person reaches the repository, no write access.
- **Carried over**: today's values stay.
  Where several workgroups with a repository differ, the strictest value holds, and admins see each difference before the cutover.
  The verdict profile has no stricter value, so an admin chooses it.
  Because this executor refuses every merge while passed verdicts are asked for or separate duties are on, an admin also chooses where the strict value would stop the merges of another workgroup.

## Amendment of 2026-12-29: every admin has the same means

The owner, 2026-12-29, verbatim: "er ist genauso admin wie ich, da darf es nichts geben was er kann und ich nicht".
On that day the hub refused a merge owner's order to merge finished pull requests of another repository with `no_grant`, and the grant that was missing with `not_merge_manager`, while another admin of the same organization could set it.
Nothing but a row of `hub.merge_manager` separated the two, and either could write that row for themself.
This amends sections 1, 2, 4 and 6 and the amendment of 2026-12-18; every other section stays as it is.

- **Managing** (sections 1 and 6): every active admin of the organization sets and revokes grants and freezes and thaws, by the role and without a row (`merging.managers.is_manager`).
  A merge manager stays the way to give this right to a member who is no admin; an admin appoints and ends one as before.
  A member who is neither is refused `403 forbidden` with the reason `not_merge_manager`, and a session `403 mode_needs_instruction`.
- **Requesting** (sections 1 and 2): an active admin needs no grant for their own request into a base that is no release branch (`merging.grants.admin_merges`).
  Release branches are `staging`, `main` and every name of the organization's own list ([ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md), `hub.org_release_branches`; without that row every branch counts as one).
  Such a request names no grant (`grant_id` null, migration `20261229150000_admin_merge_request`), also where one exists, so revoking that grant stops nothing the role allows.
  A merge owner (ADR-695) is always an active admin, so this covers them in every repository the hub keeps for the organization.
- **The workgroup** (section 2): an active admin asks for and cancels a merge in every workgroup of the organization that is not archived, without write access of their own (`merging.grants.may_ask`).
  Otherwise two admins would still differ by the workgroups each had joined, and an admin can give themself write access at any time.
  The same rule holds for the auto-merge setting of a linked pull request (`automerge.store.set_link`, [ADR-695](695-auto-merge-per-task-and-pull-request.md) section 10) and for its conflict auto-fix (`autofix.setting.set_setting`, [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) section 7).
  Two settings stay with write access, which an admin can give themself at any time.
  The merge constraints of a workgroup belong to its settings, which only a person with write access saves: once a settings event exists, only its author sets the copy of it.
  While a workgroup has no settings event, every person with write access can publish constraints (`scope_seq` 0, amendment of 2026-12-19), and an admin without it cannot.
  That stays so, because the constraints become rules of the repository that an admin sets ([amendment of 2026-12-28](#amendment-of-2026-12-28-adr-3765)).
  The working mode `auto_merge` changes the task itself, and the setting of its pull request has the same effect on the merge.
  The hub's workflow starts take an admin by the role as well, there without a look at the workgroup (`workflowruns.target`).
  Everybody else still needs `wg:write`; reading the workgroup's requests and grants stays `wg:read`, which every admin has in every workgroup of the organization ([ADR-058](058-admins-read-every-workgroup.md)).
- **Before the write** (section 4): the executor asks the same again, for a request with or without a grant.
  An admin who lost the role or a workgroup archived meanwhile ends it `rights_lost`; an admin who lost the role but has write access and a pinned grant goes on under both.
  A base that became a release branch ends only a request without a grant, because a pinned grant names its base.
- **Unchanged**: every check of the head, the freeze, the link to a task and the release route, whose approval still needs `wg:write`.
  A request of a session (`github.merge`, [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)) still needs a grant of its task owner, also of an admin.
  What an agent may do for its person follows that person in the settings above: the session of an admin can set auto-merge `off`, and nothing else, in every workgroup that is not archived, and the admin's other agents set what the admin sets.
- **Why this gives nobody more power**: an admin could already appoint themself and then grant themself every base.
  The two steps protected nothing and made equal admins differ by what each had clicked.
- **Alternative rejected**: a row for every admin written by a migration and with every new admin.
  It would be a second copy of the role that can drift from it, which is the defect itself.
- Measured in `test_merge_managers_timing.py` and `test_merging_timing.py` of `tests/platform/hub/merging` (ADR-1191).
