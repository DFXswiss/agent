"""The reviewed list of the workflows the hub starts and re-runs for a user (`agent_hub.workflowruns.catalog`) against
the files it speaks of: the heavy suites of `heavy-suites.json`, the workflows a session may start
(`contracts/workflow-dispatch.json`), the light checks the hub dispatches, and the committed workflows with their
inputs. The hard deny holds beside the list. No test here needs a service or the network."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_hub.coordinator import light
from agent_hub.prflow import live
from agent_hub.workflowruns import catalog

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


def test_the_heavy_suites_are_those_of_the_suite_list() -> None:
    """A new suite of `heavy-suites.json` belongs on the list; `heavy-results.yml` runs them all, from develop only."""
    listed = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))["suites"]
    suites = {(AGENT, suite["workflow"]) for suite in listed}
    assert pairs(catalog.HEAVY) == suites | {(AGENT, "heavy-results.yml")}
    for entry in catalog.of_repo(AGENT):
        if entry.kind == catalog.HEAVY:
            places = ("develop",) if entry.file == "heavy-results.yml" else catalog.LEADS
            assert (entry.start, entry.rerun) == (places, places), entry.file


def test_every_workflow_on_the_heavy_runner_of_a_branch_holds_its_slot() -> None:
    """Whatever shares the group `heavy-runner-<branch>` is an entry or one only a person starts, never both."""
    folder = ROOT / ".github" / "workflows"
    grouped = {path.name for path in folder.iterdir() if "group: heavy-runner-" in path.read_text(encoding="utf-8")}
    by_hand = set(catalog.BY_HAND[AGENT])
    assert grouped == {file for repo, file in pairs(catalog.HEAVY) if repo == AGENT} | by_hand
    assert not any(catalog.find(repo, file) for repo, files in catalog.BY_HAND.items() for file in files)


def test_the_other_workflows_are_those_a_session_may_start() -> None:
    assert pairs(catalog.ARTEFACT) == contract("allowed")
    assert pairs(catalog.LIGHT) == contract("light")
    assert pairs(catalog.LIGHT) == {(repo, file) for repo, files in light.LIGHT.items() for file in files}


def test_only_a_light_check_or_an_artefact_runs_on_a_pull_request_and_no_light_check_starts_elsewhere() -> None:
    for found in catalog.WORKFLOWS.values():
        for entry in found:
            assert (catalog.PULL in entry.start) == (entry.kind != catalog.HEAVY), entry
            if entry.kind != catalog.HEAVY:
                assert entry.start == (catalog.PULL,), entry
            assert entry.heavy == (entry.kind != catalog.LIGHT), entry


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


def test_the_hub_measures_the_branch_it_names() -> None:
    """`platform-hub-volume.yml` measures the branch it is started on and refuses an input that names another one
    (ADR-3794), so the hub, which starts it on the branch it names, is never refused."""
    assert dispatch_inputs("platform-hub-volume.yml")["ref"]["default"] == ""
    text = (ROOT / ".github/workflows/platform-hub-volume.yml").read_text(encoding="utf-8")
    assert "        if: inputs.ref != '' && inputs.ref != github.ref_name\n" in text
    entry = catalog.find(AGENT, "platform-hub-volume.yml")
    assert entry is not None
    assert dict(entry.inputs) == {"ref": "{branch}"}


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
        listed = {AGENT: (catalog.Workflow(file, catalog.HEAVY, catalog.LEADS, catalog.LEADS),)}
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
