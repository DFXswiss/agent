"""What of a task still waits, read from what is pending and never from the task's stored state (KONZEPT E-106: a wait
is not an end). Every rule that closes a task reads it with the undelivered prompts through
`agent_hub.tasks.completion.waits_sent`; `agent_hub.tasks.obligations._HUB_CLEAN` and the wake for open to-dos
(`agent_hub.supervision.todos`) read the two expressions in their own statements.

`pending_sql` answers the first of these words that holds, NULL when nothing waits:

- `operation`: an operation of the task is `accepted` or `executing`: a test run that waits for its VM or runs, a
  subagent that was ordered and has no session yet, a wait for checks, one GitHub's quota holds. One of an ended
  session counts too: nothing says that its machine stopped. Only the agent's own report that its task is done
  (`task.complete`) is none: it names the end, and no work follows it;
- `model_provider`: the last turn of a live session, subagents included, was refused by the model provider and no turn
  followed (`agent_hub.sessions.derive.model_stop_sql`): a retry is due, or a person has to act;
- `quota`: a live session waits for model quota or is held by the urgency rule (`hub.session.wait_until`).

`silent_sql` says that the device of a live session is offline or retired, as the derivation of the task state reads
the device (`agent_hub.sessions.work.parts_sql`): whether something still runs there is unknown.

Each part is a scalar subquery of one row and no `EXISTS`: in a statement over many tasks the planner may answer an
`EXISTS` from one scan of the whole table (ADR-1191), while a scalar one is looked up per task.

Two more say whether the task's work ended with its last turn (ADR-4681 section 7), for the attention record and the
rules that close a task:

- `ended_early_sql`: the early-stop check (`agent_hub.earlystop`) found that a turn stopped early, and nothing settled
  its newest case since. One of these settles it: the hub's decision that the end needs nothing (`SETTLED`), a later
  turn of the task's main sessions whose end the guest checked without a finding while a person's instruction asked for
  work (`hub.session.worked_turn_seq`), or a close of the task. The answer to a mere question does not, and neither
  does a turn whose end nobody checked. `broken_off_sql` is the case of the last turn the hub gave up (`BROKEN_OFF`),
  which the record shows at once and not only after `REST`;
- `end_unchecked_sql`: nobody checked the end of the last turn of the newest main session. Its guest reported neither a
  case nor that it applied the rule without a finding (`hub.session.checked_turn_seq`), so the absence of a case says
  nothing. The version of the device's runner proves no single turn: the rule may be off, or the session or its guest's
  process began without it.

`unread_sql` says that the last turn of the newest main session left an operation or a subagent at work (section 2), so
its agent has not read what came of it, and that the wake for it may still come. It follows the rules by which a device
wakes a session (`agent_runner.pings.wake`):

- only the session's own operations and its direct children wake it. What a subagent of it ordered or started wakes
  nobody there, and neither does an operation of the class `ask`;
- while a person has the task in the mode of `agent_hub.coordinator.turns`, an operation that mode names quiet and a
  child the session stopped itself wake nobody either;
- the device tries for an hour (`WAKE_WINDOW`). `WAKE_BOUND` after the end the wake is lost, and nothing would ever end
  the wait: the answer is false then, and the other conditions of a close decide.

False for a session that never worked and for one that ended. The hub's own wake for the same end
(`agent_hub.notifications.steps`, ADR-4685) has records of its own, which come before this one.

`unsaved_sql` answers what a close of the task may lose (ADR-4681 section 8): a close stops the sessions, and the device
then removes their files. It answers the first of these words that holds, NULL when nothing is lost and for a task whose
main sessions never worked and never had a terminal:

- `pull_missing`: a session changed a repository without a pull request (`hub.session.draft_missing_since`), and no pull
  request of the task is open or merged;
- `files_unknown`: the device has not reported this rest of a main session that worked, or could not say whether git
  holds its files, or its runner does not count the terminals (`rest_attaches` NULL: nothing binds such a report to this
  rest) or did not compare all that `CHECKS` stands for (`rest_checks`: an older runner calls a workspace saved whose
  file modes changed or whose commit no branch names);
- `terminal_open`: a person's terminal is attached to it, maybe with a text not sent yet, or its device joined the
  tunnel of one (`terminal_attaches`) that no report of a rest covers yet (`rest_attaches`), so a report that was on
  its way when the terminal came closes nothing. A session that had a terminal counts also when it never worked, until a
  report that covers the terminal says that none is attached and that git holds every file;
- `files_unsaved`: it holds files git does not hold, or stands on a commit no branch at GitHub names;
- `files_unknown` again for a task with a live subagent: it has files of its own, and no device counts them.

Every main session of the task is asked, on whatever device, since the close removes the files of all. An earlier one
holds nothing once its files can no longer exist by what the hub recorded: its VM is deleted (also when its device was
retired), or it ended and the task was closed since it began - that close gave its files up, and the device removes
them. A session that only took its work over is no such proof: it may have started from a checkpoint without the last
files. The newest one always counts, since the next prompt goes on with it or from its checkpoint.
`earlier_unsaved_sql` answers for the earlier ones alone: the agent's own report at the end of its turn names the end of
its own session, and says nothing of theirs.

A session without a repository reports `git` when its workspace is empty, so its task closes like every other one. Files
it left keep the task open as `files_unsaved` until they are saved or a person closes the task.

The sessions that run or start are `agent_hub.tasks.completion.RUNNING`, which each caller reads itself, and a wait for
a person is the attention record's (`agent_hub.attention.derive`).
"""

from __future__ import annotations

from datetime import timedelta

from agent_hub.coordinator.turns import MODE as TURNS_MODE
from agent_hub.coordinator.turns import TURNS
from agent_hub.profiles.model import ASK, CLASSES
from agent_hub.sessions.derive import CUT_REASONS, FINAL, OPEN_OPERATIONS, RUNNING_OPERATIONS, model_stop_sql

OPERATION, MODEL_PROVIDER, QUOTA, SILENT = "operation", "model_provider", "quota", "device_silent"
PULL_MISSING, TERMINAL_OPEN, FILES_UNSAVED, FILES_UNKNOWN = (
    "pull_missing",
    "terminal_open",
    "files_unsaved",
    "files_unknown",
)
"""The words of `unsaved_sql`, each a reason of the attention record as well (`agent_hub.attention.derive.UNSAVED`)."""
CHECKS = 1
"""The least `checks` of a report `session.rest` whose `git` proves that nothing is lost (`hub.session.rest_checks`, a
copy of `agent_runner.contexts.rest.CHECKS`; a test holds both equal). 1: contents, file modes and that a branch at
GitHub names each commit. A report without the number is of a runner that does not compare all of it."""
REPORT = "task.complete"
"""The operation with which a main session books its own task as done (`agent_hub.tasks.completion.COMPLETE_TYPE`)."""
_ENDED = ", ".join(f"'{state}'" for state in sorted(FINAL))
_RUNS = ", ".join(f"'{state}'" for state in RUNNING_OPERATIONS)
REST = timedelta(minutes=15)
"""How long a task rests before the hub judges the end of its last turn: the bound the hub gives a wake to reach its
session (`agent_hub.supervision.rules.DELIVERY_BOUND`), so a continuation it ordered is still on its way before."""
SETTLED = ("legitimate", "orchestrator", "analysis", "monitor", "unanswered")
"""The `final` reasons of the early-stop check after which the end of the turn needs nothing (`agent_hub.earlystop.
store`): it was legitimate, or the session has rules of its own for when it rests. After every other one - also after
no decision - the turn stopped early and nothing continued it."""
_SETTLED = ", ".join(f"'{reason}'" for reason in SETTLED)
BROKEN_OFF = ("limit", "no_progress", "no_person")
"""The `final` reasons with which the hub gives the work up: no continuation comes, so nobody waits for `REST` to see
it (`broken_off_sql`)."""
_BROKEN_OFF = ", ".join(f"'{reason}'" for reason in BROKEN_OFF)
WAKE_WINDOW = timedelta(hours=1)
"""How long a device tries to wake a session for the end of an operation or a subagent (a copy of `WINDOW_S` of
`agent_runner.pings.wake`; a test holds both equal)."""
WAKE_BOUND = WAKE_WINDOW + REST
"""How long after that end the hub still expects the wake (`unread_sql`): the device's window, and the time a wake may
take to reach the session."""
STOP = "subagent.stop"
STOP_SPAN = timedelta(minutes=5)
"""How long after its operation ended a child the session stopped may take to stop (`_late_child_sql`)."""
_NO_WAKE = ", ".join(f"'{name}'" for name in sorted(CLASSES) if CLASSES[name] == ASK)
"""The operations whose end wakes nobody (`agent_runner.pings.note.ASK`): the answer comes as a prompt, or there is
none."""
_QUIET = ", ".join(f"'{name}'" for name in TURNS["quiet_operations"])
_REFUSED = ", ".join(f"'{state}'" for state in ("rejected", "denied", "duplicate", "failed", "expired"))
"""The states of an operation that did nothing (`agent_runner.pings.wake.REFUSED`)."""
_OPEN = ", ".join(f"'{state}'" for state in OPEN_OPERATIONS)
_CUT = ", ".join(f"'{reason}'" for reason in sorted(CUT_REASONS))


def pending_sql(task: str) -> str:
    """SQL, a word or NULL (module docstring), for the task whose ID is the SQL expression `task`: lookups by the task
    in the caller's statement. The operation is one row in the order of the partial index `operation_task_running`,
    whose predicate names the same literal states, as `agent_hub.sessions.work.parts_sql` reads it."""
    return (
        f"CASE WHEN (SELECT true FROM hub.operation po WHERE po.task_id = {task} AND po.state IN ({_RUNS})"
        f" AND po.type <> '{REPORT}' ORDER BY po.created_at DESC, po.id DESC LIMIT 1) IS NOT NULL THEN '{OPERATION}'"
        f" WHEN (SELECT true FROM {model_stop_sql(task)} ps LIMIT 1) IS NOT NULL THEN '{MODEL_PROVIDER}'"
        f" WHEN (SELECT true FROM hub.session pq WHERE pq.task_id = {task} AND pq.state NOT IN ({_ENDED})"
        f" AND pq.wait_until IS NOT NULL LIMIT 1) IS NOT NULL THEN '{QUOTA}' END"
    )


def silent_sql(task: str, *, retired: bool = True) -> str:
    """SQL, a boolean: the device of a live session of the task is offline or, with `retired`, retired (module
    docstring). Without `retired` only a device that may come back counts."""
    away = (
        "(pd.offline_since IS NOT NULL OR pd.retired_at IS NOT NULL)"
        if retired
        else "pd.offline_since IS NOT NULL AND pd.retired_at IS NULL"
    )
    return (
        "((SELECT true FROM hub.session pl JOIN hub.device pd ON pd.id = pl.device_id"
        f" WHERE pl.task_id = {task} AND pl.state NOT IN ({_ENDED}) AND {away} LIMIT 1) IS NOT NULL)"
    )


def waits_sql(task: str) -> str:
    """SQL, a word or NULL: `pending_sql`, then `SILENT` for a silent device (`silent_sql`)."""
    return f"COALESCE({pending_sql(task)}, CASE WHEN {silent_sql(task)} THEN '{SILENT}' END)"


def ended_early_sql(task: str) -> str:
    """SQL, a boolean: the newest early stop of the task is not settled (module docstring), whatever turns followed.

    `pe` is the newest case (`_newest_case_sql`); its decision is a lookup by the case, and the end of the work that
    settles it stands on the row of its session or of a later main session of the task. The task's newest `closed` is
    read by the primary key of `hub.task_transition` and compared with the end of the stopped turn, not with the time
    the hub received the case: a case reported late is none of what was asked after the close."""
    return (
        "COALESCE((SELECT (SELECT true FROM hub.early_stop_event pf WHERE pf.case_id = pe.case_id"
        f" AND pf.event = 'final' AND pf.reason IN ({_SETTLED}) LIMIT 1) IS NULL"
        f" AND (SELECT true FROM hub.session pw WHERE pw.task_id = {task} AND pw.depth = 0"
        " AND (pw.created_at, pw.id) >= (pe.created_at, pe.id)"
        " AND pw.worked_turn_seq > CASE WHEN pw.id = pe.id THEN pe.turn_seq ELSE 0 END"
        " ORDER BY pw.created_at DESC, pw.id DESC LIMIT 1) IS NULL"
        f" AND COALESCE((SELECT pl.at < pe.turn_at FROM hub.task_transition pl WHERE pl.task_id = {task}"
        " AND pl.state = 'closed' ORDER BY pl.seq DESC LIMIT 1), true)"
        f" FROM {_newest_case_sql(task)} pe), false)"
    )


def stopped_at_sql(task: str) -> str:
    """SQL, a time or NULL: when the turn of the task's newest early stop ended, by the clock of its device, as the
    requests of the session's operations are timed; settled or not."""
    return f"(SELECT pe.turn_at FROM {_newest_case_sql(task)} pe)"


def _newest_case_sql(task: str) -> str:
    """SQL, one row or none: the newest case of the newest main session that has one, each read in the order of an
    index (the cases by `early_stop_event_turn`)."""
    return (
        "(SELECT pm.id, pm.created_at, pc.case_id, pc.turn_seq, pc.turn_at FROM hub.session pm"
        " CROSS JOIN LATERAL (SELECT pk.id AS case_id, pk.turn_seq, pk.turn_at FROM hub.early_stop_event pk"
        " WHERE pk.session_id = pm.id AND pk.event = 'found' ORDER BY pk.turn_seq DESC LIMIT 1) pc"
        f" WHERE pm.task_id = {task} AND pm.depth = 0 ORDER BY pm.created_at DESC, pm.id DESC LIMIT 1)"
    )


def broken_off_sql(task: str) -> str:
    """SQL, a boolean: the last turn of the task's newest main session stopped early, and the hub decided to continue
    it no more (`BROKEN_OFF`). A case before the session's newest `working` is one of an earlier turn, in the hub's
    order of the transitions: `ended_early_sql` names it once the task rested."""
    return (
        "COALESCE((SELECT (SELECT true FROM hub.early_stop_event pf WHERE pf.case_id = pe.id AND pf.event = 'final'"
        f" AND pf.reason IN ({_BROKEN_OFF}) LIMIT 1) IS NOT NULL FROM hub.early_stop_event pe"
        f" WHERE pe.session_id = (SELECT pm.id FROM hub.session pm WHERE pm.task_id = {task} AND pm.depth = 0"
        " ORDER BY pm.created_at DESC, pm.id DESC LIMIT 1) AND pe.event = 'found'"
        " AND pe.turn_seq > COALESCE((SELECT pw.seq FROM hub.session_transition pw WHERE pw.session_id = pe.session_id"
        " AND pw.state = 'working' ORDER BY pw.seq DESC LIMIT 1), 0) ORDER BY pe.turn_seq DESC LIMIT 1), false)"
    )


def end_unchecked_sql(task: str) -> str:
    """SQL, a boolean: the end of the last turn of the task's newest main session has neither a case nor the proof that
    it was checked (module docstring); false for a session that never worked and for a task without one. Each lookup
    reads one row in the order of an index."""
    return (
        "COALESCE((SELECT GREATEST(COALESCE(pn.checked_turn_seq, 0), COALESCE((SELECT pc.turn_seq"
        " FROM hub.early_stop_event pc WHERE pc.session_id = pn.id AND pc.event = 'found'"
        " ORDER BY pc.turn_seq DESC LIMIT 1), 0)) < (SELECT pt.seq FROM hub.session_transition pt"
        " WHERE pt.session_id = pn.id AND pt.state = 'working' ORDER BY pt.seq DESC LIMIT 1)"
        f" FROM hub.session pn WHERE pn.task_id = {task} AND pn.depth = 0"
        " ORDER BY pn.created_at DESC, pn.id DESC LIMIT 1), false)"
    )


def unread_sql(task: str, now: str) -> str:
    """SQL, a boolean: a wake of the task's agent for what its last turn left at work may still come at the SQL
    expression `now` (module docstring). The newest main session is looked up first, and its operations and children
    only for a live one whose turn ended."""
    return (
        f"COALESCE((SELECT CASE WHEN pr.state NOT IN ({_ENDED}) AND pr.rest IS NOT NULL"
        f" THEN ({_late_operation_sql(now)}) IS NOT NULL OR ({_late_child_sql(now)}) IS NOT NULL ELSE false END"
        " FROM (SELECT ps.id, ps.state,"
        # the end of its newest turn
        " (SELECT pn.received_at FROM hub.session_transition pw JOIN hub.session_transition pn"
        " ON pn.session_id = pw.session_id AND pn.seq = pw.seq + 1 WHERE pw.session_id = ps.id"
        " AND pw.state = 'working' ORDER BY pw.seq DESC LIMIT 1) AS rest,"
        f" (SELECT true FROM hub.task_mode pm WHERE pm.task_id = {task} AND pm.mode = '{TURNS_MODE}'"
        " AND pm.state = 'on' LIMIT 1) IS NOT NULL AS quiet"
        f" FROM hub.session ps WHERE ps.task_id = {task} AND ps.depth = 0"
        " ORDER BY ps.created_at DESC, ps.id DESC LIMIT 1) pr), false)"
    )


def _wakes_sql(at: str, now: str) -> str:
    """SQL, a boolean: the wake for what ended at `at` may still come (`WAKE_BOUND`)."""
    return f"{at} > {now} - make_interval(secs => {int(WAKE_BOUND.total_seconds())})"


def _late_operation_sql(now: str) -> str:
    """SQL, a row or none: an operation the session `pr` requested ended after its turn, or not yet, and wakes it."""
    return (
        f"SELECT true FROM hub.operation po WHERE po.session_id = pr.id AND po.type NOT IN ({_NO_WAKE})"
        f" AND NOT (pr.quiet AND po.type IN ({_QUIET})) AND (po.state IN ({_OPEN}) OR po.finished_at > pr.rest)"
        f" AND {_wakes_sql('COALESCE(po.finished_at, po.created_at)', now)}"
        " ORDER BY po.created_at DESC, po.id DESC LIMIT 1"
    )


def _late_child_sql(now: str) -> str:
    """SQL, a row or none: a child of the session `pr` whose newest turn ended after that of `pr`, or did not end, and
    wakes it. A turn ends with the `idle` after the child's newest `working` or, without one, with the child itself;
    an `idle` the platform cut is no end of a turn. The hub does not know which child a `subagent.stop` named (its
    parameters are sealed): in the mode of `TURNS` a child that stopped while one of the session ran, or `STOP_SPAN`
    after it, counts as stopped by the session."""
    return (
        "SELECT true FROM hub.session pc LEFT JOIN LATERAL (SELECT pn.received_at AS at,"
        f" COALESCE(pn.reason, '') IN ({_CUT}) AS cut FROM hub.session_transition pn WHERE pn.session_id = pc.id"
        " AND pn.state = 'idle' AND pn.seq = 1 + (SELECT pw.seq FROM hub.session_transition pw"
        " WHERE pw.session_id = pc.id AND pw.state = 'working' ORDER BY pw.seq DESC LIMIT 1)) pi ON TRUE"
        " WHERE pc.parent_session_id = pr.id AND CASE"
        f" WHEN pi.at IS NULL THEN pc.ended_at IS NULL OR (pc.ended_at > pr.rest AND {_wakes_sql('pc.ended_at', now)})"
        " WHEN pi.cut THEN (pc.ended_at IS NULL OR pc.ended_at > pr.rest)"
        f" AND {_wakes_sql('COALESCE(pc.ended_at, pi.at)', now)}"
        f" ELSE pi.at > pr.rest AND {_wakes_sql('pi.at', now)} END"
        " AND NOT (pr.quiet AND pc.state = 'stopped' AND (SELECT true FROM hub.operation px"
        f" WHERE px.session_id = pr.id AND px.type = '{STOP}' AND px.state NOT IN ({_REFUSED})"
        " AND px.created_at <= pc.ended_at AND pc.ended_at <= COALESCE(px.finished_at, pc.ended_at)"
        f" + make_interval(secs => {int(STOP_SPAN.total_seconds())})"
        " ORDER BY px.created_at DESC, px.id DESC LIMIT 1) IS NOT NULL)"
        # ordered, so the plan reads the children by their parent and never the whole table for the first match
        " ORDER BY pc.created_at DESC LIMIT 1"
    )


def unsaved_sql(task: str) -> str:
    """SQL, a word or NULL: what a close of the task may lose (module docstring, `unsaved_sql`). Every lookup is by the
    task or the session and reads one row, the one of a link that is not closed by the partial index
    `pr_link_task_kept`; the report of the device is on the session's row. The newest session's own word comes before
    that of an earlier one."""
    return (
        f"(SELECT CASE WHEN (SELECT true FROM hub.session pd WHERE pd.task_id = {task}"
        " AND pd.draft_missing_since IS NOT NULL LIMIT 1) IS NOT NULL AND (SELECT true FROM hub.pr_link pk"
        f" WHERE pk.task_id = {task} AND pk.outcome IS DISTINCT FROM 'closed' ORDER BY pk.created_at LIMIT 1) IS NULL"
        f" THEN '{PULL_MISSING}' WHEN px.word IS NOT NULL THEN px.word"
        f" WHEN (SELECT true FROM hub.session pb WHERE pb.task_id = {task} AND pb.depth > 0"
        f" AND pb.state NOT IN ({_ENDED}) LIMIT 1) IS NOT NULL THEN '{FILES_UNKNOWN}' END"
        f" FROM ({_unsaved_sessions_sql(task)}) px ORDER BY px.word IS NULL, px.n LIMIT 1)"
    )


def earlier_unsaved_sql(task: str) -> str:
    """SQL, a word or NULL: what a close of the task may lose of its earlier main sessions alone (module docstring)."""
    return (
        f"(SELECT px.word FROM ({_unsaved_sessions_sql(task)}) px WHERE px.n > 1 AND px.word IS NOT NULL"
        " ORDER BY px.n LIMIT 1)"
    )


def _unsaved_sessions_sql(task: str) -> str:
    """SQL, one row `(n, word)` a main session of the task that worked or had a terminal no clean report covers, the
    newest first (`n` 1): what a close may lose of it, NULL for nothing. Read by the index `session_task`; the lookups
    of an earlier one, its VM and the task's newest close, read one row each."""
    return (
        "SELECT pu.n, CASE WHEN pu.n > 1 AND ((SELECT pv.state FROM hub.vm pv WHERE pv.id = pu.vm_id) = 'deleted'"
        f" OR pu.state IN ({_ENDED}) AND pu.created_at <= (SELECT pc.at FROM hub.task_transition pc"
        f" WHERE pc.task_id = {task} AND pc.state = 'closed' ORDER BY pc.seq DESC LIMIT 1)) THEN NULL"
        f" WHEN pu.rest_seq IS NULL OR pu.rest_seq < pu.worked THEN '{FILES_UNKNOWN}'"
        f" WHEN pu.rest_terminal OR pu.terminal_attaches > COALESCE(pu.rest_attaches, 0) THEN '{TERMINAL_OPEN}'"
        f" WHEN pu.rest_workspace = 'git_unsaved' THEN '{FILES_UNSAVED}'"
        " WHEN pu.rest_workspace IS DISTINCT FROM 'git' OR pu.rest_attaches IS NULL"
        f" OR COALESCE(pu.rest_checks, 0) < {CHECKS} THEN '{FILES_UNKNOWN}' END AS word"
        " FROM (SELECT pt.*, row_number() OVER (ORDER BY pt.created_at DESC, pt.id DESC) AS n"
        " FROM (SELECT ps.id, ps.created_at, ps.state, ps.vm_id, ps.rest_seq, ps.rest_workspace, ps.rest_terminal,"
        " ps.rest_attaches, ps.rest_checks, ps.terminal_attaches,"
        " (SELECT pw.seq FROM hub.session_transition pw WHERE pw.session_id = ps.id AND pw.state = 'working'"
        f" ORDER BY pw.seq DESC LIMIT 1) AS worked FROM hub.session ps WHERE ps.task_id = {task} AND ps.depth = 0) pt"
        # one that never worked counts only until its terminal left git holding everything
        " WHERE pt.worked IS NOT NULL OR (pt.terminal_attaches IS NOT NULL AND (pt.rest_workspace = 'git'"
        " AND NOT pt.rest_terminal AND pt.rest_attaches >= pt.terminal_attaches"
        f" AND pt.rest_checks >= {CHECKS}) IS NOT TRUE)) pu"
    )
