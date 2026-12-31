# ADR-4675: The hub keeps the state of every pull request the platform created, in every repository

Status: Accepted (2026-12-31), under rule [E-93](../KONZEPT.md#e-93): only the hub's synchronizer reads GitHub, and everything else reads what it stored.
It extends which pull requests [ADR-4518](4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md) keeps and uses its tables, reader, lanes and budget.
[ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) stays as it is.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: Every pull request the platform created has a kept state, whether or not its repository is a core one or its owner has a webhook.
  Where the hub cannot read it, it is shown with the last stored state and the reason, and never as ready.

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

### 2. Taking them in

The job `pulls.covered_created` (`src/agent_hub/pulls/covered/created.py`) is woken by three events:

- such a registration was stored;
- the outcome of a link was stored, by a device's report or by one of the two jobs that book it;
- the hub can no longer read a repository, so that a stored outcome counts from then on (section 4).

It wakes the reader for what it took in, so a new pull request is read at once and not at the reader's next turn.
Every 5 seconds it also runs as the safety net ([E-105](../KONZEPT.md#e-105)).
What such a pass takes in or ends without a wake is logged as a loss of the event path (`metric pulls_covered_created_lost`).
It walks over both tables from the oldest row on after every start of the hub, 500 rows a statement, so the open pull requests from before are taken in without a step of a person.
What this first walk finds is no loss and is not logged.
One the platform already knows as ended is left out: it has a link, and none of its links goes on.

A new row of `hub.covered_pull` has `platform` set and says what the hub knows without GitHub: repository, number, responsible task, the time of the registration and, where it is registered, the head.
Its title says that it is not read yet.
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

### 4. What cannot be read is shown

| Situation | Shown |
| --- | --- |
| not asked yet | the values of the registration, step `not_read_yet` |
| the budget holds the reader before the first turn of the repository, or a read is due for more than 60 seconds | the last stored state, step `read_throttled` |
| the repository is refused, not reached, archived or failed, or the newest read of the pull request failed | the last stored state, step `read_failed` |

- It is never ready then: the stored merge state counts as not current, also once an answer is older than 600 seconds or twice the lane.
- A hold or a failure of one pull request leaves the count of its repository as it is.
- Where the hub cannot read the repository, the end a device reported of the link ends the pull request, once no link of the pull request goes on.
- Every member sees the repository's name with the reason, because the pull request itself is shown to every member.
  Any other unreadable repository stays named to admins only ([ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md)).
- Such a pull request counts by itself, and its repository makes no total incomplete.

### 5. The state of a link

The row of `hub.covered_pull` is a further source of a link's state (`src/agent_hub/contexts/linkstates.py`).
So an open task's link outside the core repositories is `open` or `ended` and stands in the list of the task.
In a repository without an owner webhook only the row of a pull request the platform created counts, because nobody reads any other row there.

### 6. Display only

No merge, auto-merge, Ready, review record or start of a check reads these rows, and the meaning of a core repository stays.

## Consequences

- There is no feature switch, no list and no manual step.
- A pull request that is closed and opened again in a repository without a webhook is not noticed by itself.
- The CI controller of a device registers no release pull request it opens (`src/agent_runner/ci/controller.py`, `_releases`).
  Outside the core repositories the hub therefore knows such a one only by an owner webhook.
- The reader reads the organization of the hub's own installation.
  For another organization the repository is `not_installed`, also where an installation of that organization reaches it, and the pull request is shown as not reached with the step `read_failed`.
- The chart counts such a pull request only while its repository has a current count.
