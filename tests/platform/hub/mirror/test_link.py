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
from agent_hub.measuring import told as measuring
from agent_hub.mirror import LANE_JOBS, duty, link, quota
from agent_hub.mirror.duty import HUB, MIRROR, Duty
from agent_hub.mirror.lane import Lane
from agent_hub.mirror.link import KEYS_PER_MESSAGE, Link
from agent_hub.pulls import queue, reconciler, told
from agent_hub.pulls.github_app import PAUSE_BELOW, RateGuard
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.pulls.redbranch import told as red_told
from agent_hub.pulls.underway import UnderWay
from agent_hub.stream import bus
from agent_hub.stream.publish import Audience, Published, publish
from agent_hub.stream.service import EVENT_FRAMES
from tests.platform.hub import installation
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.dfx_app import support as dfx_app
from tests.platform.hub.mirror.support import started, until

REPO = UUID("01a2a000-0000-7000-8000-0000000000c1")
ORG = UUID("01a2a000-0000-7000-8000-0000000000c2")
NOW = dfx_app.NOW


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    """What the tests set in the memory of this process is gone after each."""
    told.TOLD.clear()
    merge_asked.ASKED.clear()
    measuring.TOLD.take()
    yield
    measuring.relay(None)
    told.relay(None)
    red_told.relay(None)
    heads.relay(None)
    merge_asked.relay(None)
    queue.relay(None)
    told.TOLD.clear()
    merge_asked.ASKED.clear()
    shared.before_use(None)
    shared.configure(None)
    reconciler.reset()


def reading_under(guard: RateGuard) -> SimpleNamespace:
    """A reconciler with a client under `guard`, as far as the quota and the end of a test look at it."""
    return SimpleNamespace(app=SimpleNamespace(guard=guard), under_way=UnderWay())


@pytest.fixture
def context(hub_pool: Any, clock: FixedClock) -> SimpleNamespace:
    return SimpleNamespace(pool=hub_pool, clock=clock, config=installation.config())


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs of the hub that were woken."""
    names: list[str] = []
    monkeypatch.setattr(told, "wake", lambda name, after=0.0: names.append(name))
    monkeypatch.setattr(red_told, "wake", lambda name, after=0.0: names.append(name))
    monkeypatch.setattr(red_told, "TOLD", red_told.Told())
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


def test_the_hub_derives_the_rows_that_wait_after_an_event_of_the_mirror_process(
    context: SimpleNamespace, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every kind of event, more than one message holds; after a connection that was lost the hub looks at all."""
    writer.execute(f"LISTEN {duty.CHANNEL}")
    woken: list[str] = []
    monkeypatch.setattr(measuring, "wake", woken.append)
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    events = {measuring.Event(ORG), measuring.Event(ORG, unread=True)}
    events |= {measuring.Event(ORG, REPO, number) for number in range(1, link.ROWS_PER_MESSAGE)}
    mirror.attach()
    measuring.announce(events)
    mirror.detach()
    texts = heard(writer, 2)
    assert (measuring.TOLD.take(), woken) == (set(), [])
    assert max(len(text) for text in texts) < bus.NOTIFY_LIMIT
    for text in texts:
        Link(context, MIRROR).take(text)
    assert measuring.TOLD.take() == set()
    for text in texts:
        hub.take(text)
    assert (measuring.TOLD.take(), woken) == (events, [measuring.JOB] * 2)
    hub.connected(writer)
    assert measuring.TOLD.take() == {measuring.Event(None)}


def test_views_the_mirror_process_outdated_wake_their_job_in_the_hub_alone(
    context: SimpleNamespace, writer: psycopg.Connection[Any], woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4848. Red before: they came as an announcement without a key, which begins the builds of the facts
    and the CI controller too. A message of a mirror process of before still counts as an announcement."""
    looked: list[str] = []
    monkeypatch.setattr("agent_hub.evaluation.decide.outdated", lambda: looked.append("views"))
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    mirror.attach()
    told.outdated()
    mirror.detach()
    [text] = heard(writer, 1)
    Link(context, MIRROR).take(text)
    assert looked == []
    hub.take(text)
    assert (looked, woken, told.TOLD.known()) == (["views"], [], {})
    hub.take(json.dumps({"i": "another", "k": "told", "p": []}))
    assert looked == ["views"] * 2
    assert told.JOB in woken


def test_the_hub_judges_the_branches_the_mirror_process_found_changed(
    context: SimpleNamespace, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4679: the judge of the red branches runs in the hub alone, so its job is woken there, for every repository
    the mirror process named; an announcement without one is no message."""
    woken: list[str] = []
    monkeypatch.setattr(red_told, "wake", lambda name, after=0.0: woken.append(name))
    monkeypatch.setattr(red_told, "TOLD", red_told.Told())
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    repos = {UUID(int=number) for number in range(1, KEYS_PER_MESSAGE + 2)}
    mirror.attach()
    red_told.announce([])
    red_told.announce(repos)
    mirror.detach()
    texts = heard(writer, 2)
    assert max(len(text) for text in texts) < bus.NOTIFY_LIMIT
    for text in texts:
        Link(context, MIRROR).take(text)  # a second mirror process judges nothing either
    assert (red_told.TOLD.take(), woken) == (set(), [])
    for text in texts:
        hub.take(text)
    assert (red_told.TOLD.take(), woken) == (repos, [red_told.JOB] * 2)


def test_the_hub_learns_of_a_list_the_mirror_process_stored(
    context: SimpleNamespace, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """ADR-5456: a row of the list may name a task the hub is to start; another change of a branch does not."""
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    said: list[str] = []
    monkeypatch.setattr("agent_hub.signals.emit", lambda name, **_ids: said.append(name))
    mirror.attach()
    red_told.announce([UUID(int=1)])
    red_told.announce([UUID(int=1)], lists=True)
    mirror.detach()
    branch, lists = heard(writer, 2)
    assert said == []
    hub.take(branch)
    assert (said, woken) == ([], [red_told.JOB])
    hub.take(lists)
    assert (said, woken) == ([red_told.LISTS], [red_told.JOB] * 2)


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


def test_the_hub_reads_a_repository_the_mirror_process_asks_for(
    context: SimpleNamespace, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody takes from the queue of the mirror process, so nothing is put there; the hub queues the read, once."""
    kept = DirtyQueue()
    monkeypatch.setattr(queue, "QUEUE", kept)
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    mirror.attach()
    assert queue.read_repository(REPO)
    mirror.detach()
    [text] = heard(writer, 1)
    for process in (mirror, Link(context, MIRROR)):
        process.take(text)
    assert kept.stats()["waiting"] == 0
    hub.take(text)
    assert [(item.key, item.reasons) for item in kept.take()] == [(Key.repo(REPO), frozenset({"reconcile"}))]


def test_a_change_the_mirror_process_found_starts_the_build_in_the_hub_at_once(
    hub_config: HubConfig, context: SimpleNamespace
) -> None:
    """`pulls.ready` runs every hour here: only the message can begin its pass, within a second of the change."""
    passes: list[float] = []
    ready = Job(told.JOB, 3600, lambda _context: passes.append(time.monotonic()), 3600, wakeable=True)
    hub = Link(context, HUB)
    listening = threading.Event()
    listener = Duty(
        HUB,
        [],
        hub_config.database.connect_kwargs(),
        on_message=hub.take,
        on_connected=lambda _own: listening.set(),
    )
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
    hub_config: HubConfig, clock: FixedClock, writer: psycopg.Connection[Any], woken: list[str]
) -> None:
    """All of it over the duty's own connection: the lanes' pool has none to give here."""

    def none_left() -> Any:
        raise AssertionError("the duty waits for a connection of the lanes")

    context = SimpleNamespace(pool=SimpleNamespace(connection=none_left), clock=clock, config=installation.config())
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror, hub = Link(context, MIRROR), Link(context, HUB)
    with psycopg.connect(**hub_config.database.connect_kwargs(), autocommit=True) as own:
        mirror.connected(own)
        assert (woken, red_told.TOLD.lost()) == ([], False)
        hub.connected(own)
        assert set(woken) >= {told.JOB, hubdecide.JOB, merge_asked.JOB, red_told.JOB}
        assert red_told.TOLD.lost() is True
        assert kept() == [((merge_asked.EVERY,), frozenset())]
        texts = heard(writer, 2)
        assert [json.loads(text)["k"] for text in texts] == ["hello", "hello"]
        hub.tick(own)
        hub.tick(own)  # nothing changed: nothing is said
        hub.take(texts[0])
        hub.tick(own)  # a process connected: said again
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
    assert Link(broken, MIRROR).read(REPO) is False  # so its caller asks again


class Failing:
    """The duty's connection, on which the next `failures` messages fail."""

    def __init__(self, own: psycopg.Connection[Any]) -> None:
        self.own = own
        self.failures = 0

    def execute(self, statement: str, params: Any = ()) -> Any:
        if statement == bus.NOTIFY_ALL and self.failures:
            self.failures -= 1
            raise psycopg.OperationalError("not sent")
        return self.own.execute(statement, params)


def test_a_word_that_could_not_be_sent_is_sent_at_the_next_look(
    hub_config: HubConfig, context: SimpleNamespace, clock: FixedClock, writer: psycopg.Connection[Any]
) -> None:
    """The question after a connect as well as a hold that does not change any more."""
    provider = dfx_app.provider(dfx_app.GitHub(), installation.key())
    shared.configure(provider)
    writer.execute(f"LISTEN {duty.CHANNEL}")
    mirror = Link(context, MIRROR)
    with psycopg.connect(**hub_config.database.connect_kwargs(), autocommit=True) as real:
        own = Failing(real)
        own.failures = 1
        mirror.connected(own)
        mirror.tick(own)
        assert [json.loads(text)["k"] for text in heard(writer, 2)] == ["hello", "guard"]
        until_when = clock().timestamp() + 60
        provider.guard.hold(until_when)
        own.failures = 1
        mirror.tick(own)
        mirror.tick(own)
        mirror.tick(own)  # said now: not again
        mirror.send("hello", over=real)
    texts = [json.loads(text) for text in heard(writer, 2)]
    assert [text["k"] for text in texts] == ["guard", "hello"]
    assert [row[1] for row in texts[0]["w"]["g"]] == [until_when]


def test_a_word_longer_than_a_notification_goes_in_parts_that_say_the_same(
    hub_config: HubConfig, context: SimpleNamespace, clock: FixedClock, writer: psycopg.Connection[Any]
) -> None:
    """120 installations, each with two windows and a hold: more than PostgreSQL takes in one notification."""
    now = clock().timestamp()
    here, there = (dfx_app.provider(dfx_app.GitHub(), installation.key()) for _ in range(2))
    for number in range(120):
        guard = here.guard_of(900_000_000 + number)
        guard.hold(now + 60 + number)
        for resource in ("core", "graphql"):
            guard.observe(1000 + number, now + 1800, resource, now=now, limit=12_500)
    here.guard_of(900_000_500).hold(now + 30)  # a hold alone
    here.hold_ledger(now + 90)
    shared.configure(here)
    word = quota.word(context.config)
    assert quota.size(word) > 8000
    writer.execute(f"LISTEN {duty.CHANNEL}")
    with psycopg.connect(**hub_config.database.connect_kwargs(), autocommit=True) as own:
        Link(context, HUB).tick(own)
    texts = heard(writer, len(quota.parts(word, link.WORD_BYTES)))
    assert len(texts) > 1
    assert max(len(text) for text in texts) <= bus.NOTIFY_LIMIT
    bodies = [json.loads(text) for text in texts]
    assert [(body["n"], body["more"]) for body in bodies] == [(n, n + 1 < len(texts)) for n in range(len(texts))]
    shared.configure(there)
    mirror = Link(context, MIRROR)
    for text in texts:
        assert mirror._answered == set()  # only the last part ends the word
        mirror.take(text)
    assert len(mirror._answered) == 1
    assert json.loads(json.dumps(quota.word(context.config))) == json.loads(json.dumps(word))


def test_a_new_provider_knows_what_the_others_said_before_it_is_used(
    context: SimpleNamespace, clock: FixedClock, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process learns the others' quota at its connect and builds its client later. The one App's provider has the
    words before anybody can send with it; the reader App's client gets them at the next look."""
    now = clock().timestamp()
    mirror = Link(context, MIRROR)
    installed = installation.config().github_app.installation_id
    rows = [[dfx_app.INSTALLATION, now + 60, {}], [installed, now + 60, {}]]
    mirror.take(json.dumps({"i": "hub", "k": "guard", "w": {"g": rows, "l": now + 90}}))
    guard = RateGuard()
    monkeypatch.setitem(reconciler._STATE, "reconciler", reading_under(guard))
    assert guard.admits(now)
    mirror.tick(writer)
    assert not guard.admits(now)
    mirror.listen()
    provider = dfx_app.provider(dfx_app.GitHub(), installation.key())
    shared.configure(provider)
    assert not provider.guard.admits(now)
    assert provider.ledger_hold == now + 90
    for number in range(link.HEARD_MAX + 3):  # the words of processes that are gone do not add up
        mirror.take(json.dumps({"i": f"release-{number}", "k": "guard", "w": {"g": [], "l": 0.0}}))
    assert list(mirror._heard)[-1] == f"release-{link.HEARD_MAX + 2}"
    assert len(mirror._heard) == link.HEARD_MAX


@pytest.fixture
def apart(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[quota.Word]]:
    """Two processes in this one: each says a word of its own, named by its configuration, and what it took is kept."""
    taken: dict[str, list[quota.Word]] = {HUB: [], MIRROR: []}
    monkeypatch.setattr(quota, "word", lambda config: {"g": [], "l": 1.0 if config == HUB else 2.0})
    monkeypatch.setattr(quota, "holder", lambda _config: None)
    monkeypatch.setattr(quota, "take", lambda config, said, _now: taken[config].append(said))
    return taken


def linked(hub_config: HubConfig, clock: FixedClock, role: str, lanes: list[Lane] | None = None) -> tuple[Link, Duty]:
    own = Link(SimpleNamespace(pool=None, clock=clock, config=role), role)
    kwargs = hub_config.database.connect_kwargs()
    return own, Duty(role, lanes or [], kwargs, on_message=own.take, on_connected=own.connected, on_tick=own.tick)


def test_no_lane_begins_before_the_other_process_named_its_quota(
    hub_config: HubConfig, clock: FixedClock, woken: list[str], apart: dict[str, list[quota.Word]]
) -> None:
    """The hub holds no duty here, so the mirror process may take each at its first look: its first pass knows the
    hub's word already."""
    known: list[int] = []
    lanes = [Lane(Job(LANE_JOBS[0], 0.02, lambda _context: known.append(len(apart[MIRROR]))), None)]
    hub, hubs = linked(hub_config, clock, HUB)
    _mirror, mirrors = linked(hub_config, clock, MIRROR, lanes)
    with started(hubs):
        assert hub.learned.wait(30)
        assert told.JOB in woken
        with started(mirrors):
            until(lambda: known)
    assert known[0] >= 1
    assert apart[MIRROR][0] == {"g": [], "l": 1.0}


def test_two_processes_that_connect_at_once_answer_each_other(
    hub_config: HubConfig, clock: FixedClock, woken: list[str], apart: dict[str, list[quota.Word]]
) -> None:
    """Neither has looked at its duties yet, and none waits for the other's look until the time is over."""
    (hub, hubs), (mirror, mirrors) = (linked(hub_config, clock, role) for role in (HUB, MIRROR))
    began = time.monotonic()
    with started(hubs, mirrors):
        until(lambda: hub.learned.is_set() and mirror.learned.is_set())
        assert time.monotonic() - began < link.ANSWER_SECONDS
        until(lambda: apart[HUB] and apart[MIRROR])


@pytest.mark.usefixtures("apart")
def test_a_process_that_hangs_holds_up_no_other_for_long(
    hub_config: HubConfig,
    clock: FixedClock,
    writer: psycopg.Connection[Any],
    woken: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer.execute(duty.TRY_SHARED, (duty.LOCK_CLASS, link.LISTENS))  # connected, and never answers
    try:
        hub, _hubs = linked(hub_config, clock, HUB)
        with psycopg.connect(**hub_config.database.connect_kwargs(), autocommit=True) as own:
            began = time.monotonic()
            hub.connected(own)
            assert link.ANSWER_SECONDS <= time.monotonic() - began < link.ANSWER_SECONDS + 2
    finally:
        writer.execute(duty.UNLOCK_SHARED, (duty.LOCK_CLASS, link.LISTENS))
    assert "1 of 1 processes named no quota" in caplog.text
    assert hub.learned.is_set()
    assert told.JOB in woken  # the hub looks at everything all the same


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
        patched.setitem(reconciler._STATE, "reconciler", reading_under(theirs))
        said = quota.word(config)
    assert [row[0] for row in said["g"]] == [installed]
    quota.take(config, said, NOW)  # no client yet
    monkeypatch.setitem(reconciler._STATE, "reconciler", reading_under(ours))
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
    listener = Duty(
        HUB,
        [],
        hub_config.database.connect_kwargs(),
        on_message=hub.take,
        on_connected=lambda _own: listening.set(),
    )
    listener.start()
    try:
        assert listening.wait(30)
        Link(context, MIRROR).send("guard", w={"g": [[dfx_app.INSTALLATION, now + 60, {}]], "l": 0.0})
        assert until(lambda: not provider.guard.admits(now)) < 2
    finally:
        listener.stop(5)
