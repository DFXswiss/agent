"""The follow-up of #2576 (the late facts of open heads, 2026-12-24): the to-dos of its reviews and the counted reads.

- The ETag cache of a client (`KeptAnswers.move_to_end`): a read beside another may have dropped the address it waited
  for; before, the `KeyError` ended the reader's pass (Review 2).
- How many builds read at once (`hubfacts.at_once`): one with the client of the one App of DFX Agent, whose requests
  are synchronous, so four builders only took turns there (Review 2).
- A failure of taking the next pull request ends the call once every builder ended, and none goes on unawaited
  (Reviews 1 and 2); a take that finds nothing ends the others' asking (`drained`); a call starts new builds for at
  most `PASS_S` (hint of Review 1).
- The code-bearing answers fixed by their SHAs stay across passes without their patches (`SETTLED`): a rebuild of a
  head that did not move sends none of these counted reads again; a read in flight is joined, not sent twice (hint of
  Review 2)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, standing
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.pulls.github_app import GitHubApp, KeptAnswers, RestAnswer

REPO = "invented-org/invented-core"
HEAD = "a" * 40
OTHER = "b" * 40
COMMIT = f"/repos/{REPO}/commits/{HEAD}"
FILES = f"/repos/{REPO}/pulls/7/files"


@dataclass
class Clock:
    now: datetime = datetime(2026, 12, 24, 15, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeApp:
    """The reader's App client as `AppRead` uses it: answers by path, every call recorded, each answer after a turn of
    the loop, so reads of several builds overlap."""

    answers: dict[str, Any] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.calls.append(path)
        await asyncio.sleep(0)
        return RestAnswer(self.answers[path])


def _read(app: FakeApp, clock: Clock, cache: KeptAnswers | None) -> hubfacts.AppRead:
    return hubfacts.AppRead(app, clock, settled=cache)  # type: ignore[arg-type]


def test_a_304_for_an_address_another_read_dropped_meanwhile_is_no_error() -> None:
    kept = KeptAnswers()
    key = ("/repos/o/r/pulls/1", ())
    kept.keep(key, ("etag", {"n": 1}, ""), 10, 4096, 1024)
    kept.keep(("/repos/o/r/pulls/2", ()), ("etag", {"n": 2}, ""), 10, 1, 1024)  # drops the first: one address at most
    assert key not in kept
    kept.move_to_end(key)  # the 304 of the first read, which waited for GitHub meanwhile
    assert list(kept) == [("/repos/o/r/pulls/2", ())]


def test_builds_read_at_once_only_where_the_client_sends_requests_beside_each_other() -> None:
    assert hubfacts.at_once(GitHubApp, held_back=False) == hubfacts.CONCURRENT
    assert hubfacts.at_once(ReaderApp, held_back=False) == 1  # synchronous on the reader's loop by design
    assert hubfacts.at_once(GitHubApp, held_back=True) == 1
    assert hubfacts.at_once(SimpleNamespace(), held_back=False) == hubfacts.CONCURRENT  # a test's stand-in


@dataclass
class Calls:
    """The stand-ins of `_take` and `_build_one` for `build_due` without a database."""

    jobs: list[Any]
    taken: int = 0
    built: list[int] = field(default_factory=list)
    running: int = 0

    def take(self, _context: Any, _org_of: Any, state: Any, *, changes: bool) -> Any:
        self.taken += 1
        if not self.jobs:
            return None
        found = self.jobs.pop(0)
        if isinstance(found, Exception):
            raise found
        state.taken.add((UUID(int=found), found))
        return SimpleNamespace(number=found, pull=SimpleNamespace(trigger="changed"), held=None, scene=None)

    async def build_one(self, _context: Any, _read: Any, _org_of: Any, state: Any, job: Any, **_named: Any) -> None:
        self.running += 1
        for _ in range(5):
            await asyncio.sleep(0)
        self.built.append(job.number)
        state.kept += 1
        self.running -= 1


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    found = Calls([])
    monkeypatch.setattr(hubfacts, "_take", found.take)
    monkeypatch.setattr(hubfacts, "_build_one", found.build_one)

    async def carry(*_args: Any) -> bool:
        return False

    # its jobs are only numbered
    monkeypatch.setattr(hubfacts, "_renew", lambda *_: False)
    monkeypatch.setattr(hubfacts, "_carry", carry)
    monkeypatch.setattr(hubfacts, "_follow", lambda *_: None)
    return found


def _context() -> Any:
    return SimpleNamespace(clock=Clock(), pool=None, config=SimpleNamespace(features=None))


ORG_OF = {UUID(int=1): UUID(int=2)}
APP: Any = SimpleNamespace()
"""The App client of `build_due`: no guard (not slow), concurrent reads; the stand-ins read nothing with it."""


def test_a_failure_of_taking_the_next_pull_request_ends_the_call_once_every_builder_ended(calls: Calls) -> None:
    calls.jobs = [1, 2, 3, RuntimeError("the database went away"), 5, 6]
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(RuntimeError, match="the database went away"):
            loop.run_until_complete(hubfacts.build_due(_context(), APP, ORG_OF))
        assert calls.running == 0  # no builder runs on after the call ended
        loop.run_until_complete(asyncio.sleep(0.01))
        assert sorted(calls.built) == [1, 2, 3]  # none started after the failure, none later on the reader's loop
        assert [task for task in asyncio.all_tasks(loop) if not task.done()] == []
    finally:
        loop.close()


def test_a_take_that_finds_nothing_due_ends_the_asking_of_every_builder(calls: Calls) -> None:
    calls.jobs = [1]
    assert asyncio.run(hubfacts.build_due(_context(), APP, ORG_OF)) == 1
    assert calls.taken == 2  # one take that found the job, one that found nothing; the others asked no more


def test_a_call_starts_new_builds_for_at_most_pass_s(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    calls.jobs = list(range(1, 25))
    ticks = iter([0.0, *([1.0] * 4), *([hubfacts.PASS_S + 1] * 100)])
    monkeypatch.setattr(hubfacts, "_monotonic", lambda: next(ticks))
    assert asyncio.run(hubfacts.build_due(_context(), APP, ORG_OF)) == hubfacts.CONCURRENT


def test_a_commit_is_read_once_and_kept_across_passes_without_its_files() -> None:
    app = FakeApp(
        {COMMIT: {"sha": HEAD, "files": [{"filename": "a.py", "status": "modified", "patch": "@@ -1 +1 @@"}]}}
    )
    clock, cache = Clock(), KeptAnswers()
    first = asyncio.run(_read(app, clock, cache).get(COMMIT))
    assert first["files"][0]["patch"] == "@@ -1 +1 @@"  # the caller that read it gets GitHub's answer
    clock.now += timedelta(hours=5)
    second = _read(app, clock, cache)  # a later pass
    # only what a rule reads of a commit is kept (`hubfacts._bare`)
    assert asyncio.run(second.get(COMMIT)) == {"sha": HEAD, "commit": {"committer": {"date": None}}, "parents": []}
    assert app.calls == [COMMIT]
    assert second.settled == 1
    assert "patch" not in str(cache[next(iter(cache))])  # no code stays in the process (E-67)


def test_githubs_own_list_of_the_files_is_read_again_by_every_pass() -> None:
    """Without the pull's answer of the same build there is no pair of SHAs to compare (`AppRead._pair`).

    The decision on #2617: GitHub lists the files of a pull request at whatever head it holds when asked, which no
    path names, and three reviews found three ways a kept list of one head served another (a push during the build, a
    push away and back within it, a file named after the head's SHA). So this list is never kept across passes - one
    counted read per rebuild, as before #2617 - and only the answers their own SHAs fix stay in `SETTLED`."""
    compare = f"/repos/{REPO}/compare/{OTHER}...{HEAD}"
    app = FakeApp({FILES: [{"filename": "a.py", "status": "modified", "patch": "+x"}], compare: {"files": []}})
    clock, cache = Clock(), KeptAnswers()
    for _ in range(3):
        found = _read(app, clock, cache)
        assert asyncio.run(found.items(FILES, max_pages=30))[0]["patch"] == "+x"
        asyncio.run(found.get(compare))
        clock.now += timedelta(seconds=hubfacts.MEMO_S)
    assert app.calls == [FILES, compare, FILES, FILES]  # the files every pass, the comparison of two SHAs once
    assert [key[0] for key in cache] == [f"one:{compare}"]
    assert not hasattr(hubfacts.AppRead, "pin")


def test_a_cancelled_first_caller_does_not_cancel_the_read_others_joined() -> None:
    """Hint of Reviews 1 and 2 of #2617: the first caller of a read awaits it shielded, as the joined ones do."""
    app = FakeApp({f"/repos/{REPO}": {"default_branch": "develop"}})
    found = _read(app, Clock(), None)

    async def both() -> Any:
        first = asyncio.ensure_future(found.get(f"/repos/{REPO}"))
        await asyncio.sleep(0)
        joined = asyncio.ensure_future(found.get(f"/repos/{REPO}"))
        await asyncio.sleep(0)
        first.cancel()
        return await joined

    assert asyncio.run(both()) == {"default_branch": "develop"}
    assert app.calls == [f"/repos/{REPO}"]


def test_a_read_whose_first_caller_was_cancelled_stays_the_one_in_flight() -> None:
    """Review 2 of #3676: three builds ask for one file, and the first is cancelled. Red before: its end took the read
    out of the ones in flight, so the third sent another request, and the second noted the time of that one for the
    older answer it got."""
    path, gate = f"/repos/{REPO}/contents/one.json", asyncio.Event()
    calls: list[str] = []

    async def rest(asked: str, _params: Any = None, **_named: Any) -> RestAnswer:
        calls.append(asked)
        await gate.wait()
        return RestAnswer({"n": len(calls)})

    app: Any = SimpleNamespace(rest=rest)
    clock = Clock()
    found, began = hubfacts.AppRead(app, clock), clock.now
    second, third = hubfacts.Used(), hubfacts.Used()

    async def build(used: hubfacts.Used) -> Any:
        hubfacts.USED.set(used)  # each build is a task with a context of its own
        return await found.get(path, {"ref": "develop"})

    async def turns() -> None:
        for _ in range(3):
            await asyncio.sleep(0)

    async def three() -> list[Any]:
        first = asyncio.ensure_future(build(hubfacts.Used()))
        await turns()
        joined = asyncio.ensure_future(build(second))
        await turns()
        first.cancel()
        await turns()
        clock.now += timedelta(seconds=20)
        last = asyncio.ensure_future(build(third))
        await turns()
        gate.set()
        return list(await asyncio.gather(joined, last))

    assert asyncio.run(three()) == [{"n": 1}, {"n": 1}]
    assert calls == [path]
    assert second.branches == third.branches == {"develop": began}
    assert found.flying == {}


@pytest.mark.parametrize("older", ["ends last", "ends first"])
def test_a_read_begun_before_a_changed_rule_answers_only_those_who_waited_for_it(older: str) -> None:
    """Review 2 of #3700. Red before: a build that began after the change took the answer in flight, and that answer
    was kept for the next one. Where the older read ends first, the newer one stays the read in flight, and a third
    build joins it (Review 2 of #3748)."""
    path = f"/repos/{REPO}/rules/branches/develop"
    gates = [asyncio.Event(), asyncio.Event()]
    calls: list[str] = []

    async def rest(asked: str, _params: Any = None, **_named: Any) -> RestAnswer:
        calls.append(asked)
        mine = len(calls)
        await gates[mine - 1].wait()
        return RestAnswer({"n": mine})

    app: Any = SimpleNamespace(rest=rest)
    found = hubfacts.AppRead(app, Clock())

    async def turns() -> None:
        for _ in range(9):
            await asyncio.sleep(0)

    async def one_after_the_other() -> list[Any]:
        before = asyncio.ensure_future(found.get(path))
        await turns()
        standing.said("repository_ruleset", b"{}")
        after = asyncio.ensure_future(found.get(path))
        await turns()
        [newer] = found.flying.values()
        if older == "ends last":
            gates[1].set()
            await turns()
            gates[0].set()
            return [await before, await after, await found.get(path)]
        gates[0].set()
        first = await before
        third = asyncio.ensure_future(found.get(path))
        await turns()
        assert list(found.flying.values()) == [newer]
        assert not third.done()
        gates[1].set()
        return [first, await after, await third]

    assert asyncio.run(one_after_the_other()) == [{"n": 1}, {"n": 2}, {"n": 2}]
    assert calls == [path, path]
    assert found.flying == {}


def test_a_later_read_changes_nothing_of_what_an_older_answer_rests_on() -> None:
    """The answer of the memory keeps its own time while the same address is asked anew (Review 2 of #3676)."""
    path, clock = f"/repos/{REPO}/contents/one.json", Clock()
    found = _read(FakeApp({path: {"n": 1}}), clock, None)

    async def twice() -> None:
        await found.get(path, {"ref": "develop"})
        [(_asked, _answer, before)] = found.memo.values()
        rests = before.asked
        clock.now += timedelta(seconds=hubfacts.MEMO_S + 1)
        await found.get(path, {"ref": "develop"})
        [(_asked, _answer, after)] = found.memo.values()
        assert (before.asked, after.asked) == (rests, clock.now)

    asyncio.run(twice())


def test_without_a_sha_path_or_a_cache_nothing_is_settled() -> None:
    app = FakeApp({FILES: [], f"/repos/{REPO}/compare/main...{HEAD}": {"files": []}})
    clock, cache = Clock(), KeptAnswers()
    for _ in range(2):
        found = _read(app, clock, cache)
        asyncio.run(found.items(FILES, max_pages=30))  # the files of a pull request: never settled
        asyncio.run(found.get(f"/repos/{REPO}/compare/main...{HEAD}"))  # a branch name moves: never settled
        clock.now += timedelta(seconds=hubfacts.MEMO_S)
    assert len(app.calls) == 4
    assert len(cache) == 0
    app.answers[COMMIT] = {"sha": HEAD, "files": []}
    for _ in range(2):
        asyncio.run(_read(app, clock, None).get(COMMIT))  # a read without `settled` keeps nothing across passes
    assert app.calls[4:] == [COMMIT, COMMIT]


def test_a_read_in_flight_is_joined_not_sent_twice() -> None:
    app = FakeApp({f"/repos/{REPO}": {"default_branch": "develop"}})
    found = _read(app, Clock(), None)

    async def both() -> list[Any]:
        return list(await asyncio.gather(found.get(f"/repos/{REPO}"), found.get(f"/repos/{REPO}")))

    first, second = asyncio.run(both())
    assert first == second == {"default_branch": "develop"}
    assert first is not second  # each caller its own copy
    assert app.calls == [f"/repos/{REPO}"]
