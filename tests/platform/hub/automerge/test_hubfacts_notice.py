"""ADR-3826, amendment of 2026-12-28 (Review 2 of its pull request): the parts of the hub's judgement of the database
change notice and of the aggregate of the platform's light checks that need no database.

- The account whose aggregate counts is the CI controller's (`light.controller`), from the versioned identity of the
  App; an identity that does not load counts none.
- The build raises `Moved` when its last read shows another text, base or number of changed files at the same head
  (`hubfacts._moved`), and only then; a build that judged the notice asks GitHub for that read whatever the
  deliveries prove, through the real `AppRead` (`hubfacts._last_read`, `AppRead.fresh`).
- A failed judgement keeps the triage's runs to start again and whether a check still runs (`hubfacts._notice_failed`).
- What the build holds the head for itself stands where the refused rows stand (`check_details.HELD`): the judgement of
  the rows keeps it in front (`ignores.with_reasons`), and the readers of the rows tell it from them
  (`ignores.refused`, `ignores.unread`, `ignores.judged`, `prflow.facts._unjudged`).
- The judgement stands in for the run of the workflow only where the lifecycle names exactly the one check it
  implements (`database_notice.stands_for`, `database_notice.lifted`); after the companion change nothing is lifted.
- A build is asked to judge the notice only where the job's rule selects it (`hubfacts._noticing`).
- No page of the head's statuses after the first is asked before the one above it was answered (`hubfacts._ahead`).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.automerge import check_details, hubfacts, ignores, mirrored
from agent_hub.automerge.rules import checks, database_notice
from agent_hub.coordinator import light as platform_light
from agent_hub.dfx_app import identity
from agent_hub.prflow import facts as prflow_facts
from agent_hub.pulls.github_app import GitHubAppError, RestAnswer
from tests.platform.hub.automerge import test_hubfacts_backend as world
from tests.platform.hub.automerge.rules import fake_github
from tests.platform.hub.automerge.test_hubfacts_build import HEAD, NOW, NUMBER, Answers

# -- the controller's account ------------------------------------------------------------------------------------


def test_the_controllers_account_is_the_bot_of_the_versioned_app() -> None:
    assert platform_light.controller() == f"{identity.load().slug}[bot]"


@pytest.mark.parametrize("failure", [identity.IdentityInvalid("app.slug"), OSError("gone")])
def test_an_identity_that_does_not_load_names_no_account(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    def load(path: Path = identity.PATH) -> identity.Identity:
        raise failure

    monkeypatch.setattr(identity, "load", load)
    assert platform_light.controller() is None


def test_the_aggregate_of_the_controller_replaces_what_github_shows_for_its_context() -> None:
    combined = [{"context": "agent/format", "state": "success"}, {"context": platform_light.STATUS, "state": "success"}]
    assert hubfacts.Aggregate(None, check_details.AGGREGATE_FOREIGN).statuses(combined) == combined[:1]
    assert hubfacts.Aggregate("pending", None, 7).statuses(combined) == [
        combined[0],
        {"context": platform_light.STATUS, "state": "pending", "id": 7},
    ]


# -- the last read ------------------------------------------------------------------------------------------------


BASE: dict[str, Any] = {"head": {"sha": HEAD}, "body": "text", "base": {"ref": "develop"}, "changed_files": 2}


@pytest.mark.parametrize(
    ("change", "moved"),
    [
        ({}, False),
        ({"head": {"sha": "f" * 40}}, True),
        ({"body": "text and the line"}, True),
        ({"body": None}, True),
        ({"base": {"ref": "next"}}, True),
        ({"changed_files": 3}, True),
        ({"title": "another title"}, False),
    ],
    ids=["same", "head", "text", "text removed", "base", "files", "title only"],
)
def test_the_last_read_moves_the_build_for_what_the_facts_judged(change: dict[str, Any], moved: bool) -> None:
    assert hubfacts._moved(BASE, {**BASE, **change}, head=HEAD, base_ref="develop") is moved


class Edited(Answers):
    """The read of `test_hubfacts_backend` whose last read of the pull request (`AppRead.fresh`) shows `change`."""

    def __init__(self, read: Answers, change: dict[str, Any]) -> None:
        super().__init__(answers=read.answers, files=read.files, pulls=read.pulls)
        self.change = change
        self.fresh_reads = 0
        self.whole: list[bool] = []

    async def fresh(self, path: str, params: Any = None, *, whole: bool = False) -> Any:
        if world.REF in path:  # the tip of the base branch (`hubfacts._tip`), no read of the pull request
            return await self.get(path)
        self.fresh_reads += 1
        self.whole.append(whole)
        return {**(await self.get(path)), **self.change}


@pytest.fixture
def rules(monkeypatch: pytest.MonkeyPatch) -> world.JudgedRules:
    found = world.JudgedRules(config={"lifecycle": dict(world.LIFECYCLE)})
    monkeypatch.setattr(hubfacts, "_rules", found.modules)
    return found


def build(read: Answers) -> hubfacts.Built:
    return asyncio.run(hubfacts.build(read, world.JUDGED, NUMBER, protected=(), now=NOW, noticing=world.NOTICING))


@pytest.mark.parametrize(
    "change",
    [{"body": f"Summary\n\n{database_notice.MARKER}"}, {"changed_files": 2}, {"base": {"ref": "staging"}}],
    ids=["the text got the line", "another file", "retargeted"],
)
def test_an_edit_at_the_same_head_during_the_build_moves_it(rules: world.JudgedRules, change: dict[str, Any]) -> None:
    """Finding 5 of Review 2: the head stays, the text, the files or the base change while the build reads: no facts of
    the old text are kept; the next build judges the new one."""
    read = Edited(world.finished(files=[world.MIGRATION]), change)
    with pytest.raises(hubfacts.Moved):
        build(read)
    assert (read.fresh_reads, read.whole) == (1, [True])


def test_a_last_read_that_shows_the_same_state_keeps_the_build(rules: world.JudgedRules) -> None:
    read = Edited(world.finished(), {"title": "another title"})
    assert build(read).facts["checks"] == "success"
    assert (read.fresh_reads, read.whole) == (1, [True])


# -- the last read through the real `AppRead` (to-do 3 of Review 2 of #3884) ----------------------------------------


@dataclass
class WorldApp:
    """The reader's App client as `AppRead` uses it (`rest`), answering the world of `test_hubfacts_backend`: GitHub's
    answers of the pull request one after the other (`pulls`), a file of the world as GitHub's contents, a page beyond
    the first as empty; every request is recorded by its path."""

    world: Answers
    repo: str
    pulls: list[dict[str, Any]]
    calls: list[str] = field(default_factory=list)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.calls.append(path)
        if path == f"/repos/{self.repo}/pulls/{NUMBER}":
            return RestAnswer(copy.deepcopy(self.pulls.pop(0) if len(self.pulls) > 1 else self.pulls[0]))
        contents_of = f"/repos/{self.repo}/contents/"
        if path.startswith(contents_of):
            text = self.world.files.get(path.removeprefix(contents_of))
            if text is None:
                raise GitHubAppError("not_found", 404)
            return RestAnswer(fake_github.contents(str(text).encode("utf-8")))
        if int((params or {}).get("page", 1)) > 1:
            return RestAnswer([])
        return RestAnswer(copy.deepcopy(self.world.answers[path]))


class StillMirrored(mirrored.Mirrored):
    """The pull request as the deliveries prove it: open at the same head (`still`), and no list of it answered from
    the mirror, so every other read goes to GitHub."""

    def answer(self, path: str, query: Any, merge: object = None) -> Any:
        return None

    def still(self) -> bool:
        return True


def app_build(repo: str, first: dict[str, Any], last: dict[str, Any], noticing: tuple[str, ...]) -> WorldApp:
    """The real build over `AppRead` while the deliveries prove the head: GitHub's answer `first` of the pull request,
    then `last`; the App client whose requests it made."""
    app = WorldApp(world.finished(repo, files=[world.MIGRATION]), repo, [first, last])
    held = world.mirrored_with(world.mirror_status(77))
    proven = StillMirrored(**{name: getattr(held, name) for name in held.__dataclass_fields__})
    proven.repo = repo
    read = hubfacts.AppRead(app, lambda: NOW)  # type: ignore[arg-type]
    token = hubfacts.HELD.set(proven)
    try:
        named: dict[str, Any] = {"noticing": noticing} if noticing else {}
        asyncio.run(hubfacts.build(read, repo, NUMBER, protected=(), now=NOW, **named))
    finally:
        hubfacts.HELD.reset(token)
    return app


def test_an_edit_the_deliveries_have_not_projected_moves_a_build_that_judged_the_text(
    rules: world.JudgedRules,
) -> None:
    """The deliveries prove that the pull request is open at the same head (`Mirrored.still`), not its text: the line
    of the notice was removed after the build's first read, and until the edit is projected the build's own first
    answer would come back as its last one. A build that judged the notice asks GitHub, which shows the edit."""
    first = world.finished(files=[world.MIGRATION]).answers[f"/repos/{world.JUDGED}/pulls/{NUMBER}"]
    with_line = {**first, "body": f"Summary\n\n{database_notice.MARKER}"}
    with pytest.raises(hubfacts.Moved):
        app_build(world.JUDGED, with_line, {**with_line, "body": "Summary"}, world.NOTICING)


def test_a_build_that_judged_nothing_takes_the_deliveries_for_its_last_read(rules: world.JudgedRules) -> None:
    """Another repository: the deliveries stand for the last read, as before, so it asks GitHub nothing more; an edit
    of the text changes nothing such a build judged and makes its facts due again by `changed_at`."""
    first = world.finished(world.OTHER).answers[f"/repos/{world.OTHER}/pulls/{NUMBER}"]
    app = app_build(world.OTHER, first, {**first, "body": "edited"}, ())
    assert app.calls.count(f"/repos/{world.OTHER}/pulls/{NUMBER}") == 1


def test_the_tip_of_the_base_is_asked_of_github_twice_and_never_shared(rules: world.JudgedRules) -> None:
    """The real `AppRead`: a build of a repository whose light checks the platform runs asks for the tip of its base at
    first and at its last read (`hubfacts._tip`), and notes neither as a read it stands on, since the definition read at
    that SHA stands on the base's proven tip (`_covers`). Any other repository asks for none."""
    first = world.finished().answers[f"/repos/{world.JUDGED}/pulls/{NUMBER}"]
    app = app_build(world.JUDGED, first, first, world.NOTICING)
    ref = f"/repos/{world.JUDGED}{world.REF}develop"
    assert app.calls.count(ref) == 2
    read = hubfacts.AppRead(app, lambda: NOW)  # type: ignore[arg-type]
    noted: dict[hubfacts.Ask, None] = {}
    token = hubfacts.ASKS.set(noted)
    try:
        assert asyncio.run(hubfacts._tip(read, world.JUDGED, "develop")) == world.TIP
    finally:
        hubfacts.ASKS.reset(token)
    assert noted == {}
    other = world.finished(world.OTHER).answers[f"/repos/{world.OTHER}/pulls/{NUMBER}"]
    assert not [path for path in app_build(world.OTHER, other, other, ()).calls if world.REF in path]


def test_the_last_read_asks_github_only_where_the_build_judged_the_text(rules: world.JudgedRules) -> None:
    """`AppRead.fresh` with `whole` asks GitHub although the deliveries prove the head; without it the build's own
    answer stands. A read of another form answers with `get` (`_last_read`)."""
    first = world.finished().answers[f"/repos/{world.JUDGED}/pulls/{NUMBER}"]
    app = WorldApp(world.finished(), world.JUDGED, [first, {**first, "body": "edited"}])
    read = hubfacts.AppRead(app, lambda: NOW)  # type: ignore[arg-type]
    held = world.mirrored_with(world.mirror_status(77))
    proven = StillMirrored(**{name: getattr(held, name) for name in held.__dataclass_fields__})
    path = f"/repos/{world.JUDGED}/pulls/{NUMBER}"

    async def reads() -> list[Any]:
        await read.get(path)
        return [
            (await hubfacts._last_read(read, path, whole=False))["body"],
            (await hubfacts._last_read(read, path, whole=True))["body"],
            (await hubfacts._last_read(Answers(answers={path: first}), path, whole=True))["body"],
        ]

    token = hubfacts.HELD.set(proven)
    try:
        assert asyncio.run(reads()) == ["Summary", "edited", "Summary"]
    finally:
        hubfacts.HELD.reset(token)
    assert app.calls == [path, path]


def test_the_deliveries_stand_only_for_an_answer_the_build_read(rules: world.JudgedRules) -> None:
    """Without `whole` the deliveries stand for the last read only where the build read the pull request before: an
    answer it never read is asked of GitHub, as before."""
    first = world.finished().answers[f"/repos/{world.JUDGED}/pulls/{NUMBER}"]
    app = WorldApp(world.finished(), world.JUDGED, [first])
    read = hubfacts.AppRead(app, lambda: NOW)  # type: ignore[arg-type]
    held = world.mirrored_with(world.mirror_status(77))
    proven = StillMirrored(**{name: getattr(held, name) for name in held.__dataclass_fields__})
    path = f"/repos/{world.JUDGED}/pulls/{NUMBER}"
    token = hubfacts.HELD.set(proven)
    try:
        assert asyncio.run(hubfacts._last_read(read, path, whole=False))["body"] == "Summary"
    finally:
        hubfacts.HELD.reset(token)
    assert (app.calls, read.held) == ([path], 0)


# -- the pages of the head's statuses are asked in order --------------------------------------------------------


@dataclass
class Shifting:
    """The App client of a head whose statuses GitHub gives page by page as they stand when each request is answered
    (`listed`, newest first). With `second` set, the first page waits for the answer of the second (as `warm` may have
    it), and right after that answer the statuses `posts` arrive; every request is recorded with its page."""

    pull: dict[str, Any]
    listed: list[dict[str, Any]]
    posts: list[dict[str, Any]] = field(default_factory=list)
    second: asyncio.Event | None = None
    calls: list[tuple[str, int]] = field(default_factory=list)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        page = int((params or {}).get("page", 0))
        self.calls.append((path, page))
        if path.endswith(f"/pulls/{NUMBER}"):
            return RestAnswer(copy.deepcopy(self.pull))
        if page == 1 and self.second is not None:
            with contextlib.suppress(TimeoutError):  # unless the second page is asked beside it, it comes first
                await asyncio.wait_for(self.second.wait(), 0.2)
        start = (page - 1) * hubfacts.PAGE
        found = copy.deepcopy(self.listed[start : start + hubfacts.PAGE])
        if page == 2 and self.second is not None:
            self.listed[:0], self.posts = self.posts, []  # a status posted right after this answer
            self.second.set()
        return RestAnswer(found)


def test_no_page_after_the_first_is_asked_before_the_one_above_it_was_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Merge blocker of Review 2 of #3884, through the real `learn`, `warm` and `AppRead`. The controller's newest
    status is a failure in the 100th place, its older success in the 101st, and the newest of the context is another
    account's green one that the combined status shows. When `warm` asked the second page beside the first and the
    second was answered first, a status posted between the two answers pushed the failure out of the first page while
    the second still began with the success: in neither page, the IDs still falling, and the older success counted.
    Now no page after the first is kept for `warm` (`hubfacts._ahead`): the second is asked only after the first was
    answered, and the failure counts."""
    monkeypatch.setattr(hubfacts, "SHAPES", {})
    monkeypatch.setattr(platform_light, "controller", lambda: world.LOGIN)
    repo, foreign = world.JUDGED, {"login": "someone-else"}
    pull = {"number": NUMBER, "state": "open", "mergeable": True, "mergeable_state": "clean"}
    pull["head"] = {"sha": HEAD, "ref": "feature"}
    listed = [
        {**world.posted("success", ident=10000), "creator": foreign},
        *world.others(98, 9999),
        world.posted("failure", ident=9900),
        world.posted("success", ident=9899),
        *world.others(100, 9898),
    ]
    combined = [{"context": platform_light.STATUS, "state": "success", "id": 10000}]

    async def aggregate(app: Shifting, *, warmed: bool) -> hubfacts.Aggregate:
        read = hubfacts.AppRead(app, lambda: NOW)  # type: ignore[arg-type]
        with hubfacts.one_build():
            if warmed:
                await hubfacts.warm(read, repo, NUMBER)
            return await hubfacts._aggregate(read, repo, HEAD, world.DIGEST, combined)

    # the build before, while five more statuses stood above: it read the first two pages, and `learn` keeps its shape
    asks: dict[hubfacts.Ask, None] = {}
    token = hubfacts.ASKS.set(asks)
    try:
        asyncio.run(aggregate(Shifting(pull, [*world.others(5, 20010), *listed]), warmed=False))
    finally:
        hubfacts.ASKS.reset(token)
    assert [dict(ask.params).get("page") for ask in asks] == [1, 2]
    hubfacts.learn(repo, NUMBER, pull, asks)
    assert [dict(ask.params)["page"] for ask in hubfacts.SHAPES[repo]] == [1]  # the second page is never warmed

    async def warmed() -> tuple[hubfacts.Aggregate, Shifting]:
        posts = [world.posted("success", login="someone-else", context="lint", ident=20000)]
        app = Shifting(pull, copy.deepcopy(listed), posts, asyncio.Event())
        return await aggregate(app, warmed=True), app

    found, app = asyncio.run(warmed())
    assert (found.state, found.ident) == ("failure", 9900)
    assert [page for _path, page in app.calls if page] == [1]  # the failure stood on the first page


@pytest.mark.parametrize(
    ("ask", "ahead"),
    [
        (hubfacts.Ask("one", "/repos/o/r/commits/{head}/statuses", (("page", 2), ("per_page", 100))), True),
        (hubfacts.Ask("one", "/repos/o/r/commits/{head}/statuses", (("page", "3"), ("per_page", "100"))), True),
        (hubfacts.Ask("one", "/repos/o/r/commits/{head}/statuses", (("page", 1), ("per_page", 100))), False),
        (hubfacts.Ask("one", "/repos/o/r/commits/{head}/status", (("per_page", 100),)), False),
        (hubfacts.Ask("list", "/repos/o/r/pulls/{number}/files", (), None, 30), False),
    ],
    ids=["the second page", "a later page as text", "the first page", "no page", "a list read whole"],
)
def test_only_a_later_page_is_kept_from_warm(ask: hubfacts.Ask, ahead: bool) -> None:
    assert hubfacts._ahead(ask) is ahead


# -- a failed judgement -------------------------------------------------------------------------------------------


NOTICE = database_notice.Judged(database_notice.CHECK, True, False, (world.MIGRATION,))


def facts_of(**extra: Any) -> dict[str, Any]:
    return {
        "checks": "pending",
        "red_checks": False,
        check_details.KEY: {"not_started": [], "helpers": [], "time_limit": []},
        **extra,
    }


def test_a_failed_judgement_keeps_the_runs_of_the_triage_and_what_still_runs() -> None:
    """Hint of Review 1: no repair job goes out while another check runs, and a red run is still started again."""
    triage = {"checks": "pending", "red": False, "rerun": [[5, 1]], "going": True}
    alone = {"checks": "success", "red": False}
    facts = facts_of(triage=dict(triage), **{checks.LIGHT_ALONE: dict(alone)})
    hubfacts._notice_failed(facts, NOTICE)
    assert facts["triage"] == {**triage, "checks": "failure", "red": True}
    assert facts[checks.LIGHT_ALONE] == {"checks": "failure", "red": True}
    assert (facts["checks"], facts["red_checks"]) == ("failure", True)
    details = facts[check_details.KEY]
    assert details[ignores.LIGHT_KEY] == alone  # what the light checks alone said
    assert details[check_details.HELD] == [[database_notice.CHECK.name, database_notice.MISSING]]


def test_a_failed_judgement_without_a_triage_keeps_what_the_checks_said() -> None:
    facts = facts_of()
    hubfacts._notice_failed(facts, NOTICE)
    assert facts[check_details.KEY][ignores.LIGHT_KEY] == {"red": False, "checks": "pending"}
    assert "triage" not in facts


def test_a_passed_judgement_and_no_aggregate_change_nothing() -> None:
    facts = facts_of()
    passed = database_notice.Judged(database_notice.CHECK, False, True, ())
    assert hubfacts._with_platform(facts, None, passed) == facts_of()
    assert hubfacts._with_platform(facts, None, None) == facts_of()


# -- what the build holds the head for, beside the rows ---------------------------------------------------------


def built(details: dict[str, Any], **facts: Any) -> hubfacts.Built:
    found = {"checks": "success", check_details.KEY: details, **facts}
    return hubfacts.Built(HEAD, "develop", found, None)  # type: ignore[arg-type]


HUB = [[database_notice.CHECK.name, database_notice.MISSING], [platform_light.STATUS, check_details.AGGREGATE_EARLIER]]
ROW = ["hub/tasks", ignores.CLOSED]


def test_the_judgement_of_the_rows_keeps_what_the_build_held_in_front() -> None:
    before = built({check_details.HELD: [*HUB, ["old/row", ignores.UNNAMED]]})
    after = ignores.with_reasons(before, [ROW])
    assert after.facts[check_details.KEY][ignores.KEY] == [*HUB, ROW]
    assert after.facts["checks"] == "failure"
    kept = ignores.with_reasons(before, [])
    assert kept.facts[check_details.KEY][ignores.KEY] == HUB
    assert kept.facts["checks"] == "success"


def test_the_readers_of_the_rows_tell_the_builds_own_entries_from_them() -> None:
    rows = [*HUB, ROW, ["web", ignores.UNREAD]]
    assert ignores.refused(rows) == (tuple(ROW),)
    assert (ignores.unread(rows), ignores.unread(HUB), ignores.unread("x"), ignores.unread(None)) == (
        True,
        False,
        False,
        False,
    )


@pytest.mark.parametrize(
    ("details", "judged"),
    [
        ({}, False),
        ({ignores.KEY: []}, True),
        ({ignores.KEY: HUB}, False),
        ({ignores.KEY: [*HUB, ROW]}, True),
    ],
    ids=["no rows read", "rows read, none refused", "only the build's own", "a refused row"],
)
def test_only_a_judgement_of_rows_counts_as_one(details: dict[str, Any], judged: bool) -> None:
    assert ignores.judged(built(details)) is judged
    assert ignores.judged(hubfacts.Built(HEAD, "develop", {}, None)) is False  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("details", "held"),
    [
        ({check_details.HELD: HUB}, True),
        ({check_details.HELD: [ROW]}, False),
        ({check_details.HELD: "x"}, False),
        ({check_details.HELD: [["only one"]]}, False),
        ({}, False),
        (None, False),
    ],
)
def test_the_kept_details_say_whether_they_hold_for_a_reason(details: Any, held: bool) -> None:
    assert check_details.held(details, database_notice.MISSING) is held


@pytest.mark.parametrize(
    ("details", "unjudged"),
    [
        ({ignores.KEY: HUB}, False),
        ({ignores.KEY: [*HUB, ["web", ignores.UNREAD]]}, True),
        ({ignores.KEY: [*HUB, ["web", ignores.UNREAD], ROW]}, False),
        ({}, False),
    ],
    ids=["only the build's own", "an entry that did not read", "and a refused row", "nothing"],
)
def test_the_builds_own_entries_leave_the_rows_judged(details: dict[str, Any], unjudged: bool) -> None:
    """`prflow.facts._unjudged`: what the build holds the head for itself is no entry of the rows that did not read. The
    facts are of a build that named the state of the rows of the heavy runs, as every build does (ADR-3478)."""
    assert prflow_facts._unjudged({checks.ROWS: "success", prflow_facts.DETAILS: details}) is unjudged


# -- the stand-in for exactly the implemented check --------------------------------------------------------------

PATH = database_notice.CHECK.path


@pytest.mark.parametrize(
    ("config", "stands"),
    [
        ({"lifecycle": {"required_checks": {PATH: [database_notice.CHECK.name]}}}, True),
        ({"lifecycle": {"required_checks": {PATH: (database_notice.CHECK.name,)}}}, True),
        ({"lifecycle": {"required_checks": {PATH: [database_notice.CHECK.name, "x"]}}}, False),
        ({"lifecycle": {"required_checks": {PATH: database_notice.CHECK.name}}}, False),
        ({"lifecycle": {"required_checks": {}}}, False),
        ({"lifecycle": {"required_checks": []}}, False),
        ({"lifecycle": None}, False),
        ({}, False),
    ],
    ids=["exactly", "as a tuple", "another job beside it", "a bare name", "not named", "no map", "none", "empty"],
)
def test_the_judgement_stands_in_only_for_exactly_the_implemented_check(config: dict[str, Any], stands: bool) -> None:
    assert database_notice.stands_for(config) is stands


def test_the_lifecycle_is_lifted_only_for_the_implemented_check() -> None:
    """`lifted` leaves the configuration as it is for another workflow and wherever the judgement cannot stand in:
    another job beside the check, and the state after the companion change, in which the workflow is required no
    more."""
    name = database_notice.CHECK.name
    exact = {"lifecycle": {"required_workflows": [PATH], "required_checks": {PATH: [name]}}}
    assert database_notice.lifted(exact, ".github/workflows/other.yaml") is exact
    more = {"lifecycle": {"required_workflows": [PATH], "required_checks": {PATH: [name, "x"]}}}
    assert database_notice.lifted(more, PATH) is more
    after = {"lifecycle": world.REQUIRES_NONE}
    assert database_notice.lifted(after, PATH) is after
    assert database_notice.lifted(exact, PATH)["lifecycle"] == {
        "required_workflows": [],
        "conditional_workflows": [],
        "required_checks": {},
    }


@pytest.mark.parametrize(
    ("noticing", "named"),
    [(world.NOTICING, {"noticing": world.NOTICING}), ((), {})],
    ids=["the rule selects the notice", "no rule selects it"],
)
def test_a_build_is_asked_to_judge_the_notice_only_where_the_rule_selects_it(
    noticing: tuple[str, ...], named: dict[str, Any]
) -> None:
    job = cast(hubfacts._Job, SimpleNamespace(noticing=noticing))
    assert hubfacts._noticing(job) == named
