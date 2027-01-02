# ADR-4518: The page Pull Requests covers every repository of every GitHub owner with a webhook into the hub

Status: Accepted (2026-12-30), under rule [E-93](../KONZEPT.md#e-93): only the hub's synchronizer reads GitHub, and everything else reads what it stored.
It extends what the page of [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) and `agent-platform pr list --org` show.
[ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) stays as it is.
Extended by [ADR-4675](4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md): a pull request the platform created is kept in every repository, also without an owner webhook, and shown whatever the hub can read of it.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-101](../KONZEPT.md#e-101), [E-87](../KONZEPT.md#e-87), [E-94](../KONZEPT.md#e-94), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: Every repository of every owner with an active owner webhook shows its open pull requests with their full state, beside the core repositories.
  The hub keeps that state in tables of its own, for display only.

(Numbered after its pull request, `adr/README.md`.)

## Context

The hub keeps the full state of a pull request for the core repositories alone.
A pull request of any other repository was visible only where a task had registered it, and then without its checks, merge state and reviews.
The owners whose webhook posts to the hub have about 100 repositories (section 6).
Their deliveries arrive and are stored whole already.

## Decision

### 1. The core repositories and their meaning stay unchanged

- `core_repos.json`, `hub.core_repo` and `hub.core_pull` get no row and no column from this decision.
- Everything keyed to a core repository stays as it is: its reader, the overview of repositories, coordination, merge rules, auto-merge, review records, the start of checks, releases and measurements.
- A covered repository is never a core repository.
  One that becomes a core repository leaves the covered set in the same pass, and counts by its core rows from the moment it is listed.

### 2. Which repositories are covered

The job `pulls.covered_repos` (`src/agent_hub/pulls/covered/repos.py`) settles the set every 60 seconds.
It holds every repository that an installation of the organization reaches, whose owner has an active owner webhook, and that is no listed core repository.
A new repository and a further owner appear by themselves, without a change of code or of a list.

| State | Meaning | On the page |
| --- | --- | --- |
| `covered` | read, and counted once it was read completely | its open pull requests, or why it is not counted yet |
| `archived` | archived at GitHub, not read | named with this reason |
| `not_installed` | a delivery named it, no installation reaches it | named with this reason |
| `forbidden` | GitHub refuses the read | named with this reason |
| `retired` | core, deleted, renamed, or with neither a webhook nor an open pull request the platform created | not shown |

- Only a complete answer of GitHub takes a repository away.
  A failed answer, an empty one, and one that may lack an installation change nothing.
- No row is ever deleted (E-66).
- A webhook names no organization.
  An owner belongs to every organization whose installations reach one of its repositories, and one that nobody reaches belongs to the organization of the hub's own installation.

A covered repository whose open pull requests were never read completely is not counted.
It is named with one of these reasons instead of being missing (`pending` in `repos.py`):

| Reason | Meaning |
| --- | --- |
| `not_read_yet` | its first complete reading is still to come or still runs |
| `read_failing` | the newest read of it failed |
| `budget_pause` | the rate limit of its installation holds the reader (section 6) |

The job stores in every pass how many repositories are named this way and how many the hub cannot read, and the first of each by name with the reason, on the organization's row of `hub.covered_cursor` (`shown.keep_outside`).
A request reads that one row by its key and counts and lists no repository itself, so what it says is at most one pass old.
The lists hold as many names as the contracts allow, 500 unreadable and 1,000 pending ones, while the two numbers count all of them.
GitHub's archive flag reaches the job with the list of what the installation reaches, from the one App of the platform and from the separate reader App alike, so an archived repository is `archived` with either and is never read.

That list is asked for every 300 seconds, so it is only the safety net for the archive.
The event is GitHub's `repository` delivery with the action `archived` or `unarchived`, which the relay hands on like every delivery of an owner webhook (`src/agent_hub/webhooks/relay.py`, `repository_told` in `src/agent_hub/pulls/covered/delivery.py`):

- The delivery wakes the relay, and no timer lies on its way.
  The transaction of `POST /v1/github/webhooks` that stores the delivery announces it (`announce` in `src/agent_hub/webhooks/store.py`).
  The announcement leaves with the commit as a database notification on the channel `hub_deliveries` of the hub's live bus (`src/agent_hub/stream/bus.py`), the way the hub's processes already learn of stored events: the bus of the storing process sends it right after the commit, so the request runs no statement for it and no storing transaction holds the server's lock of notifying commits.
  The listener of every hub process wakes its job `webhooks.relay` (`agent_hub.jobs.wake`), which begins its pass at once, with its order, its transaction per delivery, its lock and its position as before, for the core repositories too.
  A rolled back transaction announces nothing, an announcement the bus could not send is sent again, and a gap of the listener wakes the relay as well.
  The relay's pass every second stays, only as the safety net for an announcement that was lost.
  The announcements of many deliveries are one wake-up and a pass hands on at most 500 deliveries, so a full pass begins the next one itself at once, until a pass is not full (`run_job` in `src/agent_hub/webhooks/relay.py`); between two passes the runner's slot is free for the other jobs, and a failed pass wakes nothing.
  Nothing of the relay, no settlement and no read of GitHub runs inside the webhook's request.
- In the transaction of the relayed delivery the repository becomes `archived`, or `covered` again and due for a reading at once, and the stored row of the repositories outside the figures is brought up to date.
- A name is not the repository: GitHub gives the name of a renamed or deleted repository to another one, and a delivery can arrive late.
  A row that keeps GitHub's ID of its repository takes the word only of a delivery of that ID (`TOLD` in `src/agent_hub/pulls/covered/delivery.py`); a row that has none yet, and a delivery that names none, go by the name.
  The same holds for every other delivery the covered repositories take, of a pull request, a check, a review or a comment (`NAMED` in `src/agent_hub/pulls/covered/store.py`).
  The word of a delivery is that of the repository with its ID: where the list of the installations names another ID under the name, the list's fact of the new repository holds at once (`_with` in `src/agent_hub/pulls/covered/repos.py`), and the time of the old one's delivery is forgotten.
  The pull requests the hub holds under such a name are those of the repository before.
  When GitHub's ID of a name changes, by the list of the installations or by the reader's own answer, they are ended and set behind every answer of the new repository, with an `updated_at` of 1970 and the `generation` 0 (`OTHER` in `src/agent_hub/pulls/covered/store.py`).
  So the new repository's pull request of the same number is written by its first delivery or read.
  Their checks, merge state and reviews are cleared with it, so that pull request inherits none of them, also with the same head.
  A reconciliation that learns the new ID with its own answer, or whose pass read the row with another ID, takes every pull request GitHub lists as one the hub lacks and reads each in full (`reconcile` in `src/agent_hub/pulls/covered/reader.py`).
  The job looks at the row's ID again under the row's lock before it ends them (`_others` in `src/agent_hub/pulls/covered/repos.py`), so what the reader ended already is not ended a second time.
  A row that keeps a third ID by then was written by the reader after the pass read it: the pass leaves it, and the next one decides.
  The other way round, an answer of the reader is not stored where the row keeps an ID that is neither the answer's nor the one the reader's pass read with the row: the job wrote it since, and the answer may be of the repository before (`LISTED` in `src/agent_hub/pulls/covered/store.py`).
  The repository stays due then, and the pass that reads the row anew decides.
  A row whose ID the job replaces starts anew, due at once and without a reconciliation, since what was read of the repository before says nothing of this one (`KEEP` in `src/agent_hub/pulls/covered/repos.py`).
  The list of the installations is no word of the ID when GitHub was heard of the repository since that list was asked for, or when nobody kept the time of the ask (`_with`): the reader's own answer is the newer one, and the job never writes the former ID back.
- A read belongs to one repository, by GitHub's ID.
  The claim of a full read keeps the ID the repository's row had (`Claim.github_id` in `src/agent_hub/pulls/covered/store.py`).
  Under the row's lock an answer whose row keeps another ID by then writes nothing, whether GitHub answered the pull request, answered that it has none, or the read failed and the list's word would be stored (`write_read`, `write_gone`, `write_unread`).
  The turn of the row does not tell this, since the rows of the repository before are set back to the turn 0 of a row no delivery wrote.
  A reconciliation that still waits for pull requests keeps the ID its list named (`Waiting.github_id` in `src/agent_hub/pulls/covered/reader.py`): where the row keeps another one at the start of a pass it is dropped, and its last read never completes the repository that has the name now (`RECONCILED`).
  That repository stays due and without a complete reconciliation, as the writer of the new ID left it, and the next pass asks for its list.
  Within a pass the same holds for a read that fails: the word of the list is stored only where the list's ID is the one the read was claimed with (`_read` in `src/agent_hub/pulls/covered/reader.py`).
  A refusal of the repository is written only where the row still keeps the ID the refused read asked, so the repository that took the name while GitHub answered is not shown as refused (`write_refused`).
- Every transaction that writes the row of a repository and rows of its pull requests takes the repository's row first.
  The reader holds it before it looks at a pull request (`hold` in `src/agent_hub/pulls/covered/store.py`), with the lock an update takes, which waits for no insert of a pull request.
  The job `pulls.covered_repos` writes the rows of the repositories before it ends the pull requests of a name another repository took (`settle`), and the job `pulls.covered_created` retires a repository in a transaction of its own.
  Before a transaction of the job `pulls.covered_repos` writes a row of a repository, it takes every such row it goes on to write, in the order of the names (`HELD` and `_hold` in `src/agent_hub/pulls/covered/repos.py`), as a batch of the job `pulls.covered_created` takes the rows of its repositories (`KEEP_REPO` in `src/agent_hub/pulls/covered/created.py`).
  For the set (`settle`) these are the rows the set changes and the rows whose `only_created` is to follow the webhooks.
  For a batch of the stored deliveries (`note`) they are the rows of the repositories GitHub deleted and the rows of the names the batch says something new of.
  The order of the names is that of their bytes (`COLLATE "C"`), in which the program sorts the names of a chunk, whatever collation the database has.
  A statement of these two jobs that writes the rows of several repositories does one of two things.
  Either it writes among the rows its transaction holds already (`KEEP`, `SEEN` and `DELETED` in `src/agent_hub/pulls/covered/repos.py`, `FLAG` in `src/agent_hub/pulls/covered/created.py`).
  Or it takes its rows in that order first and writes the ones it holds: `RETIRED`, `REVIVED` and `READERLESS` in `src/agent_hub/pulls/covered/created.py`.
  A batch of the stored deliveries writes the rows its hold returned, by their IDs (`SEEN`, `DELETED`): a row of a deleted name that another writer adds after the hold is not written by that transaction.
  A deletion is kept in the rows all the same: the step that adds the rows of new names adds a `retired` row for a deleted name the hub has none of, with the time of the deletion (`SEEN_NEW`, `unseen`).
  A hub that read the name in an older batch and adds its row late finds that row and adds nothing.
  Where the hold still returns no row of a deleted name, the batch writes nothing and leaves its cursor, so the next pass holds the late row with the others and retires it: the cursor never moves past a deletion the rows do not keep.
  The last three each take other rows, so each runs in a transaction of its own (`_pass` in `src/agent_hub/pulls/covered/created.py`): in one transaction the three together would go by no single order.
  Neither job adds the row of a new name in a transaction that takes other rows: each adds such rows first, in a transaction that does nothing after it (`add` and `add_seen` in `src/agent_hub/pulls/covered/repos.py`, `_step` in `src/agent_hub/pulls/covered/created.py`).
  A row that is added and not committed makes every other writer of the same name wait for the end of that transaction, so the registration of a release pull request in a new repository would wait for a whole pass otherwise.
  Such a row is complete when it is committed: it says whether the hub keeps only the pull requests the platform created of the repository, so no reader lists every pull request of it before the flag follows the webhooks (`_WRITTEN` in `src/agent_hub/pulls/covered/repos.py`).
  Where such a row is still missing when the transaction that holds rows begins, because another hub was at work, that transaction adds none: the set leaves the name to the next pass, and a batch of deliveries leaves its cursor where it is, for a new name and for a deleted one alike.
  No later statement of such a transaction writes a row of a repository outside the ones it took: the statement that lets `only_created` follow the webhooks writes among these rows alone (`FLAG`).
  A row whose `only_created` another writer changed after the pass read it is none of them and follows the webhooks with the next pass, a minute later.
  So no two transactions of these two jobs each hold the row of a repository the other waits for.
  The two other statements that take the rows of several repositories go by the same order.
  The reader marks the repositories of one organization the budget holds: it takes their rows in the order of the names first and writes the ones it holds (`PAUSED` in `src/agent_hub/pulls/covered/store.py`).
  A `repository` delivery takes the rows of one name in all organizations in the order of the organizations (`TOLD` in `src/agent_hub/pulls/covered/delivery.py`), which is the order of the job `pulls.covered_created` across organizations: by the organization, then by the name.
  The job `pulls.covered_created` retires no row of a repository while another row of the same repository, by GitHub's ID, holds an open pull request the platform created (`RETIRED`): the new row of a renamed repository stays until the set moved its pull requests to it.
  The row of a new name is added with GitHub's ID of its delivery before the batch is read again, so a delivery of another repository under the same name can come between the two.
  The row itself keeps the `seq` of the stored delivery its ID was read from (`delivery_seq`, migration `20270102144453_covered_delivery_seq`), and a batch reads the newest body of a name again unless the row says exactly that delivery (`_take_names` in `src/agent_hub/pulls/covered/repos.py`).
  So the cursor never passes a delivery with the ID of the repository before: not after a restart of the hub, not where another hub takes the batch, and not for a row that was added long ago.
  Nothing of this is kept in the memory of a process.
  A newer delivery whose body is longer than the hub reads (`BODY_MAX`) may be of another repository than the row says: a row `not_installed` loses its ID then, which is unknown until a delivery that can be read names it (`_named`), and a retired row keeps its ID, so nothing that cannot be read brings a name back.
  A batch is read without a lock, so another hub can take the same deliveries or later ones and commit before this one writes.
  A batch therefore moves the cursor first, under the locks of its rows and only from the place it was read after (`CURSOR`): where the cursor stands elsewhere by then, the batch writes nothing, and a name the other hub retired for a later deletion is not brought back by what the older batch read.
  The rows of the repositories are taken before the row of the cursor, as the relay's transaction of a `repository` delivery takes them.
  No request waits for a row a job holds (ADR-1191): it takes no lock of a row that exists.
  A request that registers a pull request of a repository whose row another transaction adds at that moment waits for the end of that transaction: in a job that is the one statement that adds rows.
  The registration of a release pull request (`POST /v1/device/pr-involvement`, ADR-4675) adds the row of a repository the hub has none of and takes no lock of a row that exists (`KEEP_NEW_REPO` in `src/agent_hub/pulls/covered/created.py`).
  A retired repository that got such a pull request is brought back by the job `pulls.covered_created`, which the request wakes (`REVIVED`).
  That holds for a pull request GitHub was never asked for, and for one the hub read before: the request makes the read of such a row due at once (`KEEP_PULL`), and a read that is due and was not asked for since brings the repository back.
  A read the reader put off itself, due a fixed time after its ask, brings nothing back, so a repository another job retires again is not brought back for ever.
  The job cannot tell that read from a request that comes soon after an ask: a row GitHub was asked for within `AGAIN_SECONDS` (300 seconds) before the request made it due brings nothing back either.
  Only the minute job `pulls.covered_repos` covers that repository again then, as it covers every retired repository an installation reaches with an open pull request the platform created (`_state` in `src/agent_hub/pulls/covered/repos.py`).
  A repository the job brings back in a timed pass that no wake announced is a lost event of the request's wake: the job logs it as a defect of the event path, by the ID of the repository's row (`_lost` in `src/agent_hub/pulls/covered/created.py`, rule E-105 point 6).
  The request commits before it wakes the job, so the job judges what a timed pass found only when its next pass begins: a wake that came by then announced it, and nothing is logged.
  A pass is several transactions, and what those before a failed one committed is kept for that judgement all the same: the pass that tries again finds none of it, so it would otherwise never be logged.
  A failed pass is not taken as begun, so a wake that announced it still announces the pass that tries again.
  The holds take the lock of an update and not the one of a key change, so the insert of a pull request, by a delivery or a request, waits for none of them.
  The relay's transaction of a `repository` delivery, which goes on to store the row of the repositories outside the figures, holds the rows of the repository the same way (`TOLD` in `src/agent_hub/pulls/covered/delivery.py`).
  A registration of a pull request whose row a delivery wrote already sets `platform` in that row, so it can wait for one write transaction of that same pull request and for nothing else.
  No writer asks GitHub inside such a transaction, and the row `WORK covered.release_kept` of the response times measures how long one lasts beside the registrations themselves.
  The same row measures the one wait of a registration for a job: a registration of a name inside a running insert of 500 rows of a job, for each of the three statements that add rows (`ADDED`, `SEEN_NEW`, `KEEP_NEW_REPO`), beside the insert and behind it, with how long such an insert transaction lasts.
  The row `WORK covered.release_request` measures the whole request `POST /v1/device/pr-involvement` at the size of the page, by the hub's own figure of each request, for every kind of registration and inside the same inserts (`tests/platform/hub/pulls/covered/test_release_request_volume.py`).
  The statements of the jobs at that size have rows of their own: `WORK covered.statements_at_size` with whole batches of 500 deliveries that add rows, change rows and retire rows, `WORK covered.pass_beside_requests` for a pass that changes every repository, and `WORK covered.created_job` for the job `pulls.covered_created` with a pass that retires more than half of the repositories.
  Measured on 2027-01-02 on a test VM of 4 cores (run `tr-0fd401bd4c83`, with the row's `delivery_seq` and the cursor moved first), the slowest single figure of each row, against the maximum of 500 ms: 24.6 ms for `WORK covered.release_kept` and 35.1 ms for the whole request (`WORK covered.release_request`; 87.7 ms and 21.9 ms in the two runs before).
  Of the jobs: 22.4 ms for `WORK covered.statements_at_size`, 13.0 ms for `WORK covered.pass_beside_requests` and 45.5 ms for `WORK covered.created_job`, whose test makes the database quiet after its own seed of the registrations since that run (52.2 ms before).
- The pull request of the same number in the repository that has the name now inherits nothing of the one before.
  The ended rows lose that the platform created them and their responsible task as well (`OTHER`), and the row of the repository keeps when the name was taken (`name_taken_at`, written with the new ID by the job and by the reader).
  A registration, a link and a review record name a pull request by the repository's name: one from before that time is of the repository before and gives the new pull request no creation by the platform (ADR-4675), no responsible task and no review result, also at the same head.
  The title of a pull request is its own and names its task as before.
  What the platform registers from that time on counts as everywhere.
  Whether a registration is taken in is read without a lock, so the name can be given to another repository between that read and the write of the pull request's row.
  The write is therefore bound to the repository the read answered of, by the time the row keeps of the name and by GitHub's ID (`KEEP_PULL` in `src/agent_hub/pulls/covered/created.py`): under a row that is of another repository by then it writes nothing, unless the registration is newer than the time the name was taken.
  A registration of the very instant the name was taken, which the times tell from neither repository, is decided by that comparison.
  The job `pulls.covered_created` holds the rows of its repositories from before that write to its commit; a request holds none and waits for none, and compares as its statement reads the row.
  That is the limit of the request path: a writer that gives the name away while the request's transaction is still open does not see the request's row and does not end it.
  The row then stays under the name as one the platform created, and no later pass ends it for that reason.
  The time of a registration is `head_at`, or `registered_at` while a session's read alone names the head and `head_at` is 1970 (`src/agent_hub/records/outside.py`).
  A registration the platform made in the new repository before the hub learned its ID is older than that time and is not taken in, since the hub cannot tell it from one of the repository before.
- The reader asks whether a closed pull request the platform created is open again with the turn of the ended row, read without a write (`claim_ended`).
  One that is open again by then is left to the read that is due for it and is not asked for here, so that read is never put off.
- The stored row of the repositories outside the figures has three writers: the job `pulls.covered_repos`, the reader of the covered repositories and the relay with such a delivery.
  Each takes the organization's turn before it reads, a lock of its transaction (`OUTSIDE_TURN` in `src/agent_hub/pulls/shown.py`), so none stores what it counted before another one committed.
  A writer waits there for the statements that count and store the row and the commit of the one before it; no request takes the turn.
- At the end of that pass, after its last delivery is handed on and outside every delivery's transaction, the figures of each organization of which a repository changed are settled once, however many deliveries of the pass changed it, and its browsers get the frame `pulls` of the live connection.
  The page then reads the figures and the states again through the Agent API.
- Where another settlement held the figures of an organization through every attempt, the relay does not take that one for its own, as it may have read before the delivery was committed.
  It keeps the organization (`BEHIND` in `src/agent_hub/webhooks/relay.py`), begins its next pass itself and settles it there, with the frame once more; the frame of the first pass is sent all the same, for the repository's state and the stored row.
  An organization whose settlement failed stays kept as well; for it the relay begins no pass and sends no further frame, and its timed pass tries again, so a failure that stays is never tried in a loop.
  The list is kept in the process: after a restart the pass of `coordinator.next_steps` settles every organization.
- The relay's timed pass is the safety net of the announcement of a committed delivery.
  The runner counts the wakes of each job (`wakes` in `src/agent_hub/jobs/runner.py`), and the relay tells from them whether an announcement came since its pass before.
  A delivery that only a timed pass handed on, with no announcement before it or right behind it, is logged as a defect of the event path, by its `seq` and never by a repository's name (`_lost` in `src/agent_hub/webhooks/relay.py`, rule E-105 point 6).
  The pass after it decides, so an announcement that was on its way while the timed pass read is no lost event.
  Nothing is logged of the first pass of a process, which hands on what was stored while none listened, nor of a pass the relay begins itself after a full pass or for figures that are behind.
  A pass that fails leaves its delivery to the next one, and what began the failed pass holds for that one too: a delivery an announced pass failed at is no lost event when a timed pass hands it on, and a timed pass that fails leaves the next one timed.
  The announcement names no delivery: one of a later delivery within that second hides a loss, and a delivery whose announcement came is never logged.
- The delivery wakes the job `pulls.covered_created` too (ADR-4675): where the hub reads a repository no more, the end a device reported of a pull request the platform created counts from then on.
- The row keeps when the delivery was received (`archive_told_at`).
  The list of the installations changes the archive state of such a row only with an answer GitHub was asked for at least 60 seconds after that time, so an older list never undoes the delivery, and a later one corrects a delivery that never came.
  Such a correction of a repository the hub knew is a lost event: the job logs it as a defect of the event path, by GitHub's ID of the repository (`_corrected` in `src/agent_hub/pulls/covered/repos.py`, rule E-105 point 6).
- The scope keeps the facts of a list together with its names, under the same check of the number of the ask (`Scope._publish` in `src/agent_hub/github_access.py`).
  Of two asks that end in the other order the later one decides both, and a dropped or failed answer changes neither.
  That holds for the one App of the platform as for the reader App: the provider answers the names, their completeness and the facts of the same ask as one value that is never changed (`reach_answer` in `src/agent_hub/dfx_app/provider.py`) and keeps no facts beside it, so an ask the scope does not accept leaves nothing behind.
  The facts of a further installation are those of its verification that is in force.
  A fact says what GitHub said of a repository and never grants access.

A stored delivery can name a repository by a name it no longer has.
The hub therefore takes GitHub's ID of the repository from the delivery.
A name is `retired` when its ID is reached, listed as a core repository, or delivered later under another name.
Two cases stay `not_installed` although the repository is gone:

- A delivery of a deleted repository that the job reads in a later batch than the deletion brings its name back.
- A repository deleted before the stored deliveries begin has no delivery that says so.

### 3. The state is for display only

- `hub.covered_pull` holds the columns of `hub.core_pull` the page shows, under the same names and worked out by the same rules (`src/agent_hub/pulls/derive.py`).
- No merge, Ready, review, release or start of a check reads these rows.
- Reviews come from the platform's own review records of the head where there are any, else from the review comments of the pull request.
  The records are only read, and only while the hub keeps records outside the core repositories (`pull_records` and `pull_records_all_repositories`).
  Otherwise the review comments decide.
- The responsible task is the one that registered the pull request, else that of its newest open link, else the one its title names.
  No link is written.
- No text of a comment or a review and no code is stored (E-67).

### 4. Who sees it

Every member of the organization sees the covered repositories as they see the core repositories, with the names and titles of private ones.
That is the bound of ADR-1137 section 8.
Rule [E-103](../KONZEPT.md#e-103) narrows it to the repositories assigned to a member's workgroups; its package for the read routes applies to the covered rows as to the core rows.
Until then a repository no workgroup has been assigned is visible by name and title to every member.

### 5. Deliveries first, reconciliation behind them

The relay hands every delivery of an owner webhook on, after the core reader took its part (`src/agent_hub/pulls/covered/delivery.py`).
A `pull_request` delivery is stored at once.
A review, a comment or a check makes the pull request due for one full read, and GitHub is asked at most once a minute for one pull request.
A push to a base branch asks for nothing: the reconciliation compares the merge states.

The job `pulls.covered_read` (`src/agent_hub/pulls/covered/reader.py`) compares each repository with GitHub's list in lanes:

| Lane | Every | Repositories |
| --- | --- | --- |
| fast | 60 s | changed within the last hour, no core repository on the installation, 2,000 points left |
| steady | 300 s | every other one with open pull requests |
| quiet | 1,800 s | without an open pull request, or refused by GitHub |

A repository is counted as current only after a reconciliation in which every open pull request was stored.
The count stays current for twice its lane, at least 600 seconds, counted from that complete reconciliation (`reconciled_at`).
A later answer of GitHub does not renew it: neither a list that names pull requests still to store nor the read of one pull request says that the stored set is complete.
A reconciliation that leaves new pull requests for a later pass stores that on the repository (`incomplete_since`), and the count is not current until a reconciliation stores every open one.
The reader takes at most 30 new pull requests a pass, and only those of installations whose budget admits a read now, so a paused installation never takes the places of the others.

A full read answers after it was asked, and a delivery can arrive in between.
The read of a pull request is therefore stored only where it is not older than the stored row; an older answer changes nothing and the pull request is read again.
GitHub's `updated_at` has the precision of a second and does not tell a delivery from an answer of the same second.
Every `pull_request` delivery that writes a row therefore gives the row a new `generation`, the next turn of one counter of all covered repositories (the sequence `hub.covered_turn`), and a read keeps the number it found when GitHub was asked.
Its answer is the older one when the number moved since, or when its `updated_at` is before the stored one.
A delivery of a pull request the hub does not hold yet is stored as well, also an ended one, so a first read that is on its way finds the row and writes nothing over it.
A pull request GitHub no longer finds is marked closed only when nothing arrived for it since the read was claimed.

The list of a reconciliation has a bound of its own, since its read may be claimed long after the list was answered: a held budget lies between them, and a delivery of that time is inside the claim already.
The reconciliation therefore takes a turn of the same counter before it asks GitHub for the list and keeps it with the pull requests that wait for their first read.
A failed read stores the list's state of a pull request the hub holds as ended only when no delivery wrote the row after that turn and none since the read was claimed.
Otherwise the delivery's state stays, also at the same `updated_at`, and the repository is due again at once, so a fresh list says whether the pull request was reopened since.
A pull request that was reopened without a delivery in between has no such row and is open again as before.

A failure stays where it happened:

- **A repository:** a failed read of its list is stored with its kind, and its count is not current until the list is read again.
  An error nobody expected is stored there as `invalid_answer`, and the pass goes on with the next repository.
- **One pull request:** its repository stays current.
  The pull request keeps its stored state, its merge state counts as not current, and it is therefore never shown as ready.
  It is read again after 300 seconds.
- **A new pull request:** when its first full read fails, the hub stores what GitHub's list says of it, so the count lacks none.
  Where the list has no values the hub can store either, the repository is not current.
- **A reopened pull request:** when the hub holds it as closed, GitHub's list names it open and its full read fails, the hub stores the list's state and values, unless the stored row is newer than the list, by its `updated_at` or by the turn of the delivery that wrote it.
  It is open on the page with a merge state that is not current, and is read again after 300 seconds.
- **A refusal:** when GitHub refuses the repository during any read, the repository is named as not readable.
- **The chart:** a covered repository without a current read at the end of a slot is not counted in that slot.
  The slot stays complete with the others, and its coverage says how many repositories it counts.
  A core repository without a current read makes the slot partial, as before.
  Superseded 2026-12-31 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 17 for the one page: its chart counts the past anew for the repositories that count now.

### 6. The rate limit

GitHub counts GraphQL points per installation: at least 5,000 an hour, as ADR-1137 section 3 names them.
A page of up to 100 open pull requests costs about 3 points, a full read of one about 1.5 points.

| Per repository or pull request | Points an hour |
| --- | --- |
| fast lane, one page | 60 × 3 = 180 |
| steady lane, one page | 12 × 3 = 36 |
| quiet lane, one page | 2 × 3 = 6 |
| one pull request with deliveries in every minute | 60 × 1.5 = 90 |

The repositories were counted on 2026-12-30 through the task owner's GitHub connection.
That approximates what the installations reach; the hub shows the measured use per installation in its capacity view.
The worst case has every covered repository in the fastest lane its installation allows, with one page each:

| Owner | Repositories | Core | Covered | Worst case, points an hour |
| --- | --- | --- | --- | --- |
| DFXswiss | 78 | 8 | 70 | 70 × 36 = 2,520 |
| d-EURO | 11 | 0 | 11 | 11 × 180 = 1,980 |
| DFXServer | 8 | 0 | 8 | 8 × 180 = 1,440 |
| 21gifts | 2 | 2 | 0 | 0 |

- **DFXswiss:** the core reader uses about 3,360 to 3,960 points at a busy hour on the same installation, so both together can exceed 5,000.
  The covered reader therefore stops while fewer than 2,000 points are left.
  The core reader slows down below 1,000 and stops below 200, so the covered reader never causes either.
- **d-EURO and DFXServer:** the reconciliation stays far below 5,000 points.
  Below 2,000 points left, their repositories go on in the steady lane.
- **21gifts:** both repositories are entries of the core list as soon as the App reaches them ([ADR-2869](2869-a-core-repository-of-a-second-organization-counts-once-the-app-reaches-it.md)), so the covered reader never reads them.
- **Full reads** come on top: ten pull requests with constant deliveries add 900 points an hour.
- **Without lanes**, a poll of all 89 covered repositories every 60 seconds would cost 89 × 180 = 16,020 points an hour.
- **The chart over time** (job `pulls.lives`, [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 17): one point per 100 pull requests that changed within 31 days, once a day and under the same floor of 2,000 points.
- **The first pass:** 1,000 pull requests cost about 1,500 points once, spread over the installations; a pass reads at most 30 new ones and 30 known ones.

An installation that waits holds no other one.
While the reader waits, deliveries go on to be stored, and a count that becomes too old shows as not current.
A repository that waits for its first complete reading is named with `budget_pause`.

### 7. The time of each statement

Every statement stays within the bound [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sets, on every single run.
The reads of GitHub and the upkeep of the rows run in jobs, so no request waits for them.
Every statement reads by a key or by an index of the open rows, in batches of at most 500 rows.
`tests/platform/hub/pulls/covered/test_covered_volume.py` runs each of them at 150 repositories, 1,000 open and 30,000 ended pull requests and 20,000 deliveries.

It also reads the largest batch of stored bodies one statement takes: 8 deliveries of 256 KiB each.

The slowest single run of each statement on a test VM with two cores, in the run `tr-b021b0fa04fa` of 2026-12-31, each statement run up to three times:

| Statement | Path | Slowest run |
| --- | --- | --- |
| store the responsible tasks of a batch | job | 15.5 ms |
| store the set of repositories | job | 15.0 ms |
| read the facts of 1,000 pull requests | job | 8.4 ms |
| read 8 stored bodies of 256 KiB each | job | 3.8 ms |
| store a pull request of a delivery | delivery | 2.8 ms |
| the covered repositories that count, with their freshness | request | 1.5 ms |
| store what the job worked out of the repositories outside the figures | job | 1.4 ms |
| the first 500 repositories of the states | request | 0.8 ms |
| count the repositories outside the figures | job | 0.7 ms |
| the stored row of the repositories outside the figures | request | 0.5 ms |
| every other one | job, delivery, request | at most 3.0 ms |

A request counts and names no repository outside the figures any more: it reads the one row the job stored.
The statements that name repositories carry a limit of 500 or 1,000 rows, as the contracts bound their lists, and the totals come from the stored row.

The two requests that carry these lists are also measured whole, at the hub as [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) measures a request, not only by their statements.
`tests/platform/hub/pulls/routes/test_covered_pulls_timing.py::test_the_counts_and_the_states_as_whole_requests_with_every_list_at_its_bound` asks `GET /v1/orgs/{org}/pulls/open-counts` and every page of `GET /v1/orgs/{org}/pulls/states` 20 times each, as an admin, who gets the names, and as a member, who gets the numbers alone.
The volume is 150 counted repositories with 1,000 open and 30,000 ended pull requests, and beside them the repositories outside the figures.
The figure of a request is the one the hub logs for it, and each cell holds the slowest single request and, after the stroke, the slowest single statement behind it, on a test VM with two cores on 2026-12-31:

| Request | Actor | Before, run `tr-526195b6fc22` | After, run `tr-c54b9196ce71` |
| --- | --- | --- | --- |
| `open-counts` | admin | 27.8 ms / 2.0 ms | 6.8 ms / 0.5 ms |
| `open-counts` | member | 17.0 ms / 2.1 ms | 3.0 ms / 0.3 ms |
| `states`, each page | admin | 31.9 ms / 3.5 ms | 11.4 ms / 2.8 ms |
| `states`, each page | member | 61.8 ms / 37.6 ms | 11.7 ms / 1.9 ms |

Before is `develop` at `87c28f01`, where a request counted and named the repositories itself; after is the stored row.
Before is measured with 500 repositories the hub cannot read and 1,000 pending ones, the most its answer could name: with more of them it named every one, and the answer broke its own contract of at most 500 names.
After is measured with 600 and 1,100 of them, so both lists of the admin's answer stand at their bounds of 500 and 1,000 names.
The slowest statement of the member's `states` before is the read of the session, in a test whose longest pause of the collector was 51.3 ms; it is no statement of the lists.
Every single request and statement stays within the maximum of its endpoint, 500 ms, and no maximum is raised.

The way of a `repository` delivery is measured as well, in run `tr-01570b75c916` on a test VM with two cores on 2026-12-31.
`tests/platform/hub/pulls/routes/test_covered_event.py::test_a_repository_delivery_reaches_the_page_by_its_own_event` sends GitHub's signed delivery through `POST /v1/github/webhooks` to a hub that runs the real listener and the real relay with the timed pass off, and waits for the frame `pulls`.
From the request of the delivery to the frame it took 10.5 ms for `archived` and 6.3 ms for `unarchived`, where the relay's timer alone took up to a second before.
`tests/platform/hub/pulls/routes/test_covered_pulls_timing.py::test_a_run_of_repository_deliveries_settles_the_figures_once_at_the_end_of_the_relay_s_pass` measures the relay's pass at the volume above.
A pass of one delivery took 20.5 ms, 3.0 ms until the delivery was handed on and 17.5 ms for the settlement of its organization.
A pass of 40 deliveries of one organization took 82.0 ms, 57.1 ms until the last one was handed on (1.4 ms each) and 24.9 ms for the one settlement.
Settled per delivery, as before, the settlements alone would have held the last of the 40 deliveries for about 40 times 17.5 ms, 700 ms; now no delivery of a pass waits for a settlement, and a delivery that arrives during the one settlement waits for at most that, 24.9 ms here.
`POST /v1/github/webhooks` itself is measured whole as well, at the hub as [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) measures a request, since it now announces the delivery it stored.
`tests/platform/hub/pulls/routes/test_covered_event.py::test_the_webhook_route_as_whole_requests_at_volume_with_and_without_the_announcement` sends GitHub's signed `repository` deliveries `archived` and `unarchived` 25 times each through the real route of a hub with its live bus and its relay.
The tables hold 396 hooks beside the signing one, 16 of them active and the signing one the oldest, so every other active secret is compared first; 100,000 stored deliveries; 990,000 rows of the feed; 1,820 covered repositories with 30,200 pull requests and 30 core repositories with 800.
After is the route as it is, where the bus sends the announcement after the commit and the request runs no statement for it; before is the same route with the announcement taken out, which is all this change adds to the request.
Each cell holds the slowest single request and, after the stroke, the slowest single statement behind it, on test VMs with two cores on 2026-12-31:

| Delivery | Run | Before | After | After, request to the frame `pulls` |
| --- | --- | --- | --- | --- |
| `archived` | `tr-cb5b20546929` | 5.8 ms / 1.4 ms | 6.9 ms / 1.5 ms | 80.7 ms |
| `unarchived` | `tr-cb5b20546929` | 6.2 ms / 1.2 ms | 7.5 ms / 1.2 ms | 71.5 ms |
| `archived` | `tr-9b4646213ad9` | 1.2 ms / 0.2 ms | 1.9 ms / 0.3 ms | 31.5 ms |
| `unarchived` | `tr-9b4646213ad9` | 1.1 ms / 0.2 ms | 1.5 ms / 0.2 ms | 25.1 ms |

A request makes 5 statements in either form.
The first request of a hub, before these, was the slowest of each run, 14.4 ms and 3.6 ms with 10 statements; the list of response times holds the slowest request of the newer run with it, 3.6 ms.
The last column is the time from the request to the frame at that volume, with the settlement of the organization's figures in the relay's pass; without the announcement no frame came before the relay's timed pass.
Every single request and statement stays within the maximum of the endpoint, 500 ms, and no maximum is raised.
These figures are measured and judged by no test ([ADR-3753](3753-software-tests-and-the-100-ms-measurement-are-separate.md)).

## Consequences

- The page and the command show pull requests nobody registered, with their full state.
- A repository the installations do not reach, or one not read completely yet, is named instead of being missing.
- There is no feature switch.
- Two kinds of rows hold a pull request's state, and a new column of the page has to be added to both.
