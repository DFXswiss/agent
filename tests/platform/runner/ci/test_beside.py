"""The controller's socket beside the runner's main loop (`agent_runner.ci.beside`)."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.ci import beside
from agent_runner.ci.link import LinkRefused, LinkTimeout, RunnerLink
from agent_runner.github import review_records
from agent_runner.sync.http import HubRefusal

REPO, HEAD = "example-org/example-repo", "a" * 40
AT = "2026-12-31T10:00:00.000Z"
RECORDED = {
    "records": True,
    "head_sha": HEAD,
    "pull": {"number": 7, "head_sha": HEAD},
    "review1": {"at": AT, "defects": 0, "model": None, "counts": True, "clean": True},
    "review2": None,
}
Near = Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any]]]


@pytest.fixture
def path() -> Iterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix="cib-", dir="/tmp"))
    yield folder / "ci.sock"
    shutil.rmtree(folder, ignore_errors=True)


def _own(**near: Near) -> beside.Own:
    @asynccontextmanager
    async def own(_on_main: beside.OnMain) -> AsyncIterator[Mapping[str, Near]]:
        yield near

    return own


async def _no_handler(op: str, _body: Mapping[str, Any]) -> Mapping[str, Any]:
    raise AssertionError(f"{op} went to the main loop")


@asynccontextmanager
async def _serving(
    path: Path, handler: Any = _no_handler, own: beside.Own | None = None, failures: list[Any] | None = None
) -> AsyncIterator[beside.Beside]:
    def failed(op: str, error: BaseException) -> None:
        assert failures is not None, (op, error)
        failures.append((op, type(error).__name__, threading.get_ident()))

    found = await beside.serve(path, handler, gid=None, failed=failed, own=own or _own())
    try:
        yield found
    finally:
        await found.close()
    assert not found.thread.is_alive()


def test_a_blocked_main_loop_does_not_keep_the_controller_from_its_answer(path: Path) -> None:
    """Regression of 2026-12-31: the runner's main loop was busy, so `review` came later than the controller waits,
    poll after poll. Served in the main loop, the question below gets no answer until the block ends."""
    answered: list[tuple[dict[str, Any], float]] = []

    async def review(_body: Mapping[str, Any]) -> Mapping[str, Any]:
        await asyncio.sleep(0.01)
        return {"first": True, "records": True}

    def controller() -> None:
        answer = asyncio.run(RunnerLink(path, timeout=5.0).call("review", repo=REPO, sha=HEAD))
        answered.append((answer, time.monotonic()))

    async def main() -> float:
        async with _serving(path, own=_own(review=review)):
            asking = threading.Thread(target=controller)
            asking.start()
            time.sleep(1.0)  # nothing else runs in the main loop
            free = time.monotonic()
            await asyncio.to_thread(asking.join)
            return free

    free = asyncio.run(main())
    [(answer, at)] = answered
    assert answer["first"] is True
    assert at < free


def test_every_other_operation_runs_in_the_main_loop(path: Path) -> None:
    seen: list[tuple[str, int]] = []
    failures: list[Any] = []

    async def handler(op: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        seen.append((op, threading.get_ident()))
        if op == "refuse":
            raise LinkRefused("not_found")
        if op == "boom":
            raise RuntimeError("secret content must not travel")
        return {"echo": body.get("value")}

    async def main() -> None:
        async with _serving(path, handler, failures=failures):
            link = RunnerLink(path)
            assert (await link.call("capacity", value=3))["echo"] == 3
            assert (await link.call("review", value=4))["echo"] == 4  # nothing answers it in the thread
            with pytest.raises(LinkRefused, match="not_found"):
                await link.call("refuse")
            with pytest.raises(LinkRefused, match="internal"):
                await link.call("boom")

    asyncio.run(main())
    here = threading.get_ident()
    assert seen == [("capacity", here), ("review", here), ("refuse", here), ("boom", here)]
    assert failures == [("boom", "RuntimeError", here)]


class Slow:
    """Answers `review` after `wait` seconds and counts the questions it got."""

    def __init__(self, wait: float = 0.2, **answer: Any) -> None:
        self.wait = wait
        self.answer = answer or {"first": True, "records": True}
        self.refused = False
        self.asked = 0

    async def __call__(self, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.asked += 1
        number = self.asked
        await asyncio.sleep(self.wait)
        if self.refused:
            raise LinkRefused("not_ready")
        return {**self.answer, "number": number}


async def _give_up(path: Path) -> None:
    with pytest.raises(LinkTimeout):
        await RunnerLink(path, timeout=0.03).call("review", sha=HEAD)


def test_a_question_asked_again_joins_the_one_still_running(path: Path) -> None:
    slow = Slow()

    async def main() -> None:
        async with _serving(path, own=_own(review=slow)):
            await _give_up(path)
            assert (await RunnerLink(path).call("review", sha=HEAD))["number"] == 1
            assert (await RunnerLink(path).call("review", sha=HEAD))["number"] == 2  # heard once: read afresh
            assert (await RunnerLink(path).call("review", sha="b" * 40))["number"] == 3  # another question

    asyncio.run(main())


def test_a_late_answer_is_given_to_the_next_question_once(path: Path) -> None:
    slow = Slow(0.1)

    async def main() -> None:
        async with _serving(path, own=_own(review=slow)):
            await _give_up(path)
            await asyncio.sleep(0.3)
            assert (await RunnerLink(path, timeout=0.09).call("review", sha=HEAD))["number"] == 1
            assert (await RunnerLink(path).call("review", sha=HEAD))["number"] == 2

    asyncio.run(main())


@pytest.mark.parametrize("why", ["too_old", "unread", "refused"])
def test_what_is_no_answer_of_now_is_never_kept(path: Path, why: str) -> None:
    slow = Slow(0.1, **({"first": False, "records": True, "unread": "unreachable"} if why == "unread" else {}))
    slow.refused = why == "refused"
    now = [0.0]

    async def main() -> None:
        async with _serving(path, own=_own(review=slow)) as found:
            found.clock = lambda: now[0]
            await _give_up(path)
            await asyncio.sleep(0.3)
            slow.refused = False
            now[0] = beside.LATE_KEEP_S if why == "too_old" else 1.0
            assert (await RunnerLink(path).call("review", sha=HEAD))["number"] == 2

    asyncio.run(main())


OWNER = {"org_id": "o", "wg_id": "w", "task_id": "t", "session_id": "s"}


@pytest.mark.parametrize("late", ["kept", "joined"])
@pytest.mark.parametrize(
    ("op", "answer", "number"),
    [
        ("review", {"first": True}, 2),  # the comment rule: the hub may ask for records by now
        ("review", {"first": False, "records": True}, 2),
        ("pull", {"owner": None}, 2),  # the link may be registered by now, and the controller refuses for good
        ("pull", {"owner": OWNER}, 1),
    ],
)
def test_only_an_answer_that_still_holds_is_given_to_a_later_question(
    path: Path, late: str, op: str, answer: dict[str, Any], number: int
) -> None:
    slow = Slow(0.1, **answer)

    async def main() -> None:
        async with _serving(path, own=_own(**{op: slow})):
            with pytest.raises(LinkTimeout):
                await RunnerLink(path, timeout=0.03).call(op, number=7)
            if late == "kept":
                await asyncio.sleep(0.3)
            assert (await RunnerLink(path).call(op, number=7))["number"] == number

    asyncio.run(main())


def test_all_who_waited_for_an_answer_that_does_not_hold_share_one_new_read(path: Path) -> None:
    slow = Slow(0.3, first=False, records=True)

    async def main() -> None:
        async with _serving(path, own=_own(review=slow)):
            await _give_up(path)
            asking = [asyncio.create_task(RunnerLink(path).call("review", sha=HEAD)) for _ in range(3)]
            await asyncio.sleep(0.1)
            assert slow.asked == 1  # all three wait for the read that began before them
            assert [answer["number"] for answer in await asyncio.gather(*asking)] == [2, 2, 2]
            assert slow.asked == 2

    asyncio.run(main())


def test_an_answer_of_the_main_loop_for_one_who_stopped_waiting_in_the_thread_is_dropped(path: Path) -> None:
    """The waiter in the thread is cancelled while its call still runs in the main loop: the call's late end meets a
    future that is done, which no error of the thread's loop may come from."""
    failures: list[Any] = []
    errors: list[dict[str, Any]] = []

    async def main() -> None:
        release, ended = asyncio.Event(), asyncio.Event()

        async def blocked() -> Mapping[str, Any]:
            await release.wait()
            ended.set()
            return {"first": True}

        @asynccontextmanager
        async def own(on_main: beside.OnMain) -> AsyncIterator[Mapping[str, Near]]:
            async def impatient(_body: Mapping[str, Any]) -> Mapping[str, Any]:
                return await asyncio.wait_for(on_main(blocked), 0.05)

            async def patient(_body: Mapping[str, Any]) -> Mapping[str, Any]:
                return {"answers": True}

            yield {"review": impatient, "capacity": patient}

        async with _serving(path, own=own, failures=failures) as found:
            assert found.loop is not None
            found.loop.set_exception_handler(lambda _loop, context: errors.append(context))
            with pytest.raises(LinkRefused, match="internal"):
                await RunnerLink(path).call("review", sha=HEAD)
            release.set()
            await ended.wait()
            await asyncio.sleep(0.05)
            assert (await RunnerLink(path).call("capacity"))["answers"] is True

    asyncio.run(main())
    assert errors == []
    assert [(op, name) for op, name, _thread in failures] == [("review", "TimeoutError")]


def test_an_answer_given_again_is_kept_no_longer(path: Path) -> None:
    slow, now, body = Slow(0.01), [0.0], {"sha": HEAD}

    async def main() -> None:
        async with _serving(path, own=_own(review=slow)) as found:
            found.clock = lambda: now[0]
            loop = found.loop
            assert loop is not None

            async def lost() -> Any:
                answer = await found.handle("review", body)
                found._told("review", body, answer, False)
                return answer["number"]

            async def ask() -> Any:
                return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(lost(), loop))

            assert await ask() == 1
            now[0] = beside.LATE_KEEP_S - 1
            assert await ask() == 1
            now[0] = beside.LATE_KEEP_S
            assert await ask() == 2

    asyncio.run(main())


def test_a_thread_that_fails_after_it_listened_is_told_in_the_main_loop(path: Path) -> None:
    failures: list[Any] = []

    @asynccontextmanager
    async def own(_on_main: beside.OnMain) -> AsyncIterator[Mapping[str, Near]]:
        yield {}
        raise RuntimeError("the thread's own state")

    async def main() -> None:
        async with _serving(path, own=own, failures=failures):
            pass

    asyncio.run(main())
    assert failures == [("link", "RuntimeError", threading.get_ident())]


def test_a_socket_that_cannot_be_opened_is_told_to_the_task(path: Path) -> None:
    async def main() -> None:
        with pytest.raises(FileNotFoundError):
            await beside.serve(
                path.parent / "missing" / "ci.sock", _no_handler, gid=None, failed=lambda _op, _e: None, own=_own()
            )

    asyncio.run(main())
    assert not [thread for thread in threading.enumerate() if thread.name == "ci-link"]


def test_a_start_that_is_cancelled_before_the_thread_runs_ends_the_thread(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: `close` found nothing to end yet and waited for ever for a thread nobody ended."""
    gate, begun = threading.Event(), list[beside.Beside]()
    real = beside.Beside._run

    async def late(self: beside.Beside) -> None:
        begun.append(self)
        gate.wait(10)
        await real(self)

    monkeypatch.setattr(beside.Beside, "_run", late)

    async def main() -> bool:
        starting = asyncio.create_task(
            beside.serve(path, _no_handler, gid=None, failed=lambda _op, _e: None, own=_own())
        )
        while not begun:
            await asyncio.sleep(0.01)
        starting.cancel()
        ends = time.monotonic() + 5
        while not begun[0].closing and time.monotonic() < ends:
            await asyncio.sleep(0.01)
        gate.set()
        await asyncio.wait({starting}, timeout=5)
        ended = starting.cancelled()
        if not ended:  # so that the failure is no test that hangs
            loop, ending = begun[0].loop, begun[0].ending
            assert loop is not None
            assert ending is not None
            loop.call_soon_threadsafe(ending.set)
        return ended

    assert asyncio.run(main())
    assert not begun[0].thread.is_alive()
    assert not path.exists()


class Hub:
    """The thread's hub client."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.threads: list[int] = []
        self.closed = False

    async def request(self, _method: str, _target: str) -> Any:
        self.threads.append(threading.get_ident())
        return self.answer

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("records", [True, False])
def test_the_review_is_read_from_the_hub_in_the_thread_and_a_comment_in_the_main_loop(
    path: Path, monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    hub = Hub(RECORDED if records else {"records": False, "reason": "not_core"})
    monkeypatch.setattr(beside, "own_client", lambda _context: hub)
    monkeypatch.setattr(review_records, "PUBLISHED", [True])
    monkeypatch.setattr(review_records, "ASKS", [False])
    commented: list[int] = []

    async def comment(_body: Mapping[str, Any]) -> Mapping[str, Any]:
        commented.append(threading.get_ident())
        return {"first": True}

    area: Any = SimpleNamespace(commented=comment)

    async def main() -> dict[str, Any]:
        async with _serving(path, own=beside.answers(area, SimpleNamespace())):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await RunnerLink(path).call("review", repo=REPO, sha="x")
            return await RunnerLink(path).call("review", repo=REPO, sha=HEAD, number=7)

    answer = asyncio.run(main())
    answer.pop("id")
    here = threading.get_ident()
    assert len(hub.threads) == 1
    assert hub.threads != [here]
    assert hub.closed
    if records:
        assert (answer, commented) == ({"ok": True, "first": True, "records": True, "record": "clean"}, [])
    else:
        assert (answer, commented) == ({"ok": True, "first": True}, [here])


START = {
    "id": "01a2cb52-0000-7000-8000-000000000001",
    "repo": REPO,
    "number": 7,
    "head_sha": HEAD,
    "checks": ["lint"],
    "wg_id": "01a2cb52-0000-7000-8000-000000000002",
    "created_at": AT,
}


def test_the_starts_are_read_from_the_hub_in_the_thread_while_the_main_loop_is_blocked(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression of 2026-12-31: `starts` waited for the main loop as `review` did."""
    hub = Hub({"starts": [START], "past_review": [{**START, "age_ms": 1000}]})
    monkeypatch.setattr(beside, "own_client", lambda _context: hub)
    answered: list[tuple[dict[str, Any], float]] = []

    def controller() -> None:
        answered.append((asyncio.run(RunnerLink(path, timeout=5.0).call("starts")), time.monotonic()))

    async def main() -> float:
        async with _serving(path, own=beside.answers(SimpleNamespace(), SimpleNamespace())):  # type: ignore[arg-type]
            asking = threading.Thread(target=controller)
            asking.start()
            time.sleep(1.0)  # nothing else runs in the main loop
            free = time.monotonic()
            await asyncio.to_thread(asking.join)
            return free

    free = asyncio.run(main())
    [(answer, at)] = answered
    assert at < free
    assert [start["id"] for start in answer["starts"]] == [START["id"]]
    assert answer["past_review"][0]["age_ms"] == 1000  # who began the read counts from when it asked
    assert answer["action"] is True
    assert threading.get_ident() not in hub.threads


def test_a_failed_read_of_the_starts_is_logged_in_the_main_loop(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Refusing(Hub):
        async def request(self, _method: str, _target: str) -> Any:
            raise HubRefusal(503, "unavailable")

    monkeypatch.setattr(beside, "own_client", lambda _context: Refusing(None))
    logged: list[tuple[str, int]] = []
    area: Any = SimpleNamespace(log=lambda text: logged.append((text, threading.get_ident())))

    async def main() -> None:
        async with _serving(path, own=beside.answers(area, SimpleNamespace())):
            with pytest.raises(LinkRefused, match="hub_unavailable"):
                await RunnerLink(path).call("starts")

    asyncio.run(main())
    assert logged == [("runner.ci starts_failed code=unavailable", threading.get_ident())]


async def _give_up_starts(path: Path, **body: Any) -> None:
    with pytest.raises(LinkTimeout):
        await RunnerLink(path, timeout=0.03).call("starts", **body)


@pytest.mark.parametrize(("late", "after"), [("kept", 60.0), ("kept", 600.0), ("joined", 60.0)])
def test_a_late_list_of_starts_is_given_with_the_ages_of_now(path: Path, late: str, after: float) -> None:
    """The controller counts an age back from the moment it asked: without the time that passed since the read began, a
    start given before the pull request left its head would look like one given after it came back."""
    slow = Slow(0.1, starts=[], past_review=[{"id": "a", "age_ms": 1000}, {"id": "b", "age_ms": None}])
    now = [0.0]

    async def main() -> None:
        async with _serving(path, own=_own(starts=slow)) as found:
            found.clock = lambda: now[0]
            await _give_up_starts(path)
            if late == "kept":
                await asyncio.sleep(0.3)
            now[0] = after  # the next poll, also after one that took minutes
            answer = await RunnerLink(path).call("starts")
            ages = [int(after) * 1000 + 1000, None]
            assert (answer["number"], [start["age_ms"] for start in answer["past_review"]]) == (1, ages)

    asyncio.run(main())


@pytest.mark.parametrize("late", ["kept", "joined"])
def test_the_end_of_a_start_drops_every_list_read_before_it(path: Path, late: str) -> None:
    """Such a list still names the start; the controller forgot it with its end and would take it a second time."""
    slow = Slow(0.1, starts=[])

    async def ends(op: str, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"state": op}

    async def main() -> None:
        async with _serving(path, ends, own=_own(starts=slow)):
            await _give_up_starts(path)
            if late == "kept":
                await asyncio.sleep(0.3)
            assert (await RunnerLink(path).call("start_end"))["state"] == "start_end"
            assert (await RunnerLink(path).call("starts"))["number"] == 2
            await asyncio.sleep(0.2)  # the read from before the end is over by now and was not kept
            assert (await RunnerLink(path).call("starts"))["number"] == 3

    asyncio.run(main())


def test_a_fresh_question_never_gets_a_late_answer(path: Path) -> None:
    slow = Slow(0.1, starts=[])

    async def main() -> None:
        async with _serving(path, own=_own(starts=slow)):
            await _give_up_starts(path, fresh=True)
            await asyncio.sleep(0.3)
            assert (await RunnerLink(path).call("starts", fresh=True))["number"] == 2

    asyncio.run(main())


def test_a_device_without_a_hub_answers_everything_in_the_main_loop(path: Path) -> None:
    async def handler(op: str, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"op": op}

    async def main() -> None:
        area: Any = SimpleNamespace()
        async with _serving(path, handler, own=beside.answers(area, SimpleNamespace(identity=None))):
            assert (await RunnerLink(path).call("review", repo=REPO, sha=HEAD))["op"] == "review"

    asyncio.run(main())
