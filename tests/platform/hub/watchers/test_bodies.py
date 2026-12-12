"""U-HUB-watchers (ADR-906 sections 9 and 12; work package WM-16a): a seeded fuzz of every JSON body the package's
routes take - `PUT /v1/tasks/{task}/watch`, `POST /v1/tasks/{task}/watchers`, `POST /v1/tasks/{task}/mentions` and
`work_notifications` of `PUT /v1/me/settings` - and of their paths: each request is answered with one of the routes'
own answers or refusals, never with a failure of the hub (5xx)."""

from __future__ import annotations

from random import Random
from typing import Any

import pytest

from agent_hub.http import limits
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.watchers.support import capture, prompt
from tests.platform.hub.whiteboards.support import Board

FREE = {"extensions": {"contract": False}}
ATOMS: tuple[Any, ...] = (
    None, True, False, 0, -1, 2**63, 1.5, "", "x", "assigned", "status", "changed", "mentioned", "due", "ASSIGNED",
    "\x00", "\U0001f600", "0193a000-0000-7000-8000-0000000000b1", "0193a000-0000-4000-8000-0000000000b1", [], {},
)  # fmt: skip
KEYS = ("user_id", "event_id", "user_ids", "work_notifications", "source", "x", "assigned", "status", "changed")
ANSWERS = {200, 400, 403, 404, 413}


def _drawn(random: Random, people: list[Any], depth: int = 0) -> Any:
    choice = random.random()
    if depth > 3 or choice < 0.4:
        return random.choice((*ATOMS, *people))
    if choice < 0.6:
        return [_drawn(random, people, depth + 1) for _item in range(random.randint(0, 4))]
    return {random.choice(KEYS): _drawn(random, people, depth + 1) for _key in range(random.randint(0, 4))}


def test_a_body_of_any_shape_is_answered_by_the_route(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)
    scene = board.scene
    writer = scene.writer
    task = capture(board, writer)
    event = prompt(board, writer, task)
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
        path = random.choice([task, new_id(), "nope"])
        answers = [
            writer.browser.put(f"/v1/tasks/{path}/watch", json=drawn, **FREE),
            writer.browser.post(f"/v1/tasks/{path}/watchers", json=near["watchers"], **FREE),
            writer.browser.post(f"/v1/tasks/{path}/mentions", json=near["mentions"], **FREE),
            writer.browser.put("/v1/me/settings", json=near["settings"], **FREE),
            writer.browser.get(f"/v1/tasks/{path}/watchers", params={"limit": str(drawn)[:20]}, **FREE),
        ]
        for answer in answers:
            assert answer.status_code in ANSWERS, (answer.request.url, answer.text)
            if answer.status_code != 200:
                assert set(answer.json()) <= {"error", "detail"}, answer.text
            seen.add(answer.status_code)
    assert {200, 400, 404} <= seen
