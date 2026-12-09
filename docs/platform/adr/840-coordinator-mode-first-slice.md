# ADR-840: Working mode `coordinator`, first slice – a driver sequences one pull-request task, wakes the model only for bounded work and never replaces the pull request

Status: Proposed (2026-12-09); amends [ADR-098](098-working-modes.md) §1 (one refusal of a mode, section 5), §5 (the
row `coordinator`, section 4) and §9 (the first slice of step 4 needs step 1 only, section 7)

- [KONZEPT](../KONZEPT.md): [E-32](../KONZEPT.md#e-32), [§10](../KONZEPT.md#k-10), [A2](../KONZEPT.md#a-2)
- Deviates from DESIGN.md: no
- Summary: The working mode `coordinator` of ADR-098 gets its first slice: a person switches it on for one pull-request task, and a runner driver then owns the sequence of that task's pull request - review run 1, review run 2, checks, conflicts, round limit - with platform operations only. It starts the review runs as children, reads verdicts, checks and mergeability itself and wakes the task's session only for bounded work: fix findings, fix red checks, resolve a conflict, write the closing comment. While the mode is on, the task's pull request is updated and never replaced: another `github.create_pull_request` of the task in the same repository is refused. Pickup of issues, mentions and orders, preconditions, the duplicate check across tasks and conflict mandates stay open.

(Numbered after its pull request, `adr/README.md`.)

## Context

- **The need**, measured by the owner (task of 2026-12-09): a pull-request task is steered by its model turn by turn;
  after every push the model decides again what comes next, waits for checks and reviews, starts its review children
  and reacts to their verdicts. Tokens go into steering instead of work, and pull requests are re-created instead of
  updated: from 2026-11-25 to 2026-12-09 one AI account of the operator merged 267 pull requests and closed 167
  without a merge, almost all of the 100 most recent closed ones replaced by a successor, one change at its 15th pull
  request, each time with every review again. The common cause: `github.merge_base` refuses a head in a fork
  (`merge_unsupported`), and the model builds a new branch and a new pull request instead of updating the old one.
- **The legacy coordinator** (`docs/issue-coordinator.md`, "Workflow (script-owned)"; `src/agent_cli/coordinator*.py`)
  separates the roles: a script owns the order implementation → inner review → checks → review pair 1 → its comment →
  review pair 2 → its comment → CI → Ready and starts a model lane only for one bounded piece of work. It runs on a
  device with `git`, a local ledger and worker logins; ADR-098 makes it the mode `coordinator`.
- **What the platform has**: the mode foundation of ADR-098 step 1 ([spec/18](../spec/18-working-modes.md): catalogue,
  `task.mode`, record, the driver frame `agent_runner.modes.drivers` with state, rate budget, operations as the
  session's and the wake-up); children (`subagent.request`, ADR-088) and rights profiles (ADR-094); `review.verdict`
  per head and `github.list_reviews` with the platform verdicts; the brief answer of `github.get_pull_request` (head,
  state, `mergeable`, the state of the head's checks); "Fix conflicts" by merge commit (`github.merge_base`, ADR-084,
  A2) and the rebase of the task's own fork branch (`github.rebase`, FIX-02).

## Decision

### 1. One task is one order; a person switches the mode on

- The slice drives exactly one pull request: the one the task opened. The person's instruction is the order. A person
  switches the mode on in the web, with the agent tool or with a sentence of the instruction (`task.mode` with the
  quote, ADR-098 §3). **Nothing switches it on by itself** (ADR-098 §2). Without the mode a task works as before.
- Catalogue entry `coordinator`, version 1, `test: false`, drivers `["coordinator"]`, settings the empty closed object,
  needs none, accesses none (section 6), `passes_on: false`. `operations` lists every type the mode uses: the ones
  its driver requests (`github.get_pull_request`, `github.list_reviews`, `github.merge_base`, `subagent.request`,
  `subagent.stop`, `human.question`) and the ones its brief asks of the session (`github.commit`, `github.push`,
  `github.rebase`, `github.get_job_logs`, `github.comment`).
- Brief: the section "Working mode: coordinator" of `images/harness/RULES.md` (section 3).

### 2. The driver and what it sees

- The driver reads nothing on GitHub itself and holds no credential (ADR-538 §4): every read and write is an operation
  of the task's main session with the chooser as acting user, through the ordinary pipeline (spec/18 §6).
- **Change to the driver frame**: a driver declares `watches`, the operation types whose records of its task the
  frame reads from the device store before each step (newest first, a bounded number per type), and `pulls`, whether
  it needs the task's pull requests; the step then sees the records, the pull requests and `turn_ended` - whether the
  task's main session is `idle` or `suspended`. The pull requests are the existing `results.task_pulls` (the one
  `github.rerun` uses, ADR-552): those of this device's records, and, when there are none, those the hub registered
  for the task on another device; the frame reads them before the step's transaction. A driver that rests without a
  change keeps the time of its next step. The wake stays as it is: the last operation the step requested.
- The driver keeps no SHA and no repository in its state (the hub sees metadata only, counters are numbers): the pull
  request is the task's pull request with the highest number (a task of this slice has one); the head, its state,
  `mergeable` and the checks come from the newest `github.get_pull_request` `brief` of that pull request; a review run
  is the driver's own `subagent.request` whose purpose names the run, the pull request and the first 12 digits of the
  head, with the child in its result, and it counts only when it was requested after the driver started (the counter
  `epoch`); verdicts come from the newest `github.list_reviews`. Times are counters in seconds since the epoch.
- **A read after the last push**: the driver decides only on a `github.get_pull_request` answer requested after the
  newest `github.push` or `github.rebase` of the task finished, and it acts on the session's work only while the
  session's turn has ended - so a session that pushes in steps is never reviewed in the middle of its work, and a
  read from before the last push is never taken for the head.
- **A device that takes the task over** (ADR-087) holds none of the old device's records but the hub's registration
  of the task's pull requests: the driver keeps its counters from the reported state, finds the pull request through
  the hub, reads the head again and starts the review runs of that head again (their records stayed on the old
  device). The frame runs a driver only for a task with a live main session; ADR-087 starts a successor for a session
  that was working or had an undelivered prompt, not for one whose turn had ended. After a device failure in a step
  where the turn had ended, the mode therefore rests until the task has a main session again - a person's next
  instruction starts one -, and it neither steps nor asks meanwhile (it fails safe, ADR-098 §3).

### 3. The step machine

Constants of version 1 (settings of a later version, section "Deviations"): `POLL` 180 s, `REVIEW_WAIT` 4 h,
`FIX_WAIT` 2 h, `CHECKS_WAIT` 6 h, `CLOSED_POLL` 1 h, `ROUNDS` 10. A step that waits requests a fresh
`github.get_pull_request` `brief` (in a review step also a `github.list_reviews`) for the next step. A step that wakes
the session requests the operation it hands over last, so the wake carries it: a fresh read, a fresh
`github.list_reviews`, or - for a conflict - `github.merge_base` alone.

| Step | What the driver does, without a model | Next |
|---|---|---|
| `start` | Waits, without a GitHub read, until the task has a pull request. | `observe` |
| `observe`, `done` | Once the turn has ended, on a read after the last push: `mergeable` false → one round counted, `github.merge_base` and a wake → `conflict`. Otherwise the review runs of the head, run 1 then run 2: a missing run starts → `review_1` or `review_2`; a run without a verdict yet (a reopened pull request, a restart) is followed again → `review_1` or `review_2`; a rejected run (the session was woken for it and ended its turn without a push) → `fixing`, which asks the person after `FIX_WAIT`; both passed → `checks` (`done` stays, one read every `CLOSED_POLL`). | `review_1`, `review_2`, `fixing`, `checks`, `conflict`, `closed` |
| `review_1`, `review_2` | Run *n* is a child started with the fixed review prompt (below) for exactly this head. The verdict of that child on that head: `passed` → `subagent.stop`, after run 1 run 2 starts, after run 2 → `checks`; `rejected` → `subagent.stop`, one round counted, a wake → `fixing`. A new head → `subagent.stop` → `observe`. No verdict within `REVIEW_WAIT` → `subagent.stop` and the run starts once more; the second time → `subagent.stop` and `asked`. | `review_2`, `checks`, `fixing`, `observe`, `asked`, `closed` |
| `checks` | Checks of the head: `success` → a wake → `done`; `failure` → one round counted, a wake → `fixing`; `pending`, `none` or unknown longer than `CHECKS_WAIT` → `asked`. | `done`, `fixing`, `asked`, `observe`, `closed` |
| `fixing`, `conflict` | Waits for a head other than the one of the wake → `observe`. Once the turn has ended on the same head: a conflict that GitHub no longer reports → `observe`; for a head whose run 2 passed, green checks → a wake → `done` and checks no longer red → `checks` (a local CI report the session posted turns a guard's check green without a new head), while still red checks count no new round and wake nobody; otherwise no new head `FIX_WAIT` after the wake → `asked`. | `observe`, `checks`, `done`, `asked`, `closed` |
| `asked` | One `human.question` with a fixed text naming the pull request and the reason (round limit, no verdict, a run that could not start, checks, no push after a wake); the person answers the session as always. A new head resets the rounds → `observe`. To have the same head reviewed again, a person switches the mode off and on: the driver starts over (`epoch`). | `observe`, `closed` |
| `closed` | The pull request is merged or closed: one read every `CLOSED_POLL`; reopened → `observe` with a new `epoch`, so the review runs of the head start again (their children were stopped). | `observe` |

- A round - a rejected run, red checks or a conflict - that would exceed `ROUNDS` goes to `asked` instead of waking
  the session; so a conflict that comes back after every push (for example a fork head whose rebase stops at a
  conflict) ends with a question to the person. A review run whose
  `subagent.request` failed goes to `asked` too.
- Every step leaves for `closed` when the read says the pull request is closed (a review step stops its child with
  `subagent.stop` first), and for `start` when the task has no pull request.
- **Order of the reviews and the suite**: the run-1 child posts the Review 1 comment of its head, after which the
  repository's own rules start the full suite (ADR-655, ADR-823); the driver starts nothing else and reads the checks
  that follow. In a repository whose guard waits for a local CI report, the guard's check is red until the report is
  posted; the wake of that red check tells the session to post it.

**The review run.** The child gets the fixed prompt: the repository, the number and the full head; read
`CONTRIBUTING.md` and `REVIEW.md` at the base revision; review against them; change no files and push nothing; post
the review as the A38 review comment of run 1 or 2 (`github.comment` with `a38_review`) and give `review.verdict` for
exactly that head. It is started **without a rights profile** (it has the main session's rights): the profile
`review` lacks the class `write` that `github.comment` needs (ADR-094 §2), and the A38 comment is what the guard and
the suite of a repository wait for. When the mode `a38` posts the review records itself (ADR-098 step 3), its children
get the role `review`.

### 4. What wakes the model, and what no longer needs it

The wake is the frame's platform sentence ("operation … finished. Read its result with get_operation and continue as
the section of the mode in your rules says."). The brief maps the operation of a wake to one bounded piece of work:

| Wake with | The session does |
|---|---|
| `github.list_reviews` (a `rejected` verdict of the run) | reads the run's review comment on the pull request, fixes every finding, commits, pushes to the same branch, ends its turn |
| `github.get_pull_request`, checks `failure` | reads the failed jobs (`github.get_job_logs`) and fixes them, commits, pushes and ends its turn - or, when the red check is a guard that waits for the local CI report, posts that report and ends its turn |
| `github.get_pull_request`, checks `success` | writes the closing comment the repository asks for and ends its turn; it leaves draft only where the repository has no guard that owns it |
| `github.merge_base` | resolves the conflicts on the same branch (below) |

**Steering turns that no longer need a model**: waiting for and reading checks, verdicts and mergeability; deciding
the next step after every push, verdict, check result and conflict; starting both review runs with their prompts,
stopping their children and starting a run again that gave no verdict; counting rounds and asking the person at the
limit or when nothing moves; and the rule "update, do not replace" (section 5). The model keeps the work.

**Conflicts.** `mergeable` false on GitHub is the only conflict signal (a moved base alone is none). The driver
requests `github.merge_base` for the task's pull request and wakes the session with it: the session resolves the
conflicts, commits with `"merge": true` and pushes to **the same branch** (ADR-084, A2). For a head in a fork, which
`github.merge_base` refuses today (`merge_unsupported`), the session uses the platform's operation for its own fork
branch, `github.rebase` (FIX-02); when that is refused too, it asks the person with `human.question` and names the
refusal. This amends the row `coordinator` of ADR-098 §5 ("a rebase stays unbuilt"): the rebase of the task's own fork
branch with a lease, which the platform already has, is the way while the merge commit is refused for a fork head;
when `github.merge_base` supports fork heads (open work outside this ADR), the merge commit covers them.

### 5. The pull request is never replaced

While the mode `coordinator` is on for a task, `github.create_pull_request` of that task is refused when the task
already has a pull request in the same repository (case folded; `results.task_pulls`, this device's records and,
when they name none there, the hub's registration of another device) and none of them is open on GitHub with the same
head branch and base (that one goes through: GitHub answers with the existing pull request, also when a session on a
new device announces it again; once the task's pull request is closed, a new one with the same head is a replacement
too). The refusal is part of the type's pre-check, after its text and repository
checks, registered `rejected` and never executed, with the existing error code `rights_denied` and a sentence naming
the existing pull request and saying that a person may switch the mode off for a new one. A second pull request of
the task to another base needs the mode off as well.

This amends ADR-098 §1 ("modes … never narrow what the task's own sessions may do") for this one refusal: the
measured replacements happened under rules that already said "update the existing pull request", and only a refusal
the session cannot pass over ends them. It narrows nothing else and only while a person keeps the mode on.

### 6. Owner decisions this slice needs

None of ADR-098 §7. The review children run on the subscriptions the task's sessions use (no helper on a further
subscription: D6 not needed), and every GitHub step acts with the task's own GitHub identities (no worker login: D7 not
needed). The owner decides this ADR itself, with its three amendments of ADR-098 (§1, §5, §9).

### 7. What of ADR-098 steps 2 and 3 the slice needs

ADR-098 §9 lets step 4 follow steps 1 and 3. This slice needs step 1 only:

- Not needed: `orchestrator`, `merge_lane`, `mac_checks`, `notifications`, `subscription_login`, the `a38` test report
  (a public repository's checks run on GitHub Actions; a private repository's local CI report stays the session's, as
  today).
- Overlap with `a38` (step 3, "review runs and Ready"): the slice's review runs are a small form of them. When `a38`
  is built, its driver takes them over, and the coordinator gets `needs: ["a38"]` in a new catalogue version.
- Nothing that other work depends on moves: the rest of step 4 (pickup and orders) and every other package keep their
  place.

## Consequences

- A person switches the mode on for a pull-request task; from then on the driver keeps the sequence, and the model
  works only when there is work. A task without the mode is unchanged.
- The task's pull request is never replaced while the mode is on.
- The driver is a deterministic function of the records its device holds, so it moves with the runner's decisions
  if they move to another component.
- Plaintext at the hub: the mode's name and its driver state (step names, counters, times), as ADR-098 §3 allows.

## Open (left of steps 4 and 5)

- Pickup of issues and mentions for a configured GitHub login (D7) and orders created on the platform without a task.
- Preconditions with override and skip by a person (`human.approval`).
- The duplicate check against open pull requests of other tasks.
- The assessment before the round limit (the legacy check lane with `continue`, `change-approach`, `abort`).
- Conflict mandates for pull requests of other sessions (`docs/conflict-mandate.md`).
- Leaving draft where a repository has no guard (`github.ready_for_review`, ADR-098 §8).

## Deviations

- **ADR-098 §4** ("polling intervals are mode settings"): the intervals and the round limit are constants of version 1
  (section 3); mode settings do not exist yet (spec/18, section "Open"). They become settings with the first mode version that has
  settings.
- **ADR-094 §2** (roles keep work and review apart): the review children run without the profile `review` (section
  3) until `a38` posts the records.

## Alternatives considered

- **A stricter brief only**: the measured replacements happened under rules that already said "update"; a pre-check
  cannot be forgotten.
- **A new error code `replacement_refused`**: it would extend the closed list in the contracts, the hub, the guest and
  the web for one refusal whose meaning - this task may not do this - `rights_denied` already carries.
- **The driver writes the merge commit itself**: GitHub reports `mergeable` false only for real conflicts, which need
  the model; a clean update is never needed (a moved base is no reason).
- **Wait for `a38` first**: the review runs are the smallest part of step 3; building them here and handing them over
  later gives the owner the script-driven task without all of step 3.
