"""The answers of GitHub many builds of the facts share (`agent_hub.automerge.standing`, ADR-2939 "Requests of a
build"): the repository and its branch rules by time and by event, the files of a branch by its proven tip, and the
comparison of a pull request whose base alone moved.

The counts are those of GitHub's double of `test_hubfacts_requests` (`GitHub.spent`: counted requests; `asked`: all)."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge import hubfacts, standing
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.webhooks import deliveries, relay, store
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_hubfacts_requests import (
    BASE,
    COMPARE,
    FILE,
    HEAD,
    NUMBER,
    PULL,
    REPO,
    STORED,
    Desk,
    GitHub,
    ask,
    draft,
    stored,
    world,
)

__all__ = ["stored"]

NEXT = "b" * 40
OWN, NEW = "1" * 40, "2" * 40
TIPS = {"develop": BASE, "main": NEXT}
RULES = f"/repos/{STORED}/rules/branches/develop"
CONFIG = f"/repos/{STORED}/contents/.github/pr-guard.json"
FILES = f"/repos/{STORED}/pulls/{NUMBER}/files"
BETWEEN = f"/repos/{REPO}/compare/{BASE}...{NEXT}"
MOVED = f"/repos/{REPO}/compare/{NEXT}...{HEAD}"


class Clock:
    def __init__(self) -> None:
        self.now = parity.NOW

    def __call__(self) -> Any:
        return self.now


def reader(github: GitHub, clock: Clock, stands: standing.Standing, cache: KeptAnswers | None = None) -> Any:
    return hubfacts.AppRead(github, clock, settled=cache, stands=stands)  # type: ignore[arg-type]


def get(read: Any, path: str, ref: str | None = None, *, tips: dict[str, str] | None = None) -> Any:
    token = hubfacts.TIPS.set(TIPS if tips is None else tips)
    try:
        return asyncio.run(read.get(path, None if ref is None else {"ref": ref}))
    finally:
        hubfacts.TIPS.reset(token)


def test_the_repository_and_its_rules_are_asked_once_per_time_and_after_an_event() -> None:
    github, clock, stands = GitHub(world()), Clock(), standing.Standing()
    asked = 0
    for _ in range(5):
        read = reader(github, clock, stands)
        assert get(read, f"/repos/{STORED}") == github.world.answers[f"/repos/{REPO}"]
        get(read, RULES)
        assert asyncio.run(read.items(RULES)) == github.world.answers[f"/repos/{REPO}/rules/branches/develop"]
        asked += read.asked
    assert (asked, read.stood) == (3, 3)
    stands.forget("other/repository")
    assert get(reader(github, clock, stands), RULES) is not None
    for change in (lambda: stands.forget(REPO), stands.forget, clock_on(clock, standing.STANDS_S)):
        change()
        read = reader(github, clock, stands)
        get(read, f"/repos/{STORED}")
        assert read.asked == 1


def clock_on(clock: Clock, seconds: float) -> Any:
    def move() -> None:
        clock.now += timedelta(seconds=seconds)

    return move


def test_an_answer_asked_before_a_change_is_not_kept_after_it() -> None:
    stands, now = standing.Standing(), parity.NOW
    begun = stands.begin()
    stands.forget(REPO)
    stands.keep((f"one:/repos/{STORED}", ()), "", ({}, ""), asked=now, begun=begun)
    assert stands.get((f"one:/repos/{STORED}", ()), "", now) is None


def test_a_file_of_a_branch_is_asked_once_per_proven_tip() -> None:
    github, clock, stands = GitHub(world()), Clock(), standing.Standing()

    def asked(tips: dict[str, str] | None = None) -> int:
        read = reader(github, clock, stands)
        assert get(read, CONFIG, "main", tips=tips)["encoding"] == "base64"
        return int(read.asked)

    assert [asked(), asked()] == [1, 1]  # the tip is new to this process: GitHub's contents may lag behind it
    clock_on(clock, standing.SETTLES_S)()
    assert [asked(), asked(), asked()] == [1, 0, 0]
    assert asked({}) == 1  # no proven tip: GitHub is asked as before
    assert asked({"main": BASE}) == 1  # the branch moved


def test_a_missing_file_of_a_branch_is_kept_with_its_tip_and_fresh_always_asks() -> None:
    github, clock, stands = GitHub(world()), Clock(), standing.Standing()
    path = f"/repos/{STORED}/contents/none.json"
    stands.ground(path, (("ref", "main"),), TIPS, clock())
    clock_on(clock, standing.SETTLES_S)()
    for count in (1, 0, 0):
        read = reader(github, clock, stands)
        with pytest.raises(GitHubAppError, match="not_found"):
            get(read, path, "main")
        assert read.asked == count
    with pytest.raises(GitHubAppError, match="not_found"):
        asyncio.run(read.fresh(path, {"ref": "main"}))
    assert read.asked == 1
    github.world.answers[f"/repos/{REPO}/contents/none.json"] = parity.Broken()
    with pytest.raises(GitHubAppError, match="unavailable"):
        get(reader(github, clock, stands), path, "main", tips={"main": BASE})


def test_what_stands_on_nothing_is_asked_every_time() -> None:
    stands = standing.Standing()
    for path, query in (
        (f"/repos/{STORED}/pulls/7", ()),
        (CONFIG, ()),
        (CONFIG, (("ref", "main"), ("page", "2"))),
        (CONFIG, (("ref", "unlisted"),)),
    ):
        assert stands.ground(path, query, TIPS, parity.NOW) is None


def test_the_branches_first_seen_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(standing, "BRANCHES_MAX", 1)
    stands = standing.Standing()
    for name in ("main", "develop"):
        assert stands.ground(CONFIG, (("ref", name),), TIPS, parity.NOW) == TIPS[name]
    assert list(stands._first) == [(STORED, "develop")]


@pytest.mark.parametrize(
    ("event", "body", "left"),
    [
        ("push", {"repository": {"full_name": REPO}}, True),
        ("repository_ruleset", {"repository": {"full_name": "other/repository"}}, True),
        ("repository_ruleset", {"repository": {"full_name": REPO}}, False),
        ("branch_protection_rule", {"organization": {}}, False),
        ("repository", None, False),
    ],
)
def test_a_delivery_makes_the_answers_asked_again(
    event: str, body: dict[str, Any] | None, left: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    stands = standing.Standing()
    monkeypatch.setattr(standing, "STANDING", stands)
    key = (f"one:{RULES}", ())
    stands.keep(key, "", ([], ""), asked=parity.NOW, begun=stands.begin())
    raw = b"{" if body is None else json.dumps(body).encode()
    sent: Any = SimpleNamespace(event=event, body=raw, kind=store.APP)
    monkeypatch.setattr(deliveries, "EVENTS", frozenset())
    assert relay._hand_on(None, sent, parity.NOW) == (False, [], None)
    assert (stands.get(key, "", parity.NOW) is not None) is left


# ------------------------------------------------------------------------------------------------- the proven tip


def branch(stored: Desk, head: str | None, pushed: str | None) -> None:
    stored.desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, pushed_sha, read_at, ci,"
        " ci_counts) VALUES (gen_random_uuid(), %s, %s, 'develop', now(), %s, %s, now(), 'none', '{}')"
        " ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha, pushed_sha = EXCLUDED.pushed_sha",
        stored.desk.org,
        str(stored.repo),
        head,
        pushed,
    )
    stored.reconciled(stored.context.clock())


def proven(stored: Desk) -> dict[str, str]:
    with stored.desk.hub.pool.connection() as connection:
        return standing.tips(connection, stored.repo, stored.context.clock())


def test_a_tip_is_proven_by_the_push_and_the_reader_together(stored: Desk) -> None:
    branch(stored, BASE, BASE)
    assert proven(stored) == {"develop": BASE}
    stored.desk.hub.clock.advance(standing.RECONCILED_S + 1)
    assert proven(stored) == {}  # the reader did not look since
    for head, pushed in ((BASE, NEXT), (BASE, None), (None, None)):
        branch(stored, head, pushed)
        assert proven(stored) == {}


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_repo SET read_error = 'forbidden' WHERE id = %s",
        "UPDATE hub.core_repo SET reconciled_at = NULL WHERE id = %s",
        "UPDATE hub.core_branch SET unlisted_at = now() WHERE repo_id = %s",
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, claim_id, lease_until, created_at, updated_at) SELECT gen_random_uuid(), r.org_id,"
        " gen_random_uuid(), r.full_name, p.number, 'develop', p.head_sha, 'hub', 'auto_merge', 'key-00001', 'running',"
        " gen_random_uuid(), now(), now(), now() FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
        " WHERE r.id = %s",
    ],
    ids=["read-error", "never-reconciled", "unlisted", "merging"],
)
def test_no_tip_is_proven_otherwise(stored: Desk, change: str) -> None:
    branch(stored, BASE, BASE)
    assert proven(stored) != {}
    stored.desk.execute(change, str(stored.repo))
    assert proven(stored) == {}


@pytest.mark.parametrize(
    ("merge", "seconds", "sure"),
    [(NEXT, 0, False), (BASE, 0, True), (NEXT, -standing.SETTLES_S - 1, True)],
    ids=["not-pushed-yet", "is-the-tip", "seen-since"],
)
def test_a_merge_of_the_hub_unproves_the_tip_until_it_shows(
    stored: Desk, merge: str, seconds: float, sure: bool
) -> None:
    branch(stored, BASE, BASE)
    stored.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, merge_sha, created_at, updated_at, ended_at) SELECT gen_random_uuid(), r.org_id,"
        " gen_random_uuid(), r.full_name, 8, 'develop', repeat('e', 40), 'hub', 'auto_merge', 'key-00001', 'merged',"
        " %s, r.reconciled_at, r.reconciled_at, r.reconciled_at + make_interval(secs => %s) FROM hub.core_repo r"
        " WHERE r.id = %s",
        merge,
        seconds,
        str(stored.repo),
    )
    assert proven(stored) == ({"develop": BASE} if sure else {})


# -------------------------------------------------------------------------------------------- a base that moved


def commits(*shas: str) -> dict[str, Any]:
    """A comparison's own commits as GitHub names them, with what no rule reads."""
    named = [{"sha": sha, "commit": {"message": "Invented", "verification": {"signature": "x" * 900}}} for sha in shas]
    return {"commits": named, "total_commits": len(shas), "ahead_by": len(shas)}


def compared(**changes: Any) -> dict[str, Any]:
    merge_base = {"merge_base_commit": {"sha": BASE, "commit": {"message": "Invented"}}}
    files = {"files": [{**FILE, "patch": "@@ -1 +1 @@"}]}
    return {"status": "ahead", "behind_by": 0, **merge_base, **commits(OWN), **files, **changes}


def moved_world(between: Any) -> GitHub:
    github = GitHub(world())
    github.world.answers[COMPARE] = compared()
    github.world.answers[BETWEEN] = between
    github.world.answers[MOVED] = compared(status="diverged", behind_by=1)
    return github


def files_after_the_push(github: GitHub, cache: KeptAnswers) -> tuple[Any, list[str]]:
    clock, stands = Clock(), standing.Standing()
    first = ask(reader(github, clock, stands, cache), FILES)
    github.world.answers[PULL] = draft() | {"base": {**parity.base("develop"), "sha": NEXT}}
    github.spent()
    found = ask(reader(github, clock, stands, cache), FILES)
    assert found == first
    return found, github.spent()


BEFORE_PUSH = {"status": "ahead", "behind_by": 0, "files": [], "merge_base_commit": {"sha": BASE}}


def test_a_push_to_the_base_costs_one_comparison_for_all_of_its_pull_requests() -> None:
    github, cache = moved_world({**BEFORE_PUSH, **commits(NEW)}), KeptAnswers()
    _files, spent = files_after_the_push(github, cache)
    assert spent == [PULL, BETWEEN]
    # what is kept for the new pair is what GitHub answers for it, as the rules read it
    kept = cache[(f"one:/repos/{STORED}/compare/{NEXT}...{HEAD}", ())][1]
    assert kept == hubfacts._bare(MOVED, github.world.answers[MOVED])
    assert "signature" not in json.dumps([value[1] for value in cache.values()])


@pytest.mark.parametrize(
    "between",
    [
        {**BEFORE_PUSH, **commits(OWN, NEW)},
        {**BEFORE_PUSH, **commits(NEW), "status": "diverged", "behind_by": 1},
        {**BEFORE_PUSH, **commits(NEW), "total_commits": 300},
        {**BEFORE_PUSH, **commits(NEW), "commits": [{}]},
        parity.Broken(),
    ],
    ids=["head-s-commit", "forced", "cut", "no-sha", "unavailable"],
)
def test_a_push_that_proves_nothing_asks_the_pair_itself(between: Any) -> None:
    _files, spent = files_after_the_push(moved_world(between), KeptAnswers())
    assert spent == [PULL, BETWEEN, MOVED]


class Before(hubfacts.AppRead):
    """The read as it was: nothing shared about the repository, and every pair of a base and a head asked."""

    def __init__(self, app: Any, clock: Any, *, settled: Any = None, stands: Any = None) -> None:
        super().__init__(app, clock, settled=settled)

    async def _moved_base(self, repo: str, base: str, head: str) -> None:
        return None


MEASURED = {"before": {"again": (20, 0), "pushed": (24, 5)}, "after": {"again": (15, 0), "pushed": (20, 5)}}
"""All requests of a build and the counted ones of them, before and with this module: of a build again with nothing
changed, and of the first build after a push to the base. Of the 5 counted ones after a push, 4 now belong to the base
and are asked once for all of its pull requests; before, the comparison was each pull request's own."""


def test_the_requests_of_a_build_again_and_after_a_push_to_the_base(stored: Desk) -> None:
    clock = stored.desk.hub.clock
    found: dict[str, dict[str, tuple[int, int]]] = {}
    kept: dict[str, dict[str, Any]] = {}
    for way, read in (("before", Before), ("after", hubfacts.AppRead)):
        hubfacts.reset()
        github, counts = moved_world({**BEFORE_PUSH, **commits(NEW)}), dict[str, tuple[int, int]]()
        for step, tip in (("first", BASE), ("settled", BASE), ("again", BASE), ("pushed", NEXT)):
            clock.advance(60)
            base = {**parity.base("develop"), "sha": tip}
            github.world.answers[PULL] = parity.pull(number=NUMBER, additions=3, deletions=1, base=base)
            branch(stored, tip, tip)
            token, before = hubfacts.TIPS.set(proven(stored) | {"main": BASE}), github.asked
            github.spent()
            app = read(github, clock, settled=hubfacts.SETTLED, stands=standing.STANDING)  # type: ignore[arg-type]
            built = asyncio.run(hubfacts.build(app, STORED, NUMBER, protected=(), now=parity.NOW))
            hubfacts.TIPS.reset(token)
            counts[step] = (github.asked - before, len(github.spent()))
        found[way] = {step: counts[step] for step in ("again", "pushed")}
        kept[way] = built.facts
    assert kept["before"] == kept["after"]
    assert found == MEASURED


def test_a_head_without_commits_of_its_own_stays_behind() -> None:
    old = hubfacts._bare(COMPARE, compared(**commits(), status="identical"))
    moved = hubfacts._bare(BETWEEN, {**BEFORE_PUSH, **commits(NEW)})
    found = hubfacts._rebased(old, moved)
    assert found is not None
    assert (found["status"], found["behind_by"], found["ahead_by"]) == ("behind", 1, 0)
    assert hubfacts._rebased({**old, "ahead_by": None}, moved) is None


def test_what_is_kept_of_a_commit_and_of_an_odd_answer() -> None:
    path = f"/repos/{STORED}/commits/{HEAD}"
    whole = {"sha": HEAD, "commit": {"committer": {"date": "2026-12-15T10:00:00Z", "name": "x"}}, "files": [{}]}
    assert hubfacts._bare(path, {**whole, "parents": [{"sha": BASE, "url": "u"}]}) == {
        "sha": HEAD,
        "commit": {"committer": {"date": "2026-12-15T10:00:00Z"}},
        "parents": [{"sha": BASE}],
    }
    assert hubfacts._bare(path, whole)["parents"] == []
    assert hubfacts._bare(path, []) == []
    assert hubfacts._bare(COMPARE, {"files": [1]}) == {"files": [None]}


class Odd:
    """An App client whose answers are out of form (`RestAnswer` with `data`), or GitHub's failure `error`."""

    def __init__(self, data: Any, error: GitHubAppError | None = None) -> None:
        self.data, self.error, self.asked = data, error, 0

    async def rest(self, _path: str, _params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.asked += 1
        if self.error is not None:
            raise self.error
        return RestAnswer(self.data)


def test_an_empty_answer_and_a_failure_are_never_kept() -> None:
    clock, stands, cache = Clock(), standing.Standing(), KeptAnswers()
    empty: Any = Odd([])
    for path in (f"/repos/{STORED}/commits/{HEAD}", f"/repos/{STORED}/check-runs/1/annotations"):
        for _ in range(2):
            assert get(reader(empty, clock, stands, cache), path) == []
    assert empty.asked == 4
    nothing: Any = Odd(None)
    for _ in range(2):
        assert get(reader(nothing, clock, stands), f"/repos/{STORED}") is None
    assert nothing.asked == 2
    failing: Any = Odd(None, GitHubAppError("unavailable", 502))
    for _ in range(2):
        with pytest.raises(GitHubAppError, match="unavailable"):
            get(reader(failing, clock, stands, cache), CONFIG, "develop", tips=TIPS)
    assert failing.asked == 2
    assert not cache


def test_without_a_cache_nothing_is_derived_or_kept() -> None:
    app: Any = Odd({})
    read = hubfacts.AppRead(app, Clock())
    asyncio.run(read._moved_base(f"/repos/{STORED}", BASE, HEAD))
    read._settle("one", CONFIG, (), {}, link="", now=parity.NOW)
    assert app.asked == 0
    assert hubfacts._bare(COMPARE, {"status": "ahead"}) == {"status": "ahead"}
