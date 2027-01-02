# ADR-608: Every session working on a pull request learns of its merge conflict

Status: Accepted (2026-12-04); amends [ADR-014](014-pull-request-model-deferred.md) (the hub keeps the merge state of
each link, addendum KOR-48), [ADR-084](084-fix-conflicts-by-merge-commit.md) (the merge state of a link
is kept at the hub, "no ... state"), [ADR-352](352-base-into-task-branches-in-seconds.md) (section 3: the pull requests the keeper looks at, and one notice per conflict state instead of per base tip) and
[ADR-497](497-a-moved-target-branch-is-never-a-reason-to-wait.md) (the keeper's notices), and in their texts on what
`pr show` reads [ADR-107](107-captured-tasks.md) (point 9) and [ADR-386](386-migration-numbers-of-parallel-pull-requests.md)
(the migration finding).
Amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) ([KONZEPT
E-72](../KONZEPT.md#e-72)): the read of section 2 acts for the task owner while the owner still writes in the
workgroup (`acting.writing_owner`, as the keeper's round), whoever started the last turn (`owner_gone`/`no_owner`
otherwise); the keeper therefore skips no session for lacking a person of its last turn, and the watch tells an idle
or suspended session itself only for a pull request the task only continues or a protected head branch; the person
of the last turn, or the one sealed into a relayed notice, is the attribution of a notice in the audit only.
The watch on the
runner device, which reads pull requests with a person's identity and derives two keys from the workgroup key
(04-crypto.md section 4.11b), moves to the central executor of [ADR-538](538-a-runner-is-only-hardware.md) in
task `01a2518c-af98-7b51-808d-c693b4c428b2` (ticket number 823, "ADR-538 P4: move the runner-device
functions of #433, #524 and #608 to the central executor"); that finding is handled and fixed there, not here.
Amended 2026-12-14 (rule E-83): [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) sections 3 and 6 decide that for a pull request of a core repository a device's involvement row (ADR-650 section 1) also carries `pull: {repo, number}` in the clear and that the hub reads that pull request's merge state itself;
by that decision the links, their tags and the conflict watch of this ADR stay as they are for every pull request, and the watch's reports remain the source of the notices to sessions.
Amended 2026-12-22 (merged and closed pull requests counted as open on the "Pull requests" page): a closed task's link
without an outcome, whose watch row names a pull request the hub's records tie to the link's own task in a repository
the hub's reader keeps current, gets the reader's state on its watch row from the hub itself (`watch.reader_ended`, the
job `contexts.pr_watch_outcomes`) - `merged` or `closed` when the reader keeps it ended, `checking` (open again) when
the stored state is `closed` and the reader keeps it open again (reopened); a stored `merged` is final.
No device is asked and nothing is read at GitHub ([KONZEPT E-88](../KONZEPT.md#e-88),
[E-93](../KONZEPT.md#e-93)), the task stays closed; every other link of a
closed task keeps its last state and stays open (§4).
Amended by [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) (2026-12-14): behind the feature switch `auto_fix_conflicts` the hub orders the fix of a conflict of a task's pull request as priority 1 (its sections 4 to 6), and the assignment item carries `auto_fix {open, fixing}`, whose pull requests get no conflict notice of the device's own (its sections 6 and 13).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone - no platform commit lands on a task branch, and the conflict watch itself tells every watching session in every live state (`watch.NOTICE`, in the tick of the daemon task `github_pr_watch`), where the summary,
section 2 and the texts below say "through the keeper" or "the keeper's tick"; the keeper's migration note is the refusal text of `github.merge` (`github.migration_note`), and the transfer kinds `keeper_export` and `keeper_import` are refused.
Amended by [ADR-2431](2431-multi-session-routes-place-after-the-answer.md) (2026-12-24, ADR-1191): a report of `POST /v1/device/pr-watch` starts at most one task (five until #2638, two until #3005), the first in the order of its items among those whose start the conditions of this decision allow.
The report decides them before its locks and again under the task's lock, and a refused task takes no place; it creates the sessions waiting for the scheduler's worker, and the notice of a further allowed task is kept, answered `waits` and started by one of the device's next reports.
Amended 2027-01-02 (#5760): a conflict is the pull request on one head until a clean read, the tip of the base is no part of it, a session gets one prompt per conflict, and the hub orders a reminder of a conflict that stands still.
Section 7 is the rule; where the texts below bind a conflict, its key or a notice to a base tip, section 7 holds.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: The hub assigns every linked pull request of every open task - whatever opened or linked it - to the device of the task's newest main session, in whatever state that session is.
  That device reads the pull request's merge state every keeper tick, reports it to the hub (`pr_link_watch`, shown by `pr list`/`pr show`), and tells the session of a new conflict:
  through the keeper while it is idle or suspended, held by the guest until the next step while it works, and - for a session that failed or stopped - through the hub, which keeps the sealed notice and starts a new main session of the open task to take it.
  A closed task is never reopened.

The owner, 2026-12-04: "stelle bitte sicher dass alle claude sessions die an einem pr arbeiten der conflicts hat
darüber informiert werden. diese informierung soll vollautomatisch mittels geeigneter mechanismen zentral auf
agent.dfx.swiss erfolgen. vollautomatisch sobald ein conflict auftritt muss das agent direkt sehen und die session
direkt darüber informieren".
(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-04 at about 10:10 CET, 16 open pull requests of DFXswiss/agent were `CONFLICTING`; 14 were linked to tasks,
and none of their sessions had been told (#433 and #524: no keeper notice in the last 400 events of their chats).
The
causes, each verified in the code of `develop` at 82a11ea and in production:

1. **Only pull requests this device opened.**
   The keeper's `CANDIDATES` read `runner.operation` rows of type
   `github.create_pull_request` of the same runner.
   A task that continues a pull request another task or a person
   opened (task "Finish DFXswiss/agent#544…" has only `github.get_pull_request`, `github.checkout` and
   `github.merge_base` operations), a pull request a person linked with `pr link`, and a task whose session moved to
   another device are never candidates.
2. **Only a live main session.**
   The candidate is the newest main session of the task with `ended_at IS NULL`.
   A task
   whose main session `failed` (#384, #396, #403, #455, #472, #528, #529, #537, #538 on 2026-12-04) has no candidate,
   and HOT-51 restarts a failed session only when an instruction is unanswered.
3. **Only while idle or suspended.**
   `keep` returns at once for any other state: a session that works for hours in one
   turn (or starts) gets no notice until that turn ends, and the round does not even read the state.
4. **Once per base tip.**
   `runner.branch_keeper` is keyed by session, pull request and base tip, and after a told
   conflict the keeper only watches the base ref (`Seen`): a later head that conflicts differently on the same tip is
   never told.
5. **Runner-local and invisible.**
   Detection lived only in the runner; the hub knew nothing, so `pr list` read every
   state live through one device - 500 links in ten sequential requests of 50, whose first failure turned every link
   into `status_error: timeout`.
6. **No event source.**
   Neither the hub nor the runner receives GitHub webhooks (only the CI controller does), and the
   hub cannot read which pull request a link names (04-crypto.md section 4.11a): it cannot ask GitHub itself.

## Decision

### 1. The hub decides who watches what (`agent_hub.contexts.watch`)

`GET /v1/device/pr-watch` gives a device every link (`hub.pr_link`, any origin) with a sealed body and no final outcome
of an open task in a workgroup it serves, whose task's **newest main session** is on that device - in any state.
That
device holds the session's records, the person of its last turn and the workgroup key: it can open the link and read the
pull request with the identity the task's operations use (ADR-078).
When the task gets a new main session on another
device, the next read assigns the link there.
The hub stays blind: links are opened on the device.
A merged pull
request is no longer assigned; the least recently reported links come first (`polled_at`, at most 500 per read).
Amended by [ADR-695](695-auto-merge-per-task-and-pull-request.md) §10 point 2: a link whose auto-merge outcome is
pending (state `merging`: the hub ordered an attempt and has not taken its outcome) stays assigned, also with an
outcome, a merged report, a closed task, a person's setting, nothing that wants it, the switch off or no valid merge
account, until the hub took the report of that attempt; it carries the attempt as an order only while it is a
candidate no person's setting restarted since, else only its ID to report, which a device that never began it reports
`outdated`; a device that cannot open the link reports it `checking` with the outcome of the attempt it names and
carries nothing out (§4 and §5 below hold with this exception).

A link belongs to one task (the first; ADR-084 §1, CI-02).
A task that continues a pull request another task opened
has no link of its own: its device also watches every pull request the task brought its base into with
`github.merge_base` (any of its sessions on this device - the device reads its own operation journal; a task that moved from another
device is found again once one of its sessions here runs `github.merge_base`; the platform instruction "fix merge conflicts" does that first) while the
task's newest main session is live, and tells that live session (`local_links`).
The hub keeps no state and no notice for such a pull request, so a failed session of
that task is not started again for it; the task that holds the link is told as above.

### 2. The device reads and tells (`agent_runner.github.watch`, in the keeper's tick before the keeper)

Superseded in part by ADR-1316 (work package P9a, #1965, decision D-4): there is no keeper and no keeper tick any more; the watch runs in the tick of the daemon task `github_pr_watch` (`events.TICK_S`), reads under the quota rules of HOT-52 itself and tells an idle or suspended session itself (`watch.NOTICE`); no platform commit lands on a task branch.

Each tick (`keeper.TICK_S`, 120 s) the device reads each assigned pull request (`GET /pulls/{n}`, `304` while
unchanged, under the keeper's quota rules of HOT-52) and, for a conflict, its base tip, acting for the person of the
session's last turn while that person still writes in the workgroup (`acting.still_acting`), else for the person sealed
into a notice the hub relays for the link while that person does (a session the hub started has no turn of its own
until it takes a prompt) - never for the task's owner as such, because a read needs a person a turn acts
for (HOT-14, ADR-070); neither: nothing is read and the link is reported `checking`.
The identity the read opens is
the one the task's operations use: since ADR-628 one of the task or of its owner, and only while the owner still
writes in the workgroup (`keeper.owner_writes`, as the keeper's round; else nothing is read either).
A company App
identity gets a token for exactly that repository with `contents: read` and `pull_requests: read` (ADR-681; the
pull request itself, since PR #1002).
GitHub's `mergeable` false is a
conflict once the keeper's merge of the current base tip into the head confirms it (amended by c92f3ca0 on 2026-12-08:
before, `mergeable` false or `dirty` alone was one, and GitHub's answer of an older base tip told conflicts that did
not exist; `mergeable` null with a `dirty` state is `checking`; a pull request from a fork is merged the same way, read
in the repository, which holds its head commit, so its files are named too; once the task moved a fork's pull request
into the repository - a branch of the task there at its head commit, `keeper.moved` - its conflict is `checking` and
told no more, also not in the states below); its opaque key is an HMAC over head and tag under a key of the workgroup used for
nothing else (04-crypto.md section 4.11b); `merged` and `closed` are reported too.
A new conflict (section 7) gets a `conflict` row in `runner.branch_keeper`.
Files the keeper's merge cannot name are not computed here - a
merge that needs too many file contents, a tree GitHub lists truncated, or a conflict GitHub reports in two rounds
of the watch on the same base tip and head (the keeper's round counts none, c92f3ca0) although that
merge finds none (a rename on both sides, which it does not detect; a
single round of disagreement is GitHub's older base and stays `checking`): such a conflict is told without its file
list.
Where the base moves between the rounds, the third round on the same head confirms it (`MOVING_READS`, 2027-01-02), so a base that never stands still keeps no conflict from being told.
A round in between that finds GitHub still computing the merge state counts as no report and forgets none; only a clean read and another head begin the count anew.
It is told:

- **idle, suspended**: by the keeper in the same tick (its candidates now include the assigned links: cause 1), as
  before, resuming a suspended session for it; by the watch itself where the keeper does not tell - a session whose
  last turn has no person who still writes in the workgroup (the keeper skips it), a pull request whose head branch is
  protected in the workgroup (the keeper leaves it alone) and a pull request the task only continues;
- **working, agent_starting, prompt_delivering**: handed to the guest at once.
  The guest holds a prompt of a working
  session until the turn ends and meanwhile tells the agent with every tool answer to end its turn (#498): the turn is
  never interrupted, the notice arrives at its next step (cause 3).
  A person's prompt that waits comes first; one that
  arrives while the guest holds the notice comes after it, in arrival order like two instructions (#498), and the
  agent is told with the first tool answer of the notice's turn to end it, so that prompt follows after one step.
  A
  session that took the conflict of an earlier head gets no second notice for a new head while it is in a turn (each
  notice asks it to end its turn, and it may be fixing the conflict): the new head's conflict is told once the session is
  idle, if it still conflicts then; a new tip of the base is told to nobody (section 7);
- **failed, stopped**: sealed for the hub with the person of the session's last turn while that person still writes
  in the workgroup, else with none (cause 2, section 3).

Every hand-over re-checks the person it acts for (`acting.still_acting`, as the keeper's notice); a person who no
longer writes in the workgroup is acted for by nobody, and the notice still arrives.
A notice counts as told - in the
report and so in the hub's `told_key` and `told_at` - only once the session's agent took it (its platform prompt is
accepted); until then it is handed over and not handed again.
A session that ends before its agent took it (the
guest's hold of a working session goes with it) leaves the conflict untold: it is sealed for the hub like any conflict
of an ended session.
A notice still untaken ten minutes after it was handed to a session that is idle or suspended
(the guest withdrew it, for example when a pause suspended the session) is handed again; when the agent takes it a
moment after it was made untold for that (the guest typed it just then), it is told all the same.
Every notice of a row - the
round's own, the keeper's and a relayed one - carries the row's prompt ID, so whether the agent took it stays
readable when the head moves with the same files, and the same text: the watch builds a row's notice as the keeper
does (`keeper.notice_of`, with the keeper's migration note), because the guest refuses one ID with another text and
either of them may hand a withdrawn notice again.
The device reports in pages of 100 items (about 2.2 MB with sealed
notices; the route takes the event batch limit of 4 MiB), and one refused page never holds back the others.
A row of another outcome whose
keeper notice was not handed over yet (a merge note, findings) is not overwritten while the keeper's round will hand it
(an idle or suspended session): it goes first; a session the keeper never tells gets the conflict instead, and
`github.merge_base` rebuilds what that notice was about.
A merge that needs more file contents than the keeper reads
(`too_many_blobs`), a tree GitHub lists only truncated (`size_exceeded`) and a conflict GitHub reports in two rounds
on the same base tip and head, or in three on a moving base, although that merge finds none are told without their file list.
A pull request a task only continues without a link of its own (a
session of the task ran `github.merge_base` on it) is watched for the live newest main session and told by the watch in every live state,
never by the keeper, which must not merge into a branch of another task's pull request.
The links' rounds run at the
same time, at most eight at once (`PARALLEL`), so one tick of many links costs `ceil(links / 8)` rounds.
A notice acts
for the person of the session's last turn, else for the person sealed into a notice the hub relays for the link (a
session the hub started has no turn yet), also when the conflict changed since.
A link the device could not read or
open this round is reported `checking`.
Every state goes to the hub (`POST /v1/device/pr-watch`) with the session
told, if any.
The hub keeps two times per link: `checked_at`, the newest report that read the pull request (shown,
and what the hub decides `current` by, `watch.CURRENT_S`, section 5), and `polled_at`, the newest report at all (internal, the order of the
assignment).
For a closed task's link the hub also sets both times itself, to the time it writes its reader's state (§4, amendment
of 2026-12-22).
A link's first report creates its row (a first `checking` with both times of that report, so the link
enters the order).
`checking` changes nothing else at the hub but `polled_at`: a link that cannot be read keeps the time its
state was read, so the hub stops calling it current after 15 minutes and `pr list` reads it fresh, and it goes behind the others, so such links never hold
the head of every assignment of at most 500.

### 3. A conflict without a live session (`hub.pr_link_notice`)

The hub keeps the sealed notice for the task (one per link; a newer conflict replaces it; it goes when told or when the
conflict ends) and, when the task is open and its newest main session ended `failed` or `stopped` without a person's
stop, for a failure only where HOT-51 itself would start an attempt (`recovery._applies`: a reason of
`recovery.CAUSES`, a model access failure only while the owner holds a credential that serves the task; credit, budget
or a refused prompt wait for a person) and only while HOT-51 has not given up on the task (`recovery.MAX_ATTEMPTS`: an
exhausted task stays `failed` for a person's "Retry"), not when the closing of the task ended that session
(also when the task was reopened since without a session, by a change of its status, ADR-108), and not when that
session was itself started for a notice (no restart loop),
starts a new main session like a follow-up, first transition `requested` with the reason `platform_branch` - one of the hub's attempts
(`prompts.RETRY_REASONS`): like HOT-51's attempt it takes over the prompts its predecessor did not deliver, and
HOT-51's count of attempts goes on across it, so the watch and HOT-51 never restart a task in turn without end - in the
lock order of a follow-up (the report takes the task's prompt lock, then a key share of the reported links' rows -
which `link_pr` and `pr unlink` lock before they audit -, then the audit lock, before any other row; it never waits
for a task row, because a session's transition and `POST /v1/device/pr-outcomes` lock the task row before they audit:
a task row another writer holds makes the notice wait for the next report; and it starts sessions only for the tasks
whose prompt lock it took first)
and at least one tick after the task's newest main session, so a person who writes into the task at that moment has
the prompt received by the new session.
The
device it is placed on gets the notice in `notices` of its next read and hands it over as a platform prompt (sender
line `speaker.PLATFORM_BRANCH`) acting for the person of the session's last turn, else for the person sealed into it
(re-checked) - the hub never chooses who a session acts for.
The device hands it over in the round of its link and
only while that round reads the same conflict; it carries the prompt ID of the conflict's keeper row, so it and the
round's own notice (same text, same person) are one notice: a conflict is told once, and a resolved or replaced one is
never told late.
The hub hands out a kept notice while the link is in a conflict - also after a newer conflict
replaced the one it names (`develop` moves while the started session comes up): the device then hands not its text
but the round's own notice, acting for the person sealed into it.
A notice that cannot be delivered now (a
person stopped the session, no device free) waits for the next main session of the task.

### 4. Closed tasks

A closed task is never reopened by the watch: its links are not assigned, a report of one is `found: false` - except
a link whose auto-merge outcome is pending (§1, ADR-695), which stays assigned and found only for that outcome: its
report renews only the link's place in the assignment order (`polled_at`) and stores no merge state, keeps no notice,
starts no session and audits no `pr.conflict`, so a reopened task's next report detects such a conflict as new.
Its
conflict stays visible as the last stored `watch` of the link and in `pr list`/`pr show`, which read a stored state
the hub no longer calls current (older than 15 minutes) fresh through a device.
It stays so until the hub stores its reader's state of the pull request over it (below).
A person who writes into the task reopens it as always; its next session
is told by the watch.
A closed task's link without an outcome gets its reader's state from the hub (amendment of 2026-12-22,
`watch.reader_ended`), only for a pull request its watch row names, the hub's records tie to the link's own task and
the reader keeps current, and only while the stored state is not `merged` and differs from the reader's: the reader's
`merged` or `closed`, or `checking` (open again) when the stored state is `closed` and the reader keeps the pull
request open again (reopened); the conflict columns and the reason are cleared.
Where the hub's records tie the links marked as one with it to different pull requests, it stores `checking` by the tie
of the link's own watch row, and an end only once all ties say the pull request that row names.
A stored `merged` is final; any other such link keeps its last state, never dropped as finished.
The write reads its candidates by the partial index `pr_link_watch_reader` of the watch rows that name a pull request
and are not `merged` (hub migration `20261222225014_pr_link_watch_reader`) and each one's link, task, pull request and
tie by key, never by a scan of `hub.pr_link_watch` or `hub.pr_link` (ADR-1191).
Only `hub.core_repo`, the small table of the listed repositories, may be read by a scan (50 rows in one page in the
timing seed), which the planner prefers to its primary key at that size.

Amended on 2026-12-22 as well (ADR-1316 D-2, contracts/changes/PR-LINK-PULLS.md): a second job of the hub,
`pulls.linked`, settles the closed tasks' links whose pull request the hub knows in the clear
(`hub.pr_link_pull`: named by a device's involvement row or by a member) and that have no outcome and no open task
watches: `merged` or `closed` on its watch row when the hub's state of that pull request says so - the reader's
(ADR-1137) where the reader holds it current (`agent_hub.pulls.held.READER_HOLDS`), else the job's own read with the
hub's own installation - and `checking` for a stored `closed` the hub reads open again; a stored `merged` is final.
It writes the same columns as `watch.reader_ended`.
Where both jobs take a link (a coordinated core repository the
reader keeps current, a pull request tied to the link's task) they read the same reader row and each leaves a row
whose state is its target already, so the second writes nothing; where the reader does not keep a core repository
current, `watch.reader_ended` takes nothing and `pulls.linked` reads the pull request itself (module docstring of
`agent_hub.pulls.linked`, "Two jobs").
The task stays closed, no outcome is booked and nothing is told; a link whose pull request the hub cannot read (no
installation reaches the repository, a read that fails) keeps its stored state.

Amended on 2026-12-29 (contracts/changes/PULLS-LINK-STATES.md): a kept state decides no longer whether a link is listed
as open.
A link the hub cannot read is `unknown`, whatever its watch row keeps, and a link the hub holds as ended is `ended`, also
with a kept `conflict`; the figures `conflict` and `untold` count open links alone.
A third job, `contexts.link_states`, writes the end of a closed task's link that no open task watches on its watch row
where the first two do not reach it, with the same columns, no outcome and no notice.
It works the end out anew under the locks of the link, its name and its watch row, so a link renamed since its look keeps
no end of the pull request it named before.
It also sets an end back to `checking` that a member's corrected name had to leave because another transaction held the watch row, while the row is unchanged and the link has no tie (`agent_hub.pulls.linked.take_back`).

### 5. Visibility

`GET /v1/workgroups/{wg}/pr-links` carries `watch {state, checked_at, conflict_since, told_at, current}` per link, and so do
the single link read and the `link` of ADR-650's `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`, which `pr
show` reads
(`conflict_since`: since when the link has been in a conflict without a break, also across newer conflict keys).
A
link whose pull request has an outcome (`pr_link.outcome`, `POST /v1/device/pr-outcomes`) is no longer assigned
(unless its auto-merge outcome is pending, §1) and shows that outcome as its state, not its last report.
`current` is the hub's decision, on its own clock, whether the stored state may be shown as it is: `merged` always (it
never changes), `clean`, `conflict` and `closed` while the report that read them is at most 15 minutes old
(`watch.CURRENT_S`), `checking` never.
The time counts from `checked_at`: for a closed task's link the hub wrote from its reader (§4, amendment of
2026-12-22) that is the time of the hub's write, so such a `closed` counts as current for 15 minutes after it.
The rule lives in the hub alone ([KONZEPT E-58](../KONZEPT.md#e-58): no client
computes a state rule; the tool compares no time).
`agent-platform pr list`/`pr show` use a state while `current` is true (`state_source: platform`) and read through a
device only the other links, or all with `--fresh`, in batches whose failure names only their own links (cause 5); `pr show` reads a
kept conflict fresh, because whether "Fix conflicts" applies needs the pull request.
Since contracts/changes/PR-LINKS.md (#699) the link row itself carries that outcome (`outcome`, `outcome_at`): the
tool takes it first (`state_source: platform`) and reads a link with an outcome neither from `watch` nor through a
device, also with `--fresh`.

### 6. What stays

The keeper keeps everything ADR-352 and ADR-497 gave it: its own merges for migration renumbering, `findings` and
`behind` notices, the fork watch and its `runner.branch_keeper` rows.
Its candidates now include every assigned link,
so it also merges a clean base into a pull request linked to the task that the task did not open (a person's `pr link`
says the task works on it).
The watch writes its conflicts into the same rows,
so a conflict is told once - by whichever of the two reaches the session first - and the hub's `told_key` keeps a
session started later from being told again a conflict its predecessor took.

### 7. One prompt per conflict, and a reminder when it stands still (2027-01-02)

On 2027-01-02 between 02:30 and 08:08 UTC one session was woken 487 times.
238 of the notices and 7 of the hub's orders named 15 pull requests whose heads had not moved: each commit of `develop` made a new conflict of each of them.

1. **What one conflict is.**
   A conflict is a pull request on one head, from the first read that finds it until a read that finds the pull request clean.
   A commit of the base is no new conflict: alone it causes no notice, no order and no wake-up, and it starts no time anew.
   `conflict_key` therefore names the link and the head only.
2. **What is told again.**
   A new head that still conflicts is a new conflict, and so is a conflict that returns after a clean read, also on the same head.
   A new head is told once the session's agent took the notice of the head before, or the hub kept that head as told, and during a turn only when that turn ended (`in_turn`).
   A clean read ends the conflict in the stores of both sides: the device sets its rows of the pull request to `stale`, and the hub clears `told_key`, `told_at` and `told_session_id`.
3. **What keeps it.**
   The device keeps one row per conflict in `runner.branch_keeper`, and the hub keeps the key it was told of.
   Both survive a restart, and no decision rests on memory.
   The row keeps the base tip it was first read on, because its prompt ID and its text name that tip.
   - **What was told counts only for its head** (`told_head`).
     The report names the head the device read (`pull.head_sha`), once the assignment says `pull_heads`, and the hub keeps that head with the time.
     Until the next report arrives after a push, the watch row still says told of the head before, and a report may arrive after that push.
     Neither holds back the guard, auto-fix or the watch at the new head, and neither counts as its prompt.
     A row or a report without a head counts for the present one, as before; the hub stores the head itself from then on, also for a runner that names none.
     Only the clock of the task goes on: a reminder is one prompt of the task, so the guard's next one still comes an hour later.
4. **Notice and order.**
   A session gets either the notice of this decision or the hub's order of ADR-1088 for one conflict, never both.
   The device hands both under the same advisory lock of the conflict's row, and the row names the prompt of the order (`order_prompt_id`), so whichever comes second is not handed.
   The hub makes no order for a conflict it knows as told, and ends one that was not handed yet.
   - **A prompt of the hub itself** counts as told too: a notice or start of the guard ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md)) and the conflict job of the coordinator mode ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md)), made for the present head since the last clean read.
     The hub reads them from its stored rows (`contexts.watch._guarded`) and names such a conflict `guarded` on the assignment item, so the device hands no notice of its own.
     The device's first report of it stores the conflict as told by the session that got that prompt, with the time of its order.
     From then on the watch and auto-fix find it in the watch's own row, also after a restart and after the order was taken back.
   - A prompt that no session got yet counts for one hour (`REPEAT_AFTER`) and only for the live newest main session, so a device that stays away never silences the conflict for good.
   - **A pull request the coordinator mode drives** (`coordinator.store.driven`) is `guarded` before that job as well.
     A task in the mode `coordinator` gets the mode's job `conflict`, and the watch stays silent for its pull request.
     The reason: the job is a mandatory step of the mode's process ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md)), so a notice of the watch before it is always a second prompt.
     Once the mode is off, or the pull request was handed back, the watch tells its conflict again.
     A conflict the watch told before the mode was switched on gets the job all the same.
   - The watch only reads what the guard and the coordinator stored; the rules of the mode are unchanged.
   - A clean read counts from the link's report before it, on the hub (`clean_at`) and from the start of its round on the device (`Memory.round_at`).
     A device reports a link once per round, so the report before is older than the assignment the clean read came from, and an order made since that assignment stays the prompt of its conflict.
     This needs no field of the report and holds for an older runner.
     An order that takes the row an earlier round wrote counts from its hand-over, so the clean read of a round that began before it ends neither.
   - What remains: the guard orders its notice in the same round in which the device hands the watch's own one, and the session gets both.
     The device cannot see it, because that notice reaches it as text without the pull request and the head, and asking the hub before each hand-over is not worth it: the guard orders only ten minutes after a conflict nobody was told of.
5. **A conflict that stands still.**
   A conflict that stays on the same head while its task rests is told again 60 minutes after its last prompt, whatever the base does.
   - For a pull request of a core repository the guard of open pull requests does this with its own interval ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 14).
   - For every other pull request the hub sets `remind` on the link's assignment item, after the guard's own interval (`openpulls.wakes.REPEAT_AFTER`).
     The device hands one prompt and reports `reminded` once the session's agent took it, which starts the time anew and is counted in the link's row.
     Until then the session gets no second reminder.
     `reminded` is the time `remind` named, and the hub counts it only while that is still the time of the last prompt, so a report that arrives twice counts once.
     An item whose reminder is not the kept one any more - repeated, or after a clean read or a newer conflict - is older than what the hub stores of the link, so nothing of it is stored; the device's next round reports the link anew.
     What a reminder named stays in the rows of its conflicts on the device (`reminder_prompt_id`, `reminder_at`) until the hub answered that item.
     So a restart or a lost report repeats the report and never the prompt, also when the hub names other conflicts by then.
     A reminder goes only to a resting session: the device reads the session's state again at the hand-over, and one that began to work meanwhile gets none in this round and none is counted.
     The device holds no interval and decides nothing about it ([KONZEPT E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88)).
   - These reminders end where the guard's wakes end, by the same rule and the same numbers (`openpulls.wakes.used_up`): two on one head and six over all heads.
     A clean read and a person's input begin both counts anew, and a new head begins the first.
     An hour after the last one the hub records the limit, and the attention record of the idle task is `blocked/pulls_unfinished`, as for the guard, until one of these happens or the pull request ends.
   - The report that reads the conflict still standing then writes the limit and the attention record in its one transaction, so the record's event follows the commit ([KONZEPT E-105](../KONZEPT.md#e-105)).
     A report that ends such a conflict takes the record back the same way.
     The limit does not come with the last reminder itself: the session has just received it and needs the interval to act on it, as with the guard.
     A report derives every record it changes, however many: the items of a report (at most 100, `ITEMS_MAX`) bound them, and the heaviest such report is measured.
     The job `contexts.pr_watch_untold` is only the safety net for a device that reports nothing.
     It records the limit of a task and derives its attention record in one transaction, so a hub that stops in between leaves neither and the next pass finds the conflict again.
   - A reminder no session takes is not counted, so the limit would never come.
     Two hours after the last prompt (`UNTAKEN_AFTER`) the hub records it in the same place and the task is shown the same way, if its newest main session rests, nobody stopped it and no turn of the task ran for an hour.
     A resume without a turn is no work, because one that fails is tried again in every round.
     The reminder stays due, and a session that takes it after all ends the record.
   - The text comes from the hub as well (`remind_text`), with one place for the names of the pull requests.
     Filling in these names is all that stays on the device: a link outside the core repositories is sealed with the workgroup key, which the hub never has, so the hub cannot name the pull request.
     Without the text, or with one that has not exactly one such place, the device hands nothing.
   - **One clock per task**: the told conflicts of a task are due together once the oldest of them is, and one prompt names them all, at most 50.
     No reminder comes within an hour of the last one a session of the task took (`reminded_at`) or of the guard's last notice of a conflict, so what did not fit waits for the next interval and not for the next round.
   - A task with conflicts in and outside the core repositories gets one prompt for both: the watch's, because only the device can name the sealed links.
     It names of the core repositories what the guard would tell now.
     The guard waits for it ten minutes longer than it is due (`guard_waits`), so a device that hands none keeps nothing back, and it counts that prompt as its own notice of each pull request it named.
     Not chosen: the guard's notice for both kinds, since the hub cannot name the sealed ones.
   - Nothing is due while a session or an operation of the task works, or after a person stopped or interrupted the newest main session.
   - A pull request a task continues without a link of its own (`local_links`, section 1) has no row at the hub and gets no reminder; the task that holds the link does.
6. **Side by side with older versions.**
   The hub is deployed first.
   An older runner still binds its key to the base tip and is served as before, and it ignores `remind`, `remind_text` and `guarded`.
   A conflict that was told under such a key before the update is not told again: the runner computes the former key for the present base tip and for the tip of its own row and reports the conflict told under the new one.
   Where the base moved since and the row lies on another device, neither matches, and that conflict is told once more.
   A conflict told by such a runner outside the core repositories gets no reminder, so it is shown to a person after two hours at rest.
   A runner sends `reminded` only for a link that carried `remind`, so an older hub never gets the field.
   It names the head of a pull request only to a hub that says `pull_heads`, since an older one refuses the field.

## Worst-case delay

There is no event source (cause 6), so detection is a bounded poll: at most one keeper tick (120 s) plus the round,
and one more tick when GitHub has not computed `mergeable` yet - and one more for a conflict GitHub reports that the
keeper's merge does not see (section 2: it is told in its second round of disagreement, `_paths`).
Then:

- idle or suspended session: told in the same tick (a resume adds the VM start);
- working session: the notice is held at once; the agent learns it with its next tool answer;
- failed or stopped session: the hub starts the session on the report; it is told in the first tick of its device
  after it reached `prompt_delivering` (start time plus at most 120 s).

So at most about four minutes from the conflict to the notice for a live session - about six for a conflict the
keeper's merge does not see -, plus the session start for one that must be started.
The stored state reaches `pr list` with the same report.

This bound holds while the device of the task's newest main session is online.
While that device is away (offline,
removed, or a session that was never placed), nobody reads the task's pull requests: the delay is unbounded until the
device returns or the task gets a new main session elsewhere (a person's follow-up, the device failover of ADR-087),
whose device takes the watch over at its next read.
It is visible: the link's `watch.checked_at` stops moving, and
`pr list`/`pr show` read a state the hub no longer calls current (older than 15 minutes) fresh through another device.

## Alternatives

- **GitHub webhooks to the hub**: the hub cannot read which pull request a link names and holds no GitHub credential
  of the workgroup ([KONZEPT E-50](../KONZEPT.md#e-50) keeps credentials central but sealed); a webhook would have to name repositories in
  clear.
  Changed by rule E-83 (2026-12-14) for the core repositories: the hub reads their webhooks and pull requests itself with a read-only GitHub App and keeps them in the clear ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)); the links of this ADR stay sealed.
  Rejected for now; a device-side webhook could shorten the poll later without changing the hub's part.
- **The hub polls through device requests** (`github.pull_status`, as `pr list` did): one request per 50 links, with
  timeouts that blank every link; it also needs a person's session.
  Rejected.
- **Keep the watch per runner and add a lease per workgroup**: a device without the task's session cannot resolve the
  identity of its person and cannot hand a notice over.
  The device of the newest main session is the natural owner.

## Consequences

- Two hub tables (`pr_link_watch`, `pr_link_notice`, migration `0093_pr_watch`), two device routes, the read audit
  `read.device.pr_watch`, the audit `pr.conflict {epoch, event}` on the task (`detected` for a new conflict, `told`
  when a session was told, `started` when a session was started for a notice; a report that only confirms a known
  state audits nothing), the runner module `github.watch` and the runner-only crypto module `crypto.prnotice`.
- A failed task with a conflicting pull request gets a session started by the platform.
  It first takes the prompts
  its predecessor did not deliver, each turn acting for its prompt's author (as HOT-51's attempt); the notice is a
  platform prompt (`platform_prompt`) acting for the person sealed into it - the person of the last turn of its
  predecessor - while that person still writes in the workgroup.
- The GitHub cost is one conditional pull-request read per assigned link and tick (`304` while unchanged), one ref
  read of the base tip per link in a conflict and tick, and one merge computation per new conflict.

## Amendment (2026-12-12, PR-LIST-OPEN)

Sections 2 and 5 and "Worst-case delay", on what the clients read: since contracts/changes/PR-LIST-OPEN.md
`agent-platform pr list` lists the
open links (`--all` every link), answers from the hub's stored state alone and never reads a pull request through a
device without `--fresh`: a kept state the hub does not call current is printed as it is with `state_current: false`,
and a link without a kept state has `merge_state` null; `--fresh` reads through a device as before, in batches whose
failure names only their own links.
So "`pr list` reads it fresh" (section 2) and "`pr list`/`pr show` read a state
the hub no longer calls current ... fresh through another device" ("Worst-case delay") hold for `pr show` and for
`pr list --fresh`; a state that is no longer current stays visible by `state_current: false` and its unmoving
`checked_at`.
`pr show` and `pr fix-conflicts` are unchanged.
The web's rows show the kept state at once and read
through a device in the background only a link whose kept state is not current, one without one and a kept conflict;
the hub sends the stream frame `pr_watch` to the readers of a link's workgroup when a report changed what they are
shown, and a kept state newer than a device's answer wins over it in the row.
The job `contexts.pr_watch_outcomes` sends the frame as well (amendment of 2026-12-22), after its commit and with
`untold` null, for each closed task's link whose watch row it wrote from the hub's reader (§4).

## Amendment (2026-12-12, the bound)

The owner restated the rule on 2026-12-12: every session whose pull request has a merge conflict is told and resolves
it.
Sections 1 to 3 did not make that hold.
The hub's state that day had 24 links in `conflict`, and 5 of them were told.
11 had a waiting notice although the task's session was live and idle. 510 links stayed `checking`, and conflicting
pull requests of open tasks were not watched at all.
The causes in the code before this amendment:

- **a. Silent `checking`.**
  Every round that could not read a link reported a bare `checking`, so the hub could tell
  nobody why: a session the device holds no record of, nobody who still writes, no identity, not connected, a repository
  outside the list, the quota, GitHub's refusal or any failure (`agent_runner.github.watch._one`, `_link_round`,
  `_unread`).
  The hub keeps a `checking` without a bound (§2).
- **b. Idle sessions were the keeper's alone.**
  The watch left an idle or suspended session to the branch keeper's round
  (`_watch_tells`).
  The keeper skips for reasons of its own that no report carries.
  A notice kept for the link was
  handed only while the round read the key it names (§3), and `develop` replaces the base tip, and so the key, within
  minutes.
  The kept notice then waited without end, and nobody else told the session.
- **c. No order for a newer key.**
  A live session never gets a notice kept at the hub (§2), so a newer conflict depended
  on the keeper (b) or on a turn's end (`in_turn`, §2).
  The hub saw `told_key` differ from `conflict_key` and did
  nothing about it.
- **d. A closed task's link was nobody's.** The link belongs to the task that opened it (§1), and the assignment took
  only the links of open tasks.
  Once that task was closed, nobody watched the pull request, also while another open task
  worked on it.

The decision is now:

1. **Adopted links (d).**
   A link with a sealed body and no outcome of a closed task, without a pending auto-merge
   outcome, is watched for the open task that took part in it last in a working role (`hub.pr_involvement` of ADR-650:
   `created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`, `asked`).
   Its item names that task, its newest main
   session, and the row's sealed body and origin, which that task's device opens like a link.
   Reports, notices and
   starts count for that task.
   A conflict a session of another task was told of is none of its own.
   The task's list
   (`GET /v1/workgroups/{wg}/pr-links?task=`) holds such a link as well, marked `watching_task_id`, so its conflict,
   its `untold` and the task's `blocked/conflict_untold` show on the task that works on it; the link stays the closed
   task's (`task_id`, the sealed body bound to it).
2. **The hub orders the telling (b, c).**
   Every assignment item carries `tell`.
   It is true for a conflict of an open
   task whose current key no session of the watching task was told of, when a notice waits for the link or the key is
   untold for 300 seconds (`TELL_AFTER_S`, two device ticks and a margin, since `conflict_at`: the first report of the
   conflict, or of the first key after one a session of the watching task was told of).
   The key binds the head (section 7): a newer key of a conflict nobody was told of keeps `conflict_at`, so a
   head that moves, or the base tip in the key of an older runner, never defers `tell` or the bound.
   With `tell`, the device tells the session itself in every live state: an idle or suspended one too (resumed),
   with the same prompt ID and text as the keeper's notice, so a conflict is still told once.
   A session in a turn that
   took the conflict of an earlier head stays `in_turn` until its turn ends, as in §2.
3. **The device says why (a).**
   A report of `checking` or of an untold `conflict` carries `reason`.
   A link not read
   carries `pending`, `unopened`, `owner_gone`, `no_owner`, `identity`, `not_connected`, `repo_not_allowed`, `quota`,
   `github` or `failed`.
   A conflict not told carries `handed`, `waiting`, `in_turn` or `keeper`.
   The hub keeps it with
   the state (`pr_link_watch.reason`).
4. **The bound, visible.**
   A link of an open task whose current conflict no session of the watching task was told of,
   or that no report read, for 15 minutes (`BOUND_S`) is `untold` `{since, basis, reason}`; a conflict counts from
   `conflict_at` (point 2), also across newer keys of a conflict nobody was told of.
   It is shown in `GET
   /v1/workgroups/{wg}/pr-links`, in the single link read and in `pr list` and `pr show`.
   The hub's own reasons come
   first: `unsealed`, `no_session`, `unplaced`, `device_away`, `session_ended` (the notice waits: a person's stop, a
   failure a person must change, HOT-51 gave up, or the restart for a notice was used).
   Since ADR-1316 P3 the hub's own reason `reader` follows them: the hub's reader does not keep the repository of the link's covered pull request current, and `untold` carries its cause as `read` (GitHub's error, the reader's hold and the account's quota).
   Then comes the device's reason,
   else `unreported`, `untold` or `unread`.
   The job `contexts.pr_watch_untold` (every 60 seconds) audits such a link on
   the watching task as `pr.conflict {epoch, event: untold, reason}`, once per reason since the time it counts from.
   This also holds where no device reports any more.
   The involvement read of ADR-650, which `pr show` reads,
   carries `untold` in its `link` as well.
   `untold` names its `basis`, what `since` is: `conflict` (the time the
   conflict became untold - its first report, or the first key after one a session of the task was told of),
   `read` (the last report that read the link) or `linked` (no report at all), so a client shows
   it and decides nothing ([KONZEPT E-58](../KONZEPT.md#e-58)).
   The stream frame `pr_watch` carries `untold` next to `watch`: a report sends
   it when either changes - also a session told or another reason, which leave the kept state as it was - and the job
   sends it for every link it audits, so an open page shows the reason as the bound passes and drops it once the
   conflict is told; a client sets or clears both from the frame.
   The job scans every link first without the audit
   lock; under the lock it holds the `hub.pr_link` rows of the links past the bound `FOR UPDATE SKIP LOCKED`, reads
   just the links it holds again and decides on that fresh read.
   Every writer of a link's watch row locks the link's
   row first (a report `FOR KEY SHARE` on all its links, also the first report of a link never reported, which has no
   watch row yet; `link_pr` and `pr unlink` `FOR UPDATE`), so a report that told a session between the scan and the
   lock is seen and no `untold` follows its `told`, and a report that comes after the lock waits for the job's commit,
   so its frame follows the job's. The job never waits for a row (a report without a conflict item locks its links'
   rows before it may want the audit lock, so waiting would deadlock): a link whose row a writer holds at that moment
   is left to the next pass.
   One writer since the amendment of 2026-12-22 takes no lock of the link's row: the hub's write of a closed task's
   link from its reader (§4, `watch.reader_ended`) locks only the watch rows it writes, `FOR UPDATE SKIP LOCKED`, so
   it never waits for a report, and leaves a row another writer holds to its next pass; it writes only links of
   closed tasks, which this job never audits.
   One query then finds the links audited already, and the lock stays until the
   commit, so a concurrent pass still audits each reason once.
5. **The task and its owner see it.**
   After its audits, the job derives the attention record of each task it names
   again (ADR-076), each in its own transaction, and the failure of one does not stop the others.
   It names them from
   the stored state in every pass - every idle task with a link in a stored conflict past the bound whose record is not
   `blocked/conflict_untold`, and every task whose record is - so a refresh that failed is made up by the next pass.
   An idle task with a link in a stored `conflict` past the bound is `blocked/conflict_untold` (ref:
   its main session), before `needs_decision/merge`.
   That record names a merge conflict, so a link no report read past
   the bound (never reported, `checking`, an old `clean` read) does not make it: such a link shows `untold` with its
   reason (`unreported`, `unread`, a device's reason) on the pull-request line, is audited like any, and leaves the
   task's record as it is.
   A working task keeps its record, because its session takes the notice at its next step.
   The
   record's existing signal `task.attention` notifies the task's owner once per occasion.
   The reasons themselves are
   audited once each (point 4), and the record leaves `conflict_untold` with the job's next pass once the link is
   told or settled.
6. **A pull request without any link is linked (d).**
   A device's new `hub.pr_involvement` row of
   `github.create_pull_request` (`created`, `adopted`) or `github.merge_base` (`resolved_conflicts`) for a tag that no
   link names links the tag to the row's task with the row's sealed body, as the device's link would
   (`session.pr_linked`).
   The watch then assigns it like any link.
   A tag already linked to any task stays as it is.
   An `adopted` row comes at once (ADR-650), often before the creator's, and its link is the watch's from then on.
   Since the follow-up of #5101 the place of that link is still the creator's: a `created` row of another session takes
   it over in its transaction, with the task, the session and the body, audited `pr.linked {epoch, replaced: true}`, and
   both tasks get their attention record and their `task` frame (`agent_hub.contexts.store.take_adopted`).
   A person's link, and one of a session that created the pull request, stays.
   Since #5745 the link of a session that only brought the base in (`resolved_conflicts`) is the creator's in the same
   way: its row may come first where the creator's device could not reach the hub.
   The link of an adopter is the creator's also where the adopter worked on the pull request, before or after, and
   where the adopter registered its link under a newer key than its row.
   (From the follow-up of #5050 to that one an `adopted` row linked nothing, so the adopting task waited 30 minutes.)
   No device reports the outcome of a link made from a `github.merge_base` row to `POST /v1/device/pr-outcomes` (a
   device reports only the links of its own `github.create_pull_request`), so its task would wait for its merge
   without end.
   The hub settles it from the watch instead: the job `contexts.pr_watch_outcomes` (every 60 seconds)
   books a link whose session ran `github.merge_base` and neither created nor adopted the pull request `merged` or
   `closed` once the watch reported it so (at the hub's time of that read), and `open` again when the watch reads a
   link it booked `closed` as `clean` or `conflict` (such a link stays assigned while its task is open).
   Each change is
   audited `pr.outcome {epoch, outcome}` with the hub as actor, and the task is booked completed by the rule of
   HOT-53.
   An outcome recorded at or after the watch's read wins over that read.
   The same job books the watch's `merged` of every other link of a session as long as its device has not reported
   it (HOT-53, the owner on 2026-12-16): the watch follows the task's newest main session, while the device that
   opened the pull request reads it rarely and not at all once it is gone.
   A merged link of that kind keeps its task open until its device reported the review facts at the merged head
   (ADR-1153), and it fixes no obligation before.
   The watch's `closed` of such a link is not booked: a booked link leaves the watch, and its device reports only pull
   requests that ended, so a pull request reopened after the read would stay `closed`.
   Since the amendment of 2026-12-22 the job first writes the watch row of a closed task's link from the hub's reader
   (§4); that write books no outcome, completes no task and audits nothing, and it follows the reader when a pull
   request it wrote `closed` is reopened.

The bound replaces the open end of "Worst-case delay".
A conflict of a live session on an online device is told within
about four minutes by the keeper, or within five to seven minutes by the watch on the hub's order.
It is told in any
case within 15 minutes, or it is `untold` with its reason; the job audits it with its next pass (every 60 seconds), or
with the pass after it when a device's report held the link's row at that moment (point 4), so at worst about
two minutes after the bound.
A pull request from a fork is told like any other
conflict: the session reports that it cannot write the fork.
A pull request a task continues without a link of its
own is a link of the hub once the task ran `github.merge_base` on it (point 6) or the task that opened it was closed
(point 1).
Only while another open task holds its link is it also watched on the continuing task's device
(`local_links`); that other task's session is told through the hub.
