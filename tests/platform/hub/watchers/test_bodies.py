"""U-HUB-watchers (ADR-906 sections 9 and 12; work package WM-16a): a seeded fuzz of every input the package's routes
take - the JSON bodies of `PUT /v1/tasks/{task}/watch`, `POST /v1/tasks/{task}/watchers`, `POST
/v1/tasks/{task}/mentions` and `work_notifications` of `PUT /v1/me/settings`, the query parameters `before` and `limit`
of `GET /v1/tasks/{task}/watchers`, and the task ID in the path of all five routes, `DELETE …/watch` included -: each
request is answered with one of the routes' own answers or refusals, never with a failure of the hub (5xx). The list
cursor (`agent_hub.device.tasks.decode_cursor`, also of the lists of the base) is refused by its shape: a seeded fuzz of
JSON values as cursors, and the cursors that failed before, on the watcher list and on the notification list."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from random import Random
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.device.tasks import EPOCH, decode_cursor, encode_cursor
from agent_hub.errors import HubError
from agent_hub.http import limits
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.watchers.support import capture, prompt, watch
from tests.platform.hub.whiteboards.support import Board

FREE = {"extensions": {"contract": False}}
ATOMS: tuple[Any, ...] = (
    None, True, False, 0, -1, 2**63, 1.5, "", "x", "assigned", "status", "changed", "mentioned", "due", "ASSIGNED",
    "\x00", "\U0001f600", "0193a000-0000-7000-8000-0000000000b1", "0193a000-0000-4000-8000-0000000000b1", [], {},
)  # fmt: skip
KEYS = ("user_id", "event_id", "user_ids", "work_notifications", "source", "x", "assigned", "status", "changed")
CURSOR_KEYS = ("at", "id", "x")
ANSWERS = {200, 400, 403, 404, 413}
REFUSED_CURSOR = {"error": "request_invalid", "detail": {"pointers": ["/before"]}}


def _drawn(random: Random, people: list[Any], keys: tuple[str, ...] = KEYS, depth: int = 0) -> Any:
    choice = random.random()
    if depth > 3 or choice < 0.4:
        return random.choice((*ATOMS, *people))
    if choice < 0.6:
        return [_drawn(random, people, keys, depth + 1) for _item in range(random.randint(0, 4))]
    return {random.choice(keys): _drawn(random, people, keys, depth + 1) for _key in range(random.randint(0, 4))}


def _cursor(value: Any) -> str:
    return b64u_encode(json.dumps(value).encode())


def _cursors(random: Random, people: list[Any]) -> str:
    """A drawn cursor: a JSON value of any shape, near the hub's own form, or a text that is none."""
    choice = random.random()
    if choice < 0.5:
        return _cursor(_drawn(random, people, CURSOR_KEYS))
    if choice < 0.8:
        return _cursor({"at": random.choice((*ATOMS, 1, 10**20)), "id": random.choice((*ATOMS, *people))})
    return random.choice(("", "x", "=", "!!", "a" * 300, _cursor([[[[[[[[1]]]]]]]])))


def test_a_body_of_any_shape_is_answered_by_the_route(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)
    scene = board.scene
    writer = scene.writer
    task = capture(board, writer)
    event = prompt(board, writer, task)
    watch(scene.reader, task)
    people = [writer.id, scene.reader.id, scene.admin.id, scene.stranger.id, event, task]
    settings = {"model_access": "auto", "model_id": None, "locale": "en"}
    random = Random(916)
    seen: set[int] = set()
    for _round in range(150):
        drawn = _drawn(random, people)
        near = {
            "watchers": {"user_id": random.choice(people)} if random.random() < 0.5 else drawn,
            "mentions": (
                {
                    "event_id": random.choice([event, *people]),
                    "user_ids": [random.choice(people)] * random.randint(1, 3),
                }
                if random.random() < 0.5
                else drawn
            ),
            "settings": {**settings, "work_notifications": drawn},
        }
        path = random.choice([task, task, new_id(), "nope", task.upper(), "%00", str(drawn)[:40]])
        page: dict[str, str] = {}
        if random.random() < 0.7:
            page["limit"] = random.choice(("1", "2", "200", str(drawn)[:20]))
        if random.random() < 0.7:
            page["before"] = _cursors(random, people)
        answers = [
            writer.browser.put(f"/v1/tasks/{path}/watch", json=drawn, **FREE),
            writer.browser.delete(f"/v1/tasks/{path}/watch", **FREE),
            writer.browser.post(f"/v1/tasks/{path}/watchers", json=near["watchers"], **FREE),
            writer.browser.post(f"/v1/tasks/{path}/mentions", json=near["mentions"], **FREE),
            writer.browser.put("/v1/me/settings", json=near["settings"], **FREE),
            writer.browser.get(f"/v1/tasks/{path}/watchers", params=page, **FREE),
        ]
        for answer in answers:
            assert answer.status_code in ANSWERS, (answer.request.url, answer.text)
            if answer.status_code != 200:
                assert set(answer.json()) <= {"error", "detail"}, answer.text
            seen.add(answer.status_code)
    assert {200, 400, 404} <= seen


BROKEN = ({"at": 1, "id": [1]}, {"at": 1, "id": 5}, {"at": 1, "id": {}}, {"at": "1", "id": new_id()}, [1, 2], 7, None)
"""Cursors of the JSON shapes that ended in a failure of the hub before their shape was checked."""


def test_a_cursor_of_another_shape_is_refused_on_every_list(
    board: Board, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`400 request_invalid` at `/before`, on the watcher list and on the notification list of the base, which reads
    its cursor with the same function - and no error in the log."""
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)
    writer = board.scene.writer
    task = capture(board, writer)
    # a JSON text nested deeper than the JSON reader descends (a RecursionError, no ValueError) - within the 64 KiB a
    # query of the client holds - is refused by its length before it is read
    deep = b64u_encode(b"[" * 20_000 + b"]" * 20_000)
    with caplog.at_level(logging.ERROR):
        for cursor in (*map(_cursor, BROKEN), deep):
            for path in (f"/v1/tasks/{task}/watchers", "/v1/notifications"):
                answer = writer.browser.get(path, params={"before": cursor}, **FREE)
                assert (answer.status_code, answer.json()) == (400, REFUSED_CURSOR), (path, cursor)
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []
    # the hub's own cursor still pages
    own = encode_cursor(EPOCH, UUID(task))
    assert writer.browser.get(f"/v1/tasks/{task}/watchers", params={"before": own}).status_code == 200


def test_a_cursor_of_any_json_value_is_a_cursor_or_refused() -> None:
    """A seeded fuzz of `decode_cursor`: whatever JSON value a cursor carries, it is the hub's own cursor or
    `request_invalid` at `/before` - never another exception."""
    random = Random(123)
    people: list[Any] = [new_id(), str(UUID(int=0)), "0193A000-0000-7000-8000-0000000000B1"]
    refused: list[tuple[str, Any]] = []
    for _round in range(3000):
        text = _cursors(random, people)
        try:
            at, task = decode_cursor(text)
        except HubError as error:
            refused.append((error.code, error.detail))
            continue
        assert encode_cursor(at, task) == text
    assert set(map(repr, refused)) == {repr(("request_invalid", {"pointers": ["/before"]}))}
    # every cursor the hub writes is taken back
    for _round in range(200):
        at = EPOCH + timedelta(microseconds=random.randint(0, 2**53 - 1))
        task = UUID(new_id())
        assert decode_cursor(encode_cursor(at, task)) == (at, task)
