"""Every check of the agent tool that reads a full object id, driven through each branch.

The checks below take the 40 hex digits of a SHA-1 repository and the 64 of a
SHA-256 repository (`agent_cli.object_ids`). Changing them for SHA-256 made each
of these functions a changed function, so each is covered here completely,
line and branch: the 64-digit form where it matters, and every refusal of the
function with an input that reaches it.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_cli import a38, a38_guard, a38_review, conflict_mandate, conflict_mandate_git, conflict_mandate_github
from agent_cli import conflict_mandate_state, coordinator_a38, local_ci, main, object_ids
from agent_cli.a38 import A38Error
from agent_cli.a38_guard import GitHubApi, GuardError, _reconcile_workflow_run, _required_tree_sha
from agent_cli.a38_job_adapters.common import JobError, require_full_commit
from agent_cli.coordinator_a38 import validate_second_review_payload
from agent_cli.coordinator_common import CoordinatorError
from agent_cli.github_accounts import GitHubHttpsRemoteError, _network_remote_targets
from agent_cli.runtime import Completed
from agent_cli.store import Store
from test_a38 import _policy_dict, _report_comment, _run_payload
from test_cli import _last_agent_id, _last_task_id, run
from test_coordinator_a38 import second_payload

SHA1 = "a" * 40
SHA256 = "c" * 64


def _completed(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], returncode, stdout, stderr)


# -- a38 -------------------------------------------------------------------------------------------------------------


def test_verify_report_refuses_each_expected_value_before_reading_the_report() -> None:
    comment = _report_comment(head=SHA256)
    policy = _policy_dict()
    broken = a38.verify_report(comment, {}, repo="example/app", head=SHA256, private=True)
    assert broken["ok"] is False and broken["reasons"]
    assert a38.verify_report(comment, policy, repo="no-slash", head=SHA256, private=True)["reasons"] == [
        "expected repo must be owner/name"
    ]
    assert a38.verify_report(comment, policy, repo="example/app", head="c" * 63, private=True)["reasons"] == [
        "expected head must be a 40- or 64-character lowercase hex SHA"
    ]
    not_bool: Any = "yes"
    assert a38.verify_report(comment, policy, repo="example/app", head=SHA256, private=not_bool)["reasons"] == [
        "expected private must be a boolean"
    ]
    assert a38.verify_report(comment, policy, repo="example/app", head=SHA256, private=True) == {
        "ok": True,
        "status": "pass",
        "reasons": [],
    }
    other = a38.verify_report(comment, policy, repo="example/other", head=SHA256, private=True)
    assert "repo does not match expected" in other["reasons"]


@pytest.mark.parametrize(("duration", "reason"), [(math.inf, "not finite"), (-1.0, "negative")])
def test_verify_report_refuses_a_duration_the_parser_would_not_give(
    monkeypatch: pytest.MonkeyPatch, duration: float, reason: str
) -> None:
    """`parse_comment` refuses both; `verify_report` still checks them on what it is given."""
    report = local_ci.parse_comment(_report_comment(head=SHA256))
    odd = replace(report, runs=(replace(report.runs[0], duration_s=duration),))
    monkeypatch.setattr(a38, "parse_comment", lambda _comment: odd)
    verdict = a38.verify_report("x", _policy_dict(), repo="example/app", head=SHA256, private=True)
    assert any(reason in item for item in verdict["reasons"])


def test_head_and_base_of_a_run_are_full_ids_of_either_format(tmp_path: Path) -> None:
    assert a38._head_sha(tmp_path, run=lambda *_: _completed(SHA256 + "\n")) == SHA256
    with pytest.raises(A38Error, match="boom"):
        a38._head_sha(tmp_path, run=lambda *_: _completed("", 1, "boom"))
    with pytest.raises(A38Error, match="40- or 64-character"):
        a38._head_sha(tmp_path, run=lambda *_: _completed("c" * 63))
    assert a38._ensure_commit_exists(tmp_path, SHA256, run=lambda *_: _completed(SHA256)) == SHA256
    with pytest.raises(A38Error, match="40- or 64-character"):
        a38._ensure_commit_exists(tmp_path, "c" * 41, run=lambda *_: _completed(SHA256))
    with pytest.raises(A38Error, match="not an existing commit"):
        a38._ensure_commit_exists(tmp_path, SHA256, run=lambda *_: _completed("", 128))
    with pytest.raises(A38Error, match="did not resolve"):
        a38._ensure_commit_exists(tmp_path, SHA256, run=lambda *_: _completed("tree"))


def test_a_sha_line_names_exactly_one_whole_id() -> None:
    assert a38._sha_line_ok(f"Head: {SHA256}", SHA256)
    assert not a38._sha_line_ok(f"Head: {SHA256} and {SHA1}", SHA256)
    assert not a38._sha_line_ok(f"Head: {SHA256}", SHA1)  # never the first 40 digits of a longer id


def test_a_local_ci_revision_that_git_cannot_report_or_bind_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "agent"
    module = root / "src" / "agent_cli" / "a38.py"
    module.parent.mkdir(parents=True)
    module.write_text("")
    (root / ".git").mkdir()
    monkeypatch.setattr(a38, "_is_git_checkout", lambda _path: True)
    answers: list[Any] = []

    def git(_root: Path, *_parts: str, run: Any) -> subprocess.CompletedProcess[str]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(a38, "_git", git)
    monkeypatch.setattr(a38, "_package_matches_revision", lambda *_args, **_kw: True)
    for first in (_completed("", 1), _completed("c" * 63)):
        answers[:] = [first]
        assert a38.local_ci_revision({}, module_file=module) == (None, root.resolve())
    answers[:] = [_completed(SHA256), OSError("gone")]
    assert a38.local_ci_revision({}, module_file=module) == (None, root.resolve())
    answers[:] = [_completed(SHA256), _completed(SHA256)]
    assert a38.local_ci_revision({}, module_file=module) == (SHA256, root.resolve())


def test_every_installed_pin_is_named_when_there_are_several(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    workflow = tmp_path / a38.GUARD_WORKFLOW_PATH
    workflow.parent.mkdir(parents=True)
    workflow.write_text("")
    pins = [SHA1, "b" * 40]
    monkeypatch.setattr(a38, "guard_action_pins", lambda _path: pins)
    monkeypatch.setattr(a38, "local_ci_revision", lambda _env: (SHA256, tmp_path))
    monkeypatch.setattr(a38, "_ancestry_is_trustworthy", lambda *_args, **_kw: True)
    monkeypatch.setattr(a38, "_git", lambda *_args, **_kw: _completed())
    message = a38.ensure_local_ci_cli_satisfies_pin(tmp_path, env={})
    assert message == f"local CI CLI {SHA256} satisfies every guard revision installed by this repository ({SHA1}, {'b' * 40})"


# -- local CI report -------------------------------------------------------------------------------------------------


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": local_ci.SCHEMA_ID,
        "repo": "example/app",
        "head": SHA256,
        "private": True,
        "recorded_at": "2026-12-04T08:00:00Z",
        "required": ["unit"],
        "runs": [_run_payload()],
    }
    payload.update(overrides)
    return payload


def _v2(**overrides: Any) -> dict[str, Any]:
    base = {
        "schema": local_ci.SCHEMA_V2,
        "base": SHA256,
        "policy": {"path": local_ci.POLICY_PATH, "sha": SHA256},
        "changed_paths": {"count": 2, "all_markdown": False},
        "omitted": None,
    }
    base.update(overrides)
    return _payload(**base)


def test_a_local_ci_payload_of_a_sha256_repository_is_read() -> None:
    assert local_ci.parse_payload(_payload()).head == SHA256
    report = local_ci.parse_payload(_v2(changed_paths=None))
    assert (report.base, report.policy_sha, report.changed_count) == (SHA256, SHA256, None)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({k: v for k, v in _payload().items() if k != "schema"}, "missing keys: schema"),
        (_payload(schema="dfx-local-ci/v9"), "schema must be"),
        (_payload(repo="app"), "repo must be owner/name"),
        (_payload(head="c" * 63), "40- or 64-character"),
        (_payload(recorded_at="2026-12-04"), "recorded_at must be"),
        (_payload(required="unit"), "required must be an array"),
        (_payload(required=["Unit"]), "is not kebab-case"),
        (_payload(required=["unit", "unit"]), "is duplicated"),
        (_payload(runs="x"), "runs must be an array"),
        (_payload(runs=["x"]), r"runs\[0\] must be an object"),
        (_payload(runs=[_run_payload(ident="Unit")]), "is not kebab-case"),
        (_payload(runs=[_run_payload(ident="other")]), "is not in required"),
        (_payload(runs=[_run_payload(), _run_payload()]), "is duplicated"),
        (_payload(runs=[_run_payload(result="ok")]), "result must be"),
        (_payload(runs=[_run_payload(duration_s=-1)]), "duration_s must be >= 0"),
        (_payload(runs=[_run_payload(timeout_s=0)]), "timeout_s must be > 0"),
        (_v2(base="c" * 63), "base must be a 40- or 64-character"),
        (_v2(policy="x"), "policy must be an object"),
        (_v2(policy={"path": "a38.json", "sha": SHA256}), "policy.path must be"),
        (_v2(policy={"path": local_ci.POLICY_PATH, "sha": SHA1}), "policy.sha must equal base"),
        (_v2(changed_paths=[]), "changed_paths must be an object or null"),
        (_v2(changed_paths={"count": -1, "all_markdown": False}), "count must be >= 0"),
        (_v2(changed_paths={"count": 0, "all_markdown": True}), "requires a positive count"),
    ],
)
def test_a_local_ci_payload_is_refused_for_each_broken_field(payload: dict[str, Any], message: str) -> None:
    with pytest.raises(local_ci.LocalCiError, match=message):
        local_ci.parse_payload(payload)


def test_evaluate_checks_the_expected_head_of_either_format() -> None:
    report = local_ci.parse_payload(_payload())
    assert local_ci.evaluate(report, expect_head=SHA256).status == "pass"
    wrong = local_ci.evaluate(report, expect_head="c" * 63)
    assert wrong.reasons == ("expect_head is not a 40- or 64-character hex SHA",)
    public = replace(report, private=False)
    assert local_ci.evaluate(public, expect_head=SHA1).reasons == ("head does not match expect_head",)
    assert local_ci.evaluate(public).status == "not_applicable"
    assert local_ci.evaluate(report, require_ids=frozenset({"unit"})).status == "pass"
    assert local_ci.evaluate(report, require_ids=frozenset({"unit", "lint"})).reasons == ("required missing ids: lint",)
    assert local_ci.evaluate(report, require_ids=frozenset()).reasons == ("required extra ids: unit",)
    assert local_ci.evaluate(replace(report, runs=())).reasons == ("unit: missing run",)


# -- review declarations -------------------------------------------------------------------------------------------


def test_a_review_declaration_names_a_full_head_of_either_format() -> None:
    assert a38_review.validate_declaration([], head=SHA256, markdown_only=False) == [  # type: ignore[arg-type]
        "review declaration is not an object"
    ]
    reasons = a38_review.validate_declaration(
        {"schema": "x", "head": "c" * 63, "passes": 0, "lanes": "x"}, head=SHA256, markdown_only=False
    )
    for expected in (
        "review schema is not a38-review/v1 or a38-review/v2",
        "review head is not a 40- or 64-hex SHA",
        "review passes must be an integer >= 1",
        "review lanes missing",
    ):
        assert expected in reasons
    v2 = a38_review.validate_declaration(
        {"schema": "a38-review/v2", "head": SHA256, "passes": 1, "lanes": []}, head="not-a-sha", markdown_only=False
    )
    assert "review set aside missing" in v2
    assert a38_review.WRONG_HEAD_REASON in v2


def test_a_review_line_names_exactly_one_whole_id() -> None:
    assert a38_review._one_sha(f"Head: `{SHA256}`", SHA256)
    assert not a38_review._one_sha(f"Head: `{SHA256}`", None)
    assert not a38_review._one_sha(f"Head: `{SHA256}`", SHA1)
    block = '<!-- A38-REVIEW:v1 -->\n```json\n{"head": "%s"}\n```\n<!-- /A38-REVIEW:v1 -->'
    assert a38_review._declared_sha(block % SHA256) == SHA256
    assert a38_review._declared_sha(block % ("c" * 63)) is None


# -- conflict mandate ----------------------------------------------------------------------------------------------


def _pull(**overrides: Any) -> dict[str, Any]:
    pull: dict[str, Any] = {
        "state": "open",
        "head": {"ref": "feature", "sha": SHA256.upper(), "repo": {"full_name": "worker/project"}},
        "base": {"ref": "develop", "sha": SHA256},
        "mergeable": True,
    }
    pull.update(overrides)
    return pull


def test_the_fields_of_a_pull_request_of_a_sha256_repository_are_read() -> None:
    assert conflict_mandate._pull_fields(_pull()) == ("feature", SHA256, "worker/project", "develop", SHA256, True)
    head = _pull()["head"]
    for pull, error in (
        (_pull(state="closed"), conflict_mandate._Blocker),
        (_pull(state="draft"), conflict_mandate_github.ConflictTransientError),
        (_pull(head="x"), conflict_mandate_github.ConflictTransientError),
        (_pull(head={"ref": "feature", "sha": SHA256}), conflict_mandate_github.ConflictTransientError),
        (_pull(head={**head, "repo": None}), conflict_mandate._Blocker),
        (_pull(head={**head, "ref": ""}), conflict_mandate_github.ConflictTransientError),
        (_pull(head={**head, "sha": "c" * 63}), conflict_mandate_github.ConflictTransientError),
        (_pull(mergeable="yes"), conflict_mandate_github.ConflictTransientError),
    ):
        with pytest.raises(error):
            conflict_mandate._pull_fields(pull)


def test_git_answers_of_the_conflict_worker_are_full_ids_of_either_format() -> None:
    def runner(stdout: str) -> Any:
        return lambda _argv: Completed(0, stdout, "")

    assert conflict_mandate_git.rev_parse(runner(SHA256 + "\n"), "/work", "HEAD") == SHA256
    with pytest.raises(CoordinatorError, match="cannot read HEAD"):
        conflict_mandate_git.rev_parse(runner("c" * 63), "/work", "HEAD")
    assert conflict_mandate_git.range_commits(runner(f"{SHA256}\n{SHA1}\n"), "/work", base="develop") == [SHA256, SHA1]
    with pytest.raises(CoordinatorError, match="replayed commit list"):
        conflict_mandate_git.range_commits(runner("c" * 63), "/work", base="develop")
    with pytest.raises(CoordinatorError, match="protected or invalid head ref"):
        conflict_mandate_git.push_with_lease(runner(""), "/work", ref="develop", old_sha=SHA256, verified_sha=SHA256)
    calls: list[list[str]] = []

    def push(argv: list[str]) -> Completed:
        calls.append(argv)
        return Completed(0, "", "")

    conflict_mandate_git.push_with_lease(push, "/work", ref="feature", old_sha=SHA256, verified_sha=SHA256)
    assert f"{SHA256}:refs/heads/feature" in calls[0]


def test_github_answers_of_the_conflict_worker_are_checked_field_by_field() -> None:
    good = _pull()
    assert conflict_mandate_github._validate_pull(good, "pull request") is good
    for data in ([], _pull(head="x"), _pull(head={"ref": "feature", "sha": SHA256})):
        with pytest.raises(conflict_mandate_github.ConflictTransientError):
            conflict_mandate_github._validate_pull(data, "pull request")

    def answer(body: Any) -> Any:
        return lambda _argv: Completed(0, json.dumps(body), "")

    assert conflict_mandate_github.read_remote_head(answer({"object": {"sha": SHA256.upper()}}), "w/p", "f") == SHA256
    with pytest.raises(conflict_mandate_github.ConflictTransientError, match="did not return an object"):
        conflict_mandate_github.read_remote_head(answer([]), "w/p", "f")


def _state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "repo": "worker/project",
        "number": 7,
        "comment_id": 9,
        "created_at": "2026-12-04T08:00:00Z",
        "phase": "finished",
        "first_seen": "2026-12-04T08:00:00Z",
        "transient_start": None,
        "worker_session_id": "s",
        "worker_login": "worker",
        "updated_at": "2026-12-04T08:00:00Z",
        "observed_head": SHA256,
    }
    state.update(overrides)
    return state


def test_a_conflict_state_holds_full_ids_of_either_format(tmp_path: Path) -> None:
    path = tmp_path / "worker__project" / "pr-7-c9" / "state.json"
    conflict_mandate_state._validate_owned_state(path, _state())
    for broken in (
        _state(phase="checking", blocker=None),
        _state(updated_at="yesterday"),
        _state(observed_head="c" * 63),
        _state(conflict_stops=-1),
        _state(resolved_files=[1]),
        _state(blocker_facts=[["x"]]),
        _state(blocker_facts=[["x", 1]]),
    ):
        with pytest.raises(conflict_mandate_state.StateUnreadable):
            conflict_mandate_state._validate_owned_state(path, broken)


# -- small helpers ---------------------------------------------------------------------------------------------------


def test_small_helpers_take_full_ids_of_either_format() -> None:
    assert main._full_sha(f" {SHA256.upper()} ") == SHA256
    assert main._full_sha(7) is None
    assert main._full_sha("c" * 63) is None
    assert require_full_commit(SHA256, "base") == SHA256
    with pytest.raises(JobError, match="40- or 64-character"):
        require_full_commit("c" * 63, "base")
    assert _required_tree_sha({"sha": SHA256}, "a.txt") == SHA256
    with pytest.raises(GuardError, match="40- or 64-character"):
        _required_tree_sha({"sha": "c" * 63}, "a.txt")


def test_a_second_review_names_a_full_head_and_is_checked_key_by_key() -> None:
    good = {**second_payload(), "head": SHA256}
    assert validate_second_review_payload(good)["head"] == SHA256
    lane = good["lanes"][0]
    for broken, message in (
        ({**good, "kind": "x"}, "kind must be"),
        ({**good, "task_id": "not-a-uuid"}, "must be a UUID"),
        ({**good, "task_id": "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"}, "canonical UUID"),
        ({**good, "head": "c" * 63}, "40- or 64-hex SHA"),
        ({**good, "blocks_merge": "no"}, "blocks_merge must be a boolean"),
        ({**good, "findings": 1}, "findings must be text"),
        ({**good, "defects": 1, "findings": " "}, "findings are required"),
        ({**good, "lanes": [lane]}, "requires conformity-b and logic-b"),
        ({**good, "lanes": [{**lane, "extra": 1}, lane]}, "unknown or missing keys"),
        ({**good, "lanes": [good["lanes"][1], lane]}, "conformity-b then logic-b"),
        ({**good, "lanes": [{**lane, "result": "fail"}, good["lanes"][1]]}, "must be complete/pass"),
    ):
        with pytest.raises(CoordinatorError, match=message):
            validate_second_review_payload(broken)


def test_a_force_with_lease_names_a_full_id_of_either_format() -> None:
    lease = f"--force-with-lease=refs/heads/feature:{SHA256}"
    assert _network_remote_targets(["push", lease, "origin", "feature"], allow_force_with_lease=True) == ["origin"]
    assert _network_remote_targets(["fetch", "--depth=1", "origin"]) == ["origin"]
    assert _network_remote_targets(["fetch", "--depth", "1", "origin"]) == ["origin"]
    for argv, message in (
        (["--literal-pathspecs", "--literal-pathspecs", "push", "origin"], "network configuration"),
        (["fetch", "--depth"], "missing git network option value"),
        (["fetch", "--depth", "-x", "origin"], "invalid git network option value"),
        (["fetch", "--depth=", "origin"], "invalid git network option value"),
        (["clone", "origin", "dir", "extra"], "unsupported git clone form"),
    ):
        with pytest.raises(GitHubHttpsRemoteError, match=message):
            _network_remote_targets(argv)


# -- workflow runs of the guard --------------------------------------------------------------------------------------


def test_a_workflow_run_event_names_a_full_head_of_either_format() -> None:
    api: Any = None
    kwargs: dict[str, Any] = {
        "repo": None, "pr": None, "dry_run": True, "publish": False, "runtime_revision": None, "runtime_env": None
    }
    with pytest.raises(GuardError, match="missing workflow_run"):
        _reconcile_workflow_run(api, payload={}, **kwargs)
    ignored = _reconcile_workflow_run(
        api, payload={"workflow_run": {"path": ".github/workflows/a38-guard.yml"}}, **kwargs
    )
    assert isinstance(ignored, dict) and ignored["status"] == "ignored"
    run = {"path": ".github/workflows/ci.yml", "head_sha": "c" * 63}
    with pytest.raises(GuardError, match="40- or 64-hex SHA"):
        _reconcile_workflow_run(api, payload={"workflow_run": run}, **kwargs)
    with pytest.raises(GuardError, match="repo must be owner/name"):
        _reconcile_workflow_run(api, payload={"workflow_run": {**run, "head_sha": SHA256}}, **kwargs)


def test_a_workflow_run_of_several_pull_requests_reports_one_that_does_not_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Assessed:
        def to_json(self) -> dict[str, Any]:
            return {"ok": False}

    monkeypatch.setattr(a38_guard, "_open_pull_numbers_for_head", lambda *_args: [1, 2])
    monkeypatch.setattr(a38_guard, "_open_pull_numbers_for_commit", lambda *_args: [])
    monkeypatch.setattr(a38_guard, "reconcile_pull", lambda *_args, **_kw: Assessed())
    monkeypatch.setattr(a38_guard, "_assessment_exit_code", lambda _assessment: 1)
    payload = {
        "workflow_run": {
            "path": ".github/workflows/ci.yml",
            "head_sha": SHA256,
            "head_branch": "feature",
            "head_repository": {"full_name": "example/app"},
        },
        "repository": {"full_name": "example/app"},
    }
    api: Any = None
    swept = _reconcile_workflow_run(
        api, payload=payload, repo=None, pr=None, dry_run=True, publish=False, runtime_revision=None, runtime_env=None
    )
    assert isinstance(swept, dict) and (swept["ok"], swept["status"], len(swept["results"])) == (False, "error", 2)


# -- the guard's GitHub client and its blob prefetch -----------------------------------------------------------------


def test_the_guard_client_caches_a_commit_of_a_sha256_repository_and_retries_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    answers: list[Any] = [OSError("reset"), (200, {"sha": SHA256}, {})]

    def request_fn(_method: str, _url: str, _body: Any = None) -> Any:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    api = GitHubApi("token", request_fn=request_fn, sleep_fn=sleeps.append)
    path = f"/repos/example/app/commits/{SHA256}"
    assert api.request("GET", path)[1] == {"sha": SHA256}
    assert api.request("GET", path)[1] == {"sha": SHA256}  # immutable: from the cache, no request
    assert sleeps == [a38_guard.RETRY_BACKOFF_S]
    with pytest.raises(GuardError, match="must start with /"):
        api.request("GET", "repos/example/app")

    def guard_error(*_args: Any) -> Any:
        raise GuardError("refused")

    with pytest.raises(GuardError, match="refused"):
        GitHubApi("token", request_fn=guard_error).request("GET", "/repos/example/app")
    limited = GitHubApi("token", request_fn=lambda *_args: (502, {}, {}))
    limited._sleep = lambda _seconds: setattr(limited, "_rate_limit", GuardError("primary limit"))
    with pytest.raises(GuardError, match="primary limit"):
        limited.request("GET", "/repos/example/app")
    monkeypatch.setattr(a38_guard, "GET_RETRIES", 0)
    with pytest.raises(GuardError, match="GitHub API GET failed"):
        GitHubApi("token", request_fn=lambda *_args: (200, {}, {})).request("GET", "/repos/example/app")


def test_prefetched_blobs_of_a_sha256_repository_are_checked_in_sha256(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = object_ids.blob_id(b"x\n", SHA256)
    blob = {"oid": sha, "text": "x\n", "isBinary": False, "isTruncated": False}
    api = GitHubApi("token", request_fn=lambda *_args: (200, {"data": {"repository": {"b0": blob}}}, {}))
    monkeypatch.setattr(a38_guard, "_blob_cache", {})
    a38_guard._prefetch_git_blobs(api, "example/app", {sha})
    assert a38_guard._blob_cache == {sha: b"x\n"}
    monkeypatch.setattr(a38_guard, "_blob_cache", {})
    monkeypatch.setattr(a38_guard, "_BLOB_CACHE_LIMIT", 0)
    a38_guard._prefetch_git_blobs(api, "example/app", {sha})
    assert a38_guard._blob_cache == {}


# -- the guard's own revision ----------------------------------------------------------------------------------------


def test_the_guard_revision_from_its_own_checkout_and_each_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(GuardError, match="40- or 64-character"):
        a38_guard.resolve_runtime_revision({}, module_file="/a38_guard.py")
    root = tmp_path / "agent"
    module = root / "src" / "agent_cli" / "a38_guard.py"
    module.parent.mkdir(parents=True)
    module.write_text("")
    (root / ".git").mkdir()
    answers: list[Any] = []

    def git(*_args: Any, **_kw: Any) -> Any:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(a38_guard.subprocess, "run", git)
    for given, message in (
        ([OSError("no git")], "cannot determine"),
        ([_completed("", 128)], "cannot determine"),
        ([_completed("")], "empty Git top-level"),
        ([_completed("bad\0path")], "invalid Git top-level"),
    ):
        answers[:] = given
        with pytest.raises(GuardError, match=message):
            a38_guard.resolve_runtime_revision({}, module_file=module)
    answers[:] = [_completed(str(root.resolve())), _completed(SHA256)]
    assert a38_guard.resolve_runtime_revision({}, module_file=module) == SHA256


# -- the coordinator's A38 context -----------------------------------------------------------------------------------


def _view(**overrides: Any) -> str:
    view = {"headRefOid": SHA256, "baseRefOid": SHA256, "baseRefName": "develop", "state": "OPEN"}
    view.update(overrides)
    return json.dumps(view)


def _context(api: Any) -> Any:
    return coordinator_a38._pull_a38_context(
        api, repo="example/app", number=1, expected_head=SHA256, expected_base="develop"
    )


def test_the_a38_context_of_a_pull_request_of_a_sha256_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    def api(answer: str) -> Any:
        return lambda _argv: Completed(0, answer, "")

    monkeypatch.setattr(coordinator_a38, "gh_list", lambda *_args: [{"filename": "a.md", "status": "modified"}])
    assert _context(api(_view()))[0] == SHA256
    with pytest.raises(CoordinatorError, match="metadata is invalid"):
        _context(api("[]"))
    with pytest.raises(CoordinatorError, match="state is invalid"):
        _context(api(_view(state="DRAFT")))
    with pytest.raises(CoordinatorError, match="base branch differs"):
        _context(api(_view(baseRefName="main")))
    monkeypatch.setattr(coordinator_a38, "github_file_paths", lambda _entries: None)
    with pytest.raises(CoordinatorError, match="inventory is invalid"):
        _context(api(_view()))
    monkeypatch.setattr(coordinator_a38, "gh_list", lambda *_args: [{}] * coordinator_a38.GITHUB_PR_FILES_CAP)
    with pytest.raises(CoordinatorError, match="inventory is incomplete"):
        _context(api(_view()))


def test_a_new_base_of_either_format_is_checked_before_the_evidence_is_dropped() -> None:
    store: Any = None
    with pytest.raises(CoordinatorError, match="40- or 64-hex SHA"):
        coordinator_a38.invalidate_base_evidence(store, {"id": "t"}, "c" * 63)
    with pytest.raises(CoordinatorError, match="40- or 64-hex SHA"):
        coordinator_a38._reconcile_pending_base(store, {"id": "t"}, "c" * 63)

    class Gone:
        def exclusive(self, _key: str) -> Any:
            from contextlib import nullcontext

            return nullcontext()

        def row(self, _table: str, _id: str) -> None:
            return None

    with pytest.raises(CoordinatorError, match="no longer exists"):
        coordinator_a38.invalidate_base_evidence(Gone(), {"id": "t"}, SHA256)  # type: ignore[arg-type]


# -- agent gate record -----------------------------------------------------------------------------------------------


def _gate_task(home: Path, capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    run(home, ["init"])
    run(home, ["session", "register", "--id", "s", "--kind", "human", "--skill", "spine", "--skill", "review-loop",
               "--skill", "pr-review"])
    run(home, ["task", "create", "--session", "s", "--workflow", "implement", "--title", "Ship"])
    tid = _last_task_id(capsys.readouterr().out)
    run(home, ["agent", "start", "--session", "s", "--task", tid, "--role", "pr-reviewer-quality", "--vendor",
               "driver-a"])
    agent = _last_agent_id(capsys.readouterr().out)
    run(home, ["agent", "finish", "--id", agent, "--verdict", "approved"])
    capsys.readouterr()
    return tid, agent


def _gate(tid: str, agent: str, *, head: str = SHA256, **values: str) -> list[str]:
    fields = {"stage": "review-1", "dimension": "quality", "vendor": "driver-a", "verdict": "approved", **values}
    argv = ["gate", "record", "--task", tid]
    for key, value in fields.items():
        argv += [f"--{key}", value]
    return [*argv, "--head", head, "--agent", agent]


def test_a_gate_records_a_head_of_either_format(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tid, agent = _gate_task(tmp_path, capsys)
    run(tmp_path, _gate(tid, agent))
    assert "gate review-1/quality=approved" in capsys.readouterr().out
    for argv, message in (
        (["gate"], "Usage: agent gate record"),
        (_gate(tid, agent, dimension="style"), "dimension must be quality|logic"),
        (_gate(tid, agent, verdict="maybe"), "verdict must be approved|rejected|unavailable"),
        (_gate(tid, agent, head="c" * 65), "length 7–64"),
    ):
        with pytest.raises(SystemExit, match=message):
            run(tmp_path, argv)


def test_a_gate_refuses_an_agent_that_does_not_fit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tid, agent = _gate_task(tmp_path, capsys)
    store = Store(tmp_path)
    try:
        row = dict(store.row("agent", agent) or {})
    finally:
        store.close()
    for change, message in (
        ({"task_id": "other"}, "agent task_id does not match --task"),
        ({"status": "running"}, "agent must be status=done"),
        ({"vendor": "driver-b"}, "agent vendor does not match --vendor"),
        ({"stage": "review-2"}, "agent stage does not match --stage"),
        ({"role": "pr-reviewer-logic"}, "agent role must be pr-reviewer-quality"),
    ):
        store = Store(tmp_path)
        try:
            store.write("agent", "update", agent, {**row, **change})
        finally:
            store.close()
        with pytest.raises(SystemExit, match=message):
            run(tmp_path, _gate(tid, agent))
    store = Store(tmp_path)
    try:
        store.write("agent", "update", agent, row)
    finally:
        store.close()


def test_a_second_review_gate_needs_the_approved_first_at_the_same_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tid, agent = _gate_task(tmp_path, capsys)
    first = {"verdict": "approved", "vendor": "driver-a", "head_sha": SHA256}
    for quality, message in (
        ({**first, "verdict": "rejected"}, "review-2 requires approved review-1/quality"),
        ({**first, "vendor": "driver-x"}, "review-2 requires approved review-1/quality"),
        ({**first, "head_sha": SHA1}, "review-2 requires approved review-1/quality"),
    ):
        latest = {("review-1", "quality"): quality, ("review-1", "logic"): first}
        monkeypatch.setattr(main, "_latest_gates", lambda *_args, latest=latest: latest)
        with pytest.raises(SystemExit, match=message):
            run(tmp_path, _gate(tid, agent, stage="review-2", vendor="driver-b"))


def test_a_rejected_gate_on_an_implementing_task_keeps_its_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tid, agent = _gate_task(tmp_path, capsys)
    store = Store(tmp_path)
    try:
        task = dict(store.row("task", tid) or {})
        store.write("task", "update", tid, {**task, "state": "implementing"})
    finally:
        store.close()
    run(tmp_path, _gate(tid, agent, verdict="rejected", evidence="A finding."))
    assert "gate review-1/quality=rejected" in capsys.readouterr().out
