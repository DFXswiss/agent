"""ADR-3826: the facts of a head of the repository concerned, whose light checks the platform runs itself and whose
control check `Database change notice` the hub judges itself where the merge rule selects it (`hubfacts._check_facts`,
`rules.database_notice`, `mergerules.noticing`).

The world is a finished pull request of that repository as the hub read it: no GitHub workflow ran on the head, the
three statuses `agent/format`, `agent/checks` and `agent/ci` passed - the aggregate posted by the CI controller's
account under the base's current definition of the checks - and the trusted lifecycle requires the workflow of the
notice. GitHub is an in-memory read and the other rule modules stand-ins of their interface, as in
`test_hubfacts_build`.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

from agent_hub.automerge import check_details, heldchecks, hubfacts, ignores, mirrored, readied, standing, unchanged
from agent_hub.automerge.rules import checks, database_notice, gate
from agent_hub.coordinator import light as platform_light
from agent_hub.dfx_app import identity
from agent_hub.ghmirror import ci
from agent_hub.mergepolicy.tree import FOUND
from agent_hub.pulls import leftovers
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.ci import definition as device_definition
from agent_runner.ci.area import Area
from tests.platform.hub.automerge.rules.fake_github import FakeGitHub, contents
from tests.platform.hub.automerge.rules.test_rules_read_parity import GUARD_CONFIG, Read
from tests.platform.hub.automerge.test_hubfacts_build import (
    HEAD,
    MERGE,
    NOW,
    NUMBER,
    Answers,
    Rules,
    pull,
    run_,
)

JUDGED = "DFXswiss/backend"
"""The repository concerned, as GitHub names it (`light.PLATFORM`)."""
OTHER = "DFXswiss/other"
NOTICE = database_notice.CHECK
NOTICING = ("develop",)
"""The bases of the repository's merge rule with `database_notice` (`mergerules.noticing`), as the migration seeds
it."""
LOGIN = "dfx-agent[bot]"
"""The CI controller's account (`light.controller`)."""
CONTROLLER = platform_light.controller
"""The hub's own `light.controller`, before the fixture `controller` stands in for it."""
DIGEST = gate.version_of(None)
"""The digest of the base's definition of the checks: the world has no `.agent/ci.json` on the base."""
LIFECYCLE = {
    "enabled": True,
    "auto_ready": False,
    "required_workflows": [NOTICE.path],
    "light_workflows": [".github/workflows/build.yaml", ".github/workflows/lint.yaml", NOTICE.path],
    "ignored_workflows": [],
    "required_checks": {NOTICE.path: [NOTICE.name]},
}
"""A lifecycle modelled on the trusted `.github/pr-guard.json` of the repository concerned today, until its companion
change is merged."""
REQUIRES_NONE = {**LIFECYCLE, "required_workflows": [], "required_checks": {}}
"""The lifecycle once a companion change of that repository took the workflow out of the required ones."""
REMOVED = {**REQUIRES_NONE, "light_workflows": [".github/workflows/build.yaml", ".github/workflows/lint.yaml"]}
"""The same, with the workflow out of the light ones as well."""
STATES = pytest.mark.parametrize(
    "lifecycle", [LIFECYCLE, REQUIRES_NONE, REMOVED], ids=["requires the notice", "requires none", "workflow removed"]
)
"""Both states of the trusted file: the workflow still required, and taken out by the companion change."""
GREEN = ("agent/format", "agent/checks", "agent/ci")
MIGRATION = "migration/1700000000000-example-change.js"
TIP, MOVED = "c" * 40, "d" * 40
"""The base's SHA that GitHub's answer of the pull request names, which is also the tip of the base branch and its
proven tip (`standing.tips`) until a push, and the tip after one."""
IDS = 100
"""GitHub's ID of the oldest status of a head the world posts; each later one has the next."""


def statuses(*found: tuple[str, str]) -> dict[str, Any]:
    """GitHub's combined status of the statuses `found`, oldest first, each the newest of its context, with the IDs
    `with_statuses` gives them in the list."""
    items = [{"context": context, "state": state, "id": IDS + index} for index, (context, state) in enumerate(found)]
    return {"statuses": items, "total_count": len(items)}


def posted(
    state: str,
    *,
    login: str = LOGIN,
    digest: str | None = DIGEST,
    context: str = platform_light.STATUS,
    ident: int = 77,
) -> dict[str, Any]:
    """One item of `GET …/commits/{sha}/statuses` as the CI controller posts it (`definition.stamped`)."""
    description = "3 of 3 passed" if digest is None else f"[{digest}] 3 of 3 passed"
    return {"id": ident, "context": context, "state": state, "description": description, "creator": {"login": login}}


def with_statuses(read: Answers, found: tuple[tuple[str, str], ...], repo: str = JUDGED) -> Answers:
    """The head's combined statuses `found`, and the controller's own list behind them (newest first)."""
    read.answers[f"/repos/{repo}/commits/{HEAD}/status"] = statuses(*found)
    listed = [posted(state, context=context, ident=IDS + index) for index, (context, state) in enumerate(found)]
    read.answers[f"/repos/{repo}/commits/{HEAD}/statuses"] = listed[::-1]
    return read


def listing(read: Answers, listed: list[dict[str, Any]], repo: str = JUDGED) -> Answers:
    """The head's statuses `listed` (newest first) of the aggregate's context, and GitHub's combined status that agrees
    with them, as GitHub answers both: its other contexts as they were, and for that context the newest of `listed`."""
    path = f"/repos/{repo}/commits/{HEAD}"
    read.answers[f"{path}/statuses"] = listed
    combined = [item for item in read.answers[f"{path}/status"]["statuses"] if item["context"] != platform_light.STATUS]
    newest = next((item for item in listed if item["context"] == platform_light.STATUS), None)
    if newest is not None:
        combined.append({"context": platform_light.STATUS, "state": newest["state"], "id": newest["id"]})
    read.answers[f"{path}/status"] = {"statuses": combined, "total_count": len(combined)}
    return read


def tip_at(sha: object) -> dict[str, Any]:
    """GitHub's answer of `GET …/git/ref/heads/{base}` for a branch at `sha` (`hubfacts._tip`)."""
    return {"ref": "refs/heads/develop", "object": {"type": "commit", "sha": sha}}


def finished(repo: str = JUDGED, *, body: str | None = "Summary", files: list[str] | None = None) -> Answers:
    """The read of a finished head: green statuses of the platform, no GitHub run on the head or the merge commit."""
    base = f"/repos/{repo}"
    names = ["src/example/example.service.ts"] if files is None else files
    found = pull(
        head={"sha": HEAD, "ref": "feature", "repo": {"full_name": repo}},
        base={"ref": "develop", "sha": TIP, "repo": {"default_branch": "develop"}},
        body=body,
        changed_files=len(names),
        labels=[],
    )
    read = Answers(
        answers={
            f"{base}/pulls/{NUMBER}": found,
            f"{base}/pulls/{NUMBER}/files": [{"filename": name, "status": "modified"} for name in names],
            f"{base}/commits/{HEAD}/check-runs": {"check_runs": []},
            f"{base}/commits/{MERGE}/check-runs": {"check_runs": []},
            f"{base}/commits/{MERGE}/status": statuses(),
            f"{base}/actions/runs": {"workflow_runs": []},
            f"{base}/pulls/{NUMBER}/reviews": [],
            f"{base}/activity": [{"after": HEAD, "timestamp": "2026-12-15T09:00:00Z"}],
            f"{base}/commits/{HEAD}": {"commit": {"committer": {"date": "2026-12-15T08:00:00Z"}}},
            base: {"allow_merge_commit": False, "allow_squash_merge": True, "default_branch": "develop"},
            f"{base}/rules/branches/develop": [],
            f"{base}/rules/branches/staging": [],
            f"{base}/git/ref/heads/develop": tip_at(TIP),
            f"{base}/git/ref/heads/staging": tip_at(TIP),
        },
        files={".github/auto-merge.json": json.dumps({"schema": "auto-merge/v1", "classes": {}})},
        pulls=[found],
    )
    return with_statuses(read, tuple((context, "success") for context in GREEN), repo)


@dataclass
class JudgedRules(Rules):
    """The stand-ins of `test_hubfacts_build` whose light-check rule also takes `judged` and records it."""

    light_calls: list[dict[str, Any]] = field(default_factory=list)

    def modules(self) -> dict[str, Any]:
        found = super().modules()
        rules = self

        async def light_passes(*_: Any, proven: set[str], **named: Any) -> bool:
            rules.light_calls.append(named)
            return rules.light

        found["gate"].light_passes = light_passes
        return found


@pytest.fixture
def rules(monkeypatch: pytest.MonkeyPatch) -> JudgedRules:
    found = JudgedRules(config={"lifecycle": dict(LIFECYCLE)})
    monkeypatch.setattr(hubfacts, "_rules", found.modules)
    return found


@pytest.fixture(autouse=True)
def controller(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub knows the CI controller's account (`light.controller`)."""
    monkeypatch.setattr(platform_light, "controller", lambda: LOGIN)


def build(
    read: Answers, repo: str = JUDGED, *, triage: bool = False, noticing: tuple[str, ...] = NOTICING
) -> dict[str, Any]:
    named: dict[str, Any] = {"noticing": noticing} if noticing else {}
    built = asyncio.run(hubfacts.build(read, repo, NUMBER, protected=(), now=NOW, triage=triage, **named))
    return built.facts


def checks_of(facts: dict[str, Any]) -> tuple[Any, ...]:
    return facts["checks"], facts["light_missing"], facts["red_checks"], checks.LIFECYCLE_OPEN in facts


def held(facts: dict[str, Any]) -> list[list[str]]:
    """What the build holds the head for itself (`check_details.HELD`)."""
    return list(facts[check_details.KEY].get(check_details.HELD, []))


@STATES
def test_a_finished_head_passes_its_checks(rules: JudgedRules, lifecycle: dict[str, Any]) -> None:
    """A finished head passes whether the trusted file still requires the workflow of the notice (today, until the
    companion change is merged) or no longer does (afterwards)."""
    rules.config = {"lifecycle": dict(lifecycle)}
    facts = build(finished(), triage=True)
    assert checks_of(facts) == ("success", False, False, False)
    assert facts[check_details.KEY] == {"not_started": [], "helpers": [], "time_limit": []}
    assert checks.RUNNING not in facts
    assert facts["triage"]["checks"] == "success"
    assert rules.light_calls == [{"named": False, "judged": NOTICE.path}]


@pytest.mark.parametrize(
    ("found", "state", "missing"),
    [
        ((), "pending", True),
        ((("agent/format", "success"),), "pending", True),
        ((("agent/format", "success"), ("agent/checks", "success")), "pending", True),
        ((("agent/format", "success"), ("agent/ci", "pending")), "pending", False),
        ((("agent/format", "failure"), ("agent/ci", "failure")), "failure", False),
    ],
    ids=["nothing", "format only", "without the aggregate", "aggregate pending", "aggregate failed"],
)
@pytest.mark.parametrize("lifecycle", [LIFECYCLE, REQUIRES_NONE], ids=["requires the notice", "requires none"])
def test_a_head_without_a_passed_aggregate_does_not_pass(
    rules: JudgedRules, found: tuple[tuple[str, str], ...], state: str, missing: bool, lifecycle: dict[str, Any]
) -> None:
    """Point 5: `agent/ci` passed on the head, also when the lifecycle requires nothing; without it the light checks
    are missing and named as not started."""
    rules.config = {"lifecycle": dict(lifecycle)}
    facts = build(with_statuses(finished(), found), triage=True)
    assert (facts["checks"], facts["light_missing"]) == (state, missing)
    assert facts["triage"]["checks"] == state
    named = [platform_light.STATUS] if missing else []
    assert [name for name, _ in facts[check_details.KEY]["not_started"]] == named
    assert held(facts) == []


@pytest.mark.parametrize(
    ("repo", "noticing", "marked"),
    [(JUDGED, NOTICING, True), (JUDGED, (), True), (OTHER, NOTICING, True), (OTHER, (), False)],
    ids=["both judged", "the aggregate judged", "the notice judged", "neither"],
)
def test_a_build_that_judged_the_evidence_marks_its_version(
    rules: JudgedRules, repo: str, noticing: tuple[str, ...], marked: bool
) -> None:
    """Every build that judges the aggregate or the notice keeps the version of that judgement
    (`hubfacts.EVIDENCE_CHECK`), so a later judgement can refuse facts of an earlier one; any other build keeps its
    facts as before."""
    facts = build(finished(repo), repo, noticing=noticing)
    assert facts.get(hubfacts.EVIDENCE_CHECK) == (hubfacts.EVIDENCE_VERSION if marked else None)


def test_the_aggregate_counts_only_on_the_head_itself(rules: JudgedRules) -> None:
    """`agent/ci` passed only on GitHub's merge commit is no aggregate of the head's own light checks."""
    read = with_statuses(finished(), (("agent/format", "success"), ("agent/checks", "success")))
    read.answers[f"/repos/{JUDGED}/commits/{MERGE}/status"] = statuses(("agent/ci", "success"))
    facts = build(read)
    assert (facts["checks"], facts["light_missing"]) == ("pending", True)


@pytest.mark.parametrize(
    ("listed", "reason"),
    [
        ([posted("success", login="someone-else")], check_details.AGGREGATE_FOREIGN),
        ([posted("success", login="dfx-agent")], check_details.AGGREGATE_FOREIGN),
        ([posted("success", digest="0123456789ab")], check_details.AGGREGATE_EARLIER),
        ([posted("success", digest=None)], check_details.AGGREGATE_EARLIER),
        (
            [posted("success", login="someone-else", ident=78), posted("success", digest="0123456789ab")],
            check_details.AGGREGATE_EARLIER,
        ),
    ],
    ids=["another account", "a person of the same name", "an earlier definition", "no digest", "a foreign newer one"],
)
def test_an_aggregate_that_does_not_count_holds_the_head_and_names_why(
    rules: JudgedRules, listed: list[dict[str, Any]], reason: str
) -> None:
    """Finding 1 of Review 2: a passed `agent/ci` of another account or of an earlier definition of the checks never
    passes the head; it is held as without an aggregate, and the tree reads the reason where it reads the rows."""
    facts = build(listing(finished(), listed), triage=True)
    assert (facts["checks"], facts["light_missing"], facts["triage"]["checks"]) == ("pending", True, "pending")
    assert held(facts) == [[platform_light.STATUS, reason]]
    assert facts[check_details.KEY]["not_started"] == []
    assert reason in FOUND


def test_the_controllers_newest_aggregate_decides_over_an_older_one(rules: JudgedRules) -> None:
    """The controller's newest status of the context counts, whatever an older one of it or another account says."""
    newest, older = posted("failure", ident=80), posted("success", ident=70)
    read = listing(finished(), [posted("success", login="x", ident=90), newest, older])
    assert build(read)["checks"] == "failure"


def test_the_aggregate_under_the_bases_current_definition_counts(rules: JudgedRules) -> None:
    """The digest is that of the base's `.agent/ci.json` as the controller stamps it; after the base's definition
    changed, only the controller's new run under the new digest passes the head (`controller._followed`)."""
    read = finished()
    definition = json.dumps({"checks": [{"name": "format"}]})
    read.files[gate.PATH] = definition
    assert held(build(read)) == [[platform_light.STATUS, check_details.AGGREGATE_EARLIER]]
    digest = gate.version_of(definition.encode("utf-8"))
    assert build(listing(read, [posted("success", digest=digest)]))["checks"] == "success"


WITH_HEAVY = json.dumps(
    {
        "checks": [
            {"name": "format", "command": "true", "cpus": 1, "kind": "light"},
            {"name": "checks", "command": "true", "cpus": 1, "kind": "light"},
            {"name": "coverage", "command": "true", "cpus": 1, "kind": "heavy"},
        ]
    }
)
"""A definition on the base that still names a heavy check, which never runs (ADR-4552)."""


def left_behind(state: str, context: str = "agent/coverage", definition: str = WITH_HEAVY) -> Answers:
    """The read of a finished head under `definition` with a status `context` in `state` beside the green ones."""
    read = with_statuses(finished(), ((context, state), *((name, "success") for name in GREEN)))
    read.files[gate.PATH] = definition
    digest = gate.version_of(definition.encode("utf-8"))
    return listing(read, [posted("success", digest=digest)])


APP: dict[str, Any] = {"id": identity.load().app_id, "slug": identity.load().slug}
"""The App the CI controller posts its check runs as."""


def also_as_runs(read: Answers, state: str, context: str = "agent/coverage", app: Any = APP) -> Answers:
    """`read` where the controller reports check runs beside its statuses (`reports` `both`): the green ones as its own
    and `context` in `state` as a run of `app`."""
    digest = gate.version_of(WITH_HEAVY.encode("utf-8"))

    def run(ident: int, name: str, state: str, app: Any) -> dict[str, Any]:
        going, conclusion = state == "pending", {"error": "cancelled"}.get(state, state)
        found = run_(name, conclusion, status="in_progress" if going else "completed", ident=ident)
        return {**found, "conclusion": None if going else conclusion, "app": app, "external_id": digest}

    runs = [run(20 + index, name, "success", APP) for index, name in enumerate(GREEN)]
    runs.append(run(30, context, state, app))
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/check-runs"] = {"check_runs": runs}
    read.answers[f"/repos/{JUDGED}/check-runs/30/annotations"] = []  # asked of a failed run that counts
    return read


@pytest.mark.parametrize("reports", ["statuses", "both"])
@pytest.mark.parametrize("word", ["clean", "unstable"])
@pytest.mark.parametrize("state", ["error", "failure", "pending", "success"])
def test_what_a_heavy_check_left_neither_passes_nor_holds_a_head(
    rules: JudgedRules, state: str, word: str, reports: str
) -> None:
    """ADR-4552: no heavy check runs in the CI, so what an earlier controller left there does not count, neither in the
    state of the checks nor through GitHub's word `unstable`, which counts every status and check run. Red before with
    `both`: the old check run held the head beside a green aggregate (Review 2 of #4552)."""
    read = left_behind(state)
    if reports == "both":
        also_as_runs(read, state)
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = word
    facts = build(read)
    assert checks_of(facts) == ("success", False, False, False)
    assert facts["mergeable"] is True
    assert facts[leftovers.KEY] == ["agent/coverage"]  # what the stored CI and the constraints leave out by


@pytest.mark.parametrize("state", ["failure", "pending"])
@pytest.mark.parametrize(
    "app",
    [{"id": 777, "slug": "other-ci"}, {"id": 777, "slug": APP["slug"]}, None],
    ids=["another App", "another ID", "no App"],
)
def test_another_app_s_run_of_a_heavy_name_still_holds_a_head(rules: JudgedRules, app: Any, state: str) -> None:
    """Only a run of the controller's own App is a leftover, also beside its status of that name."""
    read = also_as_runs(left_behind("error"), state, app=app)
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = "unstable"
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == (state, False)


@pytest.mark.parametrize("state", ["failure", "pending"])
def test_the_controller_s_run_of_a_light_check_still_holds_a_head(rules: JudgedRules, state: str) -> None:
    read = also_as_runs(left_behind("error"), state, "agent/other")
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = "unstable"
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == (state, False)


@pytest.mark.parametrize("state", ["failure", "pending"])
def test_a_status_of_a_light_check_still_holds_a_head(rules: JudgedRules, state: str) -> None:
    read = left_behind(state, "agent/other")
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = "unstable"
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == (state, False)


def test_a_heavy_status_counts_where_the_definition_does_not_read(rules: JudgedRules) -> None:
    """Which checks are heavy is then unknown, so nothing is left out."""
    read = left_behind("failure")
    read.files[gate.PATH] = "{"
    facts = build(read)
    assert facts["checks"] == "failure"
    assert leftovers.KEY not in facts


@pytest.mark.parametrize("word", ["clean", "unstable"])
def test_a_check_the_base_names_heavy_since_the_recorded_base_holds_no_head(rules: JudgedRules, word: str) -> None:
    """#4601: `coverage` was no heavy check yet at the commit GitHub's `base.sha` still names, and is one at the tip.
    Its leftover holds no head. Before, the names were read at `base.sha`, which does not follow the branch, so a red
    one held the head for ever."""
    left = left_behind("failure")
    left.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = word
    read = AtSha(left, {TIP: A_DEFINITION, MOVED: WITH_HEAVY}, tips=(MOVED,))
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == ("success", True)
    assert read.refs == [MOVED, MOVED]


def checks_named(**kinds: str) -> str:
    """A definition with the checks `kinds` names, each of its kind."""
    return json.dumps({"checks": [{"name": n, "command": "true", "cpus": 1, "kind": k} for n, k in kinds.items()]})


WITHOUT_HEAVY = checks_named(format="light", checks="light")
"""`WITH_HEAVY` after the base removed its heavy check."""
NOW_LIGHT = checks_named(format="light", checks="light", coverage="light")
"""`WITH_HEAVY` after the base made its heavy check a light one."""


@pytest.mark.parametrize("word", ["clean", "unstable"])
@pytest.mark.parametrize("state", ["error", "failure", "pending"])
def test_a_heavy_check_the_base_removed_since_the_recorded_base_holds_no_head(
    rules: JudgedRules, state: str, word: str
) -> None:
    """#4601: `coverage` was heavy at the commit `base.sha` still names and is no check at the tip any more. No
    controller posts on its context again, so its leftover would hold the head for ever by the tip's names alone."""
    left = left_behind(state, definition=WITHOUT_HEAVY)
    left.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = word
    read = AtSha(left, {TIP: WITH_HEAVY, MOVED: WITHOUT_HEAVY}, tips=(MOVED,))
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == ("success", True)
    assert facts[leftovers.KEY] == ["agent/coverage"]
    assert read.refs == [MOVED, MOVED, TIP]


@pytest.mark.parametrize(
    ("at_tip", "at_base", "context", "refs"),
    [
        (NOW_LIGHT, WITH_HEAVY, "agent/coverage", [MOVED, MOVED]),
        (WITHOUT_HEAVY, NOW_LIGHT, "agent/coverage", [MOVED, MOVED, TIP]),
        (WITHOUT_HEAVY, WITH_HEAVY, "agent/other", [MOVED, MOVED, TIP]),
        ("{", WITH_HEAVY, "agent/coverage", [MOVED, MOVED]),
    ],
    ids=["light at the tip", "light before", "no check of either", "the tip defines nothing"],
)
def test_a_red_status_the_recorded_base_does_not_excuse_holds_the_head(
    rules: JudgedRules, at_tip: str, at_base: str, context: str, refs: list[str]
) -> None:
    """Only a check that was heavy at `base.sha` and that the tip does not define is left out besides the tip's own
    heavy ones; what the tip names light is judged as such, whatever it was before."""
    left = left_behind("failure", context, at_tip)
    left.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = "unstable"
    read = AtSha(left, {TIP: at_base, MOVED: at_tip}, tips=(MOVED,))
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == ("failure", False)
    assert read.refs == refs


def test_a_head_without_a_leftover_reads_the_definition_at_the_tip_alone(rules: JudgedRules) -> None:
    """A green status of a removed check holds nothing, so the recorded base costs no request."""
    read = AtSha(
        left_behind("success", definition=WITHOUT_HEAVY), {TIP: WITH_HEAVY, MOVED: WITHOUT_HEAVY}, tips=(MOVED,)
    )
    assert build(read)["checks"] == "success"
    assert read.refs == [MOVED, MOVED]


def test_a_ready_leaves_out_a_heavy_check_the_base_removed() -> None:
    left = left_behind("failure", definition=WITHOUT_HEAVY)
    found = left.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]
    found["mergeable_state"] = "unstable"
    read = Again(left, {TIP: WITH_HEAVY, MOVED: WITHOUT_HEAVY}, tips=(MOVED,))
    job = SimpleNamespace(pull=SimpleNamespace(full_name=JUDGED, number=NUMBER))
    tips = (("develop", MOVED),)
    drafted = SimpleNamespace(pull=readied.digest(found), merge=None, base="develop", tips=tips)
    answer = asyncio.run(hubfacts._ready_answer(cast(Any, read), cast(Any, job), cast(Any, drafted)))
    assert answer is not None
    assert answer[0] is True
    assert read.refs == [MOVED, TIP]


@pytest.mark.parametrize(
    ("repo", "word", "refs"),
    [(JUDGED, "unstable", [MOVED]), (JUDGED, "clean", []), (OTHER, "unstable", [])],
    ids=["judged at the tip", "clean asks nothing", "the platform runs no light checks"],
)
def test_a_ready_leaves_out_the_checks_heavy_at_the_tip(repo: str, word: str, refs: list[str]) -> None:
    """The short answer after a Ready (`hubfacts._ready_answer`) takes the tip the build of the draft stood on, and only
    where GitHub says `unstable`: at `base.sha` the leftover of the heavy check would still count."""
    left = left_behind("failure") if repo == JUDGED else finished(repo)
    found = left.answers[f"/repos/{repo}/pulls/{NUMBER}"]
    found["mergeable_state"] = word
    read = Again(left, {TIP: A_DEFINITION, MOVED: WITH_HEAVY}, tips=(MOVED,))
    job = SimpleNamespace(pull=SimpleNamespace(full_name=repo, number=NUMBER))
    tips = (("develop", MOVED),)
    drafted = SimpleNamespace(pull=readied.digest(found), merge=None, base="develop", tips=tips)
    answer = asyncio.run(hubfacts._ready_answer(cast(Any, read), cast(Any, job), cast(Any, drafted)))
    assert answer is not None
    assert answer[0] is (repo == JUDGED)
    assert (read.refs, read.tip_reads) == (refs, 0)


DEFINITIONS = (
    '{"checks": [{"name": "Prüfung", "command": "echo ✓ 検査"}]}\n',
    '\ufeff{"checks": []}\r\n',
    "",
)
"""Texts of the base's `.agent/ci.json` whose bytes differ from their characters: non-ASCII text, a byte order mark and
line ends of two characters, and an empty file."""


@pytest.mark.parametrize("text", DEFINITIONS, ids=["non-ASCII", "byte order mark", "empty"])
def test_the_hub_counts_the_account_and_the_stamp_the_controller_writes(
    rules: JudgedRules, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """Item 4 of Review 1 of #3884: the hub's `light.controller` and its digest of the base's text as `_definition`
    takes it (`gate.version_of`) name the account and the digest the CI controller writes: `<slug>[bot]` of the slug of
    the App of the versioned `dfx_app.json` (`Area.app`), and `definition.version_of` of the raw bytes of the file in
    front of its description (`definition.stamped`). If one of them differed, no aggregate would count and the hub would
    stop merging the repository without a word.

    What it does not prove: that the App the CI controller acts as at GitHub, the one whose installation token posts
    the statuses, is the App of `dfx_app.json`. Both halves read that one versioned identity, the hub and the
    controller's `Area.app`; a controller deployed with the token of another App would post under another account, and
    then no aggregate counts and the head is held (`aggregate_foreign`), never passed."""
    raw = text.encode("utf-8")
    area = SimpleNamespace(app_login=None)
    assert asyncio.run(Area.app(cast(Area, area), {"slug": identity.load().slug})) == {}
    monkeypatch.setattr(platform_light, "controller", CONTROLLER)
    assert area.app_login == platform_light.controller()
    assert gate.version_of(raw) == device_definition.version_of(raw)
    assert gate.version_of(None) == device_definition.version_of(None)
    read = finished()
    read.files[gate.PATH] = base64.b64decode(contents(raw)["content"]).decode("utf-8")  # as `AppRead.file` gives it
    stamp = device_definition.stamped(device_definition.version_of(raw), "Prüfungen bestanden ✓")
    assert gate.version_in(stamp) == device_definition.version_in(stamp)
    item = {"id": 77, "context": platform_light.STATUS, "state": "success", "creator": {"login": area.app_login}}
    assert build(listing(read, [{**item, "description": stamp}]))["checks"] == "success"


# -- a build that read the aggregate is renewed --------------------------------------------------------------------


@dataclass
class Noted:
    """The world's read, noting each read of `_definition` and `_aggregate` as `AppRead` notes it (`hubfacts.Ask`)."""

    read: Answers
    asks: list[hubfacts.Ask] = field(default_factory=list)

    async def file(self, repo: str, path: str, ref: str) -> Any:
        self.asks.append(hubfacts.Ask("one", f"/repos/{repo}/contents/{path}", hubfacts._asked({"ref": ref})))
        return await self.read.file(repo, path, ref)

    async def get(self, path: str, params: Any = None) -> Any:
        self.asks.append(hubfacts.Ask("one", path, hubfacts._asked(params)))
        return await self.read.get(path, params)


def mirror_status(ident: int, login: str | None = LOGIN, context: str = platform_light.STATUS) -> ci.Status:
    """A status of the head as the mirror keeps it: no description."""
    return ci.Status(ident, context, "success", login)


def mirrored_with(*statuses: ci.Status, flows: bool = True) -> mirrored.Mirrored:
    """The pull request as the mirror proves it, the head's statuses `statuses` newest first; the digest of its rows
    stands for `mirrored.load`'s, of which the digest of the head's checks is a part."""
    held = ci.HeadChecks("success", statuses=statuses)
    head = heldchecks.Head(JUDGED, NUMBER, HEAD, held, whole=True, flows=flows)
    empty = mirrored.Listed(0, 0)
    return mirrored.Mirrored(
        None, uuid4(), 1, JUDGED, NUMBER, 1, HEAD, False, 1, mirrored.checks_digest(held), NOW,
        comments=empty, reviews=empty, timeline=True, head=head,
    )  # fmt: skip


def covered(held: mirrored.Mirrored, tips: dict[str, str]) -> list[dict[str, str] | None]:
    """What each read of the aggregate of a finished head stands on (`hubfacts._covers`), None for one nothing answers
    for: then the build is not remembered and the next due time builds it whole."""
    noted = Noted(finished())
    combined = noted.read.answers[f"/repos/{JUDGED}/commits/{HEAD}/status"]["statuses"]
    definition = asyncio.run(hubfacts._definition(noted, JUDGED, TIP))
    assert asyncio.run(hubfacts._aggregate(noted, JUDGED, HEAD, definition, combined)).state == "success"
    job = cast(hubfacts._Job, SimpleNamespace(held=held, tips=tips))
    return [hubfacts._covers(cast(hubfacts.AppRead, None), ask, job, "develop", None) for ask in noted.asks]


LATER = NOW + timedelta(seconds=60)
"""The next due time."""


def seen_of(held: mirrored.Mirrored) -> unchanged.Seen:
    """What the build of `held` was built from, as `hubfacts._seen` remembers it."""
    stood = standing.STANDING.stood(JUDGED, "develop", LATER)
    tips = (("develop", TIP),)
    return unchanged.Seen(
        "inputs", held.digest, HEAD, None, None, True, tips, "develop", stood,
        built_at=NOW, whole_at=NOW, finished=True,
    )  # fmt: skip


def test_a_second_due_time_with_unchanged_checks_renews_the_build() -> None:
    """Item 1 of Review 1 of #3884: the aggregate's list of the head's statuses, which the mirror does not answer (it
    keeps no description), stands on the mirror's digest of those statuses, and its definition on the base's tip; so
    the build is remembered, and the next due time with the same statuses renews it instead of a whole build."""
    held = mirrored_with(mirror_status(77))
    assert covered(held, {"develop": TIP}) == [{"develop": TIP}, {}]
    later = mirrored_with(mirror_status(77))
    assert seen_of(held).same("inputs", later, {"develop": TIP}, LATER)


@pytest.mark.parametrize(
    "statuses",
    [
        (mirror_status(78), mirror_status(77)),
        (mirror_status(78, "someone-else"), mirror_status(77)),
        (mirror_status(78, context="agent/format"), mirror_status(77)),
    ],
    ids=["a new status of the controller", "a foreign status", "a status of another context"],
)
def test_a_new_or_foreign_status_builds_again(statuses: tuple[ci.Status, ...]) -> None:
    """GitHub never changes a status: a new state, stamp or creator is a new status with a new ID, which changes the
    mirror's digest, so the remembered build is not renewed."""
    seen = seen_of(mirrored_with(mirror_status(77)))
    assert not seen.same("inputs", mirrored_with(*statuses), {"develop": TIP}, LATER)


def test_a_changed_definition_of_the_base_builds_again() -> None:
    """The definition is read at the tip the build read itself and stands on the base only where that SHA is the proven
    tip: a build that judged the definition of another commit than the proven tip is not remembered, and a push that
    moves the tip after a remembered build builds again."""
    held = mirrored_with(mirror_status(77))
    assert covered(held, {"develop": MOVED}) == [None, {}]
    assert not seen_of(held).same("inputs", held, {"develop": MOVED}, LATER)


@pytest.mark.parametrize(
    ("tip", "proven", "found"),
    [
        (TIP, TIP, [{"develop": TIP}, {"develop": TIP}]),
        (MOVED, TIP, [None, None]),
        (TIP, None, [None, None]),
        (None, TIP, []),
    ],
    ids=["the proven tip", "a tip not proven", "no proven tip", "the tip not read"],
)
def test_the_names_of_the_heavy_checks_stand_on_the_base_s_proven_tip(
    tip: str | None, proven: str | None, found: list[dict[str, str] | None]
) -> None:
    """The digest of the definition and the names of its heavy checks are read at one tip, so both reads stand together
    and hold no build back from being remembered after the base moved on."""
    noted = Noted(finished())
    asyncio.run(hubfacts._definition(noted, JUDGED, tip))
    asyncio.run(hubfacts._heavy(noted, JUDGED, tip, {}, None))
    tips = {} if proven is None else {"develop": proven}
    job = cast(hubfacts._Job, SimpleNamespace(held=mirrored_with(mirror_status(77)), tips=tips))
    read = cast(hubfacts.AppRead, None)
    assert [hubfacts._covers(read, ask, job, "develop", None) for ask in noted.asks] == found


def test_the_definition_stands_on_the_base_only_in_a_repository_the_platform_checks() -> None:
    """`.agent/ci.json` at a SHA of another repository is a file at a commit as before (`_fixed`), whatever the tip."""
    held = replace(mirrored_with(mirror_status(77)), repo=OTHER)
    ask = hubfacts.Ask("one", f"/repos/{OTHER}/contents/{gate.PATH}", (("ref", TIP),))
    job = cast(hubfacts._Job, SimpleNamespace(held=held, tips={"develop": MOVED}))
    assert hubfacts._covers(cast(hubfacts.AppRead, None), ask, job, "develop", None) == {}
    path = f"/repos/{JUDGED}/contents/{gate.PATH}"
    assert not hubfacts._defined(mirrored_with(mirror_status(77)), path, (("ref", "develop"),))  # by the base's name


@pytest.mark.parametrize(
    ("path", "ref", "good", "stands"),
    [
        (f"/repos/{JUDGED}/check-runs/5/annotations", None, True, {}),
        (f"/repos/{JUDGED}/check-runs/5/annotations", None, False, None),
        (f"/repos/{JUDGED}/contents/{gate.PATH}", "develop", True, {"develop": TIP}),
        (f"/repos/{JUDGED}/contents/{gate.PATH}", "feature", True, None),
    ],
    ids=["annotations of an ended run", "annotations that may grow", "a file by the base's name", "by another name"],
)
def test_the_other_reads_of_a_repository_the_platform_checks_stand_as_before(
    path: str, ref: str | None, good: bool, stands: dict[str, str] | None
) -> None:
    """Beside the definition at a SHA, `_covers` answers as before: the annotations of a check run stand once it ended,
    a file read by a branch's name stands on that branch's proven tip, and one of a branch without a tip on nothing."""
    read = cast(hubfacts.AppRead, SimpleNamespace(for_good=lambda _path: good))
    ask = hubfacts.Ask("one", path, () if ref is None else (("ref", ref),))
    job = cast(hubfacts._Job, SimpleNamespace(held=mirrored_with(mirror_status(77)), tips={"develop": TIP}))
    assert hubfacts._covers(read, ask, job, "develop", None) == stands


@pytest.mark.parametrize(
    "held",
    [
        mirrored_with(mirror_status(77, None)),
        mirrored_with(mirror_status(77), mirror_status(70, None)),
        mirrored_with(mirror_status(77), flows=False),
        replace(mirrored_with(mirror_status(77)), head=None),
    ],
    ids=["an unknown creator", "an older status of an unknown creator", "statuses not proven", "no checks of the head"],
)
def test_a_mirror_that_cannot_prove_the_statuses_never_stands_for_them(held: mirrored.Mirrored) -> None:
    """Where the mirror lacks a creator or does not prove the head's statuses, the aggregate's read stands on nothing:
    the build is not remembered and the next due time reads GitHub again. The mirror never lets a head pass: what
    counts was always read at GitHub."""
    assert covered(held, {"develop": TIP}) == [{"develop": TIP}, None]


@pytest.mark.parametrize(
    ("path", "query"),
    [
        (f"/repos/{JUDGED}/commits/{MERGE}/statuses", (("page", "1"), ("per_page", "100"))),
        (f"/repos/{JUDGED}/commits/{HEAD}/statuses", (("per_page", "100"),)),
        (f"/repos/{JUDGED}/commits/{HEAD}/statuses", (("page", "11"), ("per_page", "100"))),
        (f"/repos/{JUDGED}/commits/{HEAD}/statuses", (("page", "1"), ("per_page", "30"))),
        (f"/repos/{JUDGED}/commits/{HEAD}/statuses", ()),
    ],
    ids=["another commit", "without a page", "beyond the pages read", "another page size", "no query"],
)
def test_only_the_aggregate_s_read_of_the_head_is_covered_so(path: str, query: tuple[tuple[str, str], ...]) -> None:
    assert not hubfacts._stamped(mirrored_with(mirror_status(77)), path, query)
    pages = [(("page", str(number)), ("per_page", "100")) for number in (1, hubfacts.CHECK_PAGES)]
    assert all(hubfacts._stamped(mirrored_with(mirror_status(77)), path.replace(MERGE, HEAD), one) for one in pages)


@pytest.mark.parametrize("unread", ["account", "statuses", "definition"])
def test_what_does_not_read_holds_the_head_and_names_it(
    rules: JudgedRules, monkeypatch: pytest.MonkeyPatch, unread: str
) -> None:
    read = finished()
    if unread == "account":
        monkeypatch.setattr(platform_light, "controller", lambda: None)
    elif unread == "statuses":
        read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = GitHubAppError("unavailable", 502)
    else:
        read.files[gate.PATH] = GitHubAppError("unavailable", 502)
    facts, faults = built_with_faults(read)
    assert (facts["checks"], facts["light_missing"]) == ("pending", True)
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]
    assert faults == [hubfacts.UNREAD]  # not remembered, built again at the waits of `told.AGAIN_S`


def test_a_head_held_while_the_controller_s_account_did_not_load_passes_with_the_next_build(
    rules: JudgedRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task of Review 2 of #3884: an unread aggregate passes with its cause. The build while the controller's account
    does not load notes `UNREAD`, so `_build_one` neither remembers it nor lets it stand: it is built again at the waits
    of `told.AGAIN_S` (0, 4, 15 and 60 seconds, then no more until an event or the ordinary rebuild, no loop), and the
    next build, with the account there, passes. Before, the unread build was remembered and renewed for up to an
    hour."""
    monkeypatch.setattr(platform_light, "controller", lambda: None)
    facts, faults = built_with_faults(finished())
    assert (facts["checks"], faults) == ("pending", [hubfacts.UNREAD])
    assert hubfacts.UNREAD in hubfacts.PASSING
    monkeypatch.setattr(platform_light, "controller", lambda: LOGIN)
    facts, faults = built_with_faults(finished())
    assert (facts["checks"], held(facts), faults) == ("success", [], [])


# -- one consistent state: the list and the combined status agree (finding 1 of Review 2 of #3884) ----------------


def built_with_faults(read: Answers, **named: Any) -> tuple[dict[str, Any], list[str]]:
    """The facts of `read` and the faults the build noted (`hubfacts.FAULTS`), as `_build_one` collects them: a build
    with a fault is never remembered (`_remember`)."""
    faults: list[str] = []
    token = hubfacts.FAULTS.set(faults)
    try:
        return build(read, **named), faults
    finally:
        hubfacts.FAULTS.reset(token)


def shown_as(read: Answers, state: str | None, ident: int = 0) -> Answers:
    """GitHub's combined status of the head, or the mirror in its place, showing `state` with `ident` for the
    aggregate's context (None: nothing), whatever the list says."""
    path = f"/repos/{JUDGED}/commits/{HEAD}/status"
    combined = [item for item in read.answers[path]["statuses"] if item["context"] != platform_light.STATUS]
    if state is not None:
        combined.append({"context": platform_light.STATUS, "state": state, "id": ident})
    read.answers[path] = {"statuses": combined, "total_count": len(combined)}
    return read


@pytest.mark.parametrize(
    ("shown", "listed", "state"),
    [
        (("failure", 103), [posted("success", ident=102)], "failure"),
        (("success", 102), [posted("failure", ident=103), posted("success", ident=102)], "failure"),
        (("failure", 102), [posted("success", ident=103), posted("failure", ident=102)], "failure"),
        (("pending", 102), [posted("success", ident=103), posted("pending", ident=102)], "pending"),
        (("success", 103), [posted("success", ident=102)], "pending"),
        (None, [posted("success", ident=102)], "pending"),
        (("success", 102), [posted("success", login="someone-else", context="lint", ident=102)], "pending"),
    ],
    ids=[
        "the combined status knows a newer failure",
        "the list knows a newer failure",
        "the list knows a newer success over an older failure",
        "the list knows a newer success over an older pending one",
        "the combined status knows a newer success",
        "the combined status shows none",
        "the list shows none",
    ],
)
def test_a_list_that_disagrees_with_the_combined_status_counts_no_better_than_the_worst_and_builds_again(
    rules: JudgedRules, shown: tuple[str, int] | None, listed: list[dict[str, Any]], state: str
) -> None:
    """The combined status and the hub's mirror can already show the controller's newer status while the separate read
    of the list still gives an older one, or the other way round. Then the build judged no one state: the head is held
    as unread, never better than the worst of the two reads, and the build notes `DISAGREED`, so it is not remembered
    and is built again. Before, the older stamped success of the list replaced a newer failure."""
    read = shown_as(finished(), *(shown or (None,)))
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = listed
    facts, faults = built_with_faults(read, triage=True)
    assert (facts["checks"], facts["light_missing"], facts["triage"]["checks"]) == (state, True, state)
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]
    assert faults == [hubfacts.DISAGREED]


def test_a_build_with_disagreeing_reads_is_built_again_soon_and_notes_nothing_outside_a_build() -> None:
    assert hubfacts.DISAGREED in hubfacts.PASSING  # `_build_one`: built once more at the waits of `told.AGAIN_S`
    hubfacts._disagreed()  # outside a build: no list of faults, nothing noted
    assert hubfacts.FAULTS.get() is None


@pytest.mark.parametrize(
    ("newest", "shown", "agrees"),
    [
        (None, None, True),
        (posted("success", ident=7), {"state": "success", "id": 7}, True),
        (posted("success", ident=7), None, False),
        (None, {"state": "success", "id": 7}, False),
        (posted("success", ident=7), {"state": "failure", "id": 7}, False),
        (posted("success", ident=7), {"state": "success", "id": 8}, False),
        ({**posted("success"), "id": None}, {"state": "success", "id": None}, False),
    ],
    ids=["neither", "the same", "only the list", "only the combined", "another state", "another ID", "no ID"],
)
def test_the_list_agrees_only_with_the_same_newest_status(
    newest: dict[str, Any] | None, shown: dict[str, Any] | None, agrees: bool
) -> None:
    assert hubfacts._agrees(newest, shown) is agrees


# -- the aggregate as a check run of the platform's App (ADR-871 section 10, the setting `reports`) --------------------


OTHER_APP = {"id": APP["id"] + 1, "slug": "other-app"}
EARLIER = "0123456789ab"
AT, SOON, LONG_AFTER = "2026-12-15T10:00:00Z", "2026-12-15T10:00:20Z", "2026-12-15T11:00:00Z"
"""A time, one within `hubfacts.APART_S` of it and one beyond."""


def reported(
    conclusion: str | None,
    *,
    ident: int = 500,
    status: str = "in_progress",
    digest: str | None = DIGEST,
    app: dict[str, Any] | None = APP,
    at: str | None = AT,
) -> dict[str, Any]:
    """The aggregate as the CI controller's check run in GitHub's form: ended with `conclusion`, else `status`."""
    found = run_(platform_light.STATUS, suite=3, ident=ident, status="completed" if conclusion else status)
    ended = {"started_at": at, "completed_at": at if conclusion else None}
    return {**found, "conclusion": conclusion, "external_id": digest, "app": app, **ended}


def posted_at(state: str, at: str | None, **named: Any) -> dict[str, Any]:
    return {**posted(state, **named), "created_at": at}


CHECK = "agent/checks"


class Reported(Answers):
    """A head with the statuses `status` of the aggregate and its check runs `runs`; GitHub's list of that name alone
    (`hubfacts._own_runs`), which counts the times it is asked, gives `full` where that is set."""

    def __init__(self, runs: list[dict[str, Any]], status: list[dict[str, Any]], full: Any = None) -> None:
        read = listing(with_statuses(finished(), ()), status)
        super().__init__(answers=read.answers, files=read.files, pulls=read.pulls)
        self.full, self.asked = full, 0
        self.migrations: list[dict[str, Any]] | None = None
        self.asked_migrations = 0
        self.checks: Any = None
        self.asked_checks: list[str] = []
        self.answers[f"/repos/{JUDGED}/commits/{HEAD}/check-runs"] = {"check_runs": runs}
        for item in runs:
            self.answers[f"/repos/{JUDGED}/check-runs/{item['id']}/annotations"] = []

    async def get(self, path: str, params: Any = None) -> Any:
        if not path.endswith(f"/commits/{HEAD}/check-runs"):
            return await super().get(path, params)
        assert params["filter"] == "all"
        if params["check_name"] == hubfacts.MIGRATIONS:
            self.asked_migrations += 1
            return await super().get(path, params) if self.migrations is None else {"check_runs": self.migrations}
        if params["check_name"] == CHECK:
            self.asked_checks.append(params["check_name"])
            if isinstance(self.checks, Exception):
                raise self.checks
            return await super().get(path, params) if self.checks is None else {"check_runs": self.checks}
        assert params["check_name"] == platform_light.STATUS
        self.asked += 1
        if isinstance(self.full, Exception):
            raise self.full
        return await super().get(path, params) if self.full is None else {"check_runs": self.full}


def heavy_run(conclusion: str | None, word: str, app: dict[str, Any] = APP, definition: str = WITH_HEAVY) -> Answers:
    """A finished head under `definition` with a check run of the check `coverage` by `app` and no status of it;
    GitHub's word for the head is `word`."""
    read = left_behind("success", "agent/format", definition)
    run = {**reported(conclusion, app=app), "name": "agent/coverage"}
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/check-runs"] = {"check_runs": [run]}
    read.answers[f"/repos/{JUDGED}/check-runs/{run['id']}/annotations"] = []
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = word
    return read


@pytest.mark.parametrize("word", ["clean", "unstable"])
@pytest.mark.parametrize("conclusion", [None, "cancelled", "failure", "success"])
def test_a_check_run_of_a_heavy_check_neither_passes_nor_holds_a_head(
    rules: JudgedRules, conclusion: str | None, word: str
) -> None:
    """ADR-4552 for a controller that reports check runs (ADR-4550): its last word about a heavy check is a check run
    that ended `cancelled`, which counts as little as the status does."""
    facts = build(heavy_run(conclusion, word))
    assert checks_of(facts) == ("success", False, False, False)
    assert facts["mergeable"] is True


def test_a_check_run_of_another_app_named_like_a_heavy_check_still_holds_a_head(rules: JudgedRules) -> None:
    facts = build(heavy_run("failure", "unstable", OTHER_APP))
    assert (facts["checks"], facts["mergeable"]) == ("failure", False)


@pytest.mark.parametrize("word", ["clean", "unstable"])
@pytest.mark.parametrize("conclusion", [None, "cancelled", "failure"])
def test_a_check_run_of_a_heavy_check_the_base_removed_holds_no_head(
    rules: JudgedRules, conclusion: str | None, word: str
) -> None:
    """#4601: as `test_a_heavy_check_the_base_removed_since_the_recorded_base_holds_no_head`, for a controller that
    reports check runs."""
    left = heavy_run(conclusion, word, definition=WITHOUT_HEAVY)
    read = AtSha(left, {TIP: WITH_HEAVY, MOVED: WITHOUT_HEAVY}, tips=(MOVED,))
    facts = build(read)
    assert (facts["checks"], facts["mergeable"]) == ("success", True)
    assert facts[leftovers.KEY] == ["agent/coverage"]
    assert read.refs == [MOVED, MOVED, TIP]


@pytest.mark.parametrize(
    ("app", "at_tip"), [(OTHER_APP, WITHOUT_HEAVY), (APP, NOW_LIGHT)], ids=["another app", "light at the tip"]
)
def test_a_red_check_run_the_recorded_base_does_not_excuse_holds_the_head(
    rules: JudgedRules, app: dict[str, Any], at_tip: str
) -> None:
    left = heavy_run("failure", "unstable", app, at_tip)
    facts = build(AtSha(left, {TIP: WITH_HEAVY, MOVED: at_tip}, tips=(MOVED,)))
    assert (facts["checks"], facts["mergeable"]) == ("failure", False)


@pytest.mark.parametrize(
    ("runs", "state", "reason"),
    [
        ([reported("success")], "success", None),
        ([reported(None)], "pending", None),
        ([reported(None, status="queued")], "pending", None),
        ([reported("failure")], "failure", None),
        ([reported("timed_out")], "failure", None),
        ([reported("cancelled")], "failure", None),
        ([reported("neutral")], "failure", None),
        ([reported("success", digest=EARLIER)], "pending", check_details.AGGREGATE_EARLIER),
        ([reported("success", digest=None)], "pending", check_details.AGGREGATE_EARLIER),
        ([reported("success", app=OTHER_APP)], "pending", check_details.AGGREGATE_FOREIGN),
        ([reported(None, ident=500), reported("success", ident=501)], "success", None),
        ([reported("success", ident=500), reported(None, ident=501)], "pending", None),
        ([reported("success", ident=500), reported("failure", ident=501)], "failure", None),
        ([reported("success"), reported("success", ident=501, app=OTHER_APP)], "success", None),
        ([reported("failure"), reported("success", ident=501, app=OTHER_APP)], "failure", None),
        ([reported("success"), reported("failure", ident=501, app=OTHER_APP)], "failure", None),
    ],
    ids=[
        "passed", "running", "queued", "failed", "timed out", "cancelled", "neutral", "an earlier definition",
        "no digest", "another App", "a leftover running one below a passed one", "a newer running one",
        "a newer failed one", "a newer passed one of another App", "a foreign passed one over a failed one",
        "a failed check of another App stays one",
    ],
)  # fmt: skip
def test_the_aggregate_counts_as_a_check_run_alone(
    rules: JudgedRules, runs: list[dict[str, Any]], state: str, reason: str | None
) -> None:
    """With `check_runs` the head carries no status of the controller. Only the App's own newest run under the base's
    current definition counts. Red on the old state: the aggregate was always missing, so no head merged."""
    read = Reported(runs, [])
    facts, faults = built_with_faults(read, triage=True)
    assert (facts["checks"], facts["triage"]["checks"], facts["light_missing"]) == (state, state, reason is not None)
    assert held(facts) == ([] if reason is None else [[platform_light.STATUS, reason]])
    assert facts[check_details.KEY]["not_started"] == []
    assert faults == []


@pytest.mark.parametrize(
    ("status", "run", "state", "reason"),
    [
        (posted_at("success", AT), reported("success", at=SOON), "success", None),
        (posted_at("success", SOON), reported(None), "pending", None),
        (posted_at("pending", AT), reported("success", at=SOON), "pending", None),
        (posted_at("failure", AT), reported("success", at=SOON), "failure", None),
        (posted_at("success", AT), reported("failure", at=SOON), "failure", None),
        (posted_at("success", None), reported("failure", at=LONG_AFTER), "failure", None),
        (posted_at("failure", LONG_AFTER), reported("success", at=None), "failure", None),
        (posted_at("pending", AT), reported("success", at=LONG_AFTER), "success", None),
        (posted_at("failure", AT), reported("success", at=LONG_AFTER), "success", None),
        (posted_at("success", AT), reported("failure", at=LONG_AFTER), "failure", None),
        (posted_at("success", AT), reported(None, at=LONG_AFTER), "pending", None),
        (posted_at("success", LONG_AFTER), reported(None), "success", None),
        (posted_at("failure", LONG_AFTER), reported("success"), "failure", None),
        (posted_at("success", AT, digest=EARLIER), reported("success", at=LONG_AFTER), "success", None),
        (
            posted_at("success", AT, digest=EARLIER),
            reported("success", at=SOON),
            "pending",
            check_details.AGGREGATE_EARLIER,
        ),
        (
            posted_at("success", AT),
            reported("success", digest=EARLIER, at=LONG_AFTER),
            "pending",
            check_details.AGGREGATE_EARLIER,
        ),
        (posted_at("success", LONG_AFTER, login="someone-else"), reported("failure"), "failure", None),
    ],
    ids=[
        "both passed", "the run still runs", "the status still waits", "the status failed", "the run failed",
        "a status without a time", "a run without a time", "check runs since a waiting status",
        "check runs since a failed status", "a newer failed run", "a newer running run", "statuses since a leftover",
        "a newer failed status", "a newer run after an earlier definition", "one of both of an earlier definition",
        "a newer run of an earlier definition", "a newer status of another account",
    ],
)  # fmt: skip
def test_where_status_and_check_run_stand_the_newer_or_the_worse_decides(
    rules: JudgedRules, status: dict[str, Any], run: dict[str, Any], state: str, reason: str | None
) -> None:
    """The setting `both`, and a head on which `reports` changed: two reports of one change lie seconds apart, and the
    worse one counts; further apart the newer one does (`hubfacts._deciding`)."""
    facts, faults = built_with_faults(Reported([run], [status]))
    assert (facts["checks"], facts["light_missing"], faults) == (state, reason is not None, [])
    assert held(facts) == ([] if reason is None else [[platform_light.STATUS, reason]])


@pytest.mark.parametrize(
    ("listed", "status", "full", "state", "fault"),
    [
        (reported("success"), [], [], "pending", hubfacts.DISAGREED),
        (reported("success"), [], [reported("failure")], "failure", hubfacts.DISAGREED),
        (reported("failure"), [], [reported("success")], "failure", hubfacts.DISAGREED),
        (reported("success"), [], [reported(None)], "pending", hubfacts.DISAGREED),
        (reported("success"), [posted("failure")], [], "failure", hubfacts.DISAGREED),
        (reported("success"), [], [reported("success", app=None)], "pending", hubfacts.UNREAD),
        (reported("success"), [], [{**reported("success"), "id": None}], "pending", hubfacts.UNREAD),
        (reported("success"), [], GitHubAppError("unavailable", 502), "pending", hubfacts.UNREAD),
        (reported("success"), [posted("failure")], GitHubAppError("unavailable", 502), "failure", hubfacts.UNREAD),
        (
            reported("success"),
            [],
            [reported("success", ident=1000 + index) for index in range(hubfacts.PAGE)],
            "pending",
            hubfacts.UNREAD,
        ),
    ],
    ids=[
        "not named", "failed there", "passed there", "running there", "not named beside a failed status",
        "no App named", "no ID", "no answer", "no answer beside a failed status", "more than the pages hold",
    ],
)  # fmt: skip
def test_a_list_of_the_check_runs_that_does_not_read_or_agree_passes_no_head(
    rules: JudgedRules, *, listed: dict[str, Any], status: list[dict[str, Any]], full: Any, state: str, fault: str
) -> None:
    """The head is held as unread, never better than the worst entry either read named, and built again soon."""
    facts, faults = built_with_faults(Reported([listed], status, full))
    assert (facts["checks"], facts["light_missing"], faults) == (state, True, [fault])
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]


@pytest.mark.parametrize(
    ("listed", "full", "state"),
    [
        (reported(None, status="queued"), [reported(None)], "pending"),
        (reported("success"), [reported("success"), reported(None, ident=501)], "pending"),
        (reported("success"), [reported("success"), reported("failure", ident=501)], "failure"),
    ],
    ids=["a start GitHub delivers not", "a newer one that runs", "a newer failed one"],
)
def test_the_newest_run_of_github_s_full_list_decides(
    rules: JudgedRules, listed: dict[str, Any], full: list[dict[str, Any]], state: str
) -> None:
    facts, faults = built_with_faults(Reported([listed], [], full))
    assert (facts["checks"], held(facts), faults) == (state, [], [])


def test_a_head_without_an_own_check_run_of_the_aggregate_costs_no_request(rules: JudgedRules) -> None:
    for runs in ([], [reported("success", app=OTHER_APP)]):
        read = Reported(runs, [posted("success")])
        assert (build(read)["checks"], read.asked) == ("success", 0)
    read = Reported([reported("success")], [])
    assert (build(read)["checks"], read.asked) == ("success", 1)


def check_run(conclusion: str | None, *, ident: int = 700, **named: Any) -> dict[str, Any]:
    return {**reported(conclusion, ident=ident, **named), "name": CHECK}


def unnamed(conclusion: str | None) -> dict[str, Any]:
    """A check run of the App without an ID."""
    return {**check_run(conclusion), "id": None}


UNAVAILABLE = GitHubAppError("unavailable", 502)


@pytest.mark.parametrize(
    ("listed", "full", "state", "asked", "faults"),
    [
        ([check_run("cancelled")], [check_run("cancelled"), check_run("success", ident=701)], "success", 1, []),
        ([check_run("cancelled")], [check_run("cancelled"), check_run(None, ident=701)], "pending", 1, []),
        ([check_run("cancelled")], [check_run("cancelled"), check_run("failure", ident=701)], "failure", 1, []),
        ([check_run("cancelled", ident=701)], [check_run("success"), check_run("cancelled", ident=701)], "failure", 1,
         []),
        ([check_run("cancelled")], [], "failure", 1, []),
        ([check_run("cancelled")], UNAVAILABLE, "failure", 1, [hubfacts.UNREAD]),
        ([check_run("cancelled"), check_run("success", ident=701)], None, "success", 0, []),
        ([check_run("success"), check_run("failure", ident=701)], None, "failure", 0, []),
        ([check_run("success")], None, "success", 0, []),
        ([check_run("cancelled", app=OTHER_APP), check_run("success", ident=701)], None, "failure", 0, []),
        ([check_run("cancelled"), unnamed("failure")], [check_run("cancelled"), check_run("success", ident=701)],
         "failure", 1, []),
        ([check_run("success"), unnamed("cancelled")], None, "failure", 1, [hubfacts.UNREAD]),
    ],
    ids=[
        "a newer passed one", "a newer running one", "a newer failed one", "itself the newest", "not named",
        "no answer", "both listed", "a newer failed one listed", "no cancelled one", "one of another App stays",
        "a failed one without an ID stays", "a cancelled one without an ID stays",
    ],
)  # fmt: skip
def test_of_the_check_runs_of_a_check_the_newest_by_its_id_counts(
    rules: JudgedRules, *, listed: list[dict[str, Any]], full: Any, state: str, asked: int, faults: list[str]
) -> None:
    """ADR-4550: the end of a replaced check run that GitHub took only after the newer one completed ended last, so
    GitHub's list of the latest runs may name it alone. Red on the old state: the `cancelled` one held a green head."""
    read = Reported([reported("success"), *listed], [])
    read.checks = full
    for item in full if isinstance(full, list) else ():
        read.answers[f"/repos/{JUDGED}/check-runs/{item['id']}/annotations"] = []
    facts, noted = built_with_faults(read)
    assert (facts["checks"], len(read.asked_checks), noted) == (state, asked, faults)


@pytest.mark.parametrize("sha", [HEAD, MERGE], ids=["head", "merge commit"])
@pytest.mark.parametrize("turn", [1, -1], ids=["as listed", "turned"])
@pytest.mark.parametrize(
    ("runs", "state"),
    [
        ([check_run("failure", ident=42), unnamed("neutral")], "failure"),
        ([check_run(None, ident=42), unnamed("neutral")], "pending"),
        ([check_run("failure", ident=42), unnamed("success")], "failure"),
        ([check_run("failure", ident=42), unnamed(None)], "failure"),
        ([check_run("success", ident=42), unnamed("failure")], "failure"),
        ([check_run("success", ident=42), unnamed("neutral")], "success"),
        ([unnamed("failure"), unnamed("neutral")], "failure"),
        ([unnamed("failure"), unnamed("success")], "failure"),
        ([unnamed(None), unnamed("success")], "pending"),
    ],
    ids=[
        "failed, neutral without", "running, neutral without", "failed, passed without", "failed, running without",
        "passed, failed without", "passed, neutral without", "both without, neutral", "both without, passed",
        "both without, running",
    ],
)  # fmt: skip
def test_a_check_run_without_an_id_replaces_no_other_and_is_replaced_by_none(
    rules: JudgedRules, runs: list[dict[str, Any]], state: str, turn: int, sha: str
) -> None:
    """A `neutral` one says nothing and is left out. Taken for the newest it hid the failed one: the head passed."""
    read, path = Reported([reported("success")], []), f"/repos/{JUDGED}/commits/{sha}/check-runs"
    read.answers[path] = {"check_runs": [*read.answers[path]["check_runs"], *runs[::turn]]}
    read.answers[f"/repos/{JUDGED}/check-runs/42/annotations"] = []
    assert build(read)["checks"] == state


def mirror_run(app: int | None = APP["id"], status: str = "completed") -> ci.Run:
    conclusion = "success" if status == "completed" else None
    return ci.Run(500, app, "dfx-agent", platform_light.STATUS, 3, status, conclusion)


def test_a_build_that_read_the_check_runs_is_renewed_only_while_the_mirror_shows_the_same() -> None:
    """The read of the aggregate's check runs stands on the mirror's digest like that of its statuses (`_stamped`)."""
    path = f"/repos/{JUDGED}/commits/{HEAD}/check-runs"
    params: dict[str, str | int] = {
        "check_name": platform_light.STATUS, "filter": "all", "per_page": hubfacts.PAGE, "page": 1,
    }  # fmt: skip

    def held_with(*runs: ci.Run, flows: bool = True) -> mirrored.Mirrored:
        checked = ci.HeadChecks("success", runs=runs)
        head = heldchecks.Head(JUDGED, NUMBER, HEAD, checked, whole=True, flows=flows)
        return replace(mirrored_with(), head=head, digest=mirrored.checks_digest(checked))

    query = hubfacts._query(params)
    assert hubfacts._stamped(held_with(mirror_run()), path, query)
    assert held_with(mirror_run()).answer(path, query, None) is None  # the mirror names no digest: GitHub is asked
    assert not hubfacts._stamped(held_with(mirror_run(app=None)), path, query)
    assert not hubfacts._stamped(held_with(mirror_run(), flows=False), path, query)
    named = {name: hubfacts._query({**params, "check_name": name}) for name in ("lint", "agent/approval", CHECK)}
    assert [hubfacts._stamped(held_with(mirror_run()), path, asked) for asked in named.values()] == [False, False, True]
    for changed in ({"filter": "latest"}, {"page": hubfacts.CHECK_PAGES + 1}, {"status": "completed"}):
        assert not hubfacts._stamped(held_with(mirror_run()), path, hubfacts._query({**params, **changed}))
    assert held_with(mirror_run()).digest != held_with(mirror_run(status="in_progress")).digest


Given = list[list[dict[str, Any]]]


@pytest.fixture
def given(rules: JudgedRules, monkeypatch: pytest.MonkeyPatch) -> Given:
    """The statuses `agent/migrations` each build hands to `rules.migrations.state`."""
    given: Given = []

    async def state(
        _read: Any, _repo: str, _base: str, statuses: list[dict[str, Any]], _files: Any, *, proven: Any
    ) -> str:
        given.append([status for status in statuses if status["context"] == hubfacts.MIGRATIONS])
        return "success"

    modules = rules.modules()
    modules["migrations"].state = state
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    return given


def migration_run(conclusion: str | None, *, ident: int = 600, **named: Any) -> dict[str, Any]:
    return {**reported(conclusion, ident=ident, **named), "name": hubfacts.MIGRATIONS}


def test_the_migration_check_counts_as_a_check_run_as_well(given: Given) -> None:
    """`rules.migrations.state` gets the App's own run of `agent/migrations` among the statuses, no other App's."""
    foreign = migration_run("success", ident=601, app=OTHER_APP)
    build(Reported([reported("success"), migration_run("failure"), foreign], []))
    assert given == [[{"context": hubfacts.MIGRATIONS, "state": "failure", "id": 600}]]


@pytest.mark.parametrize(
    ("run", "state", "at", "login", "full", "counted"),
    [
        (migration_run(None), "success", LONG_AFTER, LOGIN, None, "success"),
        (migration_run(None, status="queued"), "success", LONG_AFTER, LOGIN, None, "success"),
        (migration_run(None), "success", SOON, LOGIN, None, "pending"),
        (migration_run(None, at=LONG_AFTER), "success", AT, LOGIN, None, "pending"),
        (migration_run(None, at=None), "success", LONG_AFTER, LOGIN, None, "pending"),
        (migration_run(None), "success", None, LOGIN, None, "pending"),
        (migration_run(None), "success", LONG_AFTER, "someone-else", None, "pending"),
        (migration_run(None), "success", LONG_AFTER, None, None, "pending"),
        (migration_run("failure"), "success", LONG_AFTER, LOGIN, None, "success"),
        (migration_run("failure"), "success", SOON, LOGIN, None, "failure"),
        (migration_run("failure", at=LONG_AFTER), "success", AT, LOGIN, None, "failure"),
        (migration_run("failure"), "success", LONG_AFTER, "someone-else", None, "failure"),
        (migration_run("cancelled"), "success", LONG_AFTER, LOGIN, None, "success"),
        (migration_run("cancelled"), "success", SOON, LOGIN, None, "failure"),
        (migration_run("neutral"), "success", SOON, LOGIN, None, "success"),
        (migration_run(None), "failure", LONG_AFTER, LOGIN, None, "failure"),
        (migration_run(None), "pending", LONG_AFTER, LOGIN, None, "pending"),
        (migration_run(None), "success", LONG_AFTER, LOGIN, [migration_run("failure")], "pending"),
        (migration_run(None), "success", LONG_AFTER, LOGIN, [migration_run(None, ident=601)], "pending"),
        (migration_run(None), "success", LONG_AFTER, LOGIN, [], "pending"),
        (migration_run(None), "success", LONG_AFTER, LOGIN, [migration_run(None, app=None)], "pending"),
    ],
    ids=[
        "a leftover running one", "a leftover queued one", "within a minute", "an older status",
        "a run without a time", "a status without a time", "another account's status", "a status of nobody",
        "an older failed run", "failed within a minute", "a newer failed run", "failed beside another account's status",
        "an older cancelled run", "cancelled within a minute", "a run left without a verdict",
        "a newer failed status", "a newer waiting status",
        "the run failed meanwhile", "a newer run", "the list names no run", "a run of no App",
    ],
)  # fmt: skip
def test_a_green_status_of_the_migrations_outlives_only_an_older_run_in_every_judgement(
    given: Given, *, run: dict[str, Any], state: str, at: str | None, login: Any, full: Any, counted: str
) -> None:
    """ADR-4550: a device's controller that stopped may leave its check run unfinished, and the hub then writes the
    status. Whatever is not proven keeps the worse of the two. Red on the old state: the judgement of the migrations
    passed, but the run still held the head in the state of all its checks."""
    status = posted_at(state, at, login=login, context=hubfacts.MIGRATIONS, ident=90)
    read = Reported([reported("success"), run], [])
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = [status]
    combined = read.answers[f"/repos/{JUDGED}/commits/{HEAD}/status"]
    combined["statuses"].append({"context": hubfacts.MIGRATIONS, "state": state, "id": 90})
    read.migrations = full
    facts = build(read, triage=True)
    assert [[status["state"] for status in found] for found in given] == [[counted]]
    assert (facts["checks"], facts["triage"]["checks"]) == (counted, counted)
    # the migrations are the hub's own judgement, so they are never named as a check that still runs
    assert (facts["red_checks"], checks.RUNNING in facts) == (counted == "failure", False)


def beside(run: dict[str, Any], state: str, at: str, *, login: str = LOGIN) -> Reported:
    """A finished head with the check run and a status of its name; GitHub's word is `unstable`, as beside a check run
    that did not pass."""
    read = Reported([reported("success"), run], [])
    path = f"/repos/{JUDGED}/commits/{HEAD}"
    read.answers[f"{path}/statuses"] = [posted_at(state, at, login=login, context=run["name"], ident=91)]
    read.answers[f"{path}/status"]["statuses"].append({"context": run["name"], "state": state, "id": 91})
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = "unstable"
    return read


@pytest.mark.parametrize(
    ("run", "state", "at", "login", "counted"),
    [
        (check_run("cancelled"), "success", LONG_AFTER, LOGIN, "success"),
        (check_run(None), "success", LONG_AFTER, LOGIN, "success"),
        (check_run("failure"), "success", LONG_AFTER, LOGIN, "success"),
        (check_run("cancelled"), "failure", LONG_AFTER, LOGIN, "failure"),
        (check_run("cancelled"), "pending", LONG_AFTER, LOGIN, "failure"),
        (check_run("cancelled"), "success", LONG_AFTER, "someone-else", "failure"),
        (check_run("cancelled", at=LONG_AFTER), "success", AT, LOGIN, "failure"),
        (check_run("failure"), "success", SOON, LOGIN, "failure"),
        (check_run("cancelled", app=OTHER_APP), "success", LONG_AFTER, LOGIN, "failure"),
    ],
    ids=[
        "cancelled", "unfinished", "failed", "a failed status", "no result yet", "another account's status",
        "an older status", "within a minute", "a run of another App",
    ],
)  # fmt: skip
def test_after_a_change_to_statuses_the_newer_result_of_the_app_decides_the_merge(
    rules: JudgedRules, *, run: dict[str, Any], state: str, at: str, login: str, counted: str
) -> None:
    """A check run the change left behind held the head beside the green status for good. The final facts name the
    newer verified result, for the merge state GitHub calls `unstable` as well, and nothing else lifts a red run."""
    facts = build(beside(run, state, at, login=login), triage=True)
    assert (facts["checks"], facts["triage"]["checks"], facts["red_checks"]) == (counted, counted, counted != "success")


@pytest.mark.parametrize("word", ["clean", "unstable"])
def test_a_check_the_definition_no_longer_names_holds_no_head(rules: JudgedRules, word: str) -> None:
    """The controller ends its newest check run `neutral`. One of another App with that end stays a check."""
    read = Reported([reported("success"), check_run("neutral")], [])
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = word
    facts = build(read)
    assert (facts["checks"], facts["red_checks"], read.asked_checks) == ("success", False, [])
    foreign = build(Reported([reported("success"), check_run("neutral", app=OTHER_APP)], []))
    assert foreign["checks"] == "failure"
    # nor does it replace the aggregate, which has to pass under the current definition
    assert build(Reported([check_run("neutral")], []))["checks"] == "pending"


def test_only_an_unfinished_run_beside_a_green_status_costs_the_two_lists(given: Given) -> None:
    for runs in ([], [migration_run("success")], [migration_run(None)]):
        read = Reported([reported("success"), *runs], [])
        build(read)
        assert read.asked_migrations == 0


@pytest.mark.parametrize(
    ("runs", "statuses", "own"),
    [
        ([migration_run("success")], [], True),
        ([migration_run("failure")], [("success", LOGIN)], False),
        ([migration_run("failure"), migration_run("success", ident=601)], [], True),
        ([migration_run("success", app=OTHER_APP)], [], False),
        ([], [("success", LOGIN)], True),
        ([], [("failure", LOGIN)], False),
        ([], [("success", "someone-else")], False),
        ([], [("success", "someone-else"), ("failure", LOGIN)], False),
        ([], [("success", None)], False),
        ([], None, False),
    ],
    ids=[
        "the App's run", "its failed run beside a green status", "its newer run", "a run of another App",
        "its status", "its failed status", "another account's status", "another account's above its failed one",
        "a status of nobody", "a list that does not read",
    ],
)  # fmt: skip
def test_only_the_app_itself_proves_a_green_check_of_the_migrations(
    rules: JudgedRules, *, runs: list[dict[str, Any]], statuses: list[tuple[str, str | None]] | None, own: bool
) -> None:
    """Where the hub cannot judge a migration the word of the check decides, and anybody who may write to the
    repository can post one of that name (`rules.migrations`, `proven`)."""
    read = Reported(runs, [])
    path = f"/repos/{JUDGED}/commits/{HEAD}/statuses"
    read.answers[path] = [
        posted_at(state, AT, login=login, context=hubfacts.MIGRATIONS, ident=90 - number)
        for number, (state, login) in enumerate(statuses or [])
    ]
    if statuses is None:
        read.answers[path] = GitHubAppError("unavailable", 502)

    async def proven() -> bool:
        listed = await hubfacts.check_lists(read, JUDGED, HEAD)
        assert listed is not None
        return await hubfacts._own_success(read, JUDGED, HEAD, hubfacts.MIGRATIONS, listed[0])

    assert asyncio.run(proven()) is own


# -- the definition at the tip of the base branch (finding 2 of Review 2 of #3884, #4579) ----------------------------


A_DEFINITION, B_DEFINITION = json.dumps({"checks": [{"name": "format"}]}), json.dumps({"checks": [{"name": "lint"}]})
REF = "/git/ref/heads/"
"""The part of GitHub's path that names a branch's ref (`hubfacts._tip`)."""


class AtSha(Answers):
    """The world whose `.agent/ci.json` differs by the ref it is read at (`by_ref`) and whose last read of the pull
    request (`fresh`) shows `change`; it records the refs the definition was read at and how the last read was asked.
    The base branch is at `tips` one read after the other, the last one for good; by default at `TIP` first and then
    where `change` moved GitHub's recorded base, if it did. `tip_reads` counts them. Each build reads the file at the
    tip twice, for its digest and for the names of the heavy checks (`hubfacts._heavy`), so `refs` names it twice."""

    def __init__(
        self,
        read: Answers,
        by_ref: dict[str, str],
        change: dict[str, Any] | None = None,
        tips: tuple[object, ...] | None = None,
    ) -> None:
        super().__init__(answers=read.answers, files=read.files, pulls=read.pulls)
        self.by_ref, self.change = by_ref, change or {}
        self.tips = [TIP, self.change.get("base", {"sha": TIP}).get("sha")] if tips is None else list(tips)
        self.refs: list[str] = []
        self.whole: list[bool] = []
        self.tip_reads = 0

    async def file(self, repo: str, path: str, ref: str) -> Any:
        if path != gate.PATH:
            return await super().file(repo, path, ref)
        self.refs.append(ref)
        return self.by_ref.get(ref)

    async def fresh(self, path: str, params: Any = None, *, whole: bool = False) -> Any:
        if REF in path:
            self.tip_reads += 1
            now = self.tips.pop(0) if len(self.tips) > 1 else self.tips[0]
            if isinstance(now, Exception):
                raise now
            return tip_at(now)
        self.whole.append(whole)
        return {**(await self.get(path)), **self.change}


class Again(AtSha):
    """The same world with the read that asks GitHub anew and keeps the answer (`hubfacts.AppRead.again`)."""

    async def again(self, path: str) -> Any:
        return await self.get(path)


def stamped_by(
    definition: str,
    by_ref: dict[str, str],
    change: dict[str, Any] | None = None,
    tips: tuple[object, ...] | None = None,
) -> AtSha:
    """A finished head whose controller stamped its aggregate with the digest of `definition`."""
    digest = gate.version_of(definition.encode("utf-8"))
    return AtSha(listing(finished(), [posted("success", digest=digest)]), by_ref, change, tips)


def base_at(sha: str | None) -> dict[str, Any]:
    return {"base": {"ref": "develop", "repo": {"default_branch": "develop"}, **({} if sha is None else {"sha": sha})}}


def test_the_definition_is_read_at_the_sha_of_the_base_s_tip(rules: JudgedRules) -> None:
    """A read of the base's files by its name may be an answer another build of the pass read before a push (`MEMO_S`):
    the build reads the definition at the SHA of the tip it asked itself, so the aggregate stamped with that definition
    counts, whatever the branch's name answered. The tip is read once at first and once at the last read."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, "develop": B_DEFINITION})
    assert build(read)["checks"] == "success"
    assert (read.refs, read.whole, read.tip_reads) == ([TIP, TIP], [True], 2)


def test_a_definition_changed_on_the_base_counts_though_github_names_the_old_base(rules: JudgedRules) -> None:
    """The defect of #4579: GitHub leaves `base.sha` of an open pull request at the commit the base had at its last
    change. After a push that changed `.agent/ci.json` the controller stamps the aggregate with the definition at the
    tip, so the hub judges by that one too. Before, it read the definition at `base.sha`, held the head as
    `aggregate_earlier` and never merged it."""
    read = stamped_by(B_DEFINITION, {TIP: A_DEFINITION, MOVED: B_DEFINITION}, tips=(MOVED,))
    facts, faults = built_with_faults(read)
    assert (facts["checks"], facts["light_missing"], held(facts), faults) == ("success", False, [], [])
    assert read.refs == [MOVED, MOVED]


ALL_LIGHT = WITH_HEAVY.replace('"heavy"', '"light"')
"""`WITH_HEAVY` once its check `coverage` is a light one."""


def kind_changed(before: str, after: str, state: str = "failure") -> AtSha:
    """A head with a status `agent/coverage` in `state` whose base moved from the definition `before`, at which GitHub
    still records it, to `after`, under which the controller stamped its green aggregate."""
    read = left_behind(state)
    digest = gate.version_of(after.encode("utf-8"))
    listing(read, [posted("success", digest=digest)])
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["mergeable_state"] = "unstable"
    return AtSha(read, {TIP: before, MOVED: after}, tips=(MOVED,))


@pytest.mark.parametrize("state", ["failure", "pending"])
def test_a_check_made_light_after_the_recorded_base_counts(rules: JudgedRules, state: str) -> None:
    """Review 2 of #4599: the controller runs the check by the definition at the tip, so its red or open status holds
    the head, and the facts name it heavy no more, so the hub takes its start. Red before: the names were read at
    GitHub's `base.sha`, the status was left out and the start refused."""
    facts = build(kind_changed(WITH_HEAVY, ALL_LIGHT, state))
    assert (facts["checks"], facts["mergeable"]) == (state, False)
    assert leftovers.KEY not in facts


def test_a_check_made_heavy_after_the_recorded_base_no_longer_counts(rules: JudgedRules) -> None:
    """The other side: the check never runs again, so what it left holds nothing, and the hub refuses its start by the
    names in the facts."""
    facts = build(kind_changed(ALL_LIGHT, WITH_HEAVY))
    assert (facts["checks"], facts["red_checks"], facts["mergeable"]) == ("success", False, True)
    assert facts[leftovers.KEY] == ["agent/coverage"]


@pytest.mark.parametrize(
    ("before", "after", "merges"),
    [(WITH_HEAVY, ALL_LIGHT, False), (ALL_LIGHT, WITH_HEAVY, True)],
    ids=["made light", "made heavy"],
)
def test_a_ready_takes_the_heavy_checks_at_the_proven_tip(before: str, after: str, merges: bool) -> None:
    """The facts of a draft carried over its Ready judge GitHub's word `unstable` by the tip the build stood on."""
    given = kind_changed(before, after)
    read = Again(given, given.by_ref)
    answer = read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]
    tips = (("develop", MOVED),)
    drafted = readied.Drafted("", readied.digest(answer), "develop", tips, frozenset(), None, built_at=NOW)
    job = cast(hubfacts._Job, SimpleNamespace(pull=SimpleNamespace(full_name=JUDGED, number=NUMBER)))
    found = asyncio.run(hubfacts._ready_answer(cast(hubfacts.AppRead, read), job, drafted))
    assert found == (merges, MERGE)
    assert read.refs == [MOVED]


def test_an_aggregate_of_the_old_definition_does_not_count_though_github_names_the_old_base(
    rules: JudgedRules,
) -> None:
    """The other side of #4579: a green result of the definition before the push to the base, at which GitHub's
    `base.sha` still stands, passes no head; the controller judges it anew. Before, it counted and could merge."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: B_DEFINITION}, tips=(MOVED,))
    facts = build(read)
    assert (facts["checks"], facts["light_missing"]) == ("pending", True)
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_EARLIER]]


def test_a_definition_that_changes_during_the_build_moves_it_though_github_names_the_old_base(
    rules: JudgedRules,
) -> None:
    """The last read asks for the tip again: `base.sha` of the last answer is the first one's, the branch moved to
    another definition, so the build is not kept."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: B_DEFINITION}, tips=(TIP, MOVED))
    with pytest.raises(hubfacts.Moved):
        build(read)
    assert read.refs == [TIP, TIP, MOVED]


@pytest.mark.parametrize(
    ("tips", "refs"),
    [((MOVED,), [MOVED, MOVED]), ((TIP, MOVED), [TIP, TIP, MOVED])],
    ids=["before the build", "during the build"],
)
def test_a_base_that_moved_without_a_change_of_the_definition_changes_nothing(
    rules: JudgedRules, tips: tuple[object, ...], refs: list[str]
) -> None:
    """Most pushes to the base leave `.agent/ci.json` alone: the aggregate counts on and the build stands, at the price
    of one read of the file per new tip."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: A_DEFINITION}, tips=tips)
    assert build(read)["checks"] == "success"
    assert read.refs == refs


def test_a_base_without_the_file_counts_the_digest_of_none(rules: JudgedRules) -> None:
    """A repository without `.agent/ci.json` has the digest of no file, at every tip (`gate.version_of(None)`)."""
    read = AtSha(finished(), {}, tips=(TIP, MOVED))
    assert build(read)["checks"] == "success"
    assert read.refs == [TIP, TIP, MOVED]


@pytest.mark.parametrize(
    "tip",
    [GitHubAppError("unavailable", 502), GitHubAppError("not_found", 404), None, "D" * 40, 7],
    ids=["a failure", "no such branch", "no SHA", "a SHA out of form", "no text"],
)
def test_a_tip_that_does_not_read_holds_the_head_as_unread(rules: JudgedRules, tip: object) -> None:
    """Without the tip nothing says under which definition the aggregate must stand: the head is held, and the build is
    built again soon (`UNREAD`). GitHub's `base.sha` never stands in for the tip, neither for the digest nor for the
    names of the heavy checks (`hubfacts._heavy`), so no definition is read."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION}, tips=(tip,))
    facts, faults = built_with_faults(read)
    assert (facts["checks"], held(facts)) == ("pending", [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]])
    assert (faults, read.refs, read.tip_reads) == ([hubfacts.UNREAD], [], 1)


def test_a_tip_that_no_longer_reads_at_the_last_read_moves_the_build(rules: JudgedRules) -> None:
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION}, tips=(TIP, GitHubAppError("unavailable", 502)))
    with pytest.raises(hubfacts.Moved):
        build(read)


def test_a_rate_limit_at_the_read_of_the_tip_ends_the_build(rules: JudgedRules) -> None:
    """A limit of GitHub holds the reader, as at every other read (`rules.read.HOLDING`); it is no unread tip."""
    with pytest.raises(GitHubAppError):
        build(stamped_by(A_DEFINITION, {TIP: A_DEFINITION}, tips=(GitHubAppError("rate_limited", 403),)))


def test_the_tip_of_a_branch_with_a_special_name_is_asked_by_its_quoted_path() -> None:
    """A branch name may hold a sign that ends a URL's path; its slashes stay, as GitHub names the ref."""
    read = Answers(answers={f"/repos/{JUDGED}/git/ref/heads/release/a%23b": tip_at(TIP)})
    assert asyncio.run(hubfacts._tip(read, JUDGED, "release/a#b")) == TIP


COMPARED = f"/repos/{JUDGED}/compare/{MOVED}...{HEAD}"
"""The comparison of the moved base with the head (`hubfacts._files_moved`)."""


def compared(read: AtSha, names: list[str] | None = None, status: str = "modified") -> AtSha:
    """GitHub's comparison of the moved base with the head names the files `names` (default: those of the build)."""
    found = [item["filename"] for item in read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"]]
    read.answers[COMPARED] = {"files": [{"filename": name, "status": status} for name in names or found]}
    return read


def test_a_base_that_moved_with_the_same_definition_keeps_the_build(rules: JudgedRules) -> None:
    """`develop` moves often: a build whose base moved during it to a commit with the same definition and the same
    files stands, so a busy base starves no build; it costs one read of the definition at the new SHA and the
    comparison of that SHA with the head, both kept for good."""
    read = compared(stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: A_DEFINITION}, base_at(MOVED)))
    assert build(read)["checks"] == "success"
    assert read.refs == [TIP, TIP, MOVED]


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ({"files": [{"filename": MIGRATION, "status": "modified"}]}, None),
        ({"files": [{"filename": "src/example/example.service.ts", "status": "added"}]}, None),
        ({"files": [{"filename": "src/a.ts"}, {"filename": "src/b.ts"}]}, None),
        ({"files": "cut"}, None),
        (GitHubAppError("unavailable", 502), None),
        ({"files": [{"filename": "src/example/example.service.ts", "status": "modified"}]}, 400),
    ],
    ids=["a migration in place of a file", "another state", "another number", "out of form", "unread", "too many"],
)
def test_a_base_that_moved_to_other_files_moves_the_build(
    rules: JudgedRules, answer: object, status: int | None
) -> None:
    """Merge blocker of Review 2 of #3884: a base that moved during the build can bring another merge base, with an
    ordinary file swapped for a migration while the number of files, the figures and the definition stay the same.
    The notice was judged on the old list, so the build is not kept unless the comparison of the new base with the head
    proves the same files; one that does not read or cannot name them all moves it as well."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: A_DEFINITION}, base_at(MOVED))
    read.answers[COMPARED] = answer
    if status is not None:
        read.change["changed_files"] = status
        read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["changed_files"] = status
        files = [{"filename": f"src/f{index}.ts", "status": "modified"} for index in range(status)]
        read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = files
    with pytest.raises(hubfacts.Moved):
        build(read)


def test_a_base_the_notice_does_not_concern_reads_no_comparison(rules: JudgedRules) -> None:
    """The comparison is asked only of a build whose base the notice's rule selects: a rule of another base, or no rule,
    costs no read beyond the definition (the world has no comparison: a read of it would fail the build)."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: A_DEFINITION}, base_at(MOVED))
    assert build(read, noticing=("next",))["checks"] == "success"


class Compared:
    """GitHub's comparison of a moved base with the head, which names `files`; the paths asked are recorded."""

    def __init__(self, files: list[Any]) -> None:
        self.files = files
        self.asked: list[str] = []

    async def get(self, path: str, params: Any = None) -> Any:
        self.asked.append(path)
        return {"files": self.files}


def files_moved(read: Compared, judged: list[Any], base: object = MOVED, count: int | None = None) -> bool:
    """`hubfacts._files_moved` of a build that judged `judged` on the base `TIP`, whose last read names `base` and
    `count` changed files (default: one per entry of `judged`)."""
    again = {"base": {"sha": base}, "head": {"sha": HEAD}, "changed_files": len(judged) if count is None else count}
    return asyncio.run(hubfacts._files_moved(read, JUDGED, judged, {"base": {"sha": TIP}}, again))


FILE = {"filename": "src/a.ts", "status": "modified"}
RENAMED = {"filename": "src/b.ts", "status": "renamed", "previous_filename": "src/a.ts"}
OLD_NAMES: list[tuple[str, dict[str, Any]]] = [
    ("no old name", {}),
    ("a null old name", {"previous_filename": None}),
    ("an empty old name", {"previous_filename": ""}),
    ("an old name of another kind", {"previous_filename": 7}),
    ("an old name", {"previous_filename": "migration/1700000000000-Old.js"}),
    ("its own name as old name", {"previous_filename": "migration/1700000000001-New.js"}),
]
"""The forms of `previous_filename` an entry can have."""
MOVED_STATES = ("renamed", "copied")
PLACED_STATES = ("added", "removed", "modified", "changed", "unchanged")
"""The states of GitHub's diff entry (REST API, `status`): the first with an old name, the others without."""


def as_github_sends(state: str, label: str) -> bool:
    """GitHub names the old name of a renamed or copied file as a text, and no key of an old name for any other."""
    return label == ("an old name" if state in MOVED_STATES else "no old name")


FORMS: list[tuple[str, Any, bool]] = [
    *(
        (
            f"{state}, {label}",
            {"filename": "migration/1700000000001-New.js", "status": state, **old},
            as_github_sends(state, label),
        )
        for state in (*MOVED_STATES, *PLACED_STATES)
        for label, old in OLD_NAMES
    ),
    *(
        (f"an unknown state, {label}", {"filename": "src/a.ts", "status": "moved", **old}, False)
        for label, old in OLD_NAMES
    ),
    ("no object", "src/a.ts", False),
    ("null", None, False),
    ("a name of another kind", {"filename": 7, "status": "modified"}, False),
    ("an empty name", {"filename": "", "status": "modified"}, False),
    ("no name", {"status": "modified"}, False),
    ("no state", {"filename": "src/a.ts"}, False),
    ("a state of another kind", {"filename": "src/a.ts", "status": 7}, False),
    ("a state that is a list", {"filename": "src/a.ts", "status": ["modified"]}, False),
    ("an empty state", {"filename": "src/a.ts", "status": ""}, False),
]
"""Every form GitHub's list of changed files can give for the three fields the notice reads (`hubfacts.NOTICED_FILE`),
and whether it proves the file (Review 2 of #4245): a state GitHub documents, with the old name exactly where GitHub
names one; everything else is doubtful and held."""


@pytest.mark.parametrize(("entry", "proves"), [form[1:] for form in FORMS], ids=[form[0] for form in FORMS])
def test_every_form_of_a_changed_file_proves_it_only_as_github_sends_it(entry: Any, *, proves: bool) -> None:
    """Review 2 of #4212 and of #4245, one table: an entry proves its file only in a form GitHub sends. One out of form
    is judged as a cut list (`_judged_files`), and the same one on both sides of the comparison of a moved base moves
    the build (`_files_moved`). Before, a renamed migration without its old name proved the files on both sides: the
    missing key read as an old name, and the migration renamed away stayed hidden from the notice."""
    assert hubfacts._formed(entry) is proves
    assert (hubfacts._judged_files([entry]) is not None) is proves
    assert files_moved(Compared([entry]), [entry]) is not proves


LINK_REMOVED = {"filename": "src/link.ts", "status": "removed"}
LINK_ADDED = {"filename": "src/link.ts", "status": "added"}
"""The two entries GitHub lists for a path whose type changed (a regular file to a symbolic link or back)."""


@pytest.mark.parametrize(
    ("files", "proves"),
    [
        ([FILE, FILE], False),
        ([FILE, {**FILE, "status": "removed"}], False),
        ([RENAMED, {**RENAMED, "previous_filename": "src/c.ts"}], False),
        ([LINK_REMOVED, LINK_REMOVED], False),
        ([LINK_ADDED, LINK_ADDED], False),
        ([LINK_REMOVED, LINK_ADDED, LINK_ADDED], False),
        ([LINK_REMOVED, LINK_ADDED, LINK_REMOVED, LINK_ADDED], False),
        ([LINK_REMOVED, {**LINK_ADDED, "status": "modified"}], False),
        ([{**LINK_REMOVED, "status": "modified"}, LINK_ADDED], False),
        ([LINK_ADDED, {**LINK_ADDED, "status": "renamed", "previous_filename": "src/a.ts"}], False),
        ([LINK_REMOVED, {**LINK_ADDED, "status": "renamed", "previous_filename": "src/a.ts"}, LINK_ADDED], False),
        ([LINK_REMOVED, {**LINK_ADDED, "status": "renamed", "previous_filename": "src/a.ts"}], True),
        ([LINK_REMOVED, {**LINK_ADDED, "status": "copied", "previous_filename": "src/a.ts"}], True),
        ([RENAMED, {"filename": "src/a.ts", "status": "added"}], True),
        ([{**FILE, "filename": "src/c.ts"}, RENAMED], True),
        ([LINK_REMOVED, LINK_ADDED], True),
        ([LINK_ADDED, FILE, LINK_REMOVED], True),
    ],
    ids=["the same entry twice", "a path with two states", "a path with two old names", "two removals", "two additions",
         "three entries", "two pairs", "a removal and another state", "another state and an addition",
         "an addition and a rename", "a removal, a rename and an addition", "a removal and a rename",
         "a removal and a copy", "a new file at the old path", "two paths", "a type change",
         "a type change among others"],
)  # fmt: skip
def test_a_list_that_names_a_path_twice_proves_no_file(files: list[Any], *, proves: bool) -> None:
    """GitHub lists each path once (Review 2 of #4245), but twice for a removal and an entry that makes the path anew:
    an addition (a type change, Review 1 of #4264) or a rename or copy onto it (Review 1 of #4277). A list that names a
    path twice in any other way proves nothing and is judged as cut, on both sides of the comparison as well. A new file
    at the old path of a renamed one is two paths, as git names them, and proves its files. The comparison counts each
    path once, which GitHub's `changed_files` may do."""
    count = len({item["filename"] for item in files})
    assert (hubfacts._judged_files(files) is not None) is proves
    assert files_moved(Compared(files), files, count=count) is not proves


def moved(name: str, old: str, state: str = "renamed") -> dict[str, Any]:
    """A renamed (or copied) entry of the path `name` from `old`."""
    return {"filename": name, "status": state, "previous_filename": old}


def placed(name: str, state: str) -> dict[str, Any]:
    """An entry of the path `name` in the state `state`, without an old name."""
    return {"filename": name, "status": state}


SHAPES: list[tuple[str, Any]] = [
    ("moved with a symbolic link left, copied",
     lambda p: [placed(p[0], "removed"), placed(p[0], "added"), moved(p[1], p[0], "copied")]),
    ("moved with a symbolic link left, renamed", lambda p: [placed(p[0], "added"), moved(p[1], p[0])]),
    ("new content at the old path, added", lambda p: [placed(p[0], "modified"), placed(p[1], "added")]),
    ("new content at the old path, copied", lambda p: [placed(p[0], "modified"), moved(p[1], p[0], "copied")]),
    ("split in two by renames", lambda p: [moved(p[1], p[0]), moved(p[2], p[0])]),
    ("split in two by a copy and a rename", lambda p: [moved(p[1], p[0], "copied"), moved(p[2], p[0])]),
    ("two files swapped", lambda p: [moved(p[1], p[0]), moved(p[0], p[1])]),
    ("a chain", lambda p: [moved(p[1], p[0]), moved(p[2], p[1])]),
    ("a rename of case only", lambda p: [moved(p[0].upper(), p[0])]),
    ("a type change with a rename", lambda p: [placed(p[0], "removed"), moved(p[0], p[3])]),
]  # fmt: skip
"""The lists git 2.43 and libgit2 with the detection of renames and copies give for these changes (Review 1 of #4277),
of the paths `p[0]` to `p[3]`: all in form."""
PLAIN = ("src/a.ts", "src/b.ts", "src/c.ts", "src/d.ts")
MIGRATIONS = tuple(f"migration/170000000000{index}-{name}.js" for index, name in enumerate("abcd"))


@pytest.mark.parametrize("shape", [shape for _, shape in SHAPES], ids=[name for name, _ in SHAPES])
def test_the_lists_git_gives_for_moved_files_are_in_form_and_a_migration_in_them_needs_the_notice(shape: Any) -> None:
    """Review 1 of #4277: the entries of a list are not judged against each other. Every shape git lists for moved
    files proves its files, keeps a build whose moved base names the same entries, and a migration in it still needs
    the notice, since the notice reads every name."""
    for names, migration in ((PLAIN, False), (MIGRATIONS, True)):
        files = shape(names)
        count = len({item["filename"] for item in files})
        assert hubfacts._judged_files(files) == files
        assert files_moved(Compared(files), files, count=count) is False
        assert database_notice.evaluate("Summary", files)[0] is migration


def test_a_removal_with_a_rename_onto_its_path_counts_as_one_or_two_files() -> None:
    """Review 1 of #4277: how GitHub counts a removal and a rename or copy onto the same path is not observed. The read
    of the list counts it as two, so neither answer makes the complete list look cut; the comparison of a moved base
    accepts one or two, and a count beyond both moves the build."""
    pair = [LINK_REMOVED, moved("src/link.ts", "src/a.ts")]
    read = Answers(answers={f"/repos/{JUDGED}/pulls/{NUMBER}/files": pair})
    for changed in (1, 2):
        assert asyncio.run(hubfacts.changed_files(read, JUDGED, NUMBER, changed)) == pair
        assert files_moved(Compared(pair), pair, count=changed) is False
    assert asyncio.run(hubfacts.changed_files(read, JUDGED, NUMBER, 3)) is None
    assert files_moved(Compared(pair), pair, count=3) is True
    assert files_moved(Compared(pair), pair, count=0) is True


def page(entries: int, tail: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A comparison of `entries` entries, plain modified files followed by `tail`."""
    return [placed(f"src/f{index}.ts", "modified") for index in range(entries - len(tail))] + tail


REMADE_PAIR = [LINK_REMOVED, moved("src/link.ts", "src/a.ts")]
"""A removal and a rename onto one path, which GitHub may count as one file (`_remade_count`)."""


@pytest.mark.parametrize(
    ("entries", "tail", "proves"),
    [
        (hubfacts.COMPARE_FILES, REMADE_PAIR, False),
        (hubfacts.COMPARE_FILES, [], False),
        (hubfacts.COMPARE_FILES, [LINK_REMOVED], False),
        (hubfacts.COMPARE_FILES - 1, REMADE_PAIR, True),
        (hubfacts.COMPARE_FILES - 1, [], True),
    ],
    ids=[
        "a full page with a removal and a rename onto one path",
        "a full page without",
        "a full page cut between the two entries of a pair",
        "one entry less, with",
        "one entry less, without",
    ],
)
def test_a_full_comparison_page_proves_no_completeness(
    entries: int, tail: list[dict[str, Any]], *, proves: bool
) -> None:
    """Review 1 of #4289: GitHub's comparison names at most `COMPARE_FILES` entries, so a page of that many may be cut,
    even between the removal of a path at its last entry and the entry that makes the path anew, and still agree with
    GitHub's count. Such a page never stands in for the paginated list of the pull request, whatever it holds, and it
    moves a build whose base moved; a page of fewer entries stays as it was."""
    files = page(entries, tail)
    figures = {"changed_files": entries, "additions": 0, "deletions": 0}
    assert (hubfacts._file_facts(files, figures) is not None) is proves
    assert files_moved(Compared(files), files, count=entries) is not proves
    if not proves:  # asked, as GitHub may count a pair once, a full page still moves the build
        assert files_moved(Compared(files), files, count=entries - 1) is True


def test_a_count_of_a_full_page_asks_no_comparison() -> None:
    """Review 1 of #4289: a moved base with `COMPARE_FILES` changed files or more moves the build without a request,
    as the comparison's page could not be used; one with fewer asks it once; a base that did not move asks nothing and
    keeps the build, so a pull request of that many files never rebuilds again and again."""
    files = page(hubfacts.COMPARE_FILES, [])
    for count in (hubfacts.COMPARE_FILES, hubfacts.COMPARE_FILES + 1):
        read = Compared(files)
        assert files_moved(read, files, count=count) is True
        assert read.asked == []
    read = Compared(files[:-1])
    assert files_moved(read, files[:-1], count=hubfacts.COMPARE_FILES - 1) is False
    assert len(read.asked) == 1
    read = Compared(files)
    assert files_moved(read, files, base=TIP, count=hubfacts.COMPARE_FILES) is False
    assert read.asked == []


def test_github_counts_the_two_entries_of_a_type_change_as_one_file() -> None:
    """Review 1 of #4264: `changed_files` counts a type change once, so the list is no longer than GitHub's count for
    it, and never one with a missing file. A comparison of a moved base whose type change is one file keeps the build;
    one that names a file more or less than GitHub counts moves it."""
    pair = [LINK_REMOVED, LINK_ADDED]
    assert hubfacts._file_count([*pair, FILE]) == 2
    assert hubfacts._file_count([LINK_REMOVED, LINK_REMOVED]) == 2  # no type change: each entry counts
    figures = {"changed_files": 1, "additions": 0, "deletions": 0}
    assert hubfacts._file_facts(pair, figures) is not None
    assert hubfacts._file_facts(pair, {**figures, "changed_files": 2}) is None
    assert files_moved(Compared(pair), pair, count=1) is False
    assert files_moved(Compared(pair), pair, count=2) is True  # GitHub counts a file the comparison does not name
    assert files_moved(Compared([*pair, FILE]), pair, count=1) is True  # a file more than the judged ones


@pytest.mark.parametrize(
    ("listed", "changed"),
    [([LINK_REMOVED, LINK_ADDED], 1), ([LINK_REMOVED, LINK_ADDED, FILE], 2)],
    ids=["a type change", "a type change and a file"],
)
def test_a_list_with_a_type_change_reads_as_long_as_github_counts_it(listed: list[Any], changed: int) -> None:
    """The list of `GET /pulls/{n}/files` is no shorter than `changed_files` with a type change as one file, and one
    file fewer than GitHub counts is a cut list, never hidden by the second entry of a type change."""
    read = Answers(answers={f"/repos/{JUDGED}/pulls/{NUMBER}/files": listed})
    assert asyncio.run(hubfacts.changed_files(read, JUDGED, NUMBER, changed)) == listed
    assert asyncio.run(hubfacts.changed_files(read, JUDGED, NUMBER, changed + 1)) is None


def test_an_entry_out_of_form_on_one_side_moves_the_build_where_it_reads_as_the_same() -> None:
    """A null old name reads as no old name in the comparison of names and states: before, it proved the file."""
    assert files_moved(Compared([{**FILE, "previous_filename": None}]), [FILE]) is True
    assert files_moved(Compared([FILE]), [{**FILE, "previous_filename": None}]) is True


def test_a_change_of_the_old_name_alone_moves_the_build() -> None:
    """The same name and state with another old name is another file for the notice: a migration may be the old one."""
    assert files_moved(Compared([{**RENAMED, "previous_filename": MIGRATION}]), [RENAMED]) is True
    assert files_moved(Compared([RENAMED]), [RENAMED]) is False  # the same files keep the build


@pytest.mark.parametrize(
    "base", ["D" * 40, "d" * 39, "g" * 40, 7, None], ids=["upper case", "short", "no hex", "no text", "null"]
)
def test_a_moved_base_whose_sha_is_out_of_form_moves_the_build_without_a_read(base: object) -> None:
    read = Compared([FILE])
    assert files_moved(read, [FILE], base) is True
    assert read.asked == []


@pytest.mark.parametrize(
    "files",
    [
        [{"filename": "src/example/example.service.ts"}],
        [{"filename": "src/example/example.service.ts", "status": "renamed"}],
        [{"filename": "src/example/example.service.ts", "status": "modified"}] * 2,
    ],
    ids=["no state", "a renamed file without its old name", "a path named twice"],
)
def test_a_list_out_of_form_is_judged_as_cut_and_ends_the_build(rules: JudgedRules, files: list[Any]) -> None:
    """Review 2 of #4212 and of #4245: a build whose own list is out of form judges the notice on the worst case of a
    cut list, as for a list that does not read, and compares nothing at its last read (the world has no comparison: a
    read of it would fail the build), so a moved base cannot move it again and again for the same answer."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: A_DEFINITION}, base_at(MOVED))
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = files
    facts = build(read)
    assert held(facts) == [[NOTICE.name, database_notice.MISSING]]
    assert facts["checks"] == "failure"


@pytest.mark.parametrize("moved", [MOVED, None], ids=["another definition", "no SHA"])
def test_a_base_that_moved_to_another_definition_moves_the_build(rules: JudgedRules, moved: str | None) -> None:
    """The aggregate was judged under the definition of the old base: the build is not kept, and the next one judges
    the new definition (the controller ends the head's checks under it, `new_definition`)."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: B_DEFINITION}, base_at(moved))
    with pytest.raises(hubfacts.Moved):
        build(read)


def test_an_answer_that_names_no_base_sha_changes_nothing_of_the_definition(rules: JudgedRules) -> None:
    """The definition no longer rests on GitHub's `base.sha`: where an answer names none, the tip decides alone."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION})
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"].update(base_at(None))
    assert build(read)["checks"] == "success"
    assert read.refs == [TIP, TIP]


@pytest.mark.parametrize("figure", hubfacts.JUDGED_FIGURES)
def test_other_figures_of_the_files_at_the_last_read_move_a_judged_build(rules: JudgedRules, figure: str) -> None:
    with pytest.raises(hubfacts.Moved):
        build(stamped_by(A_DEFINITION, {TIP: A_DEFINITION}, {figure: 5}))


def test_another_repository_is_asked_its_last_read_as_before(rules: JudgedRules) -> None:
    """No tip and no definition is read, the deliveries may stand for the last read, and other figures change
    nothing."""
    read = AtSha(finished(OTHER), {}, {"additions": 5, **base_at(MOVED)})
    assert held(build(read, OTHER, noticing=())) == []  # built, not moved
    assert (read.refs, read.whole, read.tip_reads) == ([], [False], 0)


# -- the controller's newest status on an early page (finding 4 of Review 2 of #3884) --------------------------------


class Paged(Answers):
    """The world whose list of the head's statuses (`listed`, newest first) GitHub gives page by page, `per_page` items
    each; the pages asked are recorded. A read of the whole list, as before, fails beyond the pages it may read, as
    `AppRead.items` does."""

    def __init__(self, read: Answers, listed: list[dict[str, Any]]) -> None:
        super().__init__(answers=read.answers, files=read.files, pulls=read.pulls)
        self.listed = listed
        self.pages: list[int] = []

    async def get(self, path: str, params: Any = None) -> Any:
        if not path.endswith(f"/commits/{HEAD}/statuses"):
            return await super().get(path, params)
        number, size = int(params["page"]), int(params["per_page"])
        self.pages.append(number)
        return self.listed[(number - 1) * size : number * size]

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> Any:
        if path.endswith(f"/commits/{HEAD}/statuses") and len(self.listed) > max_pages * hubfacts.PAGE:
            raise GitHubAppError("invalid_answer")
        return await super().items(path, key=key, params=params, max_pages=max_pages)


def others(count: int, top: int) -> list[dict[str, Any]]:
    """`count` statuses of another context and account, newest first, the newest with the ID `top`."""
    return [posted("success", login="someone-else", context="lint", ident=top - index) for index in range(count)]


def paged(listed: list[dict[str, Any]]) -> Paged:
    return Paged(listing(finished(), listed), listed)


@pytest.mark.parametrize(("before", "pages"), [(3, [1]), (250, [1, 2, 3])], ids=["page one", "page three"])
def test_more_statuses_than_the_pages_hold_do_not_hide_the_controllers_newest_one(
    rules: JudgedRules, before: int, pages: list[int]
) -> None:
    """A head with 1,050 statuses: the controller's newest aggregate counts where it stands, and only the pages up to
    it are read. Before, the whole list was read and more than `CHECK_PAGES` pages held the head for ever."""
    listed = [*others(before, 5000), posted("success", ident=4000), *others(1050 - before - 1, 3999)]
    read = paged(listed)
    assert build(read)["checks"] == "success"
    assert read.pages == pages


def test_no_own_status_within_the_pages_read_holds_the_head(rules: JudgedRules) -> None:
    read = paged([*others(1000, 5000), posted("success", ident=3000)])
    facts = build(read)
    assert (facts["checks"], held(facts)) == ("pending", [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]])
    assert read.pages == list(range(1, hubfacts.CHECK_PAGES + 1))


def test_a_list_that_ends_without_the_aggregate_names_it_not_started(rules: JudgedRules) -> None:
    read = paged(others(150, 5000))
    facts = build(read)
    assert (facts["checks"], facts["light_missing"], held(facts)) == ("pending", True, [])
    assert [name for name, _ in facts[check_details.KEY]["not_started"]] == [platform_light.STATUS]
    assert read.pages == [1, 2]


@pytest.mark.parametrize(
    "listed",
    [
        [*others(1, 70), posted("success", ident=80)],
        [*others(100, 5000), *others(1, 4901), posted("success", ident=4000)],
        [*others(2, 5000), {**posted("success"), "id": None}],
    ],
    ids=["oldest first", "a status that arrived between two pages", "no ID"],
)
def test_a_list_whose_order_is_not_newest_first_holds_the_head(
    rules: JudgedRules, listed: list[dict[str, Any]]
) -> None:
    """The first status of the controller is its newest only in GitHub's order, newest first, with IDs that fall: where
    they do not, also across pages, nothing of the order is proven and nothing counts; the build notes `UNREAD`, so it
    is not remembered and is built again soon."""
    facts, faults = built_with_faults(paged(listed))
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]
    assert faults == [hubfacts.UNREAD]


NO_CREATOR = object()
"""The entry names no `creator` at all (`unidentified`)."""


def unidentified(state: str, ident: int, creator: object = NO_CREATOR) -> dict[str, Any]:
    """An entry of the aggregate's context whose creator does not read: `creator` stands in its place."""
    item = posted(state, ident=ident)
    del item["creator"]
    return item if creator is NO_CREATOR else {**item, "creator": creator}


@pytest.mark.parametrize(
    "creator",
    [
        NO_CREATOR,
        None,
        {},
        {"login": None},
        {"login": ""},
        {"login": 7},
        {"login": "   "},
        {"login": "\t\n"},
        {"login": " someone"},
        {"login": "some one"},
        {"login": "some_one"},
        {"login": "jos\u00e9"},
        {"login": "a" * 40},
        {"login": "someone[bot] "},
    ],
    ids=[
        "no creator",
        "null",
        "empty",
        "no login",
        "empty login",
        "no text",
        "only spaces",
        "only whitespace",
        "a leading space",
        "a space inside",
        "another sign",
        "another letter",
        "too long",
        "a trailing space",
    ],
)
def test_a_newer_entry_of_an_unidentified_creator_leaves_the_aggregate_unread(
    rules: JudgedRules, creator: object
) -> None:
    """Merge blocker of Review 2 of #3884: a newer `agent/ci` failure whose creator does not read may be the
    controller's own; it is unproven, so the head is held as unread and the build notes `UNREAD`. Before, the entry was
    passed over and the controller's older success counted. A login no GitHub account can have (`reviews.LOGIN_RE`)
    reads as no account either (Review 2 of #4212): before, a login of only whitespace passed as another account's."""
    listed = [unidentified("failure", 80, creator), posted("success", ident=70)]
    facts, faults = built_with_faults(listing(finished(), listed), triage=True)
    assert (facts["checks"], facts["light_missing"], facts["triage"]["checks"]) == ("pending", True, "pending")
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]
    assert faults == [hubfacts.UNREAD]


def test_an_unidentified_entry_below_the_controllers_newest_one_changes_nothing(rules: JudgedRules) -> None:
    """Only an entry above the controller's newest status is unproven; one below it is older and decides nothing, and
    an entry readably of another account is passed over as before."""
    foreign = posted("success", login="someone-else", ident=90)
    bot = posted("success", login="other-app[bot]", ident=85)  # a bot's login is a login as well
    listed = [foreign, bot, posted("success", ident=80), unidentified("failure", 70)]
    facts, faults = built_with_faults(listing(finished(), listed))
    assert (facts["checks"], held(facts), faults) == ("success", [], [])


def test_a_page_out_of_form_holds_the_head(rules: JudgedRules) -> None:
    read = finished()
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = {"statuses": []}
    assert held(build(read)) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]


@STATES
def test_a_migration_without_the_line_is_a_failed_check(rules: JudgedRules, lifecycle: dict[str, Any]) -> None:
    """A migration without the line holds the head in both states of the trusted file."""
    rules.config = {"lifecycle": dict(lifecycle)}
    facts = build(finished(files=[MIGRATION]), triage=True)
    assert checks_of(facts) == ("failure", False, True, False)
    assert held(facts) == [[NOTICE.name, database_notice.MISSING]]
    assert facts[check_details.KEY][ignores.LIGHT_KEY] == {"red": False, "checks": "success"}  # the light checks alone
    assert facts["triage"] == {**facts["triage"], "checks": "failure", "red": True}
    assert database_notice.MISSING in FOUND


@pytest.mark.parametrize(
    ("body", "files", "changed", "base", "state"),
    [
        (f"Summary\n\n{database_notice.MARKER}", [MIGRATION], None, "develop", "success"),
        ("Summary", ["src/a.ts"], 5, "develop", "failure"),
        (f"Summary\n{database_notice.MARKER}", ["src/a.ts"], 5, "develop", "success"),
        ("Summary", ["src/a.ts", "src/b.ts"], None, "develop", "success"),
        ("Summary", [MIGRATION], None, "staging", "success"),
    ],
    ids=["migration with the line", "cut list", "cut list with the line", "no migration", "base staging"],
)
@STATES
def test_the_judgement_follows_the_text_and_the_files(
    rules: JudgedRules,
    *,
    body: str,
    files: list[str],
    changed: int | None,
    base: str,
    state: str,
    lifecycle: dict[str, Any],
) -> None:
    read = finished(body=body, files=files)
    found = read.pulls[0]
    if changed is not None:
        found["changed_files"] = changed  # GitHub listed fewer files than the pull request changes
    found["base"] = {**found["base"], "ref": base}  # its tip names the definition (`hubfacts._tip`)
    rules.config = {"lifecycle": dict(lifecycle), "auto_merge": {"bases": ["develop", "staging"]}}
    facts = build(read)
    assert facts["checks"] == state
    assert check_details.held(facts[check_details.KEY], database_notice.MISSING) is (state == "failure")


def test_a_base_the_rule_does_not_select_passes_the_check(rules: JudgedRules) -> None:
    """The bases are the merge rule's (finding 3 of Review 2): a rule of `next` alone leaves `develop` unjudged, as the
    workflow passes a base it does not judge, and that passed judgement stands in for the missing run."""
    facts = build(finished(files=[MIGRATION]), noticing=("next",))
    assert facts["checks"] == "success"
    assert held(facts) == []


def test_a_rename_out_of_migration_needs_the_line(rules: JudgedRules) -> None:
    read = finished()
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = [
        {"filename": "scripts/old.js", "previous_filename": "migration/1-add.js", "status": "renamed"}
    ]
    assert build(read)["checks"] == "failure"


def type_changed(name: str) -> list[dict[str, Any]]:
    """The entries GitHub lists for the path `name` whose type changed: its removal and its addition."""
    return [{"filename": name, "status": "removed"}, {"filename": name, "status": "added"}]


@pytest.mark.parametrize(
    ("name", "body", "state"),
    [
        ("src/example/link.ts", "Summary", "success"),
        (MIGRATION, "Summary", "failure"),
        (MIGRATION, f"Summary\n\n{database_notice.MARKER}", "success"),
    ],
    ids=["no migration", "a migration without the line", "a migration with the line"],
)
def test_a_type_change_is_judged_on_both_of_its_entries(rules: JudgedRules, name: str, body: str, state: str) -> None:
    """Review 1 of #4264: GitHub lists a path whose type changed twice, removed and added, and counts it once. A
    finished pull request without a migration passes as before; a type change of a migration needs the line."""
    read = finished(body=body)
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = type_changed(name)
    read.pulls[0]["changed_files"] = 1
    facts = build(read)
    assert facts["checks"] == state
    assert check_details.held(facts[check_details.KEY], database_notice.MISSING) is (state == "failure")


@pytest.mark.parametrize(
    ("named", "kept"),
    [
        (type_changed("src/example/link.ts"), True),
        ([*type_changed("src/example/link.ts"), {"filename": MIGRATION, "status": "added"}], False),
        (type_changed(MIGRATION), False),
        (type_changed("src/example/link.ts")[:1], False),
    ],
    ids=["the same type change", "another file beside it", "a type change of a migration", "half of it"],
)
def test_a_moved_base_with_the_same_type_change_keeps_the_build(
    rules: JudgedRules, named: list[dict[str, Any]], *, kept: bool
) -> None:
    """Review 1 of #4264: the comparison of a moved base with the head names the two entries of a type change as GitHub
    counts them, one file: the same pair keeps the build, so a busy base does not move it for ever; another file, or a
    pair of another path, moves it."""
    read = stamped_by(A_DEFINITION, {TIP: A_DEFINITION, MOVED: A_DEFINITION}, base_at(MOVED))
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = type_changed("src/example/link.ts")
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}"]["changed_files"] = 1
    read.change["changed_files"] = 1
    read.answers[COMPARED] = {"files": named}
    if kept:
        assert build(read)["checks"] == "success"
    else:
        with pytest.raises(hubfacts.Moved):
            build(read)


def failed_run(status: str = "completed", conclusion: str | None = "failure") -> dict[str, Any]:
    return {
        "id": 5,
        "path": NOTICE.path,
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-12-15T10:00:00Z",
        "check_suite_id": 3,
        "pull_requests": [{"number": NUMBER}],
    }


@pytest.mark.parametrize("lifecycle", [LIFECYCLE, REQUIRES_NONE], ids=["requires the notice", "requires none"])
@pytest.mark.parametrize(
    ("status", "conclusion", "state"),
    [("completed", "failure", "failure"), ("queued", None, "pending")],
    ids=["failed", "queued"],
)
def test_a_real_run_of_the_workflow_is_not_lifted(
    rules: JudgedRules, lifecycle: dict[str, Any], status: str, conclusion: str | None, state: str
) -> None:
    """A run of the workflow that exists on the head decides as before, though the hub's judgement passed."""
    rules.config = {"lifecycle": dict(lifecycle)}
    read = finished()
    base = f"/repos/{JUDGED}"
    read.answers[f"{base}/actions/runs"] = {"workflow_runs": [failed_run(status, conclusion)]}
    read.answers[f"{base}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_(NOTICE.name, conclusion, suite=3, status=status, ident=31)]  # type: ignore[arg-type]
    }
    read.answers[f"{base}/check-runs/31/annotations"] = []
    facts = build(read)
    assert facts["checks"] == state
    assert facts["light_missing"] is False


@pytest.mark.parametrize(
    "named",
    [[NOTICE.name, "migration check"], ["Database change notice (renamed)"], []],
    ids=["another job beside it", "a renamed job", "no named job"],
)
def test_the_workflow_stays_required_unless_it_names_exactly_the_implemented_check(
    rules: JudgedRules, named: list[str]
) -> None:
    """Finding 4 of Review 2: the judgement stands in for the missing run only where the lifecycle requires exactly the
    one check it implements; otherwise the workflow waits for its run, though the judgement passed."""
    rules.config = {"lifecycle": {**LIFECYCLE, "required_checks": {NOTICE.path: named}}}
    facts = build(finished())
    assert (facts["checks"], facts["light_missing"]) == ("pending", True)
    assert checks.LIFECYCLE_OPEN in facts


def test_another_repository_is_judged_as_before(rules: JudgedRules) -> None:
    """No judgement and no aggregate: the required workflow that never ran keeps the head waiting, a migration without
    the line is no failed check, and the light-check rule is asked without `judged`."""
    facts = build(finished(OTHER, files=[MIGRATION]), OTHER, noticing=())
    assert checks_of(facts) == ("pending", True, False, True)
    assert held(facts) == []
    assert [name for name, _ in facts[check_details.KEY]["not_started"]] == [NOTICE.name]
    assert rules.light_calls == [{"named": False}]


def test_a_failed_light_check_rule_holds_the_head(rules: JudgedRules) -> None:
    rules.light = False
    assert build(finished())["checks"] == "failure"


def test_the_files_that_do_not_read_need_the_line(rules: JudgedRules) -> None:
    read = finished()
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = GitHubAppError("unavailable", 502)
    facts = build(read)
    assert facts["checks"] == "failure"
    assert held(facts) == [[NOTICE.name, database_notice.MISSING]]


# -- the light-check rule of the gate ------------------------------------------------------------------------------


REPO = "o/r"


def gate_world(
    runs: list[dict[str, Any]], check_runs: list[dict[str, Any]], lifecycle: dict[str, Any] | None = None
) -> Read:
    config = json.dumps(
        {**json.loads(GUARD_CONFIG), "lifecycle": {**(lifecycle or LIFECYCLE), "conditional_workflows": []}}
    ).encode()
    client = FakeGitHub(
        answers={
            f"/repos/{REPO}/pulls/{NUMBER}": {
                "base": {"ref": "develop", "repo": {"default_branch": "develop"}},
                "labels": [],
            },
            f"/repos/{REPO}": {"default_branch": "develop"},
            f"/repos/{REPO}/contents/.github/pr-guard.json": contents(config),
        },
        lists={f"/repos/{REPO}/actions/runs": runs, f"/repos/{REPO}/commits/{HEAD}/check-runs?all": check_runs},
    )
    return Read(client)


@pytest.mark.parametrize(
    ("runs", "judged", "passes"),
    [
        ([], NOTICE.path, True),
        ([], None, False),
        ([failed_run()], NOTICE.path, False),
        ([failed_run("queued", None)], NOTICE.path, False),
        ([{**failed_run(conclusion="success")}], NOTICE.path, True),
    ],
    ids=["judged, no run", "not judged, no run", "failed run", "queued run", "passed run"],
)
def test_the_light_check_rule_lets_the_judgement_stand_in_for_a_missing_run(
    runs: list[dict[str, Any]], judged: str | None, passes: bool
) -> None:
    conclusion = runs[0]["conclusion"] if runs else None
    status = runs[0]["status"] if runs else "completed"
    check_runs = [{"id": 31, "name": NOTICE.name, "status": status, "conclusion": conclusion}] if runs else []
    read: Any = gate_world(runs, check_runs)
    assert asyncio.run(gate.light_passes(read, REPO, NUMBER, HEAD, judged=judged)) is passes


@pytest.mark.parametrize(
    "named",
    [[NOTICE.name, "migration check"], ["Database change notice (renamed)"], []],
    ids=["another job beside it", "a renamed job", "no named job"],
)
def test_the_light_check_rule_keeps_a_workflow_that_requires_more(named: list[str]) -> None:
    """Finding 4 of Review 2 in `gate.light_passes`: with any other required checks of that workflow the missing run
    holds the head, though the hub judged the notice."""
    read: Any = gate_world([], [], {**LIFECYCLE, "required_checks": {NOTICE.path: named}})
    assert asyncio.run(gate.light_passes(read, REPO, NUMBER, HEAD, judged=NOTICE.path)) is False


@pytest.mark.parametrize("lifecycle", [REQUIRES_NONE, REMOVED], ids=["requires none", "workflow removed"])
def test_the_light_check_rule_passes_once_the_workflow_is_no_longer_required(lifecycle: dict[str, Any]) -> None:
    """After the companion change the workflow is required no more: nothing is lifted (`stands_for` does not hold) and
    nothing waits for its run, so the judged head passes the rule as before."""
    assert database_notice.stands_for({"lifecycle": lifecycle}) is False
    read: Any = gate_world([], [], lifecycle)
    assert asyncio.run(gate.light_passes(read, REPO, NUMBER, HEAD, judged=NOTICE.path)) is True
