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

from agent_hub.automerge import hubfacts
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
        return found

    async def build_one(self, _context: Any, _read: Any, _org_of: Any, state: Any, job: int, **_named: Any) -> None:
        self.running += 1
        for _ in range(5):
            await asyncio.sleep(0)
        self.built.append(job)
        state.kept += 1
        self.running -= 1


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    found = Calls([])
    monkeypatch.setattr(hubfacts, "_take", found.take)
    monkeypatch.setattr(hubfacts, "_build_one", found.build_one)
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


def test_a_commit_is_read_once_and_kept_across_passes_without_its_patches() -> None:
    app = FakeApp(
        {COMMIT: {"sha": HEAD, "files": [{"filename": "a.py", "status": "modified", "patch": "@@ -1 +1 @@"}]}}
    )
    clock, cache = Clock(), KeptAnswers()
    first = asyncio.run(_read(app, clock, cache).get(COMMIT))
    assert first["files"][0]["patch"] == "@@ -1 +1 @@"  # the caller that read it gets GitHub's answer
    clock.now += timedelta(hours=5)
    second = _read(app, clock, cache)  # a later pass
    assert asyncio.run(second.get(COMMIT)) == {"sha": HEAD, "files": [{"filename": "a.py", "status": "modified"}]}
    assert app.calls == [COMMIT]
    assert second.settled == 1
    assert "patch" not in str(cache[next(iter(cache))])  # no code stays in the process (E-67)


def _entry(head: str, name: str = "a.py", **more: Any) -> dict[str, Any]:
    """An entry of GitHub's files of a pull request listed at `head`: its links name the head commit."""
    return {
        "filename": name,
        "status": "modified",
        "blob_url": f"https://github.com/{REPO}/blob/{head}/{name}",
        "raw_url": f"https://github.com/{REPO}/raw/{head}/{name}",
        "contents_url": f"https://api.github.com/repos/{REPO}/contents/{name}?ref={head}",
        **more,
    }


def test_the_files_of_a_pull_request_are_settled_per_head_and_base_for_at_most_an_hour() -> None:
    app = FakeApp({})
    clock, cache = Clock(), KeptAnswers()

    def files(head: str, base: str = "develop") -> list[Any]:
        app.answers[FILES] = [_entry(head, patch="+x")]  # GitHub lists the files at the head it holds
        found = _read(app, clock, cache)
        found.pin(REPO, 7, head, base)
        listed = asyncio.run(found.items(FILES, max_pages=30))
        hubfacts._confirm(found, REPO, 7, head, _pull(head, base))  # the build's last fresh read found the pin
        return listed

    files(HEAD)
    clock.now += timedelta(minutes=5)
    assert files(HEAD) == [_entry(HEAD)]  # without its patch
    assert len(app.calls) == 1
    files(OTHER)  # a new head is a new key
    files(HEAD, "main")  # so is another base branch
    assert len(app.calls) == 3
    clock.now += timedelta(seconds=hubfacts.FILES_SETTLED_S)
    files(HEAD)  # an hour after it was kept: read again
    assert len(app.calls) == 4


def _pull(head: str, base: str = "develop") -> dict[str, Any]:
    """GitHub's answer of the pull request as the build's last fresh read gets it (`hubfacts._confirm`)."""
    return {"head": {"sha": head}, "base": {"ref": base}}


def test_files_read_while_the_head_moved_are_never_kept_under_the_pinned_head() -> None:
    """Review 2 of #2617 (a merge blocker): GitHub answers the files of whatever head it holds, so a push between the
    build's first read (pinned H1) and its files read lists H2's files. The build's last fresh read finds H2 and ends
    `Moved`; before, H2's files stayed under H1 for an hour, and after a push back to H1 every build took them without a
    request - the protected paths of another head."""
    pushed = [_entry(OTHER, ".github/workflows/deploy.yml", patch="+x")]
    app = FakeApp({FILES: pushed})  # the files of H2, pushed while the build of H1 read
    clock, cache = Clock(), KeptAnswers()
    build = _read(app, clock, cache)
    build.pin(REPO, 7, HEAD, "develop")
    assert asyncio.run(build.items(FILES, max_pages=30))[0]["filename"] == ".github/workflows/deploy.yml"
    with pytest.raises(hubfacts.Moved):
        hubfacts._confirm(build, REPO, 7, HEAD, _pull(OTHER))  # the last fresh read finds H2
    assert len(cache) == 0  # nothing kept under H1
    app.answers[FILES] = [_entry(HEAD)]  # pushed back to H1 within the hour
    clock.now += timedelta(minutes=5)
    later = _read(app, clock, cache)
    later.pin(REPO, 7, HEAD, "develop")
    assert asyncio.run(later.items(FILES, max_pages=30)) == [_entry(HEAD)]
    assert len(app.calls) == 2  # asked GitHub again, never H2's list
    assert later.settled == 0


def test_files_listed_at_another_head_are_never_kept_even_when_the_head_came_back_within_the_build() -> None:
    """The member's case on #2617: the branch goes H1 -> H2 -> H1 within one build, so the build's first and last read
    both find H1 while the files read listed H2. Each entry names the commit GitHub listed it at, so `confirm` keeps
    only a list of the pinned head - whatever the pushes in between - and never an empty one, which names none."""
    app = FakeApp({FILES: [_entry(OTHER, ".github/workflows/deploy.yml")]})
    clock, cache = Clock(), KeptAnswers()
    for listed in ([_entry(OTHER, ".github/workflows/deploy.yml")], [], [_entry(HEAD), _entry(OTHER, "b.py")]):
        app.answers[FILES] = listed
        build = _read(app, clock, cache)
        build.pin(REPO, 7, HEAD, "develop")
        asyncio.run(build.items(FILES, max_pages=30))
        hubfacts._confirm(build, REPO, 7, HEAD, _pull(HEAD))  # the first and the last read both found H1
        clock.now += timedelta(seconds=hubfacts.MEMO_S)
    assert len(cache) == 0
    assert len(app.calls) == 3  # each pass asked GitHub, none took another head's list


def test_files_are_kept_only_for_the_pinned_head_and_base_the_last_read_confirms() -> None:
    app = FakeApp({FILES: [_entry(HEAD)]})
    clock, cache = Clock(), KeptAnswers()
    for confirmed in (_pull(HEAD, "main"), None):  # the base branch changed during the build; the build failed
        build = _read(app, clock, cache)
        build.pin(REPO, 7, HEAD, "develop")
        asyncio.run(build.items(FILES, max_pages=30))
        if confirmed is not None:
            hubfacts._confirm(build, REPO, 7, HEAD, confirmed)
        clock.now += timedelta(seconds=hubfacts.MEMO_S)
    assert len(cache) == 0
    build = _read(app, clock, cache)
    build.pin(REPO, 7, HEAD, "develop")
    asyncio.run(build.items(FILES, max_pages=30))
    build.pin(REPO, 7, OTHER, "develop")  # a new pin drops what the earlier one staged
    hubfacts._confirm(build, REPO, 7, OTHER, _pull(OTHER))
    assert len(cache) == 0
    assert len(app.calls) == 3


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


def test_without_a_pin_or_a_cache_nothing_is_settled() -> None:
    app = FakeApp({FILES: [], f"/repos/{REPO}/compare/main...{HEAD}": {"files": []}})
    clock, cache = Clock(), KeptAnswers()
    for _ in range(2):
        found = _read(app, clock, cache)
        asyncio.run(found.items(FILES, max_pages=30))  # no build pinned the head: the files are not settled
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
