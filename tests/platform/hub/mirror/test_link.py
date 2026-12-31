"""What the hub and the mirror process tell each other (ADR-4716 section 4, `agent_hub.mirror.link` and `quota`), over
the real channel of PostgreSQL.

Both processes run in this one, one after the other: what the mirror process says is taken from the channel first, then
handed to the hub's `Link`, since what either keeps in memory exists only once here."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import asked as merge_asked
from agent_hub.automerge import heads, hubdecide
from agent_hub.config import HubConfig
from agent_hub.dfx_app import shared
from agent_hub.jobs import Job, JobRunner
from agent_hub.mirror import duty, quota
from agent_hub.mirror.duty import HUB, MIRROR, Duty
from agent_hub.mirror.link import KEYS_PER_MESSAGE, Link
from agent_hub.pulls import reconciler, told
from agent_hub.pulls.github_app import PAUSE_BELOW, RateGuard
from agent_hub.stream import bus
from agent_hub.stream.publish import Audience, Published, publish
from agent_hub.stream.service import EVENT_FRAMES
from tests.platform.hub import installation
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.dfx_app import support as dfx_app
from tests.platform.hub.mirror.support import until

REPO = UUID("01a2a000-0000-7000-8000-0000000000c1")
ORG = UUID("01a2a000-0000-7000-8000-0000000000c2")
NOW = dfx_app.NOW


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    """What the tests set in the memory of this process is gone after each."""
    told.TOLD.clear()
    merge_asked.ASKED.clear()
    yield
    told.relay(None)
    heads.relay(None)
    merge_asked.relay(None)
    told.TOLD.clear()
    merge_asked.ASKED.clear()
    shared.configure(None)
    reconciler.reset()


@pytest.fixture
def context(hub_pool: Any, clock: FixedClock) -> SimpleNamespace:
    return SimpleNamespace(pool=hub_pool, clock=clock, config=installation.config())


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs of the hub that were woken."""
    names: list[str] = []
    monkeypatch.setattr(told, "wake", lambda name, after=0.0: names.append(name))
    monkeypatch.setattr(hubdecide, "wake", lambda name, after=0.0: names.append(name))
    monkeypatch.setattr(merge_asked, "wake", names.append)
    return names


def heard(writer: psycopg.Connection[Any], count: int) -> list[str]:
    """The next `count` messages of the channels `writer` listens to."""
    found = [message.payload for message in writer.notifies(timeout=10, stop_after=count)]
    assert len(found) == count
    return found


def test_a_pull_request_the_mirror_process_changed_is_announced_in_the_hub(
    context: SimpleNamespace, writer: psycopg.Connection[Any], woken: list[str]
) -> None:
    """In the mirror process nothing is kept and no job is woken; the hub keeps every key and wakes `pulls.ready`. More
    keys than one message holds go in several, each within PostgreSQL's 8000 bytes; none at all is a message as well."""
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    keys = [(REPO, number) for number in range(1, KEYS_PER_MESSAGE * 2 + 2)]
    mirror.attach()
    told.announce(keys)
    told.announce([])
    mirror.detach()
    texts = heard(writer, 4)
    assert (told.TOLD.known(), woken) == ({}, [])
    assert max(len(text) for text in texts) < bus.NOTIFY_LIMIT
    for text in texts:
        mirror.take(text)  # its own messages change nothing
    assert (told.TOLD.known(), woken) == ({}, [])
    for text in texts:
        hub.take(text)
    assert list(told.TOLD.known()) == keys
    assert woken.count(told.JOB) == 4


def test_the_hub_decides_again_what_the_mirror_process_found_changed(
    context: SimpleNamespace, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    mirror.attach()
    asked: list[dict[str, Any]] = []
    monkeypatch.setattr(hubdecide, "again", lambda **said: asked.append(said))
    heads.decide_again(REPO)
    heads.decide_again(ORG)
    mirror.detach()
    texts = heard(writer, 2)
    other = Link(context, MIRROR)
    for text in texts:
        other.take(text)  # a second mirror process decides nothing either
    assert asked == []
    for text in texts:
        hub.take(text)
    assert asked == [{"repo": REPO}, {"repo": ORG}]


def kept() -> list[tuple[merge_asked.Key, frozenset[UUID]]]:
    """What the job `automerge.merge_after` is asked for now, the oldest first; the queue is empty after it."""
    found = []
    while (item := merge_asked.ASKED.take()) is not None:
        found.append(item)
    return found


def test_the_hub_stores_the_merge_level_of_what_the_mirror_process_found_changed(
    context: SimpleNamespace, writer: psycopg.Connection[Any], woken: list[str]
) -> None:
    """The events of the reconciliation, the projector and the ledger ask in the mirror process, which has no job for
    it: nothing is kept there, and the hub gets every key as the event named it and wakes the job at once (KONZEPT
    E-105)."""
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    pulls = [(REPO, number) for number in range(1, KEYS_PER_MESSAGE + 2)]
    mirror.attach()
    merge_asked.repos([REPO])
    merge_asked.repos([])  # nothing to ask for: no message
    merge_asked.pulls(pulls)
    merge_asked.mirrored([(70, 7)])
    merge_asked.linked("DFXswiss/API", 8)
    merge_asked.task(REPO, ORG)
    merge_asked.org(ORG, tell=True)
    merge_asked.every()
    mirror.detach()
    texts = heard(writer, 8)
    assert max(len(text) for text in texts) < bus.NOTIFY_LIMIT
    for text in texts:
        Link(context, MIRROR).take(text)  # a second mirror process stores nothing either
    assert (kept(), woken) == ([], [])
    for text in texts:
        hub.take(text)
    nobody: frozenset[UUID] = frozenset()
    assert kept() == [
        ((merge_asked.REPO, REPO), nobody),
        *(((merge_asked.PULL, repo, number), nobody) for repo, number in pulls),
        ((merge_asked.MIRRORED, 70, 7), nobody),
        ((merge_asked.LINKED, "dfxswiss/api", 8), nobody),
        ((merge_asked.TASK, REPO), frozenset({ORG})),
        ((merge_asked.ORG, ORG), frozenset({ORG})),
        ((merge_asked.EVERY,), nobody),
    ]
    assert woken == [merge_asked.JOB] * 8


def test_a_change_the_mirror_process_found_starts_the_build_in_the_hub_at_once(
    hub_config: HubConfig, context: SimpleNamespace
) -> None:
    """`pulls.ready` runs every hour here: only the message can begin its pass, within a second of the change."""
    passes: list[float] = []
    ready = Job(told.JOB, 3600, lambda _context: passes.append(time.monotonic()), 3600, wakeable=True)
    hub = Link(context, HUB)
    listening = threading.Event()
    listener = Duty(HUB, [], hub_config.database.connect_kwargs(), on_message=hub.take, on_connected=listening.set)
    sent: list[float] = []

    async def scene() -> None:
        runner = JobRunner([ready], None)
        runner.start()
        listener.start()
        assert await asyncio.to_thread(listening.wait, 30)
        assert passes == []
        sent.append(time.monotonic())
        Link(context, MIRROR).announce([(REPO, 7)])
        await asyncio.to_thread(until, lambda: passes)
        await runner.stop()

    try:
        asyncio.run(scene())
    finally:
        listener.stop(5)
    assert passes[0] - sent[0] < 1.0
    assert (REPO, 7) in told.TOLD.known()


def test_a_frame_of_the_mirror_process_reaches_the_hubs_streams_and_an_event_goes_its_own_way(
    context: SimpleNamespace, writer: psycopg.Connection[Any]
) -> None:
    """The frame is a message of the live bus as any other hub process sends it; an event's frame is not sent, since
    every process learns of an event through its own channel. A device's frame is always sent."""
    writer.execute(f"LISTEN {bus.STREAM_CHANNEL}")
    mirror = Link(context, MIRROR)
    mirror.attach()
    try:
        mirror.publish(Published(Audience("org", ORG), sorted(EVENT_FRAMES)[0], {}))
        publish(Audience("org", ORG), "pulls", {"org_id": str(ORG)})
    finally:
        mirror.detach()
    found = bus.decode(heard(writer, 1)[0])
    assert (found.instance, found.item.frame, dict(found.item.data)) == (mirror.instance, "pulls", {"org_id": str(ORG)})


def test_a_process_that_connects_asks_for_the_quota_and_the_hub_looks_at_everything(
    context: SimpleNamespace, writer: psycopg.Connection[Any], woken: list[str]
) -> None:
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    mirror.connected()
    assert woken == []
    hub.connected()
    assert set(woken) >= {told.JOB, hubdecide.JOB, merge_asked.JOB}
    assert kept() == [((merge_asked.EVERY,), frozenset())]
    texts = heard(writer, 2)
    assert [json.loads(text)["k"] for text in texts] == ["hello", "hello"]
    hub.tick()
    hub.tick()  # nothing changed: nothing is said
    hub.take(texts[0])
    hub.tick()  # a process connected: said again
    assert [json.loads(text)["k"] for text in heard(writer, 2)] == ["guard", "guard"]
    hub.take(json.dumps({"i": "another", "k": "of a later release"}))  # an unknown kind changes nothing


def test_a_message_that_cannot_be_sent_is_logged_and_fails_no_pass(
    clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    def gone() -> Any:
        raise psycopg.OperationalError("no database")

    broken = SimpleNamespace(pool=SimpleNamespace(connection=gone), clock=clock, config=installation.config())
    Link(broken, MIRROR).announce([(REPO, 1)])
    assert "1 message(s) could not be sent" in caplog.text


def reading(guard: RateGuard, remaining: int, now: float) -> None:
    guard.observe(remaining, now + 1800, "graphql", now=now, limit=12_500)


def test_both_processes_pause_at_the_same_reading_of_the_one_app() -> None:
    """The hub's requests spend the quota down to the threshold: the mirror process, which sent none, pauses as well,
    until the same time; also for a further installation, for a hold and for the hold of the ledger. A word that comes
    late, with more left than known here, lifts nothing."""
    github = dfx_app.GitHub()
    hub, mirror = (dfx_app.provider(github, installation.key()) for _ in range(2))
    config = installation.config()
    shared.configure(hub)
    earlier = quota.word(config)
    reading(hub.guard, PAUSE_BELOW - 1, NOW)
    hub.guard_of(dfx_app.OTHER_INSTALLATION).hold(NOW + 60)
    hub.hold_ledger(NOW + 90)
    said = json.loads(json.dumps(quota.word(config)))
    assert mirror.guard.admits(NOW)
    shared.configure(mirror)
    quota.take(config, said, NOW)
    quota.take(config, earlier, NOW)
    assert not mirror.guard.admits(NOW)
    assert mirror.guard.paused_until(NOW) == hub.guard.paused_until(NOW) == NOW + 1800
    assert mirror.guard_of(dfx_app.OTHER_INSTALLATION).paused_until(NOW) == NOW + 60
    assert mirror.ledger_hold == NOW + 90
    # after the reset neither is held
    assert mirror.guard.admits(NOW + 1801)
    # the other way: the mirror's lower reading counts in the hub
    reading(mirror.guard, 40, NOW)
    back = quota.word(config)
    shared.configure(hub)
    quota.take(config, back, NOW)
    assert hub.guard.reading("graphql", NOW).remaining == 40


def test_the_guard_of_the_reader_app_is_told_as_well(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the one App the reader App's guard is the shared one; a process that has no client yet says and takes
    nothing, and a word about an installation it does not hold changes nothing."""
    config = installation.config()
    installed = config.github_app.installation_id
    assert quota.word(config) == {"g": [], "l": 0.0}
    assert quota.word(installation.config(org=None)) == {"g": [], "l": 0.0}
    theirs, ours = RateGuard(), RateGuard()
    reading(theirs, 10, NOW)
    theirs.hold(NOW + 30)
    with monkeypatch.context() as patched:
        patched.setitem(reconciler._STATE, "reconciler", SimpleNamespace(app=SimpleNamespace(guard=theirs)))
        said = quota.word(config)
    assert [row[0] for row in said["g"]] == [installed]
    quota.take(config, said, NOW)  # no client yet
    monkeypatch.setitem(reconciler._STATE, "reconciler", SimpleNamespace(app=SimpleNamespace(guard=ours)))
    quota.take(config, {"g": [[installed + 1, NOW + 500, {}]], "l": 0.0}, NOW)
    assert ours.admits(NOW)
    quota.take(config, said, NOW)
    assert (ours.hold_until, ours.reading("graphql", NOW).remaining) == (NOW + 30, 10)


def test_the_quota_travels_over_the_channel_within_a_look_of_the_duty(
    hub_config: HubConfig, context: SimpleNamespace, clock: FixedClock
) -> None:
    """The word of one process reaches the other over its duty's connection."""
    now = clock().timestamp()
    provider = dfx_app.provider(dfx_app.GitHub(), installation.key())
    shared.configure(provider)
    hub = Link(context, HUB)
    listening = threading.Event()
    listener = Duty(HUB, [], hub_config.database.connect_kwargs(), on_message=hub.take, on_connected=listening.set)
    listener.start()
    try:
        assert listening.wait(30)
        Link(context, MIRROR).send("guard", w={"g": [[dfx_app.INSTALLATION, now + 60, {}]], "l": 0.0})
        assert until(lambda: not provider.guard.admits(now)) < 2
    finally:
        listener.stop(5)
