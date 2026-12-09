# ADR-840: Working mode `coordinator`, first slice – a driver sequences one pull-request task, wakes the model only for bounded work and never replaces the pull request

Status: Proposed (2026-12-09); builds part of steps 4 and 5 of [ADR-098](098-working-modes.md) §9 (the rest stays
open, section "Open"); changes nothing of ADR-098's build order

- [KONZEPT](../KONZEPT.md): [E-32](../KONZEPT.md#e-32), [§10](../KONZEPT.md#k-10), [A2](../KONZEPT.md#a-2)
- Deviates from DESIGN.md: no
- Summary: The working mode `coordinator` (catalogue v1 of ADR-098) gets its first slice: a person switches it on for one pull-request task, and a runner driver then owns the sequence of that task's pull request - review run 1, review run 2, checks, conflicts, round limit - with platform operations only. It starts the two review runs as children with the role `review`, reads verdicts, checks and mergeability itself, and wakes the task's session only for bounded work: fix findings, fix red checks, resolve a conflict, write the closing comment. While the mode is on, the task's pull request is updated and never replaced: a second `github.create_pull_request` of the task in the same repository with another head or base is refused (`replacement_refused`). Pickup of issues, mentions and orders, preconditions, the duplicate check across tasks and conflict mandates stay open.

(Numbered after its pull request, `adr/README.md`.)

## Context

- **The need.** A pull-request task on the platform is steered by its model turn by turn: after every push the model
  decides again what comes next, polls checks and reviews, starts its review children and reacts to their verdicts.
  Two measured costs follow. Tokens go into steering instead of work. And pull requests are re-created instead of
  updated: from 2026-11-25 to 2026-12-09 one AI account of the operator merged 267 pull requests and closed 167
  without a merge; almost all of the 100 most recent closed ones were replaced by a successor, one change reached its
  15th pull request, each time with every review again. The common cause: `github.merge_base` refuses a head in a fork
  (`merge_unsupported`), and the model, which re-decides the process every turn, builds a new branch and a new pull
  request instead of updating the old one.
- **The legacy coordinator** (`docs/issue-coordinator.md`, "Workflow (script-owned)"; `src/agent_cli/coordinator*.py`)
  already separates the roles: a script owns the order implementation → inner review → checks → review pair 1 → its
  comment → review pair 2 → its comment → CI → Ready, and starts a model lane only for one bounded piece of work. It
  runs on a device with `git`, a local ledger and worker logins; ADR-098 makes it the mode `coordinator` of a task and
  §5 says what "complete" means for it.
- **What the platform already has**: the mode foundation of ADR-098 step 1 (catalogue, `task.mode`, the record, the
  driver frame `agent_runner.modes.drivers` with state, rate budget, operations as the session's and the wake-up;
  [spec/18-working-modes.md](../spec/18-working-modes.md)); children with a rights profile (`subagent.request` with
  `profile`, ADR-094); `review.verdict` per head and `github.list_reviews` with the platform verdicts; the brief
  answer of `github.get_pull_request` (head, state, `mergeable`, the state of the head's checks); "Fix conflicts" by
  merge commit (`github.merge_base`, ADR-084, A2) and the rebase of the task's own fork branch (`github.rebase`).

## Decision

### 1. One task is one order; a person switches the mode on

- The slice drives exactly one pull request: the one the task opened. The person's instruction is the order. The
  person switches the mode on in the web, with the agent tool or with a sentence of the instruction (`task.mode` with
  the quote, ADR-098 §3). **Nothing switches it on by itself** (ADR-098 §2): no default, no inheritance by a workgroup,
  a repository or a template. Without the mode a task works exactly as before.
- Catalogue entry `coordinator`, version 1, `test: false`; drivers `["coordinator"]`; operations the driver requests
  (`github.get_pull_request`, `github.list_reviews`, `github.merge_base`, `subagent.request`, `subagent.stop`,
  `human.question`); settings: the empty closed object (the intervals and the round limit of section 2 are constants
  of version 1); needs: none; accesses: none (section 5); `passes_on: false`.
- Brief: the section "Working mode: coordinator" of `images/harness/RULES.md` tells the session what each wake means
  (section 3) and that a conflict is resolved on the existing branch (section 4).

### 2. The step machine of the driver

The driver is a deterministic function of the driver state (step and counters), the task's operation records on the
device and whether the turn of the task's main session has ended (state `idle` or `suspended`). It reads nothing on
GitHub itself and holds no credential (ADR-538 §4): every read and write is an operation of the task's main session,
with the chooser of the mode as acting user and the ordinary pipeline (spec/18 §6). It acts on a result only while the
session's turn has ended, so a session that pushes in steps is never reviewed in the middle of its work.

| Step | What the driver does, without a model | Next |
|---|---|---|
| `start` | Waits, without a GitHub read, until the task has a pull request: its newest succeeded `github.create_pull_request` (repository from the parameters, number from the result). The session opens the draft and implements as the rules of the harness say. | `observe` |
| `observe` | Every `POLL` (120 s) one `github.get_pull_request` `brief`. On the newest answer, once the turn has ended: closed → `closed`; `mergeable` false → `github.merge_base` and a wake (section 4) → `conflict`; a head that no review run of this mode covers → review run 1. | `review_1`, `conflict`, `closed` |
| `review_1`, `review_2` | Starts the run: `subagent.request` with `profile` `review` and the fixed review prompt (section 3) for exactly this head, then every `POLL` one `github.list_reviews`. The verdict of that child on that head: `passed` → `subagent.stop`; after run 1 run 2 starts, after run 2 → `checks`. `rejected` → `subagent.stop`, one round counted, a wake → `observe`. A new head meanwhile → `subagent.stop` → `observe`. No verdict within `REVIEW_WAIT` (4 h) → the run starts once more; a second time → `human.question`. | `review_2`, `checks`, `observe` |
| `checks` | Every `POLL` one `github.get_pull_request` `brief`: checks `success` → a wake → `done`; `failure` → one round counted, a wake → `observe`; `pending` or `none` → stays. A new head → `observe`. | `done`, `observe` |
| `done` | Keeps observing as `observe` does (a later conflict or a new head starts again). | `observe`, `conflict`, `closed` |
| `conflict` | Waits for a new head (the merge commit) → `observe`. | `observe` |
| `asked` | Before a round would exceed `ROUNDS` (10): one `human.question` with a fixed text naming the pull request and the number of rounds; the person answers the session as always. A new head resets the rounds → `observe`. | `observe` |
| `closed` | Rests: the pull request is merged or closed; the platform books the task (ADR-387). | – |

- The driver keeps no SHA in its state (counters are numbers, spec/18 §6): the head a review run covers is the head
  named in the purpose of the driver's own `subagent.request`, the child is the session ID of its result, and the head
  and the checks come from the newest `github.get_pull_request` answer. A device that takes the task over (ADR-087)
  finds the same records and continues.
- Rate: one GitHub read per `POLL` and task while the mode watches, within the device's budget per identity (spec/18
  §6). Nothing is read while the task has no pull request.
- **Order of the reviews and the suite**: the run-1 child posts the Review 1 comment of the head; the repository's own
  rules start the full suite after it (ADR-655, ADR-823). The driver starts nothing else; it reads the checks that
  follow.

### 3. What wakes the model, and what no longer needs it

The wake is the existing platform sentence of the frame ("operation … finished. Read its result with get_operation
and continue as the section of the mode in your rules says."). The section "Working mode: coordinator" maps the
operation of a wake to one bounded piece of work:

| Wake with | The session does |
|---|---|
| `github.list_reviews` (a `rejected` verdict) | reads the review comment and the line comments of the run, fixes every finding, commits, pushes to the same branch, ends its turn |
| `github.get_pull_request` (checks `failure`) | reads the failed jobs (`github.get_job_logs`), fixes them, commits, pushes, ends its turn |
| `github.get_pull_request` (checks `success`) | writes the closing comment the repository asks for; it leaves draft only where the repository has no guard that owns it |
| `github.merge_base` | section 4 |

The fixed review prompt names the repository, the number and the head, tells the child to read `CONTRIBUTING.md` and
`REVIEW.md` at the base revision, to change no files, to post its review as the A38 review comment of run 1 or 2
(`github.comment` with `a38_review`) and to give `review.verdict` for exactly that head.

**Steering turns that no longer need a model**: waiting for and reading checks, verdicts and mergeability; deciding
the next step after every push, verdict, check result and conflict; starting both review runs with their prompts and
stopping their children; restarting a review run that gave no verdict; counting rounds and asking the person at the
limit; and the decision "update, do not replace" (section 4). The model keeps the work: implementing, fixing
findings and red checks, resolving conflicts, the closing comment.

### 4. Conflicts: the existing pull request is updated, never replaced

- `mergeable` false on GitHub is the only conflict signal (a moved base alone is none). The driver requests
  `github.merge_base` for the task's pull request and wakes the session with it: the session resolves the conflicts
  in its workspace, commits with `"merge": true` and pushes to **the same branch** (ADR-084, A2).
- A head in a fork: `github.merge_base` refuses it today (`merge_unsupported`). The session then uses the platform's
  operation for its own fork branch (`github.rebase`, as the rules of the harness describe it); when that is refused
  too, it asks the person with `human.question` and names the refusal. It never opens another pull request for it.
  When `github.merge_base` supports fork heads (open work outside this ADR), the first way covers them.
- **Pre-check `replacement_refused`**: while the mode `coordinator` is on for a task, `github.create_pull_request` of
  that task is refused when the task already has a succeeded `github.create_pull_request` in the same repository
  (case folded) with another `head` or `base`. The same head and base go through (GitHub answers with the existing
  pull request, `existing`). The message names the existing pull request and says that a person may switch the mode
  off for a new one. It is a pre-check of the type's existing chain, so the refusal is registered `rejected` and never
  executed.

### 5. Owner decisions this slice needs

None. The review children run on the subscriptions the task's sessions use today (D6 is not needed: no helper on a
further subscription), and every GitHub step acts with the task's own GitHub identities (D7 is not needed: no worker
login). D6 and D7 become relevant only for the open parts below (pickup for a configured login, helpers on further
subscriptions).

### 6. What of ADR-098 steps 2 and 3 the slice needs

- Needed and present: step 1 (foundation).
- Not needed: `orchestrator`, `merge_lane`, `mac_checks`, `notifications`, `subscription_login`.
- Overlap with `a38` (step 3, "review runs and Ready"): the slice's review runs are a small form of the `a38` review
  runs - children with the role `review` that post `A38-REVIEW:v1` comments and verdicts. When `a38` is built, its
  driver takes this part over and the coordinator gets `needs: ["a38"]` in a new catalogue version; until then the
  local CI report of a private repository and leaving draft stay with the session and the repository's guard as
  today.

## Consequences

- A person switches the mode on for a pull-request task; from then on the driver keeps the sequence and the model
  works only when there is work. A task without the mode is unchanged.
- The task's pull request is never replaced while the mode is on; a person who wants a new one switches the mode
  off.
- The driver is a pure function of records the device holds, so it moves with the decisions of the runner should
  they move to another component (ADR-538).
- Plaintext at the hub: the mode's name and its driver state (step names, counters, times) - as ADR-098 §3 allows.

## Open (left of steps 4 and 5)

- Pickup of issues and mentions for a configured GitHub login (D7) and orders created on the platform without a
  task.
- Preconditions with override and skip by a person (`human.approval`).
- The duplicate check against open pull requests of other tasks.
- The assessment before the round limit (the legacy check lane with `continue`, `change-approach`, `abort`); the
  slice asks the person without it.
- Conflict mandates for pull requests of other sessions (`docs/conflict-mandate.md`).
- Leaving draft where a repository has no guard (`github.ready_for_review`, ADR-098 §8) and settings of the mode
  (intervals, round limit).

## Alternatives considered

- **Let the session keep steering with a stricter brief**: the measured replacements happened under rules that
  already said "update the existing pull request"; a rule the model re-reads every turn is what failed. A pre-check
  cannot be forgotten.
- **Driver performs the merge commit itself**: GitHub reports `mergeable` false only for real conflicts, which need
  the model; a clean update is never needed (a moved base is no reason).
- **Wait for `a38` (step 3) first**: the review runs are the smallest part of it; building them inside the slice now
  and handing them to `a38` later gives the owner the script-driven task without the whole step 3.
