"""The golden differential corpus of the merge assessment (ADR-1658 decision 7).

Every repository of the owner's mandate, every stage its profile has, and the cases of success, denial, waiting,
stale state and outage: each case is a set of `assess.Inputs`; the golden files (`golden/<owner>__<name>.json`) hold
the assessment in short, the legacy decision of the same facts and their comparison. `test_golden.py` recomputes every
case and compares it with its file, and fails on any `unexplained` comparison.

The trusted configurations (`configs/`) are the `.github/pr-guard.json` of the default branches as read on
2026-12-18, those of DFXswiss/app, DFXswiss/front-api and DFXswiss/wallet-api on 2026-12-31, without
`one_review_authors`: its logins name people, and the assessment does not read it (a merge never takes its waiver,
ADR-1153). The two private
repositories of the mandate are stand-ins named `example/...` (CONTRIBUTING.md names no private repository):
`example/private-api` has the shape of the private three-stage repository with neutral workflow names, and
`example/private-notes` that of the private repository whose changes go to `main` itself (no file at all).
The approval policy serves the stand-ins like the organization's repositories (`POLICY`).

Write the golden files again after a deliberate change of the assessment with
`python3 -m tests.platform.hub.mergepolicy.corpus --write` (from the repository's root, `src` on the path), and name
every changed case in the pull request.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_hub.automerge.conditions import Conditions, Facts
from agent_hub.automerge.rules.guard_config import load_pr_guard_config
from agent_hub.automerge.rules.policy import SHIPPED, Policy, load
from agent_hub.mergepolicy.assess import Inputs, assess
from agent_hub.mergepolicy.contract import Assessment
from agent_hub.mergepolicy.shadow import Comparison, Legacy, compare, legacy_of

HERE = Path(__file__).parent
CONFIGS = HERE / "configs"
GOLDEN = HERE / "golden"
SCHEMA = "merge-assessment-golden/v1"
NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
HEAD = "a" * 40
POLICY: Policy = load({**SHIPPED, "repositories": [*SHIPPED["repositories"], "example/*"]})
"""The shipped approval policy, serving the stand-ins `example/*` as it serves `DFXswiss/*`."""


@dataclass(frozen=True)
class Repo:
    """A repository of the mandate: its name, default branch, trusted configuration file (None: no file) and the
    revision its guard workflow pins (None: no guard workflow)."""

    name: str
    default_branch: str
    config_file: str | None
    guard_pin: str | None

    def config(self) -> dict[str, Any]:
        if self.config_file is None:
            return {}
        return load_pr_guard_config((CONFIGS / self.config_file).read_text())


REPOS = (
    Repo("DFXswiss/agent", "develop", "DFXswiss__agent.json", None),
    Repo("DFXswiss/app", "develop", "DFXswiss__app.json", "4893350b5f6317a3f04a7a2607b44e03187acc10"),
    Repo("DFXswiss/front-api", "develop", "DFXswiss__front-api.json", "3528240c62d72e8f50f8ec5ddda0c4d213f0f04a"),
    Repo("DFXswiss/wallet-api", "develop", "DFXswiss__wallet-api.json", "4893350b5f6317a3f04a7a2607b44e03187acc10"),
    Repo("DFXswiss/packages", "develop", "DFXswiss__packages.json", "4893350b5f6317a3f04a7a2607b44e03187acc10"),
    Repo("DFXswiss/docs", "develop", "DFXswiss__docs.json", "0cfe11589ef4de25efc5acbd70884ab6360f64b1"),
    Repo("example/private-api", "develop", "example__private-api.json", "36c802dd277a4c7efa52733b62cce338f46f7b81"),
    Repo("example/private-notes", "main", None, None),
)


def _guard(repo: Repo) -> tuple[str, str]:
    """`(guard, guard_source)` of a clean head: the gate's check run where the policy removed the guard, else the
    guard's commit status; none for a repository without a guard."""
    if POLICY.guard_removed(repo.name):
        return "success", "approval"
    if repo.guard_pin is None:
        return "missing", "status"
    return "success", "status"


def feature_facts(repo: Repo, **changes: Any) -> Facts:
    """The facts of a finished feature head into the integration branch, in the class `tests`, with `changes`."""
    guard, source = _guard(repo)
    facts = Facts(
        head_key="H" * 43,
        facts_key="F" * 43,
        open=True,
        draft=False,
        fork=False,
        draft_hold="none",
        base_listed=True,
        base_release=False,
        base_default=True,
        base_excluded=False,
        base_release_rule=False,
        guard=guard,
        review2="clean",
        checks="success",
        migrations="undeclared",
        mergeable=True,
        changes_requested=False,
        criteria=True,
        protected=False,
        approvals=0,
        named_checks="none",
        head_at=NOW - timedelta(hours=1),
        change_class="tests",
        review1="clean",
        head_release=False,
        guard_source=source,
        migration_files=False,
        wording=True,
        merge_methods=("squash",),
        light_missing=False,
        red_checks=False,
        head_sha=HEAD,
        from_admin=True,
        rules_files="none",
    )
    return replace(facts, **changes)


def release_facts(repo: Repo, **changes: Any) -> Facts:
    """The facts of a green release pull request of the path (the bot's, from the same repository), with `changes`."""
    facts = feature_facts(
        repo,
        base_listed=False,
        base_release=True,
        base_default=False,
        base_excluded=True,
        base_release_rule=True,
        head_release=True,
        guard="missing",
        guard_source="status",
        review1="missing",
        review2="missing",
        protected=True,
        change_class="none",
        merge_methods=("merge",),
        release_automation=True,
    )
    return replace(facts, **changes)


def direct_facts(repo: Repo, **changes: Any) -> Facts:
    """The facts of a pull request into `main` of a repository without CI, guard or staging, with `changes`."""
    facts = feature_facts(
        repo,
        base_listed=False,
        base_release=True,
        base_default=True,
        guard="missing",
        guard_source="status",
        review1="missing",
        review2="missing",
        checks="none",
        change_class="none",
        merge_methods=("merge", "squash"),
    )
    return replace(facts, **changes)


@dataclass(frozen=True)
class Case:
    """One case of the corpus: its name and the inputs of its assessment."""

    name: str
    inputs: Inputs


def _inputs(repo: Repo, head_ref: str, base_ref: str, facts: Facts | None, **extra: Any) -> Inputs:
    config: dict[str, Any] | None = extra.pop("config", repo.config())
    return Inputs(
        repo=repo.name,
        number=extra.pop("number", 42),
        head_ref=head_ref,
        base_ref=base_ref,
        default_branch=repo.default_branch,
        config=config,
        policy=extra.pop("policy", POLICY),
        facts=facts,
        now=NOW,
        conditions=extra.pop("conditions", Conditions()),
        unread=extra.pop("unread", None),
        guard_pin=repo.guard_pin,
        release_gate=extra.pop("release_gate", None),
    )


def _rules_cases(repo: Repo, branch: str, base: str, owner: Facts) -> Iterator[Case]:
    """ADR-4767: rules documents alone and with an admin's release of exactly this head, whoever or whatever else
    orders."""
    alone = feature_facts(repo, rules_files="only")
    order, itself = Conditions(merge_order=True), Conditions(self_merge=True)
    yield Case("feature_rules_mixed", _inputs(repo, branch, base, feature_facts(repo, rules_files="mixed")))
    yield Case("feature_rules_unread", _inputs(repo, branch, base, feature_facts(repo, rules_files=None)))
    yield Case("feature_rules_unreleased", _inputs(repo, branch, base, alone))
    yield Case("feature_rules_unreleased_merge_order", _inputs(repo, branch, base, alone, conditions=order))
    yield Case("feature_rules_unreleased_self_merge", _inputs(repo, branch, base, alone, conditions=itself))
    yield Case("feature_rules_unreleased_owner", _inputs(repo, branch, base, replace(owner, rules_files="only")))
    released = replace(alone, rules_released=True)
    yield Case("feature_rules_released", _inputs(repo, branch, base, released))
    # the release lifts whose pull request it is and its class for this head, and nothing else
    members = replace(released, from_admin=False, change_class="none")
    yield Case("feature_rules_released_member", _inputs(repo, branch, base, members))
    unreviewed = replace(members, review2="missing")
    yield Case("feature_rules_released_member_review2_missing", _inputs(repo, branch, base, unreviewed))


def _feature_cases(repo: Repo) -> Iterator[Case]:
    branch, base = "feature/x", repo.default_branch
    feature = feature_facts
    yield Case("feature_class_tests_clean", _inputs(repo, branch, base, feature(repo)))
    yield Case("feature_no_class_clean", _inputs(repo, branch, base, feature(repo, change_class="none")))
    order = Conditions(merge_order=True)
    yield Case(
        "feature_merge_order_clean",
        _inputs(repo, branch, base, feature(repo, change_class="none"), conditions=order),
    )
    member = feature(repo, from_admin=False)
    yield Case("feature_of_a_member", _inputs(repo, branch, base, member))
    itself = Conditions(self_merge=True)
    yield Case("feature_of_a_member_self_merge", _inputs(repo, branch, base, member, conditions=itself))
    yield Case("feature_of_a_member_merge_order", _inputs(repo, branch, base, member, conditions=order))
    yield Case(
        "feature_of_a_member_light_missing",
        _inputs(repo, branch, base, replace(member, review2="missing", checks="none", light_missing=True)),
    )
    # the owner's decision of 2026-12-28 (`agent_hub.automerge.owners`): no class, no admin and no protected path hold
    # an owner's pull request; everything else does
    owner = feature(repo, change_class="none", protected=True, from_owner=True)
    yield Case("feature_of_an_owner_protected_path", _inputs(repo, branch, base, owner))
    yield Case("feature_of_an_owner_account", _inputs(repo, branch, base, replace(owner, from_admin=False)))
    yield Case("feature_of_an_owner_fork", _inputs(repo, branch, base, replace(owner, fork=True)))
    yield Case("feature_of_an_owner_waits_for_person", _inputs(repo, branch, base, replace(owner, waits_for=True)))
    yield Case("feature_of_an_owner_checks_failed", _inputs(repo, branch, base, replace(owner, checks="failure")))
    yield Case("feature_of_an_owner_draft_ready_wish", _inputs(repo, branch, base, replace(owner, draft=True)))
    yield from _rules_cases(repo, branch, base, owner)
    yield Case("feature_review2_defects", _inputs(repo, branch, base, feature(repo, review2="defects")))
    yield Case("feature_review1_unreported", _inputs(repo, branch, base, feature(repo, review1=None)))
    yield Case(
        "feature_draft_ready_wish",
        _inputs(repo, branch, base, feature(repo, draft=True, checks="none", mergeable=False)),
    )
    yield Case(
        "feature_light_missing_dispatch",
        _inputs(repo, branch, base, feature(repo, review2="missing", checks="none", light_missing=True)),
    )
    yield Case("feature_checks_failed", _inputs(repo, branch, base, feature(repo, checks="failure", red_checks=True)))
    yield Case("feature_fork", _inputs(repo, branch, base, feature(repo, fork=True)))
    yield Case("feature_protected_path", _inputs(repo, branch, base, feature(repo, protected=True)))
    yield Case("feature_merge_queue", _inputs(repo, branch, base, feature(repo, merge_methods=())))
    yield Case("feature_conflict", _inputs(repo, branch, base, feature(repo, mergeable=False)))
    yield Case("feature_held_draft", _inputs(repo, branch, base, feature(repo, draft=True, draft_hold="held")))
    yield Case("feature_waits_for_person", _inputs(repo, branch, base, feature(repo, waits_for=True)))
    yield Case("feature_earlier_open_draft", _inputs(repo, branch, base, feature(repo, draft=True, earlier_open=True)))
    yield Case("feature_without_a_change", _inputs(repo, branch, base, feature(repo, no_change_yet=True)))
    yield Case(
        "feature_guard_passes_review2_missing",
        _inputs(repo, branch, base, feature(repo, review2="missing")),
    )
    yield Case(
        "feature_guard_fails_reviews_clean",
        _inputs(repo, branch, base, feature(repo, guard="failure")),
    )
    yield Case(
        "feature_bugfix_unconfirmed",
        _inputs(repo, branch, base, feature(repo, change_class="none", class_check="class_unconfirmed")),
    )
    yield Case(
        "feature_into_other_base",
        _inputs(repo, branch, "feature/y", feature(repo, base_listed=False, base_default=False)),
    )
    yield Case("stale_facts", _inputs(repo, branch, base, None))
    yield Case("outage_read_failed", _inputs(repo, branch, base, None, unread="read_failed"))
    yield Case("outage_throttled", _inputs(repo, branch, base, None, unread="read_throttled"))


def _release_cases(repo: Repo, pairs: tuple[tuple[str, str], ...]) -> Iterator[Case]:
    for head, base in pairs:
        stage = f"{head}_to_{base}"
        # `main` requires its release gate where the repository has one; `staging` requires no status (ADR-1688)
        gate = "success" if base == "main" else "none"

        def release(
            facts: Facts | None, *, gate: str | None = gate, head: str = head, base: str = base, **extra: Any
        ) -> Inputs:
            return _inputs(repo, head, base, facts, release_gate=gate, **extra)

        yield Case(f"release_{stage}_green", release(release_facts(repo)))
        yield Case(f"release_{stage}_rules_mixed", release(release_facts(repo, rules_files="mixed")))
        # the same pair opened by hand is asked for its rules documents like every other pull request
        by_hand = release_facts(repo, release_automation=False)
        yield Case(f"release_{stage}_by_hand", release(by_hand))
        for name, files in (("mixed", "mixed"), ("unread", None), ("unreleased", "only")):
            yield Case(f"release_{stage}_by_hand_rules_{name}", release(replace(by_hand, rules_files=files)))
        given = replace(by_hand, rules_files="only", rules_released=True)
        yield Case(f"release_{stage}_by_hand_rules_released", release(given))
        yield Case(f"release_{stage}_bot_draft", release(release_facts(repo, draft=True)))
        yield Case(f"release_{stage}_checks_pending", release(release_facts(repo, checks="pending")))
        yield Case(f"release_{stage}_conflict", release(release_facts(repo, mergeable=False)))
        yield Case(f"release_{stage}_fork", release(release_facts(repo, fork=True)))
        yield Case(f"release_{stage}_stale", release(None, unread="read_failed"))
        yield Case(f"release_{stage}_gate_unread", release(release_facts(repo), gate=None))
        if base == "main":
            yield Case(f"release_{stage}_gate_pending", release(release_facts(repo), gate="pending"))
            yield Case(f"release_{stage}_gate_missing", release(release_facts(repo), gate="missing"))
            yield Case(f"release_{stage}_gate_failed", release(release_facts(repo), gate="failure"))


def _off_path_cases(repo: Repo) -> Iterator[Case]:
    yield Case("off_path_develop_to_main", _inputs(repo, "develop", "main", release_facts(repo)))
    yield Case("off_path_feature_to_main", _inputs(repo, "feature/x", "main", release_facts(repo, head_release=False)))
    yield Case("off_path_back_merge", _inputs(repo, "main", repo.default_branch, release_facts(repo)))


def _direct_cases(repo: Repo) -> Iterator[Case]:
    branch = "notes/x"
    yield Case("main_direct_green_without_ci", _inputs(repo, branch, "main", direct_facts(repo)))
    yield Case("main_direct_rules_mixed", _inputs(repo, branch, "main", direct_facts(repo, rules_files="mixed")))
    yield Case("main_direct_rules_unreleased", _inputs(repo, branch, "main", direct_facts(repo, rules_files="only")))
    yield Case("main_direct_check_ran_green", _inputs(repo, branch, "main", direct_facts(repo, checks="success")))
    yield Case("main_direct_check_failed", _inputs(repo, branch, "main", direct_facts(repo, checks="failure")))
    yield Case("main_direct_fork", _inputs(repo, branch, "main", direct_facts(repo, fork=True)))
    yield Case("main_direct_conflict", _inputs(repo, branch, "main", direct_facts(repo, mergeable=False)))
    yield Case("main_direct_into_other_base", _inputs(repo, branch, "archive", direct_facts(repo)))
    yield Case("main_direct_stale", _inputs(repo, branch, "main", None, unread="not_core"))


def _special_cases(repo: Repo) -> Iterator[Case]:
    yield Case(
        "config_unreadable",
        _inputs(repo, "feature/x", repo.default_branch, None, config=None, unread="read_failed"),
    )
    yield Case(
        "config_unreadable_fresh_facts",
        _inputs(repo, "feature/x", repo.default_branch, feature_facts(repo, review2="missing"), config=None),
    )
    yield Case(
        "policy_unloaded_release",
        _inputs(repo, "staging", "main", release_facts(repo), policy=None, release_gate="success"),
    )


def cases(repo: Repo) -> list[Case]:
    """Every case of one repository, by its profile (module docstring)."""
    config = repo.config()
    if not config:
        return list(_direct_cases(repo))
    found = list(_feature_cases(repo))
    excluded = set(config["a38"]["exclude"])
    if "staging" in excluded:
        found += list(_release_cases(repo, ((repo.default_branch, "staging"), ("staging", "main"))))
        found += list(_off_path_cases(repo))
        found += list(_special_cases(repo))
    else:
        found += list(_release_cases(repo, ((repo.default_branch, "main"),)))
        found += [case for case in _off_path_cases(repo) if case.name != "off_path_develop_to_main"]
    return found


def short(assessment: Assessment) -> dict[str, Any]:
    """The assessment in short, as the golden files keep it."""
    return {
        "profile": assessment.profile,
        "stage": assessment.stage,
        "verdict": assessment.verdict,
        "authorization": assessment.authorization,
        "first_failing": assessment.first_failing,
        "ready": assessment.ready,
        "dispatch": assessment.dispatch,
        "rules": [f"{rule.code}:{rule.outcome}" for rule in assessment.rules],
        "observations": list(assessment.observations),
        "explanation": assessment.explanation,
    }


def run(case: Case) -> tuple[Assessment, Legacy, Comparison]:
    """The assessment of a case, the legacy decision of its facts and their comparison."""
    assessment = assess(case.inputs)
    inputs = case.inputs
    legacy = legacy_of(inputs.facts, inputs.conditions, inputs.now, unread=inputs.unread)
    return assessment, legacy, compare(assessment, legacy)


def document(repo: Repo) -> dict[str, Any]:
    """The golden document of a repository."""
    found = []
    for case in cases(repo):
        assessment, legacy, comparison = run(case)
        found.append(
            {
                "case": case.name,
                "head_ref": case.inputs.head_ref,
                "base_ref": case.inputs.base_ref,
                "assessment": short(assessment),
                "legacy": {"reason": legacy.reason, "ready": legacy.ready, "dispatch": legacy.dispatch},
                "comparison": comparison.to_json(),
            }
        )
    return {"schema": SCHEMA, "repo": repo.name, "default_branch": repo.default_branch, "cases": found}


def path_of(repo: Repo) -> Path:
    return GOLDEN / f"{repo.name.replace('/', '__')}.json"


def text_of(data: dict[str, Any]) -> str:
    """The golden file: its head, then one case per line, so a changed case is one changed line in a review."""
    head = {key: value for key, value in data.items() if key != "cases"}
    cases = ",\n".join(json.dumps(case, separators=(",", ":")) for case in data["cases"])
    return json.dumps(head, separators=(",", ":"))[:-1] + ',"cases":[\n' + cases + "\n]}\n"


def write(out: Callable[[str], object] = print) -> int:
    """Write every golden file; the number written."""
    GOLDEN.mkdir(exist_ok=True)
    for repo in REPOS:
        path_of(repo).write_text(text_of(document(repo)))
        out(f"wrote {path_of(repo).name}")
    return len(REPOS)


if __name__ == "__main__":  # the maintainer's command (module docstring)
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python3 -m tests.platform.hub.mergepolicy.corpus --write")
    write()
