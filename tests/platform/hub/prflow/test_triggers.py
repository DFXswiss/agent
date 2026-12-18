"""U-HUB-prflow triggers: the inventory of GitHub inputs with authority and their role in a migrated repository
(ADR-1661 section 2; `agent_hub.prflow.triggers`), without a database."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent_hub.prflow import triggers
from agent_hub.prflow.triggers import authority, classify_comment, classify_label, has_skip_marker

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github" / "workflows"
AUTHORITY_EVENTS = re.compile(
    r"^\s*-?\s*(issue_comment|pull_request_review|pull_request_review_comment|pull_request_target|repository_dispatch"
    r"|workflow_run|workflow_dispatch)\s*:?\s*$",
    re.MULTILINE,
)
LABEL_TYPES = re.compile(r"^\s*types\s*:.*\b(?:un)?labeled\b", re.MULTILINE)
MARKER = re.compile(r"<!--\s*((?:A38|DFX|PR-GUARD)[A-Z0-9:-]*:v[0-9]+)")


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


def test_every_workflow_with_an_authority_trigger_is_inventoried() -> None:
    """A workflow that a comment, a review, a label, a dispatch or another run starts is named by a trigger."""
    named = {place for trigger in triggers.TRIGGERS for place in trigger.where}
    label_named = set(triggers.BY_NAME["label:ci"].where)
    missing = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        place = f".github/workflows/{path.name}"
        if AUTHORITY_EVENTS.search(text) and place not in named:
            missing.append(path.name)
        if LABEL_TYPES.search(text) and place not in label_named:
            missing.append(f"{path.name} (label)")
    assert missing == []


def test_the_scan_finds_what_it_looks_for() -> None:
    """The patterns of the scan match the forms GitHub reads, so an empty result is no vacuous pass."""
    assert AUTHORITY_EVENTS.search("on:\n  workflow_dispatch:\n")
    assert AUTHORITY_EVENTS.search("on:\n  - issue_comment\n")
    assert LABEL_TYPES.search("  pull_request:\n    types: [opened, labeled]\n")
    assert not LABEL_TYPES.search("# there is no `labeled` trigger\n")


def test_every_marker_a_workflow_reads_is_inventoried() -> None:
    known = {
        trigger.name.split(":", 1)[1] for trigger in triggers.TRIGGERS if trigger.kind in {"evidence", "bot_record"}
    }
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for marker in MARKER.findall(path.read_text(encoding="utf-8")):
            assert marker.rstrip(":") in known or marker.split(" ")[0] in known, f"{path.name}: {marker}"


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


def test_no_trigger_has_no_authority() -> None:
    result = authority(classify_comment("hello"), migrated=True)
    assert result.explanation == "no_trigger"
    assert (result.acts, result.evidence, result.restricts) == (False, False, False)
