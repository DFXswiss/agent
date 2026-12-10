"""The GitHub Actions queue of public repositories as a Prometheus textfile (ADR-817 section 5).

    python -m agent_monitoring.actions_queue --repo OWNER/NAME [--repo …] --dir TEXTFILE_DIR [--token-file FILE]

Run by a timer of the monitoring host every few minutes (never on a runner device: it needs no credential of the
platform, and a token, when one is given, is a read-only one of that host). For each repository it reads the queued
and the running workflow runs (`GET /repos/{repo}/actions/runs?status=queued|in_progress&per_page=100`, at most
`PAGES` pages each; a public repository answers without a token, 60 reads an hour per address) and writes
`agent_ci_github_actions.prom` atomically into the textfile directory of the host's node_exporter:

- `agent_ci_github_actions_runs{repo,workflow,status}`: the runs per workflow file (`test.yml`) and state;
- `agent_ci_github_actions_oldest_queued_seconds{repo,workflow}`: how long the oldest queued run of the workflow has
  waited in its current attempt (`run_started_at`, which a re-run resets; 0 when none waits);
- `agent_ci_github_actions_read_ok{repo}`: 1 when both lists were read completely, else 0 (its other series are left
  out then, so an unreadable repository never looks empty);
- `agent_ci_github_actions_textfile_timestamp_seconds`: when the file was written.

The alert file `alerting/ci-queue.yaml` reads them. Labels are the configured repository names and workflow file
names, both public; nothing else of a run (branch, title, actor) is written.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

API = "https://api.github.com"
FILE = "agent_ci_github_actions.prom"
PAGES = 2
"""At most 200 runs per state and repository - more would only say "very long" more precisely - so one repository on
a 5-minute timer needs at most 48 reads an hour, within GitHub's 60 per address without a token; more repositories
or a shorter interval need `--token-file`."""
STATUSES = ("queued", "in_progress")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
Fetch = Callable[[str], Any]


class ReadFailed(Exception):
    """A list could not be read completely."""


def fetch_json(token: str | None) -> Fetch:
    """`GET` of the API with the optional token; a failure is `ReadFailed`."""

    def fetch(path: str) -> Any:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "agent-monitoring-actions-queue"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(API + path, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                return json.load(answer)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise ReadFailed(f"{path}: {exc}") from exc

    return fetch


def runs(fetch: Fetch, repo: str, status: str) -> list[Mapping[str, Any]]:
    """The runs of one state, every page up to `PAGES`."""
    found: list[Mapping[str, Any]] = []
    for page in range(1, PAGES + 1):
        data = fetch(f"/repos/{repo}/actions/runs?status={status}&per_page=100&page={page}")
        items = data.get("workflow_runs") if isinstance(data, Mapping) else None
        total = data.get("total_count") if isinstance(data, Mapping) else None
        if not isinstance(items, list) or type(total) is not int:
            raise ReadFailed(f"{repo} {status}: not a list of runs")
        found.extend(item for item in items if isinstance(item, Mapping))
        if len(found) >= total or not items:
            break
    return found


def workflow_of(run: Mapping[str, Any]) -> str:
    """The workflow's file name (`test.yml`), `unknown` when the run names none."""
    path = run.get("path")
    name = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
    return name if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) else "unknown"


def _time(value: object) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if isinstance(value, str) else None
    except ValueError:
        return None


def _queued_since(run: Mapping[str, Any]) -> float | None:
    """When the run's current attempt was queued: GitHub's `run_started_at`, which a re-run resets, else `created_at`,
    which keeps the first attempt's time (a re-run of a run held for Review 1 is often hours younger, ADR-692)."""
    started = _time(run.get("run_started_at"))
    return started if started is not None else _time(run.get("created_at"))


def measure(fetch: Fetch, repos: Sequence[str], now: float) -> list[str]:
    """The metric lines of every repository (module docstring)."""
    counts: Counter[tuple[str, str, str]] = Counter()
    oldest: dict[tuple[str, str], float] = {}
    ok: dict[str, int] = {}
    for repo in repos:
        try:
            listed = {status: runs(fetch, repo, status) for status in STATUSES}
        except ReadFailed:
            ok[repo] = 0
            continue
        ok[repo] = 1
        for status, items in listed.items():
            for run in items:
                workflow = workflow_of(run)
                counts[(repo, workflow, status)] += 1
                oldest.setdefault((repo, workflow), 0.0)
                since = _queued_since(run)
                if status == "queued" and since is not None:
                    oldest[(repo, workflow)] = max(oldest[(repo, workflow)], now - since)
    lines = [
        "# HELP agent_ci_github_actions_runs Workflow runs of a repository by workflow file and state.",
        "# TYPE agent_ci_github_actions_runs gauge",
    ]
    lines += [
        f'agent_ci_github_actions_runs{{repo="{repo}",workflow="{workflow}",status="{status}"}} {count}'
        for (repo, workflow, status), count in sorted(counts.items())
    ]
    lines += [
        "# HELP agent_ci_github_actions_oldest_queued_seconds How long the oldest queued run of a workflow has waited.",
        "# TYPE agent_ci_github_actions_oldest_queued_seconds gauge",
    ]
    lines += [
        f'agent_ci_github_actions_oldest_queued_seconds{{repo="{repo}",workflow="{workflow}"}} {round(seconds, 3)}'
        for (repo, workflow), seconds in sorted(oldest.items())
    ]
    lines += [
        "# HELP agent_ci_github_actions_read_ok 1 when the queued and running runs of the repository were read.",
        "# TYPE agent_ci_github_actions_read_ok gauge",
    ]
    lines += [f'agent_ci_github_actions_read_ok{{repo="{repo}"}} {value}' for repo, value in ok.items()]
    lines += [
        "# HELP agent_ci_github_actions_textfile_timestamp_seconds When the file was written.",
        "# TYPE agent_ci_github_actions_textfile_timestamp_seconds gauge",
        f"agent_ci_github_actions_textfile_timestamp_seconds {round(now, 3)}",
    ]
    return lines


def write(directory: Path, lines: Sequence[str]) -> Path:
    """The textfile, atomically: node_exporter never reads half a file."""
    target = directory / FILE
    handle, name = tempfile.mkstemp(dir=directory, prefix=".agent_ci_github_actions.")
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")
    os.chmod(name, 0o644)
    os.replace(name, target)
    return target


def main(argv: Sequence[str] | None = None, fetch: Fetch | None = None, clock: Callable[[], float] = time.time) -> int:
    parser = argparse.ArgumentParser(prog="agent_monitoring.actions_queue", description=__doc__.splitlines()[0])
    parser.add_argument("--repo", action="append", required=True, help="public repository OWNER/NAME; repeatable")
    parser.add_argument("--dir", type=Path, required=True, help="the textfile directory of node_exporter")
    parser.add_argument("--token-file", type=Path, help="a read-only token (optional; never on the command line)")
    args = parser.parse_args(argv)
    bad = [repo for repo in args.repo if REPO_RE.fullmatch(repo) is None]
    if bad:
        print(f"actions_queue: not OWNER/NAME: {', '.join(bad)}", file=sys.stderr)
        return 2
    try:
        token = args.token_file.read_text(encoding="utf-8").strip() if args.token_file else None
        path = write(args.dir, measure(fetch or fetch_json(token), args.repo, clock()))
    except OSError as exc:
        print(f"actions_queue: {exc}", file=sys.stderr)
        return 1
    print(f"actions_queue: wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
