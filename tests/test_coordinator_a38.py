from __future__ import annotations

from pathlib import Path

import pytest

from agent_cli.a38_review import (
    COMPLIANCE_PROMPT,
    parse_review_block,
    validate_declaration,
    validate_review_record,
    validate_visible,
)
from agent_cli.coordinator_a38 import (
    _render_review_comment,
    _run_cli,
    _second_review_request_note,
    review_session,
    validate_second_review_payload,
)
from agent_cli.coordinator_common import CoordinatorError
from agent_cli.coordinator_config import WorkerConfig
from agent_cli.coordinator_github import phase_formal_approve, phase_leave_draft
from agent_cli.runtime import Completed

pytestmark = pytest.mark.no_pg

HEAD = "a" * 40
TASK_ID = "11111111-1111-4111-8111-111111111111"


def test_dead_pr_open_unmerged_wrapper_is_removed() -> None:
    from agent_cli import coordinator_a38

    assert not hasattr(coordinator_a38, "pr_open_unmerged")


def second_payload(*, defects: int = 0, blocks_merge: bool = False) -> dict:
    return {
        "kind": "a38.second-review/v1",
        "task_id": TASK_ID,
        "head": HEAD,
        "defects": defects,
        "blocks_merge": blocks_merge,
        "findings": "A bounded finding." if defects else "",
        "lanes": [
            {
                "id": "conformity-b",
                "provider": "Vendor B",
                "model": "Reviewer Model 2",
                "model_number": "reviewer-model-2",
                "prompt": COMPLIANCE_PROMPT,
                "status": "complete",
                "result": "pass",
            },
            {
                "id": "logic-b",
                "provider": "Vendor B",
                "model": "Reviewer Model 2",
                "model_number": "reviewer-model-2",
                "prompt": COMPLIANCE_PROMPT,
                "status": "complete",
                "result": "pass",
            },
        ],
    }


def a38_worker(tmp_path: Path) -> WorkerConfig:
    return WorkerConfig(
        session_id="worker",
        review_session=None,
        workspace_root=tmp_path,
        repositories={},
        reply_logins=("human",),
        poll_seconds=30,
        lane_timeout=1800,
        check_timeout=600,
        a38=True,
        second_reviewers=("reviewer",),
    )


def test_second_review_schema_and_rendered_comment_pass_guard_validators() -> None:
    payload = validate_second_review_payload(second_payload())
    declaration = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "blocks_merge": False,
        "lanes": payload["lanes"],
    }
    task = {"change_summary_en": "The change is complete.", "change_summary_de": "Die Änderung ist vollständig."}
    body = _render_review_comment(task, declaration, rules_bound=True, reviewer="reviewer")
    assert validate_declaration(declaration, head=HEAD, markdown_only=False, rules_bound=True) == []
    assert validate_visible(body, 1) == []
    # the lanes name the review session, never the vendor or the model that ran it (ADR-657)
    published = parse_review_block(body)
    session = review_session(task, second=True)
    assert {(lane["provider"], lane["model"], lane["model_number"]) for lane in published["lanes"]} == {
        ("agent", f"Review session {session}", session)
    }
    assert validate_review_record(body, published, rules_bound=True) == []
    assert body.startswith(f"EN:\nSecond review with Review session {session}\n")
    assert "Second review by @reviewer." in body
    assert len(body) < 65_536


def _largest_accepted_second_review() -> dict:
    payload = second_payload(defects=1)
    findings_budget = 2_000
    prompt_room = (56_000 - findings_budget) // 4 - 2 - len(COMPLIANCE_PROMPT) - 1
    payload["findings"] = "f" * findings_budget
    for lane in payload["lanes"]:
        lane["prompt"] = COMPLIANCE_PROMPT + " " + "x" * prompt_room
    return payload


def test_largest_accepted_second_review_still_fits_one_comment() -> None:
    payload = validate_second_review_payload(_largest_accepted_second_review())
    declaration = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 1,
        "set_aside": "none",
        "blocks_merge": False,
        "lanes": payload["lanes"],
    }
    task = {
        "change_summary_en": "E" * 1_000 + ".",
        "change_summary_de": "D" * 1_000 + ".",
    }
    body = _render_review_comment(
        task, declaration, rules_bound=True, reviewer="r" * 39, findings=payload["findings"]
    )
    assert len(body) < 65_536


def test_second_review_schema_refuses_text_too_long_for_one_comment() -> None:
    payload = _largest_accepted_second_review()
    payload["lanes"][0]["prompt"] += "x"
    with pytest.raises(CoordinatorError, match="too long for one review comment"):
        validate_second_review_payload(payload)


def test_review_comment_size_check_reserves_the_activity_marker(monkeypatch) -> None:
    import uuid as uuid_module

    from agent_cli import coordinator_a38
    from agent_cli.github_act import _with_marker

    marker_id = str(uuid_module.uuid4())
    assert len(_with_marker("body", marker_id)) - len("body") == coordinator_a38.ACTIVITY_MARKER_LENGTH
    payload = validate_second_review_payload(second_payload())
    declaration = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "blocks_merge": False,
        "lanes": payload["lanes"],
    }
    task = {"change_summary_en": "The change is complete.", "change_summary_de": "Die Änderung ist vollständig."}
    size = len(_render_review_comment(task, declaration, rules_bound=True, reviewer="reviewer"))

    monkeypatch.setattr(coordinator_a38, "GITHUB_COMMENT_LIMIT", size + 30)
    with pytest.raises(CoordinatorError, match="must be shorter than"):
        _render_review_comment(task, declaration, rules_bound=True, reviewer="reviewer")
    monkeypatch.setattr(
        coordinator_a38, "GITHUB_COMMENT_LIMIT", size + coordinator_a38.ACTIVITY_MARKER_LENGTH + 1
    )
    _render_review_comment(task, declaration, rules_bound=True, reviewer="reviewer")


def test_review_comment_refuses_github_oversize_body() -> None:
    prompt = COMPLIANCE_PROMPT + " " + "x" * 17_000
    declaration = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [
            {
                "id": lane_id,
                "provider": "Vendor B",
                "model": "Reviewer Model",
                "model_number": "reviewer-model",
                "prompt": prompt,
                "status": "complete",
                "result": "pass",
            }
            for lane_id in ("conformity-a", "logic-a")
        ],
    }
    task = {
        "change_summary_en": "The change is complete.",
        "change_summary_de": "Die Änderung ist vollständig.",
    }

    with pytest.raises(CoordinatorError, match="shorter than 65536 characters"):
        _render_review_comment(task, declaration, rules_bound=True)


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda p: p.update({"blocks_merge": True}), "blocking defects"),
        (lambda p: p.update({"unknown": True}), "documented keys"),
        (lambda p: p["lanes"][1].update({"model": "Other model"}), "same model"),
        (
            lambda p: p.update({"defects": 0, "blocks_merge": False, "findings": "A real defect."}),
            "findings require defects >= 1",
        ),
        (
            lambda p: p["lanes"][0].update(
                {"prompt": p["lanes"][0]["prompt"] + " token ghp_" + "a" * 36}
            ),
            "conformity-b prompt contains secret-like text",
        ),
        (
            lambda p: p["lanes"][1].update(
                {"prompt": p["lanes"][1]["prompt"] + " See /Users/reviewer/checkout."}
            ),
            "logic-b prompt contains secret-like text or a private path",
        ),
        (
            lambda p: p["lanes"][1].update({"provider": "Bearer abcdefghijklmnop"}),
            "logic-b provider contains secret-like text",
        ),
    ],
)
def test_second_review_schema_refuses_invalid_results(mutate, reason) -> None:
    payload = second_payload()
    mutate(payload)
    with pytest.raises(CoordinatorError, match=reason):
        validate_second_review_payload(payload)


def test_a38_worker_refuses_formal_approve_and_leave_draft(tmp_path: Path) -> None:
    worker = a38_worker(tmp_path)
    with pytest.raises(CoordinatorError, match="never posts a formal APPROVE"):
        phase_formal_approve(None, worker, {}, None)  # type: ignore[arg-type]
    with pytest.raises(CoordinatorError, match="never leaves draft"):
        phase_leave_draft(None, worker, {}, None)  # type: ignore[arg-type]


def test_a38_cli_uses_worker_check_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    def fake_run(argv, **kwargs):  # noqa: ANN001
        captured["argv"] = argv
        captured.update(kwargs)
        return Completed(0, "", "")

    monkeypatch.setattr("agent_cli.coordinator_a38.run_bounded", fake_run)
    worker = a38_worker(tmp_path)
    result = _run_cli(["policy", "--file", "policy.json"], worker=worker, cwd=tmp_path)
    assert result.returncode == 0
    assert captured["timeout"] == worker.check_timeout
    assert captured["inherit_environment"] is False


def test_a38_report_policy_is_normalized_with_readme_only_omit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from agent_cli import coordinator_a38
    from agent_cli.a38 import _build_report_dict, _write_report

    head = "a" * 40
    base = "b" * 40
    raw = json.dumps(
        {
            "schema": "a38/v1",
            "standard": "A38",
            "documentation": "docs/a38.md",
            "mode": "enforce",
            "jobs": [
                {
                    "id": "unit",
                    "name": "Unit tests",
                    "command": "pytest",
                    "timeout_s": 60,
                    "workflow": ".github/workflows/ci.yml",
                    "job": "unit",
                }
            ],
            "exclusions": [],
            "readme_only": {"omit_jobs": ["unit"]},
        }
    )
    monkeypatch.setattr(
        coordinator_a38, "git", lambda *_a, **_k: Completed(0, raw, "")
    )
    result, policy = coordinator_a38._load_report_policy(None, None, None, ".", base)  # type: ignore[arg-type]
    assert result.stdout == raw
    assert policy["readme_only_omit"] == ["unit"]
    assert "readme_only" not in policy

    payload = _build_report_dict(
        repo="example/project",
        head=head,
        private=False,
        recorded_at="2026-11-01T00:00:00Z",
        required=["unit"],
        runs=[
            {
                "id": "unit",
                "name": "Unit tests",
                "command": "pytest",
                "result": "not_applicable",
                "exit_code": 0,
                "duration_s": 0,
                "timeout_s": 60,
            }
        ],
        base=base,
        changed_paths=["README.md"],
        omit_reason="README-only change set",
        readme_only=True,
    )
    path = tmp_path / "report.md"
    _write_report(
        path,
        payload,
        base_sha=base,
        changed_paths=["README.md"],
        omit_reason="README-only change set",
    )
    body = path.read_text(encoding="utf-8")
    coordinator_a38._validate_report_body(
        body,
        policy=policy,
        repo="example/project",
        head=head,
        base_sha=base,
        private=False,
        changed_paths=["README.md"],
    )
    # The raw manifest still says readme_only, which verify_report does not read.
    with pytest.raises(CoordinatorError, match="does not satisfy the current policy"):
        coordinator_a38._validate_report_body(
            body,
            policy=json.loads(raw),
            repo="example/project",
            head=head,
            base_sha=base,
            private=False,
            changed_paths=["README.md"],
        )


@pytest.mark.parametrize("manifest", ('{"jobs": []}', "not json"))
def test_a38_invalid_base_policy_raises(
    monkeypatch: pytest.MonkeyPatch, manifest: str
) -> None:
    from agent_cli import coordinator_a38

    monkeypatch.setattr(
        coordinator_a38, "git", lambda *_a, **_k: Completed(0, manifest, "")
    )
    with pytest.raises(CoordinatorError, match="A38 base policy is invalid"):
        coordinator_a38._load_report_policy(None, None, None, ".", "b" * 40)  # type: ignore[arg-type]


def test_second_review_request_note_is_bounded_for_long_repo_and_session() -> None:
    repo = "o/" + "r" * 98
    session_id = "s" * 64
    url = f"https://github.com/{repo}/pull/123"
    note = _second_review_request_note(url=url, session_id=session_id)
    assert len(repo) == 100
    assert len(session_id) == 64
    assert len(note) <= 1000
    assert url in note
    assert session_id in note
    assert "docs/issue-coordinator.md" in note

    oversized_url = url + "?context=" + "x" * 1200
    truncated = _second_review_request_note(url=oversized_url, session_id=session_id)
    assert len(truncated) == 1000
    assert oversized_url not in truncated
    assert "…" in truncated
    assert session_id in truncated
    assert "docs/issue-coordinator.md" in truncated
