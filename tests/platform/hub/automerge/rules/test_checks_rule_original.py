"""ADR-1153 decision 10: the light-check rule of every merge (`agent_runner.github.checks_rule`). Which checks are light
comes from the repository's trusted `.github/pr-guard.json`; the newest run of each on exactly the head decides. Since
WP-29c the pre-check of `github.merge` no longer calls it (the hub judges the light checks, `test_merge_reviews.py`);
its last caller was the device's auto-merge attempt, which WP-29a (#1938) removed; the module is kept as the frozen
copy `checks_rule_original`, the reference of `test_light_parity.py`, and tested here.

Red on the old state: the module did not exist, and `github.merge` with the default criteria read no check at all."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import merge
from agent_runner.github.client import GitHubError
from agent_runner.operations.settings import WorkgroupSettings
from tests.platform.hub.automerge.rules import checks_rule_original as checks_rule

REPO = "DFXswiss/agent"
HEAD = "a" * 40
PR_CHECK = ".github/workflows/platform-pr-check.yml"
STATIC = ".github/workflows/platform-static.yml"
TRUSTED: dict[str, Any] = json.loads((Path(__file__).parents[5] / ".github" / "pr-guard.json").read_text("utf-8"))
"""This repository's own trusted file: the source of its light checks."""


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data


class Client:
    """GitHub as the rule reads it: the pull request, the trusted file, the head's workflow runs and check runs."""

    def __init__(self, config: Any, workflows: list[dict[str, Any]], runs: list[dict[str, Any]]) -> None:
        self.config = config
        self.workflows = workflows
        self.runs = runs
        self.asked: list[str] = []

    async def request(self, method: str, path: str, **_: Any) -> Answer:
        self.asked.append(path)
        if path.endswith("/pulls/7"):
            base = {"ref": "develop", "repo": {"full_name": REPO, "default_branch": "develop"}}
            return Answer({"base": base, "labels": []})
        if path.endswith("/contents/.github/pr-guard.json"):
            if self.config is None:
                raise GitHubError("not_found", status=404)
            text = self.config if isinstance(self.config, str) else json.dumps(self.config)
            return Answer({"content": base64.b64encode(text.encode()).decode()})
        raise GitHubError("not_found", status=404)

    async def items(self, path: str, *, query: Any = None, **_: Any) -> list[Any]:
        self.asked.append(path)
        if path.endswith("/actions/runs"):
            assert query == {"head_sha": HEAD}
            return self.workflows
        assert path.endswith(f"/commits/{HEAD}/check-runs")
        assert query == {"filter": "all"}
        return self.runs


def wf(path: str, conclusion: str | None, ident: int, event: str = "workflow_dispatch") -> dict[str, Any]:
    status = "completed" if conclusion else "in_progress"
    created = f"2026-12-14T10:00:{ident:02d}Z"
    found = {"id": ident, "path": path, "status": status, "conclusion": conclusion}
    return {**found, "created_at": created, "event": event}


def cr(name: str, conclusion: str | None, ident: int) -> dict[str, Any]:
    status = "completed" if conclusion else "in_progress"
    return {"id": ident, "name": name, "status": status, "conclusion": conclusion}


CODES: list[str] = []
"""The operation error codes of the refusals (`Refused`): always `rights_denied`."""


class Refused(Exception):
    def __init__(self, code: str, *, message: str = "") -> None:
        super().__init__(message)
        CODES.append(code)


def judged(config: Any, workflows: list[dict[str, Any]], runs: list[dict[str, Any]]) -> str:
    """The refusal message of the rule, empty when it lets the head merge."""
    client = Client(config, workflows, runs)
    try:
        asyncio.run(checks_rule.refusal(client, REPO, 7, head=HEAD, failure=Refused))  # type: ignore[arg-type]
    except Refused as refused:
        found = str(refused)
    else:
        found = ""
    assert set(CODES) <= {"rights_denied"}
    return found


def test_the_light_checks_come_from_the_trusted_file() -> None:
    """`check` of `platform-pr-check` and `static` of `platform-static` are both required (`lifecycle`, ADR-1921): the
    release gate judges both, so the develop merge gate requires both; this repository's own file names exactly these
    and leaves no light workflow that only counts once it ran."""
    found = checks_rule.light_of(TRUSTED, "develop", frozenset())
    assert found == checks_rule.Light((PR_CHECK, STATIC), ("check", "static"), ())
    assert not checks_rule.light_of({"schema": "pr-guard/v1"}, "develop", frozenset()).known()


GREEN = (
    [wf(PR_CHECK, "success", 1), wf(STATIC, "success", 2)],
    [cr("check", "success", 3), cr("static", "success", 4)],
)
CHECK_ONLY = [wf(PR_CHECK, "success", 1)], [cr("check", "success", 3)]
"""The head #1892 and #1913 merged with (ADR-1921): `check` green, `static` never ran."""


@pytest.mark.parametrize(
    ("workflows", "runs", "code"),
    [
        (*GREEN, None),
        ([], [], "light_missing"),  # no light check ran on the head
        ([wf(PR_CHECK, "success", 1)], [], "light_missing"),  # the required check `check` has no run
        (GREEN[0], [cr("static", "success", 4)], "light_missing"),  # `check` has no check run
        # ADR-1921: `static` is required like `check` - missing, skipped, cancelled or running refuses
        (CHECK_ONLY[0], CHECK_ONLY[1], "light_missing"),
        (CHECK_ONLY[0], GREEN[1], "light_missing"),  # a check run alone is no workflow run of platform-static
        (GREEN[0], CHECK_ONLY[1], "light_missing"),  # a workflow run without the job `static`
        ([*CHECK_ONLY[0], wf(STATIC, "skipped", 2)], GREEN[1], "light_failed"),  # only skipped runs: no pass
        ([*CHECK_ONLY[0], wf(STATIC, "cancelled", 2)], GREEN[1], "light_failed"),
        ([*CHECK_ONLY[0], wf(STATIC, None, 2)], GREEN[1], "light_pending"),
        (GREEN[0], [*CHECK_ONLY[1], cr("static", None, 4)], "light_pending"),
        (GREEN[0], [*CHECK_ONLY[1], cr("static", "skipped", 4)], "light_failed"),
        (GREEN[0], [*CHECK_ONLY[1], cr("static", "cancelled", 4)], "light_failed"),
        ([*CHECK_ONLY[0], wf(STATIC, "failure", 2)], GREEN[1], "light_failed"),  # static failed
        ([wf(PR_CHECK, "failure", 1), wf(STATIC, "success", 2)], GREEN[1], "light_failed"),
        # a cancelled run a newer run of the same name replaced on the head is no result: the newest decides
        (
            [
                wf(PR_CHECK, "cancelled", 1),
                wf(STATIC, "cancelled", 2),
                wf(PR_CHECK, "success", 3),
                wf(STATIC, "success", 4),
            ],
            [
                cr("check", "cancelled", 5),
                cr("static", "cancelled", 6),
                cr("check", "success", 7),
                cr("static", "success", 8),
            ],
            None,
        ),
        ([*GREEN[0], wf(PR_CHECK, "cancelled", 3)], GREEN[1], "light_failed"),
        (GREEN[0], [*GREEN[1], cr("check", "cancelled", 6)], "light_failed"),
        (GREEN[0], [cr("check", "skipped", 5), cr("static", "success", 6)], "light_failed"),
        # a skipped workflow run checked nothing: the older run of that workflow that did work decides
        ([*GREEN[0], wf(PR_CHECK, "skipped", 3, "pull_request")], GREEN[1], None),
        ([*GREEN[0], wf(STATIC, "skipped", 3, "pull_request")], GREEN[1], None),
        ([wf(PR_CHECK, "failure", 1), wf(STATIC, "success", 2), wf(PR_CHECK, "skipped", 3)], GREEN[1], "light_failed"),
        ([wf(PR_CHECK, "skipped", 1), wf(STATIC, "success", 2)], GREEN[1], "light_failed"),  # only skipped runs
        # a release pull request: the push runs of its head commit are its light checks (ADR-957)
        ([wf(PR_CHECK, "success", 1, "push"), wf(STATIC, "success", 2, "push")], GREEN[1], None),
    ],
)
def test_the_newest_run_of_each_light_check_on_the_head_decides(
    workflows: list[dict[str, Any]], runs: list[dict[str, Any]], code: str | None
) -> None:
    found = judged(TRUSTED, workflows, runs)
    assert found.split(":", 1)[0] == ("" if code is None else f"checks_rule={code}"), found


def test_a_head_without_static_is_refused_and_named() -> None:
    """The incident of ADR-1921: a head with a green `check` and no run of `platform-static` is refused, and the refusal
    names both the workflow and the check."""
    found = judged(TRUSTED, *CHECK_ONLY)
    assert found == checks_rule.refusal_text("light_missing", [STATIC, "static"])


def test_a_refusal_names_the_checks_and_the_failure_comes_first() -> None:
    found = judged(TRUSTED, [wf(PR_CHECK, "success", 1), wf(STATIC, "failure", 2)], [])
    assert found == checks_rule.refusal_text("light_failed", [STATIC])
    assert STATIC in found
    assert "head_sha" in found


def test_a_repository_without_light_checks_and_a_file_out_of_form() -> None:
    assert not judged(None, [], [])  # no trusted file: no light checks known
    assert not judged({"schema": "pr-guard/v1", "a38": TRUSTED["a38"]}, [], [])
    assert judged("{", [], []).startswith("checks_rule=light_unreadable: ")


def test_the_merge_pre_check_reads_no_light_checks() -> None:
    """WP-29c (RG-03): the pre-check of `github.merge` judges no light checks, so with the default criteria it asks
    neither the head's check runs nor its workflow runs (a company account's App, ADR-681 section 2); the hub judges
    them."""
    reads = merge.gate_reads(WorkgroupSettings(frozenset(), (), False), None, REPO)
    assert not reads & {"checks", "actions"}
