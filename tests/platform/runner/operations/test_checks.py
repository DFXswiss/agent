"""U-RUN-operations: formal checks of every operation type, positive and negative, with exact codes (03-api.md
section 9; `contracts/ops/<type>.params.json`)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.settings import DEFAULTS, WorkgroupSettings

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
OBJECTS: dict[str, Any] = json.loads((CONTRACTS / "ops" / "objects.json").read_text(encoding="utf-8"))["$defs"]
INDEX: dict[str, Any] = json.loads((CONTRACTS / "ops" / "INDEX.json").read_text(encoding="utf-8"))
REPO = "Example-Org/Example-Repo"
SHA = "a" * 40
SETTINGS = WorkgroupSettings(
    repositories=frozenset({"example-org/example-repo"}),
    protected_branches=("main", "release/*"),
    pr_draft_default=False,
)
VALID: dict[str, dict[str, Any]] = {
    "mail.find": {
        "mailbox": "signup-1",
        "from": "anthropic.com",
        "subject": "Sign in",
        "since": "2026-11-26T10:00:00.000Z",
        "until": "2026-11-26T11:00:00.000Z",
        "folder": "all",
        "limit": 1,
        "body": True,
        "id": "spam:42",
        "wait_seconds": 300,
    },
    "github.list_repositories": {},
    "github.checkout": {"repo": REPO, "ref": "v1.2.3"},
    "github.bundle": {"repo": REPO, "ref": "feature/x", "base": "develop"},
    "github.list_commits": {"repo": REPO, "number": 7},
    "github.get_job_logs": {"repo": REPO, "run_id": 9001, "job": "tests"},
    "github.rerun": {"repo": REPO, "run_id": 9001, "failed_only": False},
    "github.get_pull_request": {"repo": REPO, "number": 7},
    "github.create_branch": {"repo": REPO, "branch": "feature/x", "from": "main"},
    "github.delete_branch": {"repo": REPO, "branch": "feature/x", "expected_sha": SHA},
    "github.commit": {"repo": REPO, "branch": "feature/x", "message": "Fix it.", "paths": ["src/app.py"]},
    "github.push": {"repo": REPO, "branch": "feature/x", "commit_sha": SHA},
    "github.rebase": {"repo": REPO, "branch": "feature/x", "onto": "develop", "upstream": REPO, "expected_sha": SHA},
    "github.create_pull_request": {"repo": REPO, "head": "feature/x", "base": "main", "title": "Fix", "body": ""},
    "github.comment": {"repo": REPO, "number": 7, "body": "Looks good."},
    "github.list_issues": {"repo": REPO, "state": "all", "labels": ["bug", "help wanted"], "per_page": 1},
    "github.get_issue": {"repo": REPO, "number": 7, "comments_page": 2, "comments_per_page": 100},
    "github.create_issue": {"repo": REPO, "title": "Login fails", "body": "", "labels": ["bug"]},
    "github.update_issue": {"repo": REPO, "number": 7, "state": "closed", "state_reason": "not_planned"},
    "github.update_pull_request": {"repo": REPO, "number": 7, "title": "Fix", "body": "", "draft": False, "labels": []},
    "github.list_pull_requests": {"repo": REPO, "state": "closed", "base": "develop", "sort": "updated"},
    "github.request_connection": {},
    "github.list_identities": {},
    "subagent.request": {"purpose": "Review", "prompt": "Review PR 7.", "model_id": "deepseek/deepseek-v4-pro"},
    "subagent.instruct": {"session_id": "0193000c-0000-7000-8000-00000000000c", "prompt": "p" * 32768},
    "subagent.stop": {"session_id": "0193000c-0000-7000-8000-00000000000c"},
    "task.set_title": {"title": "Fix the login"},
    "human.question": {"question": "Which database should the service use?\n- PostgreSQL\n- SQLite"},
    "human.approval": {"question": "May I delete the old branch?"},
    "github.merge_base": {"repo": REPO, "number": 7, "discard": True},
    "browser.open": {"url": "https://example.com/" + "a" * 4076, "idle_seconds": 3600},
    "browser.close": {},
    "dfx.debug": {
        "table": "buy_crypto",
        "select": [
            {"kind": "column", "column": "amlReason", "as": "reason"},
            {"kind": "aggregate", "column": "id", "aggregate": "count", "as": "n"},
            {"kind": "jsonb", "column": "message", "jsonbPath": "a.b_c.d"},
        ],
        "where": {
            "kind": "and",
            "children": [
                {"kind": "leaf", "column": "amlCheck", "op": "IN", "value": ["Pending", 1, True, 2.5]},
                {"kind": "not", "child": {"kind": "leaf", "column": "status", "op": "IS NULL"}},
                {"kind": "or", "children": [{"kind": "leaf", "column": "comment", "op": "LIKE", "value": "%x%"}]},
            ],
        },
        "groupBy": ["amlReason"],
        "orderBy": [{"column": "n", "direction": "DESC"}, {"column": "amlReason"}],
        "limit": 10000,
        "offset": 1000000,
    },
    # ADR-524 section 4
    "cloudflare.pages_deploy": {
        "project": "app-prd",
        "branch": "release/1.2",
        "commit_hash": "0123456789abcdef0123456789abcdef01234567",
        "commit_message": "Release 1.2.\n\nWith Functions.",
        "dir": "deploy/build",
        "functions": "deploy/functions",
        "digest": "f" * 64,
        "smoke_path": "static/version.json",
    },
    "cloudflare.pages_rollback": {"project": "app-prd", "deployment_id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"},
}


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"dir": "/etc"}, "/params/dir"),
        ({"dir": "deploy/../etc"}, "/params/dir"),
        ({"dir": "deploy/.git/x"}, "/params/dir"),
        ({"dir": "a/" * 600}, "/params/dir"),
        ({"dir": "x" * 1025}, "/params/dir"),
        ({"dir": 7}, "/params/dir"),
        ({"functions": "deploy//functions"}, "/params/functions"),
        ({"smoke_path": "/index.html"}, "/params/smoke_path"),
        ({"commit_message": "with \x00 NUL"}, "/params/commit_message"),
        ({"commit_message": ""}, "/params/commit_message"),
        ({"commit_message": "m" * 2001}, "/params/commit_message"),
        ({"commit_hash": "0123456"}, "/params/commit_hash"),
        ({"branch": "-main"}, "/params/branch"),
        ({"project": "App"}, "/params/project"),
        ({"digest": "F" * 64}, "/params/digest"),
    ],
)
def test_a_deployment_names_relative_paths_of_the_work_vm(changes: dict[str, Any], pointer: str) -> None:
    """ADR-524 section 4: `dir`, `functions` and `smoke_path` are relative paths below `/workspace` without `.`, `..`
    or `.git` segments; the commit message has no NUL; the other fields keep their forms."""
    params = {**VALID["cloudflare.pages_deploy"], **changes}
    failed = refused("cloudflare.pages_deploy", params)
    assert (failed.code, failed.pointers) == ("params_invalid", [pointer])


def test_a_rollback_names_a_deployment_id() -> None:
    for deployment_id in ("1A2B3C4D-5E6F-4A7B-8C9D-0E1F2A3B4C5D", "1a2b3c4d", 7):
        params = {**VALID["cloudflare.pages_rollback"], "deployment_id": deployment_id}
        assert refused("cloudflare.pages_rollback", params).pointers == ["/params/deployment_id"]


def request(op_type: str, params: dict[str, Any], **changes: Any) -> checks.CheckRequest:
    base = checks.CheckRequest(
        op_type=op_type,
        params=params,
        settings=SETTINGS,
        connected=True,
        task_commits=frozenset({SHA}),
    )
    return replace(base, **changes)


def refused(op_type: str, params: dict[str, Any], **changes: Any) -> CheckFailed:
    with pytest.raises(CheckFailed) as caught:
        checks.check(request(op_type, params, **changes))
    return caught.value


def with_(op_type: str, **changes: Any) -> dict[str, Any]:
    params = {**VALID[op_type], **changes}
    return {k: v for k, v in params.items() if v is not None}


def test_a_work_vm_request_names_the_command_its_vm_is_for() -> None:
    """ADR-390: `command` (the script whose resource declaration decides the size) and its `cwd` in the VM."""
    params = {"cpus": 8, "scope": "session", "command": "bash ci.sh", "cwd": "/workspace/repo"}
    assert checks.check(request("workvm.request", params)) == checks.effective("workvm.request", params, SETTINGS)
    for bad in ({"cwd": "repo"}, {"cwd": 1}, {"command": ""}, {"command": "x" * 65537}):
        assert refused("workvm.request", bad).code == "params_invalid", bad


@pytest.mark.parametrize("op_type", ["workvm.request", "test.run"])
@pytest.mark.parametrize("cpus", [1, 2, 4, 8, 12, 16])
def test_every_size_of_every_class_passes(op_type: str, cpus: int) -> None:
    base = {"kind": "unit", "command": "pytest"} if op_type == "test.run" else {}
    assert checks.check(request(op_type, {**base, "cpus": cpus}))["cpus"] == cpus


@pytest.mark.parametrize("op_type", ["workvm.request", "test.run"])
@pytest.mark.parametrize(
    ("change", "pointer", "reason"),
    [
        ({"cpus": 0}, "cpus", "cores not offered: 0"),
        ({"cpus": 13}, "cpus", "cores not offered: 13"),
        ({"cpus": None}, "cpus", "cores missing"),
        ({"cpus": True}, "cpus", "cores not offered: True"),
        ({"cpus": "4"}, "cpus", "cores not offered: 4"),
        ({"size": "standard"}, "size", "size names are gone: standard"),
        ({"size": "large", "cpus": 8}, "size", "size names are gone: large"),
        ({"size": "xlarge"}, "size", "size names are gone: xlarge"),
    ],
)
def test_a_size_that_is_no_package_is_vm_size_invalid(
    op_type: str, change: dict[str, Any], pointer: str, reason: str
) -> None:
    """The sizes in cores (`agent_runner.vm_size`): a size name or cores outside 1-12 are `vm_size_invalid` with the
    fixed sentence and the reason, before every other check; a request without `cpus` passes here (its command's
    declaration may name the cores, the executor refuses it otherwise)."""
    base = {"kind": "unit", "command": "pytest"} if op_type == "test.run" else {}
    failed = refused(op_type, {**base, **change})
    assert (failed.code, failed.pointers) == ("vm_size_invalid", [f"/params/{pointer}"])
    sentence = vm_size.SENTENCE if op_type == "test.run" else vm_size.WORK_SENTENCE
    assert failed.message == f"{sentence} {reason}."
    assert checks.check(request(op_type, base)) == checks.effective(op_type, base, SETTINGS)


VAULT_ITEM = "0193000d-0000-7000-8000-00000000000d"


def test_a_test_run_names_vault_items_in_the_contract_form() -> None:
    """ADR-904 stage S1c: `vault` of `test.run` is `contracts/common.json#/$defs/vault_vm_items` - 1 to 16
    `{item, name, as?}`, `item` a UUIDv7, `name` a variable name, `as` `env` or `file`."""
    params = {
        "kind": "unit",
        "command": "pytest",
        "vault": [{"item": VAULT_ITEM, "name": "API_KEY"}, {"item": VAULT_ITEM, "name": "_key_2", "as": "file"}],
    }
    assert checks.check(request("test.run", params))["vault"] == params["vault"]
    entry = {"item": VAULT_ITEM, "name": "API_KEY"}
    for bad in (
        [],
        [entry] * (checks.VAULT_ITEMS_MAX + 1),
        "API_KEY",
        ["API_KEY"],
        [{"item": VAULT_ITEM}],
        [{"name": "API_KEY"}],
        [{**entry, "value": "secret"}],
        [{**entry, "item": VAULT_ITEM.upper()}],
        [{**entry, "item": 7}],
        [{**entry, "name": "1KEY"}],
        [{**entry, "name": "K" * 129}],
        [{**entry, "name": 7}],
        [{**entry, "as": "argument"}],
    ):
        failed = refused("test.run", {**params, "vault": bad})
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/vault"]), bad
    assert checks.check(request("test.run", {**params, "vault": [entry] * checks.VAULT_ITEMS_MAX}))


def test_a_test_run_names_result_files_in_the_contract_form() -> None:
    """ADR-2488: `files` and `files_from` of `test.run` have the bounds of `params_test_run` - 1 to 50 distinct relative
    paths, 1 to 32 distinct run IDs."""
    base = {"kind": "unit", "command": "pytest"}
    contract = OBJECTS["params_test_run"]["properties"]
    assert contract["files"]["maxItems"] == checks.RESULT_FILES_MAX
    assert contract["files_from"]["maxItems"] == checks.RESULT_RUNS_MAX
    paths = [f"out/{n}" for n in range(checks.RESULT_FILES_MAX)]
    runs = [f"tr-{n:012x}" for n in range(checks.RESULT_RUNS_MAX)]
    good: list[tuple[str, list[str]]] = [("files", paths), ("files", ["x" * 1024]), ("files_from", runs)]
    for name, value in good:
        assert checks.check(request("test.run", {**base, name: value}))[name] == value
    bad: list[tuple[str, object]] = [
        *(("files", value) for value in ([], "out", [1], [""], ["/out"], ["a\nb"], ["a", "a"], ["x" * 1025])),
        ("files", [*paths, "more"]),
        *(("files_from", value) for value in ([], runs[0], ["../" + runs[0]], [runs[0], runs[0]])),
        ("files_from", [*runs, "tr-ffffffffffff"]),
    ]
    for name, wrong in bad:
        failed = refused("test.run", {**base, name: wrong})
        assert (failed.code, failed.pointers) == ("params_invalid", [f"/params/{name}"]), wrong


def test_a_test_run_names_its_model_access_in_the_contract_form() -> None:
    """ADR-2970: `model` of `test.run` is `contracts/common.json#/$defs/run_model`."""
    base = {"kind": "unit", "command": "pytest"}
    most = {"models": [f"model-{n}" for n in range(checks.RUN_MODELS_MAX)], "max_tokens": checks.RUN_TOKENS_MAX}
    for good in (most, {"models": ["vendor/model:x"], "max_tokens": 1}):
        assert checks.check(request("test.run", {**base, "model": good}))["model"] == good
    for bad in (
        "model-1",
        {"models": ["model-1"]},
        {**most, "more": 1},
        {**most, "models": "model-1"},
        {**most, "models": []},
        {**most, "models": [*most["models"], "model-9"]},  # type: ignore[misc]
        {**most, "models": ["a", "a"]},
        {**most, "models": ["a b"]},
        {**most, "models": [7]},
        {**most, "max_tokens": 0},
        {**most, "max_tokens": checks.RUN_TOKENS_MAX + 1},
        {**most, "max_tokens": True},
    ):
        failed = refused("test.run", {**base, "model": bad})
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/model"]), bad


def test_the_rule_table_covers_every_type_with_the_contract_keys() -> None:
    assert set(checks.TYPES) == {entry["type"] for entry in INDEX["types"]}
    for op_type, rule in checks.TYPES.items():
        schema = OBJECTS["params_" + op_type.replace(".", "_")]
        if "$ref" in schema and "properties" not in schema:  # the empty object (`github.request_connection`)
            assert rule.fields == {}
            assert rule.required == ()
            continue
        assert set(rule.fields) == set(schema["properties"]), op_type
        assert set(rule.required) == set(schema.get("required", [])), op_type


@pytest.mark.parametrize("op_type", sorted(VALID))
def test_every_type_accepts_valid_parameters(op_type: str) -> None:
    assert checks.check(request(op_type, VALID[op_type])) == checks.effective(op_type, VALID[op_type], SETTINGS)


def test_a_comment_may_ask_for_the_a38_check() -> None:
    """FIX-02: `a38_review` passes the formal checks as a boolean and nothing else."""
    params = {"repo": REPO, "number": 1, "body": "x", "a38_review": True}
    assert checks.check(request("github.comment", params))["a38_review"] is True
    assert refused("github.comment", {**params, "a38_review": "yes"}).code == "params_invalid"


def test_unknown_types_are_refused() -> None:
    failed = refused("github.delete_repo", {})
    assert failed.code == "unknown_type"
    assert failed.error() == {"code": "unknown_type", "message": "The operation type is not known."}


@pytest.mark.parametrize(
    ("op_type", "params", "pointers"),
    [
        ("github.list_repositories", {"x": 1}, ["/params/x"]),
        ("github.checkout", {}, ["/params/repo"]),
        ("github.checkout", with_("github.checkout", repo="agent"), ["/params/repo"]),
        ("github.checkout", with_("github.checkout", ref="a..b"), ["/params/ref"]),
        ("github.get_pull_request", with_("github.get_pull_request", number=0), ["/params/number"]),
        ("github.get_pull_request", with_("github.get_pull_request", number=True), ["/params/number"]),
        ("github.get_pull_request", with_("github.get_pull_request", number=2**31), ["/params/number"]),
        ("github.get_pull_request", with_("github.get_pull_request", number="7"), ["/params/number"]),
        ("github.create_branch", with_("github.create_branch", branch="x.lock"), ["/params/branch"]),
        ("github.create_branch", with_("github.create_branch", **{"from": "-x"}), ["/params/from"]),
        ("github.commit", with_("github.commit", message=""), ["/params/message"]),
        ("github.commit", with_("github.commit", message="m" * 4097), ["/params/message"]),
        ("github.commit", with_("github.commit", paths=[]), ["/params/paths"]),
        ("github.commit", with_("github.commit", paths=["a"] * 501), ["/params/paths"]),
        ("github.commit", with_("github.commit", paths=[3]), ["/params/paths"]),
        ("github.commit", with_("github.commit", paths="src/app.py"), ["/params/paths"]),
        ("github.push", with_("github.push", commit_sha="A" * 40), ["/params/commit_sha"]),
        ("github.push", with_("github.push", commit_sha="abc1234"), ["/params/commit_sha"]),
        ("github.create_pull_request", with_("github.create_pull_request", title=""), ["/params/title"]),
        ("github.create_pull_request", with_("github.create_pull_request", title="t" * 257), ["/params/title"]),
        ("github.create_pull_request", with_("github.create_pull_request", body="b" * 65537), ["/params/body"]),
        ("github.create_pull_request", with_("github.create_pull_request", draft="yes"), ["/params/draft"]),
        ("github.create_pull_request", with_("github.create_pull_request", base="a b"), ["/params/base"]),
        ("github.comment", with_("github.comment", body=""), ["/params/body"]),
        ("github.comment", with_("github.comment", body="b" * 65537), ["/params/body"]),
        ("subagent.request", with_("subagent.request", purpose="p" * 201), ["/params/purpose"]),
        ("subagent.request", with_("subagent.request", prompt=""), ["/params/prompt"]),
        ("subagent.request", with_("subagent.request", prompt="p" * 32769), ["/params/prompt"]),
        ("subagent.request", with_("subagent.request", model_id="-bad"), ["/params/model_id"]),
        *(
            ("subagent.request", with_("subagent.request", pull_request=bad), ["/params/pull_request"])
            for bad in ({"repo": "octo-org/hello"}, {"repo": "hello", "number": 7}, {"repo": "a/b", "number": 0}, 7)
        ),
        ("subagent.instruct", with_("subagent.instruct", prompt=""), ["/params/prompt"]),
        ("subagent.instruct", with_("subagent.instruct", prompt="p" * 32769), ["/params/prompt"]),
        ("subagent.instruct", with_("subagent.instruct", session_id="not-a-uuid"), ["/params/session_id"]),
        ("subagent.instruct", {"prompt": "p"}, ["/params/session_id"]),
        ("subagent.stop", {}, ["/params/session_id"]),
        ("subagent.stop", {"session_id": "0193000c-0000-7000-8000-00000000000c", "x": 1}, ["/params/x"]),
        ("task.set_title", {"title": ""}, ["/params/title"]),
        ("task.set_title", {"title": "t" * 121}, ["/params/title"]),
        ("task.set_title", {"title": "two\nlines"}, ["/params/title"]),
        ("task.set_title", {"title": "Fix", "description": "x"}, ["/params/description"]),
        ("human.question", {"question": ""}, ["/params/question"]),
        ("human.question", {"question": "q" * 4001}, ["/params/question"]),
        ("human.question", {"question": 7}, ["/params/question"]),
        ("human.question", {}, ["/params/question"]),
        ("human.approval", {"question": "May I?", "options": []}, ["/params/options"]),
        ("human.approval", {"question": ""}, ["/params/question"]),
        ("github.comment", {"repo": 1, "number": 7, "body": "x", "a/b": 1}, ["/params/a~1b", "/params/repo"]),
        # KOR-25: the issue, pull-request-list and connection types (attack forms of the params)
        ("github.list_issues", {}, ["/params/repo"]),
        ("github.list_issues", with_("github.list_issues", state="merged"), ["/params/state"]),
        ("github.list_issues", with_("github.list_issues", labels=["a,b"]), ["/params/labels"]),
        ("github.list_issues", with_("github.list_issues", labels=["bad\nlabel"]), ["/params/labels"]),
        ("github.list_issues", with_("github.list_issues", labels=[""]), ["/params/labels"]),
        ("github.list_issues", with_("github.list_issues", labels=["l" * 101]), ["/params/labels"]),
        ("github.list_issues", with_("github.list_issues", labels=["x"] * 21), ["/params/labels"]),
        ("github.list_issues", with_("github.list_issues", labels="bug"), ["/params/labels"]),
        ("github.list_issues", with_("github.list_issues", sort="popularity"), ["/params/sort"]),
        ("github.list_issues", with_("github.list_issues", direction="up"), ["/params/direction"]),
        ("github.list_issues", with_("github.list_issues", per_page=0), ["/params/per_page"]),
        ("github.list_issues", with_("github.list_issues", per_page=101), ["/params/per_page"]),
        ("github.list_issues", with_("github.list_issues", page=1001), ["/params/page"]),
        ("github.list_issues", with_("github.list_issues", page=True), ["/params/page"]),
        ("github.list_issues", with_("github.list_issues", page=1.0), ["/params/page"]),
        ("github.list_issues", with_("github.list_issues", query="is:open"), ["/params/query"]),
        ("github.get_issue", {"repo": REPO}, ["/params/number"]),
        ("github.get_issue", with_("github.get_issue", number="7"), ["/params/number"]),
        ("github.get_issue", with_("github.get_issue", comments_page=0), ["/params/comments_page"]),
        ("github.get_issue", with_("github.get_issue", comments_per_page=101), ["/params/comments_per_page"]),
        ("github.create_issue", {"repo": REPO}, ["/params/title"]),
        ("github.create_issue", with_("github.create_issue", title=""), ["/params/title"]),
        ("github.create_issue", with_("github.create_issue", title="t" * 257), ["/params/title"]),
        ("github.create_issue", with_("github.create_issue", body="b" * 65537), ["/params/body"]),
        ("github.create_issue", with_("github.create_issue", labels=["a,b"]), ["/params/labels"]),
        ("github.create_issue", with_("github.create_issue", assignees=["octo"]), ["/params/assignees"]),
        ("github.update_issue", with_("github.update_issue", state="merged"), ["/params/state"]),
        ("github.update_issue", with_("github.update_issue", state_reason="duplicate"), ["/params/state_reason"]),
        ("github.update_issue", with_("github.update_issue", title=""), ["/params/title"]),
        ("github.update_issue", with_("github.update_issue", labels=["a,b"]), ["/params/labels"]),
        ("github.update_issue", with_("github.update_issue", lock=True), ["/params/lock"]),
        ("github.list_pull_requests", with_("github.list_pull_requests", base="a..b"), ["/params/base"]),
        ("github.list_pull_requests", with_("github.list_pull_requests", sort="comments"), ["/params/sort"]),
        ("github.list_pull_requests", with_("github.list_pull_requests", head="x"), ["/params/head"]),
        ("github.request_connection", {"repo": REPO}, ["/params/repo"]),
    ],
)
def test_parameters_are_checked_with_pointers(op_type: str, params: dict[str, Any], pointers: list[str]) -> None:
    failed = refused(op_type, params)
    assert failed.code == "params_invalid"
    assert failed.pointers == pointers
    assert failed.error()["pointers"] == pointers


def test_at_most_32_pointers_are_reported() -> None:
    params = {f"k{n:02d}": n for n in range(40)}
    failed = refused("task.set_title", params)
    assert len(failed.pointers or []) == 32


def test_lengths_are_counted_in_code_points() -> None:
    checks.check(request("task.set_title", {"title": "ü" * 120}))
    checks.check(request("github.comment", with_("github.comment", body="€" * 65536)))
    assert refused("task.set_title", {"title": "ü" * 121}).code == "params_invalid"
    checks.check(request("human.question", {"question": "ü" * 4000}))
    assert refused("human.approval", {"question": "ü" * 4001}).code == "params_invalid"


@pytest.mark.parametrize("path", ["../x", "a/../b", ".git/config", "sub/.GIT/x", "/etc/passwd", "a//b", "a\\b", "./a"])
def test_commit_paths_are_path_invalid(path: str) -> None:
    failed = refused("github.commit", with_("github.commit", paths=["ok.txt", path]))
    assert (failed.code, failed.pointers) == ("path_invalid", ["/params/paths/1"])


def test_merge_commit_rules() -> None:
    """KOR-48 (ADR-084 section 4): `merge` only `true` and never with `paths`, `decisions` only with `merge`, each
    path valid and decided once."""
    plain = {key: value for key, value in VALID["github.commit"].items() if key != "paths"}
    decided = [{"path": "a.txt", "choice": "head"}, {"path": "b.bin", "choice": "base"}]
    assert checks.check(request("github.commit", {**plain, "merge": True, "decisions": decided}))["merge"] is True
    for params, code, pointers in [
        ({**plain, "merge": False}, "params_invalid", ["/params/merge"]),
        ({**VALID["github.commit"], "merge": True}, "params_invalid", ["/params/paths"]),
        ({**plain, "decisions": decided}, "params_invalid", ["/params/decisions"]),
        (
            {**plain, "merge": True, "decisions": [*decided, {"path": "a.txt", "choice": "edited"}]},
            "params_invalid",
            ["/params/decisions"],
        ),
        (
            {**plain, "merge": True, "decisions": [{"path": "../x", "choice": "head"}]},
            "path_invalid",
            ["/params/decisions/0/path"],
        ),
        (
            {**plain, "merge": True, "decisions": [{"path": "a", "choice": "theirs"}]},
            "params_invalid",
            ["/params/decisions"],
        ),
        (
            {**plain, "merge": True, "decisions": [{"path": "a", "choice": "head", "x": 1}]},
            "params_invalid",
            ["/params/decisions"],
        ),
        ({**plain, "merge": True, "decisions": []}, "params_invalid", ["/params/decisions"]),
        ({**plain, "merge": True, "decisions": ["a"]}, "params_invalid", ["/params/decisions"]),
    ]:
        failed = refused("github.commit", params)
        assert (failed.code, failed.pointers) == (code, pointers), params


WITH_REPO = [t for t in VALID if "repo" in VALID[t]]


@pytest.mark.parametrize("op_type", WITH_REPO)
def test_repositories_outside_the_allow_list_are_refused(op_type: str) -> None:
    assert refused(op_type, with_(op_type, repo="other/repo")).code == "repo_not_allowed"


@pytest.mark.parametrize("op_type", WITH_REPO)
def test_without_an_allow_list_every_repository_passes(op_type: str) -> None:
    # KOR-30: no settings event, or an event with an empty list, restricts nothing (GitHub is the boundary)
    empty = replace(SETTINGS, repositories=frozenset())
    for settings in (DEFAULTS, empty):
        assert not settings.restricted
        assert checks.check(request(op_type, with_(op_type, repo="other/repo"), settings=settings))["repo"] == (
            "other/repo"
        )
    assert SETTINGS.restricted


def test_an_upstream_outside_the_allow_list_is_refused() -> None:
    # every repository a request names is on the list when it is set, also the upstream of a rebase
    outside = with_("github.rebase", upstream="other/repo")
    failed = refused("github.rebase", outside)
    assert (failed.code, failed.message) == ("repo_not_allowed", checks.NOT_ALLOWED)
    assert checks.check(request("github.rebase", outside, settings=DEFAULTS))["upstream"] == "other/repo"
    assert checks.check(request("github.rebase", with_("github.rebase", upstream="EXAMPLE-ORG/example-REPO")))


def test_the_allow_list_is_compared_lower_case() -> None:
    checks.check(request("github.comment", with_("github.comment", repo="EXAMPLE-ORG/example-REPO")))


def test_listing_repositories_needs_no_allow_list() -> None:
    assert checks.check(request("github.list_repositories", {})) == {}
    assert checks.check(request("github.list_repositories", {}, settings=DEFAULTS)) == {}


@pytest.mark.parametrize(
    ("op_type", "field", "value"),
    [
        ("github.create_branch", "branch", "main"),
        ("github.create_branch", "branch", "refs/heads/release/2.0"),
        ("github.commit", "branch", "main"),
        ("github.push", "branch", "release/1"),
        ("github.delete_branch", "branch", "release/1"),
        ("github.delete_branch", "branch", "refs/heads/main"),
        ("github.create_pull_request", "head", "main"),
    ],
)
def test_protected_branches_are_refused(op_type: str, field: str, value: str) -> None:
    assert refused(op_type, with_(op_type, **{field: value})).code == "branch_protected"


@pytest.mark.parametrize("op_type", ["github.create_branch", "github.commit", "github.push", "github.delete_branch"])
def test_without_settings_no_branch_is_protected(op_type: str) -> None:
    """ADR-079 section 3, A17: the platform sets no default; GitHub's own branch protection applies."""
    checked = checks.check(request(op_type, with_(op_type, branch="main"), settings=DEFAULTS))
    assert checked["branch"] == "main"


@pytest.mark.parametrize(
    ("op_type", "branch"),
    [
        (op_type, branch)
        for op_type in ("github.create_branch", "github.commit", "github.push", "github.rebase")
        for branch in ("staging", "main", "refs/heads/staging")
    ],
)
def test_the_release_branches_are_refused_to_every_write_once_protected(op_type: str, branch: str) -> None:
    """ADR-695 addendum of 2026-12-14, point 5: a workgroup that protects `staging` and `main` gets every write onto
    them refused (`branch_protected`) - a branch, a commit, a push and a rebase of the branch; without the setting only
    GitHub's own protection stops them (`test_without_settings_no_branch_is_protected`)."""
    settings = replace(SETTINGS, protected_branches=("staging", "main"))
    assert refused(op_type, with_(op_type, branch=branch), settings=settings).code == "branch_protected"


def test_deleting_a_branch_is_checked_like_a_push() -> None:
    """`github.delete_branch` passes and fails the formal checks where `github.push` of the same branch does: the
    repository allow-list, the workgroup's protected branches and the connection; its own rule is the full
    `expected_sha`, and it is no commit the task must have created."""
    valid = VALID["github.delete_branch"]
    checked = checks.check(request("github.delete_branch", valid))
    assert (checked["branch"], checked["expected_sha"]) == ("feature/x", SHA)
    named = checks.check(request("github.delete_branch", with_("github.delete_branch", branch="refs/heads/feature/x")))
    assert named["branch"] == "feature/x"
    for params in (
        with_("github.delete_branch", expected_sha=SHA[:7]),
        with_("github.delete_branch", expected_sha="main"),
        {key: value for key, value in valid.items() if key != "expected_sha"},
    ):
        failed = refused("github.delete_branch", params)
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/expected_sha"])
    for op_type in ("github.push", "github.delete_branch"):
        assert refused(op_type, with_(op_type, repo="other/repo")).code == "repo_not_allowed"
        assert refused(op_type, with_(op_type, branch="main")).code == "branch_protected"
        assert refused(op_type, VALID[op_type], connected=False).code == "github_not_connected"
    other = "f" * 40  # a commit no operation of the task made: a push of it is refused, the deletion at it is not
    assert refused("github.push", with_("github.push", commit_sha=other)).code == "not_found"
    assert checks.check(request("github.delete_branch", with_("github.delete_branch", expected_sha=other)))


def test_a_protected_base_or_a_nested_release_branch_is_fine() -> None:
    checks.check(request("github.create_pull_request", with_("github.create_pull_request", base="main")))
    checks.check(request("github.create_branch", with_("github.create_branch", branch="release/1/hotfix")))


@pytest.mark.parametrize("op_type", [t for t in VALID if t.startswith("github.") and t != "github.list_identities"])
def test_github_types_need_the_owners_connection(op_type: str) -> None:
    assert refused(op_type, VALID[op_type], connected=False).code == "github_not_connected"


@pytest.mark.parametrize(
    "op_type",
    [
        "subagent.request",
        "subagent.instruct",
        "subagent.stop",
        "task.set_title",
        "human.question",
        "human.approval",
        "github.list_identities",
    ],
)
def test_other_types_need_no_github_connection(op_type: str) -> None:
    checks.check(request(op_type, VALID[op_type], connected=False))


def test_push_needs_a_commit_of_this_task() -> None:
    failed = refused("github.push", VALID["github.push"], task_commits=frozenset({"b" * 40}))
    assert failed.code == "not_found"


def test_a_rebase_lease_names_a_head_of_this_task_and_never_a_protected_branch() -> None:
    """FIX-02: `expected_sha` is a commit of this task's own commit or rebase operations; without it the executor
    checks the branch head instead. A protected branch is never rebased."""
    failed = refused("github.rebase", VALID["github.rebase"], task_commits=frozenset({"b" * 40}))
    assert failed.code == "not_found"
    checks.check(request("github.rebase", with_("github.rebase", expected_sha=None), task_commits=frozenset()))
    assert refused("github.rebase", with_("github.rebase", branch="main")).code == "branch_protected"


@pytest.mark.parametrize("profile", [None, "development", "read_only", "review"])
@pytest.mark.parametrize("model", [None, "claude-opus-5-5", "deepseek/deepseek-v4-pro", "gpt-6.3-astra", "vendor/x"])
def test_the_device_judges_no_subagent_model(profile: str | None, model: str | None) -> None:
    """Rule E-76, ADR-1882 amendment of 2026-12-22: the hub alone decides whether a subagent's model may run (H4b,
    tests/platform/hub/models/test_review_child_runner_path.py), so the formal check passes every well-formed
    `model_id` unchanged - of the packaged catalog or not, under every profile; the check reads no session and no
    catalog (`CheckRequest` has neither)."""
    params = with_("subagent.request", model_id=model, profile=profile)
    found = checks.check(request("subagent.request", params))
    assert (found.get("model_id"), found.get("profile")) == (model, profile)
    assert {"session", "catalog"}.isdisjoint(checks.CheckRequest.__dataclass_fields__)


def test_the_syntax_of_a_subagent_model_is_still_checked() -> None:
    """The form of a model ID (`contracts/common.json#/$defs/model_id`) stays a formal check: a malformed one is
    `params_invalid` with its pointer, under every profile."""
    for profile in (None, "review"):
        failed = refused("subagent.request", with_("subagent.request", model_id="-not a model", profile=profile))
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/model_id"])


def test_effective_parameters_normalise_branches_and_take_the_draft_default() -> None:
    params = with_("github.create_pull_request", head="refs/heads/feature/x", base="refs/heads/develop")
    found = checks.check(request("github.create_pull_request", params))
    assert (found["head"], found["base"], found["draft"]) == ("feature/x", "develop", False)
    params = with_("github.create_pull_request", draft=True)
    assert checks.check(request("github.create_pull_request", params))["draft"] is True
    found = checks.check(request("github.push", with_("github.push", branch="refs/heads/feature/x")))
    assert found["branch"] == "feature/x"


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        ({"repo": REPO, "number": 7}, ["/params/body", "/params/labels", "/params/state", "/params/title"]),
        (
            {"repo": REPO, "number": 7, "state_reason": "completed"},
            ["/params/body", "/params/labels", "/params/state", "/params/title"],
        ),
        ({"repo": REPO, "number": 7, "title": "New", "state_reason": "completed"}, ["/params/state_reason"]),
        ({"repo": REPO, "number": 7, "state": "closed", "state_reason": "reopened"}, ["/params/state_reason"]),
        ({"repo": REPO, "number": 7, "state": "open", "state_reason": "completed"}, ["/params/state_reason"]),
        ({"repo": REPO, "number": 7, "state": "open", "state_reason": "not_planned"}, ["/params/state_reason"]),
    ],
)
def test_an_issue_update_changes_something_and_gives_a_reason_only_with_a_state(
    params: dict[str, Any], pointers: list[str]
) -> None:
    failed = refused("github.update_issue", params)
    assert (failed.code, failed.pointers) == ("params_invalid", pointers)


@pytest.mark.parametrize(
    "params",
    [
        {"title": "New"},
        {"body": ""},
        {"labels": []},
        {"state": "open"},
        {"state": "open", "state_reason": "reopened"},
        {"state": "closed", "state_reason": "completed"},
    ],
)
def test_an_issue_update_with_one_field_passes(params: dict[str, Any]) -> None:
    full = {"repo": REPO, "number": 7, **params}
    assert checks.check(request("github.update_issue", full)) == full


PULL_FIELDS = ["/params/body", "/params/draft", "/params/labels", "/params/title"]


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        ({}, PULL_FIELDS),
        ({"github_identity": "0193000c-0000-7000-8000-00000000000c"}, PULL_FIELDS),
        ({"title": ""}, ["/params/title"]),
        ({"title": "t" * 257}, ["/params/title"]),
        ({"body": "b" * 65537}, ["/params/body"]),
        ({"draft": "no"}, ["/params/draft"]),
        ({"labels": ["a,b"]}, ["/params/labels"]),
        ({"title": "x", "state": "closed"}, ["/params/state"]),
        ({"title": "x", "merge": True}, ["/params/merge"]),
        ({"title": "x", "merge_method": "squash"}, ["/params/merge_method"]),
        ({"title": "x", "event": "APPROVE"}, ["/params/event"]),
    ],
)
def test_a_pull_request_update_changes_something_and_cannot_merge_close_or_approve(
    params: dict[str, Any], pointers: list[str]
) -> None:
    failed = refused("github.update_pull_request", {"repo": REPO, "number": 7, **params})
    assert (failed.code, failed.pointers) == ("params_invalid", pointers)


@pytest.mark.parametrize("params", [{"title": "New"}, {"body": ""}, {"draft": True}, {"draft": False}, {"labels": []}])
def test_a_pull_request_update_with_one_field_passes(params: dict[str, Any]) -> None:
    full = {"repo": REPO, "number": 7, **params}
    assert checks.check(request("github.update_pull_request", full)) == full


JOB_SOURCES = ["/params/number", "/params/ref", "/params/run_id"]


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        ({}, JOB_SOURCES),
        ({"run_id": 1, "number": 2}, JOB_SOURCES),
        ({"run_id": 1, "ref": "main", "number": 2}, JOB_SOURCES),
        ({"run_id": 0}, ["/params/run_id"]),
        ({"run_id": True}, ["/params/run_id"]),
        ({"run_id": 9_007_199_254_740_992}, ["/params/run_id"]),
        ({"number": 1, "job": ""}, ["/params/job"]),
        ({"number": 1, "job": "j" * 101}, ["/params/job"]),
    ],
)
def test_job_logs_name_exactly_one_run_or_head(params: dict[str, Any], pointers: list[str]) -> None:
    """ADR-552: one run (`run_id`), or the commit whose newest runs are read (`ref`, `number`)."""
    failed = refused("github.get_job_logs", {"repo": REPO, **params})
    assert (failed.code, failed.pointers) == ("params_invalid", pointers)


@pytest.mark.parametrize("params", [{"run_id": 9_007_199_254_740_991}, {"ref": "feature/x"}, {"number": 7, "job": "x"}])
def test_job_logs_with_one_source_pass(params: dict[str, Any]) -> None:
    full = {"repo": REPO, **params}
    assert checks.check(request("github.get_job_logs", full)) == full


def test_a_rerun_names_its_run() -> None:
    failed = refused("github.rerun", {"repo": REPO, "failed_only": "yes"})
    assert (failed.code, failed.pointers) == ("params_invalid", ["/params/failed_only", "/params/run_id"])


def test_a_pull_request_update_of_a_foreign_repository_is_refused() -> None:
    failed = refused("github.update_pull_request", with_("github.update_pull_request", repo="foreign-org/secret"))
    assert failed.code == "repo_not_allowed"
    assert refused("github.update_pull_request", VALID["github.update_pull_request"], connected=False).code == (
        "github_not_connected"
    )


def test_the_issue_and_list_types_keep_their_params_and_the_pull_list_base_loses_refs_heads() -> None:
    assert checks.check(request("github.list_issues", {"repo": REPO})) == {"repo": REPO}
    found = checks.check(request("github.list_pull_requests", {"repo": REPO, "base": "refs/heads/develop"}))
    assert found == {"repo": REPO, "base": "develop"}
    assert checks.check(request("github.list_pull_requests", {"repo": REPO})) == {"repo": REPO}
    # a protected base is only read, never written
    assert checks.check(request("github.list_pull_requests", {"repo": REPO, "base": "main"}))["base"] == "main"


def test_the_connection_request_names_no_repository() -> None:
    assert checks.check(request("github.request_connection", {})) == {}
    assert checks.check(request("github.request_connection", {}, settings=DEFAULTS)) == {}
    assert refused("github.request_connection", {}, connected=False).code == "github_not_connected"


def test_a_foreign_repository_of_a_new_type_is_refused_before_the_connection() -> None:
    for op_type in ("github.list_issues", "github.get_issue", "github.create_issue", "github.update_issue"):
        failed = refused(op_type, with_(op_type, repo="foreign-org/secret"), connected=False)
        assert failed.code == "repo_not_allowed"


def test_check_order_gives_the_first_failing_code() -> None:
    # params before the allow-list, the allow-list before protection, protection before the connection
    bad = with_("github.create_branch", repo="other/repo", branch="a..b")
    assert refused("github.create_branch", bad).code == "params_invalid"
    bad = with_("github.create_branch", repo="other/repo", branch="main")
    assert refused("github.create_branch", bad, connected=False).code == "repo_not_allowed"
    bad = with_("github.create_branch", branch="main")
    assert refused("github.create_branch", bad, connected=False).code == "branch_protected"


def test_check_failures_build_the_error_object() -> None:
    assert CheckFailed("x").error() == {  # nothing outside the closed list, and always a message
        "code": "upstream_error",
        "message": "The operation was refused with the code upstream_error; nothing was done.",
    }
    # a message outside the contract keeps its words (ADR-1145 addendum of 2026-12-15)
    assert CheckFailed("timeout", message="non-ASCII ü").error() == {"code": "timeout", "message": "non-ASCII ?"}
    assert CheckFailed("params_invalid", message="Ungültige Parameter").error() == {
        "code": "params_invalid",
        "message": "Ung?ltige Parameter",
    }
    failed = CheckFailed("params_invalid", pointers=[f"/p/{n}" for n in range(40)], message="M.")
    assert failed.error() == {"code": "params_invalid", "message": "M.", "pointers": [f"/p/{n}" for n in range(32)]}


# --- GitHub identities (KOR-47) ------------------------------------------------------------------------------------

IDENTITY = "0193000a-0000-7000-8000-00000000000b"
OTHER = "01930009-0000-7000-8000-000000000002"
NO_IDENTITY = ("github.request_connection", "github.list_identities")


@pytest.mark.parametrize("op_type", [t for t in VALID if t.startswith("github.") and t not in NO_IDENTITY])
def test_every_github_type_takes_an_identity_id_and_never_free_text(op_type: str) -> None:
    assert checks.check(request(op_type, with_(op_type, github_identity=IDENTITY)))["github_identity"] == IDENTITY
    for bad in ("octo-user", IDENTITY.upper(), 7):
        failed = refused(op_type, with_(op_type, github_identity=bad))
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/github_identity"])


def test_the_connection_request_and_the_identity_list_take_no_identity() -> None:
    for op_type in NO_IDENTITY:
        assert refused(op_type, {"github_identity": IDENTITY}).code == "params_invalid"
    sub = with_("subagent.request", github_identity=IDENTITY)
    assert checks.check(request("subagent.request", sub))["github_identity"] == IDENTITY


def test_commit_identity_params_are_ids_and_known_signing_choices() -> None:
    params = with_("github.commit", author=IDENTITY, committer=OTHER, co_authors=[IDENTITY, OTHER], signing="key")
    assert checks.check(request("github.commit", params)) == params
    for name, value in (
        ("author", "Octo User <octo@example.com>"),
        ("committer", "x"),
        ("co_authors", []),
        ("co_authors", ["octo-user"]),
        ("co_authors", [IDENTITY] * 11),
        ("co_authors", IDENTITY),
        ("signing", "github"),
    ):
        failed = refused("github.commit", with_("github.commit", **{name: value}))
        assert (failed.code, failed.pointers) == ("params_invalid", [f"/params/{name}"]), name


def test_a_co_author_named_twice_is_refused() -> None:
    failed = refused("github.commit", with_("github.commit", co_authors=[IDENTITY, OTHER, IDENTITY]))
    assert (failed.code, failed.pointers) == ("params_invalid", ["/params/co_authors"])


@pytest.mark.parametrize(
    "message",
    [
        "Fix.\n\nCo-authored-by: Somebody <a@example.com>",
        "Fix.\n  signed-off-by: x",
        "Fix.\n\tCOMMITTED-BY: tool",
        "co-Authored-By: x",
    ],
)
def test_a_trailer_like_line_in_the_message_is_refused(message: str) -> None:
    failed = refused("github.commit", with_("github.commit", message=message))
    assert (failed.code, failed.pointers) == ("params_invalid", ["/params/message"])
    assert failed.message == "The message must not contain Co-authored-by, Signed-off-by or Committed-by lines."


def test_the_words_inside_a_line_are_fine() -> None:
    message = "Mention co-authored-by: in the docs.\nNo trailer here: signed-off-by"
    assert checks.check(request("github.commit", with_("github.commit", message=message)))["message"] == message


@pytest.mark.parametrize(
    "params",
    [
        {"url": "ftp://example.com/"},
        {"url": "https://exa mple.com/"},
        {"url": "https://example.com/" + "a" * 4077},
        {"url": 5},
        {"idle_seconds": 59},
        {"idle_seconds": 3601},
        {"idle_seconds": True},
        {"x": 1},
    ],
)
def test_browser_open_parameters_are_checked(params: dict[str, Any]) -> None:
    assert refused("browser.open", params).code == "params_invalid"
    assert checks.check(request("browser.open", {})) == checks.effective("browser.open", {}, SETTINGS)
    assert refused("browser.close", {"url": "https://example.com/"}).code == "params_invalid"
