"""The notes of tasks about a pull request: the operations `pull.note` and `pull.note_list` and the page of a pull
request (ADR-2925, 03-api.md sections 4.20 and 9).

A session that finds something about a pull request - its own task's or another one's - writes it to the hub instead of
a comment on GitHub. `hub.pull_note` keeps in the clear which pull request, the class (`CLASSES`), the head it refers
to, the author's session and task and the time; the note's ID is the operation's ID. The text stays sealed in the
operation's `operation.params` event of the author's workgroup: a member's browser and a session's device read that
event by the note's ID (`ref`) and open it; the hub never does.

Both types name `pull_note` (`PullNote`) in their registration. `refusal` decides before anything is written:

- `params_invalid` without the field or with fields of the other type;
- `not_found` for a pull request the hub keeps no row of (`place_of`): it is one of a listed and coordinated core
  repository (`hub.core_pull`), or, while the hub keeps the pull requests outside them (`agent_hub.records.outside.on`)
  and the organization does not list the repository at all, a row of `hub.pull_record_pull`.

The number of notes has no limit (KONZEPT A5): every read is a page of an index.

`write` stores the note and names the task it is told to: the one responsible for the pull request at that moment
(`core_pull.responsible_task`, or the task of the row of `hub.pull_record_pull`), none when there is none, when it is
the author's own task or when it is closed, since a closed task gets no notice. That task gets the note as a notice of
the platform (`agent_hub.notices.note`); the device of its newest main session gets the hint to fetch it after the
commit. A note of the class `merge_blocker` informs: it holds no merge, which only a review record does.

`page` reads the notes of a pull request, newest first by ID, in one range of an index. A caller of another workgroup
than the author's sees the clear facts and not the text, which its keys cannot open.

A comment on GitHub about such a pull request is refused: a `github.comment` whose registration names `plain_comment`
is `rejected` with the reason `note_instead` (`agent_hub.operations.review_records.decide_plain`, `kept`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, LiteralString
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.operations.types import PULL_NOTE, PULL_NOTE_LIST
from agent_hub.pulls.responsible import NOW
from agent_hub.records import outside, store
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
WRITE, LIST = PULL_NOTE, PULL_NOTE_LIST
TYPES = frozenset({WRITE, LIST})
CLASSES = ("merge_blocker", "task_todo", "hint", "measurement")
SESSION_PAGE = 10
"""The notes of one answer to a session, whose device fetches the sealed text of each."""
PAGE = 50
"""The most notes of one page of the pull request's page (`limit`); its card asks for fewer."""
TOTAL_MAX = 1000
"""The most notes `total` counts; a pull request with more has no total."""
NOTICE_HINT = "notice_now"
"""`agent_hub.notices.routes.NOTICE_HINT`, which imports this module (a test holds both equal)."""
REPO_RE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
SHA_RE = r"^[0-9a-f]{40}([0-9a-f]{24})?$"

CORE: LiteralString = (
    "SELECT r.id, p.head_sha, " + NOW + " FROM hub.core_repo r"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %s"
    " WHERE r.org_id = %s AND r.full_name = %s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The pull request of a listed and coordinated core repository: two rows by key."""
INSERT: LiteralString = (
    "INSERT INTO hub.pull_note (id, org_id, wg_id, repo_id, pull_id, number, class, head_sha, session_id, task_id, at,"
    " told_task_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_NOTE: LiteralString = "id, wg_id, number, class, head_sha, session_id, task_id, at, told_task_id"
KEPT: LiteralString = (
    f"SELECT {_NOTE}, COALESCE((SELECT r.full_name FROM hub.core_repo r WHERE r.id = pull_note.repo_id),"
    " (SELECT p.repo FROM hub.pull_record_pull p WHERE p.id = pull_note.pull_id)) FROM hub.pull_note WHERE id = %s"
)
"""A note by key and the `owner/name` of its pull request, by key as well."""
_NEWEST: LiteralString = " ORDER BY id DESC LIMIT %(size)s"
_BEFORE: LiteralString = " AND id < %(before)s"
_OF_CORE: LiteralString = f"SELECT {_NOTE} FROM hub.pull_note WHERE repo_id = %(place)s AND number = %(number)s"
_OF_OUTSIDE: LiteralString = f"SELECT {_NOTE} FROM hub.pull_note WHERE pull_id = %(place)s"
PAGES: dict[tuple[bool, bool], LiteralString] = {
    (False, False): _OF_CORE + _NEWEST,
    (False, True): _OF_CORE + _BEFORE + _NEWEST,
    (True, False): _OF_OUTSIDE + _NEWEST,
    (True, True): _OF_OUTSIDE + _BEFORE + _NEWEST,
}
"""A page by (outside the core repositories, after another page): one range of `pull_note_by_pull` or
`pull_note_outside_by_pull`."""
TOTALS: dict[bool, LiteralString] = {
    False: "SELECT count(*) FROM (SELECT 1 FROM hub.pull_note WHERE repo_id = %(place)s AND number = %(number)s"
    " LIMIT %(size)s) kept",
    True: "SELECT count(*) FROM (SELECT 1 FROM hub.pull_note WHERE pull_id = %(place)s LIMIT %(size)s) kept",
}
"""The number of notes by outside the core repositories: at most `TOTAL_MAX` + 1 entries of the same range."""
TOLD: LiteralString = (
    "SELECT (SELECT s.device_id FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) FROM hub.task t WHERE t.id = %s AND t.state <> 'closed'"
)
"""The device of the newest main session of the task to tell; no row for a closed one."""


class PullNote(Strict):
    """`pull_note` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    repo: Annotated[str, Field(pattern=REPO_RE, max_length=140)]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    cls: Literal["merge_blocker", "task_todo", "hint", "measurement"] | None = Field(default=None, alias="class")
    head_sha: Annotated[str, Field(pattern=SHA_RE)] | None = None
    before: Uuid7 | None = None

    def fits(self, operation_type: str) -> bool:
        """The fields are those of the type: a note has its class, a list neither class nor head."""
        if operation_type == WRITE:
            return self.cls is not None and self.before is None
        return self.cls is None and self.head_sha is None


@dataclass(frozen=True)
class Place:
    """A pull request the hub keeps: its row (`outside`: of `hub.pull_record_pull`), head and responsible task."""

    id: UUID
    outside: bool
    number: int
    head: str
    responsible: UUID | None


@dataclass(frozen=True)
class Note:
    """A row of `hub.pull_note`."""

    id: UUID
    wg: UUID
    number: int
    cls: str
    head: str
    session: UUID
    task: UUID
    at: datetime
    told: UUID | None

    def api(self) -> dict[str, Any]:
        """The note in an answer of the hub; its text is the event with `ref` = `id` of the workgroup `wg_id`."""
        return {
            "id": str(self.id),
            "wg_id": str(self.wg),
            "class": self.cls,
            "head_sha": self.head,
            "session_id": str(self.session),
            "task_id": str(self.task),
            "at": format_time(self.at),
        }


@dataclass(frozen=True)
class Page:
    """Notes of a pull request, newest first; `next` names the last one while there are more."""

    rows: list[Note]
    next: str | None

    def api(self) -> dict[str, Any]:
        return {"notes": [note.api() for note in self.rows], "next": self.next}


def kept(connection: Connection, org: UUID, full_name: str, number: int) -> Place | None:
    """The pull request of a listed and coordinated core repository of the organization (`CORE`), None without one: an
    issue's number is none."""
    row = connection.execute(CORE, (number, org, full_name.lower())).fetchone()
    return None if row is None else Place(row[0], outside=False, number=number, head=row[1], responsible=row[2])


def place_of(connection: Connection, org: UUID, full_name: str, number: int, *, beyond: bool) -> Place | None:
    """The pull request the hub keeps (module docstring), None for every other one; `beyond`: the hub keeps those
    outside the core repositories."""
    found = kept(connection, org, full_name, number)
    if found is not None or not beyond or outside.listed(connection, org, full_name) is not None:
        return found
    row = store.outside_of(connection, org, full_name.lower(), number)
    return None if row is None else Place(row.id, outside=True, number=number, head=row.head, responsible=row.task)


def refusal(
    connection: Connection, operation_type: str, request: PullNote | None, task: TaskRow, switches: Switches
) -> tuple[str, str] | None:
    """The refusal of a `pull.note` or `pull.note_list` (module docstring), None for one the hub accepts."""
    if request is None or not request.fits(operation_type):
        return "rejected", "params_invalid"
    beyond = outside.on(switches)
    if place_of(connection, task.org_id, request.repo, request.number, beyond=beyond) is None:
        return "rejected", "not_found"
    return None


def _required(connection: Connection, task: TaskRow, request: PullNote, switches: Switches) -> Place:
    found = place_of(connection, task.org_id, request.repo, request.number, beyond=outside.on(switches))
    if found is None:
        raise HubError("not_found")
    return found


def write(
    connection: Connection,
    task: TaskRow,
    request: PullNote,
    *,
    operation: UUID,
    session: UUID,
    now: datetime,
    effects: Effects,
    switches: Switches,
) -> dict[str, Any]:
    """Store the note of an accepted `pull.note` (module docstring; `refusal` passed before) and answer it."""
    place = _required(connection, task, request, switches)
    serving = None
    if place.responsible not in {None, task.id}:
        serving = connection.execute(TOLD, (place.responsible,)).fetchone()
    told = None if serving is None else place.responsible
    head = request.head_sha or place.head
    note = Note(operation, task.wg_id, place.number, str(request.cls), head, session, task.id, now, told)
    core, beyond = (None, place.id) if place.outside else (place.id, None)
    connection.execute(
        INSERT,
        (note.id, task.org_id, note.wg, core, beyond, note.number, note.cls, head, session, task.id, now, told),
    )
    if serving is not None and serving[0] is not None:
        effects.hint(serving[0], NOTICE_HINT, {})
    return _written(note)


def _written(note: Note) -> dict[str, Any]:
    return {"id": str(note.id), "class": note.cls, "head_sha": note.head, "told": note.told is not None}


def replayed(connection: Connection, task: TaskRow, request: PullNote, *, operation: UUID) -> dict[str, Any]:
    """The answer of a repeated registration of an accepted `pull.note`: the note as it was stored, writing nothing;
    `409 id_conflict` when the repetition names other content."""
    row = connection.execute(KEPT, (operation,)).fetchone()
    if row is None:
        raise HubError("id_conflict")
    *stored, repo = row
    note = Note(*stored)
    same = (note.task, str(repo).lower(), note.number, note.cls) == (
        task.id,
        request.repo.lower(),
        request.number,
        request.cls,
    )
    if not same or request.head_sha not in {None, note.head}:
        raise HubError("id_conflict")
    return _written(note)


def listed(connection: Connection, task: TaskRow, request: PullNote, *, switches: Switches) -> dict[str, Any]:
    """The answer of an accepted `pull.note_list`: the kept head of the pull request and a page of its notes, whose
    texts the session's device fetches and opens itself."""
    place = _required(connection, task, request, switches)
    before = None if request.before is None else UUID(request.before)
    return {"head_sha": place.head, **page(connection, place, before, size=SESSION_PAGE).api()}


def page(connection: Connection, place: Place, before: UUID | None, *, size: int = PAGE) -> Page:
    """At most `size` notes of the pull request, newest first, older than the note `before`."""
    params = {"place": place.id, "number": place.number, "size": size + 1, "before": before}
    rows = [Note(*row) for row in connection.execute(PAGES[place.outside, before is not None], params).fetchall()]
    shown = rows[:size]
    return Page(shown, str(shown[-1].id) if len(rows) > size else None)


def total(connection: Connection, place: Place) -> int | None:
    """The number of notes of the pull request, None beyond `TOTAL_MAX`."""
    params = {"place": place.id, "number": place.number, "size": TOTAL_MAX + 1}
    row = connection.execute(TOTALS[place.outside], params).fetchone()
    found = 0 if row is None else int(row[0])
    return found if found <= TOTAL_MAX else None
