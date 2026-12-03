"""ADR-552: a public target whose trusted pr-guard.json sets ``public_ci_on_github`` needs no author local-CI report;
its GitHub checks are the evidence and stay required. The waiver never releases a deployment environment, and a
private target or a missing key keeps the report gate."""

from __future__ import annotations

import copy
import dataclasses
import json

import pytest

from agent_cli import a38_guard
from agent_cli.a38_guard import PUBLIC_WAIVER, fetch_pull, reconcile_pull, still_waived
from agent_cli.pr_guard_config import PrGuardConfigError, load_pr_guard_config, public_ci_on_github
from test_a38_guard import REPO, FakeAPI, _pr_guard_config
from test_environment_approval import FakeEnvironmentApproval
from test_pr_lifecycle import LifecycleAPI
from test_workflow_approval import HEAD, PATH, FakeApproval

pytestmark = pytest.mark.no_pg

KEY = "public_ci_on_github"
LIFECYCLE = {
    "enabled": True,
    "auto_ready": False,
    "required_workflows": [".github/workflows/test.yml"],
    "ignored_workflows": [],
}


def _with_key(config: dict, value: object = True, *, lifecycle: dict | None = LIFECYCLE) -> dict:
    changed = copy.deepcopy(config)
    changed[KEY] = value
    if lifecycle is not None and "lifecycle" not in changed:
        changed["lifecycle"] = copy.deepcopy(lifecycle)
    return changed


# -- configuration ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [True, False])
def test_the_key_is_kept_as_a_boolean(value: bool) -> None:
    loaded = load_pr_guard_config(json.dumps(_with_key(_pr_guard_config(), value)))
    assert loaded[KEY] is value


@pytest.mark.parametrize("value", ["yes", 1, None, []])
def test_a_key_that_is_not_a_boolean_fails_closed(value: object) -> None:
    with pytest.raises(PrGuardConfigError, match=f"{KEY} must be boolean"):
        load_pr_guard_config(json.dumps(_with_key(_pr_guard_config(), value)))


@pytest.mark.parametrize(
    ("config", "on"),
    [
        (None, False),
        ({}, False),
        ({KEY: False, "lifecycle": LIFECYCLE}, False),
        ({KEY: "true", "lifecycle": LIFECYCLE}, False),
        ({KEY: True, "lifecycle": LIFECYCLE}, True),
        # never without a required check: no lifecycle, a disabled one, or one without required workflows
        ({KEY: True}, False),
        ({KEY: True, "lifecycle": "on"}, False),
        ({KEY: True, "lifecycle": {**LIFECYCLE, "enabled": False}}, False),
        ({KEY: True, "lifecycle": {**LIFECYCLE, "required_workflows": []}}, False),
    ],
)
def test_public_ci_on_github(config: dict | None, on: bool) -> None:
    assert public_ci_on_github(config) is on


# -- the report gate ----------------------------------------------------------------------------------------------------


@pytest.fixture
def key_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's view of the key without the lifecycle condition (that condition is `test_public_ci_on_github`):
    the fakes of the approvals implement no lifecycle."""
    monkeypatch.setattr(a38_guard, "public_ci_on_github", lambda config: isinstance(config, dict) and config.get(KEY) is True)


def test_a_public_target_with_the_key_passes_without_a_report() -> None:
    fake = LifecycleAPI()
    fake.comments.clear()  # no author report
    fake.config[KEY] = True  # with the lifecycle of the fake, which requires test.yml
    fake.set_pr_guard_config(fake.config)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.ok
    assert result.status == "pass"
    assert (result.write_ready, result.write_ready_reason) == (True, PUBLIC_WAIVER)
    assert result.state_for_status == "success"
    assert result.description == "pass: public repository; GitHub checks are the evidence"
    body = " ".join(result.comment_body.split())
    assert "the repository is public; its GitHub checks are the evidence and stay required." in body
    assert "weil das Repository öffentlich ist" in body
    assert "no author local-CI report for a public repository" in body


@pytest.mark.parametrize(
    ("private", "config"),
    [(False, "none"), (False, "key without required checks")],
)
def test_a_missing_key_or_one_without_required_checks_keeps_the_report_gate(private: bool, config: str) -> None:
    assert_report_gate(private, _pr_guard_config() if config == "none" else _with_key(_pr_guard_config(), lifecycle=None))


@pytest.mark.usefixtures("key_alone")
def test_a_private_target_keeps_the_report_gate() -> None:
    assert_report_gate(True, _with_key(_pr_guard_config(), lifecycle=None))


def assert_report_gate(private: bool, config: dict) -> None:
    fake = FakeAPI()
    fake.pull["base"]["repo"]["private"] = private
    fake.set_pr_guard_config(config)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert not result.ok
    assert result.status == "fail"
    assert result.write_ready_reason != PUBLIC_WAIVER
    assert "no author local-CI report comment on this pull request" in result.reasons


def test_still_waived_holds_only_for_the_public_waiver_of_a_public_target() -> None:
    fake = FakeAPI()
    public = fetch_pull(fake.api(), REPO, 1)
    private = dataclasses.replace(public, private=True)
    assert still_waived(PUBLIC_WAIVER, public) is True
    assert still_waived(PUBLIC_WAIVER, private) is False
    assert still_waived("markdown-only change set", public) is False
    assert still_waived("author has write", public) is False


# -- approvals ----------------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("key_alone")
def test_held_fork_runs_of_a_public_target_are_approved_after_the_reviews_without_a_report() -> None:
    fake = FakeApproval()
    fake.comments.clear()
    fake.set_pr_guard_config(_with_key(fake.config, lifecycle=None))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.review_ok is True
    assert result.report_gate_ok is True
    assert result.write_ready_reason == PUBLIC_WAIVER
    assert result.workflow_approvals == [{"run_id": 101, "workflow": PATH, "head": HEAD, "status": "approved"}]
    assert fake.posts == [101]


@pytest.mark.usefixtures("key_alone")
def test_the_public_waiver_never_releases_a_deployment_environment() -> None:
    fake = FakeEnvironmentApproval()
    fake.comments.clear()
    fake.set_pr_guard_config(_with_key(fake.config, lifecycle=None))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.ok
    assert result.write_ready_reason == PUBLIC_WAIVER
    assert result.environment_approvals == []
    assert fake.pending_posts == []
