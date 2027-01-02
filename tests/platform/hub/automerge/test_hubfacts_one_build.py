"""The builds of one pass share no answer about a commit or a pull request (`hubfacts.one_build`, ADR-2939 "Requests of
a build"): two pull requests can have one head, and a workflow run that arrives between their builds is in the facts of
the second one.

Red on the old state: the second build took the empty list of the first one from the memo (`MEMO_S`), and its facts said
`light_missing` although they are newer than the delivery of the run, so nothing built them again soon."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks as check_rules
from agent_hub.pulls.github_app import RestAnswer
from agent_hub.records import outside_merge
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_hubfacts_memo import Clock, FakeApp
from tests.platform.hub.automerge.test_hubfacts_requests import (
    HEAD,
    NUMBER,
    REPO,
    STORED,
    WORKFLOW,
    Desk,
    GitHub,
    stored,
)
from tests.platform.hub.automerge.test_hubfacts_requests import world as draft_world
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
SECOND = 101
RUNS = f"/repos/{REPO}/actions/runs"
RUN = {**checks.workflow_run(1, "in_progress", 2, suite=500)["workflow_run"], "pull_requests": []}
"""A run GitHub links to no pull request counts for every one of its head."""
COMMIT = "/repos/o/r/commits/" + "a" * 40


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    hubfacts.reset()


def renumbered(value: Any) -> Any:
    """GitHub's answers of the first pull request as those of the second one, at the same head."""
    text = json.dumps(value)
    for name in ("pulls/{}", "issues/{}", '"number": {}'):
        text = text.replace(name.format(NUMBER), name.format(SECOND))
    return json.loads(text)


def shared_world() -> parity.World:
    """GitHub with two drafts of one head, which has no workflow run yet."""
    found = draft_world()
    for answers in (found.answers, found.lists):
        answers |= {renumbered(path): renumbered(value) for path, value in answers.items()}
    return found


class Arriving(GitHub):
    """GitHub, where the first workflow run of the head arrives right after the first answer without it."""

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        answer = await super().rest(path, params, keep=keep)
        if path.endswith("/actions/runs"):
            self.world.lists[f"{RUNS}?head_sha={HEAD}"] = [RUN]
        return answer


def test_a_run_that_arrives_between_two_builds_of_one_head_is_in_the_second(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert RUN["path"] == WORKFLOW
    monkeypatch.setattr(hubfacts, "at_once", lambda *_args, **_named: 1)  # one build after the other
    own = json.dumps({"number": SECOND})
    own_task = "t.id = (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.number = %s)"
    for table, change, which in (
        ("pr_involvement", "{}", own_task),
        ("core_pull_task", own, "t.number = %s"),
        ("core_pull", own, "t.number = %s"),
    ):
        stored.desk.execute(
            f"INSERT INTO hub.{table} SELECT n.* FROM hub.{table} t, jsonb_populate_record(t, %s::jsonb ||"
            f" jsonb_build_object('id', md5(t.id::text)::uuid)) n WHERE {which}",
            change, NUMBER,
        )  # fmt: skip
    github: Any = Arriving(shared_world())
    org: Any = {stored.repo: stored.desk.org}
    assert asyncio.run(hubfacts.build_due(stored.context, github, org)) == 2
    rows = stored.desk.rows("SELECT number, (facts ->> 'light_missing')::boolean, failure FROM hub.core_pull_facts")
    assert {number for number, _missing, _failure in rows} == {NUMBER, SECOND}
    # the build before the run says so and is built again by its delivery, the one after it knows the run
    assert sorted((missing, failure) for _number, missing, failure in rows) == [(False, None), (True, None)]


def test_the_builds_outside_the_core_list_share_none_either() -> None:
    read: Any = hubfacts.AppRead(Arriving(shared_world()), lambda: parity.NOW)  # type: ignore[arg-type]

    async def both() -> list[Any]:
        return [await outside_merge._build(read, (None, STORED, number), parity.NOW) for number in (NUMBER, SECOND)]

    (first, no_failure), (second, none_either) = asyncio.run(both())
    assert (no_failure, none_either) == (None, None)
    assert (first.facts["light_missing"], second.facts["light_missing"]) == (True, False)


@pytest.mark.parametrize(
    ("change", "unseen"),
    [
        ({}, True),
        ({"check-runs": {"check_runs": [], "total_count": 1}}, False),
        ({"check-runs": {"check_runs": []}}, False),
        ({"status": {"statuses": []}}, False),
        ({"status": {"statuses": [], "total_count": 1}}, False),
    ],
    ids=["whole", "a-run-missing", "runs-uncounted", "statuses-uncounted", "a-status-missing"],
)
def test_only_lists_that_read_whole_say_that_a_head_has_no_check(change: dict[str, Any], unseen: bool) -> None:
    """`checks.UNSEEN`, and what it does not say: the required workflow without a run stays `pending`."""
    world = shared_world()
    whole = {"check-runs": {"check_runs": [], "total_count": 0}, "status": {"statuses": [], "total_count": 0}}
    for commit in (HEAD, parity.MERGE):
        for name, answer in {**whole, **change}.items():
            world.answers[f"/repos/{REPO}/commits/{commit}/{name}"] = answer
    world.answers[RUNS] = {"workflow_runs": [], "total_count": 0}
    read: Any = hubfacts.AppRead(GitHub(world), lambda: parity.NOW)  # type: ignore[arg-type]
    found, failure = asyncio.run(outside_merge._build(read, (None, STORED, NUMBER), parity.NOW))
    assert failure is None
    assert found is not None
    assert found.facts.get(check_rules.UNSEEN, False) is unseen
    assert found.facts["checks"] in ("pending", "failure")


@pytest.mark.parametrize(
    ("path", "asked"),
    [
        ("/repos/o/r", 1),
        ("/repos/o/r/rules/branches/develop", 1),
        ("/repos/o/r/contents", 1),
        ("/repos/o/r/contents/src/a.py", 1),
        ("/repos/o/r/collaborators/someone/permission", 1),
        ("/repos/o/r/compare/a...b", 1),
        (COMMIT, 1),
        (f"{COMMIT}/check-runs", 2),
        (f"{COMMIT}/status", 2),
        (f"{COMMIT}/statuses", 2),
        ("/repos/o/r/actions/runs", 2),
        ("/repos/o/r/check-runs/7/annotations", 2),
        ("/repos/o/r/activity", 2),
        ("/repos/o/r/pulls/7", 2),
        ("/repos/o/r/pulls/7/reviews", 2),
        ("/repos/o/r/issues/7/comments", 2),
        ("/repos/o/r/commits/develop", 2),
        ("/repos/o/r/unknown", 2),
    ],
)
def test_what_the_builds_of_a_pass_share(path: str, asked: int) -> None:
    app = FakeApp({path: []})
    read = hubfacts.AppRead(app, Clock())  # type: ignore[arg-type]

    async def twice() -> None:
        for _ in range(2):
            await read.get(path)
            await read.items(path)

    async def run() -> None:
        for _ in range(2):
            with hubfacts.one_build():
                await twice()

    asyncio.run(run())
    assert len(app.calls) == 2 * asked  # the answer and the list, each once per build or once for both
    assert hubfacts.BUILD.get() == 0


def test_a_build_joins_no_read_another_build_has_in_flight() -> None:
    """A read on its way may have been answered at GitHub before the delivery that made the second build due."""
    path = f"{COMMIT}/check-runs"
    started, go = 0, asyncio.Event()

    class Slow(FakeApp):
        async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
            nonlocal started
            started += 1
            await go.wait()
            return await super().rest(path, params, keep=keep)

    read = hubfacts.AppRead(Slow({path: []}), Clock())  # type: ignore[arg-type]

    async def build() -> None:
        with hubfacts.one_build():
            await asyncio.gather(read.items(path), read.items(path))  # one build joins its own

    async def run() -> None:
        builds = asyncio.gather(build(), build())
        for _ in range(5):
            await asyncio.sleep(0)
        go.set()
        await builds

    asyncio.run(run())
    assert started == 2


def test_a_build_finds_its_own_pull_request_again() -> None:
    path = "/repos/o/r/pulls/7"
    read = hubfacts.AppRead(FakeApp({path: {"number": 7}}), Clock())  # type: ignore[arg-type]
    with hubfacts.one_build():
        asyncio.run(read.again(path))
        assert read.known(path) == {"number": 7}
        assert read.asked_at(path) is not None
    with hubfacts.one_build():
        assert read.known(path) is None
        assert read.asked_at(path) is None
