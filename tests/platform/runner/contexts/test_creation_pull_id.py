"""ADR-695, addendum of 2026-12-31: the row of a creation or adoption of a core pull request names GitHub's ID of the
pull request (`pull.id`, from the result of `github.create_pull_request`), so the hub credits the creation only to that
incarnation of the repository; an older hub that refuses the field gets the row without it (`prlinks.send`)."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from agent_runner.contexts import involvement, prlinks
from agent_runner.sync.http import HubRefusal

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG
from .kit import ckit
from .test_involvement import BRANCH, REPO, op, pull

IDENT = 2614790123
"""GitHub's ID of the pull request the operation created (`agent_runner.github.pulls`)."""


def test_a_creation_of_a_core_pull_request_names_its_id(rig: Rig) -> None:
    """The creation's row carries the ID its result names; a result without one (a runner from before) and every other
    role carry none, and a row outside the hub's list stays opaque as before."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, [REPO.lower()]
        opened = await op(
            ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": 544, "id": IDENT}
        )
        older = await op(ck, "github.create_pull_request", {"repo": REPO, "head": "other"}, {"number": 545})
        commented = await op(ck, "github.comment", pull(body="x"))
        elsewhere = await op(
            ck, "github.create_pull_request", {"repo": "Owner/Other", "head": BRANCH}, {"number": 3, "id": IDENT + 1}
        )
        assert await involvement.round(ck.contexts) == 4
        assert ck.store.involved[opened]["pull"] == {"repo": REPO, "number": 544, "id": IDENT}
        assert ck.store.involved[older]["pull"] == {"repo": REPO, "number": 545}
        assert ck.store.involved[commented]["pull"] == {"repo": REPO, "number": 544}
        assert "pull" not in ck.store.involved[elsewhere]

    run(rig, body)


class OlderHub:
    """A hub from before the addendum: it refuses an unknown field of `pull` at `pointer`, as its handler names it."""

    def __init__(self, pointer: str) -> None:
        self.pointer = pointer
        self.sent: list[dict[str, Any]] = []

    async def request(self, method: str, target: str, body: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(body)
        if "id" in body.get("pull", {}):
            raise HubRefusal(400, "request_invalid", {"pointers": [self.pointer]})
        return {"replayed": False}


def send(hub: OlderHub, body: dict[str, Any]) -> None:
    asyncio.run(prlinks.send(cast(Any, type("Env", (), {"hub": hub})()), involvement.TARGET, body))


@pytest.mark.parametrize("pointer", ["/pull", "/pull/id"])
def test_an_older_hub_gets_the_row_without_the_id(pointer: str) -> None:
    hub = OlderHub(pointer)
    row = {"role": "created", "pull": {"repo": REPO, "number": 544, "id": IDENT}, "aliases": [{"epoch": 1}]}
    send(hub, row)
    assert hub.sent == [row, {**row, "pull": {"repo": REPO, "number": 544}}]


def test_a_refusal_at_another_pointer_is_not_sent_again_without_the_id() -> None:
    hub = OlderHub("/epoch")
    row = {"role": "created", "pull": {"repo": REPO, "number": 544, "id": IDENT}}
    with pytest.raises(HubRefusal):
        send(hub, row)
    assert hub.sent == [row]
