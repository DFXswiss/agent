"""The owner of a pull request another device's session created (`agent_runner.ci.links`, spec 16 section 18.6): the
hub's opaque link of the device's workgroups, opened with the workgroup key. Real PostgreSQL store (the device's scope
keys); the hub is an in-memory double that answers like `GET /v1/device/pr-links/{wg}/{epoch}/{tag}`."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.ci.area import Owner
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.links import DENIED_S, TARGET, HubPulls
from agent_runner.crypto import context as crypto
from agent_runner.orgs.keys import store_scope_key
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm.manager import WorkVms

from ..workvm.kit import World
from .kit import ORG, OTHER_SESSION, PR_SESSION, PR_TASK, REPO, WG

STORAGE = bytes(range(100, 132))
OLD_KEY, NEW_KEY, OTHER_KEY = bytes(range(32)), bytes(range(1, 33)), bytes(range(2, 34))
OTHER_ORG = "0193000c-0000-7000-8000-0000000000f1"
OTHER_WG = "0193000c-0000-7000-8000-0000000000f2"
PERSON = "0193000c-0000-7000-8000-0000000000f3"
AT = "2026-12-05T12:00:00.000Z"


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Any) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


class FakeHub:
    """The device route of the hub: one row per target, `404 not_found` for every other tag."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, object]] = {}
        self.calls: list[str] = []
        self.fail: list[Exception] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        assert (method, body) == ("GET", None)
        self.calls.append(target)
        if self.fail:
            raise self.fail.pop(0)
        if target not in self.rows:
            raise HubRefusal(404, "not_found")
        return dict(self.rows[target])

    def link(
        self,
        key: bytes,
        wg: str,
        epoch: int,
        *,
        number: int = 7,
        task: str = PR_TASK,
        session: str | None = PR_SESSION,
        origin: str | None = None,
        sealed_number: int | None = None,
        sealed: bool = True,
        adopted: bool = False,
        **row: object,
    ) -> str:
        """Store the row of pull request `number` as the hub keeps it; the target it answers under."""
        tag = crypto.pr_link_tag(crypto.pr_link_key(key), REPO, number)
        body = crypto.seal_pr_link(
            crypto.pr_link_body_key(key),
            wg_id=wg,
            epoch=epoch,
            tag=tag,
            task_id=task,
            origin=origin or (f"device:{session}" if session is not None else f"user:{PERSON}"),
            repo="Example-Org/Example-Repo",
            number=sealed_number or number,
            adopted=adopted,
        )
        target = TARGET.format(wg=wg, epoch=epoch, tag=tag)
        self.rows[target] = {
            "task_id": task,
            "session_id": session,
            "linked_by": None if session is not None else PERSON,
            "sealed": body if sealed else None,
            "created_at": AT,
            "outcome": None,
            "outcome_at": None,
            **row,
        }
        return target


class FakeBook:
    def __init__(self, *assignments: tuple[str, str]) -> None:
        self.found = list(assignments)

    def assignments(self) -> list[tuple[str, str]]:
        return list(self.found)


Body = Callable[[HubPulls, FakeHub, list[str]], Awaitable[None]]


def _run(world: World, body: Body, *assignments: tuple[str, str]) -> list[str]:
    logs: list[str] = []

    async def main(workvms: WorkVms) -> None:
        db = workvms.deps.db
        async with db.connection() as conn:
            for slot, key in (((WG, 1), OLD_KEY), ((WG, 2), NEW_KEY), ((OTHER_WG, 1), OTHER_KEY)):
                await store_scope_key(conn, STORAGE, ("wg", slot[0], slot[1]), key, source="package")
        hub = FakeHub()
        pulls = HubPulls(hub, db, STORAGE, FakeBook(*(assignments or ((ORG, WG), (OTHER_ORG, OTHER_WG)))), logs.append)
        await body(pulls, hub, logs)

    world.run(main)
    return logs


def test_a_link_of_another_devices_session_names_the_owner_once(world: World) -> None:
    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        target = hub.link(OLD_KEY, WG, 1)  # registered under the older epoch of the first workgroup
        owner = await pulls.find("example-org/EXAMPLE-repo", 7)
        assert owner == Owner(ORG, WG, PR_TASK, PR_SESSION)
        # newest epoch first: the tag of epoch 2 was asked (404) before the one of epoch 1
        assert hub.calls[0].startswith(f"/v1/device/pr-links/{WG}/2/")
        assert hub.calls[1] == target
        assert logs == [f"runner.ci pull_found source=hub task_id={PR_TASK} session_id={PR_SESSION}"]
        hub.calls.clear()
        assert await pulls.find(REPO, 7) == owner  # nothing is kept: the links are read anew
        assert target in hub.calls
        # the registering session seals the link again as adopted (a link sealed before CI-02): the next lookup sees it
        hub.link(OLD_KEY, WG, 1, adopted=True)
        assert await pulls.find(REPO, 7) is None
        assert logs[-1] == f"runner.ci pull_link_adopted wg_id={WG} epoch=1"
        other = hub.link(OTHER_KEY, OTHER_WG, 1, number=8)
        assert await pulls.find(REPO, 8) == Owner(OTHER_ORG, OTHER_WG, PR_TASK, PR_SESSION)
        assert hub.calls[-1] == other
        hub.calls.clear()
        assert await pulls.find(REPO, 9) is None  # no link anywhere: every workgroup and epoch asked, nothing kept
        assert len(hub.calls) == 3
        assert await pulls.find(REPO, 9) is None
        assert len(hub.calls) == 6
        assert not any(REPO in line for line in logs)

    _run(world, body)


def test_only_a_sealed_link_a_session_registered_counts(world: World) -> None:
    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        hub.link(NEW_KEY, WG, 2, number=1, session=None)  # a person linked it (D-12)
        hub.link(NEW_KEY, WG, 2, number=2, sealed=False)  # an older runner's link: no task is authenticated
        hub.link(NEW_KEY, WG, 2, number=3, origin=f"device:{PERSON}")  # the hub names another session
        hub.link(NEW_KEY, WG, 2, number=4, sealed_number=5)  # the body names another pull request than the tag
        hub.link(NEW_KEY, WG, 2, number=6, linked_by=PERSON)  # a row that names both origins
        hub.link(NEW_KEY, WG, 2, number=7, task_id=5)  # a row that does not fit
        for number in (1, 2, 3, 4, 6, 7):
            assert await pulls.find(REPO, number) is None, number
        refused = [line for line in logs if line.startswith("runner.ci pull_link_refused")]
        assert refused == [
            f"runner.ci pull_link_refused wg_id={WG} epoch=2 code=header_invalid",
            f"runner.ci pull_link_refused wg_id={WG} epoch=2 code=decrypt_failed",
            f"runner.ci pull_link_refused wg_id={WG} epoch=2 code=header_invalid",
        ]

    _run(world, body, (ORG, WG))


def test_an_adopted_pull_request_names_no_creator(world: World) -> None:
    """D-12: a link whose body is sealed as adopted (the session found the pull request open already) never counts."""

    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        hub.link(NEW_KEY, WG, 2, adopted=True)
        assert await pulls.find(REPO, 7) is None
        assert logs == [f"runner.ci pull_link_adopted wg_id={WG} epoch=2"]

    _run(world, body, (ORG, WG))


def test_the_newer_of_two_links_of_one_session_says_whether_it_created_the_pull_request(world: World) -> None:
    """A link registered before CI-02 carries no adopted mark; once the runner registered the pull request again as
    adopted under its then current epoch, the old link names no creator. The other way round the session's find was
    registered as adopted, the key rotated, and the find was decided to be the session's creation: the newer link names
    its creator, by whichever link the hub says that the session created the pull request."""

    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        hub.link(OLD_KEY, WG, 1, number=7)  # sealed as created before the update
        hub.link(NEW_KEY, WG, 2, number=7, adopted=True)  # registered again after it
        assert await pulls.find(REPO, 7) is None
        assert logs == [f"runner.ci pull_link_adopted wg_id={WG} epoch=2", "runner.ci pull_link_no_creator links=1"]
        logs.clear()
        for number, (first, second) in ((8, ("adopted", "created")), (9, ("created", "adopted"))):
            hub.link(OLD_KEY, WG, 1, number=number, adopted=True, opened_as=first)  # an undecided find
            hub.link(NEW_KEY, WG, 2, number=number, opened_as=second)  # decided after the rotation
            assert await pulls.find(REPO, number) == Owner(ORG, WG, PR_TASK, PR_SESSION)
        assert logs == 2 * [
            f"runner.ci pull_link_adopted wg_id={WG} epoch=1",
            f"runner.ci pull_found source=hub task_id={PR_TASK} session_id={PR_SESSION}",
        ]
        # what the hub says of the creation lifts no mark under the same or a newer key
        hub.link(OLD_KEY, WG, 1, number=10, opened_as="created")
        hub.link(NEW_KEY, WG, 2, number=10, adopted=True, opened_as="created")
        assert await pulls.find(REPO, 10) is None

    _run(world, body, (ORG, WG))


@pytest.mark.parametrize("says", ["adopted", "worked", None, "older hub"])
def test_later_work_on_an_adopted_pull_request_names_no_creator(world: World, says: str | None) -> None:
    """The session adopted the pull request, the key rotated, and its later work on it made a link under the new key,
    which is sealed without the mark: the session is no creator, whatever the hub knows of it."""

    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        said: dict[str, Any] = {} if says == "older hub" else {"opened_as": says}
        hub.link(OLD_KEY, WG, 1, adopted=True, **said)
        hub.link(NEW_KEY, WG, 2, **said)
        assert await pulls.find(REPO, 7) is None
        assert logs == [f"runner.ci pull_link_adopted wg_id={WG} epoch=1", "runner.ci pull_link_no_creator links=1"]

    _run(world, body, (ORG, WG))


@pytest.mark.parametrize(
    ("says", "counts"), [("created", True), (None, True), ("older hub", True), ("adopted", False), ("worked", False)]
)
def test_a_link_alone_names_its_creator_unless_the_hub_says_otherwise(
    world: World, says: str | None, *, counts: bool
) -> None:
    """The only link this device can read: a link sealed as adopted may lie under a key it does not hold."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        said: dict[str, Any] = {} if says == "older hub" else {"opened_as": says}
        hub.link(NEW_KEY, WG, 2, **said)
        # the creator's own link under the older key counts beside another session's later work
        hub.link(OLD_KEY, WG, 1, number=8, opened_as="created")
        hub.link(NEW_KEY, WG, 2, number=8, session=OTHER_SESSION, **said)
        assert await pulls.find(REPO, 7) == (Owner(ORG, WG, PR_TASK, PR_SESSION) if counts else None)
        assert await pulls.find(REPO, 8) == Owner(ORG, WG, PR_TASK, OTHER_SESSION if counts else PR_SESSION)

    _run(world, body, (ORG, WG))


@pytest.mark.parametrize("older_first", [True, False])
@pytest.mark.parametrize(("says", "counts"), [("created", True), (None, True), ("adopted", False), ("worked", False)])
def test_the_answers_of_two_hub_versions_are_read_together(
    world: World, says: str | None, *, counts: bool, older_first: bool
) -> None:
    """A rolling start: one of the session's two links is answered by a hub before `opened_as`. What the other answer
    says of the session holds for both, whichever comes first, and only a hub that knows nothing of it says nothing."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        answers: list[dict[str, Any]] = [{}, {"opened_as": says}]
        newest, oldest = answers if older_first else reversed(answers)
        hub.link(NEW_KEY, WG, 2, **newest)
        hub.link(OLD_KEY, WG, 1, **oldest)
        assert await pulls.find(REPO, 7) == (Owner(ORG, WG, PR_TASK, PR_SESSION) if counts else None)

    _run(world, body, (ORG, WG))


@pytest.mark.parametrize("older_first", [True, False])
@pytest.mark.parametrize(
    ("older", "newer", "counts"),
    [
        ("created", "adopted", None),  # the older hub may name the creation of an older pull request of the number
        ("created", "worked", None),
        ("created", "created", True),
        ("created", None, True),
        ("adopted", "created", True),
    ],
)
def test_a_hub_that_regards_the_pull_request_s_id_outweighs_one_that_does_not(
    world: World, older: str, newer: str | None, *, counts: bool | None, older_first: bool
) -> None:
    """A rolling start: the session's link sealed as adopted and its newer one are answered by two hub versions, of
    which only one says that it regards GitHub's ID of the pull request (`opened_as_by_id`). A creation it names
    counts, whichever link it is of; where it knows nothing of the session, the other's answer does. A creation only the
    other names against it (`counts` None) is undecided: the lookup is asked again, and once the newer hub answers both
    links, its answer decides."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        answers: list[dict[str, Any]] = [{"opened_as": older}, {"opened_as": newer, "opened_as_by_id": True}]
        newest, oldest = answers if older_first else reversed(answers)
        hub.link(NEW_KEY, WG, 2, **newest)
        hub.link(OLD_KEY, WG, 1, adopted=True, **oldest)
        if counts is None:
            with pytest.raises(LinkRefused, match="hub_unavailable"):
                await pulls.find(REPO, 7)
            hub.link(NEW_KEY, WG, 2, **answers[1])
            hub.link(OLD_KEY, WG, 1, adopted=True, **answers[1])
        assert await pulls.find(REPO, 7) == (Owner(ORG, WG, PR_TASK, PR_SESSION) if counts else None)

    _run(world, body, (ORG, WG))


def test_a_creation_two_hub_versions_disagree_on_waits_for_the_newer_one(world: World) -> None:
    """The session created the pull request and worked on it after a rotation; the hub does not know the two links as
    one pull request's. The older hub names the creation by the one link, the newer one the later work by the other:
    nothing is decided, not even for another session whose link says nothing, until the newer hub answers both. A
    creation of another session the newer hub names is the pull request's all the same."""

    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        sure: dict[str, Any] = {"opened_as_by_id": True}
        hub.link(OLD_KEY, WG, 1, opened_as="created")
        hub.link(NEW_KEY, WG, 2, opened_as="worked", **sure)
        with pytest.raises(LinkRefused, match="hub_unavailable"):
            await pulls.find(REPO, 7)
        assert logs == ["runner.ci pull_link_undecided"]
        hub.link(OTHER_KEY, OTHER_WG, 1, session=OTHER_SESSION, opened_as=None, **sure)
        with pytest.raises(LinkRefused, match="hub_unavailable"):
            await pulls.find(REPO, 7)
        hub.link(OTHER_KEY, OTHER_WG, 1, session=OTHER_SESSION, opened_as="created", **sure)
        assert await pulls.find(REPO, 7) == Owner(OTHER_ORG, OTHER_WG, PR_TASK, OTHER_SESSION)
        hub.rows.clear()
        hub.link(OLD_KEY, WG, 1, opened_as="created", **sure)
        hub.link(NEW_KEY, WG, 2, opened_as="worked", **sure)
        assert await pulls.find(REPO, 7) == Owner(ORG, WG, PR_TASK, PR_SESSION)

    _run(world, body)


@pytest.mark.parametrize("first", ["both hubs", "the newer hub"])
def test_a_lookup_only_older_hubs_answer_overrules_no_newer_one(world: World, first: str) -> None:
    """A rolling start: the newer hub said that the session only adopted the pull request, beside an older one or alone,
    and then only the older one answers, which takes the creation of an older pull request of the number for this one's.
    The same head stays undecided until the newer hub answers again; a promotion it names counts at once, and its denial
    ends after `DENIED_S`, where the hub was set back. Another pull request of the session is not touched."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        now = [0.0]
        pulls.clock = lambda: now[0]
        owner = Owner(ORG, WG, PR_TASK, PR_SESSION)
        older: dict[str, Any] = {"opened_as": "created"}
        newer: dict[str, Any] = {"opened_as": "adopted", "opened_as_by_id": True}

        def answers(adoption: dict[str, Any], work: dict[str, Any]) -> None:
            hub.link(OLD_KEY, WG, 1, adopted=True, **adoption)
            hub.link(NEW_KEY, WG, 2, **work)

        async def undecided() -> None:
            with pytest.raises(LinkRefused, match="hub_unavailable"):
                await pulls.find(REPO, 7)

        if first == "both hubs":
            answers(older, newer)
            await undecided()
        else:
            answers(newer, newer)
            assert await pulls.find(REPO, 7) is None
        answers(older, older)
        await undecided()
        hub.link(NEW_KEY, WG, 2, number=8, **older)
        assert await pulls.find(REPO, 8) == owner
        answers(newer, newer)
        assert await pulls.find(REPO, 7) is None
        answers(older, older)
        now[0] += DENIED_S - 1
        await undecided()
        now[0] += 1
        assert await pulls.find(REPO, 7) == owner
        answers(newer, newer)
        assert await pulls.find(REPO, 7) is None
        answers(older, {**newer, "opened_as": "created"})
        assert await pulls.find(REPO, 7) == owner
        answers(older, older)
        assert await pulls.find(REPO, 7) == owner

    _run(world, body, (ORG, WG))


def test_a_hub_before_the_field_overrules_no_newer_one(world: World) -> None:
    """The same with a hub that does not answer `opened_as` at all: the session only worked on the pull request by the
    newer hub's answer, so its link decides nothing where the older one answers, beside the newer one or alone."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        now = [0.0]
        pulls.clock = lambda: now[0]
        newer: dict[str, Any] = {"opened_as": "worked", "opened_as_by_id": True}
        hub.link(NEW_KEY, WG, 2, **newer)
        assert await pulls.find(REPO, 7) is None
        hub.link(NEW_KEY, WG, 2)
        with pytest.raises(LinkRefused, match="hub_unavailable"):
            await pulls.find(REPO, 7)
        hub.link(OLD_KEY, WG, 1, **newer)
        with pytest.raises(LinkRefused, match="hub_unavailable"):
            await pulls.find(REPO, 7)
        hub.link(NEW_KEY, WG, 2, **newer)
        assert await pulls.find(REPO, 7) is None
        hub.link(OLD_KEY, WG, 1)
        hub.link(NEW_KEY, WG, 2)
        now[0] += DENIED_S
        assert await pulls.find(REPO, 7) == Owner(ORG, WG, PR_TASK, PR_SESSION)

    _run(world, body, (ORG, WG))


def test_a_link_from_before_the_rows_counts_beside_later_work(world: World) -> None:
    """The hub has no row for the creation's link (null) and names the session's later work under the newer key: the
    older link still names its creator."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        hub.link(OLD_KEY, WG, 1, opened_as=None)
        hub.link(NEW_KEY, WG, 2, opened_as="worked")
        assert await pulls.find(REPO, 7) == Owner(ORG, WG, PR_TASK, PR_SESSION)

    _run(world, body, (ORG, WG))


def test_an_adopted_mark_vetoes_only_its_own_session(world: World) -> None:
    """After a key rotation: session A created the pull request (its link under epoch 1), session B of the task
    adopted it later (its link under epoch 2, sealed as adopted). B's mark does not veto A's creation."""

    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        hub.link(OLD_KEY, WG, 1, number=7)  # A, created
        hub.link(NEW_KEY, WG, 2, number=7, session=OTHER_SESSION, adopted=True)  # B, adopted
        assert await pulls.find(REPO, 7) == Owner(ORG, WG, PR_TASK, PR_SESSION)
        assert logs == [
            f"runner.ci pull_link_adopted wg_id={WG} epoch=2",
            f"runner.ci pull_found source=hub task_id={PR_TASK} session_id={PR_SESSION}",
        ]

    _run(world, body, (ORG, WG))


def test_a_link_with_an_outcome_still_names_its_creator(world: World) -> None:
    """PR-LINKS: the hub's row carries what became of the pull request (`outcome`, `outcome_at`); the CI area reads
    only the task, the session and the sealed body, so a merged pull request still names the session that created
    it."""

    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        hub.link(NEW_KEY, WG, 2, outcome="merged", outcome_at=AT)
        assert await pulls.find(REPO, 7) == Owner(ORG, WG, PR_TASK, PR_SESSION)

    _run(world, body, (ORG, WG))


def test_only_the_named_organization_is_asked(world: World) -> None:
    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        other = hub.link(OTHER_KEY, OTHER_WG, 1)
        assert await pulls.find(REPO, 7, ORG) is None  # the link lies in another organization
        assert all(call.startswith(f"/v1/device/pr-links/{WG}/") for call in hub.calls)
        assert await pulls.find(REPO, 7, OTHER_ORG) == Owner(OTHER_ORG, OTHER_WG, PR_TASK, PR_SESSION)
        assert hub.calls[-1] == other

    _run(world, body)


def test_a_hub_that_cannot_answer_ends_the_lookup(world: World) -> None:
    async def body(pulls: HubPulls, hub: FakeHub, logs: list[str]) -> None:
        hub.link(NEW_KEY, WG, 2)
        for failure in (HubRefusal(503, "unavailable"), HubTransportError("hub_unreachable", cause="ConnectError")):
            hub.fail = [failure]  # one of the two epochs' questions, which are asked together
            with pytest.raises(LinkRefused, match="hub_unavailable"):
                await pulls.find(REPO, 7)
        assert logs == [
            "runner.ci pull_lookup_failed code=unavailable",
            "runner.ci pull_lookup_failed reason=hub_unreachable cause=ConnectError",
        ]
        assert await pulls.find(REPO, 7) == Owner(ORG, WG, PR_TASK, PR_SESSION)

    _run(world, body, (ORG, WG))


def test_a_slow_hub_is_waited_for_once_and_not_once_per_link(world: World) -> None:
    """The hub answers no question before all three of the lookup have reached it: asked one after the other, the first
    would wait for ever."""

    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        hub.link(OTHER_KEY, OTHER_WG, 1)
        together = asyncio.Barrier(3)
        answer = hub.request

        async def slow(method: str, target: str, body: object | None = None) -> dict[str, object]:
            await together.wait()
            return await answer(method, target, body)

        hub.request = slow  # type: ignore[method-assign]
        async with asyncio.timeout(10):
            assert await pulls.find(REPO, 7) == Owner(OTHER_ORG, OTHER_WG, PR_TASK, PR_SESSION)

    _run(world, body)


def test_a_device_without_workgroups_or_keys_asks_nothing(world: World) -> None:
    async def body(pulls: HubPulls, hub: FakeHub, _logs: list[str]) -> None:
        assert await pulls.find(REPO, 7) is None
        assert hub.calls == []

    _run(world, body, (ORG, "0193000c-0000-7000-8000-0000000000f9"))
