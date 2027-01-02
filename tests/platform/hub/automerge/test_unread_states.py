"""What the task is told of a head while a read of GitHub fails (ADR-695 section 10 point 7): one table of every read,
the sequences of reports over the stored state, and every short sequence against the rule `develop` had.

The first report of every row is a head whose check runs answer 502: the task is told `checks_unread`, once per head.
From the second report on the answer of the row stands there for good. `ROWS` names when the task is then told `checks`:

- `at once`: at the second report. No later read can show that the check is none of the head.
- `settles`: once the answer stood for `hubfacts.DEFINITION_SETTLES_S`: GitHub said twice that there is none.
- `bound`: by the first report `store.WITHHELD_S` after the second one, and not before: the check is withheld.
- `outage`: never. Nothing that read is red by `develop`'s judgement, so this is the outage of the first report.
- `left out`: never. The check is none of the head, which is no longer held.
- `left out later`: the same once the answer settled.

`develop` (at 38894dfb) tells `checks` at the second report of every row but those of an outage, which it leaves at
`checks_unread` as well, and those that are left out. So each row ends with the notice `develop` tells, at the latest
after the bound, and no row lets a held head pass.

The skipped check is the one job of a workflow the base deleted, the failed one is of a workflow nothing ignores.

==================  ========  ========  ========  =========  =========  =========  =========  =========
Source              404       404       5xx       other 4xx  invalid    over the   cut for    no ID or
                              again                          answer     limit      good       attempt
==================  ========  ========  ========  =========  =========  =========  =========  =========
Check runs          bound     bound     bound     bound      bound      bound      bound      at once
Combined statuses   bound     bound     bound     bound      bound      bound      bound      -
Workflow runs       bound     bound     bound     bound      bound      bound      bound      at once
Jobs of the run     bound     bound     bound     bound      bound      bound      at once    bound
Comparison          bound     bound     bound     bound      bound      bound      at once    -
List of workflows   settles   settles   bound     bound      at once    bound      at once    -
Configuration       left out  left out  bound     bound      bound      bound      -          -
                    later     later
Tip of a branch     bound     bound     bound     bound      bound      bound      -          -
==================  ========  ========  ========  =========  =========  =========  =========  =========

Check runs, statuses and workflow runs are read for the head and for the merge commit, and each of the two has its rows.
So have the tip and the list of workflows of the base and of a default branch that is not the base.
A failed check whose workflow is known to be no ignored one is told at once whatever else did not read. A neutral or
skipped check that is not required is an outage while the workflow runs do not read and the lifecycle ignores some."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import json
import random
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide, hubfacts, ignores, store
from agent_hub.automerge.conditions import Conditions, Facts
from agent_hub.automerge.rules import checks, gate, guard_config
from agent_hub.automerge.rules.read import HOLDING
from agent_hub.device.features import CHECKS_UNREAD
from agent_hub.merging import policy
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.support import hub_key
from tests.platform.hub.automerge.test_conditions import PASSING
from tests.platform.hub.automerge.test_decision import (
    NEW_HEAD,
    OTHER_FACTS,
    THIRD_HEAD,
    a_link,
    facts,
    full,
    setting,
)
from tests.platform.hub.automerge.test_heavyrows import LIGHT, RUNS, STATUSES
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass
from tests.platform.hub.automerge.test_hubdecide_again import end, handed, reported
from tests.platform.hub.automerge.test_hubfacts_build import CONFIG, MERGE, NOW, NUMBER, REPO, Rules, pull, rules, run_
from tests.platform.hub.automerge.test_hubfacts_build import HEAD as BUILT
from tests.platform.hub.automerge.test_own_base_merge import (
    COMPARED,
    GONE,
    HELD,
    JOB,
    JOBS,
    MANY,
    MERGED,
    PAGE,
    PATH,
    QUEUED,
    REQUIRED_ONLY,
    SKIP,
    TIP,
    TIP_AT,
    TREE,
    TURNS,
    VERDICT_UNREAD,
    announce,
    judged,
    moved,
    one_file,
    tells_held,
    unknown,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item

__all__ = ["rules"]

HEAD_RUNS, MERGE_RUNS = (RUNS, BUILT), (RUNS, MERGE)
MERGED_STATUSES = f"/repos/{REPO}/commits/{MERGE}/status"
CONFIGURED = f"/repos/{REPO}/contents/{guard_config.CONFIG_PATH}"
MAIN = "6" * 40
"""The tip of a default branch that is not the base."""
MAIN_AT = f"/repos/{REPO}/git/ref/heads/main"
MAIN_TREE = (TREE, MAIN)
COMMITS = {f"/repos/{REPO}/commits/{tip}": {"sha": tip} for tip in (TIP, MAIN)}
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
    runs of the head and of the merge commit are apart (`HEAD_RUNS`, `MERGE_RUNS`), and so is the list of workflows of
    another default branch (`MAIN_TREE`)."""

    read: Any
    row: dict[Any, Any] = field(default_factory=dict)
    asked: list[tuple[str, Any]] = field(default_factory=list)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        asked = params or {}
        named = (path, asked.get("head_sha", asked.get("ref")))
        self.asked.append(named)
        answer = self.row.get(named, self.row.get(path, COMMITS.get(path)))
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
        if ref in (TIP, MAIN) and CONFIGURED in read.app.row:
            return await guard_config.trusted(read, repo, ref)
        return rules.config

    modules["guard_config"] = SimpleNamespace(trusted=trusted)
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    return rules


@dataclass
class Link:
    """A link whose hub merged the base into its head, and its reports one after the other (`told`)."""

    checkpoints: Checkpoints
    began: datetime = field(init=False)

    def __post_init__(self) -> None:
        moved(self.checkpoints, handed(self.checkpoints))
        self.began = self.checkpoints.outbox.hub.clock()

    def at(self, after: float) -> None:
        """The next report comes `after` seconds: each report moves the clock on by one before it is sent."""
        clock = self.checkpoints.outbox.hub.clock
        clock.advance((self.began - clock()).total_seconds() + after)

    def told(self, after: float, seen: dict[str, Any]) -> str | None:
        """What the report `after` seconds tells of the facts `seen` of a build; the next one, a second later, tells
        nothing."""
        self.at(after)
        first, again = tells_held(self.checkpoints, seen, running=seen.get(checks.RUNNING, False))
        assert again is None
        return None if first is None else str(first["reason"])

    def turn(self, after: float, **found: Any) -> str | None:
        """The same of a head with these facts."""
        self.at(after)
        announce(self.checkpoints, CHECKS_UNREAD)
        finished(self.checkpoints, facts(**{"head_key": NEW_HEAD, "facts_key": OTHER_FACTS, **found}))
        first, again = (reported(self.checkpoints) for _ in range(2))
        assert (first["state"], again["tell"]) == ("waiting", None)
        return None if first["tell"] is None else str(first["tell"]["reason"])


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
        "outage", {HEAD_RUNS: LOST, LIGHT: found({**NEUTRAL, "app": ELSEWHERE})}, IGNORING
    ),
    "workflow runs of the head: a skipped check of another app": (
        "outage", {HEAD_RUNS: LOST, LIGHT: found({**SKIP, "app": ELSEWHERE})}, IGNORING
    ),
    "workflow runs of the head: a neutral check of an unknown suite": (
        "outage", {HEAD_RUNS: LOST, LIGHT: found(NEUTRAL)}, IGNORING
    ),
    "workflow runs of the head: a skipped check of an unknown suite": ("outage", {HEAD_RUNS: LOST}, IGNORING),
    **named("workflow runs of the merge commit", failing(MERGE_RUNS, NO_LIST, flows())),
    "workflow runs of the merge commit: one is missing": ("bound", {MERGE_RUNS: Short(flows())}, REQUIRED_ONLY),
    "workflow runs of the merge commit: a skipped job of a required workflow": (
        "at once", {MERGE_RUNS: LOST, HEAD_RUNS: flows(path=PATH)}, REQUIRED_ONLY
    ),
    "workflow runs of the merge commit: a failed check of another pull request": (
        "at once", {MERGE_RUNS: LOST, HEAD_RUNS: flows(OTHER), LIGHT: found(FAILED)}, IGNORING
    ),
    "workflow runs of the merge commit: a neutral check of another pull request": (
        "outage", {MERGE_RUNS: LOST, HEAD_RUNS: flows(OTHER), LIGHT: found(NEUTRAL)}, IGNORING
    ),
    "workflow runs: no ID": ("at once", {RUNS: flows(id=None)}, REQUIRED_ONLY),
    "workflow runs: no ID, no listing": ("at once", {RUNS: flows(id="9"), TREE: LOST}, REQUIRED_ONLY),
    "workflow runs: no attempt": ("at once", {RUNS: flows(run_attempt=None)}, REQUIRED_ONLY),
    "workflow runs: no attempt, no listing": ("at once", {RUNS: flows(run_attempt=0), TREE: LOST}, REQUIRED_ONLY),
    "workflow runs: no suite": ("at once", {RUNS: flows(check_suite_id=None)}, REQUIRED_ONLY),
    # the jobs of the skipped run
    **named("jobs", failing(JOBS, [], None)),
    "jobs: one is missing": ("bound", {JOBS: jobs(count=1)}, REQUIRED_ONLY),
    "jobs: more than a page": ("at once", {JOBS: FULL}, REQUIRED_ONLY),
    "jobs: no ID": ("bound", {JOBS: jobs(id="13")}, REQUIRED_ONLY),
    "jobs: another attempt": ("at once", {JOBS: jobs(run_attempt=2)}, REQUIRED_ONLY),
    # the comparison of the base with the head
    **named("comparison", failing(COMPARED, [], None)),
    "comparison: a full page": ("at once", {COMPARED: PAGE}, REQUIRED_ONLY),
    "comparison: it adds the workflow": (
        "at once", {COMPARED: one_file(filename=GONE, status="added")}, REQUIRED_ONLY
    ),
    "comparison: it adds the workflow, no listing": (
        "bound", {COMPARED: one_file(filename=GONE, status="added"), TREE: LOST}, REQUIRED_ONLY
    ),
    # the list of the workflows the base has, at a commit
    **named("list of workflows", {
        **failing(TREE, NO_LIST, None),
        "404": ("settles", {TREE: MISSING}, REQUIRED_ONLY),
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
        **failing(CONFIGURED, {"content": None}, None),
        "404": ("left out later", {CONFIGURED: MISSING}, REQUIRED_ONLY),
    }),
    "configuration: no text": ("bound", {CONFIGURED: file_of(b"\xff\xfe")}, REQUIRED_ONLY),
    "configuration: refused by its rule": ("at once", {CONFIGURED: file_of(b"{}")}, REQUIRED_ONLY),
    "configuration: it names the workflow": ("at once", {CONFIGURED: trusted_file(PATH, GONE)}, REQUIRED_ONLY),
    "configuration: it reads": ("left out", {CONFIGURED: trusted_file(PATH)}, REQUIRED_ONLY),
    **named("tip of the base", failing(TIP_AT, NO_LIST, None)),
}  # fmt: skip
ELSEWHERE_ROWS: dict[str, Row] = {
    "everything reads": ("left out", {}, REQUIRED_ONLY),
    **named("tip", failing(MAIN_AT, NO_LIST, None)),
    **named("list of workflows", {
        **failing(MAIN_TREE, NO_LIST, None),
        "404": ("settles", {MAIN_TREE: MISSING}, REQUIRED_ONLY),
        "invalid answer": ("at once", {MAIN_TREE: NO_LIST}, REQUIRED_ONLY),
    }),
    "list of workflows: it has the workflow": (
        "at once", {MAIN_TREE: [LISTED, {"name": "gone.yml", "path": GONE}]}, REQUIRED_ONLY
    ),
}  # fmt: skip
"""The reads of a default branch that is not the base (`beside_main`)."""


def beside_main() -> Any:
    """The answers of `judged` in a repository whose default branch is `main`, at `MAIN`."""
    read = judged()
    base = {"ref": "develop", "repo": {"default_branch": "main"}}
    read.pulls = [pull(changed_files=1, additions=0, deletions=0, base=base)]
    read.answers[MAIN_AT] = {"object": {"sha": MAIN}}
    return read


BEGAN = 60
TIMES = (0, BEGAN, BEGAN + hubfacts.DEFINITION_SETTLES_S, *(BEGAN + store.WITHHELD_S + more for more in (-2, 0, 60)))
"""When the reports of a row come, in seconds, each followed by another one a second later: the first two, one after an
answer settled, the last before the bound, the one at it and one after it. The outage of the first begins no time."""
TURN = {"at once": 1, "settles": 2, "bound": 4, "outage": None, "left out": 1, "left out later": 2}
"""The report of `TIMES` that ends a row, counted from 0; None where none does."""


def follow(checkpoints: Checkpoints, hub: Hub, row: Mapping[Any, Any], end: str) -> None:
    """The reports of one row, from GitHub's answers to the session."""
    kept, turn, held, link = KeptAnswers(), TURN[end], judged().answers[LIGHT], Link(checkpoints)
    hub.row = {LIGHT: LOST}
    for number, after in enumerate(TIMES if turn is None else TIMES[: turn + 2]):
        seen, _ = built_at(hub, kept, after)
        if number == turn and end.startswith("left out"):
            assert (seen["checks"], unknown(seen)) == ("success", None)
            return
        assert seen["checks"] == "failure", number  # nothing held may merge
        held_back = end == "bound" or turn is None or number < turn
        why = checks.UNREAD if number == 0 or end == "outage" else checks.WITHHELD if held_back else None
        assert unknown(seen) == why, number
        tell = checks.UNREAD if number == 0 else "checks" if number == turn else None
        assert link.told(after, seen) == tell, number
        hub.row = {LIGHT: held, **row}


@pytest.mark.parametrize("name", ROWS)
def test_every_failure_is_told_at_the_latest_after_the_bound(checkpoints: Checkpoints, real: Rules, name: str) -> None:
    end, row, lifecycle = ROWS[name]
    real.config = {**CONFIG, "lifecycle": lifecycle}
    follow(checkpoints, Hub(judged()), row, end)


@pytest.mark.parametrize("name", ELSEWHERE_ROWS)
def test_every_failure_of_another_default_branch_is_told_as_well(
    checkpoints: Checkpoints, real: Rules, name: str
) -> None:
    end, row, lifecycle = ELSEWHERE_ROWS[name]
    real.config = {**CONFIG, "lifecycle": lifecycle}
    follow(checkpoints, Hub(beside_main()), row, end)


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
    hub, kept, link = Hub(judged(), row), KeptAnswers(), Link(checkpoints)
    tells = [link.told(after, built_at(hub, kept, after)[0]) for after in BOUND]
    assert tells == ENDS


def test_many_files_are_told_at_once_beside_a_read_that_never_works(real: Rules) -> None:
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    assert unknown(built_at(Hub(judged(files=MANY), {RUNS: LOST}), KeptAnswers(), 0)[0]) is None


# ------------------------------------------------------------------------ what a build asks, and the key of its facts

ORDER: tuple[tuple[str, Any], ...] = (
    (TIP_AT, None), (TREE, TIP), (COMPARED, None), (MAIN_AT, None), (CONFIGURED, MAIN), MAIN_TREE, (JOBS, None)
)  # fmt: skip
"""What a build asks of a skipped run whose workflow no branch has any more, in the order `develop` asks it. Where the
default branch is the base, its tip and its list of workflows are asked once and the configuration at that tip."""
LATE = GitHubAppError("timeout")
EVERY = {**{name: (row, judged) for name, row in ROWS.items()},
         **{f"elsewhere, {name}": (row, beside_main) for name, row in ELSEWHERE_ROWS.items()}}  # fmt: skip


def placed(name: str, rules: Rules) -> tuple[Hub, list[tuple[str, Any]]]:
    """GitHub's answers of a row of the two tables, the trusted configuration among them, and its part of `ORDER`."""
    (_, row, lifecycle), answers = EVERY[name]
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    near = [*ORDER[:3], (CONFIGURED, TIP), ORDER[-1]]
    return Hub(answers(), {CONFIGURED: trusted_file(PATH), **row}), near if answers is judged else list(ORDER)


def asks(hub: Hub, order: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """The reads of one build that ask for a skipped run, each once: a build that left one out reads the tips again."""
    hub.asked.clear()
    built_at(hub, KeptAnswers(), 0)
    return list(dict.fromkeys(one for one in hub.asked if one in order))


@pytest.mark.parametrize("name", EVERY)
def test_a_build_asks_nothing_more_after_an_answer_that_does_not_read(real: Rules, name: str) -> None:
    """Red before (Review 2 of #5589): it went on asking, so a limit of GitHub there ended a build that `develop` ends
    with facts, and nothing was told."""
    hub, order = placed(name, real)
    asked = asks(hub, order)
    assert asked == order[: len(asked)]
    unread = [one for one in asked if isinstance(hub.row.get(one, hub.row.get(one[0])), GitHubAppError)]
    assert unread in ([], asked[-1:])
    for number, place in enumerate(asked):
        for error in (LATE, LOST, REFUSED):
            late = Hub(hub.read, {**hub.row, place: error})
            assert asks(late, order) == asked[: number + 1]
        for code in sorted(HOLDING):  # no fact may rest on it: the build ends and comes again
            late = Hub(hub.read, {**hub.row, place: GitHubAppError(code)})
            with pytest.raises(GitHubAppError, match=code):
                built_at(late, KeptAnswers(), 0)


APART = frozenset(
    [
        "review2_model_read",
        "ready_hold",
        "light_unread",
        "migrations_shown",
        "review_hold",
        "check_details",
        "lifecycle_open",
        "ignored_checks",
        "light_alone",
        "heavy_rows_v2",
        "checks_running",
        "workflow_red",
        "checks_unread",
        "guard_refused",
        "github_merge",
        "after_pulls",
        "review2_after",
        "heavy_checks",
        "migrations_unread",
        "mergeable_unread",
        "changes_by",
        "changes_unread",
        "head_at",
        "text_check",
        "evidence_check",
        "base_tip",
        "notice_owed",
        "base_state",
        "from_admin",
        "from_owner",
        "summary_both",
    ]
)
"""The facts `develop` (at 38894dfb) leaves out of its facts key (`facts_of`, `UNKEYED`): any other name changes it."""


def key_of_develop(kept: hubfacts.Kept, conditions: Conditions) -> str:
    """The facts key `develop` computes for `kept`, whatever release built these facts."""
    absent = {**dict.fromkeys(("waits_for", "earlier_open", "no_change_yet", "rules_released"), False),
              "rules_files": "none"}  # fmt: skip
    found = {name: value for name, value in kept.facts.items() if name not in APART}
    found = {name: value for name, value in found.items() if name not in absent or value != absent[name]}
    found |= {"named_checks": hubfacts.named_checks(conditions.checks, kept), "criteria": found.get("criteria", True)}
    found["merge_methods"] = found.get("merge_methods")
    text = json.dumps({"head": kept.head_sha, "facts": found}, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()


@pytest.mark.parametrize("name", EVERY)
@pytest.mark.parametrize("word", ["", checks.GATE_UNREAD, checks.LIGHT_UNREAD, checks.GUARD_UNREAD])
def test_the_facts_of_every_build_have_the_key_of_develop(real: Rules, name: str, word: str) -> None:
    """Red before (Review 2 of #5589): a build named three facts `develop` does not know."""
    hub, _ = placed(name, real)
    real.unread = {word}
    kept = hubfacts.Kept(UUID(int=1), NUMBER, BUILT, built_at(hub, KeptAnswers(), 0)[0], True, ())
    assert hubfacts.facts_of(kept, Conditions()).facts_key == key_of_develop(kept, Conditions())


@pytest.fixture
def previous(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Whether the hub that decides is the previous release, which takes its own facts key."""
    own, said = hubfacts.facts_of, {"previous": False}

    def facts_of(found: hubfacts.Kept, conditions: Conditions, *, records: bool = False) -> Facts:
        decided = own(found, conditions, records=records)
        return replace(decided, facts_key=key_of_develop(found, conditions)) if said["previous"] else decided

    monkeypatch.setattr(hubfacts, "facts_of", facts_of)
    return said


@pytest.mark.parametrize("ends", [False, True], ids=["it runs", "refused"])
def test_a_rollback_and_an_upgrade_order_nothing_again_and_take_nothing_back(
    checkpoints: Checkpoints, previous: dict[str, bool], *, ends: bool
) -> None:
    """Each hub decides first on the facts the other one built and then on its own. Red before (Review 2 of #5589): the
    previous hub found another key for the same head, ordered a refused merge again and took a running attempt back."""
    ident = handed(checkpoints)
    if ends:
        end(checkpoints, ident, "refused", "github_refused")
        assert reported(checkpoints)["reason"] == "refused"
    for back, unread in ((True, []), (True, None), (False, None), (False, [])) * 2:
        previous["previous"] = back
        finished(checkpoints, facts(**{checks.UNREAD: unread}))
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
        answer = reported(checkpoints)
        assert (answer["state"], answer["reason"]) == (("waiting", "refused") if ends else ("merging", None))
    rows = checkpoints.outbox.desk.rows("SELECT id = %s, cancel_requested, state FROM hub.merge_request", ident)
    assert [tuple(row) for row in rows] == [(True, False, "refused" if ends else "queued")]


# --------------------------------------------------------------------- sequences of reports over the stored state

BOUND = (0, 300, 598, 600, 660)
ENDS = [checks.UNREAD, None, None, "checks", None]
"""What the reports at `BOUND` tell of a head whose red check stays withheld: nothing renews the time but another
head."""
CUT = {**STATUS, "total_count": 101}
"""More statuses than the one page a build reads, so they never read."""


@pytest.mark.parametrize("between", ["nothing", "everything is evicted", "another process"])
def test_what_the_process_forgets_renews_no_time(checkpoints: Checkpoints, real: Rules, between: str) -> None:
    """Review 2 of #5589. Red before for the last two: the time was kept among the answers of the builds."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    hub, kept, link = Hub(judged(), {STATUSES: CUT}), KeptAnswers(), Link(checkpoints)
    tells = []
    for after in BOUND:
        tells.append(link.told(after, built_at(hub, kept, after)[0]))
        if between == "everything is evicted":
            kept.clear()
        elif between == "another process":
            hubfacts.reset()
            kept = KeptAnswers()
            hubdecide.WAITING.clear()
    assert tells == ENDS


def test_a_clean_pull_request_of_the_same_head_renews_no_time(checkpoints: Checkpoints, real: Rules) -> None:
    """Two pull requests share the head, and the skipped check stands at the merge commit of the first one alone.
    Red before (Review 2 of #5589): each build of the clean one ended the doubt of the other."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    row = {LIGHT: found(), MERGED: found(SKIP), MERGED_STATUSES: CUT}
    first, other, kept, link = Hub(judged(), row), Hub(judged(), {}), KeptAnswers(), Link(checkpoints)
    merge = "5" * 40
    other.read.pulls[0]["merge_commit_sha"] = merge
    root = f"/repos/{REPO}/commits/{merge}"
    other.row = {LIGHT: found(), f"{root}/check-runs": found(), f"{root}/status": STATUS}
    tells = []
    for after in BOUND:
        tells.append(link.told(after, built_at(first, kept, after)[0]))
        assert built_at(other, kept, after + 1)[0]["checks"] == "success"
    assert tells == ENDS


@pytest.mark.parametrize("word", [checks.GATE_UNREAD, checks.LIGHT_UNREAD])
def test_a_check_that_runs_in_between_renews_no_time(checkpoints: Checkpoints, real: Rules, word: str) -> None:
    """Red before (Review 2 of #5589): a build with a running check asked nothing of the rule and ended its doubt."""
    real.unread = {word}
    idle, runs = {LIGHT: found()}, {LIGHT: found({**run_("other", ident=12), **QUEUED})}
    hub, kept, link = Hub(judged()), KeptAnswers(), Link(checkpoints)
    tells = []
    for after, hub.row in ((0, idle), (200, runs), (300, idle), (590, runs), (598, idle), (600, runs), (620, idle),
                           (700, runs), (1300, idle)):  # fmt: skip
        tells.append(link.told(after, built_at(hub, kept, after)[0]))
    # a check that runs holds the head for that alone, so nothing is told at 600
    assert tells == [checks.UNREAD, None, None, None, None, None, "checks", None, None]


RED_GUARD = {**HELD["guard"], "red_checks": True}


@pytest.mark.parametrize("unread", [dict[str, Any](), VERDICT_UNREAD], ids=["red first", "unread first"])
def test_a_verdict_that_reads_now_and_then_is_told_once_beside_a_red_check(
    checkpoints: Checkpoints, unread: dict[str, Any]
) -> None:
    """Red before (Review 2 of #5589): the red check was told in place of the verdict that did not read, so the two took
    turns, one notice for every report."""
    link, lost = Link(checkpoints), VERDICT_UNREAD
    turns = [unread, {} if unread else lost] * 3
    tells = [link.turn(200 * number, **RED_GUARD, **turn) for number, turn in enumerate(turns)]
    assert tells == ([checks.UNREAD, "guard"] if unread else ["guard", None]) + [None] * 4


def test_a_verdict_that_never_reads_is_told_after_the_bound_beside_a_red_check(checkpoints: Checkpoints) -> None:
    link = Link(checkpoints)
    tells = [link.turn(after, **RED_GUARD, **VERDICT_UNREAD) for after in BOUND]
    assert tells == [checks.UNREAD, None, None, "guard", None]


def test_migrations_that_never_read_are_told_after_the_bound(checkpoints: Checkpoints) -> None:
    link = Link(checkpoints)
    tells = [link.turn(after, **TURNS["unread migrations"]) for after in BOUND]
    assert tells == [checks.UNREAD, None, None, "migrations", None]


def test_an_ignored_row_that_never_reads_is_told_after_the_bound(checkpoints: Checkpoints, real: Rules) -> None:
    """The ignored rows are judged after the build."""
    hub, kept, link = Hub(judged(), {LIGHT: found()}), KeptAnswers(), Link(checkpoints)
    tells = []
    for after in BOUND:
        whole = hubfacts.Built(BUILT, "develop", built_at(hub, kept, after)[0], hubfacts.Checked(True, None))
        assert whole.facts["checks"] == "success"
        tells.append(link.told(after, ignores.with_reasons(whole, [["web", ignores.UNREAD]]).facts))
    assert tells == ENDS


def test_a_base_that_moves_again_and_again_renews_no_time(checkpoints: Checkpoints, real: Rules) -> None:
    """Each move gives the head another merge commit, whose checks do not read either."""
    real.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    hub, kept, link = Hub(judged()), KeptAnswers(), Link(checkpoints)
    tells = []
    for number, after in enumerate(BOUND):
        hub.read.pulls[0]["merge_commit_sha"] = str(number) * 40
        tells.append(link.told(after, built_at(hub, kept, after)[0]))
    assert tells == ENDS


def test_another_reason_in_between_renews_no_time(checkpoints: Checkpoints) -> None:
    """Once the time is over the two take turns as on `develop`, which knows the last reason told alone."""
    link, held, asks = Link(checkpoints), TURNS["withheld"], {"changes_requested": True}
    turns = [(0, held), (300, asks), (598, held), (600, held), (660, asks), (700, held), (760, held)]
    tells = [link.turn(after, **found) for after, found in turns]
    assert tells == [checks.UNREAD, "changes_requested", None, "checks", "changes_requested", "checks", None]


@pytest.mark.parametrize(
    ("last", "tells"),
    [
        (checks.UNREAD, [None, None, "checks", None]),
        (f"pr_text_{checks.UNREAD}", [None, None, "checks", None]),
        ("guard", [None, None, "checks", None]),
        ("checks", [None] * 4),  # told already
    ],
)
def test_the_time_of_a_notice_an_earlier_release_told_begins_with_the_next_report(
    checkpoints: Checkpoints, last: str, tells: list[str | None]
) -> None:
    """Its row names no time. Red before (#5589): a head that did not read was told nothing more for as long."""
    link = Link(checkpoints)
    link.turn(0, **TURNS["withheld"])
    previous_hub(checkpoints, last, forgets=True)
    began = 9000
    assert [link.turn(began + after, **TURNS["withheld"]) for after in (0, 598, 600, 700)] == tells


def previous_hub(checkpoints: Checkpoints, last: str, *, forgets: bool = False) -> None:
    """The row as the previous hub leaves it that told `last`: it writes `told_key` in its form and no `withheld`, which
    is null where that hub made the row (`forgets`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.auto_merge_state SET told_key = %s, withheld = CASE WHEN %s THEN NULL ELSE withheld END"
        " WHERE tag = %s", f"{hub_key(NEW_HEAD)} {last}", forgets, TAG,
    )  # fmt: skip


def kept_key(checkpoints: Checkpoints) -> str:
    [(key,)] = checkpoints.outbox.desk.rows("SELECT told_key FROM hub.auto_merge_state WHERE tag = %s", TAG)
    return str(key).removeprefix(f"{hub_key(NEW_HEAD)} ")


@pytest.mark.parametrize("name", ["withheld checks", "unread verdict", "unread migrations"])
def test_the_ten_minutes_are_whole_to_a_fraction_of_a_second(name: str) -> None:
    """Red before (Review 2 of #5589): the time was cut to whole seconds, so 599.1 were enough."""
    state, tells = None, []
    for after in (0.9, 600, 600.899999, 600.9):
        tell, state = told_here(state, NEW_HEAD, Step(0, name), after)
        tells.append(tell)
    assert tells == [checks.UNREAD, None, None, SHAPES[name].reason]


def test_only_a_new_head_begins_another_time(checkpoints: Checkpoints) -> None:
    link, held = Link(checkpoints), TURNS["withheld"]
    assert [link.turn(after, **held) for after in (0, 500)] == [checks.UNREAD, None]
    tells = [link.turn(550 + after, head_key=THIRD_HEAD, **held) for after in BOUND]
    assert tells == ENDS


def test_a_failure_that_reads_after_a_long_outage_is_told_at_once(checkpoints: Checkpoints, real: Rules) -> None:
    """Both lists of checks answer 502 at 0 and at 600 s, and the first failed check reads at 700 s. Red before
    (Review 2 of #5589): the outage was told as `checks` at 600 s, and the failure then counted as told."""
    hub, kept, link = Hub(judged(), {LIGHT: LOST, MERGED: LOST}), KeptAnswers(), Link(checkpoints)
    tells = [link.told(after, built_at(hub, kept, after)[0]) for after in (0, 300, 600)]
    hub.row = {LIGHT: found(FAILED), RUNS: flows(OTHER)}
    tells += [link.told(after, built_at(hub, kept, after)[0]) for after in (700, 1300)]
    assert tells == [checks.UNREAD, None, None, "checks", None]


def test_an_outage_is_told_once_however_long_it_lasts(checkpoints: Checkpoints) -> None:
    link = Link(checkpoints)
    tells = [link.turn(after, **TURNS[turn]) for turn in ("unread", "unread guard") for after in (*BOUND, 9000)]
    assert tells == [checks.UNREAD] + [None] * 11


def test_an_outage_before_a_withheld_check_takes_nothing_from_its_time(checkpoints: Checkpoints) -> None:
    link, turns = Link(checkpoints), [(0, "unread"), (500, "withheld"), (1098, "withheld"), (1100, "withheld")]
    assert [link.turn(after, **TURNS[turn]) for after, turn in turns] == [checks.UNREAD, None, None, "checks"]


def test_the_previous_hub_reads_every_notice_this_one_stores(checkpoints: Checkpoints) -> None:
    """A rollback, and a way back. Red before (Review 2 of #5589): the key held a time the previous hub did not know, so
    it told `checks_unread` of the same facts again, and each change of the version did."""
    link, key = Link(checkpoints), checks.UNREAD
    assert link.turn(0, **TURNS["unread"]) == checks.UNREAD
    assert kept_key(checkpoints) == key  # what that hub wrote itself, so it is as silent as after its own notice
    previous_hub(checkpoints, key)
    assert link.turn(900, **TURNS["unread"]) is None
    assert link.turn(1000, **TURNS["withheld"]) is None
    assert kept_key(checkpoints) == key
    previous_hub(checkpoints, "checks")  # that hub knows nothing of what is withheld and tells it
    assert [link.turn(after, **TURNS["withheld"]) for after in (1100, 1700, 2300)] == [None] * 3
    assert link.turn(2400, **TURNS["red"]) is None
    assert kept_key(checkpoints) == "checks"


def test_a_notice_nobody_delivers_starts_the_time_and_is_told_by_the_first_report_that_does(
    checkpoints: Checkpoints,
) -> None:
    """The report of a device that could not open the link tells nobody, and the hub's own pass leaves no row."""
    link = Link(checkpoints)
    announce(checkpoints, CHECKS_UNREAD)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, **TURNS["withheld"]))
    full(checkpoints, item("checking", reason="unopened", auto_merge={"attempt": None}))
    [(key, since)] = checkpoints.outbox.desk.rows("SELECT told_key, withheld FROM hub.auto_merge_state")
    assert (key, str(since).partition(" ")[0]) == (None, hub_key(NEW_HEAD))
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    tells = [link.turn(after, **TURNS["withheld"]) for after in (300, 598, 601, 700)]
    assert tells == [checks.UNREAD, None, "checks", None]


def test_a_setting_of_a_person_renews_no_time(checkpoints: Checkpoints) -> None:
    link, held = Link(checkpoints), TURNS["withheld"]
    assert link.turn(0, **held) == checks.UNREAD
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET state = 'stopped', reason = 'stopped'")
    assert setting(checkpoints, "on")[0] == 200
    assert [link.turn(after, **held) for after in (300, 601)] == [None, "checks"]


# -------------------------------------------------------------- every short sequence against what `develop` tells


@dataclass(frozen=True)
class Shape:
    """The facts of a head, the reason `develop` tells of them by its own name, and what becomes of that: an outage is
    told as `checks_unread` there as well, `withheld` is what this hub alone holds back."""

    facts: Mapping[str, Any]
    reason: str | None
    outage: bool = False
    withheld: bool = False


SHAPES = {
    "green": Shape({"guard": "pending"}, None),
    "running": Shape({**HELD["checks"], checks.RUNNING: True}, None),
    "outage": Shape({**HELD["checks"], checks.UNREAD: True}, "checks", outage=True),
    "outage, guard": Shape({**HELD["guard"], checks.UNREAD: True}, "guard", outage=True),
    "withheld checks": Shape(TURNS["withheld"], "checks", withheld=True),
    "red checks": Shape({**HELD["checks"], "red_checks": True}, "checks"),
    "unread verdict": Shape({**RED_GUARD, **VERDICT_UNREAD}, "guard", withheld=True),
    "red guard": Shape(RED_GUARD, "guard"),
    "unread migrations": Shape(
        {"migrations": "failure", hubfacts.MIGRATIONS_UNREAD: True}, "migrations", withheld=True
    ),
    "red migrations": Shape({"migrations": "failure"}, "migrations"),
    "changes requested": Shape({"changes_requested": True}, "changes_requested"),
    "an earlier build": Shape({**HELD["checks"], "red_checks": True, checks.UNREAD: None}, "checks", withheld=True),
}
LINK = a_link(None)


@dataclass(frozen=True)
class Step:
    """One report: `gap` seconds after the one before, what the build found (`SHAPES`), and how it reaches the task:
    `delivered` at all, to a runner that words `checks_unread` or an `older` one, decided by the `previous` hub, of a
    `new` head."""

    gap: float
    name: str
    delivered: bool = True
    older: bool = False
    previous: bool = False
    new: bool = False


def told_by_develop(key: str | None, head: str, step: Step) -> tuple[str | None, str | None]:
    """What `develop` tells of a report whose row holds `key`, and the key it leaves: the last reason told for the head
    is told no more, and `checks_unread` not after itself, `checks` or `guard`, which the key keeps behind another
    reason. A runner without words for `checks_unread` hears the reason under that key."""
    shape = SHAPES[step.name]
    reason = checks.UNREAD if shape.outage else shape.reason
    of, _, last = (key or "").partition(" ")
    last = last if of == head else ""
    spent = last in (checks.UNREAD, "checks", "guard") or last.endswith(f"_{checks.UNREAD}")
    if reason is None or (spent if reason == checks.UNREAD else last.removesuffix(f"_{checks.UNREAD}") == reason):
        return None, key
    if not step.delivered:
        return None, key
    mark = f"_{checks.UNREAD}" if spent and reason not in (checks.UNREAD, "checks", "guard") else ""
    return shape.reason if step.older else reason, f"{head} {reason}{mark}"


def given(head: str, **found: Any) -> Facts:
    """A head that misses nothing but what the kept facts `found` say, as `hubfacts.facts_of` names it."""
    names = {one.name for one in fields(Facts)} - {checks.UNREAD}
    unread, held = found.get(checks.UNREAD, []), checks.withheld(found)
    said = {"checks_unread": unread is True, "tell_judged": unread is not None, "workflow_red": False}
    said |= {"checks_withheld": checks.WITHHELD in held, "guard_unread": checks.GUARD_UNREAD in held}
    return replace(PASSING, **{**said, "head_key": head, **{name: found[name] for name in names & found.keys()}})


def told_here(state: store.State | None, head: str, step: Step, after: float) -> tuple[str | None, store.State]:
    """What this hub tells of the report and the row it leaves, as `store.decide` goes through its parts."""
    decision, shape = store.Decision(state, []), SHAPES[step.name]
    store._facts(decision, LINK, given(head, **shape.facts), NOW + timedelta(seconds=after))
    assert decision.ordered is None  # no notice lets a held head pass
    tell = store._tell(decision, (None, None))
    if tell is not None and step.older and tell["reason"] == checks.UNREAD:
        tell = store._behind(decision, tell)
    marked = store._mark_told(decision, tell, delivers=step.delivered)
    return None if tell is None or not marked else str(tell["reason"]), cast(store.State, decision.state)


@dataclass
class Heard:
    """What one head's task heard on `develop` and here, and since when this hub owes it a reason."""

    there: int = 0
    here: int = 0
    last: str | None = None
    owed: dict[str, float] = field(default_factory=dict)


def broken(steps: Iterable[Step]) -> str | None:
    """What of the rule one sequence breaks. Each reason `develop` tells is told here at the latest by the first report
    `WITHHELD_S` later that finds it; a head hears at most one notice more; only what is withheld may differ at all; and
    a row the previous hub wrote, or reads, changes none of this."""
    alone: str | None = None
    state: store.State | None = None
    heads = itertools.count()
    head, after, heard, held = NEW_HEAD, 0.0, Heard(), False
    for step in steps:
        after, shape = after + step.gap, SHAPES[step.name]
        if step.new:
            head, heard, held = f"{next(heads):042d}A", Heard(), False
        there, alone = told_by_develop(alone, head, step)
        if step.previous and state is not None:
            tell, key = told_by_develop(state.told_key, head, step)
            state = replace(state, head_key=head, told_key=key)
        else:
            tell, state = told_here(state, head, step, after)
        held = held or (shape.withheld and step.delivered)
        heard.there, heard.here = heard.there + (there is not None), heard.here + (tell is not None)
        heard.last = tell or heard.last
        if tell not in (None, shape.reason) and not (tell == checks.UNREAD and (shape.outage or shape.withheld)):
            return f"{tell} told at {after}"
        if not held and tell != there:
            return f"{tell} told at {after}, not {there}"
        if there is not None and not shape.outage:
            heard.owed.setdefault(str(shape.reason), after)
        if heard.last is not None:
            heard.owed.pop(heard.last, None)
        begun = heard.owed.get(shape.reason or "")
        due = begun is not None and (not shape.withheld or after >= begun + store.WITHHELD_S)
        if due and step.delivered and not shape.outage:
            return f"{shape.reason} untold at {after}"
        if heard.here > heard.there + 1:
            return f"{heard.here} notices at {after}, not {heard.there}"
    return None


def test_every_sequence_hears_what_develop_tells_and_at_most_one_notice_more() -> None:
    """All sequences of three reports at two distances, all of four at one, and many longer ones in which reports are
    not delivered, go to an older runner, come from the previous hub or find a new head. Red before (Review 2 of
    #5589)."""
    short = itertools.product([Step(gap, name) for gap in (60, 600) for name in SHAPES], repeat=3)
    four = itertools.product([Step(300, name) for name in SHAPES], repeat=4)
    chosen, names = random.Random(5589), tuple(SHAPES)

    def seldom(part: float) -> bool:
        return chosen.random() < part

    def one(name: str, *, older: bool) -> Step:
        gap = chosen.choice((0.75, 60, 299.25, 300, 599.25, 600, 700))
        return Step(gap, name, delivered=not seldom(0.15), older=older, previous=seldom(0.15), new=seldom(0.05))

    long = (
        tuple(one(chosen.choice(names), older=older) for _ in range(14)) for older in (seldom(0.2) for _ in range(6000))
    )
    found = ((steps, broken(steps)) for steps in itertools.chain(short, four, long))
    wrong = [(steps, why) for steps, why in found if why is not None]
    assert (len(wrong), wrong[:3]) == (0, [])


def test_the_notice_of_every_reason_keeps_the_form_the_schema_asks() -> None:
    """Also behind `checks`, where it carries the mark that no `checks_unread` follows."""
    for reason in (*store.TOLD, checks.UNREAD):
        for before in (None, f"{NEW_HEAD} checks"):
            key = store.told_key_of(NEW_HEAD, reason, before)
            assert len(key) <= 80
            assert store.was_told(key, NEW_HEAD, reason)
            assert not store.was_told(key, THIRD_HEAD, reason)
