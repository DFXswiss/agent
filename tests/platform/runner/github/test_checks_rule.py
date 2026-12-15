"""ADR-1153 decision 10: the light-check rule of every merge (`agent_runner.github.checks_rule`). Which checks are light
comes from the repository's trusted `.github/pr-guard.json`; the newest run of each on exactly the head decides. The
merge through the operation pipeline is proved in `test_merge_reviews.py`, auto-merge in `test_automerge.py`.

Red on the old state: the module did not exist, and `github.merge` with the default criteria read no check at all."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import checks_rule, merge
from agent_runner.github.client import GitHubError
from agent_runner.operations.settings import WorkgroupSettings

REPO = "DFXswiss/agent"
HEAD = "a" * 40
PR_CHECK = ".github/workflows/platform-pr-check.yml"
STATIC = ".github/workflows/platform-static.yml"
TRUSTED: dict[str, Any] = json.loads((Path(__file__).parents[4] / ".github" / "pr-guard.json").read_text("utf-8"))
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
    """`check` of `platform-pr-check` is required (`lifecycle`), `platform-static` is judged when it ran
    (`workflow_approval`); this repository's own file names exactly these."""
    found = checks_rule.light_of(TRUSTED, "develop", frozenset())
    assert found == checks_rule.Light((PR_CHECK,), ("check",), (STATIC,))
    assert not checks_rule.light_of({"schema": "pr-guard/v1"}, "develop", frozenset()).known()


GREEN = [wf(PR_CHECK, "success", 1)], [cr("check", "success", 2)]


@pytest.mark.parametrize(
    ("workflows", "runs", "code"),
    [
        (*GREEN, None),
        ([], [], "light_missing"),  # no light check ran on the head
        ([wf(PR_CHECK, "success", 1)], [], "light_missing"),  # the required check `check` has no run
        ([wf(STATIC, "success", 1)], [cr("check", "success", 2)], "light_missing"),
        ([*GREEN[0], wf(STATIC, "failure", 3)], GREEN[1], "light_failed"),  # static failed
        ([*GREEN[0], wf(STATIC, None, 3)], GREEN[1], "light_pending"),
        ([*GREEN[0], wf(STATIC, "success", 3)], GREEN[1], None),
        ([wf(PR_CHECK, "failure", 1)], [cr("check", "failure", 2)], "light_failed"),
        # a cancelled run a newer run of the same name replaced on the head is no result: the newest decides
        (
            [
                wf(PR_CHECK, "cancelled", 1),
                wf(STATIC, "cancelled", 2),
                wf(PR_CHECK, "success", 3),
                wf(STATIC, "success", 4),
            ],
            [cr("check", "cancelled", 5), cr("check", "success", 6)],
            None,
        ),
        ([wf(PR_CHECK, "success", 1), wf(PR_CHECK, "cancelled", 3)], GREEN[1], "light_failed"),
        (GREEN[0], [cr("check", "success", 5), cr("check", "cancelled", 6)], "light_failed"),
        (GREEN[0], [cr("check", "skipped", 5)], "light_failed"),
        # a skipped workflow run checked nothing: the older run of that workflow that did work decides
        ([*GREEN[0], wf(PR_CHECK, "skipped", 3, "pull_request")], GREEN[1], None),
        ([wf(PR_CHECK, "failure", 1), wf(PR_CHECK, "skipped", 3, "pull_request")], GREEN[1], "light_failed"),
        ([wf(PR_CHECK, "skipped", 1)], GREEN[1], "light_failed"),  # only skipped runs: no pass
        # a release pull request: the push runs of its head commit are its light checks (ADR-957)
        ([wf(PR_CHECK, "success", 1, "push"), wf(STATIC, "success", 2, "push")], GREEN[1], None),
    ],
)
def test_the_newest_run_of_each_light_check_on_the_head_decides(
    workflows: list[dict[str, Any]], runs: list[dict[str, Any]], code: str | None
) -> None:
    found = judged(TRUSTED, workflows, runs)
    assert found.split(":", 1)[0] == ("" if code is None else f"checks_rule={code}"), found


def test_a_refusal_names_the_checks_and_the_failure_comes_first() -> None:
    found = judged(TRUSTED, [wf(STATIC, "failure", 1)], [])
    assert found == checks_rule.refusal_text("light_failed", [STATIC])
    assert STATIC in found
    assert "head_sha" in found


def test_a_repository_without_light_checks_and_a_file_out_of_form() -> None:
    assert not judged(None, [], [])  # no trusted file: no light checks known
    assert not judged({"schema": "pr-guard/v1", "a38": TRUSTED["a38"]}, [], [])
    assert judged("{", [], []).startswith("checks_rule=light_unreadable: ")


def test_the_merge_reads_what_the_rule_needs() -> None:
    """Every merge reads the head's check runs and workflow runs (a company account's App, ADR-681 section 2)."""
    reads = merge.gate_reads(WorkgroupSettings(frozenset(), (), False), None, REPO)
    assert reads >= merge.LIGHT_READS
