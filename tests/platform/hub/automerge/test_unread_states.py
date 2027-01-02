"""What the task is told of a head while a read of GitHub fails (ADR-695 section 10 point 7), as one table.

The first report of every row is a head whose check runs answer 502: the task is told `checks_unread`, once per head.
From the second report on the answer of the row stands there for good. `ROWS` names when the task is then told `checks`:

- `at once`: at the second report. No later read can show that the check is none of the head.
- `settles`: once the answer stood for `hubfacts.DEFINITION_SETTLES_S`. It proves nothing and may lag behind a push.
- `bound`: `hubfacts.UNREAD_LASTS_S` after the first build that held the failure back, and not before.
- `left out`: never. The check is none of the head, which is no longer held.
- `left out later`: the same once the answer settled.
- `never`: the check ended neutral or skipped and may be one of an ignored workflow.

Before a skipped check could be unread (`develop` at fd690037) the hub told `checks` at the second report of every row
but those that are left out and those that are `never`, which it told as unread as well. So each row ends with the same
notice, at the latest after the bound, and no row lets a held head pass.

The skipped check is the one job of a workflow the base deleted, the failed one is of a workflow nothing ignores.

==================  ========  ========  ========  =========  =========  =========  =========  =========
Source              404       404       5xx       other 4xx  invalid    over the   cut for    no ID or
                              again                          answer     limit      good       attempt
==================  ========  ========  ========  =========  =========  =========  =========  =========
Check runs          bound     bound     bound     bound      bound      bound      bound      at once
Combined statuses   bound     bound     bound     bound      bound      bound      bound      -
Workflow runs       bound     bound     bound     bound      bound      bound      bound      at once
Jobs of the run     settles   settles   bound     settles    settles    settles    at once    settles
Comparison          settles   settles   bound     settles    settles    settles    at once    -
List of workflows   settles   settles   bound     settles    at once    settles    at once    -
Configuration       left out  left out  bound     settles    settles    settles    -          -
                    later     later
Tip of the base     bound     bound     bound     bound      bound      bound      -          -
==================  ========  ========  ========  =========  =========  =========  =========  =========

Check runs, statuses and workflow runs are read for the head and for the merge commit, and each of the two has its rows.
A failed check whose workflow is known to be no ignored one is told at once whatever else did not read."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.automerge import hubdecide, hubfacts
from agent_hub.automerge.rules import checks, gate, guard_config
from agent_hub.merging import policy
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.test_heavyrows import LIGHT, RUNS, STATUSES
from tests.platform.hub.automerge.test_hubdecide_again import handed
from tests.platform.hub.automerge.test_hubfacts_build import CONFIG, MERGE, NOW, NUMBER, REPO, Rules, rules, run_
from tests.platform.hub.automerge.test_hubfacts_build import HEAD as BUILT
from tests.platform.hub.automerge.test_own_base_merge import (
    COMPARED,
    GONE,
    JOB,
    JOBS,
    MANY,
    MERGED,
    PAGE,
    PATH,
    REQUIRED_ONLY,
    SKIP,
    TIP,
    TIP_AT,
    TREE,
    judged,
    moved,
    one_file,
    tells_held,
    told,
)
from tests.platform.hub.contexts.support import Checkpoints

__all__ = ["rules"]

HEAD_RUNS, MERGE_RUNS = (RUNS, BUILT), (RUNS, MERGE)
MERGED_STATUSES = f"/repos/{REPO}/commits/{MERGE}/status"
CONFIGURED = f"/repos/{REPO}/contents/{guard_config.CONFIG_PATH}"
COMMIT = f"/repos/{REPO}/commits/{TIP}"
IGNORING = cast(dict[str, Any], CONFIG["lifecycle"])
"""A lifecycle that ignores a workflow, so without the workflow runs a check may be one of it."""

LOST = GitHubAppError("unavailable", 502)
MISSING = GitHubAppError("not_found", 404)
REFUSED = GitHubAppError("forbidden", 403)
TOO_LONG = GitHubAppError("invalid_answer")
"""An answer over the size limit of the reader, as its client reports it."""


@dataclass(frozen=True)
class Short:
    """A list of which GitHub counts one entry more than it gives."""

    data: dict[str, Any]


@dataclass(frozen=True)
class Endless:
    """A list that names a next page on every page."""

    data: dict[str, Any]


@dataclass
class Hub:
    """GitHub behind the reader's App client: the answers of `judged` and, before them, those of a row. The workflow
    runs of the head and of the merge commit are apart (`HEAD_RUNS`, `MERGE_RUNS`)."""

    read: Any
    row: dict[Any, Any] = field(default_factory=dict)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        named = (path, (params or {}).get("head_sha"))
        answer = self.row.get(named, self.row.get(path, {"sha": TIP} if path == COMMIT else None))
        if answer is None:
            try:
                answer = await self.read.get(path, params)
            except KeyError:
                answer = MISSING
        if isinstance(answer, GitHubAppError):
            raise answer
        data = answer.data if isinstance(answer, (Short, Endless)) else answer
        for key in ("check_runs", "workflow_runs"):
            if isinstance(data, dict) and isinstance(data.get(key), list):
                data = {**data, "total_count": len(data[key]) + isinstance(answer, Short)}
        return RestAnswer(data, '<https://api.github.com/x>; rel="next"' if isinstance(answer, Endless) else "")


def built_at(hub: Hub, kept: KeptAnswers | None, after: float) -> tuple[dict[str, Any], list[str]]:
    """The facts of a build `after` seconds over what the builds before it `kept`, and its faults."""
    faults: list[str] = []
    token = hubfacts.FAULTS.set(faults)
    now: datetime = NOW + timedelta(seconds=after)
    try:
        read = hubfacts.AppRead(cast(Any, hub), lambda: now, settled=kept)
        return asyncio.run(hubfacts.build(read, REPO, NUMBER, protected=(), now=NOW)).facts, faults
    finally:
        hubfacts.FAULTS.reset(token)


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    TOLD.clear()
    hubfacts.reset()
    hubdecide.WAITING.clear()
    yield
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


@pytest.fixture
def real(rules: Rules, monkeypatch: pytest.MonkeyPatch) -> Rules:
    """The rules of a build; a row that answers the file of the trusted configuration has it read by the real rule."""
    modules = rules.modules()

    async def trusted(read: Any, repo: str, ref: str) -> Any:
        if ref == TIP and CONFIGURED in read.app.row:
            return await guard_config.trusted(read, repo, ref)
        return rules.config

    modules["guard_config"] = SimpleNamespace(trusted=trusted)
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    return rules


# ------------------------------------------------------------------------------------------------ the answers of a row


def found(*runs: dict[str, Any]) -> dict[str, Any]:
    """A list of check runs: the required check passed, and `runs`."""
    return {"check_runs": [run_("check"), *runs]}


OTHER = {"id": 3, "path": ".github/workflows/other.yml", "status": "completed", "conclusion": "failure",
         "check_suite_id": 5, "run_attempt": 1, "pull_requests": [{"number": 99}]}  # fmt: skip
"""A workflow run of suite 5 that GitHub links only to another pull request."""


def flows(*more: dict[str, Any], **change: Any) -> dict[str, Any]:
    """The workflow runs of `judged`, the skipped one with `change`, and `more`."""
    passing, gone = judged().answers[RUNS]["workflow_runs"]
    return {"workflow_runs": [passing, {**gone, **change}, *more]}


def jobs(*more: Any, count: int = 0, **change: Any) -> dict[str, Any]:
    """The jobs of the skipped run, its one job with `change`, and `more`; GitHub counts `count` more than it gives."""
    listed = [{**JOB, **change}, *more]
    return {"total_count": len(listed) + count, "jobs": listed}


def file_of(raw: bytes) -> dict[str, Any]:
    return {"content": base64.b64encode(raw).decode()}


def trusted_file(*required: str) -> dict[str, Any]:
    """The trusted configuration as GitHub gives the file, with these required workflows."""
    lifecycle = {"enabled": True, "auto_ready": False, "required_workflows": [*required], "ignored_workflows": []}
    a38 = {"enforce": [], "exclude": [], "default": "enforce"}
    return file_of(json.dumps({"schema": "pr-guard/v1", "a38": a38, "lifecycle": lifecycle}).encode())


FULL = {"total_count": 101, "jobs": [{**JOB, "id": at} for at in range(1, 101)]}
LISTED = {"name": "check.yml", "path": PATH}
STATUS = {"statuses": [{"context": "agent/migrations", "state": "success"}]}
FAILED = run_("lint", "failure", suite=5, ident=13)
MALFORMED = {**run_("lint", "failure", ident=13), "check_suite": {"id": "9"}}
NEUTRAL = run_("lint", "neutral", suite=5, ident=13)
ELSEWHERE = {"id": 1, "slug": "another"}
NO_ID = {**SKIP, "id": "13"}

Row = tuple[str, Mapping[Any, Any], Mapping[str, Any]]
"""When the task is told `checks`, the answers from the second report on, and the lifecycle."""


def failing(
    place: Any, body: Any, endless: Any, end: str = "bound", *, beside: Mapping[Any, Any] | None = None
) -> dict[str, Row]:
    """The rows of a list that does not read: each failure of it at `place`, an answer of another form (`body`) and a
    list of more pages than the build asks for, with the answers `beside` it."""
    answers: dict[str, Any] = {
        "404": MISSING, "5xx": LOST, "other 4xx": REFUSED, "invalid answer": body, "over the limit": TOO_LONG
    }  # fmt: skip
    if endless is not None:
        answers["more pages than asked"] = Endless(endless)
    return {name: (end, {**(beside or {}), place: answer}, REQUIRED_ONLY) for name, answer in answers.items()}


def named(source: str, rows: Mapping[str, Row]) -> dict[str, Row]:
    return {f"{source}: {name}": row for name, row in rows.items()}


NO_LIST: dict[str, Any] = {"message": "x"}
ROWS: dict[str, Row] = {
    "everything reads": ("left out", {}, REQUIRED_ONLY),
    "everything reads, a failed check": ("at once", {LIGHT: found(FAILED), RUNS: flows(OTHER)}, IGNORING),
    # the check runs: the skipped check stands in the list of the commit that does read
    **named("check runs of the head", failing(LIGHT, NO_LIST, found(), beside={MERGED: found(SKIP)})),
    "check runs of the head: one is missing": ("bound", {LIGHT: Short(found(SKIP))}, REQUIRED_ONLY),
    "check runs of the head: no ID": ("at once", {LIGHT: found(NO_ID)}, REQUIRED_ONLY),
    "check runs of the head: no ID, no listing": ("at once", {LIGHT: found(NO_ID), TREE: LOST}, REQUIRED_ONLY),
    "check runs of the head: no ID, no workflow runs": ("at once", {LIGHT: found(NO_ID), RUNS: LOST}, REQUIRED_ONLY),
    **named("check runs of the merge commit", failing(MERGED, NO_LIST, found())),
    "check runs of the merge commit: one is missing": ("bound", {MERGED: Short(found())}, REQUIRED_ONLY),
    "check runs of the merge commit: another one has no ID": (
        "bound", {MERGED: found(run_("other", ident=cast(Any, "7")))}, REQUIRED_ONLY
    ),
    # the combined statuses; more than one page of them never read
    **named("statuses of the head", failing(STATUSES, NO_LIST, None)),
    "statuses of the head: 101": ("bound", {STATUSES: {**STATUS, "total_count": 101}}, REQUIRED_ONLY),
    "statuses of the head: 101, a failed check": (
        "bound", {STATUSES: {**STATUS, "total_count": 101}, LIGHT: found(FAILED), RUNS: flows(OTHER)}, IGNORING
    ),
    **named("statuses of the merge commit", failing(MERGED_STATUSES, NO_LIST, None)),
    "statuses of the merge commit: 101": ("bound", {MERGED_STATUSES: {**STATUS, "total_count": 101}}, REQUIRED_ONLY),
    # the workflow runs
    **named("workflow runs of the head", failing(HEAD_RUNS, NO_LIST, flows())),
    "workflow runs of the head: one is missing": ("bound", {HEAD_RUNS: Short(flows())}, REQUIRED_ONLY),
    "workflow runs of the head: a failed check": ("bound", {HEAD_RUNS: LOST, LIGHT: found(FAILED)}, IGNORING),
    "workflow runs of the head: more pages, a failed check": (
        "bound", {HEAD_RUNS: Endless(flows(OTHER)), LIGHT: found(FAILED)}, IGNORING
    ),
    "workflow runs of the head: a failed check of a malformed suite": (
        "at once", {HEAD_RUNS: LOST, LIGHT: found(MALFORMED)}, IGNORING
    ),
    "workflow runs of the head: a cancelled check of a malformed suite": (
        "at once", {HEAD_RUNS: LOST, LIGHT: found({**MALFORMED, "conclusion": "cancelled"})}, IGNORING
    ),
    "workflow runs of the head: a neutral check of another app": (
        "at once", {HEAD_RUNS: LOST, LIGHT: found({**NEUTRAL, "app": ELSEWHERE})}, IGNORING
    ),
    "workflow runs of the head: a skipped check of another app": (
        "at once", {HEAD_RUNS: LOST, LIGHT: found({**SKIP, "app": ELSEWHERE})}, IGNORING
    ),
    "workflow runs of the head: a neutral check of an unknown suite": (
        "never", {HEAD_RUNS: LOST, LIGHT: found(NEUTRAL)}, IGNORING
    ),
    "workflow runs of the head: a skipped check of an unknown suite": ("never", {HEAD_RUNS: LOST}, IGNORING),
    **named("workflow runs of the merge commit", failing(MERGE_RUNS, NO_LIST, flows())),
    "workflow runs of the merge commit: one is missing": ("bound", {MERGE_RUNS: Short(flows())}, REQUIRED_ONLY),
    "workflow runs of the merge commit: a skipped job of a required workflow": (
        "at once", {MERGE_RUNS: LOST, HEAD_RUNS: flows(path=PATH)}, REQUIRED_ONLY
    ),
    "workflow runs of the merge commit: a failed check of another pull request": (
        "at once", {MERGE_RUNS: LOST, HEAD_RUNS: flows(OTHER), LIGHT: found(FAILED)}, IGNORING
    ),
    "workflow runs of the merge commit: a neutral check of another pull request": (
        "at once", {MERGE_RUNS: LOST, HEAD_RUNS: flows(OTHER), LIGHT: found(NEUTRAL)}, IGNORING
    ),
    "workflow runs: no ID": ("at once", {RUNS: flows(id=None)}, REQUIRED_ONLY),
    "workflow runs: no ID, no listing": ("at once", {RUNS: flows(id="9"), TREE: LOST}, REQUIRED_ONLY),
    "workflow runs: no attempt": ("at once", {RUNS: flows(run_attempt=None)}, REQUIRED_ONLY),
    "workflow runs: no attempt, no listing": ("at once", {RUNS: flows(run_attempt=0), TREE: LOST}, REQUIRED_ONLY),
    "workflow runs: no suite": ("at once", {RUNS: flows(check_suite_id=None)}, REQUIRED_ONLY),
    # the jobs of the skipped run
    **named("jobs", {**failing(JOBS, [], None, "settles"), "5xx": ("bound", {JOBS: LOST}, REQUIRED_ONLY)}),
    "jobs: one is missing": ("settles", {JOBS: jobs(count=1)}, REQUIRED_ONLY),
    "jobs: more than a page": ("at once", {JOBS: FULL}, REQUIRED_ONLY),
    "jobs: no ID": ("settles", {JOBS: jobs(id="13")}, REQUIRED_ONLY),
    "jobs: another attempt": ("at once", {JOBS: jobs(run_attempt=2)}, REQUIRED_ONLY),
    # the comparison of the base with the head
    **named("comparison", {
        **failing(COMPARED, [], None, "settles"),
        "5xx": ("bound", {COMPARED: LOST}, REQUIRED_ONLY),
    }),
    "comparison: a full page": ("at once", {COMPARED: PAGE}, REQUIRED_ONLY),
    "comparison: it adds the workflow": (
        "at once", {COMPARED: one_file(filename=GONE, status="added")}, REQUIRED_ONLY
    ),
    "comparison: it adds the workflow, no listing": (
        "at once", {COMPARED: one_file(filename=GONE, status="added"), TREE: LOST}, REQUIRED_ONLY
    ),
    # the list of the workflows the base has, at a commit
    **named("list of workflows", {
        **failing(TREE, NO_LIST, None, "settles"),
        "5xx": ("bound", {TREE: LOST}, REQUIRED_ONLY),
        "invalid answer": ("at once", {TREE: NO_LIST}, REQUIRED_ONLY),
    }),
    # a `404` says something only where GitHub gives the commit (`AppRead._defines`)
    "list of workflows: 404, the commit does not read": ("bound", {TREE: MISSING, COMMIT: LOST}, REQUIRED_ONLY),
    "configuration: 404, the commit does not read": ("bound", {CONFIGURED: MISSING, COMMIT: LOST}, REQUIRED_ONLY),
    "list of workflows: it may be cut": (
        "at once",
        {TREE: [{"name": f"{at}.yml", "path": f".github/workflows/{at}.yml"} for at in range(hubfacts.LISTING_MAX)]},
        REQUIRED_ONLY,
    ),
    "list of workflows: it has the workflow": (
        "at once", {TREE: [LISTED, {"name": "gone.yml", "path": GONE}]}, REQUIRED_ONLY
    ),
    # the trusted configuration at a commit
    **named("configuration", {
        **failing(CONFIGURED, {"content": None}, None, "settles"),
        "404": ("left out later", {CONFIGURED: MISSING}, REQUIRED_ONLY),
        "5xx": ("bound", {CONFIGURED: LOST}, REQUIRED_ONLY),
    }),
    "configuration: no text": ("settles", {CONFIGURED: file_of(b"\xff\xfe")}, REQUIRED_ONLY),
    "configuration: refused by its rule": ("at once", {CONFIGURED: file_of(b"{}")}, REQUIRED_ONLY),
    "configuration: it names the workflow": ("at once", {CONFIGURED: trusted_file(PATH, GONE)}, REQUIRED_ONLY),
    "configuration: it reads": ("left out", {CONFIGURED: trusted_file(PATH)}, REQUIRED_ONLY),
    **named("tip of the base", failing(TIP_AT, NO_LIST, None)),
}  # fmt: skip

TURN = {"at once": 1, "settles": 2, "bound": 4, "left out": 1, "left out later": 2, "never": 6}
"""The report that ends a row, counted from 0 (`times`, which has no seventh)."""


def times(since: float) -> tuple[float, ...]:
    """When the reports of a row are built, in seconds: the first two, one after an answer settled, the last before the
    bound of a doubt that began at `since`, the one at the bound and one after it. Each sets the clock itself."""
    lasts = since + hubfacts.UNREAD_LASTS_S
    return 0, 60, 60 + hubfacts.DEFINITION_SETTLES_S, lasts - 1, lasts, lasts + 60


def follow(checkpoints: Checkpoints, hub: Hub, row: Mapping[Any, Any], end: str) -> None:
    """The reports of one row, from GitHub's answers to the session."""
    kept, turn, held = KeptAnswers(), TURN[end], judged().answers[LIGHT]
    hub.row = {**row, LIGHT: LOST}
    # the time begins with the first build that holds a failure back: the first one where the other list has the check
    begins = times(0 if isinstance(row.get(MERGED), dict) and SKIP in row[MERGED]["check_runs"] else 60)
    moved(checkpoints, handed(checkpoints))
    for number, after in enumerate(begins[: turn + 2]):
        seen, _ = built_at(hub, kept, after)
        if number == turn and end.startswith("left out"):
            assert (seen["checks"], checks.UNREAD in seen) == ("success", False)
            return
        assert seen["checks"] == "failure", number  # nothing held may merge
        assert (checks.UNREAD in seen) is (number < turn), number
        tells = [told(checks.UNREAD) if number == 0 else told("checks") if number == turn else None, None]
        assert tells_held(checkpoints, seen, running=False) == tells, number
        hub.row = {LIGHT: held, **row}


@pytest.mark.parametrize("name", ROWS)
def test_every_failure_is_told_at_the_latest_after_the_bound(checkpoints: Checkpoints, real: Rules, name: str) -> None:
    end, row, lifecycle = ROWS[name]
    real.config = {**CONFIG, "lifecycle": lifecycle}
    follow(checkpoints, Hub(judged()), row, end)


@pytest.mark.parametrize("word", [checks.GATE_UNREAD, checks.LIGHT_UNREAD])
def test_a_rule_of_the_gate_that_never_reads_is_told_after_the_bound(
    checkpoints: Checkpoints, real: Rules, word: str
) -> None:
    real.unread = {word}
    follow(checkpoints, Hub(judged()), {LIGHT: found()}, "bound")


def test_a_light_workflow_without_a_job_is_told_after_the_bound(
    checkpoints: Checkpoints, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the light-check rule sees it while the checks of the merge commit do not read."""
    modules = rules.modules()
    modules["gate"].light_passes = gate.light_passes
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    passing, gone = flows()["workflow_runs"]
    runs = {"workflow_runs": [{**passing, "conclusion": "skipped"}, gone]}
    row = {MERGED: LOST, LIGHT: found(), RUNS: runs, CONFIGURED: trusted_file(PATH)}
    kept, hub = KeptAnswers(), Hub(judged(), row)
    moved(checkpoints, handed(checkpoints))
    tells = [told(checks.UNREAD), None, told("checks"), None]
    for after, tell in zip((0, hubfacts.UNREAD_LASTS_S - 1, hubfacts.UNREAD_LASTS_S, 900), tells, strict=True):
        seen, _ = built_at(hub, kept, after)
        assert tells_held(checkpoints, seen, running=False) == [tell, None]


def test_a_base_that_moves_again_and_again_does_not_begin_the_time_anew(real: Rules) -> None:
    """Each move gives the head another merge commit, whose checks do not read either."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    hub, kept = Hub(judged()), KeptAnswers()
    for number, after in enumerate((0, 200, 400, 599, 600)):
        hub.read.pulls[0]["merge_commit_sha"] = str(number) * 40
        assert (checks.UNREAD in built_at(hub, kept, after)[0]) is (after < hubfacts.UNREAD_LASTS_S), after


def test_the_time_ends_with_a_build_that_decides_and_not_with_one_that_reads_nothing(real: Rules) -> None:
    """A build that reads no list doubts nothing and decides nothing. Once every check was decided on, a read that fails
    later begins a time of its own."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    hub, kept = Hub(judged()), KeptAnswers()
    lost, none, whole = {JOBS: LOST}, {LIGHT: LOST, MERGED: LOST}, dict[Any, Any]()
    turns: list[tuple[int, dict[Any, Any], bool]] = [
        (0, lost, True), (300, none, True), (600, lost, False), (660, whole, False),
        (700, {RUNS: LOST}, True), (1299, {RUNS: LOST}, True), (1300, {RUNS: LOST}, False),
    ]  # fmt: skip
    for after, hub.row, unread in turns:
        assert (checks.UNREAD in built_at(hub, kept, after)[0]) is unread, after


def test_a_build_that_held_a_failure_back_is_no_build_to_renew(real: Rules) -> None:
    """Its facts would else stand for up to an hour without a build, past the end of the time. Once the failure is told
    nothing is held back any more."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    hub, kept = Hub(judged(), {TIP_AT: LOST}), KeptAnswers()
    assert hubfacts.DOUBTED in built_at(hub, kept, 0)[1]
    assert hubfacts.DOUBTED not in built_at(hub, kept, hubfacts.UNREAD_LASTS_S)[1]
    assert hubfacts.DOUBTED not in hubfacts.PASSING  # no quicker build for it either


def test_a_read_that_keeps_nothing_ends_no_doubt(real: Rules) -> None:
    """Without a memory nobody knows when the doubt began."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    hub = Hub(judged(), {TIP_AT: LOST})
    for after in (0, 9 * hubfacts.UNREAD_LASTS_S):
        assert checks.UNREAD in built_at(hub, None, after)[0]
    hub.row = {}
    assert built_at(hub, None, 0)[0]["checks"] == "success"


def test_many_files_are_told_at_once_beside_a_read_that_never_works(real: Rules) -> None:
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    assert checks.UNREAD not in built_at(Hub(judged(files=MANY), {RUNS: LOST}), KeptAnswers(), 0)[0]
