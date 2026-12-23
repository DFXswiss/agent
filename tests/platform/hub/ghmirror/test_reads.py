"""The hub's own reads of GitHub in comparison with the mirror (ADR-2032 package S8, first slice,
`agent_hub.ghmirror.reads`): every cause of an answer against the mirror's row on a real PostgreSQL, the settling time,
the pause during a rebuild, the bound of the waiting answers, the switches, the figures of the textfile and the two
consumers that hand their answers on - the facts build's read and the merge executor's look - without a change of
what they read.

Every answer is GitHub's REST answer of a pull request (`GET /repos/{o}/{r}/pulls/{n}`: the `pull_request` object of a
delivery, whose `base.repo` is the full repository object) or of a repository (`GET /repos/{o}/{r}`: a delivery's
`repository`), built from the GitHub double's payloads; the repository, the accounts and the texts are invented."""

from __future__ import annotations

import asyncio
import copy
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from psycopg_pool import ConnectionPool

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.automerge import hubfacts
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_FACTS_COMPARE, Switches
from agent_hub.ghmirror import facts, reads
from agent_hub.pulls.github_app import RestAnswer
from agent_hub.storage import textfile
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghmirror.support import MARKER, Connection, Sent, deliver, double, pull
from tests.platform.hub.merging import test_github_writer as merge_tests

NOW = FIXED_NOW
SETTLED = NOW + timedelta(seconds=reads.SETTLE_SECONDS)
BOTH = Switches("local", frozenset({GITHUB_MIRROR, GITHUB_MIRROR_FACTS_COMPARE}))


def iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


def answer_of(payload: dict[str, Any], **change: Any) -> dict[str, Any]:
    """GitHub's REST answer of the payload's pull request: its `pull_request` object with the full repository as its
    base's `repo`, as `GET /repos/{o}/{r}/pulls/{n}` answers; `change` replaces top-level fields."""
    found = copy.deepcopy(payload["pull_request"])
    found["base"] = {**found["base"], "repo": copy.deepcopy(payload["repository"])}
    found.update(change)
    return found


def opened(repo: Repo, number: int = 12, at: int = 2000, **change: Any) -> dict[str, Any]:
    return gh.pull_request(repo, pull(number, **change), "opened", at)


def witness(monkeypatch: pytest.MonkeyPatch, at: datetime = NOW, **options: Any) -> reads.Witness:
    """A witness of the test in place of the process's, switched on, whose answers are read at `at`."""
    found = reads.Witness(clock=lambda: at, **options)
    found.switch(True)
    monkeypatch.setattr(reads, "WITNESS", found)
    return found


def path_of(number: int = 12) -> str:
    return f"/repos/invented-org/mirror/pulls/{number}"


REPOSITORY_PATH = "/repos/invented-org/mirror"


def compared(writer: Connection, found: reads.Witness, now: datetime = SETTLED) -> list[tuple[str, str, str]]:
    """The settled answers of `found` compared in one transaction: (read, cause, fields) in the order they were read."""
    items = found.due(now)
    with writer.transaction():
        result = reads.compare(writer, items)
    assert result is not None
    return [(item.seen.read, item.cause, ",".join(item.fields)) for item in result]


def context(pool: ConnectionPool[Any], features: Switches = BOTH, now: datetime = SETTLED) -> SimpleNamespace:
    return SimpleNamespace(pool=pool, clock=FixedClock(now), config=SimpleNamespace(features=features))


# ------------------------------------------------------------------------------------------------- the causes


def test_every_cause_of_a_pull_request_against_the_mirror(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """One delivered pull request (12 at 2000) and the answers GitHub could give of it: the same, a later one with a
    change (the delivery is missing), an older one (the object changed after the read), one of the same time with
    another author (a projection's defect) or only another base commit; a pull request no delivery named, and one of a
    repository the mirror does not hold."""
    repo = double()
    payload = opened(repo)
    deliver(writer, [Sent("pull_request", payload)], NOW)
    other = Repo("Invented-Org", "Elsewhere", 8, 70, "Organization", False, "main", None, 0)
    found = witness(monkeypatch)
    base = answer_of(payload)
    for answer in (
        base,
        answer_of(opened(repo, at=3000, draft=True)),
        answer_of(opened(repo, at=1500, draft=True)),
        answer_of(opened(repo, user="someone")),
        {**base, "base": {**base["base"], "sha": "e" * 40}},
        answer_of(opened(repo, 13)),
        answer_of(gh.pull_request(other, pull(14), "opened", 2000)),
    ):
        found.seen(reads.FACTS, path_of(), None, answer)
    assert compared(writer, found) == [
        ("pull", "equal", ""),
        ("pull", "mirror_behind", "draft"),
        ("pull", "read_older", "draft"),
        ("pull", "projection", "author_id,author_login"),
        ("pull", "base_sha", "base_sha"),
        ("pull", "not_projected", ""),
        ("pull", "repository_unknown", ""),
    ]


def test_labels_are_compared_as_a_set_and_every_field_of_the_answer_counts(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = double()
    payload = gh.pull_request(repo, pull(12, labels=["ci", "new"]), "labeled", 2000)
    deliver(writer, [Sent("pull_request", payload)], NOW)
    found = witness(monkeypatch)
    turned = answer_of(payload)
    turned["labels"] = list(reversed(turned["labels"]))
    found.seen(reads.MERGE, path_of(), None, turned)
    retitled = answer_of(payload, title="Another title")
    found.seen(reads.MERGE, path_of(), None, retitled)
    merged = answer_of(payload, merged=True, merge_commit_sha="f" * 40, state="closed")
    found.seen(reads.MERGE, path_of(), None, merged)
    assert compared(writer, found) == [
        ("pull", "equal", ""),
        ("pull", "projection", "text_digest"),
        ("pull", "projection", "state,merged,merge_sha"),
    ]


def test_a_known_tie_of_the_mirror_is_its_own_cause(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = double()
    first = gh.pull_request(repo, pull(12, labels=["a"]), "labeled", 2000)
    second = gh.pull_request(repo, pull(12, labels=["b"]), "labeled", 2000)
    deliver(writer, [Sent("pull_request", first), Sent("pull_request", second)], NOW)
    found = witness(monkeypatch)
    found.seen(reads.FACTS, path_of(), None, answer_of(gh.pull_request(repo, pull(12, labels=["z"]), "labeled", 2000)))
    kept = writer.execute("SELECT labels FROM hub.gh_pull WHERE id = 1212").fetchone()
    assert kept is not None
    found.seen(reads.FACTS, path_of(), None, answer_of(first if list(kept[0]) == ["a"] else second))
    assert compared(writer, found) == [("pull", "tie", "label_ids,labels"), ("pull", "equal", "")]


def test_every_cause_of_a_repository_against_the_mirror(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository's answer alone (no pull request in the pass): the same, one changed later (missing delivery), one
    changed before the mirror's fact, one of the same time with another default branch, and one the mirror lacks."""
    repo = double()
    payload = opened(repo)
    deliver(writer, [Sent("pull_request", payload)], NOW)
    found = witness(monkeypatch)
    same = copy.deepcopy(payload["repository"])
    for answer in (
        same,
        {**same, "default_branch": "develop", "updated_at": iso(5000)},
        {**same, "archived": True, "updated_at": "1969-12-31T00:00:00Z"},
        {**same, "default_branch": "trunk"},
        gh.repository(Repo("Invented-Org", "Elsewhere", 8, 70, "Organization", False, "main", None, 0))["repository"],
    ):
        found.seen(reads.FACTS, REPOSITORY_PATH, None, answer)
    assert compared(writer, found) == [
        ("repository", "equal", ""),
        ("repository", "mirror_behind", "default_ref"),
        ("repository", "read_older", "archived"),
        ("repository", "projection", "default_ref"),
        ("repository", "not_projected", ""),
    ]


def test_cause_of_names_the_cause_without_a_row() -> None:
    fact = reads.fact_of(reads.PULL, answer_of(opened(double())))
    assert isinstance(fact, facts.PullFact)
    assert reads.cause_of(fact, None) == ("not_projected", ())
    assert reads.cause_of(fact, None, repository_known=False) == ("repository_unknown", ())
    repository = reads.fact_of(reads.REPOSITORY, opened(double())["repository"])
    assert isinstance(repository, facts.RepoFact)
    assert reads.cause_of(repository, None, repository_known=False) == ("not_projected", ())


# ------------------------------------------------------------------------------------------------- what is seen


def test_only_a_pull_request_or_a_repository_without_a_query_is_a_read() -> None:
    assert reads.read_of("/repos/o/r/pulls/7", None) == "pull"
    assert reads.read_of("/repos/o/r", {}) == "repository"
    assert reads.read_of("/repos/o/r/pulls/7", {"page": 2}) is None
    assert reads.read_of("/repos/o/r/pulls/7/files", None) is None
    assert reads.read_of("/repos/o/r/pulls/x", None) is None
    assert reads.read_of("/repos/o", None) is None
    assert reads.read_of("/graphql", None) is None


def test_the_answer_is_read_as_the_mirror_reads_a_delivery_and_keeps_no_text() -> None:
    payload = opened(double())
    fact = reads.fact_of(reads.PULL, answer_of(payload))
    assert isinstance(fact, facts.PullFact)
    assert fact == facts.read("pull_request", payload).pull  # the same reader, the same facts as the delivery's
    assert MARKER not in repr(fact)
    assert reads.fact_of(reads.PULL, payload["pull_request"]) is None  # its base names no full repository
    assert reads.fact_of(reads.PULL, answer_of(payload, draft="no")) is None
    assert reads.fact_of(reads.PULL, [1]) is None
    assert reads.fact_of(reads.REPOSITORY, {"id": 7}) is None
    assert reads.fact_of(reads.REPOSITORY, "x") is None


def test_seen_keeps_an_answer_counts_an_unreadable_one_and_ignores_every_other_read() -> None:
    found = reads.Witness(clock=lambda: NOW)
    answer = answer_of(opened(double()))
    found.seen(reads.FACTS, path_of(), None, answer)  # switched off: nothing
    assert (found.waiting(), found.counts()) == (0, {})
    found.switch(True)
    found.seen(reads.FACTS, path_of(), None, answer)
    found.seen(reads.FACTS, path_of(), {"page": 1}, answer)
    found.seen(reads.FACTS, "/repos/o/r/pulls/7/files", None, [])
    found.seen(reads.MERGE, path_of(), None, {"merged": True})
    assert found.waiting() == 1
    assert found.counts() == {("merge", "pull", "unreadable"): 1}
    [seen] = found.due(SETTLED)
    assert (seen.consumer, seen.read, seen.at, seen.repository_id) == ("facts", "pull", NOW, 7)


def test_seen_never_raises_and_stops_when_switched_off_meanwhile(caplog: pytest.LogCaptureFixture) -> None:
    def broken() -> datetime:
        raise RuntimeError("clock")

    found = reads.Witness(clock=broken)
    found.switch(True)
    with caplog.at_level(logging.WARNING, logger="agent_hub.ghmirror.reads"):
        found.seen(reads.FACTS, path_of(), None, answer_of(opened(double())))
    assert 'agent_hub_github_mirror_reads_failures_total{stage="seen"} 1' in found.lines()
    assert caplog.messages == ["ghmirror.reads stage=seen failed (RuntimeError)"]

    def switching() -> datetime:
        late.switch(False)
        return NOW

    late = reads.Witness(clock=switching)
    late.switch(True)
    late.seen(reads.FACTS, path_of(), None, answer_of(opened(double())))
    late.switch(True)
    assert (late.waiting(), late.counts()) == (0, {})


def test_at_most_the_bound_waits_and_one_more_is_dropped() -> None:
    found = reads.Witness(clock=lambda: NOW, max_waiting=1)
    found.switch(True)
    answer = answer_of(opened(double()))
    found.seen(reads.FACTS, path_of(), None, answer)
    found.seen(reads.FACTS, path_of(), None, answer)
    assert (found.waiting(), found.dropped) == (1, 1)
    assert "agent_hub_github_mirror_reads_dropped_total 1" in found.lines()


def test_answers_put_back_keep_the_bound_and_drop_the_newest() -> None:
    times = iter([NOW, NOW, NOW + timedelta(seconds=1), NOW + timedelta(seconds=1)])
    found = reads.Witness(clock=lambda: next(times), max_waiting=2)
    found.switch(True)
    for number in (1, 2):
        found.seen(reads.FACTS, path_of(number), None, answer_of(opened(double(), number)))
    taken = found.due(SETTLED)
    assert [item.fact.id for item in taken] == [1201, 1202]
    for number in (3, 4):
        found.seen(reads.FACTS, path_of(number), None, answer_of(opened(double(), number)))
    found.put_back(taken)
    assert (found.waiting(), found.dropped) == (2, 2)
    assert [item.fact.id for item in found.due(SETTLED + timedelta(seconds=1))] == [1201, 1202]


def test_an_answer_waits_its_settling_time_and_goes_back_in_its_order() -> None:
    times = iter([NOW, NOW + timedelta(seconds=1), NOW + timedelta(seconds=2)])
    found = reads.Witness(clock=lambda: next(times))
    found.switch(True)
    for number in (1, 2, 3):
        found.seen(reads.FACTS, path_of(number), None, answer_of(opened(double(), number)))
    assert found.due(SETTLED - timedelta(seconds=1)) == []
    taken = found.due(SETTLED + timedelta(seconds=1))
    assert [item.fact.id for item in taken] == [1201, 1202]  # read at most SETTLE_SECONDS before
    found.put_back(taken)
    assert [item.fact.id for item in found.due(SETTLED + timedelta(seconds=2), limit=2)] == [1201, 1202]
    assert [item.fact.id for item in found.due(SETTLED + timedelta(seconds=2))] == [1203]
    found.switch(False)
    found.put_back(taken)  # switched off: dropped with the rest
    found.counted([reads.Found(taken[0], reads.EQUAL)])
    found.switch(True)
    assert (found.waiting(), found.counts()) == (0, {})


def test_the_figures_name_every_series_from_zero_and_nothing_while_off() -> None:
    found = reads.Witness(clock=lambda: NOW)
    assert found.lines() == []
    found.switch(True)
    found.seen(reads.FACTS, path_of(), None, answer_of(opened(double())))
    [seen] = found.due(SETTLED)
    found.counted([reads.Found(seen, reads.MIRROR_BEHIND, ("draft",))])
    lines = found.lines()
    series = [line for line in lines if line.startswith(f"{reads.READS_NAME}{{")]
    assert len(series) == len(reads.CONSUMERS) * len(reads.READS) * len(reads.CAUSES)
    assert f'{reads.READS_NAME}{{consumer="facts",read="pull",cause="mirror_behind"}} 1' in lines
    assert f'{reads.READS_NAME}{{consumer="merge",read="repository",cause="equal"}} 0' in lines
    assert f"{reads.WAITING_NAME} 0" in lines
    assert 'agent_hub_github_mirror_reads_failures_total{stage="compare"} 0' in lines
    assert all(MARKER not in line for line in lines)
    found.switch(False)
    assert found.lines() == []


def test_the_textfile_writes_the_figures_of_the_process_only_while_on(
    hub_pool: ConnectionPool[Any], tmp_path: Path
) -> None:
    reads.WITNESS.clock = lambda: NOW  # the process's witness, reset by `comparison_of_own_reads` after the test
    reads.WITNESS.switch(True)
    reads.WITNESS.seen(reads.FACTS, path_of(), None, answer_of(opened(double())))
    [seen] = reads.WITNESS.due(SETTLED)
    reads.WITNESS.counted([reads.Found(seen, reads.EQUAL)])
    with hub_pool.connection() as connection:
        text = textfile.write(connection, tmp_path, NOW.timestamp()).read_text(encoding="utf-8")
    assert f'{reads.READS_NAME}{{consumer="facts",read="pull",cause="equal"}} 1' in text
    reads.WITNESS.switch(False)
    with hub_pool.connection() as connection:
        text = textfile.write(connection, tmp_path, NOW.timestamp()).read_text(encoding="utf-8")
    assert "agent_hub_github_mirror_reads" not in text


# ------------------------------------------------------------------------------------------------- the job


def test_a_pass_compares_the_settled_answers_counts_them_and_logs_each_difference_without_a_value(
    hub_pool: ConnectionPool[Any],
    writer: Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = double()
    payload = opened(repo)
    deliver(writer, [Sent("pull_request", payload)], NOW)
    found = witness(monkeypatch)
    found.seen(reads.FACTS, path_of(), None, answer_of(payload))
    found.seen(reads.FACTS, path_of(), None, answer_of(opened(repo, at=3000, draft=True)))
    found.seen(reads.MERGE, path_of(), None, answer_of(opened(repo, at=3000, user="someone")))
    monkeypatch.setattr(reads, "LOGGED_PER_PASS", 1)
    assert reads.run(context(hub_pool), clock=lambda: SETTLED - timedelta(seconds=1)) == 0  # not settled yet
    with caplog.at_level(logging.WARNING, logger="agent_hub.ghmirror.reads"):
        assert reads.run(context(hub_pool)) == 3
    assert found.counts() == {
        ("facts", "pull", "equal"): 1,
        ("facts", "pull", "mirror_behind"): 1,
        ("merge", "pull", "mirror_behind"): 1,
    }
    assert caplog.messages == [
        "ghmirror.reads consumer=facts read=pull cause=mirror_behind repository_id=7 object_id=1212 fields=draft"
    ]
    assert reads.run(context(hub_pool)) == 0  # nothing waits any more


@pytest.mark.parametrize(
    "state",
    [
        "rebuild_requested_at = now()",
        "clearing = true, clear_table = 'gh_pull', cleared_through = 0, replay_until = 3",
        "replay_until = 3",
    ],
    ids=["requested", "clearing", "replaying"],
)
def test_a_pass_waits_while_the_mirror_is_rebuilt(
    hub_pool: ConnectionPool[Any], writer: Connection, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    payload = opened(double())
    deliver(writer, [Sent("pull_request", payload)], NOW)
    found = witness(monkeypatch)
    found.seen(reads.FACTS, path_of(), None, answer_of(payload))
    writer.execute(f"UPDATE hub.gh_position SET {state} WHERE name = 'projector'")
    assert reads.run(context(hub_pool)) == 0
    assert (found.waiting(), found.counts()) == (1, {})
    writer.execute(
        "UPDATE hub.gh_position SET rebuild_requested_at = NULL, clearing = false, clear_table = NULL,"
        " cleared_through = NULL, replay_until = NULL WHERE name = 'projector'"
    )
    assert reads.run(context(hub_pool)) == 1
    assert found.counts() == {("facts", "pull", "equal"): 1}


def test_a_pass_waits_after_a_failure(
    hub_pool: ConnectionPool[Any], writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = opened(double())
    deliver(writer, [Sent("pull_request", payload)], NOW)
    found = witness(monkeypatch)
    found.seen(reads.FACTS, path_of(), None, answer_of(payload))

    def failing(connection: Any, items: Any) -> None:
        raise RuntimeError("database")

    with monkeypatch.context() as patched:
        patched.setattr(reads, "compare", failing)
        assert reads.run(context(hub_pool)) == 0
    assert (found.waiting(), found.counts()) == (1, {})
    assert 'agent_hub_github_mirror_reads_failures_total{stage="compare"} 1' in found.lines()
    assert reads.run(context(hub_pool)) == 1
    assert found.counts() == {("facts", "pull", "equal"): 1}


def test_the_job_compares_only_while_both_switches_are_on(
    hub_pool: ConnectionPool[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = witness(monkeypatch)
    found.seen(reads.FACTS, path_of(), None, answer_of(opened(double())))
    for features in (
        Switches("local", frozenset({GITHUB_MIRROR})),
        Switches("local", frozenset({GITHUB_MIRROR_FACTS_COMPARE})),
    ):
        found.switch(True)
        found.seen(reads.FACTS, path_of(), None, answer_of(opened(double())))
        reads.run_job(context(hub_pool, features))
        assert (found.on, found.waiting(), found.lines()) == (False, 0, [])
    reads.run_job(context(hub_pool))
    assert found.on is True


# ------------------------------------------------------------------------------------------------- the consumers


class FakeApp:
    """The reader's App client as `hubfacts.AppRead` uses it (`rest`), with one answer per path."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        return RestAnswer(copy.deepcopy(self.answers[path]))


def test_the_facts_build_hands_each_answer_on_and_reads_it_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = opened(double())
    answer = answer_of(payload)
    app = FakeApp({path_of(): answer, REPOSITORY_PATH: payload["repository"]})
    read = hubfacts.AppRead(app, lambda: NOW)  # type: ignore[arg-type]
    found = witness(monkeypatch)
    assert asyncio.run(read.get(path_of())) == answer
    assert asyncio.run(read.get(path_of())) == answer  # from the memo: no answer of GitHub, nothing handed on
    assert asyncio.run(read.fresh(path_of())) == answer
    assert asyncio.run(read.get(REPOSITORY_PATH)) == payload["repository"]
    assert [(item.consumer, item.read) for item in found.due(SETTLED)] == [
        ("facts", "pull"),
        ("facts", "pull"),
        ("facts", "repository"),
    ]


def test_the_merge_executors_look_hands_its_answer_on_and_decides_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    found = witness(monkeypatch)
    github = merge_tests.GitHub()
    request = merge_tests.REQUEST
    body = {"merged": True, "head": {"sha": request.head_sha}, "merge_commit_sha": "c" * 40}
    github.on("GET", merge_tests.PULL, httpx.Response(200, json=body))
    assert merge_tests.writer(github).merged_at(request) == "c" * 40
    assert found.counts() == {("merge", "pull", "unreadable"): 1}  # this answer names no base repository
    complete = answer_of(opened(double(), 7))
    github.on("GET", merge_tests.PULL, httpx.Response(200, json=complete))
    assert merge_tests.writer(github).merged_at(request) is None
    [seen] = found.due(SETTLED)
    assert (seen.consumer, seen.read, seen.fact.id) == ("merge", "pull", 1207)
