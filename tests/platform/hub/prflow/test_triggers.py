"""U-HUB-prflow triggers: the inventory of GitHub inputs with authority and their role in a migrated repository
(ADR-1661 section 2; `agent_hub.prflow.triggers`), without a database."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from agent_hub.prflow import triggers
from agent_hub.prflow.triggers import authority, classify_comment, classify_label, has_skip_marker

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github" / "workflows"
CLI = ROOT / "src" / "agent_cli"
EXEMPT_EVENTS = frozenset({"push", "merge_group", "workflow_call"})
"""Events that carry no authority of their own: a push runs the light checks of the pushed commit (a person without
write access cannot push), the merge queue is driven by the single merge executor, and a called workflow is started by
the workflow that calls it, which the scan reads itself. Every other event must be named by its `event:` trigger."""
LABEL_EVENT_TYPES = frozenset({"labeled", "unlabeled"})
MARKER = re.compile(r"<!--\s*((?:A38|DFX|PR-GUARD)[A-Z0-9:-]*:v[0-9]+)")


def workflow_events(text: str) -> dict[str, tuple[str, ...]]:
    """The events of a workflow's `on` with their `types`, in every form YAML and GitHub allow: a scalar, a flow or
    block sequence, or a mapping whose values are null, a scalar `types` or a list of them (inline or block).

    YAML 1.1 reads the key `on` as the boolean true, so both keys are looked up."""
    document = yaml.safe_load(text)
    if not isinstance(document, dict):
        return {}
    on = document.get("on", document.get(True))
    if isinstance(on, str):
        return {on: ()}
    if isinstance(on, list):
        return {str(name): () for name in on}
    if not isinstance(on, dict):
        return {}
    events: dict[str, tuple[str, ...]] = {}
    for name, config in on.items():
        types = config.get("types") if isinstance(config, dict) else None
        if isinstance(types, str):
            events[str(name)] = (types,)
        elif isinstance(types, list):
            events[str(name)] = tuple(str(item) for item in types)
        else:
            events[str(name)] = ()
    return events


def workflows() -> list[tuple[str, dict[str, tuple[str, ...]]]]:
    return [
        (f".github/workflows/{path.name}", workflow_events(path.read_text(encoding="utf-8")))
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
    ]


def test_every_trigger_names_existing_places() -> None:
    for trigger in triggers.TRIGGERS:
        for place in trigger.where:
            assert (ROOT / place).exists(), f"{trigger.name} names {place}, which does not exist"


def test_names_are_unique_and_kinds_match() -> None:
    names = [trigger.name for trigger in triggers.TRIGGERS]
    assert len(names) == len(set(names))
    for trigger in triggers.TRIGGERS:
        prefix = trigger.name.split(":", 1)[0]
        assert prefix in {"command", "label", "evidence", "bot", "commit", "event"}
        if trigger.kind == "evidence":
            assert trigger.migrated == "evidence"
        if trigger.kind in {"command", "bot_record", "commit_marker"}:
            assert trigger.migrated == "ignored", trigger.name


def test_every_event_of_every_workflow_is_inventoried() -> None:
    """Each event that starts a workflow is named by its `event:` trigger, and a label type by `label:ci`."""
    label_named = set(triggers.BY_NAME["label:ci"].where)
    missing = []
    for place, events in workflows():
        for name, types in events.items():
            trigger = triggers.BY_NAME.get(f"event:{name}")
            if name not in EXEMPT_EVENTS and (trigger is None or place not in trigger.where):
                missing.append(f"{place}: {name}")
            if LABEL_EVENT_TYPES & set(types) and place not in label_named:
                missing.append(f"{place}: {name} (label)")
    assert missing == []


def test_every_workflow_an_event_trigger_names_is_started_by_that_event() -> None:
    """The inventory names no workflow that its event does not start, so it cannot drift away from the files."""
    started = dict(workflows())
    for trigger in triggers.TRIGGERS:
        if trigger.kind != "event":
            continue
        event = trigger.name.split(":", 1)[1]
        for place in trigger.where:
            if place.startswith(".github/workflows/"):
                assert event in started[place], f"{trigger.name} names {place}"


def test_the_scan_finds_what_it_looks_for() -> None:
    """The parse of the scan reads every form GitHub reads, so an empty result is no vacuous pass."""
    assert workflow_events("on:\n  workflow_dispatch:\n") == {"workflow_dispatch": ()}
    assert workflow_events("on:\n  - issue_comment\n") == {"issue_comment": ()}
    assert workflow_events("on: issue_comment\n") == {"issue_comment": ()}
    assert workflow_events("on: [push, workflow_run]\n") == {"push": (), "workflow_run": ()}
    assert workflow_events("'on':\n  pull_request:\n    types: [opened, labeled]\n") == {
        "pull_request": ("opened", "labeled")
    }
    assert workflow_events("on:\n  pull_request:\n    types:\n      - opened\n      - labeled\n") == {
        "pull_request": ("opened", "labeled")
    }
    assert workflow_events("on:\n  issues:\n    types: unlabeled\n") == {"issues": ("unlabeled",)}
    assert workflow_events("on:\n  schedule:\n    - cron: '0 * * * *'\n") == {"schedule": ()}
    assert workflow_events("# there is no `labeled` trigger\non: push\n") == {"push": ()}
    assert workflow_events("name: no trigger\n") == {}
    assert workflow_events("- a list\n") == {}
    assert dict(workflows())[".github/workflows/ci-after-review-1.yml"]["issue_comment"] == ("created",)


def markers(paths: list[Path]) -> dict[str, str]:
    """Every record marker the files hold, with the first file that holds it."""
    found: dict[str, str] = {}
    for path in paths:
        for marker in MARKER.findall(path.read_text(encoding="utf-8")):
            found.setdefault(marker.rstrip(":"), str(path.relative_to(ROOT)))
    return found


def test_the_inventoried_records_match_the_markers_of_the_workflows_and_the_cli() -> None:
    """Every marker a workflow or `src/agent_cli` writes or reads is a trigger, and every record trigger is a marker
    one of them holds."""
    known = {
        trigger.name.split(":", 1)[1] for trigger in triggers.TRIGGERS if trigger.kind in {"evidence", "bot_record"}
    }
    found = markers(sorted(WORKFLOWS.glob("*.y*ml")) + sorted(CLI.rglob("*.py")))
    assert {marker: place for marker, place in found.items() if marker not in known} == {}
    assert known - set(found) == set()
    assert {"PR-GUARD:APPROVAL:v1", "PR-GUARD:CI-RESULT:v1", "A38-RELEASE-RECORD:v1"} <= set(found)


@pytest.mark.parametrize(
    ("body", "name"),
    [
        ("/agent-ci run " + "a" * 40, "command:/agent-ci"),
        ("Looks fine.\n  /agent-ci run " + "b" * 40 + " platform", "command:/agent-ci"),
        ("/merge now please", "command:unknown"),
        ("/approve", "command:unknown"),
        ("<!-- A38-REVIEW:v1 -->\n## First review with someone", "evidence:A38-REVIEW:v1"),
        ("<!-- DFX-LOCAL-CI:v1 -->", "evidence:DFX-LOCAL-CI:v1"),
        ("<!-- A38-RELEASE-RECORD:v1 {} -->", "evidence:A38-RELEASE-RECORD:v1"),
        ("<!-- A38-VISUAL-REVIEW:v1 -->", "evidence:A38-VISUAL-REVIEW:v1"),
        ("<!-- PR-GUARD:CI-AUTH:v1 -->", "bot:PR-GUARD:CI-AUTH:v1"),
        ("<!-- PR-GUARD:A38:v1 -->\n/agent-ci run " + "c" * 40, "bot:PR-GUARD:A38:v1"),
    ],
)
def test_classify_comment(body: str, name: str) -> None:
    classified = classify_comment(body)
    assert classified.trigger is not None
    assert classified.trigger.name == name


@pytest.mark.parametrize("body", ["plain text", "a path /usr/bin in a sentence", "", "<!-- unknown:v1 -->", "//x"])
def test_plain_comments_are_no_trigger(body: str) -> None:
    assert classify_comment(body).trigger is None


def test_an_oversized_body_is_truncated_and_never_acts() -> None:
    body = "/agent-ci run " + "a" * 40 + "\n" + "x" * triggers.MAX_SCAN_CHARS
    classified = classify_comment(body)
    assert classified.truncated
    assert not authority(classified, migrated=False).acts
    evidence = classify_comment("<!-- A38-REVIEW:v1 -->" + "y" * triggers.MAX_SCAN_CHARS)
    assert not authority(evidence, migrated=True).evidence


def test_a_marker_past_the_scanned_prefix_is_not_read() -> None:
    body = "x" * triggers.MAX_SCAN_CHARS + "<!-- A38-REVIEW:v1 -->"
    assert classify_comment(body).trigger is None


@pytest.mark.parametrize(
    ("label", "name"), [("ci", "label:ci"), (" CI ", "label:ci"), ("waits-for:alice", "label:waits-for")]
)
def test_classify_label(label: str, name: str) -> None:
    trigger = classify_label(label).trigger
    assert trigger is not None
    assert trigger.name == name


def test_other_labels_are_no_trigger() -> None:
    assert classify_label("bug").trigger is None
    assert classify_label("cid").trigger is None


@pytest.mark.parametrize(
    "message",
    ["fix [skip ci]", "x [CI SKIP]", "y [no ci]", "z [skip actions]", "w [actions skip]", "t\n\nskip-checks: true"],
)
def test_skip_markers(message: str) -> None:
    assert has_skip_marker(message)


def test_no_skip_marker() -> None:
    assert not has_skip_marker("skip the ci step in docs")


def test_migrated_commands_and_labels_grant_nothing() -> None:
    for body in ("/agent-ci run " + "a" * 40, "/merge"):
        result = authority(classify_comment(body), migrated=True)
        assert (result.acts, result.evidence, result.explanation) == (False, False, "command_without_authority")
    result = authority(classify_label("ci"), migrated=True)
    assert not result.acts
    assert not result.restricts


def test_migrated_evidence_counts_only_as_evidence() -> None:
    result = authority(classify_comment("<!-- A38-REVIEW:v1 -->"), migrated=True)
    assert (result.acts, result.evidence) == (False, True)


def test_holds_restrict_in_both_modes() -> None:
    for migrated in (False, True):
        result = authority(classify_label("waits-for:bob"), migrated=migrated)
        assert result.restricts
        assert not result.acts


def test_an_unknown_marker_of_a_known_family_falls_back_to_the_command_rule() -> None:
    assert classify_comment("<!-- A38-OTHER:v1 -->").trigger is None
    found = classify_comment("<!-- A38-OTHER:v1 -->\n/agent-ci run " + "a" * 40).trigger
    assert found is not None
    assert found.name == "command:/agent-ci"


def test_a_migrated_event_only_makes_the_hub_read_again() -> None:
    result = authority(triggers.Classified(triggers.BY_NAME["event:workflow_run"]), migrated=True)
    assert (result.acts, result.evidence, result.restricts, result.explanation) == (
        False,
        False,
        False,
        "hub_reads_again",
    )


def test_bot_records_carry_no_authority_once_migrated() -> None:
    result = authority(classify_comment("<!-- PR-GUARD:CI-AUTH:v1 -->"), migrated=True)
    assert (result.acts, result.evidence, result.restricts) == (False, False, False)


def test_records_holds_and_approvals_do_not_act_today() -> None:
    for name in ("bot:PR-GUARD:A38:v1", "label:waits-for", "event:pull_request_review", "command:unknown"):
        result = authority(triggers.Classified(triggers.BY_NAME[name]), migrated=False)
        assert not result.acts, name
    assert authority(classify_comment("<!-- PR-GUARD:CI-AUTH:v1 -->"), migrated=False).acts


def test_today_commands_still_act_while_not_migrated() -> None:
    assert authority(classify_comment("/agent-ci run " + "a" * 40), migrated=False).acts
    assert authority(classify_label("ci"), migrated=False).acts


def test_migrated_events_only_make_the_hub_read_again() -> None:
    for name in ("event:pull_request", "event:issue_comment", "event:workflow_dispatch", "event:schedule"):
        result = authority(triggers.Classified(triggers.BY_NAME[name]), migrated=True)
        assert (result.acts, result.evidence, result.restricts, result.explanation) == (
            False,
            False,
            False,
            "hub_reads_again",
        )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<!-- A38-UNKNOWN:v1 -->", None),
        ("<!-- PR-GUARD:INVENTED:v9 -->\n/agent-ci run " + "d" * 40, "command:/agent-ci"),
        ("<!-- DFX-OTHER:v2 -->\n/approve", "command:unknown"),
    ],
)
def test_a_marker_the_inventory_does_not_name_falls_back_to_the_command(body: str, expected: str | None) -> None:
    """The marker pattern matches, the inventory names no record of it: the body is read as text."""
    assert triggers._MARKER.search(body) is not None
    trigger = classify_comment(body).trigger
    assert (trigger.name if trigger is not None else None) == expected


@pytest.mark.parametrize(
    "name", ["PR-GUARD:APPROVAL:v1", "PR-GUARD:CI-CANCEL:v1", "PR-GUARD:CI-MANUAL:v1", "PR-GUARD:CI-RESULT:v1"]
)
def test_the_guards_reporting_records_do_not_act_today_and_grant_nothing_once_migrated(name: str) -> None:
    classified = classify_comment(f"<!-- {name} -->\nreport")
    assert classified.trigger is not None
    assert classified.trigger.name == f"bot:{name}"
    assert not authority(classified, migrated=False).acts
    assert authority(classified, migrated=True).explanation == "command_without_authority"


def test_no_trigger_has_no_authority() -> None:
    result = authority(classify_comment("hello"), migrated=True)
    assert result.explanation == "no_trigger"
    assert (result.acts, result.evidence, result.restricts) == (False, False, False)
