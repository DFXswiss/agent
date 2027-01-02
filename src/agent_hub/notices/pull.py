"""The notices of the guard of open pull requests as the hub hands them (ADR-1517 sections 2 and 3, ADR-1316 P4).

- `listed`: while the switch `open_pull_guard` is on, every order `notice` or `start` (`agent_hub.openpulls.store`)
  that is not delivered and whose session is its open task's newest main session, runs on the requesting device and has
  ended its turn (`idle`, `suspended`), while the order still holds (`_OPEN`), with the hub's text (`text`; for an
  order with `review2_model` it asks for a new Review 2 of the head with that model, ADR-1882 decision 8 as amended;
  for a task whose mode `coordinator` is off again it says that the session leads the pull request itself;
  for a head with rows it may not ignore it names them with their reasons as the kept facts have them now,
  `ignores.told`; an order that keeps the next step names it, `NEXT`, and where only the merge is open the
  condition that holds it as the hub names it now, `hub.core_pull_shown.merge_hold`). An order that keeps a step is
  listed only while the guard would give it now as well (`_holding`, `agent_hub.openpulls.store.on_offer`): a device
  that fetches late gets no order of a step that was done meanwhile, that a person has or that runs. The listing writes
  nothing; the guard's next pass retires such an order. `covers` is the order's ID and
  then the mark of each of those rows (`ignores.marks`).
  `prompt_id` is derived from the order and the session (`agent_hub.autofix.delivery.prompt_id`), so a repeated
  hand-over is the same prompt and the guest takes it once.
  The notices of one session that only name a conflict with the base are one prompt (`_merged`, ADR-1517 section 14),
  whose text names every pull request (`conflicts`): `id` and `prompt_id` are those of the oldest order, and `covers`
  names all of them.
- `outcome`: `delivered` sets the order's `delivered_at` and `delivered_by` once, and `refused` to the marks in the
  reported `covers`: the rows of exactly the text the session got, however often the notice was listed since and
  whichever report of it was lost. A report without marks (a runner that no longer remembers the hand-over names the
  order alone) keeps none, so those rows are told once more. The other orders `covers` names (`_COVERED`, of the same
  session and not delivered yet) are delivered with it, each audited as well. It is audited `pr.unattended` with the
  step `delivered` by the device, in whatever state the session is by then (it starts its turn with the prompt);
  `held` and `refused` change nothing - the order stays listed while it holds. An order that is not of the session and
  device, or whose session is no longer its open task's newest main session, is `404 not_found`; a repeated `delivered`
  of a delivered one changes nothing. Only the first `delivered` takes the order's row: an outcome that changes
  nothing writes nothing, so its commit waits for no flush of the write-ahead log (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import personwaits
from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.automerge import ignores
from agent_hub.coordinator.store import driven_by_other, left_to_task
from agent_hub.errors import HubError
from agent_hub.features import OPEN_PULL_GUARD, RECORDS_DECIDE, Switches
from agent_hub.openpulls.wakes import BEFORE_REVIEW2, CONFLICT, HELD, ordered_session
from agent_hub.records import kinds

KIND = "pull"
AUDIT = "pr.unattended"
_DELIVER = (
    "UPDATE hub.core_pull_order o SET delivered_at = %s, delivered_by = %s,"
    " refused = CASE WHEN o.id = %s THEN %s::text[] END,"
    f" session_id = {ordered_session('o')}, retired_session = NULL FROM hub.task t, hub.core_pull p"
    " WHERE o.id = ANY(%s) AND o.delivered_at IS NULL AND t.id = o.task_id AND p.repo_id = o.repo_id"
    " AND p.number = o.number RETURNING t.org_id, t.wg_id, t.id, p.id, o.number"
)
"""Mark the orders of one prompt delivered once, the one the report names with the refused rows its text named, and
answer what their audit rows name (the task's place and the hub's row of the pull request). An order retired meanwhile
gets its session back: it counts from now on (`agent_hub.openpulls.store`, "Retired")."""
_COVERED = (
    f"SELECT o.id FROM hub.core_pull_order o WHERE o.id = ANY(%s) AND {ordered_session('o')} = %s"
    " AND o.kind = 'notice' AND o.delivered_at IS NULL ORDER BY o.id FOR UPDATE"
)
"""The other orders of the session a prompt carried (`_merged`), taken in one order; a mark of a refused row names
none. By the primary key."""
LINE = "a pull request of this task is open and no session works on it."
RULE = "This is a notice of the platform, not an instruction of a person."
_ONE_PROMPT = (
    f"CASE WHEN o.kind = 'notice' AND o.next_step = '{CONFLICT}' AND o.review2_model IS NULL"
    " THEN o.session_id ELSE o.id END"
)
"""What the orders of one prompt have in common: the session of those that name a conflict alone (`_merged`), the order
itself for every other one."""
_OPEN = (
    "WITH listed AS MATERIALIZED (SELECT o.id, o.ordered_at, "
    + _ONE_PROMPT
    + " AS prompt FROM hub.session s"
    " JOIN hub.core_pull_order o ON o.session_id = s.id AND o.delivered_at IS NULL AND o.retired_at IS NULL"
    " AND o.kind IN ('notice', 'start')"
    " JOIN hub.task t ON t.id = o.task_id AND t.state <> 'closed' JOIN hub.core_repo r ON r.id = o.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = o.repo_id AND p.number = o.number AND p.state = 'open'"
    " AND p.head_sha = o.head_sha"
    " WHERE s.device_id = %s AND s.depth = 0 AND s.state IN ('idle', 'suspended')"
    " AND NOT "
    + personwaits.WAITS
    + " AND NOT EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = o.task_id AND m.mode = 'coordinator'"
    " AND m.state = 'on' AND NOT "
    + left_to_task(task="o.task_id", repo="r.full_name", repo_id="o.repo_id", number="o.number")
    + ") AND NOT "
    + driven_by_other(task="o.task_id", repo="r.full_name", repo_id="o.repo_id", number="o.number")
    + " AND s.id =(SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)),"
    " begun AS (SELECT id, first_value(ordered_at) OVER oldest AS first_at, first_value(id) OVER oldest AS first_id"
    " FROM listed WINDOW oldest AS (PARTITION BY prompt ORDER BY ordered_at, id)),"
    " placed AS (SELECT id, dense_rank() OVER (ORDER BY first_at, first_id) AS place FROM begun)"
    " SELECT o.id, o.kind, o.session_id, o.number, o.head_sha, r.full_name, o.review2_model, r.coordinated, o.next_step,"
    " (SELECT f.facts -> " + ignores.KEPT + " FROM hub.core_pull_facts f WHERE f.repo_id = o.repo_id"
    " AND f.number = o.number AND f.head_sha = o.head_sha),"
    " (SELECT ARRAY[h.merge_hold ->> 'kind', h.merge_hold #>> '{found,code}'] FROM hub.core_pull_shown h"
    " WHERE h.pull_id = p.id AND h.changed_at = coalesce(p.changed_at, p.read_at)),"
    " EXISTS (SELECT 1 FROM hub.task_mode w"
    " WHERE w.task_id = o.task_id AND w.mode = 'coordinator' AND w.state = 'off'),"
    " o.ordered_at, o.repo_id, o.task_id, p.id, p.org_id, p.base FROM placed k"
    " JOIN hub.core_pull_order o ON o.id = k.id JOIN hub.core_repo r ON r.id = o.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = o.repo_id AND p.number = o.number"
    " WHERE k.place <= %s ORDER BY k.place, o.ordered_at, o.id"
)
"""The undelivered orders of the device's main sessions whose turn has ended and that are their open task's newest
(module docstring), while the order still holds: its pull request is open at the ordered head, waits for no person
(`agent_hub.personwaits`) and its task is not in the working mode
`coordinator`, or the hub gives this pull request no job (`agent_hub.coordinator.store.left_to_task`: handed back, or a
head without a change; read only for a task in the mode), and the hub drives the pull request for no other task
(`driven_by_other`) - an order that no longer holds is never handed (ADR-1517 section 3).
Read from the device's sessions, so the orders of sessions that ended long ago, which stay undelivered (E-66), are
never read (the index `core_pull_order_open` by session). The limit counts prompts, not orders (`_ONE_PROMPT`): the
orders are put together first, so the conflicts of a task are never split between two answers; what a notice is made of
is read only for the orders within it, by their keys."""
_HANDED = (
    "SELECT o.delivered_at IS NOT NULL FROM hub.core_pull_order o JOIN hub.task t ON t.id = o.task_id"
    f" JOIN hub.session s ON s.id = {ordered_session('o')} WHERE o.id = %s AND {ordered_session('o')} = %s"
    " AND o.kind IN ('notice', 'start') AND s.device_id = %s AND t.state <> 'closed'"
    " AND s.id = (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
)
"""The order of an outcome: of the session it was handed to, run on the reporting device and still its open task's
newest main session - in any state, since the session starts its turn with the prompt before the device reports, and
whatever changed of the pull request since it was handed. Read without a lock: an outcome that changes nothing (`held`,
`refused`, a repeated `delivered`) takes no row lock, so its transaction gets no transaction ID and its commit waits
for no flush of the write-ahead log (ADR-1191)."""
_HANDED_LOCKED = _HANDED + " FOR UPDATE OF o"
"""`_HANDED` with the order's row taken, read again by the first `delivered` before it writes: a second report of the
same order waits for the first and then finds it delivered."""


CLOSE = "say why in a note on it (`pull.note`, class `hint`) and close it with `github.update_issue` (`state` closed)"
CLOSE_RECORDED = (
    "close it with `github.update_issue` (`state` closed) and the parameter `notice` with `text` saying why, and post"
    " no comment: the platform keeps that notice as the pull request's record"
)
"""How a session closes a pull request that is no longer wanted: with a note (ADR-2925), or, while the switch
`records_decide` is on, with its notice record (`agent_hub.records.hub_records`,
`agent_hub.operations.notice_records`)."""
ALONE = (
    "Wait for no person and hand nothing to one: finish everything you can, then say in your last answer in one plain"
    " sentence what you did not do and why. Write nothing on GitHub about who waits for whom, neither as a label nor as"
    " text: that stands only on agent.dfx.swiss.\n"
)
"""What holds for a pull request a session cannot finish (ADR-2911, #3317): a report in its answer, never a label."""


NEXT = {
    "no_change": "its head adds nothing to its base, so push the work of this task to it",
    "superseded": "it is marked as superseded, so close it",
    "conflict": "it is in conflict with its base, so take the base in, resolve the conflict and push",
    "checks_red": "a check of this head failed, so read it (`github.get_checks`, `github.get_job_logs`), repair its"
    " cause and push",
    "review1_defects": "Review 1 found defects at this head, so repair them and have the new head reviewed",
    "review2_defects": "Review 2 found defects at this head, so repair them and have the new head reviewed",
    "review1_missing": "Review 1 of exactly this head is missing, so run it",
    "review2_missing": "Review 2 of exactly this head is missing, so run it",
    "checks_none": "its light checks did not start, although they start by themselves once Review 1 of exactly this"
    " head stands without a defect; start none by hand, but read what holds them back (`github.get_checks`) and repair"
    " that cause",
    "checks_running": "a check of this head still has no result although it should have ended, so read it"
    " (`github.get_checks`) and start again what stands still",
    "heavy_runs": "Review 1 and the light checks are done, so start the heavy runs the repository's rules ask for at"
    " this head and enter their rows; one that already runs is only waited for",
    "heavy_rows": "a row of its heavy runs is missing, did not pass or is not judged yet, so read which one: repair the"
    " cause of a red one and enter the row of a new run, enter a missing one, and only wait for a judgement that is"
    " pending",
    "merge_state": "GitHub named no merge state for this head, so read it (`github.get_pull_request`) and go on",
    "draft": "it is still a draft, so meet what its Ready still needs and set it Ready",
    "release": "only its merge is open, so read which condition of it is not met yet and meet it",
    "merge": "it is Ready and not merged, so read which condition of the merge is not met yet and meet it",
}
"""The next step of an order in words (`agent_hub.openpulls.wakes.STEPS`, `hub.core_pull_order.next_step`)."""


Hold = Sequence[str | None]
"""The condition that holds a merge: its kind and the code of what was found (`agent_hub.mergepolicy.tree.held`)."""


def _next(next_step: str | None, hold: Hold | None = None) -> str:
    """The sentence that names the next step; none for an order without one (`wakes.UNKNOWN`) or with a word of a later
    release. Where only the merge is open (`HELD`) it names the condition `hold` that holds it."""
    words = NEXT.get(next_step or "")
    if words is None:
        return ""
    named = [f"`{word}`" for word in hold or () if word is not None] if next_step in HELD else []
    held = f" The condition that holds it: {', '.join(named)}." if named else ""
    return f"Its next step: {words}.{held}\n"


def _work(
    review2_model: str | None,
    close: str = CLOSE,
    *,
    records: bool = False,
    next_step: str | None = None,
    hold: Hold | None = None,
) -> str:
    """What the session does now: the next step of the pull request (`_next`) and on to its finished state, or, for an
    order of a head whose Review 2 names another model (`agent_hub.openpulls.store.review2_due`, ADR-1882 decision 8),
    run Review 2 again with the model the hub decides for the base - its comment posted, or with `records` (the switch
    `records_decide`, docs/platform/pull-request-records.md, "When the comments end") its record given with
    `review.verdict`. A step that comes before Review 2 (`BEFORE_REVIEW2`: a red check, a heavy run that is due) is
    named first, and Review 2 runs at the head that follows from it. `close` says how it closes one that is no longer
    wanted."""
    if review2_model is None:
        return (
            f"{_next(next_step, hold)}"
            "Continue it now to its finished state as the repository's rules say: fix what is open, run its reviews,"
            f" get its checks green and leave it ready for the merge; when it is no longer wanted, {close}.\n"
        )
    earlier = next_step in BEFORE_REVIEW2
    run = (
        "Do that step now, and then each other one that comes before Review 2. Only then run Review 2 again, for"
        " exactly the head the pull request has by then"
        if earlier
        else "Run Review 2 again for exactly this head now"
    )
    return (
        f"{_next(next_step) if earlier else ''}"
        "Its Review 2 of this head names another model than the one the platform now requires for Review 2 into its"
        f" base, `{review2_model}`, so the merge refuses it, also when this task finished its reviews (ADR-1882).\n"
        f"{run}: a review subagent started with the model_id `{review2_model}`"
        f" and the profile `review`, {RECORD_GIVEN if records else COMMENT_POSTED}; then leave the"
        f" pull request ready for the merge. When it is no longer wanted, {close}.\n"
    )


LEFT_BY_HUB = (
    "The working mode coordinator of this task is off: no job of the hub follows for its pull requests any more, so you"
    " lead this one yourself, also the steps a job before said the hub decides. First read what is there already: the"
    " reviews and checks of this head, and your running subagents and operations.\n"
)
"""What the notice of a task whose mode `coordinator` was switched off adds (ADR-1517, amendment of 2026-12-31)."""
COMMENT_POSTED = "its comment posted for this head as the repository's rules say"
RECORD_GIVEN = "its review record given with review.verdict for this head and no review comment posted"
"""How the new Review 2 of an order is given (`_work`): as a comment, or while the record decides as its record."""


def text(
    kind: str,
    repo: str,
    number: int,
    head_sha: str,
    review2_model: str | None = None,
    *,
    records: bool = False,
    recorded: bool = False,
    refused: Sequence[tuple[str, str]] = (),
    left: bool = False,
    next_step: str | None = None,
    hold: Hold | None = None,
) -> str:
    """The prompt of an order (module docstring): what is open, that the hub no longer leads it (`left`,
    `LEFT_BY_HUB`), the rows the hub refuses (`ignores.told`), what the session does (`_work`; `next_step` the word of
    the order's next step, `hold` the condition that holds a merge that is all that is open, with `records` the review
    is a record), and that it waits for no person (`ALONE`); with
    `recorded` (the switches `pull_records_notice` and `records_decide`) the session closes one with its notice record
    instead of a note."""
    review2_next = review2_model is not None and next_step not in BEFORE_REVIEW2
    waits = "it needs a new Review 2" if review2_next else "no session works on it"
    opened = f"Pull request {repo}#{number} (head {head_sha[:12]}) of this task is open and {waits}."
    restarted = (
        " The platform started this session for it, also when the task was closed or its last session had ended."
        if kind == "start"
        else ""
    )
    close = CLOSE_RECORDED if recorded else CLOSE
    return (
        f"{opened}{restarted}\n"
        f"{LEFT_BY_HUB if left else ''}"
        f"{ignores.told(refused)}"
        f"{_work(review2_model, close, records=records, next_step=next_step, hold=hold)}"
        f"{ALONE}"
        "A refused subagent or work VM start is no reason to stop or to ask a person: ask again later and go on with"
        " what does not need it.\n"
        f"{RULE}"
    )


def conflicts(pulls: Sequence[tuple[str, int, str]], *, recorded: bool = False) -> str:
    """The one prompt of several open pull requests of a task, `(repository, number, head)`, whose next step is the
    conflict with their base (`_merged`)."""
    named = ", ".join(f"{repo}#{number} (head {head_sha[:12]})" for repo, number, head_sha in pulls)
    return (
        f"{len(pulls)} pull requests of this task are open and no session works on them: {named}.\n"
        "The next step of each: it is in conflict with its base, so take the base in, resolve the conflict and push.\n"
        "Continue each of them now to its finished state as the repository's rules say; when one is no longer wanted,"
        f" {CLOSE_RECORDED if recorded else CLOSE}.\n"
        f"{ALONE}"
        f"{RULE}"
    )


_WIDTH = 12
"""The columns of `_OPEN` a notice is made of; the rest is what `_holding` asks with."""


def _holding(connection: Any, rows: Sequence[Sequence[Any]], now: datetime, *, decides: bool) -> list[Sequence[Any]]:
    """The rows of `_OPEN` whose order still holds: an order that keeps a step only while the guard would give it now
    (`agent_hub.openpulls.store.on_offer`), every other one as it was ordered."""
    from agent_hub.openpulls import store  # noqa: PLC0415 - the guard's decision reaches the areas that read this one

    offered = []
    for row in rows:
        order, _kind, session, number, head, repo, model, _coordinated, word = row[:9]
        ordered_at, repo_id, task, pull_id, org, base = row[_WIDTH:]
        if word is not None:
            place = (repo_id, int(number), org, str(repo), str(head), False, task, pull_id, str(base))
            pull = store.Pull(*place, decides=decides, own=True)
            offered.append(store.Offered(order, session, pull, str(word), model, ordered_at))
    asked = {one.order for one in offered}
    standing = store.on_offer(connection, offered, now)
    return [row for row in rows if row[0] not in asked or row[0] in standing]


def listed(connection: Any, device: UUID, limit: int, switches: Switches, now: datetime) -> list[dict[str, Any]]:
    """At most `limit` notices the device is to hand now (module docstring), the oldest first; none while the switch
    is off or for a `limit` below one."""
    if limit < 1 or not switches.enabled(OPEN_PULL_GUARD):
        return []
    records = switches.enabled(RECORDS_DECIDE)
    rows = _holding(connection, connection.execute(_OPEN, (device, limit)).fetchall(), now, decides=records)
    # `records_decide` acts only on a coordinated repository (`agent_hub.features.RECORDS_DECIDE`)
    deciding = kinds.decides(switches, "notice")
    found = [
        {
            "id": str(order),
            "kind": KIND,
            "session_id": str(session),
            "prompt_id": str(prompt_id(order, session)),
            "text": text(
                kind,
                str(repo),
                int(number),
                str(head),
                None if model is None else str(model),
                records=records,
                recorded=deciding and coordinated is True,
                refused=ignores.refused(rows_kept),
                left=left is True,
                next_step=next_step,
                hold=hold,
            ),
            "line": LINE,
            "covers": [str(order), *(str(UUID(mark)) for mark in ignores.marks(ignores.refused(rows_kept)))],
        }
        for order, kind, session, number, head, repo, model, coordinated, next_step, rows_kept, hold, left in (
            row[:_WIDTH] for row in rows
        )
    ]
    # a session's conflict that keeps a prompt of its own shares the place of the others: whole notices are cut here
    return _merged(found, rows, recorded=deciding)[:limit]


COVERED_MAX = 100
"""The orders one notice covers at most, the bound of `covers` in the contract (device-notices.response.json); a
session with more conflicts gets the rest with the next prompt."""


def _merged(found: list[dict[str, Any]], rows: Sequence[Sequence[Any]], *, recorded: bool) -> list[dict[str, Any]]:
    """The notices `found` of the orders `rows`, with those of one session that only name a conflict as one prompt in
    the place of the oldest (module docstring). One that says more - a new session, a Review 2 of another model, a
    refused row, that the hub stopped leading - keeps a prompt of its own."""
    groups: dict[UUID, list[int]] = {}
    for place, row in enumerate(rows):
        plain = row[1] == "notice" and row[8] == CONFLICT and row[6] is None and row[11] is not True
        if plain and not ignores.refused(row[9]):
            groups.setdefault(row[2], []).append(place)
    gone: set[int] = set()
    for places in groups.values():
        if len(places) < 2:
            continue
        several = [rows[place] for place in places[:COVERED_MAX]]
        found[places[0]] |= {
            "text": conflicts(
                [(str(row[5]), int(row[3]), str(row[4])) for row in several],
                recorded=recorded and all(row[7] is True for row in several),
            ),
            "covers": [str(row[0]) for row in several],
        }
        gone.update(places[1:])
    return [notice for place, notice in enumerate(found) if place not in gone]


def _delivered(connection: Any, statement: str, key: UUID, session: UUID, device: UUID) -> bool:
    """Whether the order `key` of the outcome (`_HANDED` or `_HANDED_LOCKED`) is delivered; `404 not_found` when it is
    not of the session and device or its session is no longer its open task's newest main session."""
    handed = connection.execute(statement, (key, session, device)).fetchone()
    if handed is None:
        raise HubError("not_found")
    return bool(handed[0])


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the order `key` handed to `session` (module docstring)."""
    if covers[:1] != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    if _delivered(connection, _HANDED, key, session, device):
        unchanged()  # a repeated report of a delivered order
        return {"state": "delivered"}
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    if _delivered(connection, _HANDED_LOCKED, key, session, device):
        unchanged()  # a report of the same order that took the row first has delivered it
        return {"state": "delivered"}
    # the order's row is held and undelivered (`_HANDED_LOCKED`): the update finds it
    others: list[UUID] = []
    if covers[1:]:
        others = [row[0] for row in connection.execute(_COVERED, (covers[1:], session)).fetchall()]
    named = sorted({mark.hex for mark in covers[1:] if mark not in others}) or None
    delivered = connection.execute(_DELIVER, (now, device, key, named, [key, *others])).fetchall()
    append_audits(
        connection,
        [
            AuditRow(
                at=now,
                actor_kind="device",
                actor_id=device,
                action=AUDIT,
                result="ok",
                org_id=org_id,
                wg_id=wg_id,
                task_id=task_id,
                session_id=session,
                device_id=device,
                target_kind="task",
                target_id=str(task_id),
                detail={"pull_id": str(pull_id), "number": int(number), "step": "delivered"},
            )
            for org_id, wg_id, task_id, pull_id, number in delivered
        ],
    )
    return {"state": "delivered"}
