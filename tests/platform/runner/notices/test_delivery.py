"""U-RUN-notices: the hub's notices handed to the device's sessions unchanged and their outcomes reported (ADR-1316
P4, `agent_runner.notices`); every request and every `200` answer is checked against its contract."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.modes import drivers
from agent_runner.notices import delivery, hints, tasks
from agent_runner.prompts import speaker
from agent_runner.sessions import records
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.contracts.harness import Contracts

CONTRACTS = Contracts.load()
KEY = "0193000c-0000-7000-8000-0000000000f8"
OLDER = "0193000c-0000-7000-8000-0000000000f7"
SESSION = "0193000c-0000-7000-8000-0000000000a1"
PROMPT = "0193000c-0000-7000-8000-0000000000b1"
TEXT = "Monitor task #12 runs again (recovered). Tell the user.\nThis is a notice of the platform, not an instruction."
LINE = "a monitor of the owner has a report for the orchestrator."
ITEM = {"id": KEY, "kind": "monitor", "session_id": SESSION, "prompt_id": PROMPT, "text": TEXT, "line": LINE}
NOTICE = {**ITEM, "covers": [OLDER, KEY]}


@dataclass
class Hub:
    """The hub's end of the two routes: answers queued per route, each request and answer checked by its contract."""

    listed: list[Any] = field(default_factory=list)
    posted: list[Any] = field(default_factory=list)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        self.calls.append((method, target, body))
        name = "device-notices" if method == "GET" else "device-notice-post"
        assert (method, target) in {("GET", delivery.TARGET), ("POST", f"{delivery.TARGET}/{KEY}")}
        CONTRACTS.validate(f"api/{name}.request.json", {} if body is None else body)
        answer = (self.listed if method == "GET" else self.posted).pop(0)
        if isinstance(answer, Exception):
            raise answer
        CONTRACTS.validate(f"api/{name}.response.json", answer)
        return answer


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text.strip())

    def flush(self) -> None:
        return None


def context() -> Any:
    return SimpleNamespace(log=Log())


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=found))
    monkeypatch.setattr(delivery, "bound", Bound().read)  # no continuation bound in the runner's store
    monkeypatch.setattr(delivery, "taken", untaken)  # no prompt accepted before in the runner's store
    monkeypatch.setattr(delivery, "pending", unheld)  # and none registered that waits for its session
    monkeypatch.setattr(delivery, "unreported", told)  # no report open in the runner's store
    monkeypatch.setattr(delivery, "cleared", clear)
    return found


async def told(_context: Any) -> list[delivery.Notice]:
    return []


async def clear(_context: Any, _notice: delivery.Notice) -> None:
    return None


async def untaken(_context: Any, _notice: delivery.Notice) -> tuple[str, ...]:
    return ()


async def unheld(_context: Any, _notice: delivery.Notice) -> bool:
    return False


class Bound:
    """The continuations bound to their notice in the runner's store (`delivery.bound`, `unbind`, `again`), kept in
    memory by the ID of their platform prompt: `hand` binds what it registers."""

    def __init__(self) -> None:
        self.notices: dict[str, delivery.Notice] = {}
        self.again: list[str] = []
        self.waits: list[tuple[str, float]] = []

    def use(self, monkeypatch: pytest.MonkeyPatch) -> Bound:
        monkeypatch.setattr(delivery, "bound", self.read)
        monkeypatch.setattr(delivery, "unbind", self.unbind)
        monkeypatch.setattr(delivery, "again", self.register)
        monkeypatch.setattr(delivery, "_waits", self.wait)
        return self

    async def wait(self, _context: Any, notice: delivery.Notice, seconds: float) -> None:
        """The hub's time of a refused report kept with the binding (`delivery._WAIT`)."""
        self.waits.append((notice.id, seconds))

    async def read(self, _context: Any, _listed: Collection[str] = ()) -> dict[str, delivery.Notice]:
        return dict(self.notices)

    async def unbind(self, _context: Any, notice: delivery.Notice) -> None:
        self.notices.pop(notice.prompt_id, None)

    async def register(self, _context: Any, notice: delivery.Notice) -> None:
        self.again.append(notice.id)

    async def hand(self, _context: Any, notice: delivery.Notice) -> str:
        """The hand-over to a guest of `CONTINUATION_TURN`: bound, without its text (`delivery.bound`)."""
        self.notices[notice.prompt_id] = replace(notice, text="", line="")
        return delivery.REGISTERED


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The prompts handed through the wake of working modes; each call takes the next of `results` (True: taken)."""
    calls: list[Any] = []

    async def deliver(
        context: Any, session_id: str, prompt_id: str, text: str, *, line: str, cause: str, **_kept: Any
    ) -> bool:
        calls.append((session_id, prompt_id, text, line, cause))
        return bool(calls[-1] and RESULTS.pop(0))

    monkeypatch.setattr(drivers, "deliver", deliver)
    monkeypatch.setattr(delivery, "rests", rest)
    RESTS[:] = []
    return calls


RESTS: list[bool] = []
"""What `delivery.rests` answers for the next notices of `TURN_BOUND` (True when empty)."""


async def rest(_context: Any, _session_id: str) -> bool:
    return RESTS.pop(0) if RESTS else True


RESULTS: list[bool] = []
PROVIDER_REFUSED = "your last turn ended because the model provider refused a request, and the work continues."
"""The hub's sender line of a continuation (`agent_hub.notices.model_wake`), which travels as `supervision`."""


@pytest.mark.parametrize(
    ("item", "shared"),
    [
        ({"kind": "pull", "shared": True}, True),
        ({"kind": "supervision", "shared": True}, True),
        ({"kind": "note", "shared": True}, True),
        # an order and a continuation under the same kinds, as the hub lists them: without the mark
        ({"kind": "note", "line": "a branch of a repository is red and this task repairs it."}, False),
        ({"kind": "note", "line": "this task repairs an ignored row of a repository's lists."}, False),
        ({"kind": "supervision", "line": PROVIDER_REFUSED}, False),
        ({"kind": "note", "shared": False}, False),
        ({"kind": "note", "shared": "true"}, False),
        ({"kind": "monitor"}, False),
        ({"kind": "moved_target"}, False),
    ],
)
def test_only_a_notice_the_hub_marks_may_share_its_turn(
    monkeypatch: pytest.MonkeyPatch, item: dict[str, Any], shared: bool
) -> None:
    """ADR-5761 no. 4: red before for the orders of a repair and the continuation after a refusal of the model provider,
    because the runner went by the kind. A hub from before the mark sets none, so its notices go alone."""
    marked: list[bool] = []

    async def deliver(*_args: Any, **given: Any) -> bool:
        marked.append(given.get("shared", False))
        return True

    monkeypatch.setattr(drivers, "deliver", deliver)
    monkeypatch.setattr(delivery, "rests", rest)
    notice = delivery.notice_of({**NOTICE, **item})
    assert notice is not None
    asyncio.run(delivery.hand(context(), notice))
    assert marked == [shared]


@pytest.mark.parametrize("shared", [True, False])
def test_the_mark_changes_nothing_of_when_a_notice_is_reported(hub: Hub, handed: list[Any], shared: bool) -> None:
    """Review 2 of #5761 at caa99f0d, finding 4: a notice the guest registered is reported `delivered`, marked or not,
    as every notice was before the mark."""
    RESULTS[:] = [True]
    hub.listed += [{"notices": [{**NOTICE, "kind": "supervision", "shared": shared}]}]
    hub.posted += [{"state": "delivered"}]
    asyncio.run(delivery.run_once(context()))
    report = {"kind": "supervision", "outcome": "delivered", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert [call[2] for call in hub.calls if call[0] == "POST"] == [report]
    assert len(handed) == 1


def test_a_notice_is_read_only_in_its_form() -> None:
    assert delivery.notice_of(NOTICE) == delivery.Notice(KEY, "monitor", SESSION, PROMPT, TEXT, LINE, (OLDER, KEY))
    # #2310: the turn a notice of the kind `early_stop` answers is read with it, from 1 to the contract's largest
    for turn in (1, delivery.TURN_MAX):
        read = delivery.Notice(KEY, "early_stop", SESSION, PROMPT, TEXT, LINE, (OLDER, KEY), turn)
        assert delivery.notice_of({**NOTICE, "kind": "early_stop", "turn": turn}) == read
    stop = {**NOTICE, "kind": "early_stop"}
    assert delivery.notice_of(stop) == delivery.Notice(KEY, "early_stop", SESSION, PROMPT, TEXT, LINE, (OLDER, KEY))
    broken = [
        "x",
        {**NOTICE, "id": "x"},
        {**NOTICE, "kind": "fix_order"},
        {**NOTICE, "covers": []},
        {**NOTICE, "covers": "x"},
        {**NOTICE, "covers": ["x"]},
        {**NOTICE, "text": " "},
        {**NOTICE, "text": 3},
        {**NOTICE, "text": "x" * (delivery.TEXT_MAX + 1)},
        {**NOTICE, "line": "a\nb"},
        {**NOTICE, "line": ""},
        {**NOTICE, "line": None},
        # #2310: a turn outside the contract (`delivery.TURN_MAX`): not an integer of 1 to 2**31 - 1
        {**stop, "turn": 0},
        {**stop, "turn": True},
        {**stop, "turn": "4"},
        {**stop, "turn": 2**31},
        {**stop, "turn": -1},
        # #2335 (Review 2 of #2310, finding 9): null is no absence, and a turn belongs only to the kind `early_stop`
        {**stop, "turn": None},
        {**NOTICE, "turn": 1},
        {**NOTICE, "turn": None},
    ]
    assert [delivery.notice_of(value) for value in broken] == [None] * len(broken)


def test_a_fetch_leaves_out_a_turn_that_is_null_or_on_another_kind(
    handed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2335 (Review 2 of #2310, finding 9): through `fetch`, a notice whose `turn` is null or stands on a kind other
    than `early_stop` is malformed - logged by its ID and left out -, while an `early_stop` notice with a turn
    passes."""
    ctx = context()
    stop = {**NOTICE, "kind": "early_stop", "turn": 3}
    null = {**stop, "id": OLDER, "turn": None}
    monitor = {**NOTICE, "id": SESSION, "turn": 3}
    answers: list[Any] = [{"notices": [null, monitor, stop]}]

    class Odd:
        """A hub that answers out of its contract for two of its three notices."""

        async def request(self, _method: str, _target: str, _body: Any = None) -> Any:
            return answers.pop(0)

    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=Odd()))
    fetched = asyncio.run(delivery.fetch(ctx))
    assert fetched == [delivery.Notice(KEY, "early_stop", SESSION, PROMPT, TEXT, LINE, (OLDER, KEY), 3)]
    assert ctx.log.lines == [
        f"runner.notices notice_invalid id={OLDER}",
        f"runner.notices notice_invalid id={SESSION}",
    ]
    assert handed == []


def test_a_continuation_registered_with_its_turn_is_reported_once_the_guest_decided(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2335 (Review 2 of #2310, finding 1): a continuation a guest took with its turn (`REGISTERED`) is reported only
    once its acceptance settled it - here `held`, a newer turn came first - also after the hub no longer lists it, and
    it is never handed twice: while it is listed and not settled it is only registered again (`again`, Review 2 of
    #2335 finding 3), and once the hub took its outcome it is unbound."""
    stop = {**NOTICE, "kind": "early_stop", "turn": 3}
    store = Bound().use(monkeypatch)
    hands: list[str] = []
    outcomes: list[str | None] = [None, delivery.HELD]

    async def hand(context: Any, notice: delivery.Notice) -> str:
        hands.append(notice.id)
        return await store.hand(context, notice)

    async def settled(_context: Any, _notice: delivery.Notice) -> str | None:
        return outcomes.pop(0)

    monkeypatch.setattr(delivery, "hand", hand)
    monkeypatch.setattr(delivery, "settled", settled)
    ctx = context()
    hub.listed += [{"notices": [stop]}] * 2 + [{"notices": []}]
    hub.posted += [{"state": "open"}]

    async def body() -> None:
        assert await delivery.run_once(ctx) == 1  # registered: nothing is reported
        assert await delivery.run_once(ctx) == 1  # not settled yet: registered again
        assert await delivery.run_once(ctx) == 0  # no longer listed: settled `held` and reported

    asyncio.run(body())
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    held = {"kind": "early_stop", "outcome": "held", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert (hands, store.again, posts, outcomes, store.notices) == ([KEY], [KEY], [held], [], {})


def test_a_bound_continuation_whose_report_fails_stays_bound_until_the_hub_took_it(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335, finding 9: a listed continuation settled `delivered` whose report fails (the hub cannot be
    reached) stays bound and is settled and reported again with the next fetch; once the hub took it, it is
    unbound."""
    stop = {**NOTICE, "kind": "early_stop", "turn": 3}
    store = Bound().use(monkeypatch)

    async def settled(_context: Any, _notice: delivery.Notice) -> str | None:
        return delivery.DELIVERED

    monkeypatch.setattr(delivery, "hand", store.hand)
    monkeypatch.setattr(delivery, "settled", settled)
    ctx = context()
    hub.listed += [{"notices": [stop]}] * 3
    hub.posted += [HubTransportError("unreachable"), {"state": "delivered"}]
    read = delivery.notice_of(stop)
    assert read is not None

    async def body() -> None:
        await delivery.run_once(ctx)
        await delivery.run_once(ctx)
        assert list(store.notices) == [read.prompt_id]
        await delivery.run_once(ctx)

    asyncio.run(body())
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    report = {"kind": "early_stop", "outcome": "delivered", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert (posts, store.notices, store.again) == ([report, report], {}, [])


def test_a_registered_continuation_never_settled_is_kept_bound_and_never_given_up(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335 at 80407f6, finding 8: a continuation registered with its turn whose outcome does not settle
    is asked again with every fetch after the hub stopped listing it, more often than `UNREPORTED_TRIES`, and stays
    bound: no count of the device gives it up. Once it settles its outcome is reported and it is unbound."""
    stop = {**NOTICE, "kind": "early_stop", "turn": 3}
    rounds = delivery.UNREPORTED_TRIES + 2
    asked: list[str] = []
    outcomes: list[str | None] = [None] * rounds + [delivery.HELD]
    store = Bound().use(monkeypatch)

    async def settled(_context: Any, notice: delivery.Notice) -> str | None:
        asked.append(notice.id)
        return outcomes.pop(0)

    monkeypatch.setattr(delivery, "hand", store.hand)
    monkeypatch.setattr(delivery, "settled", settled)
    ctx = context()
    hub.listed += [{"notices": [stop]}] + [{"notices": []}] * (rounds + 1)
    hub.posted += [{"state": "open"}]

    async def body() -> None:
        await delivery.run_once(ctx)  # registered: nothing settled yet
        for _ in range(rounds):
            await delivery.run_once(ctx)
            assert len(store.notices) == 1
        await delivery.run_once(ctx)  # settled at last: reported and unbound

    asyncio.run(body())
    held = {"kind": "early_stop", "outcome": "held", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert (asked, store.notices, outcomes) == ([KEY] * (rounds + 1), {}, [])
    assert ([call[2] for call in hub.calls if call[0] == "POST"], delivery.memory(ctx).tries) == ([held], {})
    assert ctx.log.lines == []


def test_a_hub_imposed_wait_never_exhausts_an_accepted_delivery(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2335 at 80407f6, findings 7 and 8: a bound continuation the guest accepted (`delivered`) whose
    report the hub refuses again and again with `Retry-After` (`503`), more often than `UNREPORTED_TRIES`, and rounds
    within the hub's time post nothing; its time is kept with the binding each time (`_waits`). Nothing counts these
    rounds and nothing gives it up: once the hub takes it, it is unbound and reported exactly once more."""
    stop = {**NOTICE, "kind": "early_stop", "turn": 3}
    refusals = delivery.UNREPORTED_TRIES + 2
    store = Bound().use(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])

    async def settled(_context: Any, _notice: delivery.Notice) -> str | None:
        return delivery.DELIVERED

    monkeypatch.setattr(delivery, "hand", store.hand)
    monkeypatch.setattr(delivery, "settled", settled)
    ctx = context()
    hub.listed += [{"notices": [stop]}] + [{"notices": []}] * (2 * refusals + 1)
    hub.posted += [HubRefusal(503, "unavailable", retry_after=30) for _ in range(refusals)] + [{"state": "delivered"}]

    async def body() -> None:
        await delivery.run_once(ctx)  # registered: nothing settled yet
        for _ in range(refusals):
            await delivery.run_once(ctx)  # posted and refused for 30 s
            await delivery.run_once(ctx)  # within the hub's time: nothing posted
            assert len(store.notices) == 1
            clock[0] += 31.0
        await delivery.run_once(ctx)  # taken: unbound

    asyncio.run(body())
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    report = {"kind": "early_stop", "outcome": "delivered", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert (posts, store.notices, store.waits) == ([report] * (refusals + 1), {}, [(KEY, 30.0)] * refusals)
    assert (delivery.memory(ctx).tries, delivery.memory(ctx).not_before) == ({}, {})


def test_a_fetch_whose_bindings_cannot_be_read_hands_and_reports_nothing(
    hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335 at 80407f6, finding 9 (`run_once`, `bound_failed`): the runner's store fails while the fetch
    reads the bindings. Nothing is handed or reported this round and the failure is logged; the next fetch reads them
    again and hands the listed notice."""
    failing = [True]
    store = Bound()

    async def read(context: Any, listed: Collection[str] = ()) -> dict[str, delivery.Notice]:
        if failing.pop(0):
            raise RuntimeError("store")
        return await store.read(context, listed)

    monkeypatch.setattr(delivery, "bound", read)
    hub.listed += [{"notices": [NOTICE]}] * 2
    hub.posted += [{"state": "delivered"}]
    RESULTS[:] = [True]
    ctx = context()
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert (handed, [call for call in hub.calls if call[0] == "POST"]) == ([], [])
    assert ctx.log.lines == ["runner.notices bound_failed error=RuntimeError"]
    failing.append(False)
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert [call[1] for call in handed] == [PROMPT]
    assert len([call for call in hub.calls if call[0] == "POST"]) == 1


def test_a_registered_continuation_whose_settling_fails_stays_kept(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    """#2335 (Review 1 of #2335 at 5706a02, finding 5): a failure while an unlisted registered continuation is settled
    ends only its round - logged `notice_failed`, nothing reported, still bound for the next fetch."""
    stop = {**NOTICE, "kind": "early_stop", "turn": 3}
    store = Bound().use(monkeypatch)

    async def settled(_context: Any, _notice: delivery.Notice) -> str | None:
        raise RuntimeError("store")

    monkeypatch.setattr(delivery, "hand", store.hand)
    monkeypatch.setattr(delivery, "settled", settled)
    ctx = context()
    hub.listed += [{"notices": [stop]}, {"notices": []}]

    async def body() -> None:
        await delivery.run_once(ctx)
        await delivery.run_once(ctx)

    asyncio.run(body())
    read = delivery.notice_of(stop)
    assert read is not None
    assert list(store.notices) == [read.prompt_id]
    assert [call for call in hub.calls if call[0] == "POST"] == []
    assert ctx.log.lines == [f"runner.notices notice_failed id={KEY} error=RuntimeError"]


def test_a_job_of_the_coordinator_is_handed_as_a_mode_s_prompt(hub: Hub, handed: list[Any]) -> None:
    """ADR-1417: a notice of the kind `coordinator` is handed unchanged with the cause of a mode's prompt."""
    job = {**ITEM, "kind": "coordinator", "covers": [KEY]}
    hub.listed += [{"notices": [job]}]
    hub.posted += [{"state": "delivered"}]
    RESULTS[:] = [True]
    assert asyncio.run(delivery.run_once(context())) == 1
    assert handed == [(SESSION, PROMPT, TEXT, speaker.check(speaker.PLATFORM + LINE), "mode")]
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "coordinator", "outcome": "delivered", "session_id": SESSION, "covers": [KEY]}]


def test_a_wake_of_the_supervision_is_handed_as_a_branch_notice(hub: Hub, handed: list[Any]) -> None:
    """ADR-1490: a notice of the kind `supervision` is handed unchanged with the cause of the branch keeper's notice."""
    wake = {**ITEM, "kind": "supervision", "covers": [KEY]}
    hub.listed += [{"notices": [wake]}]
    hub.posted += [{"state": "delivered"}]
    RESULTS[:] = [True]
    assert asyncio.run(delivery.run_once(context())) == 1
    assert handed == [(SESSION, PROMPT, TEXT, speaker.check(speaker.PLATFORM + LINE), "branch")]
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "supervision", "outcome": "delivered", "session_id": SESSION, "covers": [KEY]}]


def test_a_notice_of_the_guard_of_open_pull_requests_is_handed_as_a_mode_s_prompt(hub: Hub, handed: list[Any]) -> None:
    """ADR-1517: a notice of the kind `pull` is handed unchanged with the cause of a mode's prompt and reported
    `delivered` with its covers - what a runner of version 3 dropped."""
    order = {**ITEM, "kind": "pull", "covers": [KEY]}
    hub.listed += [{"notices": [order]}]
    hub.posted += [{"state": "delivered"}]
    RESULTS[:] = [True]
    assert asyncio.run(delivery.run_once(context())) == 1
    assert handed == [(SESSION, PROMPT, TEXT, speaker.check(speaker.PLATFORM + LINE), "mode")]
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "pull", "outcome": "delivered", "session_id": SESSION, "covers": [KEY]}]


def test_a_fetch_hands_the_hub_s_text_unchanged_and_reports_once(hub: Hub, handed: list[Any]) -> None:
    ctx = context()
    hub.listed += [{"notices": [NOTICE]}] * 3 + [{"notices": []}]
    hub.posted += [{"state": "open"}, {"state": "delivered"}]
    RESULTS[:] = [False, True, True]

    async def body() -> None:
        assert await delivery.run_once(ctx) == 1  # held: the session cannot take it now
        assert await delivery.run_once(ctx) == 1  # delivered
        assert await delivery.run_once(ctx) == 1  # delivered again (the same prompt ID): not reported twice
        assert await delivery.run_once(ctx) == 0
        assert delivery.memory(ctx).reported == {}  # the hub lists it no more: forgotten

    asyncio.run(body())
    line = speaker.check(speaker.PLATFORM + LINE)
    assert handed == [(SESSION, PROMPT, TEXT, line, "monitor")] * 3
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    expected = {"kind": "monitor", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert posts == [{**expected, "outcome": "held"}, {**expected, "outcome": "delivered"}]
    assert ctx.log.lines == []


def test_a_hub_that_cannot_be_asked_hands_nothing(hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    hub.listed += [HubRefusal(404, "not_found"), HubRefusal(404, "not_found"), HubTransportError("unreachable")]

    async def body() -> None:
        for _ in range(3):
            assert await delivery.run_once(ctx) == 0

    asyncio.run(body())
    assert ctx.log.lines == [
        "runner.notices fetch_refused code=not_found",
        "runner.notices fetch_failed error=HubTransportError",
    ]

    answers: list[Any] = [{"notices": "x"}, {"notices": [{"id": "bad"}, "x", {**NOTICE, "id": OLDER, "kind": "x"}]}]

    class Odd:
        """A hub that answers out of its contract: nothing is handed, each entry is logged by its ID only."""

        async def request(self, _method: str, _target: str, _body: Any = None) -> Any:
            return answers.pop(0)

    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=Odd()))
    assert asyncio.run(delivery.run_once(ctx)) == 0
    assert asyncio.run(delivery.run_once(ctx)) == 0
    assert ctx.log.lines[2:] == [
        "runner.notices notice_invalid id=",
        "runner.notices notice_invalid id=",
        f"runner.notices notice_invalid id={OLDER}",
    ]
    monkeypatch.setattr(delivery, "runtime", lambda _context: None)
    assert asyncio.run(delivery.run_once(ctx)) == 0
    notice = delivery.notice_of(NOTICE)
    assert notice is not None
    asyncio.run(delivery.report(ctx, notice, "delivered"))  # nobody to tell
    assert handed == []


def test_an_outcome_the_hub_did_not_take_is_reported_again(hub: Hub, handed: list[Any]) -> None:
    ctx = context()
    hub.listed += [{"notices": [NOTICE]}] * 3
    hub.posted += [HubTransportError("unreachable"), HubRefusal(404, "not_found")]
    RESULTS[:] = [True, True, True]

    async def body() -> None:
        await delivery.run_once(ctx)  # the hub could not be reached: told again with the next fetch
        await delivery.run_once(ctx)  # refused: the notice is no longer open, it counts as told
        await delivery.run_once(ctx)

    asyncio.run(body())
    assert len([call for call in hub.calls if call[0] == "POST"]) == 2
    assert len(handed) == 2  # the report failed: reported again, not handed again; told once the hub took it
    assert ctx.log.lines == [
        f"runner.notices report_failed id={KEY} error=HubTransportError",
        f"runner.notices report_refused id={KEY} code=not_found",
    ]


@pytest.mark.parametrize(
    ("refusal", "code"),
    [
        (HubRefusal(503, "unavailable", retry_after=1), "unavailable"),
        (HubRefusal(429, "rate_limited", retry_after=30), "rate_limited"),
    ],
)
def test_a_refusal_that_holds_is_reported_again_after_the_hub_s_time(
    hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch, refusal: HubRefusal, code: str
) -> None:
    """A `503` or `429` took nothing: the delivered notice is not handed again and its outcome is reported again once
    the hub's `Retry-After` has passed, never earlier; only the hub's answer makes it told (the regression of a
    temporary refusal recorded as told, after which the notice stayed listed forever)."""
    ctx = context()
    clock = [100.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])
    hub.listed += [{"notices": [NOTICE]}] * 4 + [{"notices": []}]
    hub.posted += [refusal, {"state": "delivered"}]
    RESULTS[:] = [True, True]

    async def body() -> None:
        await delivery.run_once(ctx)  # handed and delivered; the hub refuses the report for now
        assert delivery.memory(ctx).not_before == {(KEY, SESSION): 100.0 + refusal.retry_after}  # type: ignore[operator]
        clock[0] += refusal.retry_after - 0.5  # type: ignore[operator]
        await delivery.run_once(ctx)  # before the hub's time: nothing is sent
        clock[0] += 1
        await delivery.run_once(ctx)  # the hub takes it now
        await delivery.run_once(ctx)  # told: nothing more
        await delivery.run_once(ctx)
        kept = delivery.memory(ctx)
        assert (kept.reported, kept.delivered, kept.not_before) == ({}, {}, {})

    asyncio.run(body())
    assert len(handed) == 2  # once, and once more after it was told (the hub still listed it)
    posts = [call for call in hub.calls if call[0] == "POST"]
    assert len(posts) == 2
    assert ctx.log.lines == [f"runner.notices report_refused id={KEY} code={code}"]


def test_a_refusal_without_a_time_is_reported_with_the_next_fetch(hub: Hub, handed: list[Any]) -> None:
    ctx = context()
    hub.listed += [{"notices": [NOTICE]}] * 2
    hub.posted += [HubRefusal(500, "internal"), {"state": "delivered"}]
    RESULTS[:] = [True]

    async def body() -> None:
        await delivery.run_once(ctx)
        await delivery.run_once(ctx)

    asyncio.run(body())
    assert len(handed) == 1
    assert [call[2]["outcome"] for call in hub.calls if call[0] == "POST"] == ["delivered", "delivered"]


def test_a_failing_hand_over_ends_only_its_notice(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    hub.listed.append({"notices": [NOTICE]})

    async def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("guest gone")

    monkeypatch.setattr(drivers, "deliver", broken)
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert ctx.log.lines == [f"runner.notices notice_failed id={KEY} error=RuntimeError"]


def test_the_task_fetches_on_each_hint_and_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [task.name for task in tasks.TASKS] == ["notices"]
    assert {"notice_now": delivery.hint} == hints.HANDLERS
    stopping = asyncio.Event()
    rounds: list[int] = []

    async def run_once(_context: Any) -> int:
        rounds.append(len(rounds))
        if len(rounds) == 2:
            raise RuntimeError("hub broke")
        if len(rounds) == 3:
            stopping.set()
        return 0

    async def sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(delivery, "run_once", run_once)
    ctx = SimpleNamespace(log=Log(), stopping=stopping, host=SimpleNamespace(sleep=sleep))

    async def body() -> None:
        await delivery.hint(ctx, {"type": "notice_now"})
        await delivery.run(ctx)

    asyncio.run(body())
    assert rounds == [0, 1, 2]
    assert ctx.log.lines == ["runner.notices tick_failed error=RuntimeError"]
    assert delivery.memory(ctx) is delivery.memory(ctx)


def test_a_held_back_report_is_forgotten_with_its_notice(
    hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub no longer lists a notice whose report waits for the hub's time: nothing of it is kept once that time
    passed (Review 1 of #2335 at eb92495, finding 1: a bound continuation on no page keeps it until then)."""
    ctx = context()
    clock = [100.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])
    hub.listed += [{"notices": [NOTICE]}, {"notices": []}, {"notices": []}]
    hub.posted.append(HubRefusal(503, "unavailable", retry_after=60))
    RESULTS[:] = [True]

    async def body() -> None:
        await delivery.run_once(ctx)
        assert set(delivery.memory(ctx).not_before) == {(KEY, SESSION)}
        await delivery.run_once(ctx)
        assert set(delivery.memory(ctx).not_before) == {(KEY, SESSION)}  # the hub's time has not passed
        clock[0] = 160.0
        await delivery.run_once(ctx)

    asyncio.run(body())
    kept = delivery.memory(ctx)
    assert (kept.delivered, kept.not_before) == ({}, {})


MOVED = {**ITEM, "kind": "moved_target", "covers": [KEY]}
"""A moved-target answer of the hub (ADR-497, ADR-1316 P9b, `agent_hub.notices.moved_target`)."""


def test_a_moved_target_answer_is_handed_as_a_branch_notice(hub: Hub, handed: list[Any]) -> None:
    """ADR-1316 P9b: a notice of the kind `moved_target` is handed unchanged with the cause of the branch keeper's
    notice and the hub's line after the platform's prefix, and reported `delivered` with its covers - what a runner of
    version 10 drops."""
    hub.listed += [{"notices": [MOVED]}]
    hub.posted += [{"state": "delivered"}]
    RESULTS[:] = [True]
    ctx = context()
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert delivery.CAUSES["moved_target"] == "branch"
    assert handed == [(SESSION, PROMPT, TEXT, speaker.check(speaker.PLATFORM + LINE), "branch")]
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "moved_target", "outcome": "delivered", "session_id": SESSION, "covers": [KEY]}]
    kept = delivery.memory(ctx)
    assert (kept.delivered, kept.unreported) == ({}, {})


@pytest.mark.parametrize(
    ("lost", "taken"),
    [
        (HubRefusal(503, "unavailable"), {"state": "delivered"}),
        (HubTransportError("unreachable"), {"state": "delivered"}),
        (HubRefusal(503, "unavailable"), HubRefusal(404, "not_found")),
    ],
    ids=["busy-then-taken", "unreachable-then-taken", "busy-then-gone"],
)
def test_a_lost_delivery_of_a_moved_target_answer_reaches_the_hub_after_its_listing(
    hub: Hub, handed: list[Any], lost: Exception, taken: Any
) -> None:
    """The session took the answer, so the hub no longer lists it (it lists a moved-target answer only while the session
    has ended its turn); the `delivered` the hub could not take (its audit lock held: `503`, or the hub unreachable)
    is still reported with every later fetch until the hub takes it or answers `404`, so the session's audit names it
    and the hub's bound of answers in a row has it before its hold runs out (`answers_in_row` of
    `agent_hub.movedtarget.store`). It is never handed again."""
    ctx = context()
    hub.listed += [{"notices": [MOVED]}, {"notices": []}, {"notices": []}]
    hub.posted += [lost, taken]
    RESULTS[:] = [True]

    async def body() -> None:
        await delivery.run_once(ctx)  # handed; the report is lost
        assert set(delivery.memory(ctx).unreported) == {(KEY, SESSION)}
        await delivery.run_once(ctx)  # no longer listed: reported again, and the hub takes it (or it is gone)
        await delivery.run_once(ctx)  # told: nothing more

    asyncio.run(body())
    assert len(handed) == 1
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "moved_target", "outcome": "delivered", "session_id": SESSION, "covers": [KEY]}] * 2
    kept = delivery.memory(ctx)
    assert (kept.reported, kept.delivered, kept.unreported, kept.not_before) == ({}, {}, {}, {})


def test_a_job_of_a_prompt_whose_delivery_was_lost_is_not_handed_again_alone(
    monkeypatch: pytest.MonkeyPatch, handed: list[Any]
) -> None:
    """ADR-3486: the report of a prompt with two jobs is lost, then the job that names it is gone: the hub lists the
    other one under its own ID. It waits until the hub took the report with both jobs, and is never handed twice."""
    both = {**ITEM, "kind": "coordinator", "covers": [KEY, OLDER]}
    alone = {**both, "id": OLDER, "prompt_id": OLDER, "covers": [OLDER]}
    listed = [[both], [alone], []]
    lost: list[Exception] = [HubRefusal(503, "unavailable")]
    posts: list[tuple[str, Any]] = []

    class Jobs:
        async def request(self, method: str, target: str, body: Any = None) -> Any:
            if method == "GET":
                return {"notices": listed.pop(0)}
            posts.append((target.rsplit("/", 1)[-1], body["covers"]))
            if lost:
                raise lost.pop(0)
            return {"state": "delivered"}

    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=Jobs()))
    monkeypatch.setattr(delivery, "bound", Bound().read)
    monkeypatch.setattr(delivery, "taken", untaken)
    monkeypatch.setattr(delivery, "pending", unheld)
    RESULTS[:] = [True, True]
    ctx = context()

    async def body() -> None:
        for _ in range(3):
            await delivery.run_once(ctx)

    asyncio.run(body())
    assert len(handed) == 1
    assert posts == [(KEY, [KEY, OLDER])] * 2


@pytest.mark.parametrize("second", ["0193000c-0000-7000-8000-0000000000f9", OLDER], ids=["newer-id", "older-id"])
def test_a_note_whose_delivery_was_lost_is_not_handed_again_with_a_further_note(
    monkeypatch: pytest.MonkeyPatch, handed: list[Any], second: str
) -> None:
    """ADR-2925: the report of a handed note is lost, then another task writes a second note: the hub lists a notice
    that covers both, under the ID of the newer one. It waits until the hub took the lost report, which names the
    handed note alone; the next listing covers the second note, which is handed then, also when its ID is the older."""
    first = {**ITEM, "kind": "note", "covers": [KEY]}
    further = {**first, "id": second, "prompt_id": OLDER}
    both = {**(further if second > KEY else first), "covers": sorted([KEY, second])}
    listed = [[first], [both], [further | {"covers": [second]}]]
    lost: list[Exception] = [HubTransportError("unreachable")]
    posts: list[tuple[str, Any]] = []

    class Notes:
        async def request(self, method: str, target: str, body: Any = None) -> Any:
            if method == "GET":
                return {"notices": listed.pop(0)}
            posts.append((target.rsplit("/", 1)[-1], body["covers"]))
            if lost:
                raise lost.pop(0)
            return {"state": "delivered"}

    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=Notes()))
    monkeypatch.setattr(delivery, "bound", Bound().read)
    monkeypatch.setattr(delivery, "taken", untaken)
    RESULTS[:] = [True, True]
    ctx = context()

    async def body() -> None:
        for _ in range(3):
            assert await delivery.run_once(ctx) == 1

    asyncio.run(body())
    assert [call[1] for call in handed] == [PROMPT, OLDER]  # each note once
    assert posts == [(KEY, [KEY]), (KEY, [KEY]), (second, [second])]
    assert delivery.memory(ctx).unreported == {}


def test_a_held_delivery_of_a_moved_target_answer_waits_for_the_hub_s_time(
    hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `503` with `Retry-After` on a moved-target answer that is no longer listed: its report waits for the hub's
    time, kept with the answer, and then reaches the hub."""
    ctx = context()
    clock = [100.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])
    hub.listed += [{"notices": [MOVED]}, {"notices": []}, {"notices": []}]
    hub.posted += [HubRefusal(503, "unavailable", retry_after=30), {"state": "delivered"}]
    RESULTS[:] = [True]

    async def body() -> None:
        await delivery.run_once(ctx)
        await delivery.run_once(ctx)  # before the hub's time: nothing is sent, the answer is kept
        assert delivery.memory(ctx).not_before == {(KEY, SESSION): 130.0}
        clock[0] = 131.0
        await delivery.run_once(ctx)

    asyncio.run(body())
    assert len([call for call in hub.calls if call[0] == "POST"]) == 2
    assert delivery.memory(ctx).unreported == {}


def test_a_failing_report_of_an_unlisted_answer_ends_only_its_round(
    hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = context()
    hub.listed += [{"notices": [MOVED]}, {"notices": []}]
    hub.posted += [HubTransportError("unreachable")]
    RESULTS[:] = [True]
    asyncio.run(delivery.run_once(ctx))

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("store gone")

    monkeypatch.setattr(delivery, "report", broken)
    assert asyncio.run(delivery.run_once(ctx)) == 0
    assert ctx.log.lines[-1] == f"runner.notices notice_failed id={KEY} error=RuntimeError"
    assert set(delivery.memory(ctx).unreported) == {(KEY, SESSION)}


def test_a_notice_listed_for_another_session_is_handed_and_reported_anew(hub: Hub, handed: list[Any]) -> None:
    """The hub lists a notice for session ...a1, then - after a `404` on that report - for session ...a2: the device
    hands it to ...a2 and reports exactly one outcome for ...a2, which the hub takes (what it kept is per session)."""
    ctx = context()
    other = "0193000c-0000-7000-8000-0000000000a2"
    hub.listed += [{"notices": [NOTICE]}, {"notices": [{**NOTICE, "session_id": other}]}, {"notices": []}]
    hub.posted += [HubRefusal(404, "not_found"), {"state": "delivered"}]
    RESULTS[:] = [True, True]

    async def body() -> None:
        await delivery.run_once(ctx)  # handed to ...a1; the hub answers 404: told for ...a1
        await delivery.run_once(ctx)  # listed for ...a2: handed and reported anew
        assert delivery.memory(ctx).reported == {(KEY, other): "delivered"}
        await delivery.run_once(ctx)

    asyncio.run(body())
    assert [call[0] for call in handed] == [SESSION, other]
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert [post["session_id"] for post in posts] == [SESSION, other]
    assert delivery.memory(ctx).reported == {}


def test_a_moved_target_answer_is_held_while_the_session_no_longer_rests_at_its_turn_end(
    hub: Hub, handed: list[Any]
) -> None:
    """Review 2 of b188234, item 4: an answer to a turn end is handed only while the session still rests there; when a
    person's instruction waits or the session works again, it is reported `held` and never handed, so it cannot follow
    the person's prompt - the hub stops listing it once it learns of the new turn."""
    hub.listed += [{"notices": [MOVED]}, {"notices": [MOVED]}]
    hub.posted += [{"state": "open"}, {"state": "delivered"}]
    RESULTS[:] = [True]
    RESTS[:] = [False, True]
    ctx = context()
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert handed == []
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert len(handed) == 1
    outcomes = [call[2]["outcome"] for call in hub.calls if call[0] == "POST"]
    assert outcomes == ["held", "delivered"]


@dataclass
class Deliverer:
    """The parts of the prompt deliverer `delivery.rests` reads: its environment's transactions."""

    env: Any


class Env:
    def transaction(self) -> Any:
        return Transaction()


class Transaction:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_exc: object) -> None:
        return None


@pytest.mark.parametrize(
    ("deliverer", "waits", "state", "rests"),
    [
        (False, False, "idle", False),
        (True, True, "idle", False),
        (True, False, None, False),
        (True, False, "working", False),
        (True, False, "prompt_delivering", False),
        (True, False, "idle", True),
        (True, False, "suspended", True),
    ],
    ids=["no-deliverer", "instruction-waits", "no-session", "working", "delivering", "idle", "suspended"],
)
def test_a_session_rests_only_at_its_turn_end_with_no_instruction_waiting(
    monkeypatch: pytest.MonkeyPatch, deliverer: bool, waits: bool, state: str | None, rests: bool
) -> None:
    found = Deliverer(Env())
    monkeypatch.setattr(delivery, "deliverer_for", lambda _context: found if deliverer else None)

    async def instruction_waits(_deliverer: Any, session_id: str) -> bool:
        assert session_id == SESSION
        return waits

    async def get(_conn: Any, session_id: str) -> Any:
        assert session_id == SESSION
        return None if state is None else SimpleNamespace(state=state)

    monkeypatch.setattr(delivery, "instruction_waits", instruction_waits)
    monkeypatch.setattr(records, "get", get)
    assert asyncio.run(delivery.rests(context(), SESSION)) is rests


def test_an_unlisted_delivery_the_hub_keeps_refusing_is_given_up_after_its_tries(
    hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of b188234: a `delivered` the hub keeps refusing with another answer than `404` after the listing ended
    is reported again at most `UNREPORTED_TRIES` fetches, then given up, so the memory stays bounded."""
    monkeypatch.setattr(delivery, "UNREPORTED_TRIES", 2)
    ctx = context()
    hub.listed += [{"notices": [MOVED]}] + [{"notices": []}] * 4
    hub.posted += [HubRefusal(500, "internal")] * 3
    RESULTS[:] = [True]

    async def body() -> None:
        for _ in range(5):
            await delivery.run_once(ctx)

    asyncio.run(body())
    assert len([call for call in hub.calls if call[0] == "POST"]) == 3
    kept = delivery.memory(ctx)
    assert (kept.unreported, kept.tries, kept.delivered, kept.not_before) == ({}, {}, {}, {})
    assert f"runner.notices report_given_up id={KEY}" in ctx.log.lines
