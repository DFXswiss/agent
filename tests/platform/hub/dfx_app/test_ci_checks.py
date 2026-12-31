"""U-HUB-dfx-app (ADR-4550): the check runs the App's operation `ci.checks` sends for the hub's CI controller, and
everything it refuses (`agent_hub.dfx_app.ci_checks`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.dfx_app import ci_checks, display

SHA = "a" * 40
APPROVAL = frozenset({"agent/approval"})
CHANGED: dict[str, Any] = {
    "name": "agent/checks",
    "status": "completed",
    "conclusion": "success",
    "completed_at": "2026-12-30T10:00:00Z",
    "details_url": "https://agent.invented.example/o/1/t/2?tab=ci",
    "external_id": "0123456789ab",
    "output": {"title": "agent/checks: passed", "summary": "[0123456789ab] passed in 0m01s"},
}
WAITS = {key: value for key, value in CHANGED.items() if key not in ("conclusion", "completed_at")}
CREATED: dict[str, Any] = {**WAITS, "status": "queued", "head_sha": SHA}


def without(body: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in keys}


@pytest.mark.parametrize("name", ["agent/ci", "agent/checks", "agent/format", "agent/lint-2_x"])
def test_it_sends_each_phase_of_a_check_of_the_controller(name: str) -> None:
    for body in (CREATED, {**CREATED, "status": "in_progress", "started_at": "2026-12-30T10:00:00Z"}):
        assert ci_checks.refusal("POST", {**body, "name": name}, APPROVAL) is None
    for conclusion in ("success", "failure", "cancelled"):
        assert ci_checks.refusal("PATCH", {**CHANGED, "name": name, "conclusion": conclusion}, APPROVAL) is None
    removed = ci_checks.refusal("PATCH", {**CHANGED, "name": name, "conclusion": "neutral"}, APPROVAL)
    assert removed == ("body_refused" if name == "agent/ci" else None)  # the aggregate is always a check of the head
    end = without({**CHANGED, "name": name, "conclusion": "cancelled"}, "external_id", "details_url")
    assert ci_checks.refusal("PATCH", end, APPROVAL) is None  # the end of one a device's controller left


FORGED = [
    ("agent/approval", "approval_forgery"),
    ("Agent/Approval", "approval_forgery"),
    (" agent/approval ", "approval_forgery"),
    ("agent/light-checks", "verdict_forgery"),
    ("agent/migrations", "verdict_forgery"),
    ("agent/hub", "verdict_forgery"),
    ("Agent/CI", "verdict_forgery"),
    ("agent/ci ", "verdict_forgery"),
    ("agent/ci\n", "verdict_forgery"),
    ("agent/", "verdict_forgery"),
    ("agent/a/b", "verdict_forgery"),
    ("agent/" + "a" * 41, "verdict_forgery"),
    ("ci", "verdict_forgery"),
    ("lint", "verdict_forgery"),
    ("", "verdict_forgery"),
    (None, "body_refused"),
    (7, "body_refused"),
    *((name, "verdict_forgery") for name in sorted(display.VERDICTS)),
]


@pytest.mark.parametrize(("name", "code"), FORGED, ids=[repr(name) for name, _code in FORGED])
@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_it_refuses_every_name_the_controller_does_not_report(method: str, name: Any, code: str) -> None:
    body = CREATED if method == "POST" else CHANGED
    assert ci_checks.refusal(method, {**body, "name": name}, APPROVAL) == code


def test_of_the_migrations_it_sends_only_the_end_without_a_verdict() -> None:
    end = without({**CHANGED, "name": "agent/migrations", "conclusion": "neutral"}, "external_id", "details_url")
    assert ci_checks.refusal("PATCH", end, APPROVAL) is None
    assert ci_checks.refusal("POST", {**CREATED, **end}, APPROVAL) == "verdict_forgery"
    for conclusion in ("success", "failure", "cancelled"):
        assert ci_checks.refusal("PATCH", {**end, "conclusion": conclusion}, APPROVAL) == "verdict_forgery"


def test_a_change_names_the_check_run_again() -> None:
    """Else a check run of another verdict, addressed by its ID, would keep its name and turn green."""
    assert ci_checks.refusal("PATCH", without(CHANGED, "name"), APPROVAL) == "body_refused"


@pytest.mark.parametrize(
    ("method", "body"),
    [
        ("POST", without(CREATED, "head_sha")),
        ("POST", without(CREATED, "external_id")),
        ("POST", without(CREATED, "details_url")),
        ("POST", {**CREATED, "head_sha": "develop"}),
        ("POST", {**CREATED, "conclusion": "success"}),  # it has not ended
        ("PATCH", {**CHANGED, "head_sha": SHA}),
        ("PATCH", without(CHANGED, "external_id")),  # a pass says under which definition
        ("PATCH", without({**CHANGED, "conclusion": "failure"}, "external_id")),
        ("PATCH", without(WAITS | {"status": "in_progress"}, "external_id")),
        ("PATCH", {**CHANGED, "external_id": "0123456789AB"}),
        ("PATCH", {**CHANGED, "external_id": 7}),
        ("PATCH", without({**CHANGED, "conclusion": "neutral"}, "external_id")),
        ("PATCH", {**CHANGED, "conclusion": "skipped"}),
        ("PATCH", without(CHANGED, "conclusion")),
        ("PATCH", {**CHANGED, "details_url": "http://agent.invented.example"}),
        ("PATCH", {**CHANGED, "actions": []}),
        ("PATCH", {**CHANGED, "output": {"title": "passed"}}),
        ("PATCH", {**CHANGED, "output": {**CHANGED["output"], "annotations": []}}),
        ("PATCH", None),
        ("PATCH", []),
    ],
)
def test_it_refuses_another_form(method: str, body: Any) -> None:
    assert ci_checks.refusal(method, body, APPROVAL) == "body_refused"


def test_the_display_and_the_controller_share_no_name() -> None:
    """`run.display` writes what is no verdict, `ci.checks` nothing but verdicts of the controller."""
    for name in ("agent/ci", "agent/checks", "agent/light-checks", "test", "agent/hub", *display.VERDICTS):
        shown = display.refusal("PATCH", {**CHANGED, "name": name}, APPROVAL) is None
        assert not (shown and ci_checks.reports(name)), name
