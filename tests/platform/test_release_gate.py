"""A38 stage 3 (docs/a38.md "Test and review protocol", ADR-1065): the release gate `platform-release-gate.yml`.

The gate's script runs as GitHub runs it (`python3 -I <file>`) with a fake `gh` that serves the repository, the list
of recorders per branch, the pull request, the workflow runs of the head, their jobs, the comments and the collaborator
permissions, and records every commit status the script posts. The status `a38/release-gate` is what the ruleset of
main requires: it may end `success` only when every light workflow and every heavy suite has a green newest run at the
exact head and the newest valid release-review and Cloudflare security review records of that head say `pass`. The
mutation tests at the end change one rule of the script each and show that a test of this file then fails.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = WORKFLOWS / "platform-release-gate.yml"
RECORDERS = ROOT / ".github" / "release-recorders.json"
CONTEXT = "a38/release-gate"
REPO = "DFXswiss/agent"
HEAD = "c" * 40
OLDER = "d" * 40
CREATED = "2026-12-12T20:00:00Z"
LIGHT = ("platform-static.yml", "platform-pr-check.yml")
HEAVY = ("test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml")
JOBS = {
    "platform-static.yml": ["static"],
    "platform-pr-check.yml": ["check"],
    "test.yml": ["pytest 1/4", "pytest 2/4", "pytest 3/4", "pytest 4/4", "timing", "pytest"],
    "platform-runner.yml": ["plan", "platform tests 1/28", "guest-linux / guest-linux", "combine"],
    "platform-web.yml": ["web"],
    "platform-web-e2e.yml": ["e2e"],
}
"""The jobs a green run of each workflow has (names as the jobs API gives them)."""

FAKE_GH = r"""
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
args = sys.argv[1:]
assert args[0] == "api", args
def fail(path):
    for part in state.get("fail", []):
        if part in path:
            sys.stderr.write("gh: Server Error (HTTP 500)\n")
            sys.exit(1)
def missing():
    sys.stderr.write("gh: Not Found (HTTP 404)\n")
    sys.exit(1)
if "-X" in args:
    assert args[args.index("-X") + 1] == "POST", args
    path = args[args.index("-X") + 2]
    fail(path)
    fields = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "-f")
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(json.dumps({"path": path, **fields}) + "\n")
    sys.exit(0)
paginate = "--paginate" in args
skip = (".[] | tojson", ".jobs[] | tojson", "Accept: application/vnd.github.raw")
path = [arg for arg in args[1:] if not arg.startswith("-") and arg not in skip][0]
fail(path)
if path == "repos/DFXswiss/agent":
    print(json.dumps({"full_name": "DFXswiss/agent", "default_branch": state["default_branch"]}))
elif path.startswith("repos/DFXswiss/agent/contents/.github/release-recorders.json?ref="):
    assert args[args.index("-H") + 1] == "Accept: application/vnd.github.raw", args
    text = state["recorder_files"].get(path.split("?ref=", 1)[1])
    if text is None:
        missing()
    sys.stdout.write(text)
elif path == "repos/DFXswiss/agent/pulls/7":
    print(json.dumps(state["pull"]))
elif "/actions/workflows/" in path:
    name, _, query = path.split("/actions/workflows/", 1)[1].partition("/runs?")
    params = dict(item.split("=", 1) for item in query.split("&"))
    runs = state["runs"].get(name, [])
    if not state.get("unfiltered"):
        runs = [run for run in runs if run["head_sha"] == params["head_sha"]]
    print(json.dumps({"total_count": len(runs), "workflow_runs": runs}))
elif "/actions/runs/" in path and "/jobs?" in path:
    assert paginate and "filter=latest" in path, args
    run_id = path.split("/actions/runs/", 1)[1].split("/", 1)[0]
    for job in state["jobs"].get(run_id, []):
        print(json.dumps(job))
elif path == "repos/DFXswiss/agent/issues/7/comments?per_page=100":
    assert paginate
    for comment in state["comments"]:
        print(json.dumps(comment))
elif "/collaborators/" in path and path.endswith("/permission"):
    login = path.split("/collaborators/", 1)[1].rsplit("/", 1)[0]
    answer = state["permissions"].get(login)
    if answer is None:
        missing()
    print(json.dumps(answer))
else:
    sys.exit(f"unexpected {args}")
"""

PERMISSIONS = {
    "releaser": {"permission": "write"},
    "maintainer": {"permission": "maintain"},
    "admin": {"permission": "admin"},
    "reader": {"permission": "read"},
    "triager": {"permission": "triage"},
    "unlisted": {"permission": "admin"},
    # bots and Apps with write access: their records must still be refused (only a user of type User counts)
    "dfx-agent[bot]": {"permission": "write"},
    "github-actions[bot]": {"permission": "write"},
    "renovate[bot]": {"permission": "write"},
}
LISTED = ["releaser", "Maintainer", "admin", "reader", "triager", "stranger", "dfx-agent[bot]", "github-actions[bot]"]
"""The recorders of the default branch in the fake (`Maintainer`: logins compare without case); every poster the tests
use is listed except `unlisted` and `renovate[bot]`, so the other rules are tested on their own."""


def recorder_file(names: Any) -> str:
    return json.dumps({"recorders": names})


def committed_script() -> str:
    step = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][0]
    assert step["shell"] == "python3 -I {0}"
    return str(step["run"])


def record_body(kind: str, head: str = HEAD, result: str = "pass", **extra: Any) -> str:
    data = {"kind": kind, "head": head, "result": result, **extra}
    return f"Release record.\n\n<!-- A38-RELEASE-RECORD:v1 {json.dumps(data, separators=(',', ':'))} -->\n"


def comment(
    body: str,
    *,
    ident: int,
    login: str = "releaser",
    user_type: str = "User",
    updated: str = CREATED,
    app: Any = None,
) -> dict[str, Any]:
    return {
        "id": ident,
        "body": body,
        "user": {"login": login, "type": user_type},
        "author_association": "MEMBER",
        "created_at": CREATED,
        "updated_at": updated,
        "performed_via_github_app": app,
    }


def passing_records() -> list[dict[str, Any]]:
    return [
        comment(record_body("release-review"), ident=101),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]


def green_runs(head: str = HEAD) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """One completed, successful run of every light workflow and heavy suite at `head`, with green jobs."""
    runs: dict[str, list[dict[str, Any]]] = {}
    jobs: dict[str, list[dict[str, Any]]] = {}
    for number, name in enumerate((*LIGHT, *HEAVY), start=1):
        run_id = 1000 + number
        event = "push" if name in LIGHT else "workflow_dispatch"
        runs[name] = [{"id": run_id, "head_sha": head, "status": "completed", "conclusion": "success", "event": event}]
        jobs[str(run_id)] = [{"name": job, "conclusion": "success"} for job in JOBS[name]]
    return runs, jobs


def release_pull(**changes: Any) -> dict[str, Any]:
    pull: dict[str, Any] = {
        "state": "open",
        "head": {"sha": HEAD, "ref": "staging", "repo": {"full_name": REPO}},
        "base": {"ref": "main"},
    }
    pull.update(changes)
    return pull


def run_release_gate(
    tmp_path: Path,
    *,
    pull: dict[str, Any] | None = None,
    runs: dict[str, list[dict[str, Any]]] | None = None,
    jobs: dict[str, list[dict[str, Any]]] | None = None,
    comments: list[dict[str, Any]] | None = None,
    permissions: dict[str, Any] | None = None,
    recorder_files: dict[str, str] | None = None,
    default_branch: str = "develop",
    fail: list[str] | None = None,
    unfiltered: bool = False,
    number: str = "7",
    event: str = "pull_request",
    ref: str = "refs/pull/7/merge",
    ok: bool = True,
    output: list[str] | None = None,
    script: str | None = None,
) -> list[dict[str, str]]:
    """The statuses the gate posts, in order (`path`, `state`, `context`, `description`, `target_url`)."""
    default_runs, default_jobs = green_runs()
    (tmp_path / "gate.py").write_text(committed_script() if script is None else script, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)
    state = {
        "pull": pull or release_pull(),
        "runs": default_runs if runs is None else runs,
        "jobs": default_jobs if jobs is None else jobs,
        "comments": passing_records() if comments is None else comments,
        "permissions": PERMISSIONS if permissions is None else permissions,
        "recorder_files": {"develop": recorder_file(LISTED)} if recorder_files is None else recorder_files,
        "default_branch": default_branch,
        "fail": fail or [],
        "unfiltered": unfiltered,
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    log = tmp_path / "log"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_STATE": str(tmp_path / "state.json"),
        "FAKE_LOG": str(log),
        "REPO": REPO,
        "EVENT": event,
        "REF": ref,
        "PR": number,
        "RUN_URL": "https://github.com/DFXswiss/agent/actions/runs/1",
    }
    done = subprocess.run(
        [sys.executable, "-I", str(tmp_path / "gate.py")], env=env, capture_output=True, text=True, check=False
    )
    assert (done.returncode == 0) is ok, done.stdout + done.stderr
    if output is not None:
        output.append(done.stdout + done.stderr)
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def final(statuses: list[dict[str, str]]) -> str:
    """The state GitHub keeps for the context: the last one posted (none: the required status is missing)."""
    assert all(status["context"] == CONTEXT for status in statuses)
    assert all(status["path"] == f"repos/{REPO}/statuses/{HEAD}" for status in statuses)
    return statuses[-1]["state"] if statuses else "missing"


# --- the verdict --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        ("pull_request", "refs/pull/7/merge"),
        ("issue_comment", "refs/heads/develop"),
        ("workflow_run", "refs/heads/develop"),
        ("workflow_dispatch", "refs/heads/main"),
    ],
)
def test_a_complete_stage_3_is_success(tmp_path: Path, event: str, ref: str) -> None:
    statuses = run_release_gate(tmp_path, event=event, ref=ref)
    assert [status["state"] for status in statuses] == ["pending", "success"]
    assert all(len(status["description"]) <= 140 for status in statuses)
    assert statuses[-1]["target_url"] == "https://github.com/DFXswiss/agent/actions/runs/1"


@pytest.mark.parametrize(
    "ref", ["refs/heads/develop", "refs/heads/staging", "refs/heads/feature", "refs/heads/Main", ""]
)
def test_a_dispatch_outside_main_is_refused_and_posts_nothing(tmp_path: Path, ref: str) -> None:
    """A dispatch runs the workflow file of its branch: only main's copy may judge (a feature branch could carry a
    changed one). The job condition skips such a dispatch; the script refuses it as well."""
    output: list[str] = []
    assert run_release_gate(tmp_path, event="workflow_dispatch", ref=ref, ok=False, output=output) == []
    assert "a dispatch runs only on refs/heads/main" in output[0]


@pytest.mark.parametrize("workflow", [*LIGHT, *HEAVY])
def test_a_workflow_without_a_run_at_the_head_fails(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    runs[workflow] = []
    output: list[str] = []
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs, output=output)) == "failure"
    assert f"{workflow}: no run at {HEAD[:12]}" in output[0]


@pytest.mark.parametrize("workflow", HEAVY)
def test_a_heavy_suite_run_of_an_older_head_does_not_count(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    runs[workflow][0]["head_sha"] = OLDER
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs)) == "failure"
    # also when the API ignored the head filter, the script compares the head itself
    assert final(run_release_gate(tmp_path / "x", runs=runs, jobs=jobs, unfiltered=True)) == "failure"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required"])
@pytest.mark.parametrize("workflow", [*LIGHT, *HEAVY])
def test_a_newest_run_that_did_not_succeed_fails(tmp_path: Path, workflow: str, conclusion: str) -> None:
    runs, jobs = green_runs()
    runs[workflow][0]["conclusion"] = conclusion
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs)) == "failure"


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "requested", "pending"])
def test_a_newest_run_that_has_not_ended_fails(tmp_path: Path, status: str) -> None:
    runs, jobs = green_runs()
    runs["platform-web-e2e.yml"][0].update({"status": status, "conclusion": None})
    output: list[str] = []
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs, output=output)) == "failure"
    assert f"platform-web-e2e.yml: run 1006 is {status}" in output[0]


def test_the_newest_run_decides_not_an_older_green_one(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(
        {"id": 2000, "head_sha": HEAD, "status": "completed", "conclusion": "failure", "event": "workflow_dispatch"}
    )
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs)) == "failure"


def test_a_newer_green_run_after_a_failed_one_passes(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["test.yml"].insert(
        0, {"id": 900, "head_sha": HEAD, "status": "completed", "conclusion": "failure", "event": "workflow_dispatch"}
    )
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs)) == "success"


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure", None])
@pytest.mark.parametrize("workflow", [*LIGHT, *HEAVY])
@pytest.mark.parametrize("position", [0, -1])
def test_a_job_that_did_not_succeed_fails_a_green_run(
    tmp_path: Path, workflow: str, conclusion: str | None, position: int
) -> None:
    """A run's conclusion is `success` also when a job was skipped: every job of the latest attempt must have run and
    passed, the first and the final one alike."""
    runs, jobs = green_runs()
    jobs[str(runs[workflow][0]["id"])][position]["conclusion"] = conclusion
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs)) == "failure"


def test_skipped_guest_linux_fails(tmp_path: Path) -> None:
    """A manual run of platform-runner always selects the Linux guest tests (scripts/affected_tests.py,
    scripts/ci_plan.py), so a skipped `guest-linux` is no complete suite."""
    runs, jobs = green_runs()
    jobs[str(runs["platform-runner.yml"][0]["id"])][2]["conclusion"] = "skipped"
    output: list[str] = []
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs, output=output)) == "failure"
    assert "job 'guest-linux / guest-linux' of run 1004 ended skipped" in output[0]


@pytest.mark.parametrize("workflow", [*LIGHT, *HEAVY])
def test_a_run_without_jobs_fails(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    jobs[str(runs[workflow][0]["id"])] = []
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs)) == "failure"


@pytest.mark.parametrize("kind", ["release-review", "cloudflare-security-review"])
def test_a_missing_record_fails(tmp_path: Path, kind: str) -> None:
    comments = [item for item in passing_records() if kind not in item["body"]]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=comments, output=output)) == "failure"
    assert f"no {kind} record for {HEAD[:12]}" in output[0]


@pytest.mark.parametrize("kind", ["release-review", "cloudflare-security-review"])
def test_a_fail_record_fails_and_the_newest_record_decides(tmp_path: Path, kind: str) -> None:
    failed = comment(record_body(kind, result="fail"), ident=200)
    assert final(run_release_gate(tmp_path, comments=[*passing_records(), failed])) == "failure"
    passed_again = comment(record_body(kind), ident=300)
    assert final(run_release_gate(tmp_path / "again", comments=[*passing_records(), failed, passed_again])) == "success"
    # the order of the API answer does not matter: the comment ID decides
    shuffled = [passed_again, failed, *passing_records()][::-1]
    assert final(run_release_gate(tmp_path / "order", comments=shuffled)) == "success"


def test_a_record_of_another_head_does_not_count(tmp_path: Path) -> None:
    comments = [
        comment(record_body("release-review", head=OLDER), ident=101),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    assert final(run_release_gate(tmp_path, comments=comments)) == "failure"


@pytest.mark.parametrize(
    ("login", "user_type", "counts"),
    [
        ("releaser", "User", True),
        ("maintainer", "User", True),  # listed as `Maintainer`: logins compare without case
        ("admin", "User", True),
        ("reader", "User", False),
        ("triager", "User", False),
        ("stranger", "User", False),  # listed, but no collaborator: 404
        ("unlisted", "User", False),  # admin, but not in the list of recorders
        # a bot or an App never counts, also when it is listed and has write permission
        ("dfx-agent[bot]", "Bot", False),
        ("github-actions[bot]", "Bot", False),
        ("renovate[bot]", "Bot", False),
        ("releaser", "Bot", False),
        ("releaser", "Organization", False),
        ("releaser", "", False),
    ],
)
def test_only_a_listed_user_with_write_access_counts(tmp_path: Path, login: str, user_type: str, counts: bool) -> None:
    comments = [
        comment(record_body("release-review"), ident=101, login=login, user_type=user_type),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    assert final(run_release_gate(tmp_path, comments=comments)) == ("success" if counts else "failure")


def test_a_record_of_the_platform_app_is_refused_even_listed_with_write_permission(tmp_path: Path) -> None:
    comments = [
        comment(record_body("release-review"), ident=101, login="dfx-agent[bot]", user_type="Bot"),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=comments, output=output)) == "failure"
    assert "comment 101: the poster is no user; ignored" in output[0]
    assert f"no release-review record for {HEAD[:12]}" in output[0]


def test_an_edited_record_does_not_count(tmp_path: Path) -> None:
    """A correction is a new comment: an edited record (also an edit of a `fail` into a `pass`) is ignored."""
    comments = [
        comment(record_body("release-review"), ident=101, updated="2026-12-12T21:00:00Z"),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=comments, output=output)) == "failure"
    assert "comment 101: edited (a correction is a new comment); ignored" in output[0]
    # an edited later `fail` does not withdraw anything either, a new `fail` comment does
    edited_fail = comment(record_body("release-review", result="fail"), ident=200, updated="2026-12-12T21:00:00Z")
    assert final(run_release_gate(tmp_path / "fail", comments=[*passing_records(), edited_fail])) == "success"


@pytest.mark.parametrize("app", [{"id": 1, "slug": "some-app"}, {}, "x"])
def test_a_record_posted_through_an_app_does_not_count(tmp_path: Path, app: Any) -> None:
    comments = [
        comment(record_body("release-review"), ident=101, app=app),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=comments, output=output)) == "failure"
    assert "comment 101: posted through an App; ignored" in output[0]


@pytest.mark.parametrize(
    ("files", "note"),
    [
        ({}, "no .github/release-recorders.json on develop"),
        ({"develop": recorder_file([])}, "lists no recorder"),
        ({"develop": "[]"}, "is not a list of recorders"),
        ({"develop": "not json"}, "is not a list of recorders"),
        ({"develop": json.dumps({"recorders": "releaser"})}, "is not a list of recorders"),
        ({"develop": json.dumps({"recorders": ["releaser", ""]})}, "is not a list of recorders"),
        ({"develop": json.dumps({"recorders": ["releaser", 7]})}, "is not a list of recorders"),
        ({"develop": json.dumps({"recorders": ["releaser"], "extra": 1})}, "is not a list of recorders"),
        ({"develop": '{"recorders":["x"],"recorders":["releaser"]}'}, "is not a list of recorders"),
        # a list on the pull request's head branch or any branch but the default one does not count
        ({"staging": recorder_file(LISTED), "main": recorder_file(LISTED)}, "no .github/release-recorders.json"),
    ],
)
def test_no_usable_list_of_recorders_lets_no_record_count(tmp_path: Path, files: dict[str, str], note: str) -> None:
    output: list[str] = []
    assert final(run_release_gate(tmp_path, recorder_files=files, output=output)) == "failure"
    assert note in output[0]


def test_the_list_is_read_from_the_default_branch_whatever_its_name(tmp_path: Path) -> None:
    files = {"trunk": recorder_file(["releaser"]), "develop": recorder_file([])}
    assert final(run_release_gate(tmp_path, recorder_files=files, default_branch="trunk")) == "success"


def test_a_read_error_of_the_list_leaves_the_status_pending(tmp_path: Path) -> None:
    assert final(run_release_gate(tmp_path, fail=["release-recorders.json"], ok=False)) == "pending"


def test_a_fail_record_of_a_poster_without_write_access_changes_nothing(tmp_path: Path) -> None:
    comments = [*passing_records(), comment(record_body("release-review", result="fail"), ident=400, login="reader")]
    assert final(run_release_gate(tmp_path, comments=comments)) == "success"


MALFORMED = {
    "duplicate-key": "<!-- A38-RELEASE-RECORD:v1 "
    + '{"kind":"release-review","head":"'
    + HEAD
    + '","result":"fail","result":"pass"} -->',
    "extra-key": record_body("release-review", note="x"),
    "missing-key": "<!-- A38-RELEASE-RECORD:v1 " + '{"kind":"release-review","head":"' + HEAD + '"} -->',
    "two-markers": record_body("release-review") + record_body("release-review"),
    "upper-case-head": record_body("release-review", head=HEAD.upper()),
    "short-head": record_body("release-review", head=HEAD[:12]),
    "unknown-kind": record_body("security-review"),
    "other-result": record_body("release-review", result="passed"),
    "boolean-result": "<!-- A38-RELEASE-RECORD:v1 "
    + '{"kind":"release-review","head":"'
    + HEAD
    + '","result":true} -->',
    "other-version": record_body("release-review").replace(":v1 ", ":v2 "),
    "no-space-before-end": record_body("release-review").replace("} -->", "}-->"),
    "split-over-lines": record_body("release-review").replace(',"result"', ',\n"result"'),
    "not-an-object": "<!-- A38-RELEASE-RECORD:v1 {} -->",
    "nan": "<!-- A38-RELEASE-RECORD:v1 " + '{"kind":"release-review","head":"' + HEAD + '","result":NaN} -->',
}


@pytest.mark.parametrize("label", sorted(MALFORMED))
def test_a_malformed_record_does_not_count(tmp_path: Path, label: str) -> None:
    comments = [
        comment(MALFORMED[label], ident=101),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    assert final(run_release_gate(tmp_path, comments=comments)) == "failure"


@pytest.mark.parametrize(
    "changes",
    [
        {"head": {"sha": HEAD, "ref": "develop", "repo": {"full_name": REPO}}},
        {"head": {"sha": HEAD, "ref": "Staging", "repo": {"full_name": REPO}}},
        {"head": {"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}}},
        {"head": {"sha": HEAD, "ref": "staging", "repo": None}},
    ],
)
def test_a_pull_request_into_main_that_is_no_release_pull_request_fails(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    output: list[str] = []
    assert final(run_release_gate(tmp_path, pull=release_pull(**changes), output=output)) == "failure"
    assert "the head is not staging of this repository" in output[0]


@pytest.mark.parametrize("base", ["develop", "staging", "Main", None])
def test_a_pull_request_into_another_base_gets_no_status(tmp_path: Path, base: str | None) -> None:
    """A record comment on a pull request into develop starts the job (its condition cannot read the base): the
    script reads the pull request and posts nothing."""
    pull = release_pull(base={"ref": base} if base is not None else {})
    output: list[str] = []
    assert run_release_gate(tmp_path, pull=pull, event="issue_comment", output=output) == []
    assert "does not target main; nothing posted" in output[0]


def test_a_closed_pull_request_gets_no_status(tmp_path: Path) -> None:
    assert run_release_gate(tmp_path, pull=release_pull(state="closed")) == []


@pytest.mark.parametrize("number", ["", "x", "-7", "7a"])
def test_no_pull_request_number_fails_and_posts_nothing(tmp_path: Path, number: str) -> None:
    assert run_release_gate(tmp_path, number=number, ok=False) == []


@pytest.mark.parametrize(
    "path",
    [
        "/actions/workflows/platform-web.yml/runs",
        "/actions/runs/1003/jobs",
        "/issues/7/comments",
        "/collaborators/",
        "release-recorders.json",
    ],
)
def test_a_read_error_fails_the_run_and_leaves_the_status_pending(tmp_path: Path, path: str) -> None:
    """Fail closed: the run breaks after `pending`, which blocks the merge."""
    assert final(run_release_gate(tmp_path, fail=[path], ok=False)) == "pending"


def test_a_failed_post_of_pending_posts_no_verdict(tmp_path: Path) -> None:
    assert run_release_gate(tmp_path, fail=["/statuses/"], ok=False) == []


# --- the workflow around the script ---------------------------------------------------------------------------------


def workflows() -> dict[str, dict[Any, Any]]:
    return {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(WORKFLOWS.glob("*.y*ml"))}


def triggers(data: dict[Any, Any]) -> dict[str, Any]:
    on = data[True] if True in data else data["on"]
    return dict.fromkeys(on) if isinstance(on, list) else ({on: None} if isinstance(on, str) else dict(on))


def normal(text: str) -> str:
    return " ".join(text.split())


def script_constant(name: str) -> Any:
    for node in ast.parse(committed_script()).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"no constant {name}")


def test_the_gate_covers_every_heavy_suite_of_the_repository() -> None:
    """No gap: every workflow that starts only by hand and is no control or gate workflow is a heavy suite the gate
    requires (`platform-guest-linux` runs inside `platform-runner`, whose every job must succeed). A heavy suite added
    later fails here until the gate requires it."""
    manual = {name for name, data in workflows().items() if set(triggers(data)) == {"workflow_dispatch"}}
    assert set(script_constant("HEAVY")) == manual
    assert set(triggers(workflows()["platform-guest-linux.yml"])) == {"workflow_call", "workflow_dispatch"}
    assert "./.github/workflows/platform-guest-linux.yml" in GATE.with_name("platform-runner.yml").read_text()


def test_the_gate_covers_every_light_workflow() -> None:
    """The light workflows run on a push to develop, staging and main; the release pull request takes their result
    from the push run of its head (ADR-957)."""
    light = {
        name
        for name, data in workflows().items()
        if set((triggers(data).get("push") or {}).get("branches") or []) == {"develop", "staging", "main"}
    }
    assert set(script_constant("LIGHT")) == light


def test_the_gate_requires_both_records_and_reads_the_list_of_the_default_branch() -> None:
    assert script_constant("KINDS") == ("release-review", "cloudflare-security-review")
    assert script_constant("RESULTS") == ("pass", "fail")
    assert script_constant("CONTEXT") == CONTEXT
    assert script_constant("RECORDERS_FILE") == ".github/release-recorders.json"
    assert script_constant("DISPATCH_REF") == "refs/heads/main"
    assert "MAY_SKIP" not in committed_script()


def test_the_committed_list_of_recorders_has_the_schema() -> None:
    """The list ships empty (no record counts until the owner names the recorders); whatever it holds, it is an object
    with exactly the key `recorders`, a list of logins."""
    data = json.loads(RECORDERS.read_text(encoding="utf-8"))
    assert set(data) == {"recorders"}
    assert isinstance(data["recorders"], list)
    assert all(isinstance(name, str) and name for name in data["recorders"])


def test_the_gate_starts_nothing_and_checks_out_nothing() -> None:
    data = workflows()["platform-release-gate.yml"]
    [job] = data["jobs"].values()
    assert [set(step) for step in job["steps"]] == [{"name", "shell", "env", "run"}]
    assert "uses" not in job
    assert "services" not in job
    assert "container" not in job
    script = committed_script()
    for forbidden in ("workflow run", "/dispatches", "rerun", "checkout", "${{"):
        assert forbidden not in script, forbidden
    assert data["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "read",
        "pull-requests": "read",
        "statuses": "write",
    }


def test_no_other_workflow_of_this_repository_asks_for_statuses() -> None:
    """No other committed workflow or job asks for `statuses: write` (or `write-all`). This does not make the status
    unforgeable: a token outside this repository's workflows (an App, a personal or repository token) or a workflow of
    a feature branch can post it; the ruleset of main pins its source to GitHub Actions and, where available, requires
    this workflow file of main to pass (the admin settings of the pull request)."""
    for name, data in workflows().items():
        assert "permissions" in data, name
        scopes = [data.get("permissions")] + [job.get("permissions") for job in data["jobs"].values()]
        for scope in scopes:
            if name == "platform-release-gate.yml" and scope is data.get("permissions"):
                continue
            assert scope != "write-all", name
            assert not (isinstance(scope, dict) and scope.get("statuses") == "write"), name


def test_no_job_carries_the_name_of_the_required_status() -> None:
    """A required check matches a check run of the same name as well: no job may be named `a38/release-gate`."""
    for name, data in workflows().items():
        for job_id, job in data["jobs"].items():
            assert str(job.get("name") or job_id) != CONTEXT, f"{name}/{job_id}"


def test_the_gate_runs_on_every_new_head_of_the_release_pull_request() -> None:
    """The gate judges again on every event that can change the verdict: a newer head (`synchronize`), a record
    comment created, edited or deleted, a completed run of any of the six judged workflows, and a dispatch."""
    on = triggers(workflows()["platform-release-gate.yml"])
    assert on["pull_request"] == {
        "branches": ["main"],
        "types": ["opened", "reopened", "synchronize", "edited", "ready_for_review"],
    }
    assert on["issue_comment"] == {"types": ["created", "edited", "deleted"]}
    names = [workflows()[name]["name"] for name in (*LIGHT, *HEAVY)]
    assert on["workflow_run"] == {"workflows": names, "types": ["completed"]}
    assert set(on) == {"pull_request", "issue_comment", "workflow_run", "workflow_dispatch"}
    condition = normal(workflows()["platform-release-gate.yml"]["jobs"]["gate"]["if"])
    assert "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main')" in condition
    assert "github.event.issue.pull_request && contains(github.event.comment.body, '<!-- A38-RELEASE-RECORD:v1 ')" in (
        condition
    )
    assert "github.event.workflow_run.head_branch == 'staging'" in condition


def test_every_judging_run_of_a_pull_request_shares_one_group() -> None:
    """All judging runs of one pull request (its event, a record comment, a completed suite naming it, a dispatch)
    serialize in `pr-<number>` and the newest judges last; every skipped run has a group of its own and cancels
    nothing."""
    data = workflows()["platform-release-gate.yml"]
    group = normal(data["concurrency"]["group"])
    condition = normal(data["jobs"]["gate"]["if"])
    # the group's choice between `pr-<number>` and `none-<run id>` is the job condition itself
    assert f"${{{{ github.workflow }}}}-${{{{ ({condition}) && " in group
    assert (
        "format('pr-{0}', github.event.pull_request.number || github.event.issue.number || inputs.pr || "
        "github.event.workflow_run.pull_requests[0].number) || format('none-{0}', github.run_id)"
    ) in group
    assert data["concurrency"]["cancel-in-progress"] is True
    env = data["jobs"]["gate"]["steps"][0]["env"]
    assert normal(env["PR"]) == (
        "${{ github.event.pull_request.number || github.event.issue.number || inputs.pr || "
        "github.event.workflow_run.pull_requests[0].number }}"
    )


# --- mutation proof: each change of one rule of the script makes a test of this file fail -------------------------

MUTATIONS = (
    ("drop-e2e", '"platform-web.yml", "platform-web-e2e.yml")', '"platform-web.yml")'),
    ("drop-light", 'LIGHT = ("platform-static.yml", "platform-pr-check.yml")', 'LIGHT = ("platform-static.yml",)'),
    ("drop-cloudflare", 'KINDS = ("release-review", "cloudflare-security-review")', 'KINDS = ("release-review",)'),
    ("any-head", "if found is None or found[1] != head:", "if found is None:"),
    ("oldest-run", 'run = max(runs, key=lambda item: item["id"])', 'run = min(runs, key=lambda item: item["id"])'),
    ("no-head-filter", 'if run.get("head_sha") == head]', "]"),
    ("no-job-check", "for job in jobs:", "for job in []:"),
    ("no-jobs-allowed", "if not jobs:", "if False:"),
    (
        "skip-allowed",
        'if job.get("conclusion") != "success":',
        'if job.get("conclusion") not in ("success", "skipped"):',
    ),
    ("no-writer-check", 'return None if known[login] else f"{login} has no write access"', "return None"),
    ("reader-counts", 'WRITERS = {"write", "maintain", "admin"}', 'WRITERS = {"read", "write", "maintain", "admin"}'),
    ("bot-by-permission", 'if user.get("type") != "User" or', "if False or"),
    (
        "platform-app-allowed",
        'if user.get("type") != "User" or',
        'if (user.get("type") != "User" and login != "dfx-agent[bot]") or',
    ),
    ("edited-counts", 'if comment.get("updated_at") != comment.get("created_at"):', "if False:"),
    ("app-counts", 'if comment.get("performed_via_github_app") is not None:', "if False:"),
    ("no-recorder-check", "if login.lower() not in allowed:", "if False:"),
    ("list-from-head", 'default = api(f"repos/{repo}")["default_branch"]', 'default = "staging"'),
    ("dispatch-any-ref", 'if os.environ.get("EVENT") == "workflow_dispatch" and', "if False and"),
    (
        "first-record",
        'newest[found[0]] = (comment["id"], found[2])',
        'newest.setdefault(found[0], (comment["id"], found[2]))',
    ),
    ("fail-counts", 'elif newest[kind][1] != "pass":', "elif False:"),
    ("any-base", 'if (pull.get("base") or {}).get("ref") != "main":', "if False:"),
    ("any-head-branch", 'if pull["head"].get("ref") != "staging" or', "if False and"),
    ("no-pending", 'post(repo, head, "pending", "A38 stage 3: judging this head")', "pass"),
    ("success-always", 'post(repo, head, "failure", f"A38 stage 3 incomplete', 'post(repo, head, "success", f"x'),
    ("loose-keys", 'set(data) != {"kind", "head", "result"}', 'not {"kind", "head", "result"} <= set(data)'),
)


def _mutated(old: str, new: str) -> str:
    script = committed_script()
    assert old in script, old
    return script.replace(old, new, 1)


SCENARIOS: dict[str, Any] = {}


def scenario(func: Any) -> Any:
    SCENARIOS[func.__name__] = func
    return func


def _with_release_review(tmp_path: Path, script: str, item: dict[str, Any], **kwargs: Any) -> bool:
    """The gate fails when the release review record is `item` and the Cloudflare record is valid."""
    comments = [item, comment(record_body("cloudflare-security-review"), ident=102)]
    return final(run_release_gate(tmp_path, comments=comments, script=script, **kwargs)) == "failure"


@scenario
def e2e_missing(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-web-e2e.yml"] = []
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def pr_check_missing(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-pr-check.yml"] = []
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def cloudflare_missing(tmp_path: Path, script: str) -> bool:
    comments = [comment(record_body("release-review"), ident=101)]
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "failure"


@scenario
def record_of_older_head(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review", head=OLDER), ident=101))


@scenario
def newest_run_failed(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(
        {"id": 2000, "head_sha": HEAD, "status": "completed", "conclusion": "failure", "event": "workflow_dispatch"}
    )
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def run_of_older_head_unfiltered(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"][0]["head_sha"] = OLDER
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, unfiltered=True, script=script)) == "failure"


@scenario
def final_job_skipped(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-static.yml"][0]["id"])][-1]["conclusion"] = "skipped"
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def guest_linux_skipped(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-runner.yml"][0]["id"])][2]["conclusion"] = "skipped"
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def run_without_jobs(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-web.yml"][0]["id"])] = []
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def reader_record(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review"), ident=101, login="reader"))


@scenario
def platform_app_record(tmp_path: Path, script: str) -> bool:
    """The platform App's record is refused although it is listed and its login has write permission in the fake."""
    item = comment(record_body("release-review"), ident=101, login="dfx-agent[bot]", user_type="Bot")
    return _with_release_review(tmp_path, script, item)


@scenario
def edited_record(tmp_path: Path, script: str) -> bool:
    item = comment(record_body("release-review"), ident=101, updated="2026-12-12T21:00:00Z")
    return _with_release_review(tmp_path, script, item)


@scenario
def app_posted_record(tmp_path: Path, script: str) -> bool:
    item = comment(record_body("release-review"), ident=101, app={"id": 1, "slug": "some-app"})
    return _with_release_review(tmp_path, script, item)


@scenario
def unlisted_admin_record(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review"), ident=101, login="unlisted"))


@scenario
def list_only_on_the_head(tmp_path: Path, script: str) -> bool:
    """The default branch lists nobody; the pull request's head branch `staging` lists the poster: no record counts."""
    files = {"develop": recorder_file([]), "staging": recorder_file(LISTED)}
    return final(run_release_gate(tmp_path, recorder_files=files, script=script)) == "failure"


@scenario
def dispatch_from_a_feature_branch(tmp_path: Path, script: str) -> bool:
    try:
        statuses = run_release_gate(
            tmp_path, event="workflow_dispatch", ref="refs/heads/feature", ok=False, script=script
        )
    except AssertionError:
        return False
    return statuses == []


@scenario
def later_fail_record(tmp_path: Path, script: str) -> bool:
    comments = [*passing_records(), comment(record_body("release-review", result="fail"), ident=200)]
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "failure"


@scenario
def fail_record_only(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review", result="fail"), ident=101))


@scenario
def base_develop(tmp_path: Path, script: str) -> bool:
    pull = release_pull(base={"ref": "develop"})
    return run_release_gate(tmp_path, pull=pull, event="issue_comment", script=script) == []


@scenario
def head_from_fork(tmp_path: Path, script: str) -> bool:
    pull = release_pull(head={"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}})
    return final(run_release_gate(tmp_path, pull=pull, script=script)) == "failure"


@scenario
def read_error_leaves_pending(tmp_path: Path, script: str) -> bool:
    statuses = run_release_gate(tmp_path, fail=["/issues/7/comments"], ok=False, script=script)
    return final(statuses) == "pending"


@scenario
def extra_key_record(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review", note="x"), ident=101))


MUTATION_SCENARIO = {
    "drop-e2e": "e2e_missing",
    "drop-light": "pr_check_missing",
    "drop-cloudflare": "cloudflare_missing",
    "any-head": "record_of_older_head",
    "oldest-run": "newest_run_failed",
    "no-head-filter": "run_of_older_head_unfiltered",
    "no-job-check": "final_job_skipped",
    "no-jobs-allowed": "run_without_jobs",
    "skip-allowed": "guest_linux_skipped",
    "no-writer-check": "reader_record",
    "reader-counts": "reader_record",
    "bot-by-permission": "platform_app_record",
    "platform-app-allowed": "platform_app_record",
    "edited-counts": "edited_record",
    "app-counts": "app_posted_record",
    "no-recorder-check": "unlisted_admin_record",
    "list-from-head": "list_only_on_the_head",
    "dispatch-any-ref": "dispatch_from_a_feature_branch",
    "first-record": "later_fail_record",
    "fail-counts": "fail_record_only",
    "any-base": "base_develop",
    "any-head-branch": "head_from_fork",
    "no-pending": "read_error_leaves_pending",
    "success-always": "e2e_missing",
    "loose-keys": "extra_key_record",
}


def test_every_mutation_has_a_scenario() -> None:
    assert set(MUTATION_SCENARIO) == {label for label, _old, _new in MUTATIONS}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_the_committed_script_holds_every_scenario(tmp_path: Path, name: str) -> None:
    assert SCENARIOS[name](tmp_path, committed_script())


@pytest.mark.parametrize(("label", "old", "new"), MUTATIONS, ids=[label for label, _old, _new in MUTATIONS])
def test_a_mutation_of_the_script_breaks_its_scenario(tmp_path: Path, label: str, old: str, new: str) -> None:
    """The mutation proof: with the rule changed, the scenario that guards it no longer holds."""
    mutated = _mutated(old, new)
    try:
        held = SCENARIOS[MUTATION_SCENARIO[label]](tmp_path, mutated)
    except AssertionError:
        held = False  # the scenario's own run already failed, e.g. an unexpected exit code
    assert not held, label
