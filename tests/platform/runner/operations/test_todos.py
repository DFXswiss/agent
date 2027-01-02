"""U-RUN-operations: the to-do operations of a session (pull-request-records.md, "The to-do list of a task"; the
hub's switch `task_todos`) through the real pipeline with the contract-checking hub: checked, registered with their
clear field `task_todo` (the text of `task.todo_add` stays in the sealed params), and `succeeded` with the hub's
answer or `failed` with its error; a session never drops a to-do; `task.complete` carries the empty field only to a hub
that takes it and fails while the hub answers open to-dos."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.operations import register
from agent_runner.operations.executors import EXECUTORS, TODO_MESSAGES
from agent_runner.orgs.db import session as store_session
from agent_runner.queries import todo_words, todos
from agent_runner.queries.device_api import HUB_INVALID, HUB_UNAVAILABLE
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..reconcile.rig import DEVICE, Rig, pid, seal
from .kit import ORG, TASK, WG, run, setup

TODO = "01930000-0000-7000-8000-0000000000dd"
HEAD = "a" * 40
SHOWN = {
    "id": TODO,
    "task_id": "01930000-0000-7000-8000-0000000000ee",
    "position": 1,
    "origin": "session",
    "record_id": None,
    "finding_position": None,
    "pull": None,
    "session_id": "01930000-0000-7000-8000-0000000000ff",
    "created_by": None,
    "created_at": "2026-12-23T10:00:00.000Z",
    "state": "open",
    "state_at": "2026-12-23T10:00:00.000Z",
    "done": None,
    "dropped_by": None,
}
DONE_PARAMS = {"todo_id": TODO, "repo": "example-org/example-repo", "number": 42, "head_sha": HEAD}


@pytest.mark.parametrize(
    ("op_type", "params", "expected", "answer"),
    [
        ("task.todo_list", {}, {}, {"todos": [], "next_after": None, "open_todos": 0}),
        ("task.todo_list", {"after": 50}, {"after": 50}, {"todos": [], "next_after": None, "open_todos": 0}),
        ("task.todo_add", {"text": "Add the missing test"}, {}, {"todo": SHOWN, "open_todos": 1}),
        ("task.todo_done", DONE_PARAMS, DONE_PARAMS, {"todo": SHOWN, "open_todos": 0}),
    ],
)
def test_the_clear_field_of_each_type_and_the_hubs_answer(
    rig: Rig, op_type: str, params: dict[str, Any], expected: dict[str, Any], answer: dict[str, Any]
) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "todo": answer})
        op = await kit_.run(sid, op_type, params)
        (registration,) = kit_.hub.requests
        assert registration["task_todo"] == expected
        # the text never reaches the hub in plaintext
        assert "missing test" not in str({k: v for k, v in registration.items() if k != "params_event"})
        assert (op.state, op.result) == ("succeeded", answer)

    run(rig, body)


VERDICT = "01930000-0000-7000-8000-0000000000d1"
ELSEWHERE = "01930000-0000-7000-8000-0000000000d2"
RECORD = "01930000-0000-7000-8000-0000000000d3"
ORDERED = "01930000-0000-7000-8000-0000000000d4"
OTHER = "01930000-0000-7000-8000-0000000000d5"
FOREIGN = "01930000-0000-7000-8000-0000000000d6"


def _todo(position: int, origin: str, **fields: Any) -> dict[str, Any]:
    return {**SHOWN, "id": f"01930000-0000-7000-8000-{position:012d}", "position": position, "origin": origin, **fields}


def _review(position: int, finding: int, record: str) -> dict[str, Any]:
    pull = {"repo": "example-org/example-repo", "number": 42}
    return _todo(position, "review", record_id=record, finding_position=finding, pull=pull)


def _sealed(
    env: Any, seq: int, ref: str, kind: str, body: dict[str, Any], *, author: str = DEVICE, **seals: Any
) -> str:
    """An event of the session's task, published at the hub; its ID."""
    event = seal(env.world.orgs[ORG], author, kind, label=f"{ref}/{seq}", body=body, ref=ref, task=TASK, **seals)
    env.world.add_event(WG, seq, event)
    return str(event["header"]["id"])


def _params(env: Any, seq: int, ref: str, op_type: str, params: dict[str, Any]) -> str:
    return _sealed(env, seq, ref, "operation.params", {"operation_id": ref, "type": op_type, "params": params})


def _texts(op: Any) -> list[tuple[str, str]]:
    return [(todo["text"], todo["text_state"]) for todo in op.result["todos"]]


def test_a_list_carries_the_text_of_every_todo_and_never_null(rig: Rig) -> None:
    """Each origin: a session's, a person's and an order's to-do, a review's with the words of its finding and with
    none (the verdict's summary), one whose verdict stands in another workgroup, one the hub names no verdict for, and
    one without an event. The hub is asked with `texts`, and `review_texts` does not reach the session."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.pipeline.env.desired = {"limits": {"api": register.TODO_TEXTS_API}}
        session, person, gone = _todo(1, "session"), _todo(2, "person"), _todo(8, "session")
        ordered = _todo(3, "order")
        _params(env, 101, session["id"], "task.todo_add", {"text": "A session's."})
        _sealed(env, 102, person["id"], "task.todo", {"text": "A person's."}, author="alice")
        named = _sealed(env, 103, ordered["id"], "task.todo", {"text": "The order's."}, author="alice")
        _sealed(env, 104, ordered["id"], "task.todo", {"text": "Later."}, author="alice")
        ordered |= {"text_event_id": named, "created_by": pid("alice")}
        findings = [{"class": "task_todo", "text": "The empty list has no test."}, {"class": "task_todo"}]
        verdict = {"number": 42, "summary": "Two to-dos.", "record": {"findings": findings}}
        _params(env, 105, VERDICT, "review.verdict", verdict)
        reviews = [_review(4, 1, RECORD), _review(5, 2, RECORD), _review(6, 1, OTHER), _review(7, 1, ORDERED)]
        place = {"operation_id": VERDICT, "wg_id": WG, "task_id": TASK}
        texts = {RECORD: place, OTHER: {**place, "operation_id": ELSEWHERE, "wg_id": FOREIGN}}
        listed = [session, person, ordered, *reviews, gone]
        answer = {"todos": listed, "next_after": 8, "open_todos": 8, "review_texts": texts}
        kit_.hub.decisions.append({"state": "accepted", "todo": answer})
        op = await kit_.run(await kit_.session(), "task.todo_list", {})
        assert kit_.hub.requests[0]["task_todo"] == {"texts": True}
        assert op.state == "succeeded", op
        assert _texts(op) == [
            ("A session's.", "available"),
            ("A person's.", "available"),
            ("The order's.", "available"),
            ("The empty list has no test.", "available"),
            ("Two to-dos.", "review_summary"),
            (todo_words.SENTENCES["unreadable"], "unreadable"),
            (todo_words.SENTENCES["none"], "none"),
            (todo_words.SENTENCES["none"], "none"),
        ]
        assert op.result is not None
        assert (set(op.result), op.result["next_after"]) == ({"todos", "next_after", "open_todos"}, 8)

    run(rig, body)


def test_the_newest_event_counts_also_on_a_later_page(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The events of one to-do fill more than one page: each page is read, and the newest words are shown."""
    monkeypatch.setattr(todos, "EVENTS", 2)

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        todo = _todo(1, "person")
        for seq, text in enumerate(("One.", "Two.", "Three.", "Four.", "Five."), start=101):
            _sealed(env, seq, todo["id"], "task.todo", {"text": text}, author="alice")
        kit_.hub.decisions.append({"state": "accepted", "todo": {"todos": [todo], "next_after": None, "open_todos": 1}})
        op = await kit_.run(await kit_.session(), "task.todo_list", {})
        assert op.state == "succeeded", op
        assert _texts(op) == [("Five.", "available")]

    run(rig, body)


def test_a_session_that_reads_only_its_task_gets_no_words_of_another_one(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        profile = {"name": "own", "operations": ["task.todo_list"], "reads": "task"}
        async with store_session(env.pool) as conn:
            await conn.execute(
                "INSERT INTO runner.profile_state (id, section, received_at) VALUES (1, %s, now())"
                " ON CONFLICT (id) DO UPDATE SET section = EXCLUDED.section",
                (Jsonb({"api": 1, "sessions": {sid: profile}, "workgroups": {WG: {}}}),),
            )
        own = _todo(1, "session")
        _params(env, 101, own["id"], "task.todo_add", {"text": "Its own."})
        texts = {RECORD: {"operation_id": VERDICT, "wg_id": WG, "task_id": FOREIGN}}
        answer = {"todos": [own, _review(2, 1, RECORD)], "next_after": None, "open_todos": 2, "review_texts": texts}
        kit_.hub.decisions.append({"state": "accepted", "todo": answer})
        op = await kit_.run(sid, "task.todo_list", {})
        assert op.state == "succeeded", op
        assert _texts(op) == [("Its own.", "available"), (todo_words.SENTENCES["unreadable"], "unreadable")]

    run(rig, body)


def test_a_text_that_does_not_open_is_locked(rig: Rig) -> None:
    """An event sealed with a key this device does not hold: the to-do says so, the rest of the list is as always."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sealed, own = _todo(1, "person"), _todo(2, "person")
        _sealed(env, 101, sealed["id"], "task.todo", {"text": "Hidden."}, author="alice", key=b"k" * 32)
        _sealed(env, 102, own["id"], "task.todo", {"text": "Readable."}, author="alice")
        answer = {"todos": [sealed, own], "next_after": None, "open_todos": 2}
        kit_.hub.decisions.append({"state": "accepted", "todo": answer})
        op = await kit_.run(await kit_.session(), "task.todo_list", {})
        assert op.state == "succeeded", op
        assert _texts(op) == [(todo_words.SENTENCES["locked"], "locked"), ("Readable.", "available")]

    run(rig, body)


@pytest.mark.parametrize(
    ("served", "message"),
    [
        (HubRefusal(503, "unavailable"), HUB_UNAVAILABLE.message),
        (HubTransportError("connect"), HUB_UNAVAILABLE.message),
        ({"unknown": 1}, HUB_INVALID.message),
        ({"events": [], "more": True}, HUB_INVALID.message),
        (None, HUB_UNAVAILABLE.message),
    ],
    ids=["refused", "unreachable", "invalid", "more-without-an-event", "no-link"],
)
def test_a_failed_fetch_fails_the_list_and_never_reads_as_a_missing_text(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, served: Any, message: str
) -> None:
    """The hub refuses the event, cannot be reached, answers out of contract, or the device has no link (None): the
    operation fails `hub_unreachable` and may be asked again."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        original = env.hub.route

        def route(method: str, target: str, payload: Any) -> Any:
            if not target.startswith("/v1/device/pull"):
                return original(method, target, payload)
            if isinstance(served, Exception):
                raise served
            return 200, served

        env.hub.route = route
        if served is None:
            monkeypatch.setattr(todos, "runtime", lambda _context: None)
        answer = {"todos": [_todo(1, "person")], "next_after": None, "open_todos": 1}
        kit_.hub.decisions.append({"state": "accepted", "todo": answer})
        op = await kit_.run(await kit_.session(), "task.todo_list", {})
        assert (op.state, op.error_code) == ("failed", "hub_unreachable")
        assert (op.answer or {}).get("error", {}).get("message") == message

    run(rig, body)


def test_an_older_guest_gets_the_list_without_the_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A guest before `TODO_TEXTS` checks its answers against contracts without `text` and `text_state` and would refuse
    the whole list: `answer_for` leaves both out for it, and every other answer stays as it is."""
    changes = {"vm-old": [], "vm-new": [guest_features.TODO_TEXTS.name]}

    async def current_guest(_db: Any, vm_id: str, version: Any = guest_features.CURRENT) -> bool:
        return version != guest_features.TODO_TEXTS or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    result = {"todos": [{**SHOWN, "text": "Words.", "text_state": "available"}], "next_after": None, "open_todos": 1}
    answer = {"operation_id": TODO, "status": "succeeded", "result": result}
    nothing: Any = None
    older = asyncio.run(guest_features.answer_for(nothing, "vm-old", answer, "task.todo_list"))
    assert older == {**answer, "result": {**result, "todos": [SHOWN]}}
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", answer, "task.todo_list")) == answer
    for other in ({"status": "pending"}, {"status": "succeeded", "result": {"todo": SHOWN, "open_todos": 1}}):
        assert guest_features.without_todo_texts(other) == other


def test_an_older_hub_is_not_asked_for_the_verdicts() -> None:
    older = {"limits": {"api": register.TODO_TEXTS_API - 1}}
    assert not register.hub_names_texts(older)
    assert register.hub_names_texts({"limits": {"api": register.TODO_TEXTS_API}})
    assert register.todo_fields("task.todo_list", {"after": 5}, complete=True) == {"task_todo": {"after": 5}}
    assert register.todo_fields("task.todo_add", {"text": "x"}, complete=True, texts=True) == {"task_todo": {}}


BOUND = 32 * 1024
"""The most bytes of a page, written out: a page of 49 KB was out of a session's reach (task 01a2c234)."""


def _bytes(result: Any) -> int:
    """The bytes of an answer with this result as a program may see it: JSON inside a JSON text."""
    answer = json.dumps({"operation_id": TODO, "result": result, "status": "succeeded"}, ensure_ascii=False)
    return len(json.dumps(answer, ensure_ascii=False).encode())


def test_a_list_of_the_reported_size_is_read_page_by_page_within_the_bound(rig: Rig) -> None:
    """50 to-dos of ten reviews whose findings name no words, about 3 KB each with the summary repeated - before the
    bound a page of 19 of them had 58 KB, as reported. Page by page every to-do comes once and in order, no page passes
    the bound, and a page shows each summary once: every further to-do names the one that holds it."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.pipeline.env.desired = {"limits": {"api": register.TODO_TEXTS_API}}
        listed: list[dict[str, Any]] = []
        texts, summaries = {}, {}
        for number in range(10):
            record = f"01930000-0000-7000-8000-00000000a{number:03d}"
            verdict = f"01930000-0000-7000-8000-00000000b{number:03d}"
            summaries[record] = f"Review {number}: für jeden Befund. " + "x" * 2400
            findings = [{"class": "task_todo"}] * 5
            params = {"number": 42, "summary": summaries[record], "record": {"findings": findings}}
            _params(env, 101 + number, verdict, "review.verdict", params)
            texts[record] = {"operation_id": verdict, "wg_id": WG, "task_id": TASK}
            listed += [_review(5 * number + finding, finding, record) for finding in range(1, 6)]
        sid = await kit_.session()
        after: int | None = 0
        pages: list[list[dict[str, Any]]] = []
        while after is not None:
            rest = [todo for todo in listed if todo["position"] > after]
            answer = {"todos": rest, "next_after": None, "open_todos": 50, "review_texts": texts}
            kit_.hub.decisions.append({"state": "accepted", "todo": answer})
            op = await kit_.run(sid, "task.todo_list", {"after": after})
            assert op.state == "succeeded", op
            assert op.result is not None
            assert _bytes(op.result) <= BOUND
            pages.append(op.result["todos"])
            after = op.result["next_after"]
        assert len(pages) > 1
        assert [todo["position"] for page in pages for todo in page] == list(range(1, 51))
        for page in pages:
            holders: dict[str, int] = {}
            for todo in page:
                assert todo["text_state"] == "review_summary"
                record = todo["record_id"]
                if record not in holders:
                    holders[record] = todo["position"]
                    assert todo["text"] == summaries[record]
                else:
                    assert todo["text"] == todo_words.SUMMARY_AT.format(position=holders[record])

    run(rig, body)


def test_a_long_page_ends_at_its_last_whole_todo_and_the_next_one_goes_on_there() -> None:
    long = [_todo(position, "review") | {"text": "x" * 4000} for position in range(1, 51)]
    first, following = todo_words.page(long, None)
    assert 1 < len(first) < 50
    assert following == first[-1]["position"]
    assert todo_words.page(long[:3], 3) == (long[:3], 3)


@pytest.mark.parametrize("text", ["x" * 300, '"\n' * 150, "\\" * 300, "ü" * 300])
def test_a_page_dense_in_escapes_stays_within_the_bound_as_a_program_sees_it(text: str) -> None:
    """The bound counts the answer as JSON inside a JSON text, where a quote or a backslash has four bytes: the second
    agent program cuts at 40,000 bytes of it, without a word. The page is filled: one to-do more would pass the bound."""
    listed = [_todo(position, "person") | {"text": text, "text_state": "available"} for position in range(1, 51)]
    shown, following = todo_words.page(listed, None)
    assert following == len(shown) < 50
    assert _bytes({"todos": shown, "next_after": following, "open_todos": 200}) <= BOUND
    more = {"todos": listed[: len(shown) + 1], "next_after": following, "open_todos": 200}
    assert _bytes(more) > BOUND - 200


def test_the_longest_todo_the_contract_allows_fits_a_page() -> None:
    """A text of 4,000 characters that JSON in JSON escapes with seven bytes each, every field filled: each has a page of its own
    within the bound, so the bound holds for every list and no text is ever cut."""
    repo = "o" * 39 + "/" + "r" * 100
    done = {"repo": repo, "number": 2**31 - 1, "head_sha": "a" * 64, "session_id": TODO, "by": TODO}
    filled = {"finding_position": 2**31 - 1, "pull": {"repo": repo, "number": 2**31 - 1}, "done": done}
    filled |= {"created_by": TODO, "dropped_by": TODO, "text_event_id": TODO, "text_state": "review_summary"}
    longest = [
        _todo(position, "review", record_id=record, **filled) | {"text": "\x01" * 4000}
        for position, record in ((1, RECORD), (2, OTHER))
    ]
    shown, following = todo_words.page(longest, None)
    assert (shown, following) == (longest[:1], 1)
    assert _bytes({"todos": shown, "next_after": 2**31 - 1, "open_todos": 200}) <= BOUND


@pytest.mark.parametrize(
    "reason", ["todo_state", "repo", "pull", "head", "first_refused", "open_todos_limit", "unknown_reason"]
)
def test_a_refused_work_fails_with_its_error_and_sentence(rig: Rig, reason: str) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "todo": {"error": "params_invalid", "reason": reason}})
        op = await kit_.run(sid, "task.todo_done", DONE_PARAMS)
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        message = (op.answer or {}).get("error", {}).get("message")
        assert message == TODO_MESSAGES.get(reason, "The operation failed with the code params_invalid.")

    run(rig, body)


def test_a_refused_add_answers_a_sentence_that_fits_an_add(rig: Rig) -> None:
    """A repeated `task.todo_add` whose first work was refused (`first_refused`): no to-do was made, so the sentence
    asks for the original work again with a new operation, never for a completion of a to-do."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        refused = {"error": "params_invalid", "reason": "first_refused"}
        kit_.hub.decisions.append({"state": "accepted", "todo": refused})
        op = await kit_.run(sid, "task.todo_add", {"text": "Add the missing test"})
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        message = str((op.answer or {}).get("error", {}).get("message"))
        assert message == TODO_MESSAGES["first_refused"]
        assert "repeat the original work with a new operation" in message
        assert "still open" not in message
        assert "mark it done" not in message

    run(rig, body)


def test_an_accepted_answer_without_the_work_fails_upstream_error(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        op = await kit_.run(sid, "task.todo_add", {"text": "Something"})
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


def test_a_session_never_drops_a_todo(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted"})  # a hub that accepted it anyway is not trusted
        op = await kit_.run(sid, "task.todo_drop", {"todo_id": TODO})
        assert (op.state, op.error_code) == ("failed", "rights_denied")

    run(rig, body)


@pytest.mark.parametrize(
    ("op_type", "params"),
    [
        ("task.todo_add", {}),
        ("task.todo_add", {"text": ""}),
        ("task.todo_add", {"text": "x" * 301}),
        ("task.todo_list", {"after": -1}),
        ("task.todo_done", {"todo_id": TODO, "repo": "example-org/example-repo", "number": 42}),
        ("task.todo_done", {**DONE_PARAMS, "head_sha": "abc"}),
        ("task.todo_done", {**DONE_PARAMS, "repo": "no-slash"}),
        ("task.todo_drop", {"todo_id": "x"}),
    ],
)
def test_the_formal_checks(rig: Rig, op_type: str, params: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, op_type, params)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        (registration,) = kit_.hub.requests
        assert registration["local_check"] == "rejected"
        assert "task_todo" not in registration

    run(rig, body)


def test_task_complete_fails_while_the_hub_answers_open_todos(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        held = {"error": "params_invalid", "reason": "open_todos", "open_todos": 3}
        kit_.hub.decisions.append({"state": "accepted", "todo": held})
        op = await kit_.run(sid, "task.complete", {"result": "Done."})
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        assert "3 open to-dos" in str((op.answer or {}).get("error", {}).get("message"))

    run(rig, body)


def test_task_complete_carries_the_field_only_to_a_hub_that_takes_it() -> None:
    assert register.todo_fields("task.complete", {"result": "x"}, complete=True) == {"task_todo": {}}
    assert register.todo_fields("task.complete", {"result": "x"}, complete=False) == {}
    assert register.todo_fields("github.comment", {"body": "x"}, complete=True) == {}
    assert register.todo_fields("task.todo_add", {"text": "x"}, complete=False) == {"task_todo": {}}
    assert register.hub_takes_todos({"limits": {"api": register.TODO_HUB_API}})
    assert not register.hub_takes_todos({"limits": {"api": register.TODO_HUB_API - 1}})
    assert not register.hub_takes_todos({"limits": {"api": True}})
    assert not register.hub_takes_todos(None)


def test_the_decision_takes_the_answer_only_as_an_object() -> None:
    assert register.parse_decision({"state": "accepted", "todo": {"todos": []}}).todo == {"todos": []}
    assert register.parse_decision({"state": "accepted"}).todo is None
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "todo": ["x"]})
