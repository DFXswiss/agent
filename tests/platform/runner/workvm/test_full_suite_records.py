"""The hold of the full suite while the review records decide (pull request records, switch `records_decide`,
`workvm.full_suite`): `test.run` and `workvm_exec` read the hub's review facts of the bundled head
(`review_records.read`). With the switch off nothing is read from the hub and the Review 1 comment decides as before;
with it on only the hub's count of a defect-free Review 1 record of exactly that head lets the run start, a comment
without a record counts for nothing, and a failed read holds it with its reason. Each state with a head without a
record, a record of an earlier head and a hub out of reach. Against a migrated store (`kit.py`)."""

from __future__ import annotations

import functools
from collections.abc import Iterator, Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import review_records
from agent_runner.operations.extensions import CheckFailed
from agent_runner.sync.http import HubTransportError
from agent_runner.workvm import full_suite, op_prechecks
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import TASK, World, bundled, request, reviewed, session
from .test_full_suite import HEAD, NEWER, REPO, RUN, held, world

__all__ = ["world"]  # the fixture of the module it comes from
AT = "2026-12-23T10:00:00.000Z"
CLEAN = {"at": AT, "defects": 0, "model": None, "counts": True, "clean": True}
CONTEXT = SimpleNamespace(identity=None)


def answer(head: str, review1: Mapping[str, Any] | None = None) -> dict[str, Any]:
    pull = {"number": 7, "head_sha": head}
    return {"records": True, "head_sha": head, "pull": pull, "review1": review1, "review2": None}


class Hub:
    """The device's hub client: the answer per asked head, or an error to raise."""

    def __init__(self, answers: Mapping[str, Any] | Exception) -> None:
        self.answers = answers
        self.calls: list[str] = []

    async def request(self, method: str, target: str, _body: Any = None) -> Any:
        self.calls.append(f"{method} {target}")
        if isinstance(self.answers, Exception):
            raise self.answers
        return self.answers[target.partition("?")[0].rsplit("/", 1)[1]]


@pytest.fixture(autouse=True)
def switch_off() -> Iterator[None]:
    review_records.PUBLISHED[0] = False
    yield
    review_records.PUBLISHED[0] = False


def use(monkeypatch: pytest.MonkeyPatch, answers: Mapping[str, Any] | Exception, *, switch: bool) -> Hub:
    hub = Hub(answers)
    monkeypatch.setattr(review_records, "runtime", lambda _context: SimpleNamespace(client=hub))
    review_records.publish({"limits": {"records_decide": switch}})
    return hub


async def refusal(vms: WorkVms) -> str | None:
    reviews = functools.partial(review_records.read, CONTEXT)
    async with vms.deps.db.connection() as conn:
        return await full_suite.refusal(conn, TASK, RUN, "/root/pr", reviews=reviews)


def record_held(head: str = HEAD) -> str:
    return full_suite.HELD_RECORD.format(repo=REPO, head=head[:12])


def unread(why: str) -> str:
    return full_suite.UNREAD.format(repo=REPO, head=HEAD[:12], why=why)


SCENES: dict[str, Mapping[str, Any] | Exception] = {
    "no record": {HEAD: answer(HEAD)},
    "earlier head": {HEAD: answer(HEAD), NEWER: answer(NEWER, CLEAN)},
    "unreachable": HubTransportError("unreachable"),
}
"""A head without a record, a record of an earlier head (`NEWER` was bundled first) and a hub out of reach."""


@pytest.mark.parametrize("scene", list(SCENES))
def test_with_the_switch_off_the_comment_decides_as_before(
    world: World, monkeypatch: pytest.MonkeyPatch, scene: str
) -> None:
    hub = use(monkeypatch, SCENES[scene], switch=False)

    async def body(vms: WorkVms) -> list[str | None]:
        await bundled(vms, REPO, NEWER, at="2026-12-04T09:00:00Z")
        await bundled(vms, REPO, HEAD, at="2026-12-04T10:00:00Z")
        found = [await refusal(vms)]
        await reviewed(vms, REPO, HEAD)
        found.append(await refusal(vms))
        return found

    assert world.run(body) == [held(), None]
    assert hub.calls == []


@pytest.mark.parametrize(
    ("scene", "first"),
    [
        ("no record", record_held()),
        ("earlier head", record_held()),
        ("unreachable", unread(review_records.UNREACHABLE)),
    ],
)
def test_with_the_switch_on_a_comment_without_a_record_counts_for_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, scene: str, first: str
) -> None:
    hub = use(monkeypatch, SCENES[scene], switch=True)

    async def body(vms: WorkVms) -> list[str | None]:
        await bundled(vms, REPO, NEWER, at="2026-12-04T09:00:00Z")
        await bundled(vms, REPO, HEAD, at="2026-12-04T10:00:00Z")
        await reviewed(vms, REPO, HEAD)  # a clean Review 1 comment of the head
        return [await refusal(vms)]

    assert world.run(body) == [first]
    assert hub.calls == [f"GET /v1/device/core-reviews/{REPO}/{HEAD}"]


def test_with_the_switch_on_the_record_of_the_head_lets_the_run_start(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, {HEAD: answer(HEAD, CLEAN)}, switch=True)

    async def body(vms: WorkVms) -> list[str | None]:
        await bundled(vms, REPO, HEAD)
        return [await refusal(vms)]  # no comment at all

    assert world.run(body) == [None]
    use(monkeypatch, {HEAD: answer(HEAD, {**CLEAN, "defects": 2, "clean": False})}, switch=True)
    assert world.run(refusal) == record_held()


def test_a_repository_whose_comments_decide_keeps_the_comment(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, {HEAD: {"records": False, "reason": "not_core"}}, switch=True)

    async def body(vms: WorkVms) -> list[str | None]:
        await bundled(vms, REPO, HEAD)
        found = [await refusal(vms)]
        await reviewed(vms, REPO, HEAD)
        found.append(await refusal(vms))
        return found

    assert world.run(body) == [held(), None]


def test_every_message_fits_the_limit() -> None:
    long_repo = "o/" + "r" * 100
    for text in (full_suite.HELD_RECORD, full_suite.UNREAD):
        found = text.format(repo=long_repo, head=HEAD[:12], why=review_records.UNREACHABLE)
        assert len(found) <= full_suite.MESSAGE_LIMIT
        assert found.isascii()


def test_test_run_and_workvm_exec_read_the_hub(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both places that start a full suite hand the hub's facts to the hold: the pre-check of `test.run` with the
    request's context, `workvm_exec` with the manager's `review_facts`."""
    hub = use(monkeypatch, {HEAD: answer(HEAD)}, switch=True)

    async def body(vms: WorkVms) -> list[str]:
        await bundled(vms, REPO, HEAD)
        await reviewed(vms, REPO, HEAD)
        found: list[str] = []
        try:
            await op_prechecks.run_check(request(vms, {"kind": "custom", "command": RUN}))
        except CheckFailed as failed:
            found.append(str(failed.message))
        vms.deps.review_facts = functools.partial(review_records.read, CONTEXT)
        try:
            await vms._full_suite_hold(session(), RUN, "/root/pr")
        except CallFailed as failed:
            found.append(failed.message)
        return found

    assert world.run(body) == [record_held(), record_held()]
    assert len(hub.calls) == 2
