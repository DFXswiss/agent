"""The edges of ADR-455 in the agent tool that a real hub does not reach on purpose: values this user cannot open
(`fields_locked`), an older hub that refuses `imported`, the history's paging to its limit, two tasks holding one key
(a race of two writers), and the checks of the commands' functions that the argument parser already guards."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

import pytest

from agent_platform import (
    community,
    customfields,
    labels,
    sessions,
    taskhistory,
    taskimport,
    tasks,
    taskviews,
    tickets,
)
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.reader import Tail
from agent_runner.crypto.ids import uuid7
from agent_runner.sync.backoff import Backoff

ORG, WG, TOPIC, F1, F2, L1, L2, T1, T2 = (uuid7() for _ in range(9))


def _reason(error: pytest.ExceptionInfo[PlatformError]) -> object:
    return error.value.fields.get("reason")


class Hub:
    """An account whose `call` answers from a function."""

    origin = "https://hub.example"
    """The address the account signs in with: the origin of the tasks' links (`agent_platform.weblinks`)."""

    def __init__(self, answer: Any, user: str = "u1") -> None:
        self.answer = answer
        self.user_id = user
        self.calls: list[tuple[str, str]] = []

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path))
        found: dict[str, Any] = self.answer(method, path, body)
        return found

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def keys(self, _org: str) -> None:
        """No keys: the tests that read events open them themselves."""
        return None

    def fresh_reads(self) -> contextlib.AbstractContextManager[None]:
        """No read cache here: every read reaches the answer function."""
        return contextlib.nullcontext()

    def rate_refusals(self) -> contextlib.AbstractContextManager[None]:
        """No signed client here: every refusal of the answer function reaches the caller at once."""
        return contextlib.nullcontext()


def test_locked_values_are_never_overwritten() -> None:
    locked = customfields.Stored({}, [], locked=True)
    with pytest.raises(PlatformError) as error:
        tickets.custom_changes(None, ORG, TOPIC, locked, tickets.Ticket(labels=("x",)))  # type: ignore[arg-type]
    assert _reason(error) == "fields_locked"
    assert tickets.custom_changes(None, ORG, TOPIC, locked, tickets.Ticket()) is None  # type: ignore[arg-type]


def test_too_many_values_are_refused_before_anything_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task edit` checks the bounds of the new set (`VALUES_MAX` values, `LABELS_MAX` labels) in `custom_changes`,
    before the task's sealed and plaintext fields are written."""
    field = {"id": F1, "name": "Points", "type": "integer"}
    monkeypatch.setattr(customfields, "definitions", lambda *_args: {TOPIC: [field]})
    full = customfields.Stored({uuid7(): 1 for _ in range(customfields.VALUES_MAX)}, [])
    with pytest.raises(PlatformError) as error:
        tickets.custom_changes(None, ORG, TOPIC, full, tickets.Ticket(fields=("Points=1",)))  # type: ignore[arg-type]
    assert _reason(error) == "values_too_many"
    monkeypatch.setattr(labels, "labels", lambda *_args: {L1: {"name": "a", "archived": False}})
    crowded = customfields.Stored({}, [uuid7() for _ in range(customfields.LABELS_MAX)])
    with pytest.raises(PlatformError) as error:
        tickets.custom_changes(None, ORG, TOPIC, crowded, tickets.Ticket(labels=("a",)))  # type: ignore[arg-type]
    assert _reason(error) == "labels_too_many"


def test_an_older_hub_refuses_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tickets, "seal", lambda *_args, **_kwargs: {})

    def refuse(pointers: list[str]) -> Any:
        def answer(_method: str, _path: str, _body: object) -> dict[str, Any]:
            error = PlatformError("hub_refused", hub_error="request_invalid", status=400)
            error.detail = {"pointers": pointers}
            raise error

        return answer

    place = (ORG, WG, T1)
    with pytest.raises(PlatformError) as error:
        tickets.capture_request(Hub(refuse(["/imported"])), place, {"title": "T"}, {}, True)  # type: ignore[arg-type]
    assert _reason(error) == "hub_outdated"
    for pointers, imported in ((["/urgency"], True), (["/imported"], False)):
        with pytest.raises(PlatformError) as error:
            tickets.capture_request(Hub(refuse(pointers)), place, {"title": "T"}, {}, imported)  # type: ignore[arg-type]
        assert error.value.fields["hub_error"] == "request_invalid"


def _audit(seq: int) -> dict[str, Any]:
    return {
        "seq": seq,
        "at": f"2026-12-02T10:00:{seq % 60:02d}.000Z",
        "actor_kind": "user",
        "actor_id": "u1",
        "action": "task.fields",
        "result": "ok",
        "task_id": T1,
        "detail": {"status": "todo"},
    }


def test_the_history_pages_to_its_limit() -> None:
    def endless(_method: str, path: str, _body: object) -> dict[str, Any]:
        return {"rows": [_audit(len(hub.calls)), {**_audit(0), "task_id": T2}, {"seq": "x"}], "next_before": "c"}

    hub = Hub(endless)
    rows, complete, read_back_to = taskhistory.audit_rows(hub, ORG, T1)  # type: ignore[arg-type]
    assert (len(hub.calls), len(rows), complete) == (taskhistory.PAGES, taskhistory.PAGES, False)
    assert read_back_to == rows[0]["at"]
    assert "before=c" in hub.calls[1][1]
    assert "action=task&" in hub.calls[0][1]  # only the task's own actions, as the web asks
    # every row read was filtered out, but a further page exists: not complete (by the cursor, not by the rows)
    empty = Hub(lambda *_args: {"rows": [], "next_before": "c"})
    assert taskhistory.audit_rows(empty, ORG, T1) == ([], False, None)  # type: ignore[arg-type]
    done = Hub(lambda *_args: {"rows": [_audit(1)]})
    assert taskhistory.audit_rows(done, ORG, T1) == ([_audit(1)], True, None)  # type: ignore[arg-type]


class Known:
    """What `task import` checks rows against, without a hub."""

    def __init__(self, tasks: list[tuple[str, dict[str, Any], customfields.Stored]]) -> None:
        self.account = Hub(lambda *_args: {}, user="u1")
        self.org, self.wg, self.topic = ORG, WG, TOPIC
        self.fields = [
            {"id": F1, "name": "ID", "type": "text", "unique": True},
            {"id": F2, "name": "Code", "type": "text", "unique": True},
        ]
        self.by_id = {field["id"]: field for field in self.fields}
        self.people = {"u1": "Ada", "u2": "Sam", "u3": "Sam"}
        self.labels = {L1: {"name": "old", "color": None, "archived": True}}
        self.tasks = tasks
        self.meta: dict[str, dict[str, str]] = {}
        self.meta_locked: set[str] = set()
        self.from_import: set[str] = set()

    def imported(self, task: str) -> bool:
        return task in self.from_import


def test_import_rows_against_a_race() -> None:
    held = customfields.Stored({F1: "K-1", F2: "C-1"}, [])
    twice = Known(
        [
            (WG, {"task_id": T1, "status": "todo"}, held),
            (WG, {"task_id": T2, "status": "todo"}, held),
        ]
    )
    planned = _plan(twice, [{"ID": "k-1", "Code": "c-2", "title": "T"}])
    assert [error["reason"] for error in planned[0].errors] == ["key_ambiguous"]
    taken = Known([(WG, {"task_id": T1, "status": "todo"}, held)])
    planned = _plan(taken, [{"ID": "K-2", "Code": "C-1", "title": "T"}, {"ID": "K-1", "Code": "C-1", "title": "T"}])
    assert [error["reason"] for error in planned[0].errors] == ["unique_taken"]
    # the task the key finds may hold the other unique value itself; the file may not hold it twice
    assert [error["reason"] for error in planned[1].errors] == ["unique_duplicate"]
    # a task of the topic whose values cannot be opened may hold the key: the import fails before it writes
    locked = Known([(WG, {"task_id": T1, "status": "todo"}, customfields.Stored({}, [], locked=True))])
    # a task of the topic whose values cannot be opened may hold any unique text: each row with one is an error on
    # those columns, and the dry run still reports every row (`--apply` is refused with `rows_invalid`)
    planned = _plan(locked, [{"ID": "K-1", "Code": "C-1", "title": "T"}, {"ID": "K-2", "title": "U"}, {"title": "V"}])
    assert [(item.row, item.action) for item in planned] == [(1, "error"), (2, "error"), (3, "error")]
    assert [[(error["column"], error["reason"]) for error in item.errors] for item in planned] == [
        [("ID", "unique_unchecked"), ("Code", "unique_unchecked")],
        [("ID", "unique_unchecked")],
        [("ID", "key_empty")],  # a row without a unique value needs no check (it fails on its own: no key)
    ]
    # the key finds a task: in this workgroup an update, in another one an error
    found = customfields.Stored({F1: "K-1"}, [])
    here = _plan(Known([(WG, {"task_id": T1, "status": "todo"}, found)]), [{"ID": "K-1", "title": "New"}])
    assert (here[0].action, here[0].task_id, here[0].changes) == ("update", T1, ["title"])
    there = _plan(Known([(T2, {"task_id": T1, "status": "todo"}, found)]), [{"ID": "K-1", "title": "New"}])
    assert [error["reason"] for error in there[0].errors] == ["key_other_workgroup"]
    # an empty repository cell clears the repository and its organisation
    options = taskimport.Options()
    cleared = taskimport.parse_row(Known([]), 1, {"repo": " "}, {"repo": "repo"}, options)  # type: ignore[arg-type]
    assert cleared.meta == {"github_repo": "", "github_org": ""}
    # a new task needs a title
    untitled = _plan(Known([]), [{"ID": "K-5"}])
    assert [(error["column"], error["reason"]) for error in untitled[0].errors] == [("title", "title_missing")]


def test_import_compares_against_locked_values_and_meta() -> None:
    """A task found by its key whose values or sealed fields cannot be opened is never written over."""
    known = Known([])
    known.meta_locked = {T1}
    item = taskimport.Planned(1, meta={"title": "New"}, values={F2: "C-9"})
    taskimport.compare(known, item, ({"task_id": T1}, customfields.Stored({}, [], locked=True)))  # type: ignore[arg-type]
    assert [error["reason"] for error in item.errors] == ["fields_locked", "meta_locked"]
    plain = taskimport.Planned(2, plain={"urgency": "high"})
    taskimport.compare(known, plain, ({"task_id": T1}, customfields.EMPTY))  # type: ignore[arg-type]
    assert (plain.errors, plain.action) == ([], "update")  # no sealed field changes: the lock does not matter


def test_the_not_unique_hint_never_fails_show(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task show`, `edit` and `capture` answer `not_unique: null` when the check cannot be made (another task's values
    are locked, or a workgroup of the topic could not be read: `topic_scan` incomplete) - never a failure after the
    writes."""
    field = {"id": F1, "name": "ID", "type": "text", "unique": True}
    monkeypatch.setattr(customfields, "task_values", lambda *_a, **_k: {T1: customfields.Stored({F1: "K-1"}, [])})
    monkeypatch.setattr(customfields, "definitions", lambda *_args: {TOPIC: [field]})

    def hint(scanned: tuple[list[Any], bool]) -> list[object]:
        monkeypatch.setattr(customfields, "topic_scan", lambda *_args: scanned)
        shown = tickets.custom_view(None, ORG, WG, T1, TOPIC)  # type: ignore[arg-type]
        return [row["not_unique"] for row in shown["fields"]]

    locked = (WG, {"task_id": T2}, customfields.Stored({}, [], locked=True))
    assert hint(([locked], True)) == [None]
    # a workgroup that could not be read (unreadable, the hub's rate limit): the scan is incomplete, null
    assert hint(([(WG, {"task_id": T2}, customfields.Stored({F1: "K-1"}, []))], False)) == [None]
    assert hint(([(WG, {"task_id": T2}, customfields.EMPTY)], True)) == [False]
    assert hint(([(WG, {"task_id": T2}, customfields.Stored({F1: "K-1"}, []))], True)) == [True]


def test_moving_a_task_checks_its_unique_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """A task moved into a topic keeps its values: each unique text is checked against the tasks of that topic, and
    values that cannot be opened cannot be checked."""
    field = {"id": F1, "name": "ID", "type": "text", "unique": True}
    monkeypatch.setattr(customfields, "definitions", lambda *_args: {TOPIC: [field]})
    held = [(WG, {"task_id": T2}, customfields.Stored({F1: "k-1"}, []))]
    monkeypatch.setattr(customfields, "topic_tasks", lambda *_args: held)
    with pytest.raises(PlatformError) as error:
        tickets._check_moved(None, ORG, TOPIC, T1, customfields.Stored({F1: "K-1"}, []))  # type: ignore[arg-type]
    assert _reason(error) == "unique_taken"
    tickets._check_moved(None, ORG, TOPIC, T1, {F1: "K-2"})  # type: ignore[arg-type]
    with pytest.raises(PlatformError) as error:
        tickets._check_moved(None, ORG, TOPIC, T1, customfields.Stored({}, [], locked=True))  # type: ignore[arg-type]
    assert _reason(error) == "unique_unchecked"


def test_locked_values_move_into_a_topic_without_a_unique_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """Values this user cannot open block a move only into a topic with a unique text field: the target topic's fields
    are read first, and a topic without one (none at all, or only fields that are not unique) needs no check."""
    plain = {"id": F2, "name": "Note", "type": "text"}
    defined: dict[str, list[dict[str, Any]]] = {}
    monkeypatch.setattr(customfields, "definitions", lambda *_args: defined)

    def scanned(*_args: Any) -> Any:
        raise AssertionError("a topic without a unique field is not scanned")

    monkeypatch.setattr(customfields, "topic_tasks", scanned)
    locked = customfields.Stored({}, [], locked=True)
    tickets._check_moved(None, ORG, TOPIC, T1, locked)  # type: ignore[arg-type]
    defined[TOPIC] = [plain, {**plain, "id": F1, "name": "Old", "archived": True}]
    tickets._check_moved(None, ORG, TOPIC, T1, locked)  # type: ignore[arg-type]
    defined[TOPIC] = [plain, {"id": F1, "name": "ID", "type": "text", "unique": True}]
    with pytest.raises(PlatformError) as error:
        tickets._check_moved(None, ORG, TOPIC, T1, locked)  # type: ignore[arg-type]
    assert _reason(error) == "unique_unchecked"


def test_an_edit_keeps_a_concurrent_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task edit` reads the task's values again right before writing (past the command's read cache): a value or label
    another writer set since its first read stays, only the edit's `--field`, `--label` and `--unlabel` apply; values
    locked meanwhile are never overwritten (`fields_locked`)."""
    field = {"id": F1, "name": "Points", "type": "integer"}
    reads = [customfields.Stored({F1: 1}, [L1]), customfields.Stored({F1: 1, F2: "theirs"}, [L1, T2])]
    fresh: list[bool] = []

    class Reads(Hub):
        reading_fresh = False

        def fresh_reads(self) -> contextlib.AbstractContextManager[None]:
            @contextlib.contextmanager
            def marked() -> Iterator[None]:
                self.reading_fresh = True
                yield
                self.reading_fresh = False

            return marked()

    account = Reads(lambda *_args: {})

    def task_values(*_args: Any, **_kwargs: Any) -> dict[str, customfields.Stored]:
        fresh.append(account.reading_fresh)
        return {T1: reads[min(len(fresh), len(reads)) - 1]}

    written: list[tuple[dict[str, Any], list[str]]] = []
    monkeypatch.setattr(customfields, "task_values", task_values)
    monkeypatch.setattr(customfields, "definitions", lambda *_args: {TOPIC: [field]})
    monkeypatch.setattr(customfields, "write", lambda _a, _p, values, found: written.append((values, found)))
    monkeypatch.setattr(labels, "labels", lambda *_args: {L1: {"name": "old"}, L2: {"name": "new"}})
    monkeypatch.setattr(labels, "resolve", lambda _known, name, offered=False: {"old": L1, "new": L2}[name])
    monkeypatch.setattr(tickets, "_task_row", lambda _account, task: {"task_id": task, "wg_id": WG, "topic_id": TOPIC})
    monkeypatch.setattr(tickets, "find_org", lambda *_args: ORG)
    monkeypatch.setattr(tickets, "ticket_show", lambda _account, task, _row: {"task_id": task})
    edit = tickets.Ticket(fields=("Points=5",), labels=("new",), unlabels=("old",))
    assert tickets.task_edit(account, T1, edit) == {"task_id": T1}  # type: ignore[arg-type]
    assert fresh == [False, True]  # the first read within the command's cache, the second past it
    assert written == [({F1: 5, F2: "theirs"}, [T2, L2])]
    # a field cleared and no label named: the fresh labels stay as they are
    fresh.clear()
    tickets.task_edit(account, T1, tickets.Ticket(fields=("Points=",)))  # type: ignore[arg-type]
    assert written[-1] == ({F2: "theirs"}, [L1, T2])
    # values locked since the first read: refused, nothing written
    fresh.clear()
    reads[1] = customfields.Stored({}, [], locked=True)
    with pytest.raises(PlatformError) as error:
        tickets.task_edit(account, T1, edit)  # type: ignore[arg-type]
    assert (_reason(error), len(written)) == ("fields_locked", 2)
    # an edit that names nothing is refused before anything is read
    fresh.clear()
    with pytest.raises(PlatformError) as error:
        tickets.task_edit(account, T1, tickets.Ticket())  # type: ignore[arg-type]
    assert (error.value.code, fresh) == ("invalid_argument", [])


def test_an_import_update_keeps_a_concurrent_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """The update of `task import` reads the task's values again right before writing: a value another writer set
    since the plan stays, only the file's columns change; values locked meanwhile are never overwritten."""
    written: list[tuple[dict[str, Any], list[str]]] = []
    monkeypatch.setattr(
        customfields, "write", lambda _account, _place, values, labels: written.append((values, labels))
    )
    fresh = customfields.Stored({F1: "K-1", F2: "C-9", "extra": 3}, [L1])
    monkeypatch.setattr(customfields, "task_values", lambda *_args, **_kwargs: {T1: fresh})
    known = Known([(WG, {"task_id": T1, "status": "todo"}, customfields.Stored({F1: "K-1"}, []))])
    item = taskimport.Planned(1, values={F2: "C-2"}, task_id=T1, changes=["Code"], custom=True)
    taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert written == [({F1: "K-1", F2: "C-2", "extra": 3}, [L1])]
    cleared = taskimport.Planned(2, values={F2: None}, labels=["old"], task_id=T1, changes=["Code"], custom=True)
    taskimport._update(known, cleared, {"old": L1})  # type: ignore[arg-type]
    assert written[-1] == ({F1: "K-1", "extra": 3}, [L1])
    fresh = customfields.Stored({}, [], locked=True)
    with pytest.raises(PlatformError) as error:
        taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert _reason(error) == "fields_locked"
    assert len(written) == 2


def test_an_import_update_writes_the_values_before_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """As a new task: the values first, then the plain fields (a status `completed` closes the task)."""
    order: list[str] = []
    monkeypatch.setattr(customfields, "write", lambda *_args: order.append("task.fields"))
    monkeypatch.setattr(customfields, "task_values", lambda *_args, **_kwargs: {T1: customfields.EMPTY})
    monkeypatch.setattr(tickets, "answered_task", lambda *_args: {})
    known = Known([])

    def answer(method: str, path: str, _body: object) -> dict[str, Any]:
        order.append(f"{method} {path}")
        return {}

    known.account = Hub(answer)
    item = taskimport.Planned(
        1, values={F1: "K-1"}, plain={"status": "completed"}, task_id=T1, custom=True, plain_changes=["status"]
    )
    taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert order == ["task.fields", f"PUT /v1/tasks/{T1}/fields"]
    # the values refused: the status stays as it was (the task is not closed without its values)
    order.clear()

    def refused(*_args: Any) -> None:
        raise _refusal(503)

    monkeypatch.setattr(customfields, "write", refused)
    with pytest.raises(PlatformError):
        taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert order == []


def test_a_capture_whose_values_fail_names_its_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task capture` creates the task first: when its values cannot be written, the refusal names the new task."""
    monkeypatch.setattr(tickets, "find_org", lambda *_args: ORG)
    monkeypatch.setattr(tickets, "_topic_choice", lambda *_args: TOPIC)
    monkeypatch.setattr(tickets, "custom_changes", lambda *_args: tickets.Custom({F1: "K-1"}, [], [], {}, {}, [], []))
    monkeypatch.setattr(tickets, "_check_unique", lambda *_args: None)
    captured: list[str] = []

    def capture(_account: Any, place: tuple[str, str, str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        captured.append(place[2])
        return {}

    monkeypatch.setattr(tickets, "capture_request", capture)

    def refused(*_args: Any) -> None:
        raise _refusal(503)

    monkeypatch.setattr(customfields, "write", refused)
    with pytest.raises(PlatformError) as error:
        tickets.task_capture(Hub(lambda *_args: {}), WG, tickets.Ticket(title="New", topic=TOPIC))  # type: ignore[arg-type]
    assert (error.value.fields["status"], error.value.fields["task_id"]) == (503, captured[0])
    # the values written, the not-unique scan of the answer fails (a workgroup the hub refuses to list): the capture
    # still succeeds, with the hint null
    writes: list[Any] = []
    monkeypatch.setattr(customfields, "write", lambda *args: writes.append(args))
    monkeypatch.setattr(tickets, "topics", lambda *_args: {})
    field = {"id": F1, "name": "ID", "type": "text", "unique": True}
    held = customfields.Stored({F1: "K-1"}, [])
    monkeypatch.setattr(customfields, "task_values", lambda *args, **_k: dict.fromkeys(args[3], held))
    monkeypatch.setattr(customfields, "definitions", lambda *_args: {TOPIC: [field]})
    monkeypatch.setattr(customfields, "_readable", lambda *_args: [WG])

    def unreachable(*_args: Any) -> Any:
        raise _refusal(429)

    monkeypatch.setattr(customfields, "_topic_wg", unreachable)
    made = tickets.task_capture(Hub(lambda *_args: {}), WG, tickets.Ticket(title="New", topic=TOPIC))  # type: ignore[arg-type]
    assert (made["task_id"], len(writes)) == (captured[-1], 1)
    assert [(row["name"], row["not_unique"]) for row in made["fields"]] == [("ID", None)]


def test_an_unverified_newest_set_refuses_the_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The re-read right before a write (`task edit`, the update of `task import`): a newest `task.fields` that does not
    verify locks the task (`fields_locked`, as the web) - never the older readable set written over; a bulk read (a
    list, a view) stays lenient and shows the older set."""
    older = {"task": T1, "body": {"values": {F1: "K-1"}, "labels": []}}
    unverified = {"task": T1, "bad": True}
    monkeypatch.setattr(customfields, "newest_events", lambda *_args, **_kwargs: Tail([older, unverified], None))
    monkeypatch.setattr(customfields, "open_item", lambda *args, **_kwargs: None if args[3].get("bad") else args[3])
    written: list[object] = []
    monkeypatch.setattr(customfields, "write", lambda *args: written.append(args))
    account = Hub(lambda *_args: {})
    assert customfields.task_values(account, ORG, WG, [T1], bulk=True) == {  # type: ignore[arg-type]
        T1: customfields.Stored({F1: "K-1"}, [])
    }
    custom = tickets.Custom({F2: "C-2"}, [], [], {F2: "C-2"}, {F2: "C-2"}, [], [])
    with pytest.raises(PlatformError) as error:
        tickets.write_fresh(account, (ORG, WG, T1), custom)  # type: ignore[arg-type]
    assert _reason(error) == "fields_locked"
    known = Known([(WG, {"task_id": T1, "status": "todo"}, customfields.Stored({F1: "K-1"}, []))])
    item = taskimport.Planned(1, values={F2: "C-2"}, task_id=T1, changes=["Code"], custom=True)
    with pytest.raises(PlatformError) as error:
        taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert _reason(error) == "fields_locked"
    assert written == []


def test_the_import_update_rereads_past_the_command_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task import` runs within the command's read cache (`Account.reading`): the re-read of the task's values right
    before the update still reaches the hub, so a value set since the plan's read is kept."""
    answers = [{F1: "K-1"}, {F1: "K-1", "extra": 3}]

    class Client:
        gets = 0

        def call(self, _method: str, _path: str, _body: object | None = None) -> dict[str, Any]:
            Client.gets += 1
            return {"values": answers[min(Client.gets, len(answers)) - 1]}

    account: Any = object.__new__(Account)
    account._reads = None
    account.client = Client()
    monkeypatch.setattr(
        customfields,
        "task_values",
        lambda acct, *_args, **_kwargs: {T1: customfields.Stored(acct.call("GET", f"/values/{T1}")["values"], [])},
    )
    written: list[dict[str, Any]] = []
    monkeypatch.setattr(customfields, "write", lambda _account, _place, values, _labels: written.append(values))
    known = Known([])
    known.account = account  # the real read cache
    item = taskimport.Planned(1, values={F2: "C-2"}, task_id=T1, changes=["Code"], custom=True)
    with account.cached_reads():
        customfields.task_values(account, ORG, WG, [T1])  # the plan's read, kept in the cache
        taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert Client.gets == 2
    assert written == [{F1: "K-1", "extra": 3, F2: "C-2"}]


def _refusal(status: int, retry_after: int | None = None) -> PlatformError:
    extra: dict[str, Any] = {} if retry_after is None else {"retry_after": retry_after}
    return PlatformError("hub_refused", hub_error="rate_limited", status=status, **extra)


def test_the_writes_of_an_import_are_repeated_on_429_and_5xx() -> None:
    """The client's shared rules: the hub's `retry_after` (capped), one refill of the hub's bucket after a `429`
    without it (`community.RETRY_FALLBACK_S`), the capped exponential backoff after a `5xx` (`Backoff`, no jitter
    here)."""
    steady = Backoff(jitter=0.0)
    assert taskimport.retry_wait(_refusal(429, 2), steady) == 2.0
    assert taskimport.retry_wait(_refusal(429, 600), steady) == steady.cap
    assert taskimport.retry_wait(_refusal(429), steady) == float(community.RETRY_FALLBACK_S)
    assert [taskimport.retry_wait(_refusal(503), steady) for _ in range(3)] == [1.0, 2.0, 4.0]
    assert taskimport.retry_wait(_refusal(400), steady) is None
    assert taskimport.retry_wait(PlatformError("hub_unreachable"), steady) is None
    waits: list[float] = []
    answers: list[Any] = [_refusal(429, 3), _refusal(502), _refusal(502), {"ok": True}, _refusal(502), {"ok": True}]

    def answer(*_args: object) -> dict[str, Any]:
        found = answers.pop(0)
        if isinstance(found, PlatformError):
            raise found
        return dict(found)

    hub = Hub(answer)
    retrying = taskimport.Retrying(hub, waits.append, Backoff(jitter=0.0))  # type: ignore[arg-type]
    assert retrying.call("POST", "/v1/tasks", {}) == {"ok": True}
    assert (waits, len(hub.calls), retrying.user_id) == ([3.0, 1.0, 2.0], 4, "u1")
    # a write that went through starts the backoff again
    assert retrying.call("POST", "/v1/tasks", {}) == {"ok": True}
    assert waits[3:] == [1.0]
    # bounded: after `RETRIES` repetitions the refusal stands; another refusal is never repeated
    answers[:] = [_refusal(503)] * (taskimport.RETRIES + 1)
    with pytest.raises(PlatformError) as error:
        retrying.call("POST", "/v1/tasks", {})
    assert (error.value.fields["status"], len(waits)) == (503, 4 + taskimport.RETRIES)
    answers[:] = [_refusal(409)]
    with pytest.raises(PlatformError):
        retrying.call("POST", "/v1/tasks", {})
    assert len(waits) == 4 + taskimport.RETRIES


def test_a_stopped_import_names_its_orphan_and_the_rows_done(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key's `task.fields` follows `POST /v1/tasks` as a second request: when it fails for good, the run stops with
    the task it created (`orphan_task_id`) and the rows already written; the next run completes that orphan."""
    monkeypatch.setattr(tickets, "capture_request", lambda *_args: {})
    writes: list[str] = []

    def write(_account: Any, place: tuple[str, str, str], values: Any, _labels: Any) -> None:
        if values.get(F1) == "K-2":
            raise _refusal(503)
        writes.append(place[2])

    monkeypatch.setattr(customfields, "write", write)
    known = Known([])
    rows = [
        taskimport.Planned(1, meta={"title": "One"}, values={F1: "K-1"}),
        taskimport.Planned(2, meta={"title": "Two"}, values={F1: "K-2"}),
        taskimport.Planned(3, meta={"title": "Three"}, values={F1: "K-3"}),
    ]
    with pytest.raises(PlatformError) as error:
        taskimport.write(known, rows, {})  # type: ignore[arg-type]
    fields = error.value.fields
    assert (error.value.code, fields["status"], fields["stopped_at_row"], fields["rows_done"]) == (
        "hub_refused",
        503,
        2,
        [1],
    )
    assert fields["orphan_task_id"] == rows[1].task_id
    assert writes == [rows[0].task_id]
    # an update that fails names no orphan
    monkeypatch.setattr(taskimport, "_update", lambda *_args: (_ for _ in ()).throw(_refusal(500)))
    with pytest.raises(PlatformError) as error:
        taskimport.write(known, [taskimport.Planned(4, action="update")], {})  # type: ignore[arg-type]
    assert "orphan_task_id" not in error.value.fields
    assert error.value.fields["rows_done"] == []
    # a capture refused for good (perhaps after an attempt that reached the hub) names the drawn ID as attempted only
    monkeypatch.setattr(tickets, "capture_request", lambda *_args: (_ for _ in ()).throw(_refusal(409)))
    refused = taskimport.Planned(5, meta={"title": "Five"})
    with pytest.raises(PlatformError) as error:
        taskimport.write(known, [refused], {})  # type: ignore[arg-type]
    assert error.value.fields["attempted_task_id"] == refused.task_id is not None
    assert "orphan_task_id" not in error.value.fields
    # the next run: the orphan (imported, no key value, the row's title) is found as if by its key
    orphan = str(rows[1].task_id)
    known = Known([(WG, {"task_id": orphan, "status": "todo"}, customfields.EMPTY)])
    known.meta = {orphan: {"title": "Two"}}
    known.from_import = {orphan}
    planned = _plan(known, [{"ID": "K-2", "title": "Two"}])
    assert (planned[0].action, planned[0].task_id, planned[0].changes) == ("update", orphan, ["ID"])
    # two rows of that title: the orphan is claimed once, the other row gets a task of its own
    pair = _plan(known, [{"ID": "K-2", "title": "Two"}, {"ID": "K-9", "title": "Two"}])
    assert [(item.action, item.task_id) for item in pair] == [("update", orphan), ("create", None)]
    # not imported, another title or a key value: no orphan, a new task
    changes: list[dict[str, Any]] = [{"from_import": set()}, {"meta": {orphan: {"title": "Other"}}}]
    for change in changes:
        other = Known([(WG, {"task_id": orphan, "status": "todo"}, customfields.EMPTY)])
        other.meta, other.from_import = {orphan: {"title": "Two"}}, {orphan}
        vars(other).update(change)
        assert _plan(other, [{"ID": "K-2", "title": "Two"}])[0].action == "create"
    # two orphans of one title: ambiguous
    twin = uuid7()
    two = Known([(WG, {"task_id": task, "status": "todo"}, customfields.EMPTY) for task in (orphan, twin)])
    two.meta, two.from_import = {orphan: {"title": "Two"}, twin: {"title": "Two"}}, {orphan, twin}
    assert [error["reason"] for error in _plan(two, [{"ID": "K-2", "title": "Two"}])[0].errors] == ["key_ambiguous"]
    # an orphan whose values cannot be opened is found too: the row is refused, never a second task of that title
    locked = Known([(WG, {"task_id": orphan, "status": "todo"}, customfields.Stored({}, [], locked=True))])
    locked.meta, locked.from_import = {orphan: {"title": "Two"}}, {orphan}
    refused_row = _plan(locked, [{"ID": "K-2", "title": "Two"}])[0]
    assert refused_row.task_id == orphan
    assert "fields_locked" in [error["reason"] for error in refused_row.errors]


def test_an_import_reads_whether_a_task_was_imported() -> None:
    rows: list[dict[str, Any]] = [
        {"action": "task.create", "detail": {"imported": True}},
        {"action": "task.create", "detail": "x"},
    ]
    known = object.__new__(taskimport.Known)
    known.org = ORG
    known.account = Hub(lambda *_args: {"rows": [rows[0]]})  # type: ignore[assignment]
    assert known.imported(T1)
    assert "action=task.create" in known.account.calls[0][1]  # type: ignore[attr-defined]
    known.account = Hub(lambda *_args: {"rows": rows[1:]})  # type: ignore[assignment]
    assert not known.imported(T1)
    known.account = Hub(lambda *_args: {"rows": [], "next_before": None})  # type: ignore[assignment]
    assert not known.imported(T1)


def test_an_import_reads_on_after_a_page_without_the_row() -> None:
    """A page without a row that names a next one is not the end: the row behind it decides, and a hub that names one
    page twice fails the command instead of answering "not imported"."""
    made = {"action": "task.create", "detail": {"imported": True}}
    pages: dict[str | None, dict[str, Any]] = {
        None: {"rows": [], "next_before": "c1"},
        "c1": {"rows": [], "next_before": "c2"},
        "c2": {"rows": [made], "next_before": "c3"},
    }

    def answer(_method: str, path: str, _body: object) -> dict[str, Any]:
        return pages[path.partition("&before=")[2] or None]

    known = object.__new__(taskimport.Known)
    known.org = ORG
    known.account = Hub(answer)  # type: ignore[assignment]
    assert known.imported(T1)
    assert len(known.account.calls) == 3  # type: ignore[attr-defined]
    pages["c2"] = {"rows": [], "next_before": None}
    assert not known.imported(T1)
    for cursor in ("c1", 7):
        pages["c2"] = {"rows": [], "next_before": cursor}
        with pytest.raises(PlatformError) as error:
            known.imported(T1)
        assert _reason(error) == "response_invalid"


def _meta_events(monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any] | None]) -> list[object]:
    """`scope_events` answers `events` (already opened: `open_item` passes them on); the writes are recorded."""
    monkeypatch.setattr(tickets, "scope_events", lambda *_args: events)
    monkeypatch.setattr(tickets, "open_item", lambda *args, **_kwargs: args[3])
    posted: list[object] = []
    monkeypatch.setattr(tickets, "post_event", lambda _account, event: posted.append(event))
    monkeypatch.setattr(taskimport, "post_event", lambda _account, event: posted.append(event))
    monkeypatch.setattr(tickets, "seal", lambda *args, **_kwargs: args[4])
    monkeypatch.setattr(taskimport, "seal", lambda *args, **_kwargs: args[4])
    return posted


def test_a_locked_meta_is_never_merged_over(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task edit` and the update of `task import` build a new `task.meta` on the task's own newest one: when that one
    cannot be opened they refuse (`meta_locked`) instead of merging over an older readable one."""
    older = {"task": T1, "body": {"title": "Old", "description": "Kept"}}
    events: list[dict[str, Any] | None] = [
        older,
        None,
        {"task": T1, "locked": True},
        {"task": T2, "body": {"title": "B"}},
    ]
    posted = _meta_events(monkeypatch, events)
    account = Hub(lambda *_args: {})
    found, locked = tickets.meta_state(account, ORG, WG)  # type: ignore[arg-type]
    assert (found, locked) == ({T1: {"title": "Old", "description": "Kept"}, T2: {"title": "B"}}, {T1})
    with pytest.raises(PlatformError) as error:
        tickets.editable_meta(account, ORG, WG, T1)  # type: ignore[arg-type]
    assert _reason(error) == "meta_locked"
    assert tickets.editable_meta(account, ORG, WG, T2) == {"title": "B"}  # type: ignore[arg-type]
    assert tickets.editable_meta(account, ORG, WG, F1) == {}  # type: ignore[arg-type]
    monkeypatch.setattr(tickets, "_task_row", lambda _account, task: {"task_id": task, "wg_id": WG})
    monkeypatch.setattr(tickets, "find_org", lambda *_args: ORG)
    with pytest.raises(PlatformError) as error:
        tickets.task_edit(account, T1, tickets.Ticket(title="New"))  # type: ignore[arg-type]
    assert _reason(error) == "meta_locked"
    known = Known([(WG, {"task_id": T1, "status": "todo"}, customfields.EMPTY)])
    item = taskimport.Planned(1, meta={"title": "New"}, task_id=T1, changes=["title"], meta_changes=["title"])
    with pytest.raises(PlatformError) as error:
        taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert _reason(error) == "meta_locked"
    assert posted == []  # nothing was written
    # a readable newest one: the new version keeps what it does not change
    events.append({"task": T1, "body": {"title": "Again"}})
    taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert posted == [{"title": "New", "description": "Kept"}]


def test_an_unverified_newest_meta_locks_an_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read for one task, a newest `task.meta` that does not verify (None) locks it (`meta_locked`, as the web's
    `readMeta`): `task edit` and the update of `task import` never build on the older readable one; a list of the
    workgroup stays lenient and shows the older fields."""
    events: list[dict[str, Any] | None] = [
        {"task": T1, "body": {"title": "Old", "description": "Kept"}},
        {"task": T2, "body": {"title": "B"}},
        None,  # T1's newest: it did not verify
    ]
    posted = _meta_events(monkeypatch, events)
    # the hub's filter `task=`: only T1's own events (the unverified one among them)
    monkeypatch.setattr(
        tickets,
        "scope_events",
        lambda _account, _scope, query: (
            [events[0], events[2]] if query.get("task") == T1 else [events[1]] if query.get("task") == T2 else events
        ),
    )
    account = Hub(lambda *_args: {})
    assert tickets.meta_state(account, ORG, WG) == (  # type: ignore[arg-type]
        {T1: {"title": "Old", "description": "Kept"}, T2: {"title": "B"}},
        set(),
    )
    assert tickets.meta_state(account, ORG, WG, T1)[1] == {T1}  # type: ignore[arg-type]
    with pytest.raises(PlatformError) as error:
        tickets.editable_meta(account, ORG, WG, T1)  # type: ignore[arg-type]
    assert _reason(error) == "meta_locked"
    assert tickets.editable_meta(account, ORG, WG, T2) == {"title": "B"}  # type: ignore[arg-type]
    monkeypatch.setattr(tickets, "_task_row", lambda _account, task: {"task_id": task, "wg_id": WG})
    monkeypatch.setattr(tickets, "find_org", lambda *_args: ORG)
    with pytest.raises(PlatformError) as error:
        tickets.task_edit(account, T1, tickets.Ticket(title="New"))  # type: ignore[arg-type]
    assert _reason(error) == "meta_locked"
    known = Known([(WG, {"task_id": T1, "status": "todo"}, customfields.EMPTY)])
    item = taskimport.Planned(1, meta={"title": "New"}, task_id=T1, changes=["title"], meta_changes=["title"])
    with pytest.raises(PlatformError) as error:
        taskimport._update(known, item, {})  # type: ignore[arg-type]
    assert _reason(error) == "meta_locked"
    assert posted == []


def _plan(known: Known, rows: list[dict[str, str]]) -> list[taskimport.Planned]:
    mapped = {"ID": f"field:{F1}", "Code": f"field:{F2}", "title": "title"}
    return taskimport.plan(known, rows, mapped, taskimport.Options(), F1)  # type: ignore[arg-type]


def test_a_file_imported_again_after_an_archive_is_unchanged() -> None:
    """The same file imported again after an option and a field were archived: the values the tasks hold stay
    (`unchanged`, nothing for `--apply` to refuse or write); a new value of either is still refused."""
    known = Known([])
    bug = {"id": "o1", "label": "Bug", "archived": True}
    single: dict[str, Any] = {"id": F2, "name": "Kind", "type": "single", "options": [bug]}
    areas = [{"id": "a1", "label": "Web"}, {"id": "a2", "label": "Hub"}]
    multi: dict[str, Any] = {"id": L1, "name": "Areas", "type": "multi", "archived": True, "options": areas}
    known.fields = [known.fields[0], single, multi]
    known.by_id = {field["id"]: field for field in known.fields}
    held = customfields.Stored({F1: "K-1", F2: "o1", L1: ["a2", "a1"]}, [])
    known.tasks = [(WG, {"task_id": T1, "status": "todo"}, held)]
    mapped = {"ID": f"field:{F1}", "Kind": f"field:{F2}", "Areas": f"field:{L1}"}
    rows = [{"ID": "K-1", "Kind": "Bug", "Areas": "Web; Hub"}, {"ID": "K-2", "Kind": "Bug", "Areas": "Web"}]
    planned = taskimport.plan(known, rows, mapped, taskimport.Options(), F1)  # type: ignore[arg-type]
    assert [(item.action, item.errors, item.changes) for item in planned[:1]] == [("unchanged", [], [])]
    # a new task cannot take an archived option or a value of an archived field
    assert [error["reason"] for error in planned[1].errors] == ["option_archived", "field_archived"]
    # a new value of the archived field or option on the task found is refused as before
    for cells, reason in (({"Kind": "Bug", "Areas": "Web"}, "field_archived"), ({"Kind": "Bug"}, None)):
        again = taskimport.plan(known, [{"ID": "K-1", **cells}], mapped, taskimport.Options(), F1)  # type: ignore[arg-type]
        assert [error["reason"] for error in again[0].errors] == ([reason] if reason else [])
    with pytest.raises(PlatformError) as error:
        customfields.parse_value(multi, "Web", ["a1", "a2"])
    assert _reason(error) == "field_archived"
    assert customfields.parse_value(multi, "Hub;Web", ["a1", "a2"]) == ["a1", "a2"]
    assert customfields.parse_value(multi, "", ["a1"]) is None  # clearing an archived field stays allowed


def test_a_title_longer_than_title_max_is_a_warning() -> None:
    """`--title-max N`: a title over N code points is the row's warning `title_long`, never an error; without the
    option no title warns."""
    known = Known([])
    rows = [{"ID": "K-1", "title": "x" * 31}, {"ID": "K-2", "title": " " + "ä" * 30 + " "}, {"ID": "K-3"}]
    mapped = {"ID": f"field:{F1}", "title": "title"}
    planned = taskimport.plan(known, rows, mapped, taskimport.Options(title_max=30), F1)  # type: ignore[arg-type]
    assert [item.warnings for item in planned] == [[{"column": "title", "reason": "title_long"}], [], []]
    assert [item.action for item in planned[:2]] == ["create", "create"]
    assert taskimport.report(planned[0], F1)["warnings"] == [{"column": "title", "reason": "title_long"}]
    plain = taskimport.plan(known, rows[:1], mapped, taskimport.Options(), F1)  # type: ignore[arg-type]
    assert plain[0].warnings == []
    assert taskimport.report(plain[0], F1)["warnings"] == []


def test_a_title_max_below_one_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """`--title-max 0` (or less) is refused before any row is read against the topic (`title_max_invalid`)."""
    monkeypatch.setattr(taskimport, "find_org", lambda *_args: ORG)
    monkeypatch.setattr(tickets, "topics", lambda *_args: {TOPIC: {}})
    path = tmp_path / "tasks.csv"
    path.write_text("title\nA\n", encoding="utf-8")
    for title_max in (0, -3):
        with pytest.raises(PlatformError) as error:
            taskimport.task_import(None, WG, TOPIC, str(path), taskimport.Options(title_max=title_max))  # type: ignore[arg-type]
        assert _reason(error) == "title_max_invalid"


def test_import_people_and_labels() -> None:
    known = Known([])
    assert taskimport.person(known, " ") is None  # type: ignore[arg-type]
    assert taskimport.person(known, "me") == "u1"  # type: ignore[arg-type]
    assert taskimport.person(known, "u2") == "u2"  # type: ignore[arg-type]
    assert taskimport.person(known, "Ada") == "u1"  # type: ignore[arg-type]
    for name, reason in (("Sam", "assignee_ambiguous"), ("ada", "assignee_unknown")):
        with pytest.raises(PlatformError) as error:
            taskimport.person(known, name)  # type: ignore[arg-type]
        assert _reason(error) == reason
    assert taskimport.label_names(known, "a; b;;", True) == ["a", "b"]  # type: ignore[arg-type]
    for text, create, reason in (("old", True, "label_archived"), ("new", False, "label_unknown")):
        with pytest.raises(PlatformError) as error:
            taskimport.label_names(known, text, create)  # type: ignore[arg-type]
        assert _reason(error) == reason
    with pytest.raises(PlatformError) as error:
        taskimport.label_names(known, ";".join(f"l{n}" for n in range(21)), True)  # type: ignore[arg-type]
    assert _reason(error) == "labels_too_many"
    # a label to be created whose name no label can have (over 50 characters): the dry run names it
    with pytest.raises(PlatformError) as error:
        taskimport.label_names(known, "x" * 51, True)  # type: ignore[arg-type]
    assert _reason(error) == "label_invalid"


def test_task_show_refuses_a_page_out_of_range() -> None:
    """`task show` (touched by ADR-455 for the fields and labels) refuses `--limit 0` and a negative `--before`
    before it asks the hub."""
    for limit, before in ((0, None), (5, -1)):
        with pytest.raises(PlatformError) as error:
            tasks.task_show(None, T1, limit, before)  # type: ignore[arg-type]
        assert error.value.code == "invalid_argument"


def test_row_filters_of_the_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = tickets.RowFilter(L1, {F1: {"min": 1}}, True)
    stored = customfields.Stored
    assert not rule.matches(stored({F1: 2}, []), True)  # without the label
    assert not rule.matches(stored({}, [L1], locked=True), True)  # values this user cannot open pass no field filter
    assert not rule.matches(stored({F1: 0}, [L1]), True)
    assert not rule.matches(stored({F1: 2}, [L1]), False)  # not "not unique"
    assert rule.matches(stored({F1: 2}, [L1]), True)
    asked: list[object] = []
    unique = [{"id": F1, "name": "ID", "type": "text", "unique": True}]

    def definitions(_account: Any, _org: str, topic: str | None = None) -> dict[str, Any]:
        asked.append(topic)
        return {str(topic): unique if topic == TOPIC else []}

    held = [("w", {"task_id": "x"}, stored({F1: "a"}, [])), ("w", {"task_id": "y"}, stored({F1: " A"}, []))]
    monkeypatch.setattr(customfields, "definitions", definitions)
    monkeypatch.setattr(customfields, "topic_scan", lambda _a, _o, topic: (held if topic == TOPIC else [], True))
    assert rule.doubled_tasks(None, ORG, [TOPIC, T2]) == {"x", "y"}  # type: ignore[arg-type]
    assert rule.doubled_tasks(None, ORG, [TOPIC]) == {"x", "y"}  # type: ignore[arg-type]
    assert asked == [TOPIC, T2]  # each topic read once
    assert rule.checked() == {"complete": True, "unchecked": 0}
    # a task whose values are locked is unknown, never "no value": it holds no value here, and is counted; a
    # workgroup that could not be read leaves the scan incomplete - neither fails
    locked = [*held, ("w", {"task_id": "z"}, stored({}, [], locked=True))]
    monkeypatch.setattr(customfields, "topic_scan", lambda *_args: (locked, False))
    other = tickets.RowFilter(None, {}, True)
    assert other.doubled_tasks(None, ORG, [TOPIC]) == {"x", "y"}  # type: ignore[arg-type]
    assert other.checked() == {"complete": False, "unchecked": 1}
    monkeypatch.setattr(customfields, "topic_scan", lambda *_args: (locked, True))
    only_locked = tickets.RowFilter(None, {}, True)
    only_locked.doubled_tasks(None, ORG, [TOPIC])  # type: ignore[arg-type]
    assert only_locked.checked() == {"complete": False, "unchecked": 1}


def test_the_not_unique_scan_never_fails_on_a_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """`topic_scan` (lists and views) leaves a workgroup it cannot read out and says so; `topic_tasks` (the check
    before a write) fails instead, so nothing is written unchecked."""
    monkeypatch.setattr(customfields, "_readable", lambda _account, _org: ["w1", "w2"])

    def per_wg(_account: Any, _org: str, wg: str, _topic: str) -> list[Any]:
        if wg == "w1":
            raise PlatformError("hub_refused", reason="unavailable")
        return [(wg, {"task_id": "b"}, customfields.EMPTY)]

    monkeypatch.setattr(customfields, "_topic_wg", per_wg)
    found = [("w2", {"task_id": "b"}, customfields.EMPTY)]
    assert customfields.topic_scan(None, ORG, TOPIC) == (found, False)  # type: ignore[arg-type]
    with pytest.raises(PlatformError):
        customfields.topic_tasks(None, ORG, TOPIC)  # type: ignore[arg-type]
    monkeypatch.setattr(customfields, "_readable", lambda _account, _org: ["w2"])
    assert customfields.topic_scan(None, ORG, TOPIC) == (found, True)  # type: ignore[arg-type]


def test_not_unique_of_a_view_says_how_far_it_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task view apply` with "not unique": the rows found, `complete` and `unchecked` over every organization."""
    unique = [{"id": F1, "name": "ID", "type": "text", "unique": True}]
    monkeypatch.setattr(customfields, "definitions", lambda _a, _o, topic=None: {str(topic): unique})
    stored = customfields.Stored
    scans = {
        ORG: ([("w", {"task_id": "x"}, stored({F1: "a"}, [])), ("w", {"task_id": "y"}, stored({F1: "A"}, []))], True),
        T2: ([("w", {"task_id": "z"}, stored({}, [], locked=True))], False),
    }
    monkeypatch.setattr(customfields, "topic_scan", lambda _a, org, _topic: scans[org])
    rows = [
        {"task_id": "x", "org_id": ORG, "topic_id": TOPIC},
        {"task_id": "y", "org_id": ORG, "topic_id": TOPIC},
        {"task_id": "z", "org_id": T2, "topic_id": TOPIC},
        {"task_id": "n", "org_id": ORG, "topic_id": None},
    ]
    kept, checked = taskviews.not_unique(None, rows)  # type: ignore[arg-type]
    assert [row["task_id"] for row in kept] == ["x", "y"]
    assert checked == {"complete": False, "unchecked": 1}
    kept, checked = taskviews.not_unique(None, rows[:2])  # type: ignore[arg-type]
    assert checked == {"complete": True, "unchecked": 0}


def test_the_topic_scan_pages_to_the_end() -> None:
    """The uniqueness check reads every task of the topic: no cut-off after `OVERVIEW_PAGES` pages, as the dashboard
    has; the dashboard keeps its bound."""
    pages = 25

    def answer(_method: str, path: str, _body: object) -> dict[str, Any]:
        page = len(hub.calls)
        rows = [{"task_id": f"t{page}", "wg_id": WG}, {"task_id": "foreign", "wg_id": T2}]
        return {"tasks": rows, "next_before": str(page) if page < pages else None}

    hub = Hub(answer)
    whole = sessions.Reading()
    rows = sessions.wg_tasks(hub, WG, None, {"topic": TOPIC}, pages=None, reading=whole)  # type: ignore[arg-type]
    assert (len(hub.calls), len(rows), whole) == (pages, pages, sessions.Reading(True, pages))
    assert "topic=" in hub.calls[0][1]
    assert "before=24" in hub.calls[-1][1]
    hub = Hub(answer)
    cut = sessions.Reading()
    assert len(sessions.wg_tasks(hub, WG, None, reading=cut)) == sessions.OVERVIEW_PAGES  # type: ignore[arg-type]
    # the hub named a further page: cut, by the cursor (the rows of another workgroup are not counted)
    assert cut == sessions.Reading(False, sessions.OVERVIEW_PAGES)
    hub = Hub(answer)
    assert len(sessions.wg_tasks(hub, WG, None, pages=2)) == 2  # type: ignore[arg-type]
    for query in (sessions.Dashboard(order="nope"), sessions.Dashboard(state="nope")):
        with pytest.raises(PlatformError) as error:
            sessions.task_overview(hub, query)  # type: ignore[arg-type]
        assert error.value.code == "invalid_argument"
    # the last allowed page is the hub's last one: complete
    hub = Hub(answer)
    exact = sessions.Reading()
    assert len(sessions.wg_tasks(hub, WG, None, pages=pages, reading=exact)) == pages  # type: ignore[arg-type]
    assert exact == sessions.Reading(True, pages)


def test_person_names_prefer_the_person_and_fall_back_to_its_agent() -> None:
    class Principal:
        def __init__(self, kind: str) -> None:
            self.kind = kind

    class State:
        def __init__(self) -> None:
            kinds = {"u1": "user", "a1": "agent", "a2": "agent", "d1": "device"}
            self.principals = {principal: Principal(kind) for principal, kind in kinds.items()}

        def acting(self, principal: str) -> str:
            return {"a1": "u1", "a2": "u2"}.get(principal, principal)

    class Directory:
        def __init__(self) -> None:
            self.state = State()
            self.members = {"u1": "Ada", "a1": "Ada's agent", "a2": "Bob", "d1": "Mac", "gone": "Old"}

        def org_log(self, _org: str) -> Directory:
            return self

        def names(self, _org: str) -> Directory:
            return self

    assert tickets.person_names(Directory(), ORG) == {"u1": "Ada", "u2": "Bob"}  # type: ignore[arg-type]


def test_a_reading_command_asks_each_source_once() -> None:
    """`Account.cached_reads`: a repeated `GET` is answered from its first answer (a copy), writes always go to the
    hub, and outside it every request goes to the hub."""
    asked: list[tuple[str, str]] = []

    class Client:
        def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
            asked.append((method, path))
            return {"rows": [len(asked)]}

    account = object.__new__(Account)
    account.client = Client()  # type: ignore[assignment]
    account._reads = None
    with account.cached_reads():
        first = account.call("GET", "/a")
        first["rows"].append("changed")
        assert account.call("GET", "/a") == {"rows": [1]}
        with account.cached_reads():  # nested: the same cache
            assert account.call("GET", "/a") == {"rows": [1]}
        account.call("POST", "/a", {})
        assert account.call("GET", "/a") == {"rows": [3]}  # a write empties the cache
    assert account._reads is None
    account.call("GET", "/a")
    assert asked == [("GET", "/a"), ("POST", "/a"), ("GET", "/a"), ("GET", "/a")]

    # a command's work run within the cache
    def work(acc: Account, _args: Any, _context: Any) -> dict[str, Any]:
        return {"same": acc.call("GET", "/b") == acc.call("GET", "/b")}

    assert Account.reading(work)(account, None, None) == {"same": True}
    assert asked.count(("GET", "/b")) == 1


def test_checks_the_parser_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PlatformError) as error:
        taskviews.view_save(None, ORG, "X", taskviews.ViewChange(mode="kanban"))  # type: ignore[arg-type]
    assert _reason(error) == "mode_invalid"
    for given, reason in (
        ({"state": "later"}, "state_invalid"),
        ({"search": "a\nb"}, "search_invalid"),
        ({"search": "x" * 201}, "search_invalid"),
    ):
        with pytest.raises(PlatformError) as error:
            taskviews.checked_filters(None, ORG, given)  # type: ignore[arg-type]
        assert _reason(error) == reason
    assert taskviews.checked_filters(None, ORG, {"title": "keys"}) == {}  # type: ignore[arg-type] # never written
    label = {"ref": L1, "author": "u1", "body": {"name": "a", "archived": False}}
    monkeypatch.setattr(labels, "_opened", lambda *_args: [label])
    with pytest.raises(PlatformError) as error:
        labels.label_edit(Account.__new__(Account), ORG, "a", color="teal")
    assert _reason(error) == "color_invalid"
