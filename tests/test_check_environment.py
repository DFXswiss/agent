"""Which environment the coordinator's worktree checks start from.

A check that runs locally starts from the allow-listed check environment; a
delegated check starts its trusted operator command with the coordinator's
environment. The child environment itself is covered in test_lane_process.py.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from driver_fixtures import install_recorded_slots
from test_coordinator import (
    _a38_policy_text,
    _check_phase_task,
    _delegate_check_worker,
    patch_execute_github,
)
from test_coordinator_support import make_session, make_worker, write_accounts

from agent_cli import coordinator_github, coordinator_runtime
from agent_cli.ai_accounts import LaneExecution
from agent_cli.coordinator_a38 import phase_tests as phase_a38_tests
from agent_cli.runtime import Completed
from agent_cli.store import Store


@pytest.fixture(autouse=True)
def _recorded_slots() -> None:
    install_recorded_slots()


@pytest.mark.parametrize("delegated", [False, True])
def test_repository_check_inherits_only_when_delegated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delegated: bool
) -> None:
    store = Store(tmp_path)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    worker = _delegate_check_worker(tmp_path, ["/operator/check"]) if delegated else make_worker(tmp_path)
    tid = "44444444-4444-4444-8444-444444444445"
    _check_phase_task(store, worker, worktree, tid)
    head = "a" * 40
    monkeypatch.setattr(coordinator_runtime, "verify_signed_clean_head", lambda *a: head)
    seen: dict[str, Any] = {}

    def fake_bounded(argv: list[str], **kwargs: Any) -> Completed:
        seen.update(kwargs)
        return Completed(1, "check failed", "")

    monkeypatch.setattr(coordinator_runtime, "run_bounded", fake_bounded)
    coordinator_runtime.phase_tests(store, worker, store.row("task", tid), lambda argv: Completed(0, "", ""))
    assert seen["inherit_environment"] is delegated
    assert seen["env"]["AGENT_COORDINATOR_SESSION"] == worker.session_id


@pytest.mark.no_pg
@pytest.mark.parametrize("delegated", [False, True])
def test_readiness_inherits_only_when_delegated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delegated: bool
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    worker = _delegate_check_worker(tmp_path, ["/operator/check"]) if delegated else make_worker(tmp_path)
    cfg = worker.repositories["example/project"]
    head = "a" * 40
    base = "b" * 40
    task = {
        "id": "55555555-5555-4555-8555-555555555558",
        "session_id": worker.session_id,
        "payload": {
            "coordinator": {
                "worktree": str(worktree),
                "head_sha": head,
                "source": {"repo": "example/project", "number": 7},
            }
        },
    }
    seen: dict[str, Any] = {}

    def fake_bounded(argv: list[str], **kwargs: Any) -> Completed:
        seen.update(kwargs)
        payload = {"head": head, "base": base, "contributing_ok": True, "deviation": {"declared": False}}
        return Completed(0, json.dumps(payload), "")

    monkeypatch.setattr(coordinator_github, "run_bounded", fake_bounded)
    coordinator_github._readiness_for_head(worker, task, cfg, head=head, base_sha=base)
    assert seen["inherit_environment"] is delegated
    assert seen["env"]["AGENT_COORDINATOR_HEAD"] == head


@pytest.mark.parametrize("delegated", [False, True])
def test_a38_precheck_inherits_only_when_delegated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delegated: bool
) -> None:
    store = Store(tmp_path)
    write_accounts(store.home)
    make_session(store, "worker-session", ["spine", "review-loop", "pr-review"])
    worker = replace(
        make_worker(tmp_path),
        review_session=None,
        a38=True,
        second_reviewers=("outside-reviewer",),
        check_execution=LaneExecution("delegate", ("/operator/check",)) if delegated else None,
    )
    patch_execute_github(monkeypatch)
    head = "a" * 40
    base = "b" * 40
    tid = "66666666-6666-4666-8666-666666666667"
    worktree = worker.workspace_root / tid
    worktree.mkdir()
    task = {
        "id": tid,
        "session_id": worker.session_id,
        "workflow": "implement",
        "state": "local-check",
        "models": {"first": "driver-a", "second": None},
        "payload": {
            "coordinator": {
                "phase": "tests",
                "head_sha": head,
                "worktree": str(worktree),
                "pr_number": 42,
                "source": {"repo": "example/project", "number": 7},
                "a38": {"enabled": True, "base_sha": base, "policy_revision": base},
            }
        },
    }
    store.write("task", "insert", tid, task)
    store.write(
        "checklist_item",
        "insert",
        "a38-env-local",
        {"id": "a38-env-local", "task_id": tid, "key": "local_check_pass", "status": "pending"},
    )
    monkeypatch.setattr("agent_cli.coordinator_a38.verify_signed_clean_head", lambda *a: head)
    monkeypatch.setattr(
        "agent_cli.coordinator_a38._pull_a38_context",
        lambda *a, **k: (base, ["src/app.py"], False, False),
    )
    monkeypatch.setattr(
        "agent_cli.coordinator_a38.scoped",
        lambda *a, **k: lambda argv: Completed(0, "false", ""),
    )
    monkeypatch.setattr("agent_cli.coordinator_a38.gh_json", lambda *a, **k: False)
    monkeypatch.setattr("agent_cli.coordinator_a38.ensure_draft", lambda *a, **k: [])
    seen: dict[str, Any] = {}

    def fake_precheck(argv: list[str], **kwargs: Any) -> Completed:
        seen.update(kwargs)
        return Completed(1, "precheck output", "")

    monkeypatch.setattr("agent_cli.coordinator_a38.run_bounded", fake_precheck)

    def fake_git(_store: Any, _worker: Any, _runner: Any, _worktree: Any, *parts: str) -> Completed:
        if parts[0] == "show":
            return Completed(0, _a38_policy_text(), "")
        if parts[0] == "rev-parse":
            return Completed(0, base + "\n", "")
        return Completed(0, "", "")

    monkeypatch.setattr("agent_cli.coordinator_a38.git", fake_git)
    lines = phase_a38_tests(store, worker, store.row("task", tid), lambda argv: Completed(0, "", ""))
    assert lines == [f"trusted precheck failed on {head[:7]}; routing to implementer"]
    assert seen["inherit_environment"] is delegated
    assert seen["env"]["AGENT_COORDINATOR_BASE"] == base
