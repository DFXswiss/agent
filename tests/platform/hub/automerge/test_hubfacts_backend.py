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

from agent_hub.automerge import check_details, heldchecks, hubfacts, ignores, mirrored, standing, unchanged
from agent_hub.automerge.rules import checks, database_notice, gate
from agent_hub.coordinator import light as platform_light
from agent_hub.dfx_app import identity
from agent_hub.ghmirror import ci
from agent_hub.mergepolicy.tree import FOUND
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


def statuses(*found: tuple[str, str]) -> dict[str, Any]:
    return {"statuses": [{"context": context, "state": state} for context, state in found], "total_count": len(found)}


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
    listed = [posted(state, context=context) for context, state in found]
    read.answers[f"/repos/{repo}/commits/{HEAD}/statuses"] = listed[::-1]
    return read


def finished(repo: str = JUDGED, *, body: str | None = "Summary", files: list[str] | None = None) -> Answers:
    """The read of a finished head: green statuses of the platform, no GitHub run on the head or the merge commit."""
    base = f"/repos/{repo}"
    names = ["src/example/example.service.ts"] if files is None else files
    found = pull(
        head={"sha": HEAD, "ref": "feature", "repo": {"full_name": repo}},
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

        async def light_passes(*_: Any, **named: Any) -> bool:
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
    read = finished()
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = listed
    facts = build(read, triage=True)
    assert (facts["checks"], facts["light_missing"], facts["triage"]["checks"]) == ("pending", True, "pending")
    assert held(facts) == [[platform_light.STATUS, reason]]
    assert facts[check_details.KEY]["not_started"] == []
    assert reason in FOUND


def test_the_controllers_newest_aggregate_decides_over_an_older_one(rules: JudgedRules) -> None:
    """The controller's newest status of the context counts, whatever an older one of it or another account says."""
    read = finished()
    newest, older = posted("failure", ident=80), posted("success", ident=70)
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = [posted("success", login="x", ident=90), newest, older]
    assert build(read)["checks"] == "failure"


def test_the_aggregate_under_the_bases_current_definition_counts(rules: JudgedRules) -> None:
    """The digest is that of the base's `.agent/ci.json` as the controller stamps it; after the base's definition
    changed, only the controller's new run under the new digest passes the head (`controller._followed`)."""
    read = finished()
    definition = json.dumps({"checks": [{"name": "format"}]})
    read.files[gate.PATH] = definition
    assert held(build(read)) == [[platform_light.STATUS, check_details.AGGREGATE_EARLIER]]
    digest = gate.version_of(definition.encode("utf-8"))
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = [posted("success", digest=digest)]
    assert build(read)["checks"] == "success"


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
    """Item 4 of Review 1 of #3884: the hub's `light.controller` and its digest of the base's text as `_aggregate`
    takes it (`gate.version_of`) name the account and the digest the CI controller writes: `<slug>[bot]` of the slug of
    its App (`Area.app`), and `definition.version_of` of the raw bytes of the file in front of its description
    (`definition.stamped`). If one of them differed, no aggregate would count and the hub would stop merging the
    repository without a word."""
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
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/statuses"] = [{**item, "description": stamp}]
    assert build(read)["checks"] == "success"


# -- a build that read the aggregate is renewed --------------------------------------------------------------------


TIP, MOVED = "c" * 40, "d" * 40
"""The base's proven tip (`standing.tips`), and its tip after a push that changed the definition of the checks."""


@dataclass
class Noted:
    """The world's read, noting each read of `_aggregate` as `AppRead` notes it (`hubfacts.Ask`)."""

    read: Answers
    asks: list[hubfacts.Ask] = field(default_factory=list)

    async def file(self, repo: str, path: str, ref: str) -> Any:
        self.asks.append(hubfacts.Ask("one", f"/repos/{repo}/contents/{path}", hubfacts._asked({"ref": ref})))
        return await self.read.file(repo, path, ref)

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> Any:
        self.asks.append(hubfacts.Ask("list", path, hubfacts._asked(params), key, max_pages))
        return await self.read.items(path, key=key, params=params, max_pages=max_pages)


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
    assert asyncio.run(hubfacts._aggregate(noted, JUDGED, HEAD, "develop", [])).state == "success"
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
    """The definition is a file of the base: its read stands on the base's proven tip, and a push that changes it moves
    the tip, so the remembered build is not renewed."""
    held = mirrored_with(mirror_status(77))
    assert covered(held, {"develop": MOVED})[0] == {"develop": MOVED}
    assert not seen_of(held).same("inputs", held, {"develop": MOVED}, LATER)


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
        (f"/repos/{JUDGED}/commits/{MERGE}/statuses", (("per_page", "100"),)),
        (f"/repos/{JUDGED}/commits/{HEAD}/statuses", (("page", "2"), ("per_page", "100"))),
        (f"/repos/{JUDGED}/commits/{HEAD}/statuses", ()),
    ],
    ids=["another commit", "another query", "no query"],
)
def test_only_the_aggregate_s_read_of_the_head_is_covered_so(path: str, query: tuple[tuple[str, str], ...]) -> None:
    assert not hubfacts._stamped(mirrored_with(mirror_status(77)), path, query)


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
    facts = build(read)
    assert (facts["checks"], facts["light_missing"]) == ("pending", True)
    assert held(facts) == [[platform_light.STATUS, check_details.AGGREGATE_UNREAD]]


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
    found["base"] = {"ref": base, "repo": {"default_branch": "develop"}}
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
