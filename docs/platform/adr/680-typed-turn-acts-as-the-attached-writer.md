# ADR-680: Text typed in the window of a cloud task acts as the one person attached with write access

Status: Proposed (2026-12-05); built in pull request #680 and Accepted with its merge by the owner, which also takes the
recommendations of "Open decisions for the owner" until the owner decides otherwise - the amendment notes in other
ADRs and the specifications describe it as of that merge; amends [ADR-484](484-cloud-task-window.md) (section "Typing
into a session's terminal is allowed", bullets "Removed" and "Kept, and why") and
[ADR-544](544-window-ssh-tmux-attach.md) (section "Security reasoning", "What a connection can do")

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-52](../KONZEPT.md#e-52), [E-56](../KONZEPT.md#e-56), [E-51](../KONZEPT.md#e-51), [E-49](../KONZEPT.md#e-49), [A15](../KONZEPT.md#a-15), [E-46](../KONZEPT.md#e-46), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: The device records every `write` terminal connection on a main session's pane with the person its signed `terminal.attach` request acts for. A turn of text typed into that pane acts for the person who held a `write` terminal on it in the turn's window - as a signed prompt of that person would, with the same GitHub identities, company identities and every other right of the acting user - when that is exactly one person who still writes in the session's workgroup; otherwise for nobody, as before. Each typed turn becomes the audit row `session.typed_turn {triggered_by, writers}`.

Decision for [E-58](../KONZEPT.md#e-58). (Numbered after its pull request, `adr/README.md`.)

## Context

- The owner, 2026-12-05: "ich will dass ein tmux session die ich mit dem script das auf meinem desktop liegt, wenn ich
  die starte dass die die selben rechte hat wie wenn ich local einen normalen claude code starte".
- `DFX Cloud Task.command` runs `agent-platform window new`; since E-56 the window is a real `tmux attach` over SSH to
  the main session's pane (ADR-544). Text typed there is accepted by the guest's UserPromptSubmit hook as a turn under
  a fresh prompt ID that names no prompt (E-52, ADR-484). `agent_runner.credentials.acting.prompt_accepted` found no
  author for that ID and set the session's `turn_actor` to NULL.
- Observed in production on 2026-12-05: in a window session every `github.*` operation (`github.checkout`,
  `github.list_identities`, ...) was refused with `NO_ACTOR` ("cannot be attributed to exactly one person"), and so
  was everything else that needs the acting user (`person.request` names the acting user as the owner of the task it
  captures). The owner works almost only through the window, so the window was unusable for real work.
- What the platform already knows as verified facts: a `terminal.attach` request is signed by the person or the
  person's agent; the device verifies the signature against the verified org log and maps an agent to its user
  (`requests.service.Flow.user`, ADR-082); the hub pairs the tunnel only for that same identity and names the access,
  `write` only for a person with `task:write` (ADR-544 decision 3), and checks it again every minute; the VM's `sshd`
  accepts only the key the person's tool made for that one connection; a reader's tmux client takes no keys
  (`attach-session -r`). The guest writes into the pane only the prompts the runner registered (their turns name
  their prompt and their signed author). The tmux server is root's, its socket `/run/agent-guest/tmux.sock` is 0600,
  and the session's sandbox runs as another user and cannot reach it (ADR-016, ADR-064).

## Decision

1. **The possible authors are recorded.** Around the `sshd` of each connection, the device stores a `write` connection
   in `runner.terminal_writer` (request, session, the person the request acts for, the daemon run, start) in its own
   transaction **before** the `sshd` starts, and its end after the `sshd` ended (`agent_runner.terminal.writers.held`,
   called by `terminal.requests._join`). A `read` connection is not recorded: it cannot type. A `write` connection that
   cannot be recorded (the device's database away) starts read-only (`runner.terminal writer_unrecorded`), so there is
   never an unrecorded writer. An end that cannot be stored is logged (`writer_unclosed`) and the connection then
   counts as lasting. An open row of an earlier daemon run counts as ended when the current run began: the connection
   cannot have outlived the daemon that relayed it. A row is pruned a day after its end only once no window of a
   typed turn can reach it any more (its session ended or is gone, or the session's window began after the row
   ended), so a turn that runs for days keeps the rows of everybody who may have queued text in it. No content is
   stored.
2. **The window of a typed turn.** A typed turn is what the journal reports as `typed_prompt`
   (`sessions.journal.turn_reason`): a `prompt_accepted` of a main session whose prompt ID is a UUID that names no
   delivery of this session and no prompt the platform wrote for it (`acting.typed_writers`); when the ID is no UUID
   or names a prompt of another session (a forged or misrouted acceptance) the turn is audited but acts for nobody
   and moves no window. Its
   window runs from ten minutes before the session's previous acceptance of a person's prompt or typed text until now.
   That acceptance time (`runner.session.accepted_at`) is the earlier of the guest's time of its journal record (`at`)
   and the device's time when it took it, so a journal that reached the runner late never shortens the window; an
   acceptance of a prompt the platform wrote (a continuation, a branch keeper notice, a mode's wake) does not move
   it, because text a person queued in Claude Code during a turn may be submitted after such a prompt; neither does a
   typed turn that names nobody while its window had writers (a writer's queued text may still follow) nor one whose
   prompt ID is foreign. The ten
   minutes cover text typed while the previous acceptance was on its way through the guest's hook. The persons who
   count are those whose `write` connection lasted into that window.
3. **Exactly one person, who was there and still writes there.** The typed turn acts for a person only when the
   guest marked its acceptance `keyed` - before it takes text as typed, the guest asks its root tmux server whether a
   client of the pane that is not read-only sent keys in the last ten seconds (`agent_guest.attach.keyed`, tmux's
   `client_activity`); a process of the session that calls the UserPromptSubmit hook itself (with the session's
   token) is never keyed - and when exactly one person held a `write` terminal in the window, that person's terminal
   had attached by the guest's time of the
   acceptance (ten seconds for the clocks) and was open when the runner took the acceptance - a row of this daemon
   run without an end while this daemon relays a terminal of the session (`terminal.attached`), so a row whose end
   could not be stored or of an earlier run never counts as there - or ended at most two minutes before (the way of
   the record through the journal; nobody presses Enter on a pane without a terminal on it, and a terminal that
   attached later cannot have typed it - it still counts in the window, so it can only make the turn nobody's), and
   the verified log of the session's organization still gives that person
   `wg:write` on the session's workgroup (or the person is a support person while the workgroup is released to
   support with `write`, ADR-096) - `acting.still_acting`, the check of every person remembered from earlier.
   Otherwise - nobody, two or more persons, a person whose terminal had ended, a person who no longer writes there -
   it acts for nobody, as before. It also acts for nobody while a prompt the guest typed into the pane is not
   accepted (a delivery `typed`, one `failed` in the window, a prompt the platform wrote handed over - the latest
   hand-over, `platform_prompt.handed_at` - in the window): the guest
   refuses such text as typed text only for `WITHDRAWN_SECONDS` (600 s, ADR-484), and Claude Code may submit it
   later under a fresh prompt ID - it is somebody else's text, never the attached writer's. The rule of the open turn (ADR-070) applies unchanged: text of another author in a
   running turn makes it nobody's.
4. **The same rights as a signed prompt.** The person becomes the session's `turn_actor`, which every operation of the
   turn is stamped with (`acting.stamp`). So the turn has exactly what a signed prompt of that person would give it:
   the person's own GitHub identities and the company identities the person's membership allows (ADR-078), the
   person's subscriptions and everything else gated on the acting user, and the same checks of rights at the hub
   (`triggered_by` of the operation registration). Continuations of that turn keep the person (HOT-28), subagents
   started in it inherit the person (ADR-088), and a later remembered use checks the person again (`still_acting`) -
   all unchanged, because they read the same `turn_actor`.
5. **Audit.** Each typed turn writes the outbox audit row `session.typed_turn {triggered_by, writers}` (target the
   session; `acting.typed_turn`, written by the observer `credentials.session_state` in the journal transaction):
   `triggered_by` is the person the turn acts for after points 3 and 4 (null: nobody), `writers` the number of persons
   who held a `write` terminal in its window. The typed text is never in it. Together with `terminal.connect
   {session_id, access}` of the hub (who attached, with which access), the audit names who typed and on whose behalf
   the turn acted, as the audit of a signed prompt names its author.
6. **Who may attach writing is unchanged.** `write` stays the access of a person with `task:write` (ADR-544 decision
   3); a person who may only read gets a read-only attach, a person who may not read is refused. Several people may
   still attach writing to the same pane; while two of them hold `write` in the window, a typed turn acts for nobody.
7. **Child sessions are not concerned.** A subagent's pane is never attached (`terminal.readable`: main sessions only),
   and a child's turns keep taking the person of their instruction (`instruction_accepted`).

## Security reasoning

- **The attribution is a verified fact, never a default.** The person comes from the signature the device verified
  on the person's own `terminal.attach` request and the hub's pairing for that same identity, never from the task's
  owner. A typed turn without such a fact (no `write` terminal recorded: a test hook, the E2E `typeIntoPane`, a
  forged acceptance) acts for nobody.
- **Only a `write` terminal can type.** The pane is reachable only through the root tmux server: the guest types only
  registered prompts (their turns are not typed turns; a prompt it typed that Claude Code submits only later, after
  the guest's 600 s of refusing its text, makes the typed turn nobody's by decision 3), a reader's client is read-only in tmux, the person's client
  has no command prompt, menu or `run-shell` (ADR-544 `KEY_TABLES`), the session's sandbox has no access to the
  tmux socket, and no process can inject keys into a terminal (`TIOCSTI`): the image's kernel refuses it, and the
  image pins it (`dev.tty.legacy_tiocsti = 0` in `/etc/sysctl.d/60-agent-guest.conf`, checked by the golden build) -
  otherwise a line the sandboxed agent injected into its own pane would act as the attached person.
- **The hook is not the pane** (found by Review 1 of #680): a process in the session's sandbox holds the session's
  token and can call the guest's UserPromptSubmit hook itself, without any key in the pane. The guest therefore marks
  typed text `keyed` only when its root tmux server - out of reach of the sandbox - reports a write client of that
  pane that sent keys in the last ten seconds, and the runner names nobody without the mark. What stays: a process
  that calls the hook within those ten seconds of a key of the attached writer would start a turn of that writer.
  It can neither see the person's keys nor reach tmux, so it can only guess; and the session's own code already acts
  for that person in every turn the person starts, so it gains no person it did not have. So the recorded `write` holders of the window are a superset of the possible authors of the text.
- **Not pinned to exactly one person: nobody.** Two people with `write` in the window, or a second person's text in a
  running turn, give no actor - the existing rule of [A15](../KONZEPT.md#a-15) and ADR-070, which never lets one
  person's connection act for another.
- **Fail closed everywhere.** An unrecorded writer cannot exist (point 1). An end that is not stored makes the
  connection count longer, never shorter. A restart of the daemon ends every tunnel it relayed; its open rows count as
  ended at the restart, an upper bound of their real end. Without the verified log at hand (`context` missing) the
  typed turn acts for nobody.
- **Rights are checked again when the person is taken.** The hub gave `write` only for `task:write` and closes the
  tunnel within a minute of a lost right; the device checks `wg:write` again in its own verified log when it takes the
  person for the turn (point 3).
- **A compromised guest gains no person it did not have.** A guest is untrusted towards the host (00-overview.md
  section 3 B4). A guest that forges a `prompt_accepted` could already make the operations of a person's signed turn
  run while that turn is open; with this decision it could also start a turn for a person while that person alone
  holds a `write` terminal on that same pane - a person who is typing into that session at that time. The end of the
  presence check of decision 3 uses the device's own time, never the guest's, so a forged acceptance can never act
  for a person whose terminal is not on that pane at that time (or left it less than two minutes before); its start
  uses the guest's time capped at the device's, so a forged time can at most let a person count who is on the pane
  now. The guest's `at`
  can only move the start of the window: it is capped at the device's time, so it can widen the window (more people
  count, never fewer than by the device's time) but cannot shorten it.
- **Journal lag and queued text** (found by Review 1 of #680): the window starts by the guest's time of the previous
  acceptance, not by when the runner took it, and prompts of the platform do not move it, so a person who typed text
  that reached the runner late, or text Claude Code submitted after a continuation, is still counted - such a turn
  is nobody's, never another attached person's.
- **Nothing of the terminal is stored** ([E-46](../KONZEPT.md#e-46)): only who, which session and when; the audit row
  carries no text.

## What this changes in earlier decisions

- **[E-52](../KONZEPT.md#e-52) / ADR-484**, section "Typing into a session's terminal is allowed": "a typed turn ...
  acts for nobody" now holds only when no single person can be named; a typed turn of the one person attached writing
  acts for that person. The rest of the section (the guest's hook, the block while the guest delivers, the withdrawn
  text) is unchanged.
- **[E-56](../KONZEPT.md#e-56) / ADR-544**, "Security reasoning", "What a connection can do": "a typed turn acts for
  nobody (E-52: no personal credential)" is replaced by decision 3 above; the rest is unchanged.
- **ADR-070** (personal connections follow the instruction): a typed turn is a further source of the acting user, next
  to the signed prompt, the instruction of a child and the continuation; its rule of the open turn is unchanged.
- **05-runner.md** sections 5.4 and 11.3b and **03-api.md** section 6.1 say so.

## A task from a session (the second point of the order)

From a window session the owner asked "kannst du für die umsetzung einfach einen task anlegen?", and the session
answered that it cannot. That was right: a session has no operation that creates a task in its workgroup for its
acting user. `person.request` (ADR-351) captures a task, but only for **another** person (the hub refuses the
session's own person), and only the hosted orchestrator captures tasks for its user.

Proposal (recommended; built in a follow-up pull request, so that this security change stays small and reviewable):

- A new operation `task.create {title, text, start?}` (class `ask`, main session only), built on the capture path of
  `person.request`: the runner writes a new task ID and the task's `task.meta` `{title, description}` sealed and signed
  by the device into the registration; the hub captures the task in the session's workgroup with the **acting user**
  as its owner (no assignee), `task.request_operation_id` = the operation, audit `task.create {origin: device,
  captured: true}` on behalf of that person; the result is `{task_id}`.
- The same acting-user rule as every personal action: without an acting user (`NO_ACTOR`) it is refused, so it works
  from a typed turn exactly when this ADR names the person, and from a signed prompt always.
- The new task starts as `todo` without a session: a device cannot author a person's prompt (prompts are signed
  events of users and their agents, ADR-082), so the person starts it with one prompt or a click; `start: true` is an
  open decision (below).

## Open decisions for the owner

1. **Write access for whom.** Kept: everybody with `task:write` attaches writing, and while two writers are attached a
   typed turn acts for nobody. Alternative: only the task's owner attaches writing, everybody else read-only.
   Recommendation: keep it - a typed turn acts for the person who typed it with that person's own rights, so another
   writer gains nothing of the owner's; the owner can see in the audit (`writers`) why a turn had no person.
2. **The ten minutes** of decision 2 and **the two minutes** of decision 3. Recommendation: keep them; a shorter window
   risks not counting a person who typed earlier, a longer one only makes more turns nobody's while people take turns
   at the keyboard; two minutes cover the way of an acceptance through the journal, and a longer lag makes the turn
   nobody's, never someone else's.
3. **The typed text in the text log.** Today the text log shows the model's answer of a typed turn but not the typed
   text itself (it is no signed `prompt` event; E-52). The audit row names the person. Recommendation: in a follow-up,
   the guest journals the user entry of a typed turn as a device-authored session event of the text log with the
   person `session.typed_turn` names, so the window's and the web's log show "<name> (typed): <text>" like a prompt;
   E-46 allows text.
4. **A task from a session** (section above): build `task.create`; and whether `start: true` may start the new task
   with a first prompt the person confirms (a person's signature is needed for that prompt). Recommendation: build it
   without `start` first.

## Acceptance

| Point | How | Test |
|---|---|---|
| a `write` connection is recorded before its `sshd` and ended after it; a reader is not recorded; an unrecorded writer starts read-only | `writers.held`, `terminal.requests._join` | `tests/platform/runner/terminal/test_writers.py`, `tests/platform/runner/terminal/test_requests.py` |
| a typed turn of the one attached writer acts for that person; two writers: nobody; no writer (unknown attacher): nobody; a writer whose terminal had ended: nobody; a writer who no longer writes there: nobody; the window; a journal that lagged behind; a prompt of the platform does not move the window; a long turn keeps the rows it needs; a prompt ID of another session or no UUID: nobody, no window moved; a terminal that attached after the acceptance: nobody; a prompt the guest typed and nobody accepted (also one the platform handed over again): nobody; a typed turn of two writers moves no window; an earlier daemon run | `acting.prompt_accepted`, `acting.typed_writers` | `tests/platform/runner/credentials/test_typed_turn.py` |
| a `github.*` operation in a typed turn of the attached writer runs with that person's token through the real journal and operation pipeline (the path of E2E-35 and ATK-38: text typed into the pane, accepted under a fresh prompt ID); with two writers it is refused `NO_ACTOR` | journal, observer, stamp, pipeline, GitHub double | `tests/platform/runner/github/test_acting_user.py` |
| typed text is `keyed` only when a write client of the pane sent keys just before; without it nobody; a stale open row without a relayed terminal is never there; queued texts of a person who left never become another person's | `agent_guest.attach.keyed`, `PromptRegistry.decide`, `prompt.check`, `acting.prompt_accepted` | `tests/platform/guest/test_attach.py`, `tests/platform/guest/hooks/test_prompts.py`, `tests/platform/runner/credentials/test_typed_turn.py` |
| no process injects keys into a terminal | `dev.tty.legacy_tiocsti = 0` in the image, checked by `install.sh` | `tests/platform/images/test_files.py`, `tests/platform/images/test_provisioning.py` |
| the audit row, its contract and the hub's model | `session.typed_turn` | `tests/platform/contracts/test_enums.py`, `test_ctr03.py`, `tests/platform/hub/outbox/test_typed_turn.py` |
| E2E-35 and ATK-38: text typed by the test hook (no terminal attached) stays a turn of nobody | unchanged runs, texts updated | `e2e/platform/specs/e2e-35-prompt-origin.spec.ts`, `tests/platform/atk/test_atk_38_prompts.py` |

## Rollout

Runner (migration `0070_terminal_writers`, the record of writers, the decision, the audit row) and hub (the audit
action) can go out in either order: an older hub refuses only the new audit row (`outbox.rejected`), an older runner
keeps typed turns without a person. The guest change (`keyed`, guest contract change `ADR-680`) and the pinned
`dev.tty.legacy_tiocsti = 0` come with the next golden: until a session runs on it, its guest never marks typed text
`keyed`, so its typed turns stay nobody's - the window works for real work once the next golden is out. No agent tool
change.

## Alternatives considered

- **The task owner by default**: forbidden by the order and by A15 - a person who did not type would act.
- **The tmux client that typed** (tmux knows which client sent keys): needs a guest change, a mapping of tmux clients
  to connections inside the VM (an untrusted place) and a new journal field, for no gain over the record of writers;
  two people at the same pane are still nobody's.
- **The window signs each typed line**: the window passes raw keys of a full-screen program (editing, history, queued
  input) and cannot tell which bytes became the submitted text; a signature over guessed text proves nothing.
- **Only the writers attached at the acceptance**: would name a person who attached after another person typed or
  queued the text and left; the window of decision 2 counts both, so such a turn is nobody's. Presence at the
  acceptance is required in addition (decision 3), never instead.
- **Only the window, without presence** (the first head of #680): named a person who had left long before, when
  nobody else came - for a forged acceptance or text no person submitted (Review 1 of #680).
- **`prompts.queue.last_accepted` as the anchor of the window** (when the guest last accepted a person's prompt):
  it is the device's time of the delivery row, so a journal that lagged behind shortens the window, and it knows no
  typed text; the window needs the guest's time and typed turns, so `session.accepted_at` keeps that different job.

## Deviation from DESIGN.md

None.
