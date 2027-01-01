"""The reviewed list of the workflows the hub starts and re-runs for a user (`agent_hub.workflowruns.catalog`) against
the files it speaks of: the workflows a session may start (`contracts/workflow-dispatch.json`), the light checks the
hub dispatches, and the committed workflows with their inputs. No heavy suite is on it (ADR-4554). The hard deny holds
beside the list. No test here needs a service or the network."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml

from agent_hub.coordinator import light
from agent_hub.device.features import RERUN_HEAVY
from agent_hub.operations import rerun
from agent_hub.prflow import live
from agent_hub.workflowruns import catalog, slots, store
from agent_hub.workflowruns.target import Repository
from tests.platform import test_ci_start_rule as rule

ROOT = Path(__file__).resolve().parents[2]
AGENT = "dfxswiss/agent"
DISPATCH = json.loads((ROOT / "contracts" / "workflow-dispatch.json").read_text(encoding="utf-8"))["$defs"]
NAMES = {
    r"^[Dd][Ff][Xx][Ss][Ww][Ii][Ss][Ss]/[Aa][Gg][Ee][Nn][Tt]$": AGENT,
    r"^[Dd][Ff][Xx][Ss][Ww][Ii][Ss][Ss]/[Aa][Pp][Pp]$": "dfxswiss/app",
    r"^[Rr][Ee][Aa][Ll][Uu][Nn][Ii][Tt][Cc][Hh]/[Aa][Pp][Pp]$": "realunitch/app",
}
"""The repository patterns of the contract's entries and the names of the hub's list."""


def pairs(*kinds: str) -> set[tuple[str, str]]:
    return {(repo, entry.file) for repo, found in catalog.WORKFLOWS.items() for entry in found if entry.kind in kinds}


def contract(name: str) -> set[tuple[str, str]]:
    """The pairs of repository and workflow of one list of the contract, without the lists it refers to."""
    found = [entry["properties"] for entry in DISPATCH[name]["anyOf"] if "properties" in entry]
    return {(NAMES[item["repo"]["pattern"]], item["workflow"]["const"]) for item in found}


def dispatch_inputs(file: str) -> dict[str, Any]:
    """The inputs of a committed workflow's manual start; `KeyError` when it has none."""
    text = (ROOT / ".github" / "workflows" / file).read_text(encoding="utf-8")
    started = yaml.load(text, Loader=yaml.BaseLoader)["on"]["workflow_dispatch"]  # BaseLoader makes only texts
    return dict((started or {}).get("inputs") or {})


def heavy(repo: str, entry: catalog.Workflow) -> bool:
    """Whether the list lets the hub start or repeat a heavy suite with this entry: a workflow of one that was removed,
    or a workflow of this repository a heavy command runs in (`test_ci_start_rule.py`)."""
    if repo != AGENT:
        return False
    path = ROOT / ".github" / "workflows" / entry.file
    if entry.file in rule.HEAVY_REMOVED or not path.is_file():
        return True
    return any(rule._heavy_breaches(name, job) for name, job in rule.load(path)["jobs"].items())


def test_no_entry_starts_or_repeats_a_heavy_suite() -> None:
    """A heavy suite never runs in the CI, not on an order either (ADR-4554), so the hub starts none for a person."""
    assert not [entry.file for repo, found in catalog.WORKFLOWS.items() for entry in found if heavy(repo, entry)]
    assert {entry.file for entry in catalog.of_repo(AGENT)} == set(rule.LIGHT_FILES)


@pytest.mark.parametrize("file", sorted(rule.HEAVY_REMOVED))
def test_a_removed_heavy_workflow_on_the_list_again_is_found(file: str) -> None:
    assert heavy(AGENT, catalog.Workflow(file, catalog.ARTEFACT, catalog.LEADS, catalog.LEADS))
    assert catalog.find(AGENT, file) is None


HEAVY = sorted((repo, file) for repo, files in catalog.HEAVY.items() for file in files)


def run_of(repo: str, file: str | None, **changes: Any) -> rerun.RerunFacts:
    """The facts of a run of the task's own pull request."""
    named = {"repo": repo, "run_id": 1, "own": True, "fork": False, "event": "pull_request", "branch": "feature"}
    return rerun.RerunFacts.model_validate(named | {"workflow": file} | changes)


def decided(facts: rerun.RerunFacts) -> str | None:
    """The hub's decision on the facts alone: a connection that is used fails."""
    nothing: Any = None
    return rerun.decide(nothing, rerun.TYPE, facts, org=None)


def test_the_heavy_files_of_this_repository_are_those_it_removed() -> None:
    assert catalog.HEAVY[AGENT] == rule.HEAVY_REMOVED


@pytest.mark.parametrize(("repo", "file"), HEAVY)
def test_a_session_re_runs_no_heavy_run(repo: str, file: str) -> None:
    """Of its own pull request, of another one, of an old run on a lead branch and of a run GitHub names no branch of,
    with the repository in any case (ADR-3800, amendment of 2026-12-31). The decision reads no database."""
    assert repo == repo.lower()
    assert catalog.find(repo, file) is None
    for name in (repo, repo.upper()):
        assert decided(run_of(name, file)) == rerun.HEAVY_WORKFLOW
        for branch in (*catalog.LEADS, None):
            for own in (True, False):
                facts = run_of(name, file, own=own, event="workflow_dispatch", branch=branch)
                assert decided(facts) == rerun.HEAVY_WORKFLOW


@pytest.mark.parametrize(
    ("repo", "file"),
    [
        *sorted(pairs(catalog.LIGHT, catalog.ARTEFACT)),
        ("dfxswiss/front-api", "test.yml"),  # the name of a heavy workflow of this repository
        ("dfxswiss/wallet-api", "wallet-api-ci.yml"),
        ("dfxswiss/backend", "api-pr.yaml"),
        ("octo-org/hello", "visual.yml"),
        ("dfxswiss/app", None),
    ],
)
def test_a_session_re_runs_the_light_runs_of_its_pull_request(repo: str, file: str | None) -> None:
    assert not catalog.heavy(repo, file)
    assert decided(run_of(repo, file)) is None


def test_only_a_device_that_reads_the_reason_of_a_heavy_run_gets_it() -> None:
    refused = ("rejected", rerun.CODE)
    named = {rerun.FIELD: {"refused": rerun.HEAVY_WORKFLOW}}
    assert rerun.answered(rerun.HEAVY_WORKFLOW, refused, features={RERUN_HEAVY}) == named
    assert rerun.answered(rerun.HEAVY_WORKFLOW, refused, features=()) == {}
    assert rerun.answered(rerun.HEAVY_WORKFLOW, ("accepted", None), features={RERUN_HEAVY}) == {}
    assert rerun.answered(rerun.TAG, refused, features=()) == {rerun.FIELD: {"refused": rerun.TAG}}


def test_the_workflows_are_those_a_session_may_start() -> None:
    assert pairs(catalog.ARTEFACT) == contract("allowed")
    assert pairs(catalog.LIGHT) == contract("light")
    assert pairs(catalog.LIGHT) == {(repo, file) for repo, files in light.LIGHT.items() for file in files}


def test_the_removed_baseline_workflow_of_the_app_is_nowhere_on_offer() -> None:
    """The app makes its visual baselines outside the CI (ADR-1259, amendment of 2026-12-31). A branch may hold
    the file until it takes the removal over; a run of it from before is shown with its name and no kind."""
    app, file = "dfxswiss/app", "visual-update.yml"
    assert catalog.find(app, file) is None
    assert [entry.kind for entry in catalog.of_repo(app)] == [catalog.LIGHT]
    assert (app, file) not in contract("allowed") | contract("light")
    at = datetime(2026, 12, 1, tzinfo=UTC)
    row = (5, 1, slots.PATH + file, "feature", "a" * 40, "completed", "success", at, 4712)
    shown = store._listed(row, Repository(UUID(int=2), app, 4712), catalog.of_repo(app))
    assert (shown["id"], shown["workflow"], shown["kind"], shown["branch"]) == (5, file, None, "feature")


def test_every_workflow_starts_on_a_pull_request_alone() -> None:
    """No start on develop, staging or main: the hub started the heavy suites there (ADR-4554)."""
    for found in catalog.WORKFLOWS.values():
        for entry in found:
            assert entry.kind in (catalog.ARTEFACT, catalog.LIGHT), entry
            assert entry.start == (catalog.PULL,), entry
            assert entry.heavy == (entry.kind != catalog.LIGHT), entry
            if entry.kind == catalog.ARTEFACT:
                assert entry.rerun == (catalog.PULL,), entry


@pytest.mark.parametrize(("repo", "file"), sorted(pairs(catalog.LIGHT)))
def test_a_light_check_takes_the_inputs_the_hub_dispatches_it_with(repo: str, file: str) -> None:
    entry = catalog.find(repo, file)
    assert entry is not None
    values = {"branch": "feature", "head": "a" * 40, "number": 7, "base": "develop"}
    write = live.Write(repo, 7, "feature", "a" * 40, "ci_dispatch", {}, base="develop")
    assert {name: text.format(**values) for name, text in entry.inputs.items()} == live._inputs(write, file)["inputs"]


@pytest.mark.parametrize("entry", catalog.of_repo(AGENT), ids=lambda entry: entry.file)
def test_every_entry_of_this_repository_is_started_by_hand_with_its_own_inputs(entry: catalog.Workflow) -> None:
    """The workflow exists, has a manual start, and that start knows the inputs the hub sends and needs no other."""
    known = dispatch_inputs(entry.file)
    assert set(entry.inputs) <= set(known), entry.file
    needed = {name for name, item in known.items() if str((item or {}).get("required")) == "true"}
    assert needed <= set(entry.inputs), entry.file


@pytest.mark.parametrize("entry", catalog.of_repo(AGENT), ids=lambda entry: entry.file)
def test_only_a_workflow_whose_manual_start_takes_no_input_is_plain(entry: catalog.Workflow) -> None:
    """A re-run keeps the inputs of its run, which the hub does not see, so an input of any entry counts."""
    assert entry.plain == (not dispatch_inputs(entry.file)), entry.file


def test_no_workflow_of_another_repository_is_plain() -> None:
    """Their files are not here to be read."""
    assert not any(entry.plain for repo, found in catalog.WORKFLOWS.items() if repo != AGENT for entry in found)


DENIED = ("deploy", "release", "prd", "prod", "production", "publish")


def test_the_hard_deny_is_the_contracts() -> None:
    assert catalog.DENY.pattern.split("|") == list(DENIED)
    text = json.dumps(DISPATCH["workflow"])
    for word in DENIED:
        spelled = "".join(f"[{letter.upper()}{letter}]" for letter in word)
        assert spelled in text, word


@pytest.mark.parametrize("word", DENIED)
def test_no_entry_lifts_the_hard_deny(word: str) -> None:
    """A denied name on the list is found nowhere, in any case and at any place of the name."""
    for file in (f"{word}.yml", f"platform-{word.upper()}-x.yaml", f"x{word.capitalize()}.yml"):
        listed = {AGENT: (catalog.Workflow(file, catalog.ARTEFACT, catalog.LEADS, catalog.LEADS),)}
        assert catalog.denied(file)
        assert catalog.of_repo(AGENT, listed) == ()
        assert catalog.find(AGENT, file, listed) is None


def test_no_listed_workflow_is_denied_and_the_repository_is_named_in_any_case() -> None:
    for repo, found in catalog.WORKFLOWS.items():
        assert repo == repo.lower()
        assert catalog.of_repo(repo.upper()) == found
        assert len({entry.file for entry in found}) == len(found)
        assert all(re.fullmatch(r"[A-Za-z0-9._-]{1,95}\.ya?ml", entry.file) for entry in found)
    assert catalog.of_repo("dfxswiss/unknown") == ()
    assert catalog.find(AGENT, None) is None


def test_a_branch_is_a_lead_by_its_exact_name() -> None:
    assert [catalog.place_of(name) for name in catalog.LEADS] == list(catalog.LEADS)
    assert {catalog.place_of(name) for name in ("Develop", "develop/x", "9999:develop", "feature")} == {catalog.PULL}
