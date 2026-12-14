"""A38 stage 3 (docs/a38.md "Test and review protocol", ADR-1065): the release gate `platform-release-gate.yml`.

The gate's script runs as GitHub runs it (`python3 -I <file>`) with a fake `gh` that serves the open release pull
requests, the workflow runs of a head, their jobs, the comments and the collaborator permissions, logs every call and
records every commit status the script posts. The recorders come from the environment (the repository variable
A38_RELEASE_RECORDERS), never from a file. The status `a38/release-gate` is what the ruleset of main requires: it may
end `success` only when every light workflow and every heavy suite has a green newest run at the exact head and, for
the release review and the Cloudflare security review each, no listed recorder's newest entry is `fail` or `blocked`
and at least one is `pass` (the record rule). The mutation tests at the end change one rule of the script each and
show that a test of this file then fails.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = WORKFLOWS / "platform-release-gate.yml"
CONTEXT = "a38/release-gate"
REPO = "DFXswiss/agent"
OURS = {"full_name": REPO}
HEAD = "c" * 40
OLDER = "d" * 40
OTHER = "e" * 40
CREATED = "2026-12-12T20:00:00Z"
EDITED_AT = "2026-12-12T21:00:00Z"
MARKER = "<!-- A38-RELEASE-RECORD:v1 "
PULLS = "repos/DFXswiss/agent/pulls?state=open&base=main&head=DFXswiss:staging&per_page=100"
LIGHT = ("platform-static.yml", "platform-pr-check.yml")
HEAVY = ("test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml")
JOBS = {
    "platform-static.yml": ["static"],
    "platform-pr-check.yml": ["check"],
    "test.yml": ["pytest 1/4", "pytest 2/4", "pytest 3/4", "pytest 4/4", "timing", "pytest"],
    "platform-runner.yml": ["plan", "platform tests 1/39", "guest-linux / guest-linux", "combine"],
    "platform-web.yml": ["web"],
    "platform-web-e2e.yml": ["e2e"],
}
"""The jobs a green run of each workflow has (names as the jobs API gives them)."""

FAKE_GH = r"""
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a") as calls:
    calls.write(json.dumps(args) + "\n")
assert args[0] == "api", args
def fail(path):
    for part in state.get("fail", []):
        if part in path:
            sys.stderr.write("gh: Server Error (HTTP 500)\n")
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
path = [arg for arg in args[1:] if not arg.startswith("-") and arg not in (".[] | tojson", ".jobs[] | tojson")][0]
fail(path)
if path == "repos/DFXswiss/agent/pulls?state=open&base=main&head=DFXswiss:staging&per_page=100":
    assert paginate
    for pull in state["pulls"]:
        head = pull.get("head") or {}
        release = (
            pull.get("state") == "open" and (pull.get("base") or {}).get("ref") == "main"
            and head.get("ref") == "staging" and (head.get("repo") or {}).get("full_name") == "DFXswiss/agent"
        )
        if release or state.get("unfiltered_pulls"):
            print(json.dumps(pull))
elif path.startswith("repos/DFXswiss/agent/pulls/") and path.rsplit("/", 1)[1].isdigit():
    found = [pull for pull in state["pulls"] if str(pull.get("number")) == path.rsplit("/", 1)[1]]
    if not found:
        sys.stderr.write("gh: Not Found (HTTP 404)\n")
        sys.exit(1)
    print(json.dumps(found[0]))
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
elif path.startswith("repos/DFXswiss/agent/issues/") and path.endswith("/comments?per_page=100"):
    assert paginate
    number = path.split("/issues/", 1)[1].split("/", 1)[0]
    for comment in state["comments"].get(number, []):
        print(json.dumps(comment))
elif "/collaborators/" in path and path.endswith("/permission"):
    login = path.split("/collaborators/", 1)[1].rsplit("/", 1)[0]
    answer = state["permissions"].get(login)
    if answer is None:
        sys.stderr.write("gh: Not Found (HTTP 404)\n")
        sys.exit(1)
    if answer == "HTTP 500 with 404":
        sys.stdout.write("404")
        sys.stderr.write("gh: Server Error (HTTP 500): request 404-c0ffee failed (404 retries)\n")
        sys.exit(1)
    print(json.dumps(answer))
else:
    sys.exit(f"unexpected {args}")
"""

PERMISSIONS = {
    "releaser": {"permission": "write"},
    "Maintainer": {"permission": "maintain"},
    "admin": {"permission": "admin"},
    "reader": {"permission": "read"},
    "triager": {"permission": "triage"},
    "unlisted": {"permission": "admin"},
    "dfx-agent[bot]": {"permission": "write"},
    "renovate[bot]": {"permission": "write"},
}
LISTED = '["releaser", "maintainer", "admin", "reader", "triager", "stranger"]'
"""The value of A38_RELEASE_RECORDERS in the fake (`maintainer` lists the poster `Maintainer`: logins compare without
case); every poster the tests use is listed except `unlisted` and the bots, so the other rules are tested on their
own."""


def committed_script() -> str:
    step = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][0]
    assert step["shell"] == "python3 -I {0}"
    return str(step["run"])


def record_body(kind: str, head: str = HEAD, result: str = "pass", **extra: Any) -> str:
    data = {"kind": kind, "head": head, "result": result, **extra}
    return f"Release record.\n\n{MARKER}{json.dumps(data, separators=(',', ':'))} -->\n"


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


def passing_records(head: str = HEAD) -> list[dict[str, Any]]:
    return [
        comment(record_body("release-review", head=head), ident=101),
        comment(record_body("cloudflare-security-review", head=head), ident=102),
    ]


def green_runs(*heads: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """One completed, successful run of every light workflow and heavy suite at each head, with green jobs."""
    runs: dict[str, list[dict[str, Any]]] = {name: [] for name in (*LIGHT, *HEAVY)}
    jobs: dict[str, list[dict[str, Any]]] = {}
    for offset, head in enumerate(heads or (HEAD,)):
        for number, name in enumerate((*LIGHT, *HEAVY), start=1):
            run_id = 1000 + 100 * offset + number
            event = "push" if name in LIGHT else "workflow_dispatch"
            run = {
                "id": run_id,
                "head_sha": head,
                "status": "completed",
                "conclusion": "success",
                "event": event,
                "head_repository": OURS,
            }
            runs[name].append(run)
            jobs[str(run_id)] = [{"name": job, "conclusion": "success"} for job in JOBS[name]]
    return runs, jobs


def release_pull(**changes: Any) -> dict[str, Any]:
    pull: dict[str, Any] = {
        "number": 7,
        "state": "open",
        "head": {"sha": HEAD, "ref": "staging", "repo": {"full_name": REPO}},
        "base": {"ref": "main"},
    }
    pull.update(changes)
    return pull


def run_release_gate(
    tmp_path: Path,
    *,
    pulls: list[dict[str, Any]] | None = None,
    runs: dict[str, list[dict[str, Any]]] | None = None,
    jobs: dict[str, list[dict[str, Any]]] | None = None,
    comments: list[dict[str, Any]] | dict[str, list[dict[str, Any]]] | None = None,
    permissions: dict[str, Any] | None = None,
    recorders: str | None = LISTED,
    fail: list[str] | None = None,
    unfiltered: bool = False,
    unfiltered_pulls: bool = False,
    event: str = "issue_comment",
    ref: str = "refs/heads/develop",
    event_pr: str = "7",
    event_head: str = HEAD,
    ok: bool | None = None,
    output: list[str] | None = None,
    calls: list[list[str]] | None = None,
    script: str | None = None,
) -> list[dict[str, str]]:
    """The statuses the gate posts, in order (`path`, `state`, `context`, `description`, `target_url`); `recorders`
    None leaves A38_RELEASE_RECORDERS unset; `comments` as a list are those of pull request 7; `event_pr` and
    `event_head` are the event's pull request and head (only a `pull_request` event has them).

    The exit code is checked on every run: `ok` None expects the job to end green exactly when every head it posted
    ends `success` and it judged something or the event is no `pull_request` (a judged pull request that did not pass,
    and a `pull_request` run that judged nothing, end red); `ok` True or False overrides that."""
    default_runs, default_jobs = green_runs()
    tmp_path.mkdir(parents=True, exist_ok=True)  # a second run of one test gets a directory below its `tmp_path`
    (tmp_path / "gate.py").write_text(committed_script() if script is None else script, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)
    given = passing_records() if comments is None else comments
    state = {
        "pulls": [release_pull()] if pulls is None else pulls,
        "runs": default_runs if runs is None else runs,
        "jobs": default_jobs if jobs is None else jobs,
        "comments": given if isinstance(given, dict) else {"7": given},
        "permissions": PERMISSIONS if permissions is None else permissions,
        "fail": fail or [],
        "unfiltered": unfiltered,
        "unfiltered_pulls": unfiltered_pulls,
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    log, call_log = tmp_path / "log", tmp_path / "calls"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_STATE": str(tmp_path / "state.json"),
        "FAKE_LOG": str(log),
        "FAKE_CALLS": str(call_log),
        "REPO": REPO,
        "EVENT": event,
        "REF": ref,
        "EVENT_PR": event_pr if event == "pull_request" else "",
        "EVENT_HEAD": event_head if event == "pull_request" else "",
        "RUN_URL": "https://github.com/DFXswiss/agent/actions/runs/1",
    }
    if recorders is not None:
        env["RECORDERS"] = recorders
    done = subprocess.run(
        [sys.executable, "-I", str(tmp_path / "gate.py")], env=env, capture_output=True, text=True, check=False
    )
    statuses = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    finals = {status["path"]: status["state"] for status in statuses}
    # the required run (`pull_request`) posts only `failure`: it judged and passed when it printed its success line
    passed_quietly = (
        event == "pull_request"
        and not finals
        and re.search(r"release gate: [0-9a-f]{40} success", done.stdout) is not None
    )
    green = all(state == "success" for state in finals.values()) and (
        bool(finals) or event != "pull_request" or passed_quietly
    )
    assert (done.returncode == 0) is (green if ok is None else ok), done.stdout + done.stderr
    if output is not None:
        output.append(done.stdout + done.stderr)
    if calls is not None and call_log.exists():
        calls.extend(json.loads(line) for line in call_log.read_text().splitlines())
    return statuses


def final(statuses: list[dict[str, str]], head: str = HEAD) -> str:
    """The state GitHub keeps for the context on `head`: the last one posted (none: the required status is missing)."""
    assert all(status["context"] == CONTEXT for status in statuses)
    mine = [status for status in statuses if status["path"] == f"repos/{REPO}/statuses/{head}"]
    return mine[-1]["state"] if mine else "missing"


# --- which pull request it judges ---------------------------------------------------------------------------------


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
    """Every event judges the open release pull request found through the API: a completed manual suite run on staging
    names no pull request, a record comment may be on another pull request, and a dispatch names none."""
    output: list[str] = []
    statuses = run_release_gate(tmp_path, event=event, ref=ref, ok=True, output=output)
    if event == "pull_request":
        # the required run passes by its job alone and posts no status (see the shared-group test below)
        assert statuses == []
        assert f"release gate: {HEAD} success" in output[0]
        return
    assert [status["state"] for status in statuses] == ["pending", "success"]
    assert all(status["path"] == f"repos/{REPO}/statuses/{HEAD}" for status in statuses)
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


@pytest.mark.parametrize("event", ["issue_comment", "workflow_run"])
def test_no_open_release_pull_request_posts_nothing_and_ends_green(tmp_path: Path, event: str) -> None:
    output: list[str] = []
    assert run_release_gate(tmp_path, pulls=[], event=event, ok=True, output=output) == []
    assert "no open release pull request staging -> main; nothing posted" in output[0]


@pytest.mark.parametrize(
    "pull",
    [
        release_pull(base={"ref": "develop"}),
        release_pull(base={"ref": "Main"}),
        release_pull(state="closed"),
        release_pull(base={}),
    ],
)
def test_a_pull_request_that_is_not_open_into_main_gets_no_status(tmp_path: Path, pull: dict[str, Any]) -> None:
    """Also when the API ignored the query's filter, the lookup keeps only open pull requests into main and ends green;
    the `pull_request` run of such a pull request judged nothing and ends red."""
    assert run_release_gate(tmp_path, pulls=[pull], unfiltered_pulls=True, event="issue_comment", ok=True) == []
    output: list[str] = []
    assert run_release_gate(tmp_path / "pr", pulls=[pull], event="pull_request", ok=False, output=output) == []
    assert "pull request 7 is not open into main; nothing posted" in output[0]


@pytest.mark.parametrize("event", ["pull_request", "issue_comment"])
@pytest.mark.parametrize(
    "head",
    [
        {"sha": HEAD, "ref": "develop", "repo": {"full_name": REPO}},
        {"sha": HEAD, "ref": "Staging", "repo": {"full_name": REPO}},
        {"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}},
        {"sha": HEAD, "ref": "staging", "repo": None},
    ],
)
def test_a_pull_request_into_main_that_is_no_release_pull_request_fails(
    tmp_path: Path, head: dict[str, Any], event: str
) -> None:
    """The event's own pull request, or a lookup whose head filter the API ignored: a pull request into main that is
    not staging of this repository fails, and the job ends red."""
    output: list[str] = []
    pulls = [release_pull(head=head)]
    statuses = run_release_gate(tmp_path, pulls=pulls, unfiltered_pulls=True, event=event, ok=False, output=output)
    assert final(statuses) == "failure"
    assert "the head is not staging of this repository" in output[0]


def _two_release_pulls() -> dict[str, Any]:
    runs, jobs = green_runs(HEAD, OTHER)
    pulls = [release_pull(), release_pull(number=8, head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    comments = {"7": passing_records()[:1], "8": passing_records(OTHER)}
    return {"pulls": pulls, "runs": runs, "jobs": jobs, "comments": comments}


def test_every_open_release_pull_request_is_judged_on_its_own(tmp_path: Path) -> None:
    statuses = run_release_gate(tmp_path, event="issue_comment", ok=False, **_two_release_pulls())
    assert final(statuses, HEAD) == "failure"
    assert final(statuses, OTHER) == "success"


def test_a_pull_request_run_judges_exactly_its_own_pull_request(tmp_path: Path) -> None:
    """The required run judges the pull request and head of its event, not every release pull request: pull request
    7 fails, but the run of pull request 8 judges only 8, posts nothing (it passed) and ends green."""
    output: list[str] = []
    statuses = run_release_gate(
        tmp_path, event="pull_request", event_pr="8", event_head=OTHER, ok=True, output=output, **_two_release_pulls()
    )
    assert statuses == []
    assert f"release gate: {OTHER} success" in output[0]
    assert f"release gate: {HEAD}" not in output[0]


def test_the_required_run_posts_only_failure(tmp_path: Path) -> None:
    """The required run is in its own group, next to the shared `release` group: its `pending` or `success` could
    overwrite a newer `failure` a `release` run posted meanwhile, so it posts neither, only `failure`. A passing
    required run is green by its job and leaves the status to the `release` runs."""
    output: list[str] = []
    assert run_release_gate(tmp_path, event="pull_request", ok=True, output=output) == []
    assert "the required run posts no success status" in output[0]
    statuses = run_release_gate(tmp_path / "fail", event="pull_request", comments=[], ok=False)
    assert [status["state"] for status in statuses] == ["failure"]


def test_a_pull_request_run_whose_head_moved_ends_red_without_a_status(tmp_path: Path) -> None:
    """The event names an older head than the pull request has now: the run judges nothing and ends red; the newer
    head's own run judges it."""
    output: list[str] = []
    assert run_release_gate(tmp_path, event="pull_request", event_head=OLDER, ok=False, output=output) == []
    assert f"pull request 7 moved from {OLDER} to {HEAD}; the newer run judges" in output[0]


@pytest.mark.parametrize(("event_pr", "event_head"), [("", HEAD), ("x", HEAD), ("7", ""), ("7", HEAD[:12])])
def test_a_pull_request_run_without_its_pull_request_and_head_ends_red(
    tmp_path: Path, event_pr: str, event_head: str
) -> None:
    statuses = run_release_gate(tmp_path, event="pull_request", event_pr=event_pr, event_head=event_head, ok=False)
    assert statuses == []


@pytest.mark.parametrize("event", ["pull_request", "issue_comment", "workflow_run", "workflow_dispatch"])
def test_a_judgement_that_did_not_pass_ends_red(tmp_path: Path, event: str) -> None:
    """Exit 1 whenever a judged pull request has reasons: the run main's ruleset requires is red, not only the
    status."""
    ref = "refs/heads/main" if event == "workflow_dispatch" else "refs/pull/7/merge"
    statuses = run_release_gate(tmp_path, comments=[], event=event, ref=ref, ok=False)
    assert final(statuses) == "failure"


# --- the suites -----------------------------------------------------------------------------------------------------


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
    """A newer failed manual run of a heavy suite on staging withdraws `success`: its completion judges again (it names
    no pull request, the script finds the release pull request itself), and the newest run decides."""
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(
        {
            "id": 2000,
            "head_sha": HEAD,
            "status": "completed",
            "conclusion": "failure",
            "event": "workflow_dispatch",
            "head_repository": OURS,
        }
    )
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs, event="workflow_run")) == "failure"


def _run(ident: int, conclusion: str, event: str, repo: str = REPO) -> dict[str, Any]:
    return {
        "id": ident,
        "head_sha": HEAD,
        "status": "completed",
        "conclusion": conclusion,
        "event": event,
        "head_repository": {"full_name": repo},
    }


@pytest.mark.parametrize(
    ("event", "repo"),
    [
        ("pull_request", REPO),  # a pull request into a crafted base runs that base's workflow file
        ("pull_request_target", REPO),
        ("issue_comment", REPO),
        ("schedule", REPO),
        ("workflow_dispatch", "someone/agent"),  # a fork's run
        ("push", "someone/agent"),
    ],
)
@pytest.mark.parametrize("workflow", ["platform-runner.yml", "platform-static.yml"])
def test_only_push_and_dispatch_runs_of_this_repository_count(
    tmp_path: Path, workflow: str, event: str, repo: str
) -> None:
    """Only a push or a dispatch of this repository runs the workflow file at the head itself: a newer green run of any
    other event or repository does not count, neither instead of a failed run nor instead of no run."""
    runs, jobs = green_runs()
    real = runs[workflow][0]
    real["conclusion"] = "failure"
    runs[workflow].append(_run(3000, "success", event, repo))
    jobs["3000"] = [{"name": "fake", "conclusion": "success"}]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, runs=runs, jobs=jobs, output=output)) == "failure"
    assert f"{workflow}: run {real['id']} ended failure" in output[0]
    runs[workflow] = [_run(3000, "success", event, repo)]
    output = []
    assert final(run_release_gate(tmp_path / "only", runs=runs, jobs=jobs, output=output)) == "failure"
    assert f"{workflow}: no run at {HEAD[:12]}" in output[0]


def test_a_newer_green_run_after_a_failed_one_passes(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["test.yml"].insert(
        0,
        {
            "id": 900,
            "head_sha": HEAD,
            "status": "completed",
            "conclusion": "failure",
            "event": "workflow_dispatch",
            "head_repository": OURS,
        },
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


# --- the records --------------------------------------------------------------------------------------------------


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
        ("Maintainer", "User", True),  # listed as `maintainer`: logins compare without case
        ("admin", "User", True),
        ("reader", "User", False),
        ("triager", "User", False),
        ("stranger", "User", False),  # listed, but no collaborator: 404
        ("unlisted", "User", False),  # admin, but not listed
        # a bot or an App never counts: its `name[bot]` login is never a recorder, and a listed login must be a User
        ("dfx-agent[bot]", "Bot", False),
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


def test_a_record_of_the_platform_app_is_refused(tmp_path: Path) -> None:
    comments = [
        comment(record_body("release-review"), ident=101, login="dfx-agent[bot]", user_type="Bot"),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=comments, output=output)) == "failure"
    assert "comment 101: dfx-agent[bot] is no recorder; ignored" in output[0]
    assert f"no release-review record for {HEAD[:12]}" in output[0]


@pytest.mark.parametrize(
    ("value", "counts"),
    [
        (LISTED, True),
        ("releaser", True),
        ("releaser, admin", True),
        (" releaser ,admin ", True),
        ('["releaser"]', True),
        (None, False),  # unset
        ("", False),
        ("   ", False),
        ("[]", False),
        ("releaser,", False),  # an empty name
        (",releaser", False),
        ("releaser admin", False),  # no separator: no login
        ('["releaser", ""]', False),
        ('["releaser", 7]', False),
        ('["releaser", "dfx-agent[bot]"]', False),  # a bot's login is no GitHub user login
        ("releaser,dfx-agent[bot]", False),
        ('{"recorders": ["releaser"]}', False),
        ('["releaser"', False),
        ('["releaser","releaser"]', True),  # a repeated login is still a login
        ("-releaser", False),
        ("a" * 40, False),  # longer than a GitHub login
    ],
)
def test_the_recorders_come_from_the_repository_variable(tmp_path: Path, value: str | None, counts: bool) -> None:
    """A38_RELEASE_RECORDERS is a JSON array or a comma-separated list of GitHub logins; unset, empty or malformed lets
    no record count (fail closed)."""
    output: list[str] = []
    statuses = run_release_gate(tmp_path, recorders=value, output=output)
    assert final(statuses) == ("success" if counts else "failure")
    if not counts:
        assert "A38_RELEASE_RECORDERS is" in output[0]


def test_no_file_on_any_branch_is_read_for_the_recorders(tmp_path: Path) -> None:
    """The recorders come only from the repository variable, which only an admin changes: the script reads no file of
    any branch (a list on develop could be changed by a pull request an agent writes and auto-merge merges)."""
    calls: list[list[str]] = []
    assert final(run_release_gate(tmp_path, recorders=None, calls=calls)) == "failure"
    assert not [call for call in calls if any("contents/" in arg or "recorders" in arg for arg in call)]
    assert "contents/" not in committed_script()
    assert "release-recorders" not in committed_script()
    assert not (ROOT / ".github" / "release-recorders.json").exists()
    env = workflows()["platform-release-gate.yml"]["jobs"]["gate"]["steps"][0]["env"]
    assert env["RECORDERS"] == "${{ vars.A38_RELEASE_RECORDERS }}"


TAINTS: dict[str, dict[str, Any]] = {"edited": {"updated": EDITED_AT}, "app": {"app": {"id": 1, "slug": "some-app"}}}
TAINT_REASONS = {"edited": "edited record", "app": "record posted through an App"}


@pytest.mark.parametrize("taint", sorted(TAINTS))
def test_an_edited_or_app_record_is_a_blocked_entry_for_both_kinds(tmp_path: Path, taint: str) -> None:
    """A correction is a new comment: a listed recorder's comment that was edited or posted through an App is that
    recorder's newest entry, `blocked` for both kinds, so an edited newer `fail` never lets their older `pass` count."""
    edited_fail = comment(record_body("release-review", result="fail"), ident=200, **TAINTS[taint])
    output: list[str] = []
    statuses = run_release_gate(tmp_path, comments=[*passing_records(), edited_fail], output=output)
    assert final(statuses) == "failure"
    for kind in ("release-review", "cloudflare-security-review"):
        assert f"the {kind}: {TAINT_REASONS[taint]} - post a new record comment (comment 200)" in output[0]


@pytest.mark.parametrize("taint", sorted(TAINTS))
@pytest.mark.parametrize(
    "body",
    [
        "Release record withdrawn.",  # the marker edited out of a newer `fail`
        record_body("release-review", result="fail").replace(" -->", "-->"),  # the marker broken
        record_body("release-review", head=OLDER, result="fail"),  # another head
        "Looks good.",  # any comment of a recorder
    ],
)
def test_any_tainted_comment_of_a_recorder_blocks_both_kinds(tmp_path: Path, taint: str, body: str) -> None:
    """The API does not show the body before an edit: an edited or App-posted comment of a listed recorder is that
    recorder's `blocked` entry for both kinds whatever it holds now, also when the edit removed or broke the marker of a
    newer `fail`."""
    tainted = comment(body, ident=200, **TAINTS[taint])
    assert final(run_release_gate(tmp_path, comments=[*passing_records(), tainted])) == "failure"


@pytest.mark.parametrize("taint", sorted(TAINTS))
def test_the_recorder_s_newer_clean_record_lifts_their_block(tmp_path: Path, taint: str) -> None:
    """`post a new record comment` works: the same recorder's newer clean record of a kind replaces their `blocked`
    entry for that kind; a kind without one stays blocked with the same message, and records that are no entry of that
    recorder (an unlisted poster, a reader without write access) lift nothing."""
    tainted = comment("Looks good.", ident=200, **TAINTS[taint])
    renewed = comment(record_body("release-review"), ident=300)
    output: list[str] = []
    statuses = run_release_gate(tmp_path, comments=[*passing_records(), tainted, renewed], output=output)
    assert final(statuses) == "failure"
    assert "the release-review:" not in output[0]
    assert (
        f"the cloudflare-security-review: {TAINT_REASONS[taint]} - post a new record comment (comment 200)"
        in (output[0])
    )
    both = [*passing_records(), tainted, renewed, comment(record_body("cloudflare-security-review"), ident=301)]
    assert final(run_release_gate(tmp_path / "both", comments=both)) == "success"
    # a newer record that is no entry (an unlisted poster, a reader) does not lift the block
    stranger = comment(record_body("cloudflare-security-review"), ident=302, login="unlisted")
    reader = comment(record_body("cloudflare-security-review"), ident=303, login="reader")
    stays = [*passing_records(), tainted, renewed, stranger, reader]
    assert final(run_release_gate(tmp_path / "stays", comments=stays)) == "failure"


@pytest.mark.parametrize(
    "body",
    [
        record_body("release-review").replace(" -->", "-->"),
        record_body("release-review", head=HEAD[:12]),
        record_body("release-review", result="passed"),
        record_body("release-review") + record_body("release-review"),
        MARKER + "{} -->",
        MARKER + "not json -->",
    ],
)
def test_a_malformed_record_of_a_recorder_is_a_blocked_entry_for_both_kinds(tmp_path: Path, body: str) -> None:
    """A listed recorder's comment that holds the marker but does not parse is a broken record (perhaps a `fail`): it is
    that recorder's `blocked` entry for both kinds until their newer clean record of each kind."""
    broken = comment(body, ident=200)
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=[*passing_records(), broken], output=output)) == "failure"
    for kind in ("release-review", "cloudflare-security-review"):
        assert f"the {kind}: malformed record - post a new record comment (comment 200)" in output[0]
    renewed = [
        comment(record_body(kind), ident=300 + n)
        for n, kind in enumerate(("release-review", "cloudflare-security-review"))
    ]
    assert final(run_release_gate(tmp_path / "renewed", comments=[*passing_records(), broken, *renewed])) == "success"


STRAY_MARKERS = (
    "<!-- A38-RELEASE-RECORD:v1 { -->",  # the marker, nothing the parser matches
    "<!--A38-RELEASE-RECORD:v1 {} -->",  # no space after the comment opener
    "<!-- a38-release-record:v1 -->",  # another case
    "<!-- A38-RELEASE-RECORD:v2 {} -->",  # another version
    "A38-RELEASE-RECORD",  # the bare token
)


@pytest.mark.parametrize("stray", STRAY_MARKERS)
@pytest.mark.parametrize("where", ["before", "after"])
def test_a_stray_marker_next_to_a_valid_record_makes_the_comment_malformed(
    tmp_path: Path, stray: str, where: str
) -> None:
    """Every occurrence of the record token in a comment must be the one exact record: a valid `pass` with a marker the
    parser does not match next to it is no record, and a recorder's such comment is their `blocked` entry for both
    kinds."""
    valid = record_body("release-review")
    body = f"{stray}\n{valid}" if where == "before" else f"{valid}\n{stray}"
    comments = [comment(body, ident=101), _cloudflare_pass()]
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=comments, output=output)) == "failure"
    assert "comment 101: malformed record - post a new record comment" in output[0]


def test_a_well_formed_record_of_another_head_stays_ignored(tmp_path: Path) -> None:
    other = comment(record_body("release-review", head=OLDER, result="fail"), ident=200)
    unlisted = comment(record_body("release-review").replace(" -->", "-->"), ident=201, login="unlisted")
    assert final(run_release_gate(tmp_path, comments=[*passing_records(), other, unlisted])) == "success"


def test_only_an_exact_http_404_means_no_collaborator(tmp_path: Path) -> None:
    """A server error whose text holds `404` (a request ID, a count) is a read error, not `no collaborator`: the run
    breaks and leaves `pending` instead of judging the record as one without write access."""
    permissions = {**PERMISSIONS, "flaky": "HTTP 500 with 404"}
    comments = [comment(record_body("release-review"), ident=101, login="flaky"), *passing_records()[1:]]
    statuses = run_release_gate(
        tmp_path, comments=comments, permissions=permissions, recorders="flaky,releaser", ok=False
    )
    assert final(statuses) == "pending"


def test_the_release_source_check_blocks_what_the_gate_skips() -> None:
    """A skipped job counts as passed for a required workflow, and the gate's job is skipped for every pull request into
    main that is not staging of this repository. `release source branch` runs a job on every pull request into main,
    without a job condition, and its first step fails for any other head or author: it is the second required workflow
    of main's ruleset (the admin settings of the pull request)."""
    data = workflows()["platform-release-source.yml"]
    trigger = triggers(data)["pull_request"]
    assert "main" in trigger["branches"]
    assert "paths" not in trigger
    assert "paths-ignore" not in trigger
    assert set(trigger["types"]) >= {"opened", "reopened", "synchronize"}
    [job] = data["jobs"].values()
    assert "if" not in job
    first = job["steps"][0]["run"]
    for part in ("main) want=staging ;;", '"$HEAD_REPO" != "$REPO"', '"$HEAD_REF" != "$want"', "exit 1"):
        assert part in first, part


def test_an_edited_record_of_an_unlisted_poster_blocks_nothing(tmp_path: Path) -> None:
    """Anyone can comment on a public repository: only a listed recorder's edited comment is a `blocked` entry; an
    unlisted poster has no entry at all."""
    stranger = comment(record_body("release-review", result="fail"), ident=200, login="unlisted", updated=EDITED_AT)
    bot = comment("Looks good.", ident=201, login="renovate[bot]", user_type="Bot", app={"id": 2})
    assert final(run_release_gate(tmp_path, comments=[*passing_records(), stranger, bot])) == "success"


def test_a_fail_record_of_a_poster_without_write_access_changes_nothing(tmp_path: Path) -> None:
    comments = [*passing_records(), comment(record_body("release-review", result="fail"), ident=400, login="reader")]
    assert final(run_release_gate(tmp_path, comments=comments)) == "success"


MALFORMED = {
    "duplicate-key": MARKER + '{"kind":"release-review","head":"' + HEAD + '","result":"fail","result":"pass"} -->',
    "extra-key": record_body("release-review", note="x"),
    "missing-key": MARKER + '{"kind":"release-review","head":"' + HEAD + '"} -->',
    "two-markers": record_body("release-review") + record_body("release-review"),
    "upper-case-head": record_body("release-review", head=HEAD.upper()),
    "short-head": record_body("release-review", head=HEAD[:12]),
    "unknown-kind": record_body("security-review"),
    "other-result": record_body("release-review", result="passed"),
    "boolean-result": MARKER + '{"kind":"release-review","head":"' + HEAD + '","result":true} -->',
    "other-version": record_body("release-review").replace(":v1 ", ":v2 "),
    "no-space-before-end": record_body("release-review").replace("} -->", "}-->"),
    "split-over-lines": record_body("release-review").replace(',"result"', ',\n"result"'),
    "not-an-object": MARKER + "{} -->",
    "nan": MARKER + '{"kind":"release-review","head":"' + HEAD + '","result":NaN} -->',
}


@pytest.mark.parametrize("label", sorted(MALFORMED))
def test_a_malformed_record_does_not_count(tmp_path: Path, label: str) -> None:
    comments = [
        comment(MALFORMED[label], ident=101),
        comment(record_body("cloudflare-security-review"), ident=102),
    ]
    assert final(run_release_gate(tmp_path, comments=comments)) == "failure"


@pytest.mark.parametrize(
    "path",
    [
        "pulls?state=open",
        "pulls/7",
        "/actions/workflows/platform-web.yml/runs",
        "/actions/runs/1003/jobs",
        "/issues/7/comments",
        "/collaborators/",
    ],
)
def test_a_read_error_fails_the_run_and_leaves_the_status_pending(tmp_path: Path, path: str) -> None:
    """Fail closed: the run breaks after `pending` (or before any status), which blocks the merge."""
    before = path in ("pulls?state=open", "pulls/7")
    event = "pull_request" if path == "pulls/7" else "issue_comment"
    statuses = run_release_gate(tmp_path, fail=[path], event=event, ok=False)
    assert final(statuses) == ("missing" if before else "pending")
    if not before:
        # the required run posts no `pending`: a read error there leaves no status of its own, and its job is red
        assert run_release_gate(tmp_path / "pr", fail=[path], event="pull_request", ok=False) == []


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
    manual.discard("platform-release-gate.yml")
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


def test_the_gate_requires_both_records() -> None:
    assert script_constant("KINDS") == ("release-review", "cloudflare-security-review")
    assert script_constant("RESULTS") == ("pass", "fail")
    assert script_constant("CONTEXT") == CONTEXT
    assert script_constant("DISPATCH_REF") == "refs/heads/main"
    assert "MAY_SKIP" not in committed_script()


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
    unforgeable: any account that pushes a branch can add a workflow with `statuses: write` that runs before review,
    and tokens outside this repository's workflows can post it; only the ruleset rule "Require workflows to pass" pinned
    to this file on main ties the merge to this workflow (the admin settings of the pull request)."""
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
    comment created, edited (also one whose edit removed the marker) or deleted, a completed run of any of the six
    judged workflows on staging (also a manual run that names no pull request), and a dispatch on main."""
    data = workflows()["platform-release-gate.yml"]
    on = triggers(data)
    assert on["pull_request"] == {
        "branches": ["main"],
        "types": ["opened", "reopened", "synchronize", "edited", "ready_for_review"],
    }
    assert on["issue_comment"] == {"types": ["created", "edited", "deleted"]}
    names = [workflows()[name]["name"] for name in (*LIGHT, *HEAVY)]
    assert on["workflow_run"] == {"workflows": names, "types": ["completed"]}
    assert on["workflow_dispatch"] is None
    assert set(on) == {"pull_request", "issue_comment", "workflow_run", "workflow_dispatch"}
    condition = normal(data["jobs"]["gate"]["if"])
    assert "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main')" in condition
    assert (
        "(contains(github.event.comment.body, '<!-- A38-RELEASE-RECORD:v1 ') || "
        "contains(github.event.changes.body.from, '<!-- A38-RELEASE-RECORD:v1 '))"
    ) in condition
    assert (
        "(github.event_name == 'workflow_run' && github.event.workflow_run.head_repository.full_name == "
        "github.repository && github.event.workflow_run.head_branch == 'staging')"
    ) in condition
    assert "pull_requests" not in condition


def test_the_required_run_has_its_own_group_and_the_others_share_one() -> None:
    """The `pull_request` runs of a pull request (the run main's ruleset requires) are in `pr-<number>`: a newer head
    cancels the older head's run, and no comment or suite run can cancel it. Every other judging run judges the open
    release pull request as it is now and is in `release`, where the newest judges last. Every skipped run has a group
    of its own and cancels nothing. The group's choice is the job condition itself."""
    data = workflows()["platform-release-gate.yml"]
    group = normal(data["concurrency"]["group"])
    condition = normal(data["jobs"]["gate"]["if"])
    want = (
        "${{ github.workflow }}-${{ (" + condition + ") && (github.event_name == 'pull_request' && "
        "format('pr-{0}', github.event.pull_request.number) || 'release') || format('none-{0}', github.run_id) }}"
    )
    assert group == want
    assert data["concurrency"]["cancel-in-progress"] is True
    env = data["jobs"]["gate"]["steps"][0]["env"]
    assert env["EVENT_PR"] == "${{ github.event.pull_request.number }}"
    assert env["EVENT_HEAD"] == "${{ github.event.pull_request.head.sha }}"


# --- mutation proof: each change of one rule of the script makes a test of this file fail -------------------------

MUTATIONS = (
    ("drop-e2e", '"platform-web.yml", "platform-web-e2e.yml")', '"platform-web.yml")'),
    ("drop-light", 'LIGHT = ("platform-static.yml", "platform-pr-check.yml")', 'LIGHT = ("platform-static.yml",)'),
    ("drop-cloudflare", 'KINDS = ("release-review", "cloudflare-security-review")', 'KINDS = ("release-review",)'),
    ("any-head", "if found is None or found[1] != head:", "if found is None:"),
    ("oldest-run", 'run = max(runs, key=lambda item: item["id"])', 'run = min(runs, key=lambda item: item["id"])'),
    ("no-head-filter", 'run.get("head_sha") == head and ', ""),
    ("no-job-check", "for job in jobs:", "for job in []:"),
    ("no-jobs-allowed", "if not jobs:", "if False:"),
    (
        "skip-allowed",
        'if job.get("conclusion") != "success":',
        'if job.get("conclusion") not in ("success", "skipped"):',
    ),
    ("no-writer-check", 'return None if known[login] else f"{login} has no write access"', "return None"),
    ("reader-counts", 'WRITERS = {"write", "maintain", "admin"}', 'WRITERS = {"read", "write", "maintain", "admin"}'),
    ("bot-by-permission", 'if user.get("type") != "User":', "if False:"),
    ("edited-counts", 'if comment.get("updated_at") != comment.get("created_at"):', "if False:"),
    ("app-counts", 'if comment.get("performed_via_github_app") is not None:', "if False:"),
    (
        "taint-records-only",
        "tainted = taint(comment) if listed else None",
        "tainted = taint(comment) if found else None",
    ),
    (
        "skip-tainted-comments",
        'latest.setdefault(kind, {})[login.lower()] = (comment["id"], "blocked", tainted)',
        "pass",
    ),
    (
        "blocked-not-counted",
        'bad = [entry for entry in entries if entry[1] != "pass"]',
        'bad = [entry for entry in entries if entry[1] == "fail"]',
    ),
    (
        "block-never-lifted",
        'latest.setdefault(found[0], {})[login.lower()] = (comment["id"], found[2], None)',
        "latest.setdefault(found[0], {})[login.lower()] = latest.get(found[0], {}).get(login.lower()) "
        'if latest.get(found[0], {}).get(login.lower(), (0, ""))[1] == "blocked" else (comment["id"], found[2], None)',
    ),
    (
        "other-pass-overrides",
        'latest.setdefault(found[0], {})[login.lower()] = (comment["id"], found[2], None)',
        'latest.setdefault(found[0], {})["anyone"] = (comment["id"], found[2], None)',
    ),
    (
        "fails-ignored",
        'bad = [entry for entry in entries if entry[1] != "pass"]',
        'bad = [entry for entry in entries if entry[1] == "blocked"]',
    ),
    ("no-failure-exit", "if not all(passed):", "if False:"),
    ("event-pr-ignored", 'if event == "pull_request":', "if False:"),
    ("required-run-posts-pending", "if not required_run:", "if True:"),
    ("required-run-posts-success", "if required_run:", "if False:"),
    ("no-moved-head-check", 'if pull["head"]["sha"] != event_head:', "if False:"),
    ("no-recorder-check", "if not listed:", "if False:"),
    ("any-event", 'and run.get("event") in EVENTS', ""),
    ("any-repo", 'and (run.get("head_repository") or {}).get("full_name") == repo', ""),
    (
        "loose-404",
        'if not NOT_FOUND.search(error.stderr or ""):',
        "if \"404\" not in f\"{error.stdout or ''}{error.stderr or ''}\":",
    ),
    (
        "malformed-ignored",
        'and listed and found is None and TOKEN.search(str(comment.get("body") or "")):',
        "and False:",
    ),
    ("stray-markers-allowed", "len(TOKEN.findall(body)) != 1 or ", ""),
    (
        "default-recorder",
        'raw = os.environ.get("RECORDERS", "").strip()',
        'raw = os.environ.get("RECORDERS", "releaser")',
    ),
    ("loose-logins", "isinstance(name, str) and LOGIN.fullmatch(name)", "isinstance(name, str)"),
    ("dispatch-any-ref", 'if event == "workflow_dispatch" and', "if False and"),
    (
        "first-record",
        'latest.setdefault(found[0], {})[login.lower()] = (comment["id"], found[2], None)',
        'latest.setdefault(found[0], {}).setdefault(login.lower(), (comment["id"], found[2], None))',
    ),
    ("any-base", 'and (pull.get("base") or {}).get("ref") == "main"', ""),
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
        {
            "id": 2000,
            "head_sha": HEAD,
            "status": "completed",
            "conclusion": "failure",
            "event": "workflow_dispatch",
            "head_repository": OURS,
        }
    )
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, event="workflow_run", script=script)) == "failure"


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
def listed_bot_record(tmp_path: Path, script: str) -> bool:
    """A listed login posting as a bot (type Bot) with write permission does not count."""
    item = comment(record_body("release-review"), ident=101, login="releaser", user_type="Bot")
    return _with_release_review(tmp_path, script, item)


@scenario
def edited_record(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review"), ident=101, updated=EDITED_AT))


@scenario
def app_posted_record(tmp_path: Path, script: str) -> bool:
    item = comment(record_body("release-review"), ident=101, app={"id": 1, "slug": "some-app"})
    return _with_release_review(tmp_path, script, item)


@scenario
def edited_newer_fail(tmp_path: Path, script: str) -> bool:
    """An older `pass` and an edited newer `fail` of a listed recorder: the kind fails."""
    edited_fail = comment(record_body("release-review", result="fail"), ident=200, updated=EDITED_AT)
    comments = [*passing_records(), edited_fail]
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "failure"


@scenario
def unlisted_admin_record(tmp_path: Path, script: str) -> bool:
    return _with_release_review(tmp_path, script, comment(record_body("release-review"), ident=101, login="unlisted"))


@scenario
def recorders_unset(tmp_path: Path, script: str) -> bool:
    return final(run_release_gate(tmp_path, recorders=None, script=script)) == "failure"


@scenario
def bot_login_in_recorders(tmp_path: Path, script: str) -> bool:
    """A bot's login in the variable makes the whole list malformed: no record counts."""
    value = '["releaser", "dfx-agent[bot]"]'
    return final(run_release_gate(tmp_path, recorders=value, script=script)) == "failure"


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


def _cloudflare_pass() -> dict[str, Any]:
    return comment(record_body("cloudflare-security-review"), ident=102)


def _older_fail_taint_other_pass() -> list[dict[str, Any]]:
    """A's older clean `fail`, then an unrelated edited comment of recorder B, then B's newer `pass`."""
    return [
        comment(record_body("release-review", result="fail"), ident=150, login="releaser"),
        _cloudflare_pass(),
        comment("Looks good.", ident=200, login="admin", updated=EDITED_AT),
        comment(record_body("release-review"), ident=300, login="admin"),
        comment(record_body("cloudflare-security-review"), ident=301, login="admin"),
    ]


def _fail_then_pass(second: str) -> list[dict[str, Any]]:
    """Recorder `releaser` records `fail`, then `second` records `pass` (same or another recorder)."""
    return [
        comment(record_body("release-review", result="fail"), ident=150, login="releaser"),
        _cloudflare_pass(),
        comment(record_body("release-review"), ident=300, login=second),
    ]


def _own_fail_edited_after_other_pass() -> list[dict[str, Any]]:
    """Recorder A (`releaser`) records `fail`, recorder B (`admin`) records `pass`, then A edits A's own `fail` (it
    still says `fail`, but the API cannot show that it did before the edit)."""
    return [
        _cloudflare_pass(),
        comment(record_body("release-review", result="fail"), ident=150, login="releaser", updated=EDITED_AT),
        comment(record_body("release-review"), ident=300, login="admin"),
    ]


@scenario
def own_fail_edited_after_other_pass(tmp_path: Path, script: str) -> bool:
    comments = _own_fail_edited_after_other_pass()
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "failure"


def test_a_recorder_s_edited_fail_blocks_and_another_pass_does_not_pass(tmp_path: Path) -> None:
    """A `fail`, B `pass`, A edits A's own `fail`: A's newest entry is `blocked` for both kinds (the edited comment does
    not vanish), so B's `pass` does not pass the kind; A lifts the block only with newer clean records."""
    output: list[str] = []
    statuses = run_release_gate(tmp_path, comments=_own_fail_edited_after_other_pass(), output=output)
    assert final(statuses) == "failure"
    for kind in ("release-review", "cloudflare-security-review"):
        assert f"the {kind}: edited record - post a new record comment (comment 150)" in output[0]
    lifted = [
        *_own_fail_edited_after_other_pass(),
        comment(record_body("release-review"), ident=400, login="releaser"),
        comment(record_body("cloudflare-security-review"), ident=401, login="releaser"),
    ]
    assert final(run_release_gate(tmp_path / "lifted", comments=lifted)) == "success"
    # B's newer records do not lift A's block
    other = [
        *_own_fail_edited_after_other_pass(),
        comment(record_body("cloudflare-security-review"), ident=402, login="admin"),
    ]
    assert final(run_release_gate(tmp_path / "other", comments=other)) == "failure"


@scenario
def stray_marker_next_to_a_valid_pass(tmp_path: Path, script: str) -> bool:
    """A valid `pass` and a marker written without the space after the comment opener in one comment: malformed."""
    body = record_body("release-review") + "\n<!--A38-RELEASE-RECORD:v1 {} -->"
    comments = [comment(body, ident=101), _cloudflare_pass()]
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "failure"


@scenario
def older_fail_taint_other_pass(tmp_path: Path, script: str) -> bool:
    return final(run_release_gate(tmp_path, comments=_older_fail_taint_other_pass(), script=script)) == "failure"


@scenario
def fail_then_other_pass(tmp_path: Path, script: str) -> bool:
    return final(run_release_gate(tmp_path, comments=_fail_then_pass("admin"), script=script)) == "failure"


@scenario
def fail_of_another_recorder(tmp_path: Path, script: str) -> bool:
    """A `pass` of one recorder and a newer `fail` of another: the kind fails."""
    comments = [*passing_records(), comment(record_body("release-review", result="fail"), ident=200, login="admin")]
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "failure"


def test_an_older_clean_fail_is_not_dropped_by_another_recorder_s_block(tmp_path: Path) -> None:
    """The record rule of all repositories: A's older clean `fail`, an unrelated edited comment of recorder B (B's
    block) and B's newer `pass` (which lifts B's block): A's newest entry is still a `fail`, so the kind fails."""
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=_older_fail_taint_other_pass(), output=output)) == "failure"
    assert "the release-review record (comment 150) says fail" in output[0]
    assert "the cloudflare-security-review" not in output[0]


def test_a_recorder_corrects_their_own_fail(tmp_path: Path) -> None:
    """A `fail`, then A `pass`: A's newest entry is the `pass`, so the kind passes."""
    assert final(run_release_gate(tmp_path, comments=_fail_then_pass("releaser"))) == "success"


def test_another_recorder_s_pass_never_overrides_a_fail(tmp_path: Path) -> None:
    """A `fail`, then B `pass`: A's newest entry is still the `fail`, so the kind fails."""
    output: list[str] = []
    assert final(run_release_gate(tmp_path, comments=_fail_then_pass("admin"), output=output)) == "failure"
    assert "the release-review record (comment 150) says fail" in output[0]


def test_each_recorder_s_newest_entry_counts(tmp_path: Path) -> None:
    """Two recorders: both newest entries `pass` -> passes; B corrects a `fail` -> passes; B's newest entry is a `fail`
    after its `pass` -> fails."""
    a_pass = comment(record_body("release-review"), ident=101, login="releaser")
    b_fail = comment(record_body("release-review", result="fail"), ident=200, login="admin")
    b_pass = comment(record_body("release-review"), ident=300, login="admin")
    cases = {
        "both-pass": ([a_pass, _cloudflare_pass(), b_pass], "success"),
        "b-corrects": ([a_pass, _cloudflare_pass(), b_fail, b_pass], "success"),
        "b-withdraws": ([a_pass, _cloudflare_pass(), b_pass, {**b_fail, "id": 400}], "failure"),
    }
    for name, (comments, want) in cases.items():
        assert final(run_release_gate(tmp_path / name, comments=comments)) == want, name


def _newer_green_run(tmp_path: Path, script: str, event: str, repo: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-runner.yml"][0]["conclusion"] = "failure"
    runs["platform-runner.yml"].append(_run(3000, "success", event, repo))
    jobs["3000"] = [{"name": "fake", "conclusion": "success"}]
    return final(run_release_gate(tmp_path, runs=runs, jobs=jobs, script=script)) == "failure"


@scenario
def green_pull_request_run(tmp_path: Path, script: str) -> bool:
    """A newer green `pull_request` run at the head (another branch's workflow file) does not replace a failed run."""
    return _newer_green_run(tmp_path, script, "pull_request", REPO)


@scenario
def green_fork_run(tmp_path: Path, script: str) -> bool:
    return _newer_green_run(tmp_path, script, "workflow_dispatch", "someone/agent")


@scenario
def server_error_with_404(tmp_path: Path, script: str) -> bool:
    permissions = {**PERMISSIONS, "flaky": "HTTP 500 with 404"}
    comments = [comment(record_body("release-review"), ident=101, login="flaky"), *passing_records()[1:]]
    statuses = run_release_gate(
        tmp_path, comments=comments, permissions=permissions, recorders="flaky,releaser", ok=False, script=script
    )
    return final(statuses) == "pending"


@scenario
def malformed_recorder_comment(tmp_path: Path, script: str) -> bool:
    broken = comment(record_body("release-review", result="fail").replace(" -->", "-->"), ident=200)
    return final(run_release_gate(tmp_path, comments=[*passing_records(), broken], script=script)) == "failure"


@scenario
def base_develop_unfiltered(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(base={"ref": "develop"})]
    return run_release_gate(tmp_path, pulls=pulls, unfiltered_pulls=True, event="issue_comment", script=script) == []


@scenario
def failure_ends_red(tmp_path: Path, script: str) -> bool:
    """A judgement that did not pass ends the job red (the harness checks the exit code)."""
    return final(run_release_gate(tmp_path, comments=[], ok=False, script=script)) == "failure"


@scenario
def only_the_event_pull_request(tmp_path: Path, script: str) -> bool:
    statuses = run_release_gate(
        tmp_path, event="pull_request", event_pr="8", event_head=OTHER, script=script, **_two_release_pulls()
    )
    return statuses == []


@scenario
def moved_head(tmp_path: Path, script: str) -> bool:
    return run_release_gate(tmp_path, event="pull_request", event_head=OLDER, ok=False, script=script) == []


@scenario
def required_run_posts_nothing_when_it_passes(tmp_path: Path, script: str) -> bool:
    """A passing required run posts neither `pending` nor `success`, which could overwrite a newer `failure` of the
    shared `release` group."""
    return run_release_gate(tmp_path, event="pull_request", ok=True, script=script) == []


@scenario
def marker_edited_out(tmp_path: Path, script: str) -> bool:
    """A listed recorder edited the marker out of a newer `fail`: the older `pass` records must not count."""
    edited = comment("Release record withdrawn.", ident=200, updated=EDITED_AT)
    return final(run_release_gate(tmp_path, comments=[*passing_records(), edited], script=script)) == "failure"


@scenario
def renewed_after_taint(tmp_path: Path, script: str) -> bool:
    """The same recorder's newer clean records of both kinds after their blocked comment lift their block."""
    tainted = comment("Looks good.", ident=200, updated=EDITED_AT)
    renewed = [
        comment(record_body(kind), ident=300 + n)
        for n, kind in enumerate(["release-review", "cloudflare-security-review"])
    ]
    comments = [*passing_records(), tainted, *renewed]
    return final(run_release_gate(tmp_path, comments=comments, script=script)) == "success"


@scenario
def head_from_fork(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(head={"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}})]
    return final(run_release_gate(tmp_path, pulls=pulls, unfiltered_pulls=True, script=script)) == "failure"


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
    "bot-by-permission": "listed_bot_record",
    "edited-counts": "edited_record",
    "app-counts": "app_posted_record",
    "taint-records-only": "marker_edited_out",
    "skip-tainted-comments": "own_fail_edited_after_other_pass",
    "blocked-not-counted": "edited_newer_fail",
    "block-never-lifted": "renewed_after_taint",
    "no-failure-exit": "failure_ends_red",
    "event-pr-ignored": "only_the_event_pull_request",
    "required-run-posts-pending": "required_run_posts_nothing_when_it_passes",
    "required-run-posts-success": "required_run_posts_nothing_when_it_passes",
    "no-moved-head-check": "moved_head",
    "no-recorder-check": "unlisted_admin_record",
    "any-event": "green_pull_request_run",
    "any-repo": "green_fork_run",
    "loose-404": "server_error_with_404",
    "malformed-ignored": "malformed_recorder_comment",
    "stray-markers-allowed": "stray_marker_next_to_a_valid_pass",
    "default-recorder": "recorders_unset",
    "loose-logins": "bot_login_in_recorders",
    "dispatch-any-ref": "dispatch_from_a_feature_branch",
    "first-record": "later_fail_record",
    "other-pass-overrides": "fail_then_other_pass",
    "fails-ignored": "fail_of_another_recorder",
    "any-base": "base_develop_unfiltered",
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
