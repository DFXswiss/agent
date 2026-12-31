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

`silent_sql` says that the device of a live session is offline or retired, as `agent_hub.sessions.derive.works_sql`
reads it: whether something still runs there is unknown.

Each part is a scalar subquery of one row and no `EXISTS`: in a statement over many tasks the planner may answer an
`EXISTS` from one scan of the whole table (ADR-1191), while a scalar one is looked up per task.

Two more say whether the last turn of the newest main session ended the work (ADR-4681 section 7), for the attention
record and the rules that close a task:

- `ended_early_sql`: the early-stop check (`agent_hub.earlystop`) found that this turn stopped early, no turn followed,
  and the hub did not decide that the end needs nothing (`SETTLED`). `broken_off_sql` is its part the hub gave up
  (`BROKEN_OFF`), which the record shows at once and not only after `REST`;
- `end_unchecked_sql`: nobody checked the end of this turn. Its guest reported neither a case nor that it applied the
  rule without a finding (`hub.session.checked_turn_seq`), so the absence of a case says nothing. The version of the
  device's runner proves no single turn: the rule may be off, or the session or its guest's process began without it.

`unread_sql` says that the last turn of the newest main session left an operation or a subagent at work (section 2,
`agent_hub.sessions.derive.open_below_sql`) and that session is live: its agent has not read what came of it, also when
it has ended since, and the wake may still be on its way. False for a session that never worked and for one that ended.

`unsaved_sql` answers what a close of the task may lose (ADR-4681 section 8): a close stops the sessions, and the device
then removes their files. It answers the first of these words that holds, NULL when nothing is lost and for a task whose
main sessions never worked:

- `pull_missing`: a session changed a repository without a pull request (`hub.session.draft_missing_since`), and no pull
  request of the task is open or merged;
- `files_unknown`: the device has not reported this rest of the newest main session that worked, or could not say
  whether git holds its files;
- `terminal_open`: a person's terminal is attached to it, maybe with a text not sent yet;
- `files_unsaved`: it holds files or commits git does not hold;
- `files_unknown` again for a task with a live subagent: it has files of its own, and no device counts them.

A session without a repository reports `git` when its workspace is empty, so its task closes like every other one. Files
it left keep the task open as `files_unsaved` until they are saved or a person closes the task.

The sessions that run or start are `agent_hub.tasks.completion.RUNNING`, which each caller reads itself, and a wait for
a person is the attention record's (`agent_hub.attention.derive`).
"""

from __future__ import annotations

from datetime import timedelta

from agent_hub.sessions.derive import FINAL, RUNNING_OPERATIONS, model_stop_sql, open_below_sql

OPERATION, MODEL_PROVIDER, QUOTA, SILENT = "operation", "model_provider", "quota", "device_silent"
PULL_MISSING, TERMINAL_OPEN, FILES_UNSAVED, FILES_UNKNOWN = (
    "pull_missing",
    "terminal_open",
    "files_unsaved",
    "files_unknown",
)
"""The words of `unsaved_sql`, each a reason of the attention record as well (`agent_hub.attention.derive.UNSAVED`)."""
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


def pending_sql(task: str) -> str:
    """SQL, a word or NULL (module docstring), for the task whose ID is the SQL expression `task`: lookups by the task
    in the caller's statement. The operation is one row in the order of the partial index `operation_task_running`,
    whose predicate names the same literal states, as `works_sql` reads it."""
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
    """SQL, a boolean: the last turn of the task's newest main session stopped early (module docstring). The case is
    one row in the order of the unique index `early_stop_event_turn`, its decision a lookup by the case, and a case
    before the session's newest `working` is one of an earlier turn, in the hub's order of the transitions."""
    return _last_case_sql(task, f"pf.reason IN ({_SETTLED}) LIMIT 1) IS NULL")


def broken_off_sql(task: str) -> str:
    """SQL, a boolean: as `ended_early_sql`, and the hub decided to continue it no more (`BROKEN_OFF`)."""
    return _last_case_sql(task, f"pf.reason IN ({_BROKEN_OFF}) LIMIT 1) IS NOT NULL")


def _last_case_sql(task: str, decided: str) -> str:
    """The case of the last turn of the task's newest main session, false without one; `decided` ends the lookup of
    its decision."""
    return (
        "COALESCE((SELECT (SELECT true FROM hub.early_stop_event pf WHERE pf.case_id = pe.id AND pf.event = 'final'"
        f" AND {decided} FROM hub.early_stop_event pe"
        f" WHERE pe.session_id = (SELECT pm.id FROM hub.session pm WHERE pm.task_id = {task} AND pm.depth = 0"
        " ORDER BY pm.created_at DESC, pm.id DESC LIMIT 1) AND pe.event = 'found'"
        " AND pe.turn_seq > COALESCE((SELECT pw.seq FROM hub.session_transition pw WHERE pw.session_id = pe.session_id"
        " AND pw.state = 'working' ORDER BY pw.seq DESC LIMIT 1), 0) ORDER BY pe.turn_seq DESC LIMIT 1), false)"
    )


def end_unchecked_sql(task: str) -> str:
    """SQL, a boolean: the end of the last turn of the task's newest main session has neither a case nor the proof that
    it was checked (module docstring); false for a session that never worked and for a task without one. Each lookup
    reads one row in the order of an index, as `ended_early_sql` does."""
    return (
        "COALESCE((SELECT GREATEST(COALESCE(pn.checked_turn_seq, 0), COALESCE((SELECT pc.turn_seq"
        " FROM hub.early_stop_event pc WHERE pc.session_id = pn.id AND pc.event = 'found'"
        " ORDER BY pc.turn_seq DESC LIMIT 1), 0)) < (SELECT pt.seq FROM hub.session_transition pt"
        " WHERE pt.session_id = pn.id AND pt.state = 'working' ORDER BY pt.seq DESC LIMIT 1)"
        f" FROM hub.session pn WHERE pn.task_id = {task} AND pn.depth = 0"
        " ORDER BY pn.created_at DESC, pn.id DESC LIMIT 1), false)"
    )


def unread_sql(task: str) -> str:
    """SQL, a boolean: the agent of the task has not read what its last turn left at work (module docstring). The newest
    main session is looked up first, and the work below it only for a live one that had a turn."""
    return (
        f"COALESCE((SELECT CASE WHEN pr.state NOT IN ({_ENDED}) AND (SELECT true FROM hub.session_transition pw"
        " WHERE pw.session_id = pr.id AND pw.state = 'working' ORDER BY pw.seq DESC LIMIT 1) IS NOT NULL"
        f" THEN {open_below_sql('pr.id')} ELSE false END FROM (SELECT ps.id, ps.state FROM hub.session ps"
        f" WHERE ps.task_id = {task} AND ps.depth = 0 ORDER BY ps.created_at DESC, ps.id DESC LIMIT 1) pr), false)"
    )


def unsaved_sql(task: str) -> str:
    """SQL, a word or NULL: what a close of the task may lose (module docstring, `unsaved_sql`). Every lookup is by the
    task or the session and reads one row; the report of the device is on the session's row."""
    return (
        f"(SELECT CASE WHEN (SELECT true FROM hub.session pd WHERE pd.task_id = {task}"
        " AND pd.draft_missing_since IS NOT NULL LIMIT 1) IS NOT NULL AND (SELECT true FROM hub.pr_link pk"
        f" WHERE pk.task_id = {task} AND pk.outcome IS DISTINCT FROM 'closed' ORDER BY pk.created_at LIMIT 1) IS NULL"
        f" THEN '{PULL_MISSING}'"
        f" WHEN pu.rest_seq IS NULL OR pu.rest_seq < pu.worked THEN '{FILES_UNKNOWN}'"
        f" WHEN pu.rest_terminal THEN '{TERMINAL_OPEN}'"
        f" WHEN pu.rest_workspace = 'git_unsaved' THEN '{FILES_UNSAVED}'"
        f" WHEN pu.rest_workspace IS DISTINCT FROM 'git' THEN '{FILES_UNKNOWN}'"
        f" WHEN (SELECT true FROM hub.session pb WHERE pb.task_id = {task} AND pb.depth > 0"
        f" AND pb.state NOT IN ({_ENDED}) LIMIT 1) IS NOT NULL THEN '{FILES_UNKNOWN}' END"
        " FROM (SELECT ps.id, ps.created_at, ps.rest_seq, ps.rest_workspace, ps.rest_terminal,"
        " (SELECT pw.seq FROM hub.session_transition pw WHERE pw.session_id = ps.id AND pw.state = 'working'"
        f" ORDER BY pw.seq DESC LIMIT 1) AS worked FROM hub.session ps WHERE ps.task_id = {task} AND ps.depth = 0) pu"
        " WHERE pu.worked IS NOT NULL ORDER BY pu.created_at DESC, pu.id DESC LIMIT 1)"
    )
