# ADR-4675: The hub keeps the state of every pull request the platform created, in every repository

Status: Accepted (2026-12-31), under rule [E-93](../KONZEPT.md#e-93): only the hub's synchronizer reads GitHub, and everything else reads what it stored.
It extends which pull requests [ADR-4518](4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md) keeps and uses its tables, reader, lanes and budget.
[ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) stays as it is.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: Every pull request the platform created has a kept state, whether or not its repository is a core one or its owner has a webhook.
  Where the hub cannot read it, its state is unknown: it is shown as unknown with the reason, never as ready, and counts in no number of open ones.

(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-4518 keeps the pull requests of every repository whose owner has an active owner webhook.
A pull request a task created in any other repository had no state: `pr show` answered `not_kept`, and the page did not show it.
`pr list --task` did not even name its link, because an open task's link outside the core repositories had no source for its state and was stored as `unknown`.

## Decision

### 1. The signal

The platform created a pull request when a session registered it with the role `created` or `adopted` (`hub.pr_involvement`).
The operation `github.create_pull_request` registers `adopted` where the pull request was already open.
The registration carries an opaque tag, and two tables say its repository and number in the clear:

| Source | Says |
| --- | --- |
| `hub.pr_link_pull` with the source `device` | the name the creating device gave its link |
| `hub.pull_record_pull` | the registration with its head, whose newest operation has the same tag |

- A name a member gave a link proves no creation and is not used.
- A listed core repository keeps its pull requests with its own reader, those of the hub's releases among them.
- A pull request known by its tag alone cannot be kept, since the hub cannot read which one it is.

A release pull request is opened by the CI controller of a device and not by an operation.
The controller hands it to the runner (op `release`), which registers it for the repository's fixed task with the role `created`, its head and the field `release` (`src/agent_runner/contexts/involvement.py`).

- The controller keeps what is not registered yet in its ledger and asks again with a growing wait, from 5 seconds up to an hour; a restart asks at once.
- The registration stores the pull request in `hub.covered_pull` and its repository in `hub.covered_repo` at once, and nothing else but its audit row (`pr.involved`).
  It writes no row of `hub.pr_involvement`, `hub.pr_link_pull` or `hub.pull_record_pull`, no link and no task link.
- The reason is that merge, auto-merge, the review records and the start of checks read those rows as the work of a task's operation.
  A creation row would make a pull request count as one of an admin (`from_admin`, `src/agent_hub/automerge/admins.py`) and would name the workgroup that bears its checks (`PULL_OUTSIDE`, `src/agent_hub/cistart/store.py`).
  Without such a row these readers need no exception, and neither does a reader that is written later.
- A repetition finds the kept pull request and changes nothing.
- While `pull_records_all_repositories` is off, the hub refuses the registration with `400` at `/release`.
  The device may have read the switch before it went off, and it then asks again instead of taking the pull request for registered.
- It registers only what it opened itself.
  After an opening whose answer was lost, the open one of the same two branches in the next list counts as its own.
- One of a listed core repository is not registered, since the core reader keeps it.

### 2. Taking them in

The job `pulls.covered_created` (`src/agent_hub/pulls/covered/created.py`) is woken by three events:

- such a registration was stored;
- the outcome of a link was stored, by a device's report or by one of the two jobs that book it;
- the hub can no longer read a repository, so that a stored outcome counts from then on (section 4).

It wakes the reader for what it took in, so a new pull request is read at once and not at the reader's next turn.
A release pull request is taken in by its registration itself (section 1), which wakes this job and the reader.
Every 5 seconds it also runs as the safety net ([E-105](../KONZEPT.md#e-105)).
What such a pass takes in or ends without a wake is logged as a loss of the event path (`metric pulls_covered_created_lost`).
So is a retired repository it brings back without a wake for a release pull request a request kept there (ADR-4518 section 2).
It walks over both tables from the oldest row on after every start of the hub, 500 rows a statement, so the open pull requests from before are taken in without a step of a person.
What this first walk finds is no loss and is not logged.
One the platform already knows as ended is left out: it has a link, and none of its links goes on.

A new row of `hub.covered_pull` has `platform` set and says what the hub knows without GitHub: repository, number, responsible task, the time of the registration and, where it is registered, the head.
Its title says that it is not read yet.
A release pull request has no responsible task, unless its title names one.
It is due at once, and every answer of GitHub is newer than it.

### 3. A repository without an owner webhook

Its row of `hub.covered_repo` is `only_created`.
The reader asks GitHub for the platform's own pull requests one by one and never for the list, so no other pull request of the repository is stored.
The lanes, the bounds of 30 pull requests a pass and the budget of ADR-4518 section 6 hold for these reads.
One pull request costs about 1.5 points a read, at most 90 points an hour in the fast lane and 18 in the steady one.

No event of such a repository reaches the hub's readers:

- Its owner has no webhook into the hub.
- The App's webhook could speak for a repository its installation reaches.
  A delivery of it for an owner without an owner webhook is refused, or stored and handed to no reader until package S5 of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) (`APP_HOOK_HANDOFF` in `src/agent_hub/webhooks/relay.py`), because the installation's binding is not verified yet.

Asking GitHub in the lanes is therefore the fastest way that remains, and the rate limit bounds how often.
The rule is: without a webhook the background reader reconciles within the limits of ADR-4518 section 6.
Once the relay hands such deliveries on, `delivery.py` stores them for these pull requests without a further change.

- With a new webhook the repository is covered as every other one, and without its webhook it becomes `only_created`.
- It is `retired` when its last pull request of the platform ended, or when it becomes a core repository.
- A renamed repository keeps its pull requests under GitHub's ID.
  Registrations under the old and the new name are one pull request, and where a delivery stored it under the new name first, that row is kept and becomes the platform's.

**Opened again.**
For the same lack of an event the reader asks GitHub for each closed pull request again, also in a `retired` repository.
It does so for 7 days after the close and every 1,800 seconds, the quiet lane.
One that is open again brings its repository back.

| Bound | Value |
| --- | --- |
| a pass | one closed pull request, after every other read |
| budget | only with at least 2,000 points left on its installation |
| cost of one | at most two asks an hour: about 3 points, about 504 in the 7 days |
| cost of all | that for each closed one of the 7 days, and none below the 2,000 points |

A pull request is mostly opened again within days, and without the 7 days the number of closed ones to ask for would only grow.
A merged one is never asked for, because GitHub cannot open it again.
A failed ask moves only `asked_at`, which is written before GitHub is asked; everything else stored stays.

### 4. What cannot be read is shown

| Situation | Shown |
| --- | --- |
| not asked yet | the values of the registration, step `not_read_yet` |
| the budget holds the reader before the first turn of the repository, or a read is due for more than 60 seconds | the last stored state, step `read_throttled` |
| the repository is refused, not reached, archived or failed, or the newest read of the pull request failed | the last stored state, step `read_failed` |

- It is never ready then: the stored merge state counts as not current, also once an answer is older than 600 seconds or twice the lane.
- A hold or a failure of one pull request leaves the count of its repository as it is.
- Where the hub cannot read the repository, the end of the link ends the pull request, once no link of the pull request goes on.
  The end is the outcome a device reported, else what the hub read of the link itself, else the end a device's watch reported.
  Outside the organization of the hub's installation no name of a link is stored in the clear, so the link is found by the tag of the operation that registered the pull request.
- A device reports the end of each pull request it opened, also after its task ended.
  It reads one of an ended task at GitHub only where the hub's list of repositories does not name the repository, because the hub reads the others itself.
  Each of these is read at most once an hour, and at most 5 of them in a round of 300 seconds.
- Every member sees the repository's name with the reason, because the pull request itself is shown to every member.
  Any other unreadable repository stays named to admins only ([ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md)).

**Open only where it is known** (amendment of 2027-01-02, #5838).
A new row says `open` before anybody asked GitHub, and in a repository the hub cannot read nobody ever does.
Such a stored `open` is no fact, so a pull request that ended long ago counted as open for ever.

- A pull request the platform created counts by itself while the hub knows that it is open: GitHub answered for it once, and its repository is `covered`.
  Its repository makes no total incomplete.
- Every other one is unknown and in no number, list or course of the open pull requests, whatever its row says.
  It counts again from the next answer of GitHub on.
- A short failure of the reader or the budget changes nothing: the repository stays `covered`, and the last answer holds.
- `GET /v1/orgs/{org}/pulls/states` still answers its row, in the form of one GitHub never answered for (`read_at` null, `base` and `head` `unknown`, no merge state), with the reason of its repository.
  The hub alone decides this, by the rule of its counts.
  The command line (`state_known` in `src/agent_platform/pullstate.py`) and the web client (`fromStates` in `web/src/core/pulls/hubState.ts`) read that form and show the pull request as unknown, apart from the open ones.
- The rule is applied when the counts are worked out, so the first pass after a release corrects what was stored before, and no migration is needed.

**Another organization.**
One hub process reads GitHub for one organization, the one of `AGENT_HUB_CORE_REPOS_ORG`.
In any other one the repository is `not_installed`.
Where that organization named an installation of its own on its company record, `read_failure` is `not_configured` beside it, and `pulls/states` answers the reader `not_configured` without a read error.
So a missing reader is told from a missing installation; whether that installation reaches the repository is not known.

Reading it with that installation and its own budget is not possible in this process:

- `src/agent_hub/dfx_app/shared.py` holds one provider for the process, bound to one organization by its provisioning record;
- `src/agent_hub/dfx_app/provider.py` refuses every other organization (`cross_tenant`);
- `src/agent_hub/github_access.py` holds one scope, and `hub.installation_reach` is written for its organization alone.

It would be solved there, by a provider, a scope and a reach for each organization.
That changes who may use which installation, so it is a decision of its own and no part of this one.

### 5. The state of a link

The row of `hub.covered_pull` is a further source of a link's state (`src/agent_hub/contexts/linkstates.py`).
So an open task's link outside the core repositories is `open` or `ended` and stands in the list of the task.
An `open` the hub does not know (section 4) makes no link open: the link is `unknown` with its reason, and in no count of open links.
In a repository without an owner webhook only the row of a pull request the platform created counts, because nobody reads any other row there.

### 6. Display only

No merge, auto-merge, Ready, review record or start of a check reads these rows, and the meaning of a core repository stays.
The registration of a release pull request writes these rows alone, so those parts do not see it (section 1).

## Consequences

- There is no feature switch, no list and no manual step.
- In a repository without a webhook a pull request opened again more than 7 days after its close is not noticed.
  Neither is one whose repository was renamed after its close, nor one that had ended already when it was registered.
- A release pull request has no link, so no device reports its end.
  In a repository the hub cannot read its state stays unknown, and it counts as open nowhere.
- The hub is released before the runners: an older hub refuses the field `release`, and the controller then asks again at most an hour later.
- The hub reads no repository with the installation of another organization (section 4).
- The chart counts such a pull request only while its repository has a current count.
