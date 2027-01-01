"""#4601: the facts of a pull request name the tip of the base they were judged at (`hubfacts.BASE_TIP`), and a missing
definition of the checks at a fresh tip is not final too early (`hubfacts.AppRead._defines`).

The world is the one of `test_hubfacts_backend`; the reads of the definition run through the hub's own `AppRead` over a
client in memory that counts its requests.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import pytest

from agent_hub.automerge import check_details, hubfacts
from agent_hub.automerge.rules import gate
from agent_hub.pulls import told
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from tests.platform.hub.automerge import test_hubfacts_backend as world
from tests.platform.hub.automerge.test_hubfacts_backend import (
    A_DEFINITION,
    B_DEFINITION,
    JUDGED,
    MOVED,
    OTHER,
    TIP,
    AtSha,
    JudgedRules,
    build,
    built_with_faults,
    finished,
    stamped_by,
)
from tests.platform.hub.automerge.test_hubfacts_build import HEAD, NOW

rules, controller = world.rules, world.controller

SAME = {TIP: A_DEFINITION, MOVED: A_DEFINITION}


# -- the tip the facts were judged at --------------------------------------------------------------------------------


@pytest.mark.parametrize(("tips", "kept"), [((TIP,), TIP), ((TIP, MOVED), MOVED)], ids=["still", "moved"])
def test_the_facts_name_the_tip_read_last(rules: JudgedRules, tips: tuple[object, ...], kept: str) -> None:
    """A base that moved during the build with the same definition keeps it, and the judgement holds at the new tip."""
    assert build(stamped_by(A_DEFINITION, SAME, tips=tips))[hubfacts.BASE_TIP] == kept


def test_facts_whose_tip_did_not_read_name_none(rules: JudgedRules) -> None:
    facts = build(stamped_by(A_DEFINITION, SAME, tips=(GitHubAppError("unavailable", 502),)))
    assert facts[hubfacts.BASE_TIP] is None
    assert not hubfacts.at_tip(facts, JUDGED, TIP)


def test_a_repository_whose_checks_the_platform_does_not_run_names_no_tip(rules: JudgedRules) -> None:
    facts = build(finished(OTHER), OTHER)
    assert hubfacts.BASE_TIP not in facts
    assert hubfacts.at_tip(facts, OTHER, TIP)


def test_facts_hold_only_at_the_tip_they_were_judged_at() -> None:
    """Facts without a tip are of a hub before #4601: they hold at none, and a base without a kept head compares
    nothing."""
    assert hubfacts.at_tip({hubfacts.BASE_TIP: TIP}, JUDGED, TIP)
    assert not hubfacts.at_tip({hubfacts.BASE_TIP: TIP}, JUDGED, MOVED)
    assert not hubfacts.at_tip({}, JUDGED, TIP)
    assert hubfacts.at_tip({}, JUDGED, None)


@pytest.mark.parametrize(
    ("tip", "holds"), [(TIP, True), (MOVED, False), (None, True)], ids=["same", "moved", "no head"]
)
def test_facts_that_name_a_tip_hold_only_there_in_every_repository(tip: str | None, holds: bool) -> None:
    """A build that left out a run of a deleted workflow names the tip also where the platform runs no light checks."""
    assert hubfacts.at_tip({hubfacts.BASE_TIP: TIP}, OTHER, tip) is holds
    assert hubfacts.at_tip({}, OTHER, tip)


def test_the_tip_is_no_part_of_the_facts_key() -> None:
    """Every push to the base would otherwise start the decision's times and holds anew."""
    keys = {hubfacts.facts_key(HEAD, {"open": True, hubfacts.BASE_TIP: tip}) for tip in (TIP, MOVED, None)}
    assert keys == {hubfacts.facts_key(HEAD, {"open": True})}


def test_the_review_rules_bind_at_the_tip_the_build_read(rules: JudgedRules) -> None:
    """The guard is asked at the tip of the base, never left with GitHub's `base.sha`, which does not follow the
    branch; without a tip, and in a repository whose tip the build does not read, it is asked as before."""
    build(stamped_by(A_DEFINITION, SAME, tips=(MOVED,)))
    build(stamped_by(A_DEFINITION, SAME, tips=(None,)))
    build(finished(OTHER), OTHER)
    assert rules.guard_named == [{"rules_at": MOVED}, {}, {}]


# -- a missing definition at a fresh tip -----------------------------------------------------------------------------

FILE = f"/repos/{JUDGED}/contents/{gate.PATH}"
COMMIT = f"/repos/{JUDGED}/commits/{TIP}"
SETTLES = timedelta(seconds=hubfacts.DEFINITION_SETTLES_S)


class Client:
    """The App client in memory: `file` and `commit` answer the two paths (an exception is raised), `asked` lists the
    paths asked. `read` gives a new `AppRead` over what the passes keep, as each pass of the reader has one."""

    def __init__(self) -> None:
        self.file: Any = GitHubAppError("not_found", 404)
        self.commit: Any = {"sha": TIP, "commit": {"committer": {"date": "2026-12-15T08:00:00Z"}}}
        self.asked: list[str] = []
        self.now = NOW
        self.kept = KeptAnswers()

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.asked.append(path)
        found = {FILE: self.file, COMMIT: self.commit}[path]
        if isinstance(found, Exception):
            raise found
        return RestAnswer(found, "")

    def defines(self, text: str) -> None:
        self.file = {"content": base64.b64encode(text.encode()).decode("ascii")}

    def read(self) -> hubfacts.AppRead:
        return hubfacts.AppRead(cast(Any, self), lambda: self.now, settled=self.kept)

    def digest(self) -> str | None:
        return asyncio.run(hubfacts._definition(self.read(), JUDGED, TIP))


def failure(ask: Callable[[], Any]) -> str:
    with pytest.raises(GitHubAppError) as error:
        ask()
    return error.value.code


def test_a_lagging_404_of_the_definition_heals_without_a_move_of_the_tip() -> None:
    """GitHub may answer `404` for a file of a commit it was just pushed. Before #4601 the first one was kept for good
    once the commit read, so every head of the base was judged under no definition until the tip moved."""
    client = Client()
    assert client.digest() is None  # not read, never the digest of no file
    client.defines(A_DEFINITION)
    client.now += SETTLES
    assert client.digest() == gate.version_of(A_DEFINITION.encode())
    assert client.asked == [FILE, COMMIT, FILE]
    client.now += timedelta(days=1)
    assert client.digest() == gate.version_of(A_DEFINITION.encode())  # settled: a file at a SHA never changes
    assert len(client.asked) == 3


def test_a_missing_definition_is_unproven_until_github_said_so_twice() -> None:
    client = Client()

    def file() -> Any:
        return asyncio.run(client.read().file(JUDGED, gate.PATH, TIP))

    assert failure(file) == hubfacts.UNPROVEN
    client.now += SETTLES - timedelta(seconds=1)
    assert failure(file) == hubfacts.UNPROVEN
    assert client.asked == [FILE, COMMIT]  # no request while the answer settles
    client.now += timedelta(seconds=1)
    assert file() is None
    assert client.asked == [FILE, COMMIT, FILE]


def test_a_repository_without_a_definition_pays_a_bounded_number_of_requests_for_each_tip() -> None:
    """Two requests of the file and one of the commit, however many builds follow: the third read is final."""
    client = Client()
    for _ in range(50):
        client.digest()
        client.now += timedelta(seconds=20)
    assert client.asked == [FILE, COMMIT, FILE]
    assert client.digest() == gate.version_of(None)


def test_a_404_at_a_commit_that_does_not_read_keeps_nothing() -> None:
    """The commit itself is not there yet, or the access failed: nothing says how old the answer is, so the time does
    not begin and GitHub is asked again."""
    client = Client()
    commit, client.commit = client.commit, GitHubAppError("not_found", 404)
    assert client.digest() is None
    client.now += SETTLES
    client.commit = commit
    assert client.digest() is None
    assert client.asked == [FILE, COMMIT, FILE, COMMIT]


def test_another_failure_of_the_definition_is_no_missing_file() -> None:
    client = Client()
    client.file = GitHubAppError("unavailable", 502)
    assert failure(lambda: asyncio.run(client.read().file(JUDGED, gate.PATH, TIP))) == "unavailable"
    assert client.asked == [FILE]


def test_another_file_at_a_sha_stays_missing_from_the_first_404() -> None:
    """Only the definition is read at a tip that was just pushed; every other file keeps its one request."""
    client = Client()
    other = f"/repos/{JUDGED}/contents/REVIEW.md"

    async def rest(path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        client.asked.append(path)
        if path == other:
            raise GitHubAppError("not_found", 404)
        return RestAnswer(client.commit, "")

    client.rest = rest  # type: ignore[method-assign]
    for _ in range(3):
        assert asyncio.run(client.read().file(JUDGED, "REVIEW.md", TIP)) is None
        client.now += SETTLES
    assert client.asked == [other, COMMIT]


class Lagging(AtSha):
    """The finished head whose definition is read through the hub's own `AppRead` over `client`."""

    def __init__(self, read: AtSha, client: Client) -> None:
        super().__init__(read, {}, tips=(TIP,))
        self.client = client

    async def file(self, repo: str, path: str, ref: str) -> Any:
        return await (self.client.read().file if path == gate.PATH else super().file)(repo, path, ref)


def test_a_build_over_a_lagging_definition_holds_the_head_as_unread_and_is_built_again(rules: JudgedRules) -> None:
    """The first build after the push neither passes the head nor holds it as judged under an earlier definition: it is
    unread, a failure that passes (`UNREAD`), and the build after `DEFINITION_SETTLES_S` finds the file."""
    client = Client()
    facts, faults = built_with_faults(Lagging(stamped_by(B_DEFINITION, {}), client))
    assert facts["checks"] == "pending"
    assert facts[check_details.KEY][check_details.HELD] == [["agent/ci", check_details.AGGREGATE_UNREAD]]
    assert hubfacts.UNREAD in faults
    client.defines(B_DEFINITION)
    client.now += SETTLES
    facts, faults = built_with_faults(Lagging(stamped_by(B_DEFINITION, {}), client))
    assert (facts["checks"], facts[hubfacts.BASE_TIP], faults) == ("success", TIP, [])


def test_the_waits_of_a_failed_build_outlast_the_lag() -> None:
    """The build that asks the file a second time comes by itself: the last wait ends after the answer settled."""
    assert told.AGAIN_S[-1] > hubfacts.DEFINITION_SETTLES_S
    assert hubfacts.UNREAD in hubfacts.PASSING
