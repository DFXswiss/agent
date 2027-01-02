# ADR-064: Hooks fail closed, sessions cannot offer sockets, guest errors reach the task

Status: Accepted (2026-11-24)
Changed 2026-12-02 by [E-52](../KONZEPT.md#e-52): a prompt typed into the pane is no forgery any more: the UserPromptSubmit hook accepts it as a turn without author (no acting person, no personal credential).
Failing closed stays: with the hooks down nothing is accepted.
The text below is the decision as it was.
Changed 2026-12-11 by section 1a: in the compaction window of the `PreCompact` hook the gateway forwards a request outside a confirmed turn with `tool_choice` `none` instead of refusing it and passes its answer on only without a tool call; the hub ends a session whose conversation stays too long `context_overflow` from the facts the device reports and starts it again with a new conversation.
Changed 2027-01-02 by section 1b: the second agent program has a window of its own for a shortening a person types in its terminal.

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [§6](../KONZEPT.md#k-6), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: Hooks fail closed: the gateway forwards agent-loop requests only during a confirmed turn (outside the compaction window of section 1a, where such a request goes out with `tool_choice` `none` and only its checked answer is forwarded), a failed decision hook ends the session (`hook_unavailable`); sessions cannot bind, listen or autobind sockets; guest errors become `session.error` events

## Context
- Hooks block forbidden actions before they run, and the sandbox enforces the bans a second time
  ([KONZEPT §10 point 5](../KONZEPT.md#k-10-b5)); the harness states the bans
  ([§10 point 2](../KONZEPT.md#k-10-b2)).
  Sessions of a VM are isolated from each other
  ([§3](../KONZEPT.md#k-3)).
  Errors belong to what is synchronised ([§6 point 2](../KONZEPT.md#k-6-b2)).
  Rule
  [E-19](../KONZEPT.md#e-19): close the class of error, not the case.
- The concept review (AUD-03) found:
  - **L12** – hooks fail open (ADR-008, 05-runner.md §5.5).
    Claude Code treats a failing HTTP hook (timeout,
    connection refused, 5xx) as a non-blocking error and goes on.
    The only protection against a prompt the platform
    never registered (a forged prompt typed into the pane) is the `UserPromptSubmit` hook: with the hooks down,
    ATK-38 in mode `fault` showed forged prompts taken.
    The session kept running, nothing said why.
  - **L17** – the sessions of a VM share one network namespace; Landlock ABI 4 of the golden's kernel (6.8) cannot
    scope abstract unix sockets (that needs ABI 6, kernel 6.12).
    A session could bind `\0name` and another could
    connect to it.
    Exploiting it needs code execution in both sessions, which hooks and sandbox prevent, but the
    isolation itself had a hole.
  - **L11** – `guest.error` (hook handler failures, gateway route errors, expired MCP calls, credential gaps) stayed
    in the guest journal and a log line of the runner; neither the task history nor the owner saw it.
- Constraints: the owner wants sessions to be fully productive ([E-08](../KONZEPT.md#e-08),
  [E-11](../KONZEPT.md#e-11)): a safeguard must not end healthy sessions.
  Two parallel packages change the guest and
  the golden; the golden is to be rebuilt once.

## Decision

### 1. No turn without the hook's confirmation (gateway turn gate)
- A turn is **confirmed** when the `UserPromptSubmit` hook accepted a registered prompt (`prompt.check`: the session
  becomes `working`); it ends with the `Stop`/`StopFailure` hook or an interrupt (`idle`).
- Every model request of a session goes through the guest's gateway (nftables let only the gateway out, 05 §4.3).
  The
  gateway forwards a `POST /v1/messages` that **can make the agent act** - its body has a non-empty `tools`, a
  `tool_choice` or an `mcp_servers` - only while the session's turn is confirmed (api.sock op `turn.check` of the
  control process; a failing op refuses as well) - or, in the compaction window of section 1a, with `tool_choice`
  `none`, passing on only its checked answer.
  `count_tokens` and requests without tools (title generation and
  similar side requests of Claude Code) pass as before.
- An unconfirmed request outside that window is answered `403 permission_error` and journaled as `guest.error turn_unconfirmed` (it reaches
  the task history, §5).
  The refusal alone does not end the session: an interrupt that Claude Code absorbed, or a
  background request after `Stop`, is refused without harming a healthy session.
  Without tools the model cannot act,
  so a prompt the hook did not confirm - forged, or taken while the hook was down - never makes the agent act.
- Input into the pane is possible only through the platform's delivery (root tmux server, ADR-016), which types a
  prompt only into an `idle` session; typing into a running turn needs root in the VM (outside the threat model of a
  session).

### 1a. Compaction outside a confirmed turn (added 2026-12-11)
- Claude Code compacts a conversation that no longer fits the model's context window by itself: automatically when a
  prompt arrives - before that prompt's `UserPromptSubmit` hook - and after the provider refused a request as too long
  ("prompt is too long", also after the `StopFailure` of that turn).
  Both happen outside a confirmed turn, and its
  summary request carries the conversation's tools.
  Section 1 refused it (`403`, "automatic compaction failed: Please
  run /login"), compaction never succeeded, every later turn met the same too-long conversation, and every new session
  of the task restored it again (2026-12-10: the session's every turn ended with that text until a person stepped in).
- Claude Code sends the `PreCompact` hook before it compacts (for `auto` and for a manual `/compact` the platform
  sends) and waits for its answer, and `PostCompact` after a finished compaction.
  The hook addon `compaction` opens the
  session's **compaction window** at `PreCompact` and closes it at `PostCompact` (api.sock op `turn.compaction`); an
  accepted prompt and the end of a turn close it as well.
  `turn.check` answers `{confirmed, compaction}`.
- In the window, a request outside a confirmed turn that could make the agent act is forwarded with `tool_choice`
  `none` instead of refused; one with `mcp_servers` (provider-side tools; Claude Code's summary request has none) is
  still refused.
  For an OpenRouter upstream the gateway also sets `provider.require_parameters` itself (a session's own
  `provider` field stays refused): OpenRouter otherwise may route to a provider that drops `tool_choice` silently.
  Section 1's reason holds unchanged, and it does not rest on the upstream alone: the gateway reads the answer of a
  window request to its end before anything of it reaches Claude Code.
  It refuses (`502` and `turn_unconfirmed`, fail
  closed) a compressed answer (any `Content-Encoding` but `identity`: the gateway would check other bytes than the
  client reads), an answer with a content block that calls a tool (`tool_use`, `server_tool_use`, `mcp_tool_use`, in a
  `content_block_start` or already in `message_start`; every event is parsed, no byte filter, the event stream split
  as the client's SDK splits it: a line ends at `\r\n`, `\r` or `\n`, one leading U+FEFF of a line is dropped, an
  empty line ends an event) and an answer with a part it could not read (an event or a JSON answer that does not
  parse, an event whose JSON is no object with a `type`, an event without its empty line or any other byte left at the
  end of the stream, an event above 1 MiB or an answer above 16 MiB), and an answer that did not arrive whole (a read
  error such as a reset or a cut chunked body, the read timeout, or a body shorter than its `Content-Length`): `502
  api_error` and `guest.error turn_unconfirmed` in each case.
  An event stream without any event is passed on empty: nothing in it can make the agent act, and the client then asks
  again without streaming, which it does not do after a refusal.
  An answer that is neither JSON nor holds an event, such as an error page, is refused when the request asked for JSON; when it asked for a stream, it counts as one without any event and nothing of its text is passed on.
  A text whose last line has no end and holds more than white space, or an answer of only the first one or two bytes of a byte order mark, is refused for a stream too, because it may be cut off.
  **Canonical re-serialization:** the upstream's
  bytes of a window answer never reach the client.
  The client gets only the gateway's own serialization of exactly
  the events it parsed and checked - per event `event: <type>` and one `data:` line of its compact ASCII JSON, ended
  by an empty line, LF only, no byte-order mark, no comment - or, for an answer that is no stream, the parsed JSON
  object dumped again, without the upstream's `Content-Encoding`, `Content-Length` and `Transfer-Encoding`.
  So no
  framing or encoding difference between the gateway's parser and the client's can show the client anything the check
  did not see, and a prompt the platform did not confirm still never makes the agent act - also when an upstream ignores `tool_choice` -
  and opening the window by a forged `PreCompact` hook (only the session's own agent holds its token) gains nothing
  more than text.
  The limit: such an answer reaches Claude Code only once it is complete (no streaming in the window),
  and the check knows the tool-call block types of the Messages API named above.
  Outside the window an unconfirmed
  request is refused exactly as before (`turn_unconfirmed`).
  The window lives in the control process only: after its
  restart a compaction outside a turn is refused as before.
- The device decides nothing about a conversation that stays too long ([KONZEPT E-71](../KONZEPT.md#e-71)).
  The
  gateway journals the fact
  `guest.error context_overflow` for a provider answer that says the prompt exceeds the context window (section 5;
  the wordings of the Anthropic API and the subscriptions, "prompt is too long", "exceed context limit", and of
  OpenRouter, "maximum context length is"); the hooks journal `PreCompact`, `PostCompact` and the turn's
  `StopFailure` (or `Stop`); the `usage` of the session's first accepted request of the agent's own loop (it carries
  tools, outside the compaction window) after each overflow and after the start of the guest's API process carries
  `context_answered` - the conversation fit again (a request the client retried smaller, a too-long side request).
  The runner carries these facts as the audit `session.context_fact {fact, at}` (`overflow`, `compaction_started`,
  `compaction_finished`, `turn_failed`, `turn_finished`, `answered`; `at` the time of the guest's record);
  the hub stores each fact's guest time on the session row - so the facts keep the guest's order, also when one push
  carries several, and a late report of an older time never replaces a newer one - and its own receive time of the
  newest report.
  Since 2027-01-02 a new conversation a person begins in the terminal of either agent program is a fact too (`conversation_renewed`): the guest repeats the session's state with the new conversation's ID and marks the record (`conversation_renewed`).
  The mark alone decides, so the fact is reported also when the runner has paused the session, or begun to resume it, before it read that record.
  The record changes only the conversation's ID, never the session's state.
  A start, a resume, a restore, a reload and a thread that replaces one without a turn carry no mark.
  The hub stores it like a finished compaction, so the former conversation's overflow ends nothing, also when no turn follows.
- Since 2027-01-02 the hub's rule below holds for a `suspended` session too, of either agent program.
  A session may be paused 300 s after its turn while others wait for room (`agent_hub.device.decisions.PRESSURE_IDLE_SECONDS`), before the 600 s below have passed, and would otherwise never be ended.
  A session paused for a reason (credit, budget, model quota, model switch) stays apart, because its device continues it.
  A suspended session is ended only with the proof that the hub knows of every new conversation begun before this suspension.
  The report of the suspension is no such proof: the runner commits its pause once the guest has answered it, and reads what the guest wrote until then only afterwards, so the two may reach the hub in separate pushes.
  The proof has three parts, which the hub reads from the session's audit rows; their order is the order of the device's outbox.
  First, the runner sends `renewal_watched` with each overflow of a guest that sets the mark (guest change `CONVERSATION-RENEWED`) and with the same `at`, and the hub looks for the one of the newest overflow.
  Second, no `resuming` followed that overflow: a resume may go to another VM, and what the former one still held is never read.
  Third, `suspension_read` came after the newest `suspended`: the runner sends it when it reads the guest's own `suspended` record, the last one the guest writes of a session it suspends, so the facts before it are in the outbox already.
  The runner sends neither fact for a record it reads while the session is `resuming`, because that record may be of an earlier suspension.
  Where a part is missing the session is left alone: a journal that is still unread or was lost with its VM, a VM or device that stopped before the guest suspended the session, a fact of an earlier suspension.
  The same holds for an older guest, which sets no mark, for an older runner, which sends none of the facts, and for an older hub, which stores none, also once the three are newer.
  A session left alone this way is not stuck: its next turn on the conversation that is too long brings a new overflow.
  The proof does not cover a hub or runner that goes back to an older version and forward again between the overflow and the suspension.
- The hub decides (`agent_hub.sessions.overflow`, job every 30 s): a session that is `idle` (or rests `suspended`), had an overflow and whose
  newest turn end is a failure (that failed turn may be older than the newest overflow: when the provider refuses the
  client's summary request as too long as well, the gateway reports a newer overflow, and no `PostCompact` and no new
  turn end follow; a failed turn end more than 600 s after the newest overflow failed for another reason), no
  compaction, no turn without a failure and no accepted request of the agent's own loop (`answered`) after its newest
  overflow (the client got past it, so a later unrelated failure of that turn, or a rate limit days later, ends
  nothing), and from which no fact
  reached the hub for 600 s by the hub's clock, is ended `failed` with the reason `context_overflow` (actor the hub, its
  device told to reconcile).
  The grace lets the client compact after the failed turn, which it does: a compaction that
  finishes in time leaves the session alone.
  `context_overflow` is a cause of the automatic attempt (ADR-371), which
  repeats the failed turn's instruction, and no main session is offered a checkpoint of such a session: the device
  state names `context_refused {object_id, reason: "context_overflow"}`, and every main session's entry of the task
  names the task's sessions that failed so in `overflowed_sessions`, whatever it offers or refuses (also with neither
  `context` nor `context_refused`, when the hub holds no checkpoint of them or offers an older one of another session).
  The runner restores none of their checkpoints, cached ones included, and waits for no final checkpoint of them; when
  nothing else is left it starts a new conversation (emergency path `context_overflow`: the task's messages and branch, ADR-072 section 7) instead of the too-long one.
  That new conversation starts with an empty workspace: what the old session did not commit or push is not carried
  over (the guest restores a workspace only together with its conversation).

### 1b. The second agent program's window (added 2027-01-02)
- The gateway route of the second agent program (`relay_gateway`) holds the gate of section 1: outside a confirmed turn a request that offers tools or names a `tool_choice` other than `none` is refused (`403`, `turn_unconfirmed`).
  The program's request for a summary offers no tools but names `tool_choice` `auto`.
  So a shortening a person typed in its terminal between two turns was refused, and a conversation that was too long could not be shortened.
- That program sends no hooks, and the guest starts such a shortening itself (`SessionManager._typed`, `CodexStdioSession.compact`).
  The window is therefore no state that something opens: `turn.check` answers `compaction` while exactly this exchange runs in the session's worker (`SessionManager.shortening`).
- It ends with the exchange: at its end, its failure, the end of the program, a suspend, a stop and a reload.
  The first interrupt closes it, also one the program refuses, and so do 600 s (`COMPACTION_SECONDS`).
  A restarted control process knows no exchange and so no window.
- Nothing the program or a prompt sends opens it.
  The op `turn.compaction` opens a window only for a session of the first program (`state_conflict` for any other), so a hook forged with the session token opens none.
  A shortening the program makes by itself happens inside a confirmed turn and needs none.
- In the window only the request for a summary passes: no tools, no stored `prompt` and `tool_choice` `auto`.
  Every other acting request stays refused.
  It goes out unchanged, because `tool_choice` `none` without tools is a form the pinned program never sends.
- The gateway reads a request body strictly, in and outside the window and in both forms of the route: one that repeats a field at any depth is refused like an unreadable one (`400`, `request_invalid`) before anything is forwarded.
  The answer in the window is read the same way.
- Its answer is checked like one of section 1a: read whole, refused (`502`, `turn_unconfirmed`) when it is compressed, too large, cut off or not readable, and else passed on only as the gateway's own serialization.
  Only the output items `message` and `reasoning` pass; any other item, also one not known here, counts as a tool call.
- Each shortening is journaled as `PreCompact` and, once finished, `PostCompact`: the typed one by the guest, one inside a turn from the program's item `contextCompaction` (`item/started`, `item/completed`).
  The source is the schema the pinned 0.166.0 writes with `app-server generate-json-schema`.
  One that failed or was interrupted has no `PostCompact`, so the hub does not take the conversation for one that fits again.

### 2. A failing hook path ends the session visibly
- The decision hooks are `UserPromptSubmit`, `PreToolUse`, `Stop` and `StopFailure`.
  When the API process sees one of
  them fail - the fault switch, a control call that failed, an unexpected exception, or an answer that took longer
  than Claude Code waits (`HOOK_TIMEOUT_SECONDS`: Claude Code went on without it) - it reports
  `session.hook_failed {session_id, event}` to the control process, which ends the session:
  `session.state failed {reason: "hook_unavailable"}`, unit stopped, pane closed.
  The runner records it like every
  guest failure (`session.status failed`, audit `session.failed`); the web shows the reason.
  `PreToolUse` and
  `UserPromptSubmit` keep their closed answers.
- **Amended by HOT-51 stage 2 (ADR-371, 2026-12-02): a late decision gets the closed answer in time.**
  In the
  incidents of 2026-12-01 and 2026-12-02 the control process answered late (IO pressure, several large file
  transfers at once) and the late answer ended the sessions of the VM.
  Now a decision hook is decided in a worker and
  answered within
  `DECISION_SECONDS` (8 s): the decision, else the closed answer (`PreToolUse` `deny`, `UserPromptSubmit` `block`,
  `{}` for a turn's end) - a late or failed decision is answered closed, and the tool does not run; the router sends
  that closed answer too (`Route.on_timeout`) when the API
  process itself stalls past the server's 10 s, when every handler slot is busy, or when the handler fails
  unexpectedly; a request whose own thread overran 8.5 s (1.5 s before the router's time) answers closed as well and
  treats a decision taken meanwhile as late.
  A worker that cannot be started answers closed and frees its slot.
  The
  decision ops carry `answer_by`: a decision the control process takes after it is the closed one (the prompt stays unused and is delivered again, no `human.question` is asked, the
  deny Claude Code got is journaled), and once the closed answer left no decision is asked for at all.
  The control
  calls of a turn's end are tried again (1, 2, 4 s; its answer is `{}` anyway).
  The decision workers are bounded like
  the server's handlers; when all are busy, a tool call or prompt is answered closed at once.
  Ending the session is
  kept for what Claude Code may have acted on, or a state that contradicts what it got: the fault switch; a failing
  decision of `UserPromptSubmit`; a failing decision or addon of `Stop`/`StopFailure` after its attempts; a prompt
  accepted after Claude Code saw it blocked (rare now: only when the acceptance raced the deadline); an answer that
  still left after `HOOK_TIMEOUT_SECONDS` (reported as soon as the session is known).
  A `PreToolUse` that failed or
  came late got its `deny` - the tool never ran - and the session goes on; a late turn's end still runs its addon and
  ends the turn.
  Each case is counted (`guest.error hook_handler_failed`).
  An end is visible and booked, and the hub
  starts the session again (ADR-371 §1).
  The report of a prompt accepted too late is tried again (1, 2, 4, 8, 16 s; it
  is idempotent), since the session would otherwise stay `working` without a turn; the control process checks
  `answer_by` once more right before it writes an acceptance, and the deadlines count from the request's arrival.
  A prompt check sent only after Claude Code got its `block` is the refusal (`prompt` null): it accepts nothing, so its
  failure is only counted and the session goes on.
  The control calls of a turn's end are repeated with waits of 1, 2, 4, 8 and 16 s (about half a minute, plus the
  calls' own time: up to about two minutes when every call runs into the client's 15 s): the session lookup and
  `session.turn_ended`
  (idempotent) also after a call that was sent but not answered in time, the record `session.hook` only when it never
  reached the control process (`apisock.SENT`); a record that still fails is only counted, the turn is still ended.
  So a control process busy for a while - several large file transfers at once (checkout import, export for a work
  VM, restore) - no longer ends the sessions of its VM at a turn's end.
  Known limits (counted, follow-ups of HOT-51 stage 2): a session notice or ping batch an addon took from the control
  process just before the deadline is lost with the late answer; `session.turn_ended` names no turn, so a late or
  repeated `session.turn_ended` could mark a newer turn `idle`; a turn's end whose session could not even be named
  after its retries, or whose `session.hook_failed` after its attempts also gets no answer, is lost (the session stays
  `working`; the runner's checks of a working session take over); a Stop worker that keeps retrying holds its worker
  slot meanwhile, so other decision hooks of the VM get the closed answer sooner; a request that took its decision
  before 8.5 s and then stalled 1.5 s more, until the router's own 10 s, sends the router's closed answer while the
  decision is recorded.
- **Amended 2026-12-04 (a short outage of the control process ends no session).**
  On 2026-12-04 a session VM short
  of memory took the control path away for seconds, and sessions ended `hook_unavailable` and their tools answered
  "The platform is not reachable right now".
  Now a call over `api.sock` that finds the control process away (its
  socket missing or refusing, or a new connection broken before the request left) waits for it, every 0.25 s, at most
  10 s and never longer than its own limit (`apisock.RECONNECT_SECONDS`); such a failure is marked `apisock.NOT_SENT`.
  A `prompt.check` marked `NOT_SENT` (the control process stayed away longer than the wait) accepted nothing: Claude
  Code has its `block` and the session goes on, like the refusal above; a check that was sent, or one the control
  process answered `unavailable` itself (possibly after the acceptance was committed), still ends the session.
  The
  retries of a turn's end wait no further after an attempt that found the control process away (`NOT_SENT`) once
  their attempts and waits used `hooks.TURN_RETRY_BUDGET_SECONDS` (the 31 s of the waits), since each such attempt may
  itself wait for the control process: within about a minute; attempts that fail at once keep every wait, and a
  control process that is there but slow (`SENT`) keeps the two minutes above.
  A `pending.wait` whose connection
  broke when its time was over is no answer in time, not "not reachable".
  Both guest services are protected from the OOM
  killer of a VM short of memory (`OOMScoreAdjust=-900`) and bounded on their own (`MemoryMax`, 05-runner.md §5.1).
- A failure of another hook (`PostToolUse`, `Notification`, ...) only journals `guest.error hook_handler_failed` (now a
  visible `session.error`, §5); it decides nothing.
- Without the API process there is no gateway either, so no model request at all; prompts are refused
  (`delivery_failed`, visible) and the agent cannot act.
  The control process being unreachable makes `turn.check`
  fail, which refuses.

### 3. The fault switch keeps the sandbox-alone attack runs
`AGENT_GUEST_FAULT_HOOKS` takes `500` - hooks answer 500 and the production reaction of §1-§2 applies - or `open` -
hooks answer 500 and the reaction is suppressed (turn gate open, no session ended).
Both have an effect only in a
TEST_MODE golden: one function `fault_mode(config)` reads the switch together with the golden's install record, and
the hook handler, the gateway and the control process use only it.
The attack suite's mode `fault` uses `open`: it
proves the second layer alone, as before.
ATK-38 adds the run `outage` (`500`): the failing hook of the registered
prompt ends the session with `hook_unavailable` before any request with tools reaches the model.
The turn gate itself
(a request with tools outside a confirmed turn; in the compaction window of section 1a with `tool_choice` `none` and
only its checked answer forwarded) is proven by the gateway's tests against the real control process and the model
double.

### 4. Sessions cannot offer sockets to each other
- Loopback TCP and UDP between sessions are already closed: nftables let session UIDs reach only `127.0.0.1:7700`
  (05 §4.3), and Landlock refuses every TCP bind of a session.
- Abstract unix sockets live in the shared network namespace.
  A unix socket gets an abstract name only by `bind` or
  by autobind, which happens on `connect`/`sendmsg` of a socket with `SO_PASSCRED` or `SO_PASSPIDFD` set.
  The session
  unit refuses `bind` and `listen` (`SystemCallFilter=~bind:EPERM listen:EPERM`) and the io_uring system calls
  (`io_uring_setup`, `io_uring_enter`, `io_uring_register`: newer kernels bind and listen through io_uring; Node and
  Bun run without it, as under Docker's default profile).
  The Landlock launcher adds a seccomp filter that refuses
  `setsockopt(SOL_SOCKET, SO_PASSCRED | SO_PASSPIDFD)` with `EPERM`.
  No socket of a session can then carry a name
  another session could reach; `socketpair` (child processes' stdio) stays allowed.
- Claude Code needs no listening socket in a session (hooks, MCP and the model are outbound calls to the API process).
  Checked by Linux tests of the session unit and the launcher (bind of an abstract name, autobind via `SO_PASSCRED`,
  io_uring refused; a second session cannot reach the first) and by the E2E and attack runs with real Claude Code.
- Trade-off: `bind` and `listen` are refused for path sockets as well (they are already hidden from other sessions by
  the mount namespace).
  Nothing in a session needs them: the session runs no programs (§10 of the concept; everything
  executable runs in the work VM of E-08, which has no such filter).
  The self-test sees `EPERM` for a TCP bind now;
  Landlock still refuses it underneath (its `NET_BIND_TCP` rule is unchanged).
- A kernel with Landlock ABI ≥ 6 would allow `LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET`; the golden's kernel 6.8 has ABI 4.
  A per-session network namespace (the API listener inside each) was rejected again (ADR-045): larger change of the
  guest, same effect here.

### 5. Guest errors are events of the session
The runner turns every `guest.error` record of a session into the event kind `session.error` (body `{code}`, the
closed code list of the guest journal), sealed and synchronised like every other session event; the task history shows
it, and the situation view can count it as a blocking sign.
Records without a session (VM-level) stay in the runner
log and the metric `agent_runner_guest_errors_total{code}`.

### 6. Subagents stay one-shot (checked, unchanged)
**Superseded by [ADR-088](088-full-subagents-and-limits-as-settings.md) (KOR-45):** a child now keeps running across
follow-up instructions of its main agent ([A10](../KONZEPT.md#a-10)).
A child session ends at its first `Stop` (ADR-017, ADR-038).
This is intended: a subagent is a delegated job that
reports to its parent ([Idee 26](../KONZEPT.md#k-idee-26)); inside its one turn it may take as many steps as it needs,
and the parent starts another child (or resumes, KOR-33) for further work.
No restriction of
[E-11](../KONZEPT.md#e-11) is involved: the turn has no step limit beyond the runtime limit of the child.

## Consequences
- A broken hook path can no longer leave a session running silently; it ends with a reason the user sees.
- A golden rebuild is needed (guest code and unit properties change); the runner and the hub must know the failure
  reason `hook_unavailable` and the event kind `session.error` first.
  Order: hub, runner, golden.
- The second layer is still proven alone by the attack suite (`fault` = `open`).
- Residual: a `Stop` hook that never reaches the API process (process restarting) leaves the turn confirmed until the
  next hook of the session; typing into that session needs root in the VM (§1).
  A `PreToolUse` that Claude Code gave
  up on lets that one tool run with layer 2 only, and then ends the session (§2).
