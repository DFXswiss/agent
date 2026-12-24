"""Stage 3 (docs/a38.md "Test and review protocol", ADR-1065): the release gate `platform-release-gate.yml`.

The gate's script runs as GitHub runs it (`python3 -I <file>`) with a fake `gh` that serves the open release pull
requests, the workflow runs of a head, their jobs, the runs of the gate itself, the statuses of a
head, the comments and the collaborator permissions, logs every call, records every commit status and every
dispatch request the script would post (none: the gate starts no suite). Every run ends green
unless it breaks (owner's choice "c" of 2026-12-16): a superseded run stops green, the required run is never cancelled
and never red on a pending or failed verdict, which only the status `release gate` carries. The gate creates one status,
the overall `release gate`, which main's ruleset requires, and shows every item - each light check, each heavy suite
(`release gate / <suite>` in these tests), each record kind (`release gate / release review`, `release gate /
Cloudflare security review`) - as a row of its job summary (user request on DFXswiss/agent#1560); a former item status
that already stands on a head is kept up to date. Owner decision of 2026-12-14, observed on DFXswiss/agent#1079: a
suite that is not started or still running and a record not posted yet are `pending`, never `failure`, and no name
contains the standard's name. The mutation tests at the end change one rule of the script each and show that a test
of this file then fails.
"""

from __future__ import annotations

import ast
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import dispatch_status

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = WORKFLOWS / "platform-release-gate.yml"
CONTEXT = "release gate"
REPO = "DFXswiss/agent"
OURS = {"full_name": REPO}
HEAD = "c" * 40
OLDER = "d" * 40
OTHER = "e" * 40
CREATED = "2026-12-12T20:00:00Z"
EDITED_AT = "2026-12-12T21:00:00Z"
MARKER = "<!-- A38-RELEASE-RECORD:v1 "
RUN_URL = "https://github.com/DFXswiss/agent/actions/runs/1"
LIGHT = {"platform-static.yml": "platform-static", "platform-pr-check.yml": "platform-pr-check"}
HEAVY = {
    "test.yml": "test",
    "platform-runner.yml": "platform-runner",
    "platform-web.yml": "platform-web",
    "platform-web-e2e.yml": "platform-web-e2e",
}
RECORD_CONTEXTS = {
    "release-review": f"{CONTEXT} / release review",
    "cloudflare-security-review": f"{CONTEXT} / Cloudflare security review",
}
SUITE_CONTEXTS = {workflow: f"{CONTEXT} / {name}" for workflow, name in HEAVY.items()}
ALL_CONTEXTS = {CONTEXT, *SUITE_CONTEXTS.values(), *RECORD_CONTEXTS.values()}
JOBS = {
    "platform-static.yml": ["static"],
    "platform-pr-check.yml": ["check"],
    "test.yml": ["pytest 1/4", "pytest 2/4", "pytest 3/4", "pytest 4/4", "timing", "pytest"],
    "platform-runner.yml": ["plan", "platform tests 1/39", "guest-linux / guest-linux", "combine"],
    "platform-web.yml": ["web", "vitest", "e2e static"],
    "platform-web-e2e.yml": [
        "e2e unit coverage",
        *(
            f"e2e {shard}"
            for shard in (
                "volume-1",
                "volume-2",
                "volume-3",
                "volume-mobile-1",
                "volume-mobile-2",
                "volume-mobile-3",
                "devices-1",
                "devices-2",
                "mobile-devices",
                "mobile-iphone-devices",
                "main-1",
                "main-2",
                "performance",
            )
        ),
        "e2e merge",
    ],
}
"""The jobs a green run of each workflow has (names as the jobs API gives them)."""
NOT_STARTED_TEXT = "not started - start the release suites by hand on staging"

FAKE_GH = r"""
import json, os, signal, sys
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
    for part, times, message in state.get("flaky", []):
        if part in path and seen(part) <= times:
            if message.startswith("<html> "):
                # a gateway's HTML error page, as real gh shows it: with --jq it parses the body first and loses the
                # status, else it prints the body and `gh: HTTP nnn`
                sys.stdout.write("<html><body>Bad Gateway</body></html>\n")
                if "--jq" in args:
                    sys.stderr.write("invalid character '<' looking for beginning of value\n")
                else:
                    sys.stderr.write(f"gh: HTTP {message.split()[1]}\n")
                sys.exit(1)
            sys.stderr.write(message + "\n")
            sys.exit(1)
def posted():
    log = os.environ["FAKE_LOG"]
    return [json.loads(line) for line in open(log).read().splitlines()] if os.path.exists(log) else []
SELF_RUNS = "repos/DFXswiss/agent/actions/workflows/platform-release-gate.yml/runs?"
def listings():
    return sum(1 for line in open(os.environ["FAKE_CALLS"]).read().splitlines() if SELF_RUNS in line)
def seen(fragment):
    return sum(1 for line in open(os.environ["FAKE_CALLS"]).read().splitlines() if fragment in line)
if "-X" in args:
    assert args[args.index("-X") + 1] == "POST", args
    path = args[args.index("-X") + 2]
    fail(path)
    if path.endswith("/cancel"):
        with open(os.environ["FAKE_CANCELS"], "a") as cancels:
            cancels.write(path + "\n")
        os.kill(os.getppid(), signal.SIGTERM)
        sys.exit(0)
    fields = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "-f")
    if path.endswith("/dispatches"):
        assert fields == {"ref": "staging"}, args
        with open(os.environ["FAKE_DISPATCHES"], "a") as log:
            log.write(path.split("/actions/workflows/", 1)[1].split("/", 1)[0] + "\n")
        sys.exit(0)
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(json.dumps({"path": path, **fields}) + "\n")
    sys.exit(0)
paginate = "--paginate" in args
if paginate:
    # every listing is read as pages with --slurp; gh refuses --slurp together with --jq
    assert "--slurp" in args and "--jq" not in args, args
path = [arg for arg in args[1:] if not arg.startswith("-")][0]
fail(path)
items = []
def emit(entry):
    items.append(entry)
if path == "repos/DFXswiss/agent/pulls?state=open&base=main&head=DFXswiss:staging&per_page=100":
    assert paginate
    for pull in state["pulls"]:
        head = pull.get("head") or {}
        release = (
            pull.get("state") == "open" and (pull.get("base") or {}).get("ref") == "main"
            and head.get("ref") == "staging" and (head.get("repo") or {}).get("full_name") == "DFXswiss/agent"
        )
        if release or state.get("unfiltered_pulls"):
            emit(pull)
elif path.startswith("repos/DFXswiss/agent/pulls/") and path.rsplit("/", 1)[1].isdigit():
    found = [pull for pull in state["pulls"] if str(pull.get("number")) == path.rsplit("/", 1)[1]]
    if not found:
        sys.stderr.write("gh: Not Found (HTTP 404)\n")
        sys.exit(1)
    print(json.dumps(found[0]))
elif path.startswith("repos/DFXswiss/agent/commits/") and path.endswith("/status?per_page=100"):
    sha = path.split("/commits/", 1)[1].split("/", 1)[0]
    newest = {}
    for entry in state.get("existing", []) + posted():
        if entry.get("sha", entry.get("path", "").rsplit("/", 1)[-1]) == sha:
            newest[entry["context"]] = entry
    print(json.dumps({"statuses": [
        {"context": c, "state": e["state"], "description": e["description"], "target_url": e["target_url"]}
        for c, e in newest.items()
    ]}))
elif path.startswith(SELF_RUNS):
    params = dict(item.split("=", 1) for item in path.partition("?")[2].split("&"))
    assert params.get("per_page") == "100" and set(params) <= {"per_page", "status"}, path
    count = listings()
    runs = []
    for run in state["gate_runs"]:
        if count <= run.get("after", 0):
            continue
        run = dict(run)
        if count > run.get("done_after", 10**9):
            run.update({"status": "completed", "conclusion": "success"})
        if params.get("status") in (None, run["status"]):
            runs.append(run)
    print(json.dumps({"total_count": len(runs), "workflow_runs": runs}))
elif "/actions/workflows/" in path:
    name, _, query = path.split("/actions/workflows/", 1)[1].partition("/runs?")
    params = dict(item.split("=", 1) for item in query.split("&"))
    runs = list(state["runs"].get(name, []))
    if not state.get("unfiltered"):
        runs = [run for run in runs if run["head_sha"] == params["head_sha"]]
    print(json.dumps({"total_count": len(runs), "workflow_runs": runs}))
elif "/actions/runs/" in path and "/jobs?" in path:
    assert paginate and "filter=latest" in path and path.endswith("&per_page=30"), args
    run_id = path.split("/actions/runs/", 1)[1].split("/", 1)[0]
    done = [run for run in state["gate_runs"] if str(run["id"]) == run_id and listings() > run.get("done_after", 10**9)]
    for job in state["jobs"].get(run_id, []):
        emit({**job, "status": "completed", "conclusion": "success"} if done else job)
elif path.startswith("repos/DFXswiss/agent/issues/") and path.endswith("/comments?per_page=100"):
    assert paginate
    number = path.split("/issues/", 1)[1].split("/", 1)[0]
    for comment in state["comments"].get(number, []):
        emit(comment)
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
if paginate:
    # gh --paginate --slurp: one JSON array of every page, a page of a jobs listing an object with its `jobs`
    size = int(dict(part.split("=", 1) for part in path.partition("?")[2].split("&"))["per_page"])
    pages = [items[start:start + size] for start in range(0, len(items), size)] or [[]]
    if "/jobs?" in path:
        pages = [{"total_count": len(items), "jobs": page} for page in pages]
    print(json.dumps(pages))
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


def step_env() -> dict[str, str]:
    env: dict[str, str] = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][0]["env"]
    return env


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
        "html_url": f"https://github.com/DFXswiss/agent/pull/7#issuecomment-{ident}",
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


def run_of(
    ident: int,
    conclusion: str | None,
    event: str,
    *,
    head: str = HEAD,
    status: str = "completed",
    repo: str = REPO,
    attempt: int = 1,
) -> dict[str, Any]:
    return {
        "id": ident,
        "html_url": f"https://github.com/DFXswiss/agent/actions/runs/{ident}",
        "head_sha": head,
        "status": status,
        "conclusion": conclusion,
        "event": event,
        "run_attempt": attempt,
        "head_repository": {"full_name": repo},
    }


def green_runs(*heads: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """One completed, successful run of every light workflow and heavy suite at each head, with green jobs."""
    runs: dict[str, list[dict[str, Any]]] = {name: [] for name in (*LIGHT, *HEAVY)}
    jobs: dict[str, list[dict[str, Any]]] = {}
    for offset, head in enumerate(heads or (HEAD,)):
        for number, name in enumerate((*LIGHT, *HEAVY), start=1):
            run_id = 1000 + 100 * offset + number
            event = "push" if name in LIGHT else "workflow_dispatch"
            runs[name].append(run_of(run_id, "success", event, head=head))
            jobs[str(run_id)] = [{"name": job, "conclusion": "success"} for job in JOBS[name]]
    return runs, jobs


def release_pull(**changes: Any) -> dict[str, Any]:
    pull: dict[str, Any] = {
        "number": 7,
        "html_url": "https://github.com/DFXswiss/agent/pull/7",
        "state": "open",
        "head": {"sha": HEAD, "ref": "staging", "repo": {"full_name": REPO}},
        "base": {"ref": "main"},
    }
    pull.update(changes)
    return pull


LINK = re.compile(r"^\[open\]\((.*)\)$")


class Run:
    """One run of the gate's script: what it posted, summarized, printed, called and how it ended. The overall
    `release gate` is read from the posted statuses; an item (`release gate / <item>`) from the row of the run's job
    summary, where the gate shows it now, or from a posted status with `status_*` (a former item status that already
    stands on the head)."""

    def __init__(
        self,
        statuses: list[dict[str, str]],
        output: str,
        calls: list[list[str]],
        cancels: list[str],
        returncode: int,
        *,
        dispatches: list[str],
        summary: str = "",
    ) -> None:
        self.statuses = statuses
        self.output = output
        self.calls = calls
        self.cancels = cancels
        self.returncode = returncode
        self.dispatches = dispatches
        self.summary = summary

    def _posted(self, context: str, head: str) -> list[dict[str, str]]:
        return [s for s in self.statuses if s["context"] == context and s["path"] == f"repos/{REPO}/statuses/{head}"]

    def rows(self, head: str = HEAD) -> dict[str, dict[str, str]]:
        """The item rows of the summary block of the release pull request at `head`, by item name."""
        found: dict[str, dict[str, str]] = {}
        for block in re.split(r"(?m)^## ", self.summary):
            if f"head `{head}`" not in block:
                continue
            for line in block.splitlines():
                if not line.startswith("| ") or line.startswith(("| Item ", "| --- ")):
                    continue
                name, kind, state, detail, link = [part.strip() for part in line.strip().strip("|").split(" | ")]
                match = LINK.match(link)
                found[name] = {
                    "kind": kind,
                    "state": state.split()[-1],
                    "description": detail,
                    "url": match.group(1) if match else "",
                }
        return found

    def _row(self, context: str, head: str) -> dict[str, str] | None:
        return self.rows(head).get(context.split(" / ", 1)[1])

    def final(self, context: str = CONTEXT, head: str = HEAD) -> str:
        """The state of the overall status on `head`, or of an item in the summary (none: `missing`)."""
        if context != CONTEXT:
            row = self._row(context, head)
            return row["state"] if row else "missing"
        return self.status_final(context, head)

    def description(self, context: str = CONTEXT, head: str = HEAD) -> str:
        if context != CONTEXT:
            row = self._row(context, head)
            return row["description"] if row else ""
        return self.status_description(context, head)

    def link(self, context: str = CONTEXT, head: str = HEAD) -> str:
        """The link of an item in the summary, or of the overall status without the fragment of its digest."""
        if context != CONTEXT:
            row = self._row(context, head)
            return row["url"] if row else ""
        return self.status_link(context, head).partition("#")[0]

    def status_final(self, context: str = CONTEXT, head: str = HEAD) -> str:
        """The state GitHub keeps for the status `context` on `head` (none: `missing`)."""
        mine = self._posted(context, head)
        return mine[-1]["state"] if mine else "missing"

    def status_description(self, context: str = CONTEXT, head: str = HEAD) -> str:
        mine = self._posted(context, head)
        return mine[-1]["description"] if mine else ""

    def status_link(self, context: str = CONTEXT, head: str = HEAD) -> str:
        mine = self._posted(context, head)
        return mine[-1]["target_url"] if mine else ""


def run_release_gate(
    tmp_path: Path,
    *,
    pulls: list[dict[str, Any]] | None = None,
    runs: dict[str, list[dict[str, Any]]] | None = None,
    jobs: dict[str, list[dict[str, Any]]] | None = None,
    comments: list[dict[str, Any]] | dict[str, list[dict[str, Any]]] | None = None,
    permissions: dict[str, Any] | None = None,
    recorders: str | None = LISTED,
    existing: list[dict[str, str]] | None = None,
    fail: list[str] | None = None,
    flaky: list[tuple[str, int, str]] | None = None,
    unfiltered: bool = False,
    unfiltered_pulls: bool = False,
    event: str = "issue_comment",
    ref: str = "refs/heads/develop",
    run_id: str = "4242",
    run_url: str = RUN_URL,
    gate_runs: list[dict[str, Any]] | None = None,
    order_wait: str = "0",
    expect: str = "green",
    script: str | None = None,
    summary_path: str | None = "",
) -> Run:
    """Run the gate's script once. `expect` is how the run must end: `green`, `red` or `cancelled` (terminated by a
    cancel of its own run, which no run of the gate may do any more). `gate_runs` the
    runs of the gate itself (a run with `after: k` shows only from the (k+1)-th listing on), and their jobs come from
    `jobs` by run ID. `summary_path`
    is the job summary file (empty: one in `tmp_path`; None: no `GITHUB_STEP_SUMMARY`, as outside GitHub)."""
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
        "existing": existing or [],
        "fail": fail or [],
        "flaky": [list(entry) for entry in flaky or []],
        "unfiltered": unfiltered,
        "unfiltered_pulls": unfiltered_pulls,
        "gate_runs": gate_runs or [],
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    log, call_log, cancel_log = tmp_path / "log", tmp_path / "calls", tmp_path / "cancels"
    dispatch_log = tmp_path / "dispatches"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_STATE": str(tmp_path / "state.json"),
        "FAKE_LOG": str(log),
        "FAKE_CALLS": str(call_log),
        "FAKE_CANCELS": str(cancel_log),
        "FAKE_DISPATCHES": str(dispatch_log),
        "REPO": REPO,
        "SERVER": "https://github.com",
        "EVENT": event,
        "REF": ref,
        "RUN_ID": run_id,
        "RUN_URL": run_url,
        "ORDER_WAIT_SECONDS": order_wait,
        "POLL_SECONDS": "0",
        "RETRY_SECONDS": "0",
    }
    if summary_path is not None:
        env["GITHUB_STEP_SUMMARY"] = summary_path or str(tmp_path / "summary.md")
    if recorders is not None:
        env["RECORDERS"] = recorders
    done = subprocess.run(
        [sys.executable, "-I", str(tmp_path / "gate.py")], env=env, capture_output=True, text=True, check=False
    )
    statuses = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    calls = [json.loads(line) for line in call_log.read_text().splitlines()] if call_log.exists() else []
    cancels = cancel_log.read_text().splitlines() if cancel_log.exists() else []
    dispatches = dispatch_log.read_text().splitlines() if dispatch_log.exists() else []
    ended = {0: "green", -signal.SIGTERM: "cancelled"}.get(done.returncode, "red")
    assert ended == expect, f"ended {ended}, expected {expect}\n{done.stdout}{done.stderr}"
    summary_file = tmp_path / "summary.md"
    summary = summary_file.read_text(encoding="utf-8") if summary_file.exists() else ""
    return Run(
        statuses, done.stdout + done.stderr, calls, cancels, done.returncode, dispatches=dispatches, summary=summary
    )


# --- the names --------------------------------------------------------------------------------------------------------


def test_no_name_on_a_release_pull_request_contains_the_standard() -> None:
    """Owner decision of 2026-12-14: no check, status, job or workflow name of the release gate contains `A38`."""
    data = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    assert data["name"] == "release gate"
    [job] = data["jobs"].values()
    assert job["name"] == "release gate run"
    assert "a38" not in job["name"].lower()
    assert "a38" not in job["steps"][0]["name"].lower()
    for context in ALL_CONTEXTS:
        assert "a38" not in context.lower()


def test_a_complete_run_posts_exactly_the_one_required_status(tmp_path: Path) -> None:
    """User request on DFXswiss/agent#1560: one visible status, the required `release gate`; every item is a row of the
    linked job summary."""
    run = run_release_gate(tmp_path)
    assert [status["context"] for status in run.statuses] == [CONTEXT]
    assert all("a38" not in status["description"].lower() for status in run.statuses)
    assert all(len(status["description"]) <= 140 for status in run.statuses)
    assert set(run.rows()) == {*LIGHT.values(), *HEAVY.values(), "release review", "Cloudflare security review"}
    assert "a38" not in run.summary.lower()
    assert run.status_link().startswith(RUN_URL + "#gate-")


def test_the_summary_shows_kind_state_detail_and_link_of_every_item(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path)
    rows = run.rows()
    assert rows["platform-static"]["kind"] == "light check"
    assert rows["test"] == {
        "kind": "heavy suite",
        "state": "success",
        "description": "passed (attempt 1)",
        "url": "https://github.com/DFXswiss/agent/actions/runs/1003",
    }
    assert rows["release review"]["kind"] == "review record"
    assert f"head `{HEAD}`" in run.summary
    assert "**all suites and both records passed**" in run.summary
    assert "[#7](https://github.com/DFXswiss/agent/pull/7)" in run.summary


@pytest.mark.parametrize("context", sorted(SUITE_CONTEXTS.values()) + sorted(RECORD_CONTEXTS.values()))
def test_a_former_item_status_on_the_head_is_kept_up_to_date(tmp_path: Path, context: str) -> None:
    """A head that carries a former item status (posted before this change, or by an older gate file that a dispatch on
    main ran) has it updated, so it never stands stale; a head without it gets none."""
    stale = [{"sha": HEAD, "context": context, "state": "pending", "description": "old", "target_url": "x"}]
    run = run_release_gate(tmp_path, existing=stale)
    assert {status["context"] for status in run.statuses} == {CONTEXT, context}
    assert run.status_final(context) == "success"
    assert run.status_description(context) == run.description(context)
    assert run.status_link(context) == run.link(context)
    again = run_release_gate(tmp_path / "again", existing=[*stale, *_existing(run)], run_url=RUN_URL + "0")
    assert again.statuses == []


# --- which pull request it judges ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        ("issue_comment", "refs/heads/develop"),
        ("workflow_run", "refs/heads/develop"),
        ("workflow_dispatch", "refs/heads/main"),
    ],
)
def test_a_complete_stage_3_is_success(tmp_path: Path, event: str, ref: str) -> None:
    """Every run of the shared group judges the open release pull request found through the API and posts every
    status: each suite and record `success`, the overall `release gate` `success`."""
    run = run_release_gate(tmp_path, event=event, ref=ref)
    for context in ALL_CONTEXTS:
        assert run.final(context) == "success", context
    assert run.link() == RUN_URL
    assert run.link(SUITE_CONTEXTS["test.yml"]) == "https://github.com/DFXswiss/agent/actions/runs/1003"
    assert run.description(SUITE_CONTEXTS["test.yml"]) == "passed (attempt 1)"
    assert run.link(RECORD_CONTEXTS["release-review"]).endswith("#issuecomment-101")


@pytest.mark.parametrize(
    "ref", ["refs/heads/develop", "refs/heads/staging", "refs/heads/feature", "refs/heads/Main", ""]
)
def test_a_dispatch_outside_main_is_refused_and_posts_nothing(tmp_path: Path, ref: str) -> None:
    run = run_release_gate(tmp_path, event="workflow_dispatch", ref=ref, expect="red")
    assert run.statuses == []
    assert "a dispatch runs only on refs/heads/main" in run.output


@pytest.mark.parametrize("event", ["issue_comment", "workflow_run"])
def test_no_open_release_pull_request_posts_nothing_and_ends_green(tmp_path: Path, event: str) -> None:
    run = run_release_gate(tmp_path, pulls=[], event=event)
    assert run.statuses == []
    assert "no open release pull request staging -> main; nothing posted" in run.output


@pytest.mark.parametrize(
    "pull",
    [
        release_pull(base={"ref": "develop"}),
        release_pull(base={"ref": "Main"}),
        release_pull(state="closed"),
        release_pull(state="closed", merged=False),
        release_pull(state="closed", merged=True, base={"ref": "develop"}),
        release_pull(state="closed", merged="true"),
        release_pull(base={}),
    ],
)
def test_a_pull_request_that_is_not_open_into_main_gets_no_status(tmp_path: Path, pull: dict[str, Any]) -> None:
    """The lookup keeps only open pull requests into main (also when the API ignored the filter), for the required run
    as for every other run - also one closed without merge or merged into another base."""
    assert run_release_gate(tmp_path, pulls=[pull], unfiltered_pulls=True).statuses == []
    run = run_release_gate(tmp_path / "pr", pulls=[pull], event="pull_request", unfiltered_pulls=True)
    assert run.statuses == []
    assert "no open release pull request staging -> main; nothing posted" in run.output


def test_the_required_run_of_a_release_pull_request_already_merged_into_main_ends_green(tmp_path: Path) -> None:
    """A `pull_request` run that raced the merge (observed on DFXswiss/agent#1335, run 49761436491) finds no open
    release pull request: the merge cannot be undone, so it posts nothing and ends green, even when failing suites or
    no records would have made an open release pull request red."""
    runs, jobs = green_runs()
    runs["test.yml"][-1]["conclusion"] = "failure"
    pull = release_pull(state="closed", merged=True)
    run = run_release_gate(tmp_path, pulls=[pull], runs=runs, jobs=jobs, comments=[], event="pull_request")
    assert run.statuses == []
    assert run.cancels == []
    assert not [call for call in run.calls if any("/issues/" in arg for arg in call)]


@pytest.mark.parametrize(
    "head",
    [
        {"sha": HEAD, "ref": "develop", "repo": {"full_name": REPO}},
        {"sha": HEAD, "ref": "Staging", "repo": {"full_name": REPO}},
        {"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}},
        {"sha": HEAD, "ref": "staging", "repo": None},
    ],
)
def test_a_pull_request_into_main_that_is_no_release_pull_request_fails(tmp_path: Path, head: dict[str, Any]) -> None:
    """The pair is compared with case: only staging of this repository into main is a release pull request."""
    pulls = [release_pull(head=head)]
    run = run_release_gate(tmp_path, pulls=pulls, unfiltered_pulls=True)
    assert run.final() == "failure"
    assert run.description() == "the head is not staging of this repository"
    run = run_release_gate(tmp_path / "pr", pulls=pulls, event="pull_request", unfiltered_pulls=True)
    assert run.final() == "failure"


def _two_release_pulls() -> dict[str, Any]:
    runs, jobs = green_runs(HEAD, OTHER)
    pulls = [release_pull(), release_pull(number=8, head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    comments = {"7": passing_records()[:1], "8": passing_records(OTHER)}
    return {"pulls": pulls, "runs": runs, "jobs": jobs, "comments": comments}


def test_every_open_release_pull_request_is_judged_on_its_own(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, **_two_release_pulls())
    assert run.final(head=HEAD) == "pending"
    assert run.final(RECORD_CONTEXTS["cloudflare-security-review"], HEAD) == "pending"
    assert run.final(head=OTHER) == "success"


def test_a_pull_request_run_judges_every_open_release_pull_request(tmp_path: Path) -> None:
    """The required run judges and posts like every other run (owner's choice "c" of 2026-12-16)."""
    run = run_release_gate(tmp_path, event="pull_request", **_two_release_pulls())
    assert run.final(head=OTHER) == "success"
    assert run.final(head=HEAD) == "pending"


# --- the required run: always green, the status holds the merge ------------------------------------------------------


def test_the_required_run_is_green_on_success_and_posts_the_statuses(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, event="pull_request")
    assert run.final() == "success"
    assert run.cancels == []
    assert "release gate: judged; the status release gate holds the merge" in run.output


def test_the_required_run_is_green_on_a_failure_and_the_status_holds_the_merge(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-web-e2e.yml"][0]["conclusion"] = "failure"
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, event="pull_request")
    assert run.cancels == []
    assert run.final() == "failure"
    assert run.description() == "platform-web-e2e: failed: failure; start a new run by hand"


def _e2e_jobs(workflow: dict[str, Any]) -> list[str]:
    """The job names of a run of platform-web-e2e.yml as GitHub gives them: each matrix entry of `shard` expanded. The
    job `cancelled` only posts the suite's status after a cancelled run (ADR-2111, amendment of 2026-12-23) and tests
    nothing: it is no required job, though it must succeed like every job of the run."""
    names = []
    for job_id, job in workflow["jobs"].items():
        if job_id == dispatch_status.CANCELLED_JOB:
            continue
        shards = (job.get("strategy") or {}).get("matrix", {}).get("shard")
        names += [job["name"].replace("${{ matrix.shard }}", shard) for shard in shards] if shards else [job["name"]]
    return names


def test_the_gate_requires_every_job_of_the_sharded_end_to_end_suite() -> None:
    """REQUIRED_JOBS of the gate names exactly the test jobs of platform-web-e2e.yml: the Vitest job, every shard of its
    matrix and the job `merge` (and the fake runs of these tests have the same jobs). The job `cancelled` is left out:
    it only posts the suite's status (ADR-2111, amendment of 2026-12-23), but it must succeed like every job of the
    run."""
    workflow = yaml.safe_load((WORKFLOWS / "platform-web-e2e.yml").read_text(encoding="utf-8"))
    script = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][0]["run"]
    required = re.search(r'REQUIRED_JOBS = \{\s*"platform-web-e2e": \(([^)]*)\)', script)
    assert required is not None
    names = re.findall(r'"([^"]+)"', required.group(1))
    assert sorted(names) == sorted(_e2e_jobs(workflow)) == sorted(JOBS["platform-web-e2e.yml"])


MOVED_STATIC = {
    "web": ("npm ci", "npm run build:check", "npm run lint", "npm run typecheck"),
    "vitest": ("npm run test:coverage",),
    "e2e static": (
        "make -j2 --output-sync=target PYTHON=python3 platform-static-e2e-js platform-static-e2e-py",
        "make launcher-check",
    ),
}
"""ADR-1998: the checks that left the automatic push runs of platform-static and platform-pr-check, by the job of
platform-web.yml that runs them on the release head - the release build check of the web client (`npm ci` and
`npm run build:check`, the commands of `make platform-web-check`), web ESLint and Prettier (`npm run lint`), web tsc
(`npm run typecheck`), the web consistency and UI tests (every Vitest file of both projects in
`npm run test:coverage`), the E2E static checks and, since the amendment of 2026-12-24, the check of the launcher
(`make launcher-check`, the command of the step the push run of platform-pr-check ran)."""


def test_the_gate_requires_every_job_of_the_web_suite_that_holds_the_moved_static_checks() -> None:
    """REQUIRED_JOBS of the gate names exactly the jobs of platform-web.yml, each job runs the moved checks, and the
    release suites call platform-web.yml on staging, so every check that left the automatic push run of `static` must
    pass on exactly the release head before main (ADR-1998)."""
    workflow = yaml.safe_load((WORKFLOWS / "platform-web.yml").read_text(encoding="utf-8"))
    script = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][0]["run"]
    required = re.search(r'\n {4}"platform-web": \(([^)]*)\),', script)
    assert required is not None
    names = re.findall(r'"([^"]+)"', required.group(1))
    jobs = {job.get("name", key): job for key, job in workflow["jobs"].items()}
    key_of = {job.get("name", key): key for key, job in workflow["jobs"].items()}
    assert sorted(jobs) == sorted(JOBS["platform-web.yml"]) == sorted(MOVED_STATIC)
    # the gate names the two jobs of the static checks; the job of the Vitest suite counts like every job of a run (a
    # control script may not name the heavy suite's runner, `HEAVY_COMMAND` of tests/platform/test_ci_start_rule.py)
    assert names == ["web", "e2e static"]
    assert "platform-web.yml" in HEAVY
    for name, commands in MOVED_STATIC.items():
        job = jobs[name]
        assert "if" not in job, name
        assert "continue-on-error" not in job, name
        runs = [str(step.get("run") or "") for step in job["steps"]]
        for command in commands:
            assert command in runs, (name, command)
        # the only steps with a condition post the commit status of a dispatched run, exactly as pinned (ADR-2111)
        context = dispatch_status.HEAVY_STEPS["platform-web.yml"][key_of[name]][0]
        pinned = [
            dispatch_status.status_step(kind, context, workdir=dispatch_status.needs_workdir(job), called=True)
            for kind in ("start", "final")
        ]
        conditional = [step for step in job["steps"] if "if" in step]
        if name == "vitest":
            # and the upload of its report, also after a failure (`heavy-results.yml`), which decides nothing
            assert str(conditional.pop(1)["uses"]).startswith("actions/upload-artifact@")
        assert conditional == pinned, name
        assert all("continue-on-error" not in step for step in job["steps"]), name
    # the release build check of the push run of `check` was `make platform-web-check`: the same two commands in web/
    assert jobs["web"]["defaults"] == {"run": {"working-directory": "web"}}
    recipe = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nplatform-web-check:\n")[1].split("\n")[0]
    assert recipe == "\tcd web && npm ci --no-audit --no-fund && npm run build:check"
    package = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert package["lint"] == "eslint . --max-warnings 0 && prettier --check ."
    assert package["typecheck"].startswith("tsc ")
    # every project of the Vitest configuration, no --project filter: the node project holds the listed web
    # consistency tests, the ui project the UI tests of scripts/light_consistency.py
    assert package["test:coverage"].startswith("vitest run --coverage")
    assert "--project" not in package["test:coverage"]
    suites = yaml.safe_load((WORKFLOWS / "platform-release-suites.yml").read_text(encoding="utf-8"))["jobs"]
    assert suites["platform-web"] == {
        "name": "platform-web",
        "if": "github.ref == 'refs/heads/staging'",
        "permissions": dispatch_status.PERMISSIONS,
        "uses": "./.github/workflows/platform-web.yml",
    }


def _launcher_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps of a job that run the check of the launcher."""
    return [step for step in job["steps"] if "launcher-check" in str(step.get("run"))]


def test_the_release_head_gets_the_launcher_check_in_a_job_the_gate_requires() -> None:
    """ADR-1998, amendment of 2026-12-24: no push runs the check of the launcher any more
    (tests/platform/test_ci_start_rule.py), so the release head gets it in the release suites: one step of the job
    `e2e static` of platform-web.yml, the plain command with no condition, no directory of its own and no
    `continue-on-error`, in a job the gate requires by name; no other job of the suite runs it. The suite starts by
    hand only, so the step costs no second of a push."""
    workflow = yaml.safe_load((WORKFLOWS / "platform-web.yml").read_text(encoding="utf-8"))
    # PyYAML reads the key `on` as True
    assert set(workflow[True]) == {"workflow_dispatch", "workflow_call"}
    jobs = {job.get("name", key): job for key, job in workflow["jobs"].items()}
    assert {name: _launcher_steps(job) for name, job in jobs.items()} == {
        "web": [],
        "vitest": [],
        "e2e static": [{"run": "make launcher-check"}],
    }
    job = jobs["e2e static"]
    assert "defaults" not in job
    # after the checkout, before the step that posts the job's result
    steps = job["steps"]
    position = steps.index({"run": "make launcher-check"})
    assert any(str(step.get("uses", "")).startswith("actions/checkout@") for step in steps[:position])
    assert position == len(steps) - 2
    script = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][0]["run"]
    assert '"platform-web": ("web", "e2e static"),' in script
    recipe = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nlauncher-check:\n")[1].split("\n")[0]
    assert recipe == "\tscripts/launcher/check.sh"


def test_the_launcher_pin_sees_a_suite_without_the_launcher_check() -> None:
    """Mutation: the helper finds no step in a job that lost the check, and one that runs it under a condition is no
    plain step, which the test above refuses."""
    without = {"steps": [{"run": "make -j2 platform-static-e2e-js"}, {"uses": "actions/checkout@x"}]}
    assert _launcher_steps(without) == []
    conditional = {"if": "github.event_name == 'push'", "run": "make launcher-check"}
    assert _launcher_steps({"steps": [conditional]}) != [{"run": "make launcher-check"}]


@pytest.mark.parametrize("dropped", ["e2e static", "web"])
def test_a_run_of_the_web_suite_without_a_job_fails(tmp_path: Path, dropped: str) -> None:
    """A green run of platform-web that lacks a job of the static checks (taken out of the workflow, never created) is
    no passed suite."""
    runs, jobs = green_runs()
    run_id = str(runs["platform-web.yml"][0]["id"])
    jobs[run_id] = [job for job in jobs[run_id] if job["name"] != dropped]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final() == "failure"
    assert run.description() == f"platform-web: failed: no job {dropped}; start a new run by hand"


@pytest.mark.parametrize("dropped", ["e2e volume-2", "e2e merge", "e2e unit coverage"])
def test_a_run_of_the_end_to_end_suite_without_a_shard_fails(tmp_path: Path, dropped: str) -> None:
    """A green run that lacks a shard or the job `merge` (taken out of the matrix, never created) is no passed suite."""
    runs, jobs = green_runs()
    run_id = str(runs["platform-web-e2e.yml"][0]["id"])
    jobs[run_id] = [job for job in jobs[run_id] if job["name"] != dropped]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final() == "failure"
    assert run.description() == f"platform-web-e2e: failed: no job {dropped}; start a new run by hand"


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure"])
def test_a_shard_that_did_not_pass_fails_the_end_to_end_suite(tmp_path: Path, conclusion: str) -> None:
    runs, jobs = green_runs()
    run_id = str(runs["platform-web-e2e.yml"][0]["id"])
    jobs[run_id] = [{**job, "conclusion": conclusion} if job["name"] == "e2e main-2" else job for job in jobs[run_id]]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final() == "failure"
    assert run.description() == f"platform-web-e2e: failed: {conclusion}; start a new run by hand"


def test_the_release_suites_run_without_a_shard_fails_the_end_to_end_suite(tmp_path: Path) -> None:
    jobs = [job for job in suites_jobs() if job["name"] != "platform-web-e2e / e2e devices-1"]
    runs, all_jobs = with_suites(suites_run("success"), jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    context = SUITE_CONTEXTS["platform-web-e2e.yml"]
    assert run.final(context) == "failure"
    assert run.description(context) == "failed: no job e2e devices-1; start a new run by hand"
    assert run.final(SUITE_CONTEXTS["platform-web.yml"]) == "success"


@pytest.mark.parametrize("dropped", ["web", "e2e static"])
def test_the_release_suites_run_without_a_job_of_the_web_static_checks_fails_the_web_suite(
    tmp_path: Path, dropped: str
) -> None:
    """ADR-1998: a green run of the release suites whose called `platform-web` lacks the job of the web static checks
    or of the E2E static checks (taken out of the workflow, never created) is no passed web suite."""
    jobs = [job for job in suites_jobs() if job["name"] != f"platform-web / {dropped}"]
    runs, all_jobs = with_suites(suites_run("success"), jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    context = SUITE_CONTEXTS["platform-web.yml"]
    assert run.final(context) == "failure"
    assert run.description(context) == f"failed: no job {dropped}; start a new run by hand"
    assert run.final(SUITE_CONTEXTS["platform-web-e2e.yml"]) == "success"
    assert run.final() == "failure"


@pytest.mark.parametrize("case", ["running", "no-record"])
def test_the_required_run_never_cancels_itself_while_the_gate_is_pending(tmp_path: Path, case: str) -> None:
    """The case of the staging head 6a6c2fdc (DFXswiss/agent#1434): the required run cancelled itself while the gate was
    pending, which left a cancelled, red check run on the newest staging commit. Now it ends green, and the status
    `release gate` stays `pending`, which blocks the merge."""
    runs, jobs = green_runs()
    comments = passing_records()
    if case == "running":
        runs["test.yml"][0].update({"status": "in_progress", "conclusion": None})
    else:
        comments = comments[1:]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=comments, event="pull_request")
    assert run.cancels == []
    assert run.final() == "pending"
    assert not [call for call in run.calls if any(arg.endswith("/cancel") for arg in call)]


@pytest.mark.parametrize("run_id", ["", "x"])
def test_a_run_without_its_run_id_ends_red_and_judges_nothing(tmp_path: Path, run_id: str) -> None:
    run = run_release_gate(tmp_path, event="pull_request", run_id=run_id, expect="red")
    assert run.statuses == []
    assert "no run ID; the order of the runs cannot be kept" in run.output


# --- the order of the runs: no cancelled check run on the newest commit ---------------------------------------------


def gate_run(ident: int, status: str = "in_progress", **extra: Any) -> dict[str, Any]:
    return {"id": ident, "status": status, "conclusion": None, "event": "workflow_run", **extra}


def gate_jobs(ident: int, status: str, conclusion: str | None = None) -> dict[str, list[dict[str, Any]]]:
    return {str(ident): [{"name": "release gate run", "status": status, "conclusion": conclusion}]}


def _with_gate_jobs(extra: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    _runs, jobs = green_runs()
    return {**jobs, **extra}


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("queued", None), ("in_progress", None), ("completed", "success"), ("completed", "failure")],
)
@pytest.mark.parametrize("event", ["pull_request", "issue_comment", "workflow_run"])
def test_a_superseded_run_ends_green_and_posts_nothing(
    tmp_path: Path, event: str, status: str, conclusion: str | None
) -> None:
    """The case of the develop head 52986222: three superseded runs that GitHub's concurrency cancelled stood as
    cancelled check runs on it. A run that finds a newer judging run stops green instead."""
    run = run_release_gate(
        tmp_path,
        event=event,
        gate_runs=[gate_run(5000)],
        jobs=_with_gate_jobs(gate_jobs(5000, status, conclusion)),
    )
    assert run.statuses == []
    assert run.dispatches == []
    assert "release gate: superseded; run 5000 judges" in run.output


@pytest.mark.parametrize(("status", "conclusion"), [("completed", "skipped"), ("completed", "cancelled"), (None, None)])
def test_a_newer_run_that_judges_nothing_supersedes_nothing(
    tmp_path: Path, status: str | None, conclusion: str | None
) -> None:
    """A newer run whose job GitHub skipped, a person cancelled, or that has no job yet judges nothing."""
    jobs = _with_gate_jobs(gate_jobs(5000, status, conclusion) if status else {})
    run = run_release_gate(tmp_path, gate_runs=[gate_run(5000)], jobs=jobs)
    assert run.final() == "success"
    assert "superseded" not in run.output


def test_a_run_superseded_while_it_judges_stops_before_its_first_post(tmp_path: Path) -> None:
    """A newer run that starts after this run checked at its start (the third listing of the gate's runs is the one
    before the first post) stops it before any status."""
    run = run_release_gate(
        tmp_path, gate_runs=[gate_run(5000, after=3)], jobs=_with_gate_jobs(gate_jobs(5000, "in_progress"))
    )
    assert run.statuses == []
    assert "release gate: superseded; run 5000 judges" in run.output


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_an_older_judging_run_is_waited_for_and_a_wait_too_long_fails_closed(tmp_path: Path, status: str) -> None:
    """Review 1 finding 1: a run that breaks in the order wait sets the overall status pending, so the older run it
    may have superseded never leaves an older `success` standing."""
    existing = [{"sha": HEAD, "context": CONTEXT, "state": "success", "description": "old", "target_url": "x"}]
    run = run_release_gate(
        tmp_path,
        gate_runs=[gate_run(4000, status=status)],
        jobs=_with_gate_jobs(gate_jobs(4000, status)),
        existing=existing,
        expect="red",
    )
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; it is judged again on the next event"
    assert "older runs [4000] still judge" in run.output


def test_a_run_that_breaks_before_the_lookup_still_sets_pending(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, fail=["platform-release-gate.yml/runs?"], expect="red")
    assert run.final() == "pending"


def test_an_older_run_that_ends_during_the_wait_lets_the_newer_judge(tmp_path: Path) -> None:
    run = run_release_gate(
        tmp_path,
        gate_runs=[gate_run(4000, done_after=4)],
        jobs=_with_gate_jobs(gate_jobs(4000, "in_progress")),
        order_wait="30",
    )
    assert "waiting for the older runs [4000]" in run.output
    assert run.final() == "success"


def test_a_run_superseded_while_it_waits_stops_green(tmp_path: Path) -> None:
    jobs = _with_gate_jobs({**gate_jobs(4000, "in_progress"), **gate_jobs(5000, "in_progress")})
    run = run_release_gate(tmp_path, gate_runs=[gate_run(4000), gate_run(5000, after=3)], jobs=jobs, order_wait="30")
    assert "waiting for the older runs [4000]" in run.output
    assert "release gate: superseded; run 5000 judges" in run.output
    assert run.statuses == []


def test_a_run_skipped_or_cancelled_by_github_is_passed_over_without_reading_its_jobs(tmp_path: Path) -> None:
    """Review 1 finding 2: the request budget of the workflow token."""
    runs = [
        gate_run(5000, status="completed", conclusion="skipped"),
        gate_run(5001, status="completed", conclusion="cancelled"),
    ]
    run = run_release_gate(tmp_path, gate_runs=runs)
    assert run.final() == "success"
    assert not [call for call in run.calls if any("/actions/runs/500" in arg for arg in call)]


@pytest.mark.parametrize(
    ("run_status", "job"),
    [("completed", ("completed", "success")), ("in_progress", ("completed", "skipped")), ("queued", None)],
)
def test_an_older_run_that_does_not_judge_is_not_waited_for(
    tmp_path: Path, run_status: str, job: tuple[str, str] | None
) -> None:
    jobs = _with_gate_jobs(gate_jobs(4000, *job) if job else {})
    run = run_release_gate(tmp_path, gate_runs=[gate_run(4000, status=run_status)], jobs=jobs)
    assert run.final() == "success"


def test_no_run_of_the_gate_shares_a_concurrency_group() -> None:
    """GitHub cancels a superseded run of a shared group, and a cancelled check run on the newest commit makes it red:
    the gate has no concurrency group; the script keeps the order."""
    data = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    assert "concurrency" not in data
    assert "concurrency" not in data["jobs"]["gate"]


# --- the suites -----------------------------------------------------------------------------------------------------


MANUAL_START = "not started - start the release suites by hand on staging"
EVENTS_OF_THE_GATE = ["pull_request", "issue_comment", "workflow_run", "schedule", "workflow_dispatch"]


@pytest.mark.parametrize("event", EVENTS_OF_THE_GATE)
@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_missing_suite_is_never_started_and_holds_the_gate_pending(tmp_path: Path, workflow: str, event: str) -> None:
    """Default CI budget (ADR-1065 sections 8 and 9 as amended 2026-12-19): the gate starts no heavy suite, on no event
    and not as a fallback; a suite without a counted run at the release head stays pending, so the merge stays held."""
    runs, jobs = green_runs()
    runs[workflow] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, event=event, ref="refs/heads/main")
    assert run.dispatches == []
    context = SUITE_CONTEXTS[workflow]
    assert run.final(context) == "pending"
    assert run.description(context) == MANUAL_START
    assert run.final() == "pending"


@pytest.mark.parametrize("event", EVENTS_OF_THE_GATE)
def test_no_suite_is_started_without_any_counted_run(tmp_path: Path, event: str) -> None:
    """Neither the release suites nor a suite's own workflow is dispatched, also when no suite has any run and also
    without an open release pull request; no dispatch request is sent at all."""
    runs, jobs = green_runs()
    for workflow in HEAVY:
        runs[workflow] = []
    runs.pop(SUITES, None)
    choices: tuple[list[dict[str, Any]] | None, ...] = (None, [])
    for pulls in choices:
        run = run_release_gate(
            tmp_path / str(pulls),
            runs=runs,
            jobs=jobs,
            event=event,
            ref="refs/heads/main",
            pulls=pulls,
        )
        assert run.dispatches == []
        assert not [call for call in run.calls if any("/dispatches" in arg for arg in call)]
        assert not [
            call
            for call in run.calls
            if "-X" in call and "POST" in call and not any("/statuses/" in arg for arg in call)
        ]


def test_the_gate_holds_no_right_to_start_a_workflow() -> None:
    """The gate reads runs (`actions: read`) and can dispatch nothing, so no fallback can start a heavy suite."""
    data = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    assert data["permissions"]["actions"] == "read"
    assert "/dispatches" not in GATE.read_text(encoding="utf-8")


LIGHT_PUSH_SKIP = (
    "!(github.event.workflow_run.event == 'push' && github.event.workflow_run.run_attempt == 1 && "
    "(github.event.workflow_run.name == 'platform-static' || github.event.workflow_run.name == 'platform-pr-check'))"
)


def _gate_job_runs(event: dict[str, Any]) -> bool:
    """Evaluate the workflow_run part of the gate job's condition for one `workflow_run` payload (the only part this
    rule changes): staging of this repository, and not the first attempt of a light check's push run."""
    condition = " ".join(yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["if"].split())
    assert LIGHT_PUSH_SKIP in condition
    run = event
    return (
        run["head_repository"] == REPO
        and run["head_branch"] == "staging"
        and not (run["event"] == "push" and run["run_attempt"] == 1 and run["name"] in LIGHT.values())
    )


def test_the_gate_follows_every_judged_workflow_and_keeps_its_schedule() -> None:
    """Release freshness: every judged workflow and the release suites stay `workflow_run` triggers with all three
    types, and the schedule stays four times an hour (the fallback for a dropped event)."""
    data = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    on = data.get("on", data.get(True))
    assert on["workflow_run"]["workflows"] == [
        "platform-static",
        "platform-pr-check",
        "test",
        "platform-runner",
        "platform-web",
        "platform-web-e2e",
        "release suites",
    ]
    assert on["workflow_run"]["types"] == ["requested", "in_progress", "completed"]
    assert on["schedule"] == [{"cron": "7,22,37,52 * * * *"}]


@pytest.mark.parametrize(
    ("name", "event", "attempt", "runs"),
    [
        # the staging push's own light runs: no gate run (default CI budget)
        ("platform-static", "push", 1, False),
        ("platform-pr-check", "push", 1, False),
        # a re-run or a person's dispatch of a light check: judged at once, so no stale success stands
        ("platform-static", "push", 2, True),
        ("platform-pr-check", "push", 3, True),
        ("platform-static", "workflow_dispatch", 1, True),
        ("platform-pr-check", "workflow_dispatch", 1, True),
        # every heavy run and the release suites: judged on every attempt
        ("test", "workflow_dispatch", 1, True),
        ("platform-web-e2e", "workflow_dispatch", 2, True),
        ("release suites", "workflow_dispatch", 1, True),
    ],
)
def test_only_the_first_attempt_of_a_light_push_run_starts_no_gate_run(
    name: str, event: str, attempt: int, runs: bool
) -> None:
    payload = {"head_repository": REPO, "head_branch": "staging", "event": event, "run_attempt": attempt, "name": name}
    assert _gate_job_runs(payload) is runs


def test_a_rerun_of_a_light_check_on_a_passed_head_holds_the_gate_pending(tmp_path: Path) -> None:
    """No stale success: a head that passed shows `pending` as soon as a re-run of a light check is requested, and
    `failure` once it failed; the re-run's events start a judging run (above)."""
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None, "run_attempt": 2})
    run = run_release_gate(tmp_path / "running", runs=runs, jobs=jobs, event="workflow_run")
    assert run.final() == "pending"
    runs["platform-static.yml"][0].update({"status": "completed", "conclusion": "failure"})
    run = run_release_gate(tmp_path / "failed", runs=runs, jobs=jobs, event="workflow_run")
    assert run.final() == "failure"


@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_suite_that_is_not_started_is_pending_never_failure(tmp_path: Path, workflow: str) -> None:
    """The release head is not the staging head (staging moved on): the suite stays not started on the release head
    until a person starts it there."""
    runs, jobs = green_runs()
    runs[workflow] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.dispatches == []
    context = SUITE_CONTEXTS[workflow]
    assert run.final(context) == "pending"
    assert run.description(context) == MANUAL_START
    assert run.link(context) == f"https://github.com/DFXswiss/agent/actions/workflows/{workflow}"
    assert run.final() == "pending"
    assert run.description() == f"7 of 8 passed; waiting for: {HEAVY[workflow]}"


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "requested", "pending"])
@pytest.mark.parametrize("attempt", [1, 3])
def test_a_running_suite_is_pending(tmp_path: Path, status: str, attempt: int) -> None:
    """The case of DFXswiss/agent#1079: suites started by hand and still running are `pending`, not `failure`."""
    runs, jobs = green_runs()
    runs["test.yml"][0].update({"status": status, "conclusion": None, "run_attempt": attempt})
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    context = SUITE_CONTEXTS["test.yml"]
    assert run.final(context) == "pending"
    assert run.description(context) == f"running (attempt {attempt})"
    assert run.link(context) == "https://github.com/DFXswiss/agent/actions/runs/1003"
    assert run.final() == "pending"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required"])
@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_newest_run_that_did_not_succeed_fails(tmp_path: Path, workflow: str, conclusion: str) -> None:
    runs, jobs = green_runs()
    runs[workflow][0]["conclusion"] = conclusion
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    context = SUITE_CONTEXTS[workflow]
    assert run.final(context) == "failure"
    assert run.description(context) == f"failed: {conclusion}; start a new run by hand"
    assert run.final() == "failure"
    assert run.description() == f"{HEAVY[workflow]}: failed: {conclusion}; start a new run by hand"


@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_a_light_check_counts_for_the_overall_status_without_a_status_of_its_own(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    runs[workflow] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final() == "pending"
    assert {status["context"] for status in run.statuses} == {CONTEXT}
    assert run.rows()[LIGHT[workflow]]["state"] == "pending"
    runs[workflow] = [run_of(5000, "failure", "push")]
    run = run_release_gate(tmp_path / "failed", runs=runs, jobs=jobs)
    assert run.final() == "failure"


@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_suite_run_of_an_older_head_does_not_count(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    runs[workflow][0]["head_sha"] = OLDER
    assert run_release_gate(tmp_path, runs=runs, jobs=jobs).final(SUITE_CONTEXTS[workflow]) == "pending"
    run = run_release_gate(tmp_path / "x", runs=runs, jobs=jobs, unfiltered=True)
    assert run.final(SUITE_CONTEXTS[workflow]) == "pending"


def test_the_newest_run_decides_not_an_older_green_one(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(run_of(2000, "failure", "workflow_dispatch"))
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, event="workflow_run")
    assert run.final(SUITE_CONTEXTS["platform-runner.yml"]) == "failure"
    assert run.link(SUITE_CONTEXTS["platform-runner.yml"]).endswith("/runs/2000")


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_a_rerun_of_the_newest_failed_run_is_pending_not_the_older_green_one(tmp_path: Path, status: str) -> None:
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(run_of(2000, None, "workflow_dispatch", status=status, attempt=2))
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["platform-runner.yml"]) == "pending"
    assert run.description(SUITE_CONTEXTS["platform-runner.yml"]) == "running (attempt 2)"


COMPARISON = "platform-runner storage comparison"


def test_a_storage_comparison_is_no_run_of_the_suite(tmp_path: Path) -> None:
    """A manual run with the input `storage_comparison` carries its own title: it neither fails nor holds a suite that
    passed, never passes one that did not run, and never hides a failed run."""
    workflow = yaml.safe_load((WORKFLOWS / "platform-runner.yml").read_text(encoding="utf-8"))
    named = f"${{{{ inputs.storage_comparison && '{COMPARISON}' || 'platform-runner' }}}}"
    assert workflow["run-name"] == named
    assert f'COMPARISON = "{COMPARISON}"' in committed_script()
    context = SUITE_CONTEXTS["platform-runner.yml"]
    ended = {**run_of(2000, "failure", "workflow_dispatch"), "display_title": COMPARISON}
    running = {**run_of(2001, None, "workflow_dispatch", status="in_progress"), "display_title": COMPARISON}
    runs, jobs = green_runs()
    runs["platform-runner.yml"][0]["display_title"] = "platform-runner"
    runs["platform-runner.yml"] += [ended, running]
    assert run_release_gate(tmp_path / "green", runs=runs, jobs=jobs).final() == "success"
    runs["platform-runner.yml"][0]["conclusion"] = "failure"
    assert run_release_gate(tmp_path / "red", runs=runs, jobs=jobs).final(context) == "failure"
    runs["platform-runner.yml"] = [{**ended, "conclusion": "success"}]
    jobs["2000"] = [{"name": "combine", "conclusion": "success"}]
    assert run_release_gate(tmp_path / "alone", runs=runs, jobs=jobs).final(context) == "pending"


def test_a_newer_green_run_after_a_failed_one_passes(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["test.yml"].insert(0, run_of(900, "failure", "workflow_dispatch"))
    assert run_release_gate(tmp_path, runs=runs, jobs=jobs).final() == "success"


@pytest.mark.parametrize(
    ("event", "repo"),
    [
        ("pull_request", REPO),
        ("pull_request_target", REPO),
        ("issue_comment", REPO),
        ("schedule", REPO),
        ("workflow_dispatch", "someone/agent"),
        ("push", "someone/agent"),
    ],
)
def test_only_push_and_dispatch_runs_of_this_repository_count(tmp_path: Path, event: str, repo: str) -> None:
    runs, jobs = green_runs()
    runs["platform-runner.yml"][0]["conclusion"] = "failure"
    runs["platform-runner.yml"].append(run_of(3000, "success", event, repo=repo))
    jobs["3000"] = [{"name": "fake", "conclusion": "success"}]
    assert run_release_gate(tmp_path, runs=runs, jobs=jobs).final(SUITE_CONTEXTS["platform-runner.yml"]) == "failure"
    runs["platform-runner.yml"] = [run_of(3000, "success", event, repo=repo)]
    run = run_release_gate(tmp_path / "only", runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["platform-runner.yml"]) == "pending"


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure", None])
@pytest.mark.parametrize("position", [0, -1])
@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_job_that_did_not_succeed_fails_a_green_run(
    tmp_path: Path, workflow: str, conclusion: str | None, position: int
) -> None:
    runs, jobs = green_runs()
    jobs[str(runs[workflow][0]["id"])][position]["conclusion"] = conclusion
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS[workflow]) == "failure"
    assert run.description(SUITE_CONTEXTS[workflow]) == f"failed: {conclusion}; start a new run by hand"


def test_skipped_guest_linux_fails(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    jobs[str(runs["platform-runner.yml"][0]["id"])][2]["conclusion"] = "skipped"
    assert run_release_gate(tmp_path, runs=runs, jobs=jobs).final(SUITE_CONTEXTS["platform-runner.yml"]) == "failure"


@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_run_without_jobs_fails(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    jobs[str(runs[workflow][0]["id"])] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS[workflow]) == "failure"
    assert run.description(SUITE_CONTEXTS[workflow]) == "failed: no job; start a new run by hand"


# --- the release suites: the heavy suites as called workflows of one run a person starts on staging -----------------

SUITES = "platform-release-suites.yml"
SUITES_RUN = 7000
SUITES_URL = f"https://github.com/DFXswiss/agent/actions/runs/{SUITES_RUN}"


def suites_run(
    conclusion: str | None = "success",
    *,
    ident: int = SUITES_RUN,
    status: str = "completed",
    head: str = HEAD,
    branch: str = "staging",
    event: str = "push",
    repo: str = REPO,
    attempt: int = 1,
) -> dict[str, Any]:
    """A run of the release suites, as the runs API lists it (with its branch)."""
    run = run_of(ident, conclusion, event, head=head, status=status, repo=repo, attempt=attempt)
    return {**run, "head_branch": branch}


def suites_jobs() -> list[dict[str, Any]]:
    """The jobs of a green run of the release suites: each suite's jobs as `<suite> / <job>`, each with its own log,
    and the job `report <suite>` after it."""
    jobs: list[dict[str, Any]] = []
    for workflow, name in HEAVY.items():
        for job in JOBS[workflow]:
            url = f"{SUITES_URL}/job/{len(jobs)}"
            jobs.append({"name": f"{name} / {job}", "status": "completed", "conclusion": "success", "html_url": url})
        jobs.append({"name": f"report {name}", "status": "completed", "conclusion": "success"})
    return jobs


def suite_jobs(jobs: list[dict[str, Any]], workflow: str) -> list[dict[str, Any]]:
    return [job for job in jobs if job["name"].startswith(f"{HEAVY[workflow]} / ")]


def report_job(jobs: list[dict[str, Any]], workflow: str) -> dict[str, Any]:
    [job] = [job for job in jobs if job["name"] == f"report {HEAVY[workflow]}"]
    return job


def with_suites(
    run: dict[str, Any] | None = None, jobs: list[dict[str, Any]] | None = None
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Green light runs, no run of a heavy suite's own workflow, and one run of the release suites at the head."""
    runs, all_jobs = green_runs()
    for workflow in HEAVY:
        runs[workflow] = []
    chosen = suites_run() if run is None else run
    runs[SUITES] = [chosen]
    all_jobs[str(chosen["id"])] = suites_jobs() if jobs is None else jobs
    return runs, all_jobs


def jobs_reads(run: Run, ident: int = SUITES_RUN) -> int:
    return sum(1 for call in run.calls if any(f"/actions/runs/{ident}/jobs?" in arg for arg in call))


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_a_green_release_suites_run_passes_every_heavy_suite(tmp_path: Path, event: str) -> None:
    """DFXswiss/agent#1434: the suites ran as dispatched runs, which show in no pull request's Checks. Now one run
    of the release suites calls them all: its jobs decide each suite, its jobs are read once, and the gate starts
    nothing."""
    runs, jobs = with_suites(suites_run(event=event))
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    for workflow in HEAVY:
        assert run.final(SUITE_CONTEXTS[workflow]) == "success", workflow
        assert run.description(SUITE_CONTEXTS[workflow]) == "passed (attempt 1)"
        assert run.link(SUITE_CONTEXTS[workflow]) == SUITES_URL
    assert run.final() == "success"
    assert run.dispatches == []
    assert jobs_reads(run) == 1


@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_called_suite_is_pending_with_its_progress_until_it_ended(tmp_path: Path, workflow: str) -> None:
    jobs = suites_jobs()
    mine = suite_jobs(jobs, workflow)
    mine[0].update({"status": "in_progress", "conclusion": None})
    if len(mine) > 1:
        mine[-1].update({"conclusion": "failure"})
    report_job(jobs, workflow).update({"status": "queued", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    context = SUITE_CONTEXTS[workflow]
    failed = 1 if len(mine) > 1 else 0
    assert run.final(context) == "pending"
    assert run.description(context) == (
        f"running (attempt 1): {len(mine) - 1} of {len(mine)} jobs done, {failed} not passed"
    )
    assert run.link(context) == SUITES_URL
    # the other suites ended (their report jobs ran) and passed while the run still runs
    for other in set(HEAVY) - {workflow}:
        assert run.final(SUITE_CONTEXTS[other]) == "success", other
    assert run.final() == "pending"
    assert run.description() == f"7 of 8 passed; waiting for: {HEAVY[workflow]}"
    if failed:
        assert f"- {HEAVY[workflow]}: `{mine[-1]['name']}` failure - [log]({mine[-1]['html_url']})" in run.summary


@pytest.mark.parametrize("listed", [True, False])
def test_a_called_suite_that_has_not_begun_is_queued(tmp_path: Path, listed: bool) -> None:
    jobs = suites_jobs()
    for job in jobs:
        job.update({"status": "queued", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="queued", attempt=2), jobs if listed else [])
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    for workflow in HEAVY:
        assert run.final(SUITE_CONTEXTS[workflow]) == "pending"
        assert run.description(SUITE_CONTEXTS[workflow]) == "queued (attempt 2)"
    assert run.final() == "pending"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", None])
@pytest.mark.parametrize("workflow", sorted(HEAVY))
def test_a_called_suite_that_ended_with_a_job_not_passed_fails_and_links_its_log(
    tmp_path: Path, workflow: str, conclusion: str | None
) -> None:
    """The suite ended - its report job started - while the run still runs: the failure shows at once, linked to the
    log of the job that did not pass."""
    jobs = suites_jobs()
    bad = suite_jobs(jobs, workflow)[-1]
    bad["conclusion"] = conclusion
    report_job(jobs, workflow).update({"status": "in_progress", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    context = SUITE_CONTEXTS[workflow]
    assert run.final(context) == "failure"
    assert run.description(context) == f"failed: {conclusion}; start a new run by hand"
    assert run.link(context) == bad["html_url"]
    assert run.final() == "failure"
    assert "### Jobs that did not pass" in run.summary
    assert f"- {HEAVY[workflow]}: `{bad['name']}` {conclusion} - [log]({bad['html_url']})" in run.summary


def test_every_job_that_did_not_pass_is_listed_with_its_log(tmp_path: Path) -> None:
    """The summary is the diagnosis: all jobs not passed of every suite, not only the first, each with its log."""
    jobs = suites_jobs()
    bad = [suite_jobs(jobs, "platform-runner.yml")[1], suite_jobs(jobs, "platform-runner.yml")[2]]
    for job in bad:
        job["conclusion"] = "failure"
    runs, all_jobs = with_suites(suites_run("failure"), jobs)
    runs["test.yml"] = [run_of(8000, "failure", "workflow_dispatch")]
    all_jobs["8000"] = [
        {"name": "pytest 1/4", "conclusion": "success", "html_url": "https://x/job/1"},
        {"name": "pytest 2/4", "conclusion": "timed_out", "html_url": "https://x/job/2"},
    ]
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    for job in bad:
        assert f"- platform-runner: `{job['name']}` failure - [log]({job['html_url']})" in run.summary
    assert "- test: `pytest 2/4` timed_out - [log](https://x/job/2)" in run.summary
    assert "pytest 1/4" not in run.summary


def test_an_item_or_job_without_a_link_shows_no_link_and_a_backtick_ends_no_code_span(tmp_path: Path) -> None:
    jobs = suites_jobs()
    bad = suite_jobs(jobs, "test.yml")[0]
    bad.update({"conclusion": "failure", "name": "test / pytest `1/4`"})
    del bad["html_url"]
    run_ = suites_run("failure")
    del run_["html_url"]
    runs, all_jobs = with_suites(run_, jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    assert run.rows()["test"]["url"] == ""
    assert "| test | heavy suite | ❌ failure | failed: failure; start a new run by hand |  |" in run.summary
    assert "- test: `test / pytest '1/4'` failure\n" in run.summary
    assert run.final() == "failure"


def test_without_a_summary_file_the_summary_goes_to_the_log(tmp_path: Path) -> None:
    """A run outside GitHub (no GITHUB_STEP_SUMMARY): the same verdict and status, the summary in the log."""
    with_file = run_release_gate(tmp_path / "file")
    run = run_release_gate(tmp_path / "none", summary_path=None)
    assert run.summary == ""
    assert [(s["state"], s["description"]) for s in run.statuses] == [
        (s["state"], s["description"]) for s in with_file.statuses
    ]
    assert "| test | heavy suite | ✅ success | passed (attempt 1) |" in run.output


def test_a_summary_that_cannot_be_written_never_breaks_the_gate(tmp_path: Path) -> None:
    """The summary file is a directory: the write fails, the run says so, still judges, posts and ends green."""
    (tmp_path / "blocked").mkdir(parents=True)
    run = run_release_gate(tmp_path, summary_path=str(tmp_path / "blocked"))
    assert run.final() == "success"
    assert "release gate: the job summary was not written:" in run.output


@pytest.mark.parametrize("conclusion", ["cancelled", "failure", "startup_failure", None])
def test_a_finished_release_suites_run_without_a_suite_s_jobs_fails(tmp_path: Path, conclusion: str | None) -> None:
    """A run cancelled (by a person, or by a newer run on staging) before a suite began: the run's conclusion is the
    reason."""
    jobs = [job for job in suites_jobs() if not job["name"].startswith("platform-web-e2e")]
    runs, all_jobs = with_suites(suites_run(conclusion), jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    context = SUITE_CONTEXTS["platform-web-e2e.yml"]
    assert run.final(context) == "failure"
    assert run.description(context) == f"failed: {conclusion or 'no job'}; start a new run by hand"
    assert run.link(context) == SUITES_URL


def test_a_rerun_of_failed_jobs_is_judged_on_its_new_attempt(tmp_path: Path) -> None:
    """GitHub's "Re-run failed jobs": a new attempt of the same run; the jobs of its latest attempt decide (the passed
    suites keep their result), the re-run suite is pending again and passes when its new jobs pass."""
    jobs = suites_jobs()
    for job in [*suite_jobs(jobs, "platform-web.yml"), report_job(jobs, "platform-web.yml")]:
        job.update({"status": "queued", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="queued", attempt=2), jobs)
    run = run_release_gate(tmp_path, runs=runs, jobs=all_jobs)
    assert run.final(SUITE_CONTEXTS["platform-web.yml"]) == "pending"
    assert run.description(SUITE_CONTEXTS["platform-web.yml"]) == "queued (attempt 2)"
    assert run.final(SUITE_CONTEXTS["test.yml"]) == "success"
    assert run.description(SUITE_CONTEXTS["test.yml"]) == "passed (attempt 2)"
    runs, all_jobs = with_suites(suites_run(attempt=2))
    again = run_release_gate(tmp_path / "again", runs=runs, jobs=all_jobs, existing=_existing(run))
    assert again.final(SUITE_CONTEXTS["platform-web.yml"]) == "success"
    assert again.final() == "success"


@pytest.mark.parametrize(
    ("label", "changes", "unfiltered"),
    [
        ("older head", {"head": OLDER}, False),
        ("older head, unfiltered API", {"head": OLDER}, True),
        ("case variant of staging", {"branch": "Staging"}, False),
        ("another branch", {"branch": "develop"}, False),
        ("a pull request run", {"event": "pull_request"}, False),
        ("a fork", {"repo": "someone/agent"}, False),
    ],
)
def test_only_a_release_suites_run_of_exactly_the_staging_head_counts(
    tmp_path: Path, label: str, changes: dict[str, Any], unfiltered: bool
) -> None:
    """SHA isolation: a run of another commit, of another branch than staging (compared with case), of a pull request
    or of a fork never counts, also when the API ignored the head filter."""
    runs, jobs = with_suites(suites_run(**changes))
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, unfiltered=unfiltered)
    for workflow in HEAVY:
        assert run.final(SUITE_CONTEXTS[workflow]) == "pending", label
        assert run.description(SUITE_CONTEXTS[workflow]) == NOT_STARTED_TEXT, label
    assert jobs_reads(run) == 0, label


def test_the_newest_run_decides_between_the_release_suites_and_a_suite_s_own_run(tmp_path: Path) -> None:
    """A run of a suite's own workflow started after the release suites (a person's run on staging, which replaces the
    called one in the suite's group) decides, and the release suites decide over an older own run."""
    runs, jobs = with_suites()
    runs["test.yml"] = [run_of(8000, "failure", "workflow_dispatch")]
    runs["platform-web.yml"] = [run_of(900, "failure", "workflow_dispatch")]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["test.yml"]) == "failure"
    assert run.link(SUITE_CONTEXTS["test.yml"]).endswith("/runs/8000")
    assert run.final(SUITE_CONTEXTS["platform-web.yml"]) == "success"
    assert run.link(SUITE_CONTEXTS["platform-web.yml"]) == SUITES_URL


def test_a_newer_staging_head_judges_only_its_own_release_suites_run(tmp_path: Path) -> None:
    """Supersession: the release pull request's head moved to OTHER; the run of the older head counts nowhere, the
    newer head's run decides the newer head."""
    runs, jobs = with_suites(suites_run(head=HEAD))
    newer = suites_run(None, ident=7100, status="in_progress", head=OTHER)
    runs[SUITES].append(newer)
    jobs["7100"] = []
    pulls = [release_pull(head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    run = run_release_gate(tmp_path, pulls=pulls, runs=runs, jobs=jobs, comments=passing_records(OTHER))
    assert {status["path"] for status in run.statuses} == {f"repos/{REPO}/statuses/{OTHER}"}
    for workflow in HEAVY:
        assert run.final(SUITE_CONTEXTS[workflow], OTHER) == "pending"
        assert run.link(SUITE_CONTEXTS[workflow], OTHER).endswith("/runs/7100")
    assert run.dispatches == []
    assert jobs_reads(run) == 0


def test_a_manually_started_release_suites_run_that_shows_later_decides_without_any_start(tmp_path: Path) -> None:
    """A person starts the release suites by hand; until that run shows, the gate only judges pending and starts
    nothing, and once it shows and passed, the head passes."""
    runs, jobs = with_suites()
    before_runs = {name: list(value) for name, value in runs.items() if name != SUITES}
    before = run_release_gate(tmp_path / "before", runs=before_runs, jobs=jobs)
    assert before.dispatches == []
    assert before.final() == "pending"
    after = run_release_gate(tmp_path / "after", runs=runs, jobs=jobs)
    assert after.dispatches == []
    assert after.final() == "success"


def test_a_head_without_any_suite_run_starts_nothing_and_stays_pending(tmp_path: Path) -> None:
    """The former fallback (dispatch the release suites, or each missing suite one by one) is gone: no dispatch, every
    suite shows the manual start, the merge stays held, and the gate reads neither a workflow file nor the branch."""
    runs, jobs = green_runs()
    for workflow in HEAVY:
        runs[workflow] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.dispatches == []
    for workflow in HEAVY:
        assert run.description(SUITE_CONTEXTS[workflow]) == NOT_STARTED_TEXT
    assert run.final() == "pending"
    assert not [call for call in run.calls if any("/contents/" in arg or "/branches/" in arg for arg in call)]


def test_a_head_with_own_runs_of_every_suite_passes_without_the_release_suites(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path)
    assert run.dispatches == []
    assert run.final() == "success"


# --- the overall status ---------------------------------------------------------------------------------------------


def test_the_overall_status_is_failure_when_any_item_fails_even_with_others_pending(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["test.yml"] = []
    runs["platform-web.yml"][0]["conclusion"] = "cancelled"
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=[])
    assert run.final() == "failure"
    assert run.final(SUITE_CONTEXTS["test.yml"]) == "pending"
    assert run.final(RECORD_CONTEXTS["release-review"]) == "pending"


def test_the_overall_status_is_pending_while_anything_is_open(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["test.yml"] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=[])
    assert run.final() == "pending"
    assert run.description() == "5 of 8 passed; waiting for: test, release review, Cloudflare security review"
    # missing reviews are open, not failed, and the summary says what is to be done
    assert run.rows()["release review"]["state"] == "pending"
    assert "Open reviews (release review, Cloudflare security review) are pending, not failed" in run.summary


# --- statuses: only on change, short, no untrusted text ---------------------------------------------------------------


def test_an_unchanged_status_is_not_posted_again(tmp_path: Path) -> None:
    first = run_release_gate(tmp_path)
    existing = [{"sha": HEAD, **{k: v for k, v in status.items() if k != "path"}} for status in first.statuses]
    second = run_release_gate(tmp_path / "again", existing=existing)
    assert second.statuses == []
    # one item changed: only the overall status is posted, with the item in the summary
    runs, jobs = green_runs()
    runs["test.yml"] = []
    third = run_release_gate(tmp_path / "changed", existing=existing, runs=runs, jobs=jobs)
    assert {status["context"] for status in third.statuses} == {CONTEXT}
    assert third.rows()["test"]["state"] == "pending"


def _existing(run: Run) -> list[dict[str, str]]:
    return [{"sha": HEAD, **{k: v for k, v in status.items() if k != "path"}} for status in run.statuses]


def _stale(context: str) -> list[dict[str, str]]:
    return [{"sha": HEAD, "context": context, "state": "pending", "description": "old", "target_url": "x"}]


def test_a_newer_run_that_now_decides_is_posted_even_with_the_same_text(tmp_path: Path) -> None:
    """The link of a former item status is compared too: a newer running (or failed) run with the same description
    replaces the link of the run that no longer decides."""
    stale = _stale(SUITE_CONTEXTS["test.yml"])
    for state, conclusion, text in (
        ("in_progress", None, "running (attempt 1)"),
        ("completed", "failure", "failed: failure; start a new run by hand"),
    ):
        runs, jobs = green_runs()
        runs["test.yml"][0].update({"status": state, "conclusion": conclusion})
        first = run_release_gate(tmp_path / f"{state}-first", runs=runs, jobs=jobs, existing=stale)
        runs["test.yml"].append(run_of(2000, conclusion, "workflow_dispatch", status=state))
        jobs["2000"] = []
        second = run_release_gate(
            tmp_path / f"{state}-second", runs=runs, jobs=jobs, existing=[*stale, *_existing(first)]
        )
        posted = [status for status in second.statuses if status["context"] == SUITE_CONTEXTS["test.yml"]]
        assert [(status["description"], status["target_url"]) for status in posted] == [
            (text, "https://github.com/DFXswiss/agent/actions/runs/2000")
        ]
        assert second.link(SUITE_CONTEXTS["test.yml"]) == "https://github.com/DFXswiss/agent/actions/runs/2000"


def test_a_changed_detail_moves_the_overall_link_to_the_run_that_shows_it(tmp_path: Path) -> None:
    """A suite's progress changes while the overall text stays: the overall status is posted again with the new
    digest, so its link opens the run whose summary shows the newer progress."""
    jobs = suites_jobs()
    mine = suite_jobs(jobs, "test.yml")
    for job in mine:
        job.update({"status": "queued", "conclusion": None})
    mine[0].update({"status": "in_progress"})
    report_job(jobs, "test.yml").update({"status": "queued", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    first = run_release_gate(tmp_path / "first", runs=runs, jobs=all_jobs)
    mine[0].update({"status": "completed", "conclusion": "success"})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    later = run_release_gate(
        tmp_path / "later",
        runs=runs,
        jobs=all_jobs,
        existing=_existing(first),
        run_url=RUN_URL + "0",
    )
    assert later.description() == first.description()
    assert [status["context"] for status in later.statuses] == [CONTEXT]
    assert later.status_link().startswith(RUN_URL + "0#gate-")
    assert later.description(SUITE_CONTEXTS["test.yml"]).startswith("running (attempt 1): 1 of ")


def test_another_evaluation_compares_no_link_of_its_own_run(tmp_path: Path) -> None:
    """The overall status links the evaluation's own run, which is another run each time: an unchanged verdict is not
    posted again only because a later evaluation runs."""
    first = run_release_gate(tmp_path)
    later = run_release_gate(tmp_path / "later", existing=_existing(first), run_url=RUN_URL + "0")
    assert later.statuses == []


def test_descriptions_are_at_most_140_characters_and_compared_as_posted(tmp_path: Path) -> None:
    huge = 10**150
    tainted = comment("Looks good.", ident=huge, updated=EDITED_AT)
    run = run_release_gate(tmp_path, comments=[*passing_records(), tainted])
    assert run.statuses
    assert all(len(status["description"]) <= 140 for status in run.statuses)
    existing = [{"sha": HEAD, **{k: v for k, v in status.items() if k != "path"}} for status in run.statuses]
    assert (
        run_release_gate(tmp_path / "again", comments=[*passing_records(), tainted], existing=existing).statuses == []
    )


def test_no_comment_text_reaches_a_status(tmp_path: Path) -> None:
    body = record_body("release-review").replace(" -->", "-->") + "\nINJECTED <b>text</b> from a comment"
    run = run_release_gate(tmp_path, comments=[comment(body, ident=101), *passing_records()[1:]])
    assert all("INJECTED" not in status["description"] for status in run.statuses)
    assert "INJECTED" not in run.summary
    assert run.description(RECORD_CONTEXTS["release-review"]) == (
        "malformed record - post a new record comment (comment 101)"
    )


@pytest.mark.parametrize(
    "path",
    [
        "/actions/workflows/platform-web.yml/runs",
        "/actions/runs/1003/jobs",
        "/issues/7/comments",
        "/collaborators/",
        "/status?per_page=100",
    ],
)
def test_a_read_error_sets_the_overall_status_pending_and_ends_red(tmp_path: Path, path: str) -> None:
    run = run_release_gate(tmp_path, fail=[path], expect="red")
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; it is judged again on the next event"


def test_a_read_error_of_the_lookup_or_the_required_run_posts_nothing(tmp_path: Path) -> None:
    assert run_release_gate(tmp_path, fail=["pulls?state=open"], expect="red").statuses == []
    run = run_release_gate(tmp_path / "pr", fail=["/issues/7/comments"], event="pull_request", expect="red")
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; it is judged again on the next event"


# --- the jobs listing and transient errors of GitHub ----------------------------------------------------------------

JOBS_OF_TEST = "/actions/runs/1003/jobs"
"""The jobs listing of the green run of `test.yml` in `green_runs()`."""


def _reads(run: Run, fragment: str) -> list[list[str]]:
    return [call for call in run.calls if "-X" not in call and any(fragment in arg for arg in call)]


def _job_reads(run: Run) -> list[str]:
    return [arg for call in _reads(run, "/jobs?") for arg in call if "/jobs?" in arg]


def test_the_page_size_and_the_retry_bound_are_fixed() -> None:
    """Release gate runs 50279301549 and 50280406735: GitHub answered HTTP 502 for a page of 100 jobs of the release
    suites run (about 97 jobs), while a page of 30 answers. A transient 5xx of a read is retried at most three times."""
    script = committed_script()
    assert "\nJOBS_PAGE = 30\n" in script
    assert "\nRETRIES = 3\n" in script
    assert "\nRETRY_SECONDS = 5\n" in script
    assert not [line for line in script.splitlines() if "/jobs?" in line and "per_page=100" in line]


def test_the_jobs_of_a_run_are_read_30_per_page_with_every_page(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path)
    reads = _reads(run, "/jobs?")
    assert reads
    assert all("--paginate" in call for call in reads)
    assert all(arg.endswith("/jobs?filter=latest&per_page=30") for arg in _job_reads(run))
    assert run.final() == "success"


def test_every_listing_is_read_as_pages_without_jq(tmp_path: Path) -> None:
    """With --jq gh parses an error body before it names the status, so a 5xx with an HTML or empty body would show
    as a jq parse error, which is not retried (Review 1 of #1614): every paginated read uses --slurp and no --jq."""
    run = run_release_gate(tmp_path)
    paginated = [call for call in run.calls if "--paginate" in call]
    assert paginated
    assert all("--slurp" in call and "--jq" not in call for call in paginated)


@pytest.mark.parametrize(("failed", "final"), [(None, "success"), (96, "failure"), (0, "failure")])
def test_every_page_of_a_large_run_s_jobs_counts(tmp_path: Path, failed: int | None, final: str) -> None:
    """97 jobs (the release suites run of the defect) are four pages of 30: a job that did not pass on the first or
    the last page fails the suite."""
    runs, jobs = green_runs()
    jobs["1003"] = [{"name": f"job {number}", "conclusion": "success"} for number in range(97)]
    if failed is not None:
        jobs["1003"][failed]["conclusion"] = "failure"
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["test.yml"]) == final
    assert run.final() == final


@pytest.mark.parametrize("message", ["gh: HTTP 502", "gh: Server Error (HTTP 503)", "gh: HTTP 504", "<html> 502"])
def test_a_transient_5xx_of_a_read_is_read_again_up_to_the_bound(tmp_path: Path, message: str) -> None:
    run = run_release_gate(tmp_path, flaky=[(JOBS_OF_TEST, 3, message)])
    assert run.final() == "success"
    assert len(_reads(run, JOBS_OF_TEST)) == 4
    assert "read again (3 of 3)" in run.output


def test_a_transient_5xx_past_the_bound_fails_closed(tmp_path: Path) -> None:
    """Never a failed read as success: after three retries the run breaks, sets the overall status pending and ends
    red, as for any other read error."""
    run = run_release_gate(tmp_path, flaky=[(JOBS_OF_TEST, 4, "gh: HTTP 502")], expect="red")
    assert len(_reads(run, JOBS_OF_TEST)) == 4
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; it is judged again on the next event"


@pytest.mark.parametrize("message", ["gh: Server Error (HTTP 500)", "gh: Not Found (HTTP 404)", "gh: HTTP 5020"])
def test_another_error_is_not_read_again(tmp_path: Path, message: str) -> None:
    run = run_release_gate(tmp_path, flaky=[(JOBS_OF_TEST, 1, message)], expect="red")
    assert len(_reads(run, JOBS_OF_TEST)) == 1
    assert run.final() == "pending"


def test_a_post_is_never_sent_twice(tmp_path: Path) -> None:
    """A POST that GitHub answers with a 5xx may have taken effect (a dispatch would start a suite twice): it fails at
    once; the broken run's pending status is its own, second POST."""
    run = run_release_gate(tmp_path, flaky=[("/statuses/", 1, "gh: HTTP 502")], expect="red")
    posts = [call for call in run.calls if "-X" in call and any("/statuses/" in arg for arg in call)]
    assert len(posts) == 2
    assert run.final() == "pending"


# --- the records ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(RECORD_CONTEXTS))
def test_a_missing_record_is_pending_never_failure(tmp_path: Path, kind: str) -> None:
    comments = [entry for entry in passing_records() if kind not in entry["body"]]
    run = run_release_gate(tmp_path, comments=comments)
    assert run.final(RECORD_CONTEXTS[kind]) == "pending"
    assert run.description(RECORD_CONTEXTS[kind]) == "not recorded yet"
    assert run.link(RECORD_CONTEXTS[kind]) == "https://github.com/DFXswiss/agent/pull/7"
    assert run.final() == "pending"


@pytest.mark.parametrize("kind", sorted(RECORD_CONTEXTS))
def test_a_fail_record_fails_and_the_newest_entry_decides(tmp_path: Path, kind: str) -> None:
    failed = comment(record_body(kind, result="fail"), ident=200)
    run = run_release_gate(tmp_path, comments=[*passing_records(), failed])
    assert run.final(RECORD_CONTEXTS[kind]) == "failure"
    assert run.description(RECORD_CONTEXTS[kind]) == "failed: record (comment 200) says fail"
    passed_again = comment(record_body(kind), ident=300)
    assert (
        run_release_gate(tmp_path / "again", comments=[*passing_records(), failed, passed_again]).final() == "success"
    )
    shuffled = [passed_again, failed, *passing_records()][::-1]
    assert run_release_gate(tmp_path / "order", comments=shuffled).final() == "success"


def test_a_record_of_another_head_does_not_count(tmp_path: Path) -> None:
    comments = [comment(record_body("release-review", head=OLDER), ident=101), *passing_records()[1:]]
    assert run_release_gate(tmp_path, comments=comments).final(RECORD_CONTEXTS["release-review"]) == "pending"


@pytest.mark.parametrize(
    ("login", "user_type", "counts"),
    [
        ("releaser", "User", True),
        ("Maintainer", "User", True),
        ("admin", "User", True),
        ("reader", "User", False),
        ("triager", "User", False),
        ("stranger", "User", False),
        ("unlisted", "User", False),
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
        *passing_records()[1:],
    ]
    run = run_release_gate(tmp_path, comments=comments)
    assert run.final(RECORD_CONTEXTS["release-review"]) == ("success" if counts else "pending")


@pytest.mark.parametrize(
    ("value", "counts"),
    [
        (LISTED, True),
        ("releaser", True),
        ("releaser, admin", True),
        (" releaser ,admin ", True),
        ('["releaser"]', True),
        (None, False),
        ("", False),
        ("   ", False),
        ("[]", False),
        ("releaser,", False),
        (",releaser", False),
        ("releaser admin", False),
        ('["releaser", ""]', False),
        ('["releaser", 7]', False),
        ('["releaser", "dfx-agent[bot]"]', False),
        ("releaser,dfx-agent[bot]", False),
        ('{"recorders": ["releaser"]}', False),
        ('["releaser"', False),
        ('["releaser","releaser"]', True),
        ("-releaser", False),
        ("a" * 40, False),
    ],
)
def test_the_recorders_come_from_the_repository_variable(tmp_path: Path, value: str | None, counts: bool) -> None:
    run = run_release_gate(tmp_path, recorders=value)
    assert run.final() == ("success" if counts else "pending")
    if not counts:
        assert "A38_RELEASE_RECORDERS is" in run.output


def test_no_file_on_any_branch_is_read_for_the_recorders(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, recorders=None)
    assert not [call for call in run.calls if any("contents/" in arg or "recorders" in arg for arg in call)]
    # no file is read at all (the former read of the release suites' file went with the gate's start of the suites)
    assert committed_script().count("contents/") == 0
    assert step_env()["RECORDERS"] == "${{ vars.A38_RELEASE_RECORDERS }}"


TAINTS: dict[str, dict[str, Any]] = {"edited": {"updated": EDITED_AT}, "app": {"app": {"id": 1, "slug": "some-app"}}}
TAINT_REASONS = {"edited": "edited record", "app": "record posted through an App"}


@pytest.mark.parametrize("taint", sorted(TAINTS))
@pytest.mark.parametrize(
    "body",
    [
        "Release record withdrawn.",
        record_body("release-review", result="fail"),
        "Looks good.",
        record_body("release-review", head=OLDER, result="fail"),
    ],
)
def test_a_tainted_comment_of_a_recorder_is_a_blocked_entry_for_both_kinds(
    tmp_path: Path, taint: str, body: str
) -> None:
    tainted = comment(body, ident=200, **TAINTS[taint])
    run = run_release_gate(tmp_path, comments=[*passing_records(), tainted])
    for context in RECORD_CONTEXTS.values():
        assert run.final(context) == "failure"
        assert run.description(context) == f"{TAINT_REASONS[taint]} - post a new record comment (comment 200)"
    assert run.final() == "failure"


@pytest.mark.parametrize("taint", sorted(TAINTS))
def test_the_recorder_s_newer_clean_record_lifts_their_block(tmp_path: Path, taint: str) -> None:
    tainted = comment("Looks good.", ident=200, **TAINTS[taint])
    renewed = comment(record_body("release-review"), ident=300)
    run = run_release_gate(tmp_path, comments=[*passing_records(), tainted, renewed])
    assert run.final(RECORD_CONTEXTS["release-review"]) == "success"
    assert run.final(RECORD_CONTEXTS["cloudflare-security-review"]) == "failure"
    both = [*passing_records(), tainted, renewed, comment(record_body("cloudflare-security-review"), ident=301)]
    assert run_release_gate(tmp_path / "both", comments=both).final() == "success"
    others = [
        comment(record_body("cloudflare-security-review"), ident=302, login="unlisted"),
        comment(record_body("cloudflare-security-review"), ident=303, login="reader"),
    ]
    stays = [*passing_records(), tainted, renewed, *others]
    assert run_release_gate(tmp_path / "stays", comments=stays).final() == "failure"


@pytest.mark.parametrize(
    "body",
    [
        record_body("release-review").replace(" -->", "-->"),
        record_body("release-review", head=HEAD[:12]),
        record_body("release-review", result="passed"),
        record_body("release-review") + record_body("release-review"),
        MARKER + "{} -->",
        record_body("release-review") + "\n<!--A38-RELEASE-RECORD:v1 {} -->",
        record_body("release-review") + "\na38-release-record",
    ],
)
def test_a_malformed_record_of_a_recorder_is_a_blocked_entry(tmp_path: Path, body: str) -> None:
    run = run_release_gate(tmp_path, comments=[*passing_records(), comment(body, ident=200)])
    for context in RECORD_CONTEXTS.values():
        assert run.description(context) == "malformed record - post a new record comment (comment 200)"


def test_comments_of_unlisted_posters_block_nothing(tmp_path: Path) -> None:
    stranger = comment(record_body("release-review", result="fail"), ident=200, login="unlisted", updated=EDITED_AT)
    bot = comment("Looks good.", ident=201, login="renovate[bot]", user_type="Bot", app={"id": 2})
    other_head = comment(record_body("release-review", head=OLDER, result="fail"), ident=202)
    assert run_release_gate(tmp_path, comments=[*passing_records(), stranger, bot, other_head]).final() == "success"


def _fail_then_pass(second: str) -> list[dict[str, Any]]:
    return [
        comment(record_body("release-review", result="fail"), ident=150, login="releaser"),
        comment(record_body("cloudflare-security-review"), ident=102),
        comment(record_body("release-review"), ident=300, login=second),
    ]


def test_a_recorder_corrects_their_own_fail(tmp_path: Path) -> None:
    assert run_release_gate(tmp_path, comments=_fail_then_pass("releaser")).final() == "success"


def test_another_recorder_s_pass_never_overrides_a_fail(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, comments=_fail_then_pass("admin"))
    assert run.description(RECORD_CONTEXTS["release-review"]) == "failed: record (comment 150) says fail"


def test_a_recorder_s_edited_fail_blocks_and_another_pass_does_not_pass(tmp_path: Path) -> None:
    comments = [
        comment(record_body("cloudflare-security-review"), ident=102),
        comment(record_body("release-review", result="fail"), ident=150, updated=EDITED_AT),
        comment(record_body("release-review"), ident=300, login="admin"),
    ]
    assert run_release_gate(tmp_path, comments=comments).final() == "failure"


def test_only_an_exact_http_404_means_no_collaborator(tmp_path: Path) -> None:
    permissions = {**PERMISSIONS, "flaky": "HTTP 500 with 404"}
    comments = [comment(record_body("release-review"), ident=101, login="flaky"), *passing_records()[1:]]
    run = run_release_gate(
        tmp_path, comments=comments, permissions=permissions, recorders="flaky,releaser", expect="red"
    )
    assert run.final() == "pending"


MALFORMED_RECORDS = {
    "duplicate-key": MARKER + '{"kind":"release-review","head":"' + HEAD + '","result":"fail","result":"pass"} -->',
    "extra-key": record_body("release-review", note="x"),
    "missing-key": MARKER + '{"kind":"release-review","head":"' + HEAD + '"} -->',
    "upper-case-head": record_body("release-review", head=HEAD.upper()),
    "unknown-kind": record_body("security-review"),
    "boolean-result": MARKER + '{"kind":"release-review","head":"' + HEAD + '","result":true} -->',
    "split-over-lines": record_body("release-review").replace(',"result"', ',\n"result"'),
    "nan": MARKER + '{"kind":"release-review","head":"' + HEAD + '","result":NaN} -->',
}


@pytest.mark.parametrize("label", sorted(MALFORMED_RECORDS))
def test_a_malformed_record_does_not_count(tmp_path: Path, label: str) -> None:
    run = run_release_gate(tmp_path, comments=[comment(MALFORMED_RECORDS[label], ident=101), *passing_records()[1:]])
    assert run.final(RECORD_CONTEXTS["release-review"]) != "success"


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


def test_the_gate_covers_every_heavy_suite_and_names_it_as_its_workflow() -> None:
    """Every heavy suite (by hand or called; platform-guest-linux is part of platform-runner, and platform-hub-volume is
    called by `heavy-results.yml` alone) is one the gate judges and one the release suites call, as the job named by the
    suite's workflow name."""
    manual = {
        name for name, data in workflows().items() if set(triggers(data)) == {"workflow_dispatch", "workflow_call"}
    } - {"platform-guest-linux.yml", "platform-hub-volume.yml"}
    heavy = script_constant("HEAVY")
    assert set(heavy) == manual
    suites = workflows()[SUITES]
    for workflow, name in heavy.items():
        assert workflows()[workflow]["name"] == name
        [job] = [job for job in suites["jobs"].values() if job.get("uses") == f"./.github/workflows/{workflow}"]
        assert job["name"] == name
        assert f"report {name}" in {job.get("name") for job in suites["jobs"].values()}
    assert suites["name"] == "release suites"
    assert script_constant("SUITES") == SUITES


def test_the_gate_covers_every_light_workflow() -> None:
    light = {
        name
        for name, data in workflows().items()
        if set((triggers(data).get("push") or {}).get("branches") or []) == {"develop", "staging", "main"}
    }
    assert set(script_constant("LIGHT")) == light


ARTIFACT_OWNERS = {"platform-guest-linux.yml": "platform-runner.yml"}
"""A workflow a heavy suite calls uploads into that suite's artifacts."""


def _artifact_steps(data: dict[Any, Any], action: str) -> list[dict[str, Any]]:
    return [
        step.get("with") or {}
        for job in data["jobs"].values()
        for step in job.get("steps") or []
        if str(step.get("uses") or "").startswith(f"actions/{action}@")
    ]


def _template(value: str) -> str:
    """An artifact name with its `${{ ... }}` parts as one shard number would fill them."""
    out, rest = "", value
    while "${{" in rest:
        before, _, after = rest.partition("${{")
        out, rest = out + before + "1", after.partition("}}")[2]
    return out + rest


def artifact_collisions(all_workflows: dict[str, dict[Any, Any]]) -> list[str]:
    """Every download of a heavy suite that would also take an artifact another heavy suite uploads: in a run of the
    release suites all called suites share the run's artifacts (Review 1 of #1498, finding 1)."""
    import fnmatch  # noqa: PLC0415

    uploads: dict[str, set[str]] = {}
    for name in (*HEAVY, *ARTIFACT_OWNERS):
        owner = ARTIFACT_OWNERS.get(name, name)
        names = {
            _template(str(entry.get("name") or "artifact"))
            for entry in _artifact_steps(all_workflows[name], "upload-artifact")
        }
        uploads.setdefault(owner, set()).update(names)
    found: list[str] = []
    for name in HEAVY:
        for entry in _artifact_steps(all_workflows[name], "download-artifact"):
            wanted = str(entry.get("pattern") or entry.get("name") or "*")
            for other, names in uploads.items():
                if other != name:
                    found += [
                        f"{name}: {wanted} takes {artifact} of {other}"
                        for artifact in sorted(names)
                        if fnmatch.fnmatchcase(artifact, wanted)
                    ]
    return found


def test_no_heavy_suite_downloads_another_suite_s_artifacts() -> None:
    assert artifact_collisions(workflows()) == []


def test_a_download_of_every_coverage_artifact_is_a_collision() -> None:
    """The pattern platform-runner's `combine` had before: it takes test.yml's `coverage-legacy-<n>` in a run of the
    release suites, whose `.coverage.shard<n>` overwrite the platform shards' files."""
    all_workflows = workflows()
    for step in all_workflows["platform-runner.yml"]["jobs"]["combine"]["steps"]:
        if str(step.get("uses") or "").startswith("actions/download-artifact@"):
            step["with"]["pattern"] = "coverage-*"
    found = artifact_collisions(all_workflows)
    assert "platform-runner.yml: coverage-* takes coverage-legacy-1 of test.yml" in found


def test_the_gate_starts_no_workflow_and_checks_out_nothing() -> None:
    data = workflows()["platform-release-gate.yml"]
    [job] = data["jobs"].values()
    assert [set(step) for step in job["steps"]] == [{"name", "shell", "env", "run"}]
    assert "uses" not in job
    script = committed_script()
    for forbidden in ("workflow run", "rerun", "checkout", "${{", "/cancel"):
        assert forbidden not in script, forbidden
    # no Actions write: the gate starts no suite (default CI budget, ADR-1065 sections 8 and 9 as amended 2026-12-19)
    assert data["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    assert "/dispatches" not in script
    assert script_constant("BRANCH") == "staging"
    assert step_env()["RUN_ID"] == "${{ github.run_id }}"
    assert "START_HINT" not in step_env()
    assert "EVENT_PR" not in step_env()


STATUS_JOBS = (
    set(dispatch_status.LIGHT_CONTEXTS)
    | {("heavy-results.yml", Path(name).stem) for name in HEAVY}
    | {(name, job) for name, jobs in dispatch_status.HEAVY_STEPS.items() for job in jobs}
    | set(dispatch_status.CALLERS)
    | {("platform-release-suites.yml", Path(target).stem) for target in dispatch_status.HEAVY_STEPS}
    - {("platform-release-suites.yml", "platform-guest-linux")}
)
"""The jobs that may write commit statuses besides the release gate: the commit statuses of dispatched runs (ADR-2111),
each job with exactly `contents: read` and `statuses: write`, its steps pinned by tests/platform/dispatch_status.py; the
gate `ci-after-review-1.yml` holds the right at the workflow level for its `pending` before each dispatch; the release
source check (`dispatch_status.RELEASE_SOURCE`) holds it with `pull-requests: read` for the status of a dispatched
run."""


def test_no_other_workflow_of_this_repository_asks_for_statuses() -> None:
    for name, data in workflows().items():
        assert "permissions" in data, name
        assert data["permissions"] != "write-all", name
        if name not in ("platform-release-gate.yml", "ci-after-review-1.yml"):
            assert data["permissions"].get("statuses") != "write", name
        for job_name, job in data["jobs"].items():
            scope = job.get("permissions")
            assert scope != "write-all", (name, job_name)
            if isinstance(scope, dict) and scope.get("statuses") == "write":
                if (name, job_name) == dispatch_status.RELEASE_SOURCE:
                    # the release source check also reads the pull request's facts (its last step posts the status)
                    assert scope == dispatch_status.RELEASE_SOURCE_PERMISSIONS, (name, job_name)
                    continue
                assert (name, job_name) in STATUS_JOBS, (name, job_name)
                # a light job also reads its own run for the description of its status (ADR-2111, amendment)
                light = (name, job_name) in dispatch_status.LIGHT_CONTEXTS
                wanted = dispatch_status.LIGHT_PERMISSIONS if light else dispatch_status.PERMISSIONS
                assert scope == wanted, (name, job_name)


def job_name_breaches(all_workflows: dict[str, dict[Any, Any]]) -> list[str]:
    """Every job, the gate's own included, whose check run carries the name of a release gate status: a required status
    is satisfied by a check run of the same name, and a skipped job's check run counts as passed (the gate's job is
    skipped on every pull request into main that is no release pull request)."""
    return [
        f"{name}/{job_id}"
        for name, data in all_workflows.items()
        for job_id, job in data["jobs"].items()
        if str(job.get("name") or job_id) in ALL_CONTEXTS
    ]


def test_no_job_carries_the_name_of_a_release_gate_status() -> None:
    assert job_name_breaches(workflows()) == []


@pytest.mark.parametrize("renamed", sorted(ALL_CONTEXTS))
def test_the_gate_s_job_named_like_a_status_is_caught(renamed: str) -> None:
    """The mutation of the job name: the gate's job renamed back to `release gate` (or any status context) is a
    breach."""
    all_workflows = workflows()
    all_workflows["platform-release-gate.yml"]["jobs"]["gate"]["name"] = renamed
    assert job_name_breaches(all_workflows) == ["platform-release-gate.yml/gate"]


def test_a_job_without_a_name_named_by_its_id_is_checked_too() -> None:
    all_workflows = workflows()
    all_workflows["platform-release-gate.yml"]["jobs"] = {"release gate": {}}
    assert job_name_breaches(all_workflows) == ["platform-release-gate.yml/release gate"]


def test_the_gate_runs_on_every_event_that_can_change_an_item() -> None:
    data = workflows()["platform-release-gate.yml"]
    on = triggers(data)
    assert on["pull_request"] == {
        "branches": ["main"],
        "types": ["opened", "reopened", "synchronize", "edited", "ready_for_review"],
    }
    assert on["issue_comment"] == {"types": ["created", "edited", "deleted"]}
    names = [workflows()[name]["name"] for name in (*LIGHT, *HEAVY, SUITES)]
    assert on["workflow_run"] == {"workflows": names, "types": ["requested", "in_progress", "completed"]}
    assert on["workflow_dispatch"] is None
    # the fallback for a delayed or dropped event: the schedule judges the head again within about 15 minutes, off
    # the full hour, when GitHub delays schedules most (ADR-1065 sections 8 and 11)
    assert on["schedule"] == [{"cron": "7,22,37,52 * * * *"}]
    condition = normal(data["jobs"]["gate"]["if"])
    assert condition.startswith("github.event_name == 'schedule' || ")
    assert "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main')" in condition


def test_the_release_source_check_blocks_what_the_gate_skips() -> None:
    data = workflows()["platform-release-source.yml"]
    trigger = triggers(data)["pull_request"]
    assert "main" in trigger["branches"]
    assert "paths" not in trigger
    [job] = data["jobs"].values()
    assert "if" not in job
    first = job["steps"][0]["run"]
    for part in ("main) want=staging ;;", '"$HEAD_REPO" != "$REPO"', '"$HEAD_REF" != "$want"', "exit 1"):
        assert part in first, part


# --- mutation proof: each change of one rule of the script makes a scenario fail ------------------------------------

MUTATIONS = (
    ("jobs-page-100", "\nJOBS_PAGE = 30\n", "\nJOBS_PAGE = 100\n"),
    ("no-retry", 'if "-X" in args or attempt == RETRIES or', "if True or"),
    ("more-retries", "\nRETRIES = 3\n", "\nRETRIES = 4\n"),
    ("retry-any-error", 'TRANSIENT = re.compile(r"\\bHTTP 50[234]\\b")', 'TRANSIENT = re.compile(r"HTTP")'),
    ("post-retried", 'if "-X" in args or attempt == RETRIES', "if attempt == RETRIES"),
    (
        "jq-listing",
        'pages = json.loads(gh("api", "--paginate", "--slurp", path))',
        'pages = [json.loads(line) for line in gh("api", "--paginate", path, "--jq", "[.]").splitlines()]',
    ),
    ("drop-e2e", '    "platform-web-e2e.yml": "platform-web-e2e",\n', ""),
    ("drop-light", '"platform-pr-check.yml": "platform-pr-check"}', "}"),
    ("drop-cloudflare", ', "cloudflare-security-review": "Cloudflare security review"}', "}"),
    ("not-started-fails", '"pending", NOT_STARTED', '"failure", NOT_STARTED'),
    ("not-started-passes", '"pending", NOT_STARTED', '"success", NOT_STARTED'),
    ("running-fails", '"pending", f"running (attempt', '"failure", f"running (attempt'),
    ("running-passes", '"pending", f"running (attempt', '"success", f"running (attempt'),
    (
        "failed-is-pending",
        '"failure", f"failed: {run.get(\'conclusion\')}',
        '"pending", f"failed: {run.get(\'conclusion\')}',
    ),
    ("missing-record-fails", '"pending", "not recorded yet"', '"failure", "not recorded yet"'),
    ("overall-ignores-failure", "if failed:", "if False:"),
    ("overall-success-early", "if waiting:", "if False:"),
    (
        "no-superseded-check-at-start",
        "        check_superseded(repo)\n        wait_for_older(repo)",
        "        wait_for_older(repo)",
    ),
    ("no-superseded-check-before-post", "if ordered:\n        check_superseded(repo)", "if False:\n        pass"),
    (
        "no-order-wait",
        "    wait_for_older(repo)\n        pulls = release_pulls(repo)",
        "    pulls = release_pulls(repo)",
    ),
    (
        "broken-run-no-pending",
        "for pull in pulls:\n            wanted = item(",
        "for pull in []:\n            wanted = item(",
    ),
    (
        "passed-over-runs-read",
        'and run.get("conclusion") not in PASSED_OVER',
        "",
    ),
    (
        "skipped-newer-supersedes",
        'if job.get("status") != "completed" or job.get("conclusion") in ("success", "failure"):',
        "if True:",
    ),
    (
        "superseded-red",
        'this run posted nothing more.")\n        return',
        'this run posted nothing more.")\n        raise',
    ),
    ("post-always", "if have is not None and", "if False and"),
    ("link-not-compared", 'else have[2] == wanted["url"]', "else True"),
    ("own-run-link-compared", "if own else", "if False else"),
    (
        "detail-not-compared",
        'have[2].partition("#")[2] == wanted["url"].partition("#")[2] if own',
        "True if own",
    ),
    (
        "items-posted-again",
        'if entry["context"] and entry["context"] in current:',
        'if entry["context"]:',
    ),
    ("former-status-left-stale", 'if entry["context"] and entry["context"] in current:', "if False:"),
    ("failed-jobs-not-listed", 'job.get("html_url") or url, failed=not_passed(mine))', 'job.get("html_url") or url)'),
    ("no-truncation", '"description": description[:LIMIT]', '"description": description'),
    ("error-no-pending", "post(repo, head, wanted, {}, ordered=False)", "pass"),
    ("oldest-run", 'run = max(runs, key=lambda entry: entry["id"])', 'run = min(runs, key=lambda entry: entry["id"])'),
    ("no-head-filter", 'run.get("head_sha") == head and ', ""),
    ("any-event", 'and run.get("event") in EVENTS', ""),
    ("any-repo", 'and (run.get("head_repository") or {}).get("full_name") == repo', ""),
    ("comparison-counts", 'and not (workflow == COMPARED and run.get("display_title") == COMPARISON)', ""),
    ("comparison-title-anywhere", "workflow == COMPARED and run.get", "run.get"),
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
        "other-pass-overrides",
        'latest.setdefault(found[0], {})[login.lower()] = (comment["id"], found[2], None)',
        'latest.setdefault(found[0], {})["anyone"] = (comment["id"], found[2], None)',
    ),
    (
        "first-record",
        'latest.setdefault(found[0], {})[login.lower()] = (comment["id"], found[2], None)',
        'latest.setdefault(found[0], {}).setdefault(login.lower(), (comment["id"], found[2], None))',
    ),
    (
        "malformed-ignored",
        'and listed and found is None and TOKEN.search(str(comment.get("body") or "")):',
        "and False:",
    ),
    ("stray-markers-allowed", "len(TOKEN.findall(body)) != 1 or ", ""),
    ("no-recorder-check", "if not listed:", "if False:"),
    (
        "default-recorder",
        'raw = os.environ.get("RECORDERS", "").strip()',
        'raw = os.environ.get("RECORDERS", "releaser")',
    ),
    ("loose-logins", "isinstance(name, str) and LOGIN.fullmatch(name)", "isinstance(name, str)"),
    (
        "loose-404",
        'if not NOT_FOUND.search(error.stderr or ""):',
        "if \"404\" not in f\"{error.stdout or ''}{error.stderr or ''}\":",
    ),
    ("any-head", "if found is None or found[1] != head:", "if found is None:"),
    ("loose-keys", 'set(data) != {"kind", "head", "result"}', 'not {"kind", "head", "result"} <= set(data)'),
    ("dispatch-any-ref", 'if event == "workflow_dispatch" and', "if False and"),
    ("any-base", 'and (pull.get("base") or {}).get("ref") == "main"', ""),
    ("any-head-branch", 'if pull["head"].get("ref") != "staging" or', "if False and"),
    (
        "release-suites-not-counted",
        'return counted_runs(repo, workflow, head) + [{**run, "called": True} for run in release]',
        "return counted_runs(repo, workflow, head)",
    ),
    ("release-suites-any-branch", ' if run.get("head_branch") == BRANCH]', "]"),
    ("called-ends-at-once", 'if run.get("status") != "completed" and not reported:', "if False:"),
    (
        "called-waits-for-the-run",
        'if run.get("status") != "completed" and not reported:',
        'if run.get("status") != "completed":',
    ),
    ("called-no-job-check", "for job in mine:", "for job in []:"),
    ("called-no-jobs-allowed", "if not mine:", "if False:"),
    (
        "called-links-the-run",
        'return item(name, context, "failure", text, job.get("html_url") or url, failed=',
        'return item(name, context, "failure", text, url, failed=',
    ),
)


def _mutated(old: str, new: str) -> str:
    script = committed_script()
    assert old in script, old
    return script.replace(old, new, 1)


SCENARIOS: dict[str, Any] = {}


def scenario(func: Any) -> Any:
    SCENARIOS[func.__name__] = func
    return func


def _gate(tmp_path: Path, script: str, **kwargs: Any) -> Run:
    return run_release_gate(tmp_path, script=script, **kwargs)


def _with_review(tmp_path: Path, script: str, entry: dict[str, Any], **kwargs: Any) -> str:
    return _gate(tmp_path, script, comments=[entry, *passing_records()[1:]], **kwargs).final(
        RECORD_CONTEXTS["release-review"]
    )


@scenario
def e2e_failed(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-web-e2e.yml"][0]["conclusion"] = "failure"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def pr_check_failed(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-pr-check.yml"][0]["conclusion"] = "failure"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def cloudflare_missing(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, comments=passing_records()[:1]).final() == "pending"


@scenario
def not_started_is_pending(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"] = []
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.final(SUITE_CONTEXTS["test.yml"]) == "pending" and run.final() == "pending"


@scenario
def running_is_pending(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"][0].update({"status": "in_progress", "conclusion": None})
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.final(SUITE_CONTEXTS["test.yml"]) == "pending" and run.final() == "pending"


@scenario
def cancelled_newest_is_failure(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"][0]["conclusion"] = "cancelled"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final(SUITE_CONTEXTS["test.yml"]) == "failure"


@scenario
def missing_record_is_pending(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, comments=passing_records()[1:]).final(RECORD_CONTEXTS["release-review"]) == "pending"


@scenario
def failure_beats_pending(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"] = []
    runs["platform-web.yml"][0]["conclusion"] = "failure"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def superseded_at_start_judges_nothing(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, gate_runs=[gate_run(5000)], jobs=_with_gate_jobs(gate_jobs(5000, "in_progress")))
    return run.statuses == [] and not [call for call in run.calls if any("pulls?state=open" in arg for arg in call)]


@scenario
def superseded_before_post(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(5000, "in_progress"))
    return _gate(tmp_path, script, gate_runs=[gate_run(5000, after=3)], jobs=jobs).statuses == []


@scenario
def superseded_ends_green(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(5000, "in_progress"))
    run = _gate(tmp_path, script, event="pull_request", gate_runs=[gate_run(5000)], jobs=jobs)
    return "superseded; run 5000 judges" in run.output


@scenario
def skipped_newer_supersedes_nothing(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(5000, "completed", "skipped"))
    return _gate(tmp_path, script, gate_runs=[gate_run(5000)], jobs=jobs).final() == "success"


@scenario
def older_judging_run_is_waited_for(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(4000, "in_progress"))
    return "still judge" in _gate(tmp_path, script, gate_runs=[gate_run(4000)], jobs=jobs, expect="red").output


@scenario
def broken_order_wait_sets_pending(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(4000, "in_progress"))
    return _gate(tmp_path, script, gate_runs=[gate_run(4000)], jobs=jobs, expect="red").final() == "pending"


@scenario
def passed_over_runs_are_not_read(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, gate_runs=[gate_run(5000, status="completed", conclusion="skipped")])
    return not [call for call in run.calls if any("/actions/runs/5000" in arg for arg in call)]


@scenario
def required_pending_is_green_without_cancel(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"][0].update({"status": "in_progress", "conclusion": None})
    run = _gate(tmp_path, script, runs=runs, jobs=jobs, event="pull_request")
    return run.cancels == [] and run.final() == "pending"


@scenario
def running_link_follows_the_newer_run(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"][0].update({"status": "in_progress", "conclusion": None})
    stale = _stale(SUITE_CONTEXTS["test.yml"])
    first = run_release_gate(tmp_path / "first", runs=runs, jobs=jobs, existing=stale)
    runs["test.yml"].append(run_of(2000, None, "workflow_dispatch", status="in_progress"))
    second = _gate(tmp_path, script, runs=runs, jobs=jobs, existing=[*stale, *_existing(first)])
    return second.status_link(SUITE_CONTEXTS["test.yml"]) == "https://github.com/DFXswiss/agent/actions/runs/2000"


@scenario
def changed_detail_moves_the_overall_link(tmp_path: Path, script: str) -> bool:
    jobs = suites_jobs()
    mine = suite_jobs(jobs, "test.yml")
    for job in mine:
        job.update({"status": "queued", "conclusion": None})
    mine[0].update({"status": "in_progress"})
    report_job(jobs, "test.yml").update({"status": "queued", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    first = run_release_gate(tmp_path / "first", runs=runs, jobs=all_jobs)
    mine[0].update({"status": "completed", "conclusion": "success"})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    later = _gate(tmp_path, script, runs=runs, jobs=all_jobs, existing=_existing(first))
    return [status["context"] for status in later.statuses] == [CONTEXT]


@scenario
def one_status_on_a_fresh_head(tmp_path: Path, script: str) -> bool:
    return [status["context"] for status in _gate(tmp_path, script).statuses] == [CONTEXT]


@scenario
def former_status_is_kept_up_to_date(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, existing=_stale(RECORD_CONTEXTS["release-review"]))
    return run.status_final(RECORD_CONTEXTS["release-review"]) == "success"


@scenario
def failed_jobs_are_listed(tmp_path: Path, script: str) -> bool:
    return f"[log]({SUITES_URL}/job/5)" in _failed_called(tmp_path, script).summary


@scenario
def another_evaluation_posts_nothing_unchanged(tmp_path: Path, script: str) -> bool:
    first = run_release_gate(tmp_path / "first")
    return _gate(tmp_path, script, existing=_existing(first), run_url=RUN_URL + "0").statuses == []


@scenario
def unchanged_is_not_posted(tmp_path: Path, script: str) -> bool:
    first = run_release_gate(tmp_path / "first")
    existing = [{"sha": HEAD, **{k: v for k, v in status.items() if k != "path"}} for status in first.statuses]
    return _gate(tmp_path, script, existing=existing).statuses == []


@scenario
def long_description_is_cut(tmp_path: Path, script: str) -> bool:
    tainted = comment("Looks good.", ident=10**150, updated=EDITED_AT)
    run = _gate(tmp_path, script, comments=[*passing_records(), tainted])
    return all(len(status["description"]) <= 140 for status in run.statuses)


@scenario
def read_error_sets_pending(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, fail=["/issues/7/comments"], expect="red").final() == "pending"


@scenario
def newest_run_failed(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(run_of(2000, "failure", "workflow_dispatch"))
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def run_of_older_head_unfiltered(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["test.yml"][0]["head_sha"] = OLDER
    return _gate(tmp_path, script, runs=runs, jobs=jobs, unfiltered=True).final() == "pending"


def _newer_green(tmp_path: Path, script: str, event: str, repo: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-runner.yml"][0]["conclusion"] = "failure"
    runs["platform-runner.yml"].append(run_of(3000, "success", event, repo=repo))
    jobs["3000"] = [{"name": "fake", "conclusion": "success"}]
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def green_pull_request_run(tmp_path: Path, script: str) -> bool:
    return _newer_green(tmp_path, script, "pull_request", REPO)


@scenario
def green_fork_run(tmp_path: Path, script: str) -> bool:
    return _newer_green(tmp_path, script, "workflow_dispatch", "someone/agent")


@scenario
def newer_storage_comparison(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-runner.yml"].append(
        {**run_of(2000, "failure", "workflow_dispatch"), "display_title": COMPARISON},
    )
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "success"


@scenario
def failed_push_run_titled_as_a_comparison(tmp_path: Path, script: str) -> bool:
    """The title of a push run is its commit's: in every workflow but platform-runner it hides no run."""
    held = []
    for number, (name, row) in enumerate({**LIGHT, **HEAVY}.items()):
        if name == "platform-runner.yml":
            continue
        runs, jobs = green_runs()
        runs[name].append({**run_of(2000, "failure", "push"), "display_title": COMPARISON})
        run = _gate(tmp_path / str(number), script, runs=runs, jobs=jobs)
        held.append(run.final() == "failure" and run.rows()[row]["state"] == "failure")
    return all(held)


@scenario
def final_job_skipped(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-static.yml"][0]["id"])][-1]["conclusion"] = "skipped"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def run_without_jobs(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-web.yml"][0]["id"])] = []
    # the exact text: platform-web names required jobs (ADR-1998), whose absence alone would also fail the run
    context = SUITE_CONTEXTS["platform-web.yml"]
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.description(context) == "failed: no job; start a new run by hand"


@scenario
def reader_record(tmp_path: Path, script: str) -> bool:
    return (
        _with_review(tmp_path, script, comment(record_body("release-review"), ident=101, login="reader")) == "pending"
    )


@scenario
def listed_bot_record(tmp_path: Path, script: str) -> bool:
    entry = comment(record_body("release-review"), ident=101, user_type="Bot")
    return _with_review(tmp_path, script, entry) == "pending"


@scenario
def edited_record(tmp_path: Path, script: str) -> bool:
    entry = comment(record_body("release-review"), ident=101, updated=EDITED_AT)
    return _with_review(tmp_path, script, entry) == "failure"


@scenario
def app_posted_record(tmp_path: Path, script: str) -> bool:
    entry = comment(record_body("release-review"), ident=101, app={"id": 1})
    return _with_review(tmp_path, script, entry) == "failure"


@scenario
def marker_edited_out(tmp_path: Path, script: str) -> bool:
    edited = comment("Release record withdrawn.", ident=200, updated=EDITED_AT)
    return _gate(tmp_path, script, comments=[*passing_records(), edited]).final() == "failure"


@scenario
def own_fail_edited_after_other_pass(tmp_path: Path, script: str) -> bool:
    comments = [
        comment(record_body("cloudflare-security-review"), ident=102),
        comment(record_body("release-review", result="fail"), ident=150, updated=EDITED_AT),
        comment(record_body("release-review"), ident=300, login="admin"),
    ]
    return _gate(tmp_path, script, comments=comments).final() == "failure"


@scenario
def edited_newer_fail(tmp_path: Path, script: str) -> bool:
    edited = comment(record_body("release-review", result="fail"), ident=200, updated=EDITED_AT)
    return _gate(tmp_path, script, comments=[*passing_records(), edited]).final() == "failure"


@scenario
def fail_then_other_pass(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, comments=_fail_then_pass("admin")).final() == "failure"


@scenario
def later_fail_record(tmp_path: Path, script: str) -> bool:
    comments = [*passing_records(), comment(record_body("release-review", result="fail"), ident=200)]
    return _gate(tmp_path, script, comments=comments).final() == "failure"


@scenario
def malformed_recorder_comment(tmp_path: Path, script: str) -> bool:
    broken = comment(record_body("release-review", result="fail").replace(" -->", "-->"), ident=200)
    return _gate(tmp_path, script, comments=[*passing_records(), broken]).final() == "failure"


@scenario
def stray_marker_next_to_a_valid_pass(tmp_path: Path, script: str) -> bool:
    body = record_body("release-review") + "\n<!--A38-RELEASE-RECORD:v1 {} -->"
    return _with_review(tmp_path, script, comment(body, ident=101)) == "failure"


@scenario
def unlisted_admin_record(tmp_path: Path, script: str) -> bool:
    entry = comment(record_body("release-review"), ident=101, login="unlisted")
    return _with_review(tmp_path, script, entry) == "pending"


@scenario
def recorders_unset(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, recorders=None).final() == "pending"


@scenario
def bot_login_in_recorders(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, recorders='["releaser", "dfx-agent[bot]"]').final() == "pending"


@scenario
def server_error_with_404(tmp_path: Path, script: str) -> bool:
    permissions = {**PERMISSIONS, "flaky": "HTTP 500 with 404"}
    comments = [comment(record_body("release-review"), ident=101, login="flaky"), *passing_records()[1:]]
    run = _gate(tmp_path, script, comments=comments, permissions=permissions, recorders="flaky,releaser", expect="red")
    return run.final() == "pending"


@scenario
def record_of_older_head(tmp_path: Path, script: str) -> bool:
    entry = comment(record_body("release-review", head=OLDER), ident=101)
    return _with_review(tmp_path, script, entry) == "pending"


@scenario
def extra_key_record(tmp_path: Path, script: str) -> bool:
    entry = comment(record_body("release-review", note="x"), ident=101)
    return _with_review(tmp_path, script, entry) != "success"


@scenario
def dispatch_from_a_feature_branch(tmp_path: Path, script: str) -> bool:
    try:
        run = _gate(tmp_path, script, event="workflow_dispatch", ref="refs/heads/feature", expect="red")
    except AssertionError:
        return False
    return run.statuses == []


@scenario
def base_develop_unfiltered(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(base={"ref": "develop"})]
    return _gate(tmp_path, script, pulls=pulls, unfiltered_pulls=True).statuses == []


@scenario
def head_from_fork(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(head={"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}})]
    return _gate(tmp_path, script, pulls=pulls, unfiltered_pulls=True).final() == "failure"


@scenario
def release_suites_pass(tmp_path: Path, script: str) -> bool:
    runs, jobs = with_suites()
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "success"


@scenario
def release_suites_of_a_case_variant_do_not_count(tmp_path: Path, script: str) -> bool:
    runs, jobs = with_suites(suites_run(branch="Staging"))
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final(SUITE_CONTEXTS["test.yml"]) == "pending"


def _running_called(tmp_path: Path, script: str, report: str) -> Run:
    jobs = suites_jobs()
    report_job(jobs, "test.yml").update({"status": report, "conclusion": None})
    if report == "queued":
        suite_jobs(jobs, "test.yml")[0].update({"status": "in_progress", "conclusion": None})
    runs, all_jobs = with_suites(suites_run(None, status="in_progress"), jobs)
    return _gate(tmp_path, script, runs=runs, jobs=all_jobs)


@scenario
def running_called_suite_is_pending(tmp_path: Path, script: str) -> bool:
    return _running_called(tmp_path, script, "queued").final(SUITE_CONTEXTS["test.yml"]) == "pending"


@scenario
def ended_called_suite_passes_while_the_run_runs(tmp_path: Path, script: str) -> bool:
    return _running_called(tmp_path, script, "in_progress").final(SUITE_CONTEXTS["test.yml"]) == "success"


def _failed_called(tmp_path: Path, script: str) -> Run:
    jobs = suites_jobs()
    suite_jobs(jobs, "test.yml")[-1]["conclusion"] = "cancelled"
    runs, all_jobs = with_suites(suites_run("cancelled"), jobs)
    return _gate(tmp_path, script, runs=runs, jobs=all_jobs)


@scenario
def called_job_not_passed_fails(tmp_path: Path, script: str) -> bool:
    return _failed_called(tmp_path, script).final(SUITE_CONTEXTS["test.yml"]) == "failure"


@scenario
def called_job_not_passed_links_its_log(tmp_path: Path, script: str) -> bool:
    return _failed_called(tmp_path, script).link(SUITE_CONTEXTS["test.yml"]) == f"{SUITES_URL}/job/5"


@scenario
def called_suite_without_jobs_fails(tmp_path: Path, script: str) -> bool:
    jobs = [job for job in suites_jobs() if not job["name"].startswith("platform-web / ")]
    runs, all_jobs = with_suites(suites_run("cancelled"), jobs)
    run = _gate(tmp_path, script, runs=runs, jobs=all_jobs)
    # the exact text: platform-web names required jobs (ADR-1998), whose absence alone would also fail the suite
    return run.description(SUITE_CONTEXTS["platform-web.yml"]) == "failed: cancelled; start a new run by hand"


@scenario
def jobs_read_30_per_page(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script)
    return run.final() == "success" and all(arg.endswith("&per_page=30") for arg in _job_reads(run))


@scenario
def transient_jobs_read_is_retried(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, flaky=[(JOBS_OF_TEST, 3, "gh: HTTP 502")])
    return run.final() == "success" and len(_reads(run, JOBS_OF_TEST)) == 4


@scenario
def html_502_jobs_read_is_retried(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, flaky=[(JOBS_OF_TEST, 1, "<html> 502")])
    return run.final() == "success" and len(_reads(run, JOBS_OF_TEST)) == 2


@scenario
def transient_past_the_bound_fails_closed(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, flaky=[(JOBS_OF_TEST, 4, "gh: HTTP 502")], expect="red")
    return run.final() == "pending" and len(_reads(run, JOBS_OF_TEST)) == 4


@scenario
def server_error_read_once(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, fail=[JOBS_OF_TEST], expect="red")
    return run.final() == "pending" and len(_reads(run, JOBS_OF_TEST)) == 1


@scenario
def post_never_retried(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, flaky=[("/statuses/", 1, "gh: HTTP 502")], expect="red")
    posts = [call for call in run.calls if "-X" in call and any("/statuses/" in arg for arg in call)]
    return run.final() == "pending" and len(posts) == 2


MUTATION_SCENARIO = {
    "jobs-page-100": "jobs_read_30_per_page",
    "no-retry": "transient_jobs_read_is_retried",
    "more-retries": "transient_past_the_bound_fails_closed",
    "retry-any-error": "server_error_read_once",
    "post-retried": "post_never_retried",
    "jq-listing": "html_502_jobs_read_is_retried",
    "release-suites-not-counted": "release_suites_pass",
    "release-suites-any-branch": "release_suites_of_a_case_variant_do_not_count",
    "called-ends-at-once": "running_called_suite_is_pending",
    "called-waits-for-the-run": "ended_called_suite_passes_while_the_run_runs",
    "called-no-job-check": "called_job_not_passed_fails",
    "called-no-jobs-allowed": "called_suite_without_jobs_fails",
    "called-links-the-run": "called_job_not_passed_links_its_log",
    "drop-e2e": "e2e_failed",
    "drop-light": "pr_check_failed",
    "drop-cloudflare": "cloudflare_missing",
    "not-started-fails": "not_started_is_pending",
    "not-started-passes": "not_started_is_pending",
    "running-fails": "running_is_pending",
    "running-passes": "running_is_pending",
    "failed-is-pending": "cancelled_newest_is_failure",
    "missing-record-fails": "missing_record_is_pending",
    "overall-ignores-failure": "failure_beats_pending",
    "overall-success-early": "not_started_is_pending",
    "no-superseded-check-at-start": "superseded_at_start_judges_nothing",
    "no-superseded-check-before-post": "superseded_before_post",
    "no-order-wait": "older_judging_run_is_waited_for",
    "broken-run-no-pending": "broken_order_wait_sets_pending",
    "passed-over-runs-read": "passed_over_runs_are_not_read",
    "skipped-newer-supersedes": "skipped_newer_supersedes_nothing",
    "superseded-red": "superseded_ends_green",
    "post-always": "unchanged_is_not_posted",
    "link-not-compared": "running_link_follows_the_newer_run",
    "own-run-link-compared": "another_evaluation_posts_nothing_unchanged",
    "detail-not-compared": "changed_detail_moves_the_overall_link",
    "items-posted-again": "one_status_on_a_fresh_head",
    "former-status-left-stale": "former_status_is_kept_up_to_date",
    "failed-jobs-not-listed": "failed_jobs_are_listed",
    "no-truncation": "long_description_is_cut",
    "error-no-pending": "read_error_sets_pending",
    "oldest-run": "newest_run_failed",
    "no-head-filter": "run_of_older_head_unfiltered",
    "any-event": "green_pull_request_run",
    "any-repo": "green_fork_run",
    "comparison-counts": "newer_storage_comparison",
    "comparison-title-anywhere": "failed_push_run_titled_as_a_comparison",
    "no-job-check": "final_job_skipped",
    "no-jobs-allowed": "run_without_jobs",
    "skip-allowed": "final_job_skipped",
    "no-writer-check": "reader_record",
    "reader-counts": "reader_record",
    "bot-by-permission": "listed_bot_record",
    "edited-counts": "edited_record",
    "app-counts": "app_posted_record",
    "taint-records-only": "marker_edited_out",
    "skip-tainted-comments": "own_fail_edited_after_other_pass",
    "blocked-not-counted": "edited_newer_fail",
    "other-pass-overrides": "fail_then_other_pass",
    "first-record": "later_fail_record",
    "malformed-ignored": "malformed_recorder_comment",
    "stray-markers-allowed": "stray_marker_next_to_a_valid_pass",
    "no-recorder-check": "unlisted_admin_record",
    "default-recorder": "recorders_unset",
    "loose-logins": "bot_login_in_recorders",
    "loose-404": "server_error_with_404",
    "any-head": "record_of_older_head",
    "loose-keys": "extra_key_record",
    "dispatch-any-ref": "dispatch_from_a_feature_branch",
    "any-base": "base_develop_unfiltered",
    "any-head-branch": "head_from_fork",
}


def test_every_mutation_has_a_scenario() -> None:
    assert set(MUTATION_SCENARIO) == {label for label, _old, _new in MUTATIONS}
    assert set(MUTATION_SCENARIO.values()) <= set(SCENARIOS)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_the_committed_script_holds_every_scenario(tmp_path: Path, name: str) -> None:
    assert SCENARIOS[name](tmp_path, committed_script())


@pytest.mark.parametrize(("label", "old", "new"), MUTATIONS, ids=[label for label, _old, _new in MUTATIONS])
def test_a_mutation_of_the_script_breaks_its_scenario(tmp_path: Path, label: str, old: str, new: str) -> None:
    mutated = _mutated(old, new)
    try:
        held = SCENARIOS[MUTATION_SCENARIO[label]](tmp_path, mutated)
    except AssertionError:
        held = False  # the scenario's own run already failed, e.g. an unexpected end of the run
    assert not held, label
