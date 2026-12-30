"""Stage 3 (docs/a38.md "Test and review protocol", ADR-1065, ADR-2559): the release gate `platform-release-gate.yml`.

The gate's script runs as GitHub runs it (`python3 -I <file>`) with a fake `gh` that serves the pull
requests by number, the workflow runs of a head, their jobs, the runs of the gate itself, the statuses of a head, the
comments and the collaborator permissions, logs every call, records every commit status and every dispatch request the
script would post (none: the gate starts no suite). A double of the heavy results check answers for the item
`heavy results`;
one test runs the committed check on a real commit. Every run ends green unless it breaks (owner's choice "c" of
2026-12-16): a superseded run stops green, the required run is never cancelled and never red on a pending or failed
verdict, which only the status `release gate` carries. The gate creates one status, the overall `release gate`, which
the hub's merge waits for (exception: ADR-1821 section 12), and shows every item - each light check, the results of the
heavy tests, each record kind
(`release gate / release review`, `release gate / Cloudflare security review`) - as a row of its job summary (user
request on DFXswiss/agent#1560); a former item status that already stands on a head is kept up to date. Owner decision
of 2026-12-14, observed on DFXswiss/agent#1079: a check that is not started or still running and a record not posted yet
are `pending`, never `failure`, and no name contains the standard's name. The gate is an ordinary check of the release
pull request (owner's order of 2026-12-26): only its own events start it. The mutation tests at the end change one rule
of the script each and show that a test of this file then fails.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import dispatch_status
from tests.platform.test_heavy_results_check import GROUP, ROWS, Repository
from tests.platform.test_response_times_check import check as response_check

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = WORKFLOWS / "platform-release-gate.yml"
CONTEXT = "release gate"
REPO = "DFXswiss/agent"
HEAD = "c" * 40
OLDER = "d" * 40
OTHER = "e" * 40
CREATED = "2026-12-12T20:00:00Z"
EDITED_AT = "2026-12-12T21:00:00Z"
MARKER = "<!-- A38-RELEASE-RECORD:v1 "
RUN_URL = "https://github.com/DFXswiss/agent/actions/runs/1"
LIGHT = {"platform-static.yml": "platform-static", "platform-pr-check.yml": "platform-pr-check"}
HEAVY = "heavy results"
"""The item of the heavy tests: `scripts/heavy_results_check.py` at the head, here a double (`FAKE_CHECK`)."""
RESPONSE = "response times"
"""The item of the endpoints' measurements: `scripts/response_times_check.py` at the head, here a double as well."""
RESPONSE_CONTEXT = f"{CONTEXT} / {RESPONSE}"
RESPONSE_URL = f"https://github.com/DFXswiss/agent/blob/{HEAD}/docs/platform/measurements/response-times.csv"
HEAVY_CONTEXT = f"{CONTEXT} / {HEAVY}"
HEAVY_URL = f"https://github.com/DFXswiss/agent/blob/{HEAD}/docs/platform/test-results.csv"
STAGING_CONTEXT = "heavy results check"
"""The status a person's run of `platform-heavy-results-check.yml` posts on the head of develop -> staging."""
RECORD_CONTEXTS = {
    "release-review": f"{CONTEXT} / release review",
    "cloudflare-security-review": f"{CONTEXT} / Cloudflare security review",
}
SUITE_CONTEXTS = {workflow: f"{CONTEXT} / {name}" for workflow, name in LIGHT.items()}
ALL_CONTEXTS = {CONTEXT, HEAVY_CONTEXT, RESPONSE_CONTEXT, *SUITE_CONTEXTS.values(), *RECORD_CONTEXTS.values()}
JOBS = {
    "platform-static.yml": ["static"],
    "platform-pr-check.yml": ["earlier results", "platform tests", "web checks and release build", "check"],
}
"""The jobs a green run of each workflow has (names as the jobs API gives them)."""
NOT_STARTED_TEXT = "not started - start the workflow by hand on staging"

FAKE_GH = r"""
import json, os, signal, sys, time
state = json.load(open(os.environ["FAKE_STATE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a") as calls:
    calls.write(json.dumps(args) + "\n")
assert args[0] == "api", args
def fail(path):
    for part, times, seconds, after in state.get("hang", []):
        if part in path and after < seen(part) <= times:
            time.sleep(seconds)
    for part, pids in state.get("until", []):
        # answers when the check noted itself and its command, at the latest after 60 s
        ends_at = time.monotonic() + 60
        while part in path and time.monotonic() < ends_at:
            if os.path.exists(pids) and len(open(pids).read().split()) == 2:
                break
            time.sleep(0.05)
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
# no listing of the pull requests is served: the gate reads its own one by its number
if path.startswith("repos/DFXswiss/agent/pulls/") and path.rsplit("/", 1)[1].isdigit():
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
    # a page of the newest runs, or the runs of one status
    assert params["per_page"] == ("10" if "page" in params else "100"), path
    assert set(params) in ({"per_page", "page"}, {"per_page", "status"}), path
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
    if "page" in params:
        start = 10 * (int(params["page"]) - 1)
        runs = sorted(runs, key=lambda run: -run["id"])[start:start + 10]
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


FAKE_CHECK = r"""
import json, os, subprocess, sys, time
script = os.path.basename(sys.argv[0])
with open(os.environ["FAKE_STATE"]) as state:
    heavy = json.load(state)[script]
with open(os.environ["FAKE_CALLS"], "a") as calls:
    calls.write(json.dumps([script, *sys.argv[1:]]) + "\n")
sys.stdout.flush()
if heavy.get("child"):
    # a command of the check, as its `git fetch`
    child = subprocess.Popen(["sleep", "60"])
    with open(heavy["child"], "w") as pids:
        pids.write(f"{os.getpid()} {child.pid}")
time.sleep(heavy.get("sleep", 0))
if heavy["verdict"] is not None:
    with open(sys.argv[sys.argv.index("--json") + 1], "w") as verdict:
        json.dump(heavy["verdict"], verdict)
print(heavy.get("report", "report of the check"))
sys.exit(heavy["code"])
"""
"""A double of `scripts/heavy_results_check.py` and `scripts/response_times_check.py`: it notes its call and gives the
verdict of the scenario."""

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


def gate_step() -> dict[str, Any]:
    """The step of the script, after the checkout of the scripts it runs."""
    step: dict[str, Any] = yaml.safe_load(GATE.read_text(encoding="utf-8"))["jobs"]["gate"]["steps"][-1]
    return step


def committed_script() -> str:
    step = gate_step()
    assert step["shell"] == "python3 -I {0}"
    return str(step["run"])


def step_env() -> dict[str, str]:
    env: dict[str, str] = gate_step()["env"]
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
    """One completed, successful push run of every light workflow at each head, with green jobs."""
    runs: dict[str, list[dict[str, Any]]] = {name: [] for name in LIGHT}
    jobs: dict[str, list[dict[str, Any]]] = {}
    for offset, head in enumerate(heads or (HEAD,)):
        for number, name in enumerate(LIGHT, start=1):
            run_id = 1000 + 100 * offset + number
            runs[name].append(run_of(run_id, "success", "push", head=head))
            jobs[str(run_id)] = [{"name": job, "conclusion": "success"} for job in JOBS[name]]
    return runs, jobs


def in_hours(hours: float) -> str:
    """A time so many hours from now, as the check names it."""
    return f"{datetime.now(UTC) + timedelta(hours=hours):%Y-%m-%dT%H:%M:%SZ}"


def heavy_passed() -> dict[str, Any]:
    """The heavy results check passed."""
    message = "All 5 heavy test runs passed within 72 h, 0 ignored"
    return {"code": 0, "verdict": {"verdict": "passed", "message": message}}


def response_passed() -> dict[str, Any]:
    """The check of the endpoints' measurements passed."""
    message = "All 3 routes measured within 72 h, 0 ignored; 0 over maximum"
    return {"code": 0, "verdict": {"verdict": "passed", "message": message}}


def heavy_failed(message: str = "Heavy test runs: 0 ignored, 1 failed: unit/one") -> dict[str, Any]:
    return {"code": 1, "verdict": {"verdict": "failed", "message": message}}


UNREAD: dict[str, Any] = {
    "code": 2,
    "verdict": {"verdict": "error", "message": f"Not judged: commit {HEAD[:8]} could not be fetched (TimeoutExpired)"},
}
"""The head could not be read."""


def staging_pull(**changes: Any) -> dict[str, Any]:
    """The open release pull request develop -> staging."""
    head = {"sha": OTHER, "ref": "develop", "repo": {"full_name": REPO}}
    return release_pull(**{"number": 9, "head": head, "base": {"ref": "staging"}, **changes})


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


Hang = tuple[str, int, float] | tuple[str, int, float, int]


def run_release_gate(
    tmp_path: Path,
    *,
    pulls: list[dict[str, Any]] | None = None,
    heavy: dict[str, Any] | None = None,
    response: dict[str, Any] | None = None,
    scripts: Path | None = None,
    server: str = "https://github.com",
    runs: dict[str, list[dict[str, Any]]] | None = None,
    jobs: dict[str, list[dict[str, Any]]] | None = None,
    comments: list[dict[str, Any]] | dict[str, list[dict[str, Any]]] | None = None,
    permissions: dict[str, Any] | None = None,
    recorders: str | None = LISTED,
    existing: list[dict[str, str]] | None = None,
    fail: list[str] | None = None,
    flaky: list[tuple[str, int, str]] | None = None,
    hang: list[Hang] | None = None,
    until: list[tuple[str, str]] | None = None,
    unfiltered: bool = False,
    number: str | None = None,
    head: str | None = None,
    run_id: str = "4242",
    run_url: str = RUN_URL,
    gate_runs: list[dict[str, Any]] | None = None,
    order_wait: str = "0",
    judge_seconds: str = "150",
    expect: str = "green",
    script: str | None = None,
    summary_path: str | None = "",
    event: str = "pull_request",
) -> Run:
    """Run the gate's script once. `expect` is how the run must end: `green`, `red` or `cancelled` (terminated by a
    cancel of its own run, which no run of the gate may do any more). `gate_runs` the runs of the gate itself (a run
    with `after: k` shows only from the (k+1)-th listing on), and their jobs come from `jobs` by run ID. `heavy` is
    what the double of the heavy results check answers (default: passed) and `response` that of the response-time check,
    `scripts` runs the real ones of that directory on `server`. `hang` lets the first calls of a path wait so many
    seconds before they answer (path, calls, seconds); a fourth value lets that many calls before them answer at
    once. `until` lets a call of a path wait for the file of a check's `child` (path, file).
    `summary_path` is the job summary file (empty: one in `tmp_path`; None: no `GITHUB_STEP_SUMMARY`, as outside
    GitHub). `number` and `head` are the pull request and the commit of the run's event (default: those of the first
    of `pulls`)."""
    default_runs, default_jobs = green_runs()
    tmp_path.mkdir(parents=True, exist_ok=True)  # a second run of one test gets a directory below its `tmp_path`
    (tmp_path / "gate.py").write_text(committed_script() if script is None else script, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "heavy_results_check.py").write_text(FAKE_CHECK, encoding="utf-8")
    (tmp_path / "scripts" / "response_times_check.py").write_text(FAKE_CHECK, encoding="utf-8")
    given = passing_records() if comments is None else comments
    known = [release_pull()] if pulls is None else pulls
    state = {
        "pulls": known,
        "heavy_results_check.py": heavy or heavy_passed(),
        "response_times_check.py": response or response_passed(),
        "runs": default_runs if runs is None else runs,
        "jobs": default_jobs if jobs is None else jobs,
        "comments": given if isinstance(given, dict) else {"7": given},
        "permissions": PERMISSIONS if permissions is None else permissions,
        "existing": existing or [],
        "fail": fail or [],
        "flaky": [list(entry) for entry in flaky or []],
        "hang": [[*entry, 0][:4] for entry in hang or []],
        "until": [list(entry) for entry in until or []],
        "unfiltered": unfiltered,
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
        "EVENT": event,
        "PULL_NUMBER": str(known[0]["number"]) if number is None else number,
        "PULL_HEAD": known[0]["head"]["sha"] if head is None else head,
        "SERVER": server,
        "SCRIPTS": str(scripts or tmp_path / "scripts"),
        "RUN_ID": run_id,
        "RUN_URL": run_url,
        "ORDER_WAIT_SECONDS": order_wait,
        "JUDGE_SECONDS": judge_seconds,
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
    names = [step["name"] for step in job["steps"] if "name" in step]
    assert names
    assert not [name for name in names if "a38" in name.lower()]
    for context in ALL_CONTEXTS:
        assert "a38" not in context.lower()


def test_a_complete_run_posts_exactly_the_one_required_status(tmp_path: Path) -> None:
    """User request on DFXswiss/agent#1560: one visible status, the required `release gate`; every item is a row of the
    linked job summary."""
    run = run_release_gate(tmp_path)
    assert [status["context"] for status in run.statuses] == [CONTEXT]
    assert all("a38" not in status["description"].lower() for status in run.statuses)
    assert all(len(status["description"]) <= 140 for status in run.statuses)
    assert set(run.rows()) == {*LIGHT.values(), HEAVY, RESPONSE, "release review", "Cloudflare security review"}
    assert "a38" not in run.summary.lower()
    assert run.status_link().startswith(RUN_URL + "#gate-")


def test_the_summary_shows_kind_state_detail_and_link_of_every_item(tmp_path: Path) -> None:
    heavy = heavy_passed()
    run = run_release_gate(tmp_path, heavy=heavy)
    rows = run.rows()
    assert rows["platform-static"] == {
        "kind": "light check",
        "state": "success",
        "description": "passed (attempt 1)",
        "url": "https://github.com/DFXswiss/agent/actions/runs/1001",
    }
    text = heavy["verdict"]["message"]
    assert rows[HEAVY] == {
        "kind": "results of the heavy tests",
        "state": "success",
        "description": text,
        "url": HEAVY_URL,
    }
    assert rows[RESPONSE] == {
        "kind": "measurements of the endpoints",
        "state": "success",
        "description": response_passed()["verdict"]["message"],
        "url": RESPONSE_URL,
    }
    assert rows["release review"]["kind"] == "review record"
    assert f"head `{HEAD}`" in run.summary
    lists = f"{text}; {response_passed()['verdict']['message']}"
    assert f"**{lists}**" in run.summary
    assert run.description() == lists
    assert "[#7](https://github.com/DFXswiss/agent/pull/7)" in run.summary


@pytest.mark.parametrize("context", sorted(RECORD_CONTEXTS.values()))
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


@pytest.mark.parametrize("context", [*sorted(SUITE_CONTEXTS.values()), HEAVY_CONTEXT])
def test_a_light_check_and_the_heavy_results_never_get_an_item_status(tmp_path: Path, context: str) -> None:
    """No gate ever posted one for a light check or the heavy results, so a status of that name is not the gate's."""
    foreign = [{"sha": HEAD, "context": context, "state": "pending", "description": "old", "target_url": "x"}]
    run = run_release_gate(tmp_path, existing=foreign)
    assert [status["context"] for status in run.statuses] == [CONTEXT]
    assert run.final() == "success"


# --- which pull request it judges ---------------------------------------------------------------------------------


def test_a_complete_stage_3_is_success(tmp_path: Path) -> None:
    """The run judges the release pull request that started it and posts every status: each suite and record
    `success`, the overall `release gate` `success`."""
    run = run_release_gate(tmp_path)
    for context in ALL_CONTEXTS:
        assert run.final(context) == "success", context
    assert run.link() == RUN_URL
    assert run.link(SUITE_CONTEXTS["platform-static.yml"]) == "https://github.com/DFXswiss/agent/actions/runs/1001"
    assert run.description(SUITE_CONTEXTS["platform-static.yml"]) == "passed (attempt 1)"
    assert run.link(RECORD_CONTEXTS["release-review"]).endswith("#issuecomment-101")


def test_a_pull_request_that_cannot_be_read_holds_the_merge(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, pulls=[], number="7", head=HEAD, expect="red")
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; re-run this check"


@pytest.mark.parametrize(("number", "head"), [("", HEAD), ("x", HEAD), ("7", ""), ("7", HEAD[:12]), ("7", "main")])
def test_a_run_without_its_pull_request_ends_red_and_judges_nothing(tmp_path: Path, number: str, head: str) -> None:
    run = run_release_gate(tmp_path, number=number, head=head, expect="red")
    assert run.statuses == []
    assert run.calls == []
    assert "no pull request of its own; nothing judged" in run.output


def test_the_pull_request_and_its_commit_come_from_the_event() -> None:
    env = step_env()
    assert env["EVENT"] == "${{ github.event_name }}"
    assert env["PULL_NUMBER"] == "${{ github.event.pull_request.number || inputs.pr }}"
    assert env["PULL_HEAD"] == "${{ github.event.pull_request.head.sha || github.sha }}"


DISPATCH = "workflow_dispatch"


def test_the_dispatch_of_the_automation_judges_the_head_like_every_other_run(tmp_path: Path) -> None:
    """ADR-1821, amendment of 2026-12-28: GitHub holds the `opened` run of the pull request the automation opened, so
    its dispatch judges the first head: the same rules, the same status, no weaker verdict."""
    assert run_release_gate(tmp_path, event=DISPATCH).final() == "success"
    fresh = run_release_gate(tmp_path / "fresh", event=DISPATCH, comments=[])
    assert fresh.final() == "pending"
    assert fresh.description() == "4 of 6 passed; waiting for: release review, Cloudflare security review"
    assert run_release_gate(tmp_path / "red", event=DISPATCH, heavy=heavy_failed()).final() == "failure"


@pytest.mark.parametrize(
    "head",
    [
        {"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}},
        {"sha": HEAD, "ref": "hotfix", "repo": {"full_name": REPO}},
        {"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}},
        {"sha": HEAD, "ref": "staging", "repo": None},
    ],
    ids=["moved", "another-branch", "fork", "gone"],
)
def test_a_dispatch_for_another_pull_request_holds_the_merge(tmp_path: Path, head: dict[str, Any]) -> None:
    """The number is an input of whoever starts the run: no other pull request decides about the commit of staging."""
    _wrong_number(run_release_gate(tmp_path, event=DISPATCH, pulls=[release_pull(head=head)], head=HEAD, expect="red"))


def _wrong_number(run: Run) -> None:
    """Older runs count this one as the newest judging run, so it must not leave their `success` standing: `pending` on
    exactly the commit of staging it ran on, and nothing else."""
    [status] = run.statuses
    assert (status["path"], status["context"]) == (f"repos/{REPO}/statuses/{HEAD}", CONTEXT)
    assert status["state"] == "pending"
    assert "start this check with the number of the open release" in status["description"]
    assert len(status["description"]) <= 140


@pytest.mark.parametrize(
    "pull",
    [release_pull(state="closed"), release_pull(base={"ref": "develop"}), release_pull(state="closed", merged=True)],
    ids=["closed", "another-base", "merged"],
)
def test_a_dispatch_for_a_pull_request_not_open_into_main_holds_the_merge(tmp_path: Path, pull: dict[str, Any]) -> None:
    green = [{"sha": HEAD, "context": CONTEXT, "state": "success", "description": "old", "target_url": "x"}]
    _wrong_number(run_release_gate(tmp_path, event=DISPATCH, pulls=[pull], existing=green, expect="red"))


@pytest.mark.parametrize("number", ["", "x", "7/../8", "7 "])
def test_a_dispatch_with_no_number_asks_github_for_no_pull_request(tmp_path: Path, number: str) -> None:
    run = run_release_gate(tmp_path, event=DISPATCH, number=number, expect="red")
    _wrong_number(run)
    assert not [call for call in run.calls if "/pulls/" in str(call)]


def test_the_runbook_names_the_reasons_in_the_words_of_the_page() -> None:
    """Section 5 of the runbook of the one-step release: each entry begins with a sentence or title of the page."""
    root = GATE.parents[2]
    words: list[str] = []
    for name, keys in (("release.en.json", ""), ("merge.en.json", "reason.")):  # why no merge came
        catalog = next((root / "web" / "src").rglob(name))
        texts = json.loads(catalog.read_text(encoding="utf-8"))
        words += [text for key, text in texts.items() if key.startswith(keys)]
    runbook = (root / "docs/platform/runbooks/one-step-release.md").read_text(encoding="utf-8")
    quoted = re.findall(r'^- (?:No section )?"([^"]+)"', runbook.partition("## 5. ")[2], re.MULTILINE)
    assert len(quoted) == 15
    assert [text for text in quoted if not any(word.startswith(text) for word in words)] == []
    for text in ("Approve with your passkey", "Reviews of this release", "Release anyway"):
        assert text in runbook, text
        assert any(word.startswith(text) for word in words), text


def test_the_held_run_a_person_approves_after_the_dispatch_ends_as_superseded(tmp_path: Path) -> None:
    """The run GitHub held is the older one, so it posts nothing over the verdict of the dispatched run."""
    done = [gate_run(5000, status="completed", conclusion="success", event=DISPATCH)]
    run = run_release_gate(tmp_path, gate_runs=done, jobs=_with_gate_jobs(gate_jobs(5000, "completed", "success")))
    assert run.statuses == []
    assert "release gate: superseded; run 5000 judges" in run.output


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
    """Also one closed without merge or merged into another base."""
    run = run_release_gate(tmp_path, pulls=[pull])
    assert run.statuses == []
    assert "pull request #7 is not open into main; nothing posted" in run.output


def test_the_required_run_of_a_release_pull_request_already_merged_into_main_ends_green(tmp_path: Path) -> None:
    """A `pull_request` run that raced the merge (observed on DFXswiss/agent#1335, run 49761436491) finds its
    pull request closed: the merge cannot be undone, so it posts nothing and ends green, even when failing suites or
    no records would have made an open release pull request red."""
    runs, jobs = green_runs()
    runs["platform-static.yml"][-1]["conclusion"] = "failure"
    pull = release_pull(state="closed", merged=True)
    run = run_release_gate(tmp_path, pulls=[pull], runs=runs, jobs=jobs, comments=[])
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
    run = run_release_gate(tmp_path, pulls=[release_pull(head=head)])
    assert run.final() == "failure"
    assert run.description() == "the head is not staging of this repository"


def _two_release_pulls() -> dict[str, Any]:
    runs, jobs = green_runs(HEAD, OTHER)
    pulls = [release_pull(), release_pull(number=8, head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    comments = {"7": passing_records()[:1], "8": passing_records(OTHER)}
    return {"pulls": pulls, "runs": runs, "jobs": jobs, "comments": comments}


@pytest.mark.parametrize(
    ("number", "own", "other", "state"), [("7", HEAD, OTHER, "pending"), ("8", OTHER, HEAD, "success")]
)
def test_a_run_judges_only_the_pull_request_that_started_it(
    tmp_path: Path, number: str, own: str, other: str, state: str
) -> None:
    """The run is bound to the pull request of its event: another open one gets no status and is not read."""
    run = run_release_gate(tmp_path, number=number, head=own, **_two_release_pulls())
    assert run.final(head=own) == state
    assert run.final(head=other) == "missing"
    assert [call for call in run.calls if any("/pulls" in arg for arg in call)] == [
        ["api", f"repos/{REPO}/pulls/{number}"]
    ]
    assert not [call for call in run.calls if any(other in arg for arg in call)]


def test_a_run_judges_the_commit_of_its_event_and_never_a_newer_one(tmp_path: Path) -> None:
    """A re-run keeps its commit: the newer commit is judged by its own run and has no status until then."""
    runs, jobs = green_runs(HEAD, OTHER)
    moved = [release_pull(head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    run = run_release_gate(tmp_path, pulls=moved, head=HEAD, runs=runs, jobs=jobs)
    assert run.final(head=HEAD) == "success"
    assert run.final(head=OTHER) == "missing"
    assert [call[1] for call in heavy_calls(run)] == [HEAD]


def test_a_run_that_breaks_sets_only_its_own_commit_pending(tmp_path: Path) -> None:
    pulls = _two_release_pulls()
    run = run_release_gate(tmp_path, number="8", head=OTHER, fail=["/issues/8/comments"], expect="red", **pulls)
    assert run.final(head=OTHER) == "pending"
    assert run.final(head=HEAD) == "missing"


# --- the run: always green, the hub's merge waits for the status -----------------------------------------------------


def test_the_required_run_is_green_on_success_and_posts_the_statuses(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path)
    assert run.final() == "success"
    assert run.cancels == []
    assert "release gate: judged; the hub's merge waits for the status release gate" in run.output


def test_the_required_run_is_green_on_a_failure_and_the_status_holds_the_merge(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-pr-check.yml"][0]["conclusion"] = "failure"
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.cancels == []
    assert run.final() == "failure"
    assert run.description() == "platform-pr-check: failed: failure; start a new run by hand"


MOVED_STATIC = {
    "web": ("npm ci", "npm run build:check", "npm run lint", "npm run typecheck"),
    "vitest": ("npm run test:coverage",),
    "e2e static": (
        "make -j2 --output-sync=target PYTHON=python3 platform-static-e2e-js platform-static-e2e-py",
        "make launcher-check",
        "python3 -I scripts/light_consistency.py launcher",
    ),
}
"""ADR-1998: the checks that left the automatic push runs of platform-static and platform-pr-check, by the job of
platform-web.yml that runs them in an ordered run of the heavy suites on develop - the release build check of the web
client (`npm ci` and
`npm run build:check`, the commands of `make platform-web-check`), web ESLint and Prettier (`npm run lint`), web tsc
(`npm run typecheck`), the web consistency and UI tests (every Vitest file of both projects in
`npm run test:coverage`), the E2E static checks and, since the amendment on runners of their own, the check of the
launcher with the guard of its build (`make launcher-check` and `python3 -I scripts/light_consistency.py launcher`, the
commands the light check ran), which no automatic job runs any more."""


def test_a_release_requires_every_job_of_the_web_suite_that_holds_the_moved_static_checks() -> None:
    """Each job of platform-web.yml has a required row in the result file (a run of the definition with a `job`),
    runs the moved checks and is called by an ordered run (`heavy-results.yml`), so every check that left the automatic
    push run of `static` passed on develop within 72 hours before a release (ADR-1998, ADR-2559)."""
    workflow = yaml.safe_load((WORKFLOWS / "platform-web.yml").read_text(encoding="utf-8"))
    jobs = {job.get("name", key): job for key, job in workflow["jobs"].items()}
    key_of = {job.get("name", key): key for key, job in workflow["jobs"].items()}
    assert sorted(jobs) == sorted(required_jobs("platform-web.yml")) == sorted(MOVED_STATIC)
    for name, commands in MOVED_STATIC.items():
        job = jobs[name]
        assert "if" not in job, name
        assert "continue-on-error" not in job, name
        runs = [str(step.get("run") or "") for step in job["steps"]]
        for command in commands:
            assert command in runs, (name, command)
        # the only steps with a condition take an earlier result off and post the commit status of a dispatched run,
        # exactly as pinned (ADR-3794, ADR-2111)
        workdir = dispatch_status.needs_workdir(job)
        pinned = dispatch_status.heavy_replace("platform-web.yml", key_of[name], workdir=workdir)
        pinned.append(dispatch_status.heavy_step("platform-web.yml", key_of[name], "final", workdir=workdir))
        first, *others = job["steps"]
        assert first == dispatch_status.branch_step("platform-web.yml", job), name
        conditional = [step for step in others if "if" in step]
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
    # with a memory limit of its own: Node's default on a machine with 8 GiB is too small for the type check
    assert package["typecheck"] == "node --max-old-space-size=4096 node_modules/typescript/bin/tsc -b --noEmit"
    # every project of the Vitest configuration, no --project filter: the node project holds the listed web
    # consistency tests, the ui project the UI tests of scripts/light_consistency.py
    assert package["test:coverage"].startswith("vitest run --coverage")
    assert "--project" not in package["test:coverage"]
    ordered = yaml.safe_load((WORKFLOWS / "heavy-results.yml").read_text(encoding="utf-8"))["jobs"]["platform-web"]
    assert ordered["uses"] == "./.github/workflows/platform-web.yml"
    # a failed suite before it does not stop it: it is left out only when the run is cancelled or has no commit to test
    assert ordered["if"] == "${{ !cancelled() && needs.commit.result == 'success' }}"


def required_jobs(workflow: str) -> list[str]:
    """The jobs of a heavy suite that are a run of their own, so each has a row in the result file."""
    definition = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))
    [suite] = [suite["name"] for suite in definition["suites"] if suite["workflow"] == workflow]
    used = {run["kind"] for run in definition["runs"]}
    return [
        kind["job"] for kind in definition["kinds"] if kind["suite"] == suite and kind["job"] and kind["name"] in used
    ]


def _launcher_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps of a job that run the check of the launcher."""
    return [step for step in job["steps"] if "launcher-check" in str(step.get("run"))]


def test_a_release_requires_the_launcher_check_in_a_job_with_a_row() -> None:
    """ADR-1998, amendment on runners of their own: no automatic job runs the check of the launcher any more
    (tests/platform/test_ci_start_rule.py), so a heavy suite started by hand gives it: one step of the job
    `e2e static` of platform-web.yml, the plain command with no condition, no directory of its own and no
    `continue-on-error`, followed by the guard of its build, in a job with a required row of
    docs/platform/test-results.csv, whose last result a release reads; no other job of the suite runs it. The suite
    starts by hand only, so the step costs no second of a push or a pull request."""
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
    # after the checkout, then the guard of its build, before the step that posts the job's result
    steps = job["steps"]
    position = steps.index({"run": "make launcher-check"})
    assert any(str(step.get("uses", "")).startswith("actions/checkout@") for step in steps[:position])
    assert position == len(steps) - 3
    assert steps[position + 1] == {"run": "python3 -I scripts/light_consistency.py launcher"}
    assert "e2e static" in required_jobs("platform-web.yml")
    recipe = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nlauncher-check:\n")[1].split("\n")[0]
    assert recipe == "\tscripts/launcher/check.sh"


def test_the_launcher_pin_sees_a_suite_without_the_launcher_check() -> None:
    """Mutation: the helper finds no step in a job that lost the check, and one that runs it under a condition is no
    plain step, which the test above refuses."""
    without = {"steps": [{"run": "make -j2 platform-static-e2e-js"}, {"uses": "actions/checkout@x"}]}
    assert _launcher_steps(without) == []
    conditional = {"if": "github.event_name == 'push'", "run": "make launcher-check"}
    assert _launcher_steps({"steps": [conditional]}) != [{"run": "make launcher-check"}]


@pytest.mark.parametrize("case", ["running", "no-record"])
def test_the_required_run_never_cancels_itself_while_the_gate_is_pending(tmp_path: Path, case: str) -> None:
    """The case of the staging head 6a6c2fdc (DFXswiss/agent#1434): the required run cancelled itself while the gate was
    pending, which left a cancelled, red check run on the newest staging commit. Now it ends green, and the status
    `release gate` stays `pending`, and the hub does not merge."""
    runs, jobs = green_runs()
    comments = passing_records()
    if case == "running":
        runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None})
    else:
        comments = comments[1:]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=comments)
    assert run.cancels == []
    # a light check that runs is not waiting: the head keeps no status, which holds the merge as well (ADR-3794)
    assert run.final() == ("missing" if case == "running" else "pending")
    assert not [call for call in run.calls if any(arg.endswith("/cancel") for arg in call)]


@pytest.mark.parametrize("run_id", ["", "x"])
def test_a_run_without_its_run_id_ends_red_and_judges_nothing(tmp_path: Path, run_id: str) -> None:
    run = run_release_gate(tmp_path, run_id=run_id, expect="red")
    assert run.statuses == []
    assert "no run ID; the order of the runs cannot be kept" in run.output


# --- the order of the runs: no cancelled check run on the newest commit ---------------------------------------------


def gate_run(ident: int, status: str = "in_progress", **extra: Any) -> dict[str, Any]:
    return {"id": ident, "status": status, "conclusion": None, "event": "pull_request", **extra}


def gate_jobs(ident: int, status: str, conclusion: str | None = None) -> dict[str, list[dict[str, Any]]]:
    return {str(ident): [{"name": "release gate run", "status": status, "conclusion": conclusion}]}


def _with_gate_jobs(extra: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    _runs, jobs = green_runs()
    return {**jobs, **extra}


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("queued", None), ("in_progress", None), ("completed", "success"), ("completed", "failure")],
)
def test_a_superseded_run_ends_green_and_posts_nothing(tmp_path: Path, status: str, conclusion: str | None) -> None:
    """The case of the develop head 52986222: three superseded runs that GitHub's concurrency cancelled stood as
    cancelled check runs on it. A run that finds a newer judging run stops green instead."""
    run = run_release_gate(
        tmp_path,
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
    assert run.description() == "could not judge this head; re-run this check"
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


# --- the checks -----------------------------------------------------------------------------------------------------


def test_red_results_hold_the_gate_and_start_nothing(tmp_path: Path) -> None:
    """ADR-2559: the gate starts no heavy suite; it reads the results at the head,
    and without fresh passes the merge stays held. No request besides its own statuses is sent."""
    text = "Heavy test runs: 0 ignored, 3 too old, 1 not in the file: unit/one"
    for state in ("open", "closed"):
        run = run_release_gate(tmp_path / state, heavy=heavy_failed(text), pulls=[release_pull(state=state)])
        assert run.dispatches == []
        posts = [call for call in run.calls if "-X" in call]
        assert all(any("/statuses/" in arg for arg in call) for call in posts)
        if state == "open":
            assert run.final(HEAVY_CONTEXT) == "failure"
            assert run.final() == "failure"
            assert run.description() == f"{HEAVY}: {text}"


def heavy_calls(run: Run) -> list[list[str]]:
    """The calls of the heavy results check."""
    return [call[1:] for call in run.calls if call[0] == "heavy_results_check.py"]


def test_the_results_are_read_at_exactly_the_head(tmp_path: Path) -> None:
    """staging -> main: a new head is another call and gets a verdict of its own."""
    run = run_release_gate(tmp_path)
    [call] = heavy_calls(run)
    assert call[:4] == ["--commit", HEAD, "--url", "https://github.com/DFXswiss/agent.git"]
    assert call[4] == "--json"
    assert len(call) == 6
    assert run.final() == "success"
    moved = [release_pull(head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    newer = run_release_gate(tmp_path / "newer", pulls=moved, existing=_existing(run))
    assert [entry[1] for entry in heavy_calls(newer)] == [OTHER]
    assert newer.final(head=OTHER) == "pending"


def test_a_head_that_cannot_be_read_is_pending(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, heavy=UNREAD)
    assert run.final(HEAVY_CONTEXT) == "pending"
    assert run.description(HEAVY_CONTEXT) == UNREAD["verdict"]["message"]
    assert run.final() == "pending"
    assert run.description() == f"5 of 6 passed; waiting for: {HEAVY}"


def test_a_missing_or_old_measurement_holds_the_gate(tmp_path: Path) -> None:
    text = "Response times: 0 over maximum; 0 ignored, 1 not measured, 2 too old; oldest 2026-12-01T00:00Z"
    red = {"code": 1, "verdict": {"verdict": "failed", "message": text}, "report": "# Response-time check: not passed"}
    run = run_release_gate(tmp_path, response=red)
    assert run.final(RESPONSE_CONTEXT) == "failure"
    assert run.description() == f"{RESPONSE}: {text}"
    assert "# Response-time check: not passed" in run.summary
    assert run.dispatches == []
    [call] = [call[1:] for call in run.calls if call[0] == "response_times_check.py"]
    assert call[:5] == ["--commit", HEAD, "--url", "https://github.com/DFXswiss/agent.git", "--json"]


def test_measurements_that_cannot_be_read_are_pending_and_a_broken_check_never_passes(tmp_path: Path) -> None:
    run = run_release_gate(tmp_path, response=UNREAD)
    assert run.description() == f"5 of 6 passed; waiting for: {RESPONSE}"
    broken = run_release_gate(tmp_path / "broken", response={"code": 3, "verdict": {}}, expect="red")
    assert broken.final() == "pending"
    assert "the response times check broke" in broken.output


def test_the_green_gate_shows_the_counts_of_both_lists_and_no_time(tmp_path: Path) -> None:
    """The counts name the ignored rows; the verdict holds for the moment of the run and names no end."""
    run = run_release_gate(tmp_path)
    assert run.description() == (
        "All 5 heavy test runs passed within 72 h, 0 ignored; "
        "All 3 routes measured within 72 h, 0 ignored; 0 over maximum"
    )
    assert run.link() == RUN_URL


def test_the_longest_green_text_of_both_lists_fits_a_status() -> None:
    """GitHub takes 140 characters, and what the gate cuts off could be the count of the ignored rows."""
    heavy = "999 of 999 heavy test runs passed within 72 h, 999 ignored"
    response = "9999 of 9999 routes measured within 72 h, 9999 ignored; 9999 over maximum"
    assert len(f"{heavy}; {response}") <= 140


@pytest.mark.parametrize("heavy", [{"code": 3, "verdict": {}}, {"code": 1, "verdict": None}])
def test_a_check_that_breaks_never_passes(tmp_path: Path, heavy: dict[str, Any]) -> None:
    """Another exit code, or no verdict: the run breaks and sets the overall status pending."""
    run = run_release_gate(tmp_path, heavy=heavy, expect="red")
    assert run.final() == "pending"
    assert "the heavy results check broke" in run.output


@pytest.mark.parametrize(
    "heavy",
    [
        {**heavy_passed(), "code": 1},
        {"code": 0, "verdict": heavy_failed()["verdict"]},
    ],
    ids=["code", "verdict"],
)
def test_a_green_verdict_needs_code_and_verdict(tmp_path: Path, heavy: dict[str, Any]) -> None:
    assert run_release_gate(tmp_path, heavy=heavy).final() == "failure"


def test_a_run_again_after_the_results_got_too_old_is_red(tmp_path: Path) -> None:
    """The limit holds at the moment of the run: a re-run of the same head replaces the older `success`."""
    first = run_release_gate(tmp_path)
    assert first.final() == "success"
    text = "Heavy test runs: 0 ignored, 5 too old: unit/one"
    later = run_release_gate(tmp_path / "later", heavy=heavy_failed(text), existing=_existing(first))
    assert later.final() == "failure"
    assert later.description() == f"{HEAVY}: {text}"


def test_a_run_again_after_both_records_were_posted_is_green(tmp_path: Path) -> None:
    """The records follow the push: the run of the push is `pending`, and the re-run of the same head passes."""
    first = run_release_gate(tmp_path, comments=[])
    assert first.final() == "pending"
    assert first.description() == "4 of 6 passed; waiting for: release review, Cloudflare security review"
    assert "then a person re-runs this check" in first.summary
    assert run_release_gate(tmp_path / "again", existing=_existing(first)).final() == "success"


OUT_OF_TIME = "not judged: the time limit of 4 s ran out; re-run this check"
"""The text of a run with `judge_seconds="5"` whose verdict did not stand in time: the last fifth is for the post."""
NOT_PUBLISHED = "not judged: the time limit of 5 s ran out; re-run this check"
"""The text of such a run that had its verdict and could not post it in time."""
CHECK_ENDED = re.compile(r"not judged, the status is pending: Command .*heavy_results_check\.py.* timed out")
NEWER = "platform-release-gate.yml/runs?per_page=10&page="
"""The look for newer runs of the gate: the first one at the start, the second one before the post."""
[CLOSING_SECONDS] = [int(found) for found in re.findall(r"(?m)^CLOSING_SECONDS = (\d+)$", committed_script())]


def test_a_check_that_takes_too_long_ends_a_green_status(tmp_path: Path) -> None:
    """The run ends the check itself and posts `pending`: one that its job's limit kills would post nothing, and the
    older `success` would stand."""
    first = run_release_gate(tmp_path)
    assert first.final() == "success"
    slow = {**heavy_passed(), "sleep": 60}
    later = run_release_gate(tmp_path / "later", heavy=slow, existing=_existing(first), judge_seconds="5")
    assert later.final() == "pending"
    assert later.description() == OUT_OF_TIME
    assert CHECK_ENDED.search(later.output)
    assert "Traceback" not in later.output


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("/pulls/7", OUT_OF_TIME),
        ("/actions/runs/1001/jobs", OUT_OF_TIME),
        ("/issues/7/comments", OUT_OF_TIME),
        ("/status?per_page=100", NOT_PUBLISHED),
        (f"/statuses/{HEAD}", NOT_PUBLISHED),
    ],
    ids=["lookup", "before-the-check", "after-the-check", "the-statuses", "the-verdict"],
)
def test_a_call_of_github_that_hangs_ends_a_green_status(tmp_path: Path, path: str, text: str) -> None:
    """Review 2 of #2671: without a time limit of its own such a call lasts until the job's limit kills the run, which
    then posts nothing. The run ends it, reads what it still needs and posts `pending`, which names the time limit."""
    first = run_release_gate(tmp_path)
    failed = heavy_failed("Heavy test runs: 0 ignored, 5 too old: unit/one")
    later = run_release_gate(
        tmp_path / "later",
        heavy=failed,
        existing=_existing(first),
        hang=[(path, 1, 60)],
        judge_seconds="5",
    )
    assert [(status["context"], status["state"]) for status in later.statuses] == [(CONTEXT, "pending")]
    assert later.description() == text
    [line] = [line for line in later.output.splitlines() if "not judged, the status is pending" in line]
    assert path in line
    assert "Traceback" not in later.output


def test_a_look_for_newer_runs_without_an_answer_names_the_time_limit_and_ends_green(tmp_path: Path) -> None:
    """Run 52377485450 on the release #4023: the verdict stood late, the look for newer runs before the post got no
    answer in the time that was left, and the run ended red with a traceback. Now it ends green with a named `pending`,
    and an older `success` does not stand."""
    first = run_release_gate(tmp_path)
    assert first.final() == "success"
    run = run_release_gate(
        tmp_path / "later",
        heavy={**heavy_passed(), "sleep": 2},
        existing=_existing(first),
        comments=[],
        hang=[(NEWER, 2, 60, 1)],
        judge_seconds="5",
    )
    assert f"{HEAD} overall pending" in run.output
    assert [(status["context"], status["state"]) for status in run.statuses] == [(CONTEXT, "pending")]
    assert run.description() == NOT_PUBLISHED
    assert "Traceback" not in run.output
    assert re.search(r"not judged, the status is pending: .*platform-release-gate\.yml/runs\?.* timed out", run.output)
    assert NOT_PUBLISHED in run.summary


def test_the_checks_of_the_lists_run_while_the_run_waits(tmp_path: Path) -> None:
    """The wait for GitHub and the checks do not add up: 6 s of each fit into a judgement of 9.6 s."""
    late = {**heavy_passed(), "sleep": 6}
    run = run_release_gate(tmp_path, heavy=late, hang=[("runs?status=queued", 1, 6)], judge_seconds="12")
    assert run.final() == "success"


def test_the_newer_runs_are_read_up_to_the_first_that_is_not_newer(tmp_path: Path) -> None:
    older = [gate_run(ident, status="completed", conclusion="skipped") for ident in range(4000, 4030)]
    run = run_release_gate(tmp_path, gate_runs=older)
    assert run.final() == "success"
    pages = [arg for call in run.calls for arg in call if NEWER in arg]
    assert [page.rpartition("=")[2] for page in pages] == ["1", "1"]


def test_a_run_whose_calls_all_hang_ends_red_in_time(tmp_path: Path) -> None:
    """What remains: nothing can be posted, but the run ends itself, within the time and the closing time."""
    began = time.monotonic()
    run = run_release_gate(tmp_path, hang=[("repos/", 1000, 60)], judge_seconds="1", expect="red")
    assert run.statuses == []
    assert "GitHub did not take the status pending" in run.output
    assert "Traceback" not in run.output
    assert time.monotonic() - began < 1 + CLOSING_SECONDS + 15


def test_a_closing_status_github_refuses_after_a_time_out_ends_red_without_a_traceback(tmp_path: Path) -> None:
    run = run_release_gate(
        tmp_path, hang=[("/pulls/7", 1, 60)], fail=[f"/statuses/{HEAD}"], judge_seconds="5", expect="red"
    )
    assert run.statuses == []
    assert "GitHub did not take the status pending" in run.output
    assert "HTTP 500" in run.output
    assert "Traceback" not in run.output


def test_a_directory_that_cannot_be_created_ends_a_green_status(tmp_path: Path) -> None:
    """Review 2 of #4082: the error came before the part that sets `pending`, so an older `success` stood."""
    first = run_release_gate(tmp_path)
    assert first.final() == "success"
    script = committed_script().replace("tempfile.TemporaryDirectory()", 'tempfile.TemporaryDirectory(dir="/missing")')
    assert script != committed_script()
    later = run_release_gate(tmp_path / "later", script=script, existing=_existing(first), expect="red")
    assert later.final() == "pending"


def _running(pids: Path) -> list[int]:
    """The processes of the file that still run; one that waits only to be collected by its new parent has ended."""
    found = pids.read_text(encoding="utf-8").split() if pids.exists() else []
    calls = {pid: ["ps", "-o", "stat=", "-p", pid] for pid in found}
    states = {pid: subprocess.run(call, check=False, capture_output=True, text=True) for pid, call in calls.items()}
    return [int(pid) for pid, state in states.items() if state.stdout.strip()[:1] not in ("", "Z")]


def _ends_with_its_command(tmp_path: Path, heavy: dict[str, Any], **kwargs: Any) -> tuple[Run, bool]:
    """A run whose heavy results check starts a command of its own, and whether both are gone some seconds after the
    run. What a mutated script leaves running is ended here."""
    pids = tmp_path / "pids"
    try:
        run = run_release_gate(tmp_path, heavy={**heavy, "child": str(pids)}, **kwargs)
        assert len(pids.read_text(encoding="utf-8").split()) == 2
        until = time.monotonic() + 5
        while _running(pids) and time.monotonic() < until:
            time.sleep(0.1)
        return run, not _running(pids)
    finally:
        for pid in _running(pids):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_a_check_that_started_is_ended_when_the_next_one_cannot_start(tmp_path: Path) -> None:
    """The post of `pending` waits until the first check runs and has started its command."""
    script = committed_script().replace('RESPONSE_KIND, "response_times_check.py"', 'RESPONSE_KIND, "missing/check.py"')
    assert script != committed_script()
    slow = {**heavy_passed(), "sleep": 60}
    until = [(f"/statuses/{HEAD}", str(tmp_path / "pids"))]
    run, ended = _ends_with_its_command(tmp_path, slow, script=script, until=until, expect="red")
    assert run.final() == "pending"
    assert ended


def test_a_retry_never_waits_past_the_time_limit(tmp_path: Path) -> None:
    script = committed_script().replace('os.environ.get("RETRY_SECONDS", str(RETRY_SECONDS))', '"60"')
    began = time.monotonic()
    flaky = [(JOBS_OF_TEST, 1, "gh: HTTP 502")]
    run = run_release_gate(tmp_path, script=script, flaky=flaky, judge_seconds="5")
    assert time.monotonic() - began < 30
    assert run.description() == OUT_OF_TIME


def test_the_check_ends_before_the_limit_of_the_job() -> None:
    """The check still has time after the longest wait for an older run, and the job has time for its setup and, after a
    judgement that broke, for the status `pending`."""
    job = workflows()["platform-release-gate.yml"]["jobs"]["gate"]
    env = step_env()
    wait, judge = int(env["ORDER_WAIT_SECONDS"]), int(env["JUDGE_SECONDS"])
    seconds = 60 * job["timeout-minutes"]
    # the checks of the lists run beside the wait, and the last fifth is for the post; 32 s were too short for them at
    # the head of #4093, so they have twice that and more
    assert max(wait, 2 * 32) + 10 <= judge * 4 / 5
    # an older run whose checks take as long as the former limit still ends within the wait
    assert wait > 32 + 10
    assert judge <= seconds - 20
    assert judge + CLOSING_SECONDS <= seconds - 10


def test_the_report_of_red_results_is_in_the_summary(tmp_path: Path) -> None:
    """What failed and what to do, from the check itself; an unread verdict or a green one without an ignored row adds
    nothing."""
    report = "# Heavy results check: not passed\n\nWhat to do: run its suite"
    assert report in run_release_gate(tmp_path, heavy={**heavy_failed(), "report": report}).summary
    for number, heavy in enumerate((heavy_passed(), UNREAD)):
        assert report not in run_release_gate(tmp_path / str(number), heavy={**heavy, "report": report}).summary


def test_a_green_gate_names_the_ignored_rows_in_the_summary(tmp_path: Path) -> None:
    """The status counts them, and the report of the check names each with its result and time."""
    ignored = {"unit/one": {"result": "failed", "until": "2027-01-09T00:00:00Z"}}
    message = "4 of 5 heavy test runs passed within 72 h, 1 ignored"
    heavy = {"code": 0, "verdict": {"verdict": "passed", "message": message, "ignored": ignored}}
    report = "## 1 ignored\n\n- `unit/one`: failed, ignored until 2027-01-09T00:00:00Z"
    run = run_release_gate(tmp_path, heavy={**heavy, "report": report})
    assert run.final() == "success"
    assert report in run.summary


@pytest.mark.parametrize(
    ("hours", "row", "state", "text"),
    [
        (1, None, "success", "All 5 heavy test runs passed within 72 h"),
        (1, "1.000,4,fail", "failure", "1 failed: unit/group"),
        (1, "0,0,,", "failure", "1 never ran: unit/group"),
        (72, "1.000,4,pass", "failure", "1 too old: unit/group"),
        (71.9, "1.000,4,pass", "success", "All 5 heavy test runs passed within 72 h"),
        (-1, "1.000,4,pass", "failure", "1 run in the future: unit/group"),
        (1, "missing", "failure", "1 not in the file: unit/group"),
        (1, f"1.000,4,fail,{in_hours(2)}", "success", "passed within 72 h, 1 ignored"),
        (1, f"1.000,4,fail,{in_hours(-1)}", "failure", "0 ignored, 1 failed: unit/group"),
        (1, f"1.000,4,pass,{in_hours(24 * 31)}", "failure", "1 ignored for over 30 days: unit/group"),
    ],
    ids=[
        *("fresh", "failed", "never-ran", "72-hours", "just-below-72-hours", "future", "missing"),
        *("ignored", "ignored-until-an-hour-ago", "ignored-for-too-long"),
    ],
)
def test_the_gate_with_the_real_check_on_a_real_commit(
    tmp_path: Path, hours: float, row: str | None, state: str, text: str
) -> None:
    """The gate, the committed `scripts/heavy_results_check.py` and a repository whose commit holds the result file."""
    source = Repository(tmp_path / "DFXswiss" / "agent.git", tmp_path)
    run_at = f"{datetime.now(UTC) - timedelta(hours=hours):%Y-%m-%dT%H:%M:%SZ}"
    fresh = in_hours(-1)
    source.rows = dict.fromkeys(ROWS, f"{fresh},1.000,4,pass")
    if row == "missing":
        del source.rows[GROUP]
    elif row is not None:
        source.rows[GROUP] = row if row == "0,0,," else f"{run_at},{row}"
    head = source.commit()
    runs, jobs = green_runs(head)
    scripts = tmp_path / "scripts"
    shutil.copytree(ROOT / "scripts", scripts)
    (scripts / "response_times_check.py").write_text(FAKE_CHECK, encoding="utf-8")
    run = run_release_gate(
        tmp_path / "gate",
        pulls=[release_pull(head={"sha": head, "ref": "staging", "repo": {"full_name": REPO}})],
        runs=runs,
        jobs=jobs,
        comments=passing_records(head),
        scripts=scripts,
        server=tmp_path.as_uri(),
    )
    assert text in run.description(HEAVY_CONTEXT, head)
    assert run.final(HEAVY_CONTEXT, head) == state
    assert run.final(head=head) == state


def sparse_checkout(into: Path) -> Path:
    """What the gate's checkout step leaves in the workspace: the paths of its `sparse-checkout` and nothing else."""
    checkout, _step = workflows()["platform-release-gate.yml"]["jobs"]["gate"]["steps"]
    for entry in checkout["with"]["sparse-checkout"].split():
        path = entry.strip("/")
        if entry.endswith("/"):
            shutil.copytree(ROOT / path, into / path, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            (into / path).parent.mkdir(parents=True)
            shutil.copy(ROOT / path, into / path)
    return into / "scripts"


@pytest.mark.parametrize(
    ("row", "state", "text"),
    [
        (f"3.0,{in_hours(-1)},", "success", "All 1 routes measured within 72 h, 0 ignored; 0 over maximum"),
        (f"3.0,{in_hours(-73)},", "failure", "Response times: 0 over maximum; 0 ignored, 1 too old; "),
        (f"0,0,{in_hours(2)}", "success", "0 of 1 routes measured within 72 h, 1 ignored; 0 over maximum"),
    ],
    ids=["fresh", "too-old", "ignored"],
)
def test_the_gate_with_both_real_checks_from_its_own_checkout(tmp_path: Path, row: str, state: str, text: str) -> None:
    """Both committed checks run from only the files the workflow checks out, on a commit that holds both lists."""
    source = Repository(tmp_path / "DFXswiss" / "agent.git", tmp_path)
    source.rows = dict.fromkeys(ROWS, f"{in_hours(-1)},1.000,4,pass")
    table = (
        "| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n| GET | `/a` | anon | plain | not measured |\n"
    )
    source.write(f"{response_check.times.ROUTES}/GET_a.md", table)
    source.write(
        "docs/platform/measurements/response-times.csv",
        f"endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\nGET /a,{row},500,\n",
    )
    head = source.commit()
    runs, jobs = green_runs(head)
    run = run_release_gate(
        tmp_path / "gate",
        pulls=[release_pull(head={"sha": head, "ref": "staging", "repo": {"full_name": REPO}})],
        runs=runs,
        jobs=jobs,
        comments=passing_records(head),
        scripts=sparse_checkout(tmp_path / "workspace"),
        server=tmp_path.as_uri(),
    )
    assert run.final(HEAVY_CONTEXT, head) == "success"
    assert text in run.description(RESPONSE_CONTEXT, head)
    assert run.final(RESPONSE_CONTEXT, head) == state
    assert run.final(head=head) == state


# --- what starts the gate --------------------------------------------------------------------------------------------


def test_the_gate_holds_no_right_to_start_a_workflow() -> None:
    """The gate reads runs (`actions: read`) and can dispatch nothing, so it can start no heavy suite."""
    data = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    assert data["permissions"]["actions"] == "read"
    assert "permissions" not in data["jobs"]["gate"]
    assert "/dispatches" not in GATE.read_text(encoding="utf-8")


def test_the_limit_is_exactly_72_hours() -> None:
    """Neither the definition nor the gate holds a reserve before the 72 hours end."""
    definition = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))
    assert {key for key in definition if key.endswith(("_hours", "_minutes"))} == {"max_age_hours"}
    assert definition["max_age_hours"] == 72
    assert "\nMAX_AGE_HOURS = 72\n" in (ROOT / "scripts" / "response_times_check.py").read_text(encoding="utf-8")
    assert "datetime" not in committed_script()


def test_a_rerun_of_a_light_check_on_a_passed_head_holds_the_gate_pending(tmp_path: Path) -> None:
    """A run of the gate on a head that passed shows `pending` while a light check runs again, since GitHub deletes no
    status and the older `success` must not stand, and `failure` once it failed."""
    runs, jobs = green_runs()
    passed = _existing(run_release_gate(tmp_path / "passed", runs=runs, jobs=jobs))
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None, "run_attempt": 2})
    run = run_release_gate(tmp_path / "running", runs=runs, jobs=jobs, existing=passed)
    assert run.final() == "pending"
    assert run.description() == "5 of 6 passed; running: platform-static"
    runs["platform-static.yml"][0].update({"status": "completed", "conclusion": "failure"})
    run = run_release_gate(tmp_path / "failed", runs=runs, jobs=jobs)
    assert run.final() == "failure"


@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_a_suite_that_is_not_started_is_pending_never_failure(tmp_path: Path, workflow: str) -> None:
    """A light check without a run on the release head stays `pending`, never `failure`, until it runs there; the gate
    starts none."""
    runs, jobs = green_runs()
    runs[workflow] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.dispatches == []
    context = SUITE_CONTEXTS[workflow]
    assert run.final(context) == "pending"
    assert run.description(context) == NOT_STARTED_TEXT
    assert run.link(context) == f"https://github.com/DFXswiss/agent/actions/workflows/{workflow}"
    assert run.final() == "pending"
    assert run.description() == f"5 of 6 passed; waiting for: {LIGHT[workflow]}"


@pytest.mark.parametrize("status", ["queued", "waiting", "requested", "pending"])
@pytest.mark.parametrize("attempt", [1, 3])
def test_a_queued_suite_waits_and_does_not_run(tmp_path: Path, status: str, attempt: int) -> None:
    """ADR-3794: a run GitHub has not begun is named as waiting, and the head gets the `pending` of something that
    waits."""
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": status, "conclusion": None, "run_attempt": attempt})
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    context = SUITE_CONTEXTS["platform-static.yml"]
    assert run.final(context) == "pending"
    assert run.description(context) == f"queued (attempt {attempt})"
    assert run.link(context) == "https://github.com/DFXswiss/agent/actions/runs/1001"
    assert run.final() == "pending"
    assert run.description() == "5 of 6 passed; waiting for: platform-static"


@pytest.mark.parametrize("attempt", [1, 3])
def test_a_running_suite_is_pending(tmp_path: Path, attempt: int) -> None:
    """The case of DFXswiss/agent#1079: suites started by hand and still running are `pending`, not `failure`."""
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None, "run_attempt": attempt})
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    context = SUITE_CONTEXTS["platform-static.yml"]
    assert run.final(context) == "pending"
    assert run.description(context) == f"running (attempt {attempt})"
    assert run.link(context) == "https://github.com/DFXswiss/agent/actions/runs/1001"
    # nothing waits: `pending` is GitHub's symbol of waiting, so the status is missing, which holds the merge as well
    assert run.statuses == []
    assert "no status is posted" in run.output


def test_the_overall_status_names_what_waits_apart_from_what_runs(tmp_path: Path) -> None:
    """ADR-3794: `pending` stands only where something waits; a light check that runs is named as running."""
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None})
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=passing_records()[1:])
    assert run.final() == "pending"
    assert run.description() == "4 of 6 passed; waiting for: release review; running: platform-static"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required"])
@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_a_newest_run_that_did_not_succeed_fails(tmp_path: Path, workflow: str, conclusion: str) -> None:
    runs, jobs = green_runs()
    runs[workflow][0]["conclusion"] = conclusion
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    context = SUITE_CONTEXTS[workflow]
    assert run.final(context) == "failure"
    assert run.description(context) == f"failed: {conclusion}; start a new run by hand"
    assert run.final() == "failure"
    assert run.description() == f"{LIGHT[workflow]}: failed: {conclusion}; start a new run by hand"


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


@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_the_jobs_of_a_light_run_are_the_jobs_of_its_workflow(workflow: str) -> None:
    """`JOBS` of a light workflow holds every job of the workflow by the name the jobs API gives it (`name`, else the
    key): the gate judges every one of them, so the model must not leave a part out."""
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
    assert sorted(JOBS[workflow]) == sorted(str(job.get("name", key)) for key, job in jobs.items())


PARTS = ("earlier results", "platform tests", "web checks and release build")
"""The jobs of platform-pr-check that run before its job `check`."""


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_a_staging_run_of_the_light_check_whose_parts_decided_they_are_not_needed_passes(
    tmp_path: Path, event: str
) -> None:
    """A push run on staging (or a dispatch on staging) of platform-pr-check: `web checks and release build` decides in
    its second step that the run does not need its work and ends `success`, so all four jobs are `success` and the
    gate passes the light item and the head."""
    runs, jobs = green_runs()
    run_id = runs["platform-pr-check.yml"][0]["id"]
    runs["platform-pr-check.yml"] = [{**run_of(run_id, "success", event), "head_branch": "staging"}]
    jobs[str(run_id)] = [{"name": job, "conclusion": "success"} for job in JOBS["platform-pr-check.yml"]]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.rows()[LIGHT["platform-pr-check.yml"]]["state"] == "success"
    assert run.final() == "success"


@pytest.mark.parametrize("conclusion", ["skipped", "failure", "cancelled"])
@pytest.mark.parametrize("part", PARTS)
def test_a_light_run_with_a_part_skipped_or_failed_fails_the_gate(tmp_path: Path, part: str, conclusion: str) -> None:
    """A part that stands skipped (a job condition that leaves it out of a staging run) or failed fails the light item
    and the head, even when the run itself and its job `check` concluded `success`: the gate judges every job."""
    runs, jobs = green_runs()
    run_jobs = jobs[str(runs["platform-pr-check.yml"][0]["id"])]
    next(job for job in run_jobs if job["name"] == part)["conclusion"] = conclusion
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.rows()[LIGHT["platform-pr-check.yml"]]["state"] == "failure"
    assert run.final() == "failure"


@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_a_suite_run_of_an_older_head_does_not_count(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    runs[workflow][0]["head_sha"] = OLDER
    assert run_release_gate(tmp_path, runs=runs, jobs=jobs).final(SUITE_CONTEXTS[workflow]) == "pending"
    run = run_release_gate(tmp_path / "x", runs=runs, jobs=jobs, unfiltered=True)
    assert run.final(SUITE_CONTEXTS[workflow]) == "pending"


def test_the_newest_run_decides_not_an_older_green_one(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"].append(run_of(2000, "failure", "workflow_dispatch"))
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["platform-static.yml"]) == "failure"
    assert run.link(SUITE_CONTEXTS["platform-static.yml"]).endswith("/runs/2000")


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_a_rerun_of_the_newest_failed_run_is_pending_not_the_older_green_one(tmp_path: Path, status: str) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"].append(run_of(2000, None, "workflow_dispatch", status=status, attempt=2))
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["platform-static.yml"]) == "pending"
    said = "queued" if status == "queued" else "running"
    assert run.description(SUITE_CONTEXTS["platform-static.yml"]) == f"{said} (attempt 2)"


COMPARISON = "platform-runner storage comparison"


def test_a_storage_comparison_is_no_run_of_the_suite(tmp_path: Path) -> None:
    """A manual run with the input `storage_comparison` carries its own title. The gate reads no run of a heavy suite
    (ADR-2559), so a comparison neither fails nor holds it, and never passes it without results."""
    workflow = yaml.safe_load((WORKFLOWS / "platform-runner.yml").read_text(encoding="utf-8"))
    named = f"${{{{ inputs.storage_comparison && '{COMPARISON}' || 'platform-runner' }}}}"
    assert workflow["run-name"] == named
    assert "platform-runner" not in committed_script()
    runs, jobs = green_runs()
    for conclusion in ("success", "failure"):
        ended = {**run_of(2000, conclusion, "workflow_dispatch"), "display_title": COMPARISON}
        given = {**runs, "platform-runner.yml": [ended]}
        assert run_release_gate(tmp_path / conclusion, runs=given, jobs=jobs).final() == "success"
        red = run_release_gate(tmp_path / f"{conclusion}-red", runs=given, jobs=jobs, heavy=heavy_failed())
        assert red.final() == "failure"


def test_a_newer_green_run_after_a_failed_one_passes(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"].insert(0, run_of(900, "failure", "workflow_dispatch"))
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
    runs["platform-static.yml"][0]["conclusion"] = "failure"
    runs["platform-static.yml"].append(run_of(3000, "success", event, repo=repo))
    jobs["3000"] = [{"name": "fake", "conclusion": "success"}]
    assert run_release_gate(tmp_path, runs=runs, jobs=jobs).final(SUITE_CONTEXTS["platform-static.yml"]) == "failure"
    runs["platform-static.yml"] = [run_of(3000, "success", event, repo=repo)]
    run = run_release_gate(tmp_path / "only", runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["platform-static.yml"]) == "pending"


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure", None])
@pytest.mark.parametrize("position", [0, -1])
@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_a_job_that_did_not_succeed_fails_a_green_run(
    tmp_path: Path, workflow: str, conclusion: str | None, position: int
) -> None:
    runs, jobs = green_runs()
    jobs[str(runs[workflow][0]["id"])][position]["conclusion"] = conclusion
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS[workflow]) == "failure"
    assert run.description(SUITE_CONTEXTS[workflow]) == f"failed: {conclusion}; start a new run by hand"


@pytest.mark.parametrize("workflow", sorted(LIGHT))
def test_a_run_without_jobs_fails(tmp_path: Path, workflow: str) -> None:
    runs, jobs = green_runs()
    jobs[str(runs[workflow][0]["id"])] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS[workflow]) == "failure"
    assert run.description(SUITE_CONTEXTS[workflow]) == "failed: no job; start a new run by hand"


# --- the job summary -------------------------------------------------------------------------------------------------


def test_every_job_that_did_not_pass_is_listed_with_its_log(tmp_path: Path) -> None:
    """The summary is the diagnosis: all jobs not passed of every check, not only the first, each with its log."""
    runs, jobs = green_runs()
    for run_ in (runs["platform-static.yml"][0], runs["platform-pr-check.yml"][0]):
        run_["conclusion"] = "failure"
    jobs["1001"] = [
        {"name": "static", "conclusion": "failure", "html_url": "https://x/job/1"},
        {"name": "another", "conclusion": "timed_out", "html_url": "https://x/job/2"},
        {"name": "passed job", "conclusion": "success", "html_url": "https://x/job/3"},
    ]
    jobs["1002"] = [{"name": "check", "conclusion": "cancelled", "html_url": "https://x/job/4"}]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert "### Jobs that did not pass" in run.summary
    assert "- platform-static: `static` failure - [log](https://x/job/1)" in run.summary
    assert "- platform-static: `another` timed_out - [log](https://x/job/2)" in run.summary
    assert "- platform-pr-check: `check` cancelled - [log](https://x/job/4)" in run.summary
    assert "passed job" not in run.summary


def test_a_job_without_a_link_shows_no_link_and_a_backtick_ends_no_code_span(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"][0]["conclusion"] = "failure"
    jobs["1001"] = [{"name": "static `1/4`", "conclusion": "failure"}]
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert "- platform-static: `static '1/4'` failure\n" in run.summary
    assert run.final() == "failure"


def test_without_a_summary_file_the_summary_goes_to_the_log(tmp_path: Path) -> None:
    """A run outside GitHub (no GITHUB_STEP_SUMMARY): the same verdict and status, the summary in the log."""
    with_file = run_release_gate(tmp_path / "file")
    run = run_release_gate(tmp_path / "none", summary_path=None)
    assert run.summary == ""
    assert [(s["state"], s["description"]) for s in run.statuses] == [
        (s["state"], s["description"]) for s in with_file.statuses
    ]
    assert "| platform-static | light check | ✅ success | passed (attempt 1) |" in run.output


def test_a_summary_that_cannot_be_written_never_breaks_the_gate(tmp_path: Path) -> None:
    """The summary file is a directory: the write fails, the run says so, still judges, posts and ends green."""
    (tmp_path / "blocked").mkdir(parents=True)
    run = run_release_gate(tmp_path, summary_path=str(tmp_path / "blocked"))
    assert run.final() == "success"
    assert "release gate: the job summary was not written:" in run.output


# --- the overall status ---------------------------------------------------------------------------------------------


def test_the_overall_status_is_failure_when_any_item_fails_even_with_others_pending(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"] = []
    runs["platform-pr-check.yml"][0]["conclusion"] = "cancelled"
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=[])
    assert run.final() == "failure"
    assert run.final(SUITE_CONTEXTS["platform-static.yml"]) == "pending"
    assert run.final(RECORD_CONTEXTS["release-review"]) == "pending"


def test_the_overall_status_is_pending_while_anything_is_open(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"] = []
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs, comments=[])
    assert run.final() == "pending"
    waiting = "platform-static, release review, Cloudflare security review"
    assert run.description() == f"3 of 6 passed; waiting for: {waiting}"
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
    runs["platform-static.yml"] = []
    third = run_release_gate(tmp_path / "changed", existing=existing, runs=runs, jobs=jobs)
    assert {status["context"] for status in third.statuses} == {CONTEXT}
    assert third.rows()["platform-static"]["state"] == "pending"


def _existing(run: Run) -> list[dict[str, str]]:
    return [{"sha": HEAD, **{k: v for k, v in status.items() if k != "path"}} for status in run.statuses]


def _stale(context: str) -> list[dict[str, str]]:
    return [{"sha": HEAD, "context": context, "state": "pending", "description": "old", "target_url": "x"}]


def test_a_former_item_status_with_another_link_is_posted_even_with_the_same_text(tmp_path: Path) -> None:
    """The link of a former item status is compared too, so it never keeps a link that no longer decides."""
    context = RECORD_CONTEXTS["release-review"]
    stale = [{**_stale(context)[0], "description": "not recorded yet"}]
    run = run_release_gate(tmp_path, comments=passing_records()[1:], existing=stale)
    posted = [status for status in run.statuses if status["context"] == context]
    assert [(status["description"], status["target_url"]) for status in posted] == [
        ("not recorded yet", "https://github.com/DFXswiss/agent/pull/7")
    ]


def test_a_newer_running_run_gets_the_link_of_its_item(tmp_path: Path) -> None:
    runs, jobs = green_runs()
    runs["platform-static.yml"].append(run_of(2000, None, "workflow_dispatch", status="in_progress"))
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.link(SUITE_CONTEXTS["platform-static.yml"]) == "https://github.com/DFXswiss/agent/actions/runs/2000"


def test_a_changed_detail_moves_the_overall_link_to_the_run_that_shows_it(tmp_path: Path) -> None:
    """The attempt of a running check changes while the overall text stays: the overall status is posted again with
    the new digest, so its link opens the run whose summary shows the newer attempt."""
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None})
    first = run_release_gate(tmp_path / "first", runs=runs, jobs=jobs, comments=[])
    runs["platform-static.yml"][0]["run_attempt"] = 2
    known = _existing(first)
    later = run_release_gate(
        tmp_path / "later", runs=runs, jobs=jobs, comments=[], existing=known, run_url=RUN_URL + "0"
    )
    assert later.description() == first.description()
    assert [status["context"] for status in later.statuses] == [CONTEXT]
    assert later.status_link().startswith(RUN_URL + "0#gate-")
    assert later.description(SUITE_CONTEXTS["platform-static.yml"]) == "running (attempt 2)"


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
        "/actions/workflows/platform-pr-check.yml/runs",
        "/actions/runs/1001/jobs",
        "/issues/7/comments",
        "/collaborators/",
        "/status?per_page=100",
    ],
)
def test_a_read_error_sets_the_overall_status_pending_and_ends_red(tmp_path: Path, path: str) -> None:
    run = run_release_gate(tmp_path, fail=[path], expect="red")
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; re-run this check"


def test_a_read_error_of_the_pull_request_sets_pending(tmp_path: Path) -> None:
    """The commit is known from the event, so the run stops the hub's merge without reading anything."""
    run = run_release_gate(tmp_path, fail=["/pulls/7"], expect="red")
    assert run.final() == "pending"
    assert run.description() == "could not judge this head; re-run this check"


# --- the jobs listing and transient errors of GitHub ----------------------------------------------------------------

JOBS_OF_TEST = "/actions/runs/1001/jobs"
"""The jobs listing of the green run of `platform-static.yml` in `green_runs()`."""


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
    """97 jobs (the run of the defect) are four pages of 30: a job that did not pass on the first or
    the last page fails the suite."""
    runs, jobs = green_runs()
    jobs["1001"] = [{"name": f"job {number}", "conclusion": "success"} for number in range(97)]
    if failed is not None:
        jobs["1001"][failed]["conclusion"] = "failure"
    run = run_release_gate(tmp_path, runs=runs, jobs=jobs)
    assert run.final(SUITE_CONTEXTS["platform-static.yml"]) == final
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
    assert run.description() == "could not judge this head; re-run this check"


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
    # the gate reads no file through the API; the check fetches the head itself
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


def test_no_workflow_starts_a_heavy_suite_by_itself() -> None:
    """ADR-2559: a heavy suite has no trigger besides a person's start and the call of a workflow that itself starts
    only by hand, and no workflow dispatches one."""
    definition = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))
    suites = {suite["workflow"] for suite in definition["suites"]}
    everything = workflows()
    for name in suites:
        assert set(triggers(everything[name])) == {"workflow_dispatch", "workflow_call"}, name
    callers = {
        name
        for name, data in everything.items()
        for job in data["jobs"].values()
        if str(job.get("uses") or "").rpartition("/")[2] in suites
    }
    assert callers == {"heavy-results.yml", "platform-runner.yml"}
    assert set(triggers(everything["heavy-results.yml"])) == {"workflow_dispatch"}
    for path in WORKFLOWS.glob("*.y*ml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.lstrip().startswith("#") and re.search(r"workflow run|/dispatches", line):
                assert not [name for name in (*suites, "heavy-results.yml") if name in line], (path.name, line)


def test_the_gate_covers_every_light_workflow() -> None:
    light = {
        name
        for name, data in workflows().items()
        if set((triggers(data).get("push") or {}).get("branches") or []) == {"develop", "staging", "main"}
    }
    assert set(script_constant("LIGHT")) == light


SUITE_FILES = ("test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml")
"""The heavy suites with jobs that share artifacts; `heavy-results.yml` calls them in one run."""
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
    """Every download of a heavy suite that would also take an artifact another heavy suite uploads: in a run of
    `heavy-results.yml` all called suites share the run's artifacts (Review 1 of #1498, finding 1)."""
    import fnmatch  # noqa: PLC0415

    uploads: dict[str, set[str]] = {}
    for name in (*SUITE_FILES, *ARTIFACT_OWNERS):
        owner = ARTIFACT_OWNERS.get(name, name)
        names = {
            _template(str(entry.get("name") or "artifact"))
            for entry in _artifact_steps(all_workflows[name], "upload-artifact")
        }
        uploads.setdefault(owner, set()).update(names)
    found: list[str] = []
    for name in SUITE_FILES:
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
    """The pattern platform-runner's `combine` had before: it takes test.yml's `coverage-legacy-<n>` in a run of
    `heavy-results.yml`, whose `.coverage.shard<n>` overwrite the platform shards' files."""
    all_workflows = workflows()
    for step in all_workflows["platform-runner.yml"]["jobs"]["combine"]["steps"]:
        if str(step.get("uses") or "").startswith("actions/download-artifact@"):
            step["with"]["pattern"] = "coverage-*"
    found = artifact_collisions(all_workflows)
    assert "platform-runner.yml: coverage-* takes coverage-legacy-1 of test.yml" in found


def test_the_gate_starts_no_workflow_and_checks_out_only_its_own_script() -> None:
    """The one checkout takes `scripts/` and the reader of the route files of the commit of the workflow file, without
    credentials, never the head."""
    data = workflows()["platform-release-gate.yml"]
    [job] = data["jobs"].values()
    checkout, step = job["steps"]
    assert set(checkout) == {"uses", "with"}
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {
        "ref": "${{ github.workflow_sha }}",
        "sparse-checkout": "/scripts/\n/tests/platform/hub_call_inventory.py\n",
        "sparse-checkout-cone-mode": False,
        "persist-credentials": False,
    }
    assert set(step) == {"name", "shell", "env", "run"}
    assert step["env"]["SCRIPTS"] == "${{ github.workspace }}/scripts"
    assert "uses" not in job
    script = committed_script()
    for forbidden in ("workflow run", "rerun", "checkout", "${{", "/cancel"):
        assert forbidden not in script, forbidden
    # no Actions write: the gate starts no suite
    assert data["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    assert "/dispatches" not in script
    assert step_env()["RUN_ID"] == "${{ github.run_id }}"


CHECK_FILE = "platform-heavy-results-check.yml"


def test_only_a_person_starts_the_check_of_develop_to_staging() -> None:
    """No event, no schedule and no other workflow starts it, and it runs nothing of the head."""
    data = workflows()[CHECK_FILE]
    assert triggers(data) == {"workflow_dispatch": None}
    assert data["name"] == STAGING_CONTEXT
    assert data["permissions"] == {"contents": "read"}
    [(ident, job)] = data["jobs"].items()
    assert ident == "check"
    assert job["name"] not in {STAGING_CONTEXT, "check"}
    assert (CHECK_FILE, ident) == dispatch_status.RESULTS_CHECK
    assert job["permissions"] == dispatch_status.RESULTS_CHECK_PERMISSIONS
    first, checkout, last, closing = job["steps"]
    assert first["if"] == "github.ref != 'refs/heads/develop'"
    assert first["run"].rstrip().endswith("exit 1")
    assert checkout["with"]["ref"] == "${{ github.workflow_sha }}"
    assert checkout["with"]["persist-credentials"] is False
    assert 'base=staging&head=${REPO%%/*}:develop"' in last["run"]
    assert last["id"] == "judge"
    outputs = "steps.judge.outputs.head != '' && steps.judge.outputs.posted != 'yes'"
    assert closing["if"] == f"(failure() || cancelled()) && {outputs}"
    assert "${{" not in last["run"] + closing["run"]
    for path in WORKFLOWS.glob("*.y*ml"):
        code = [line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]
        assert path.name == CHECK_FILE or not [line for line in code if CHECK_FILE in line], path.name


CHECK_GH = r"""
import json, os, subprocess, sys
args = sys.argv[1:]
standing = any("/status?" in arg for arg in args)
kind = "post" if "-X" in args else "read" if standing else "pulls"
with open(os.environ["FAKE_LOG"] + "." + kind, "a+") as tries:
    tries.write("x")
    tries.seek(0)
    if len(tries.read()) <= json.loads(os.environ.get("FAKE_FAILS", "{}")).get(kind, 0):
        sys.exit("gh: HTTP 502")
if "-X" not in args:
    file = os.environ["FAKE_STANDING" if standing else "FAKE_PULLS"]
    sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1], file]).returncode)
with open(os.environ["FAKE_LOG"], "a") as log:
    fields = [args[i + 1] for i, arg in enumerate(args) if arg == "-f"]
    log.write(json.dumps([args[args.index("-X") + 2], *fields]) + "\n")
"""


def _manual_check(
    tmp_path: Path, run: str, heavy: dict[str, Any] | None, earlier: str | None, fails: dict[str, int] | None = None
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    """Run the script `run` of the manual check where the check of the results says `heavy` and `earlier` stands on the
    head (None: no read of its statuses succeeds); `fails` lets the first reads of the statuses or posts fail."""
    fork = staging_pull(head={"sha": HEAD, "ref": "develop", "repo": {"full_name": "someone/agent"}})
    gone = staging_pull(head={"sha": HEAD, "ref": "develop", "repo": None})
    pulls = [fork, gone, *([staging_pull()] if heavy else [])]
    (tmp_path / "pulls.json").write_text(json.dumps(pulls), encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "heavy_results_check.py").write_text(FAKE_CHECK, encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps({"heavy_results_check.py": heavy}), encoding="utf-8")
    (tmp_path / "bin").mkdir()
    for name, text in (("gh", f"#!{sys.executable}\n{CHECK_GH}"), ("sleep", "#!/bin/sh\nexit 0\n")):
        (tmp_path / "bin" / name).write_text(text, encoding="utf-8")
        (tmp_path / "bin" / name).chmod(0o755)
    env = {
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_STATE": str(tmp_path / "state.json"),
        "FAKE_CALLS": str(tmp_path / "calls"),
        "FAKE_LOG": str(tmp_path / "log"),
        "FAKE_PULLS": str(tmp_path / "pulls.json"),
        "FAKE_STANDING": str(tmp_path / "standing.json"),
        "FAKE_FAILS": json.dumps(fails or {}),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "REPO": REPO,
        "SERVER": "https://github.com",
        "RUN_URL": RUN_URL,
    }
    if earlier:
        standing = [{"context": STAGING_CONTEXT, "state": earlier}, {"context": "release gate", "state": "failure"}]
        (tmp_path / "standing.json").write_text(json.dumps({"statuses": standing}), encoding="utf-8")
    return subprocess.run(["bash", "-c", run], cwd=tmp_path, env=env, capture_output=True, text=True, check=False), env


@pytest.mark.parametrize(
    ("fails", "posted", "said"),
    [
        ({"read": 2}, ["pending", "success"], None),
        ({"read": 3}, ["success"], f"::warning::the statuses of {OTHER} were not read"),
        ({"post": 2}, ["pending", "success"], None),
        ({"post": 3}, ["success"], "::warning::GitHub did not take the status pending"),
        ({"post": 5}, ["success"], "::warning::GitHub did not take the status pending"),
        ({"post": 6}, [], f"::error::the verdict success was not posted on {OTHER}"),
    ],
)
def test_a_read_or_a_post_that_fails_is_tried_three_times_and_then_told(
    tmp_path: Path, fails: dict[str, int], posted: list[str], said: str | None
) -> None:
    """ADR-3794 point 6. Red before: one failed read passed in silence, and a failed `pending` counted as posted. The
    head is judged once in every case."""
    run = workflows()[CHECK_FILE]["jobs"]["check"]["steps"][2]["run"]
    done, _env = _manual_check(tmp_path, run, heavy_passed(), "failure", fails)
    log = tmp_path / "log"
    posts = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    assert [post[1] for post in posts] == [f"state={state}" for state in posted]
    assert (done.returncode == 0) is bool(posted), done.stderr
    told = [line for line in done.stdout.splitlines() if line.startswith("::")]
    assert told[-1].startswith(said) if said else not told, told
    assert done.stdout.count("posted ") == len(posted) + done.stdout.count("not posted ")
    assert len((tmp_path / "calls").read_text(encoding="utf-8").splitlines()) == 1
    assert ("posted=yes" in (tmp_path / "output").read_text(encoding="utf-8")) is bool(posted)


@pytest.mark.parametrize("earlier", [None, "pending", "success", "failure"])
@pytest.mark.parametrize(
    ("heavy", "state"),
    [
        (heavy_passed(), "success"),
        (heavy_failed(), "failure"),
        (UNREAD, "error"),
        ({**heavy_failed(), "code": 0}, "error"),
        ({"code": 1, "verdict": None}, "error"),
        ({**heavy_passed(), "sleep": 60}, "error"),
        (None, None),
    ],
    ids=["green", "red", "unread", "contradiction", "broken", "too-slow", "no-pull-request"],
)
def test_the_manual_check_posts_its_verdict_on_the_head_of_develop_to_staging(
    tmp_path: Path, heavy: dict[str, Any] | None, state: str | None, earlier: str | None
) -> None:
    """It posts its verdict, and `pending` before it only over an earlier verdict (ADR-3794); a read of the statuses
    that fails (`earlier` None) stops nothing. The pull request of a fork whose branch is named develop as well is never
    the release pull request."""
    job = workflows()[CHECK_FILE]["jobs"]["check"]
    run = job["steps"][2]["run"]
    [limit] = re.findall(r"^timeout (\d+) python3 ", run, re.MULTILINE)
    assert int(limit) + 30 <= 60 * job["timeout-minutes"]
    if heavy and "sleep" in heavy:
        run = run.replace(f"timeout {limit} ", "timeout 1 ")
    done, env = _manual_check(tmp_path, run, heavy, earlier)
    assert (done.returncode == 0) is (state == "success"), done.stderr
    if heavy is None:
        assert not (tmp_path / "log").exists()
        assert "there is no open release pull request develop -> staging" in done.stdout
        assert not (tmp_path / "output").exists()  # so the last step has no head to post on
        return
    assert (tmp_path / "output").read_text(encoding="utf-8") == f"head={OTHER}\nposted=yes\n"
    judged = heavy["verdict"] is not None and "sleep" not in heavy
    message = (
        heavy["verdict"]["message"] if judged else f"this head could not be judged; start the {STAGING_CONTEXT} again"
    )
    posts = [json.loads(line) for line in (tmp_path / "log").read_text(encoding="utf-8").splitlines()]
    said = [(state, message)]
    if earlier in ("success", "failure"):
        said.insert(0, ("pending", "judged again; the earlier verdict no longer counts"))
    assert posts == [
        [
            f"repos/{REPO}/statuses/{OTHER}",
            f"state={posted}",
            f"context={STAGING_CONTEXT}",
            f"description={text}",
            f"target_url={RUN_URL}",
        ]
        for posted, text in said
    ]
    [call] = [json.loads(line) for line in (tmp_path / "calls").read_text(encoding="utf-8").splitlines()]
    assert call[:5] == ["heavy_results_check.py", "--commit", OTHER, "--url", "https://github.com/DFXswiss/agent.git"]
    # a run cut off between its two outputs says so itself, so an earlier green never stands for it (ADR-3794)
    (tmp_path / "log").unlink()
    closing = job["steps"][3]["run"]
    subprocess.run(["bash", "-e", "-c", closing], cwd=tmp_path, env={**env, "HEAD": OTHER}, check=True)
    [cut] = [json.loads(line) for line in (tmp_path / "log").read_text(encoding="utf-8").splitlines()]
    assert cut == [
        f"repos/{REPO}/statuses/{OTHER}",
        "state=error",
        f"context={STAGING_CONTEXT}",
        "description=ended without a verdict; start the heavy results check again",
        f"target_url={RUN_URL}",
    ]


LIGHT_STATUS_JOBS = set(dispatch_status.LIGHT_CONTEXTS)
"""The light jobs that post a status: the job of each light context, with its result (ADR-2111)."""
STATUS_JOBS = (
    LIGHT_STATUS_JOBS
    | {("heavy-results.yml", Path(name).stem) for name in SUITE_FILES}
    | {(name, job) for name, jobs in dispatch_status.HEAVY_STEPS.items() for job in jobs}
    | set(dispatch_status.CALLERS)
)
"""The jobs that may write commit statuses besides the release gate: the commit statuses of dispatched runs (ADR-2111),
each job with exactly the rights `dispatch_status` names, its steps pinned by tests/platform/dispatch_status.py; the
gate `ci-after-review-1.yml` holds the right at the workflow level for the `error` of a dispatch GitHub refused; the
release source check (`dispatch_status.RELEASE_SOURCE`) holds it with `pull-requests: read` for the status of a
dispatched run and of a head it does not judge, and so does the heavy results check of develop -> staging
(`dispatch_status.RESULTS_CHECK`) for its verdict."""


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
                    # the release source check also reads the pull request's facts (two of its steps post its status)
                    assert scope == dispatch_status.RELEASE_SOURCE_PERMISSIONS, (name, job_name)
                    continue
                if (name, job_name) == dispatch_status.DEVELOP_OPEN:
                    # the release automation posts the light checks of a head of develop as open (ADR-957, addendum)
                    assert scope == dispatch_status.DEVELOP_OPEN_PERMISSIONS, (name, job_name)
                    continue
                if (name, job_name) == dispatch_status.RESULTS_CHECK:
                    # the check of develop -> staging finds the head of that pull request and posts its verdict there
                    assert scope == dispatch_status.RESULTS_CHECK_PERMISSIONS, (name, job_name)
                    continue
                if (name, job_name) == ("platform-pr-check.yml", dispatch_status.BEGIN):
                    # it posts no result and only takes an earlier one off when a run repeats it (ADR-3794)
                    assert scope == dispatch_status.BEGIN_PERMISSIONS
                    continue
                assert (name, job_name) in STATUS_JOBS, (name, job_name)
                # a light job also reads its own run for the description of its status (ADR-2111, amendment)
                light = (name, job_name) in LIGHT_STATUS_JOBS
                # a job that asks for the branch's pull request, or calls a suite that does (ADR-3794)
                asks = job_name in dispatch_status.BRANCH_JOBS.get(name, ()) or "uses" in job
                heavy = dispatch_status.BRANCH_PERMISSIONS if asks else dispatch_status.PERMISSIONS
                wanted = dispatch_status.LIGHT_PERMISSIONS if light else heavy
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


def test_only_the_release_pull_request_itself_starts_the_gate() -> None:
    """An ordinary check (owner's order of 2026-12-26): the release pull request is opened, reopened or gets a commit,
    and GitHub's own re-run; since the owner's order of 2026-12-28 also the dispatch of the automation that opened it,
    on staging alone. No schedule, comment or other run starts it."""
    data = workflows()["platform-release-gate.yml"]
    on = triggers(data)
    assert set(on) == {"pull_request", "workflow_dispatch"}
    assert on["pull_request"] == {"branches": ["main"], "types": ["opened", "reopened", "synchronize"]}
    [(name, given)] = on["workflow_dispatch"]["inputs"].items()
    assert (name, given["required"], given["type"]) == ("pr", True, "string")
    assert normal(data["jobs"]["gate"]["if"]) == (
        "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/staging') || "
        "(github.event.pull_request.head.repo.full_name == github.repository && "
        "github.head_ref == 'staging' && github.base_ref == 'main')"
    )


def test_no_workflow_runs_on_a_schedule_and_only_the_release_automation_starts_the_gate() -> None:
    """Nothing takes the place of the gate's schedule; `test_auto_release_pr.py` runs the automation's one dispatch."""
    for name, data in workflows().items():
        assert "schedule" not in triggers(data), name
        if name not in ("platform-release-gate.yml", "auto-release-pr.yaml"):
            text = "\n".join(line for line in (WORKFLOWS / name).read_text("utf-8").splitlines() if "#" not in line)
            assert "platform-release-gate" not in text, name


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
    ("red-results-pass", '== "error" else "failure"', '== "error" else "success"'),
    ("unread-results-pass", '"pending" if verdict["verdict"] == "error"', '"success" if verdict["verdict"] == "error"'),
    ("broken-check-judged", "if done.returncode not in (0, 1, 2) or", "if False and"),
    (
        "slow-check-not-ended",
        "done.wait(timeout=left(done.args))",
        "done.wait()",
    ),
    (
        "hanging-call-not-ended",
        "check=True, capture_output=True, text=True, timeout=left(command)",
        "check=True, capture_output=True, text=True",
    ),
    ("no-time-to-close", "ends_at = STARTED + JUDGE_SECONDS + CLOSING_SECONDS", "ends_at = STARTED + JUDGE_SECONDS"),
    ("time-limit-not-named", "return OUT_OF_TIME.format(limit) if", "return NOT_JUDGED if"),
    ("no-time-to-publish", "    ends_at = STARTED + JUDGE_SECONDS\n", ""),
    ("commands-of-a-check-left", "os.killpg(process.pid, signal.SIGKILL)", "process.kill()"),
    (
        "commands-of-an-ended-check-left",
        "os.killpg(process.pid, signal.SIGKILL)",
        "process.poll() is None and os.killpg(process.pid, signal.SIGKILL)",
    ),
    ("no-time-kept", "ends_at = STARTED + JUDGE_SECONDS - PUBLISH_SECONDS", "ends_at = STARTED + JUDGE_SECONDS"),
    (
        "out-of-time-red",
        'the status is pending: {error}")\n        return',
        'the status is pending: {error}")\n        raise',
    ),
    ("newer-runs-of-one-page", "if len(runs) < NEWER_PAGE or", "if True or"),
    ("results-of-another-commit", '"--commit", head,', '"--commit", "HEAD",'),
    ("green-without-the-exit-code", "done.returncode == 0 and verdict", "verdict"),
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
    ("overall-success-early", "if left_open:", "if False:"),
    (
        "no-superseded-check-at-start",
        "        check_superseded(repo)\n        directory = ",
        "        directory = ",
    ),
    ("no-superseded-check-before-post", "if ordered:\n        check_superseded(repo)", "if False:\n        pass"),
    (
        "no-order-wait",
        "    wait_for_older(repo)\n        pull = release_pull(repo, number, head)",
        "    pull = release_pull(repo, number, head)",
    ),
    ("newest-commit-judged", '{**pull, "head": {**pull["head"], "sha": head}}', "pull"),
    ("closed-pull-judged", "if not is_open:", "if False:"),
    (
        "ignored-rows-not-named",
        'and (not passed or verdict.get("ignored")):',
        "and not passed:",
    ),
    (
        "passed-over-runs-read",
        'return run.get("conclusion") not in PASSED_OVER',
        "return True",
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
    ("failed-jobs-not-listed", "text, url, failed=not_passed(jobs))", "text, url)"),
    ("no-truncation", '"description": description[:LIMIT]', '"description": description'),
    ("error-no-pending", "post(repo, head, wanted, {}, ordered=False)", "pass"),
    ("oldest-run", 'run = max(runs, key=lambda entry: entry["id"])', 'run = min(runs, key=lambda entry: entry["id"])'),
    ("no-head-filter", 'run.get("head_sha") == head and ', ""),
    ("any-event", 'and run.get("event") in EVENTS', ""),
    ("any-repo", 'and (run.get("head_repository") or {}).get("full_name") == repo', ""),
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
    ("any-base", ' and (pull.get("base") or {}).get("ref") == "main"', ""),
    ("any-head-branch", 'if pull["head"].get("ref") != "staging" or', "if False and"),
    ("any-dispatched-pull", ' or found != (head, "staging", repo)', ""),
    ("closed-dispatched-pull", "if not is_open or found", "if found"),
    ("wrong-start-asks-for-a-re-run", "if isinstance(error, WrongPull):", "if False:"),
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
def red_results_fail(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, heavy=heavy_failed()).final() == "failure"


@scenario
def unread_results_are_pending(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, heavy=UNREAD).final() == "pending"


@scenario
def passed_with_a_red_exit_code_fails(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, heavy={**heavy_passed(), "code": 1}).final() == "failure"


@scenario
def broken_check_is_red(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, heavy={**heavy_failed(), "code": 3}, expect="red").final() == "pending"


@scenario
def slow_check_is_ended(tmp_path: Path, script: str) -> bool:
    slow = {**heavy_passed(), "sleep": 9}
    run = _gate(tmp_path, script, heavy=slow, judge_seconds="5")
    return run.final() == "pending" and CHECK_ENDED.search(run.output) is not None


@scenario
def hanging_call_is_ended(tmp_path: Path, script: str) -> bool:
    # after the check, and longer than the time limit: a call that is not ended would let the run end green
    run = _gate(tmp_path, script, hang=[("/issues/7/comments", 1, 9)], judge_seconds="5")
    return run.final() == "pending" and run.description() == OUT_OF_TIME


@scenario
def slow_check_is_ended_with_its_commands(tmp_path: Path, script: str) -> bool:
    run, ended = _ends_with_its_command(tmp_path, {**heavy_passed(), "sleep": 60}, script=script, judge_seconds="5")
    return run.final() == "pending" and ended


@scenario
def commands_of_a_check_that_ended_itself_are_ended(tmp_path: Path, script: str) -> bool:
    # Review 2 of #4117: the check is done at once and its command still runs
    run, ended = _ends_with_its_command(tmp_path, heavy_passed(), script=script)
    return run.final() == "success" and ended


@scenario
def hanging_post_is_closed(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, hang=[(f"/statuses/{HEAD}", 1, 60)], judge_seconds="5")
    return run.final() == "pending" and run.description() == NOT_PUBLISHED


@scenario
def late_verdict_is_posted(tmp_path: Path, script: str) -> bool:
    # the verdict stands before its limit of 20 s, and the look for newer runs ends after it and before 25 s
    late = {**heavy_passed(), "sleep": 15}
    return _gate(tmp_path, script, heavy=late, hang=[(NEWER, 2, 6, 1)], judge_seconds="25").final() == "success"


@scenario
def newer_run_on_the_second_page_supersedes(tmp_path: Path, script: str) -> bool:
    skipped = [gate_run(ident, status="completed", conclusion="skipped") for ident in range(5001, 5013)]
    jobs = _with_gate_jobs(gate_jobs(5000, "in_progress"))
    return _gate(tmp_path, script, gate_runs=[gate_run(5000), *skipped], jobs=jobs).statuses == []


@scenario
def results_are_read_at_the_head(tmp_path: Path, script: str) -> bool:
    return [call[:2] for call in heavy_calls(_gate(tmp_path, script))] == [["--commit", HEAD]]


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
    runs["platform-static.yml"] = []
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.final(SUITE_CONTEXTS["platform-static.yml"]) == "pending" and run.final() == "pending"


@scenario
def running_is_not_passed(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None})
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.final(SUITE_CONTEXTS["platform-static.yml"]) == "pending" and run.final() == "missing"


@scenario
def cancelled_newest_is_failure(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-static.yml"][0]["conclusion"] = "cancelled"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final(SUITE_CONTEXTS["platform-static.yml"]) == "failure"


@scenario
def missing_record_is_pending(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, comments=passing_records()[1:]).final(RECORD_CONTEXTS["release-review"]) == "pending"


@scenario
def failure_beats_pending(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-static.yml"] = []
    runs["platform-pr-check.yml"][0]["conclusion"] = "failure"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def superseded_at_start_judges_nothing(tmp_path: Path, script: str) -> bool:
    run = _gate(tmp_path, script, gate_runs=[gate_run(5000)], jobs=_with_gate_jobs(gate_jobs(5000, "in_progress")))
    return run.statuses == [] and not [call for call in run.calls if any("/pulls/" in arg for arg in call)]


@scenario
def superseded_before_post(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(5000, "in_progress"))
    return _gate(tmp_path, script, gate_runs=[gate_run(5000, after=3)], jobs=jobs).statuses == []


@scenario
def superseded_ends_green(tmp_path: Path, script: str) -> bool:
    jobs = _with_gate_jobs(gate_jobs(5000, "in_progress"))
    run = _gate(tmp_path, script, gate_runs=[gate_run(5000)], jobs=jobs)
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
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None})
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.cancels == [] and run.final() == "missing"


@scenario
def a_changed_link_of_a_former_status_is_posted(tmp_path: Path, script: str) -> bool:
    context = RECORD_CONTEXTS["release-review"]
    stale = [{**_stale(context)[0], "description": "not recorded yet"}]
    run = _gate(tmp_path, script, comments=passing_records()[1:], existing=stale)
    return run.status_link(context) == "https://github.com/DFXswiss/agent/pull/7"


@scenario
def changed_detail_moves_the_overall_link(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-static.yml"][0].update({"status": "in_progress", "conclusion": None})
    first = run_release_gate(tmp_path / "first", runs=runs, jobs=jobs, comments=[])
    runs["platform-static.yml"][0]["run_attempt"] = 2
    later = _gate(tmp_path, script, runs=runs, jobs=jobs, comments=[], existing=_existing(first))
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
    runs, jobs = green_runs()
    jobs["1001"][0].update({"conclusion": "cancelled", "html_url": "https://x/job/5"})
    return "[log](https://x/job/5)" in _gate(tmp_path, script, runs=runs, jobs=jobs).summary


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
    runs["platform-static.yml"].append(run_of(2000, "failure", "workflow_dispatch"))
    jobs["2000"] = [{"name": "combine", "conclusion": "failure"}]
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def run_of_older_head_unfiltered(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-static.yml"][0]["head_sha"] = OLDER
    return _gate(tmp_path, script, runs=runs, jobs=jobs, unfiltered=True).final() == "pending"


def _newer_green(tmp_path: Path, script: str, event: str, repo: str) -> bool:
    runs, jobs = green_runs()
    runs["platform-static.yml"][0]["conclusion"] = "failure"
    runs["platform-static.yml"].append(run_of(3000, "success", event, repo=repo))
    jobs["3000"] = [{"name": "fake", "conclusion": "success"}]
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def green_pull_request_run(tmp_path: Path, script: str) -> bool:
    return _newer_green(tmp_path, script, "pull_request", REPO)


@scenario
def green_fork_run(tmp_path: Path, script: str) -> bool:
    return _newer_green(tmp_path, script, "workflow_dispatch", "someone/agent")


@scenario
def final_job_skipped(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-static.yml"][0]["id"])][-1]["conclusion"] = "skipped"
    return _gate(tmp_path, script, runs=runs, jobs=jobs).final() == "failure"


@scenario
def run_without_jobs(tmp_path: Path, script: str) -> bool:
    runs, jobs = green_runs()
    jobs[str(runs["platform-static.yml"][0]["id"])] = []
    run = _gate(tmp_path, script, runs=runs, jobs=jobs)
    return run.description(SUITE_CONTEXTS["platform-static.yml"]) == "failed: no job; start a new run by hand"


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
def newer_commit_is_not_judged(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(head={"sha": OTHER, "ref": "staging", "repo": {"full_name": REPO}})]
    run = _gate(tmp_path, script, pulls=pulls, head=HEAD)
    return run.final() == "success" and run.final(head=OTHER) == "missing"


@scenario
def closed_pull_gets_no_status(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, pulls=[release_pull(state="closed")]).statuses == []


@scenario
def ignored_rows_are_named(tmp_path: Path, script: str) -> bool:
    heavy = heavy_passed()
    heavy["verdict"]["ignored"] = {"unit/one": {}}
    return "names unit/one" in _gate(tmp_path, script, heavy={**heavy, "report": "names unit/one"}).summary


@scenario
def pull_into_develop_gets_no_status(tmp_path: Path, script: str) -> bool:
    return _gate(tmp_path, script, pulls=[release_pull(base={"ref": "develop"})]).statuses == []


@scenario
def head_from_fork(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(head={"sha": HEAD, "ref": "staging", "repo": {"full_name": "someone/agent"}})]
    return _gate(tmp_path, script, pulls=pulls).final() == "failure"


@scenario
def dispatch_for_another_pull_holds_the_merge(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(head={"sha": HEAD, "ref": "hotfix", "repo": {"full_name": REPO}})]
    run = _gate(tmp_path, script, pulls=pulls, event=DISPATCH, expect="red")
    return run.final() == "pending" and "with the number of the open release" in run.description()


@scenario
def dispatch_for_a_closed_pull_holds_the_merge(tmp_path: Path, script: str) -> bool:
    pulls = [release_pull(state="closed")]
    return _gate(tmp_path, script, pulls=pulls, event=DISPATCH, expect="red").final() == "pending"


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
    "red-results-pass": "red_results_fail",
    "unread-results-pass": "unread_results_are_pending",
    "broken-check-judged": "broken_check_is_red",
    "slow-check-not-ended": "slow_check_is_ended",
    "hanging-call-not-ended": "hanging_call_is_ended",
    "no-time-to-close": "hanging_post_is_closed",
    "no-time-to-publish": "late_verdict_is_posted",
    "no-time-kept": "hanging_call_is_ended",
    "commands-of-a-check-left": "slow_check_is_ended_with_its_commands",
    "commands-of-an-ended-check-left": "commands_of_a_check_that_ended_itself_are_ended",
    "out-of-time-red": "hanging_call_is_ended",
    "newer-runs-of-one-page": "newer_run_on_the_second_page_supersedes",
    "time-limit-not-named": "hanging_call_is_ended",
    "results-of-another-commit": "results_are_read_at_the_head",
    "green-without-the-exit-code": "passed_with_a_red_exit_code_fails",
    "drop-light": "pr_check_failed",
    "drop-cloudflare": "cloudflare_missing",
    "not-started-fails": "not_started_is_pending",
    "not-started-passes": "not_started_is_pending",
    "running-fails": "running_is_not_passed",
    "running-passes": "running_is_not_passed",
    "failed-is-pending": "cancelled_newest_is_failure",
    "missing-record-fails": "missing_record_is_pending",
    "overall-ignores-failure": "failure_beats_pending",
    "overall-success-early": "not_started_is_pending",
    "no-superseded-check-at-start": "superseded_at_start_judges_nothing",
    "no-superseded-check-before-post": "superseded_before_post",
    "no-order-wait": "older_judging_run_is_waited_for",
    "newest-commit-judged": "newer_commit_is_not_judged",
    "closed-pull-judged": "closed_pull_gets_no_status",
    "ignored-rows-not-named": "ignored_rows_are_named",
    "passed-over-runs-read": "passed_over_runs_are_not_read",
    "skipped-newer-supersedes": "skipped_newer_supersedes_nothing",
    "superseded-red": "superseded_ends_green",
    "post-always": "unchanged_is_not_posted",
    "link-not-compared": "a_changed_link_of_a_former_status_is_posted",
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
    "any-base": "pull_into_develop_gets_no_status",
    "any-head-branch": "head_from_fork",
    "any-dispatched-pull": "dispatch_for_another_pull_holds_the_merge",
    "closed-dispatched-pull": "dispatch_for_a_closed_pull_holds_the_merge",
    "wrong-start-asks-for-a-re-run": "dispatch_for_another_pull_holds_the_merge",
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
