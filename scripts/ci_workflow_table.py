#!/usr/bin/env python3
"""The CI workflow table `docs/ci-workflows.md` of a repository that adopts A38 (rule 8 of docs/a38.md, ADR-3816).

    python3 scripts/ci_workflow_table.py [--root DIR] measure --repo <owner>/<name> [--since <time>]
    python3 scripts/ci_workflow_table.py [--root DIR] render
    python3 scripts/ci_workflow_table.py [--root DIR] check [--base <ref>]

The table is made from `docs/ci-workflow-runs.json` and never written by hand:

- `release`: the head branch of each release pull request and the branch it goes into;
- `reading`: when and how the means without recorded runs were read; absent once every cell has its runs;
- `rows`: per row its `name`, its workflow `files`, an optional `note`, `release` true for a workflow that checks a
  release pull request (its run belongs to the branch the release goes into), optional `deploy_jobs`, the IDs of the
  jobs that carry out a deployment, and `cells`: one entry for each column in which the workflow starts by itself;
- `others`: the workflow files and platform checks that start nothing by themselves, which the line below the table
  names.

A cell holds `runs`, each `[run ID, event, start, end]`, or `mean`, a reading in minutes without recorded runs; with
neither it was not measured. `deploy` holds the same for the deployment jobs of the run, and a cell without `runs` and
`mean` beside `deploy` has no check. The time of a run is from its creation to the end of its last job, as a person
waits for it, so the wait for a runner counts. The time of a deployment is from the start of its first job to the end of
its last one; it stands in round brackets and counts in neither limit. The time of a check after a deployment leaves
out what only the deployment took. A mean is rounded up, so none over a limit looks like one within it.

Limits: a cell at most 3 minutes, the total of a column at most 10. `check` fails when the table is not the one the
record gives, when a workflow file is named nowhere or twice, or when a deployment job is none. With `--base` it
also fails for a limit the change itself breaks: a row whose workflow file the change touches is over a limit and slower
than at the base, or the total of its column is over the limit and rose with it. Every other value over a limit is an
open defect, which it names as a warning. Exit code 2: the history of the base is missing, so the change was not judged.
The light check runs it (`scripts/light_consistency.py`), and other repositories through the action
`.github/actions/ci-workflow-table`.

`measure` reads GitHub's REST API with `GITHUB_TOKEN` or `GH_TOKEN`: per cell the newest 20 successful first attempts
that ran the present version of the workflow file, on a branch the version of that branch and on a pull request the one
of the default branch; with `--since` only those created since then.

agent-resources: cpus=1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

import yaml

TABLE = "docs/ci-workflows.md"
RECORD = "docs/ci-workflow-runs.json"
WORKFLOWS = ".github/workflows/"
PLATFORM_CHECKS = ".agent/ci.json"
BRANCHES = ("develop", "staging", "main")
COLUMNS = ("PR", *BRANCHES)
NONE = "\u2013"
"""The en dash of a cell where nothing starts by itself."""
UNMEASURED = "not measured"
RUN_LIMIT = Decimal(3)
TOTAL_LIMIT = Decimal(10)
MAX_RUNS = 20
PAGES = 5
API = "https://api.github.com"
BRANCH_EVENTS = ("push", "schedule", "workflow_run")
PULL_EVENTS = ("pull_request", "workflow_dispatch", "issue_comment")
RELEASE_EVENTS = ("pull_request", "workflow_dispatch")
DEPLOYMENT = re.compile(
    r"deploy|publish|rollout|docker push|build-push-action|wrangler|kubectl|app ?store|testflight|play ?store|fastlane",
    re.IGNORECASE,
)
"""What a job that carries out a deployment names: in its ID, its name, or the name or action of one of its steps."""
DEPLOYING = re.compile(
    r"\bdocker (?:buildx )?push\b|\bdocker buildx build\b.*--push\b|\bkubectl (?:apply|rollout|set)\b|\bhelm upgrade\b"
    r"|\bwrangler\b.*\bdeploy\b|\b(?:npm|pnpm|yarn)\b.*\b(?:publish|deploy)|\bmake [\w-]*deploy|\bfastlane\b"
)
"""A command of a step that deploys. Other text of a script proves nothing: the release gate has its own `publish`."""
ASKED = re.compile(r"\b(?:pr|pull request) #?[0-9]+\b", re.IGNORECASE)
"""The title of a run that names its pull request: a gate the platform starts on the default branch does."""

Json = Any
Get = Callable[[str, dict[str, str | int]], Json]


# --- the values of a cell


def parse_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def minutes(part: Json) -> Decimal | None:
    """The mean of a part of a cell in minutes with one decimal, rounded up; None when nothing was measured."""
    runs = part.get("runs", [])
    if not runs:
        return Decimal(part["mean"]) if "mean" in part else None
    seconds = sum(int((parse_time(end) - parse_time(start)).total_seconds()) for _, _, start, end in runs)
    return (Decimal(seconds) / (60 * len(runs))).quantize(Decimal("0.1"), ROUND_CEILING)


def has_check(cell: Json) -> bool:
    """Whether the cell shows a time that counts: every cell but one that holds a deployment alone."""
    return "deploy" not in cell or "runs" in cell or "mean" in cell


def shown(value: Decimal | None) -> str:
    return UNMEASURED if value is None else f"{value} min"


def cell_text(cell: Json | None) -> str:
    if cell is None:
        return NONE
    parts = [shown(minutes(cell))] if has_check(cell) else []
    if "deploy" in cell:
        parts.append(f"({shown(minutes(cell['deploy']))})")
    return " ".join(parts)


def counted(record: Json, column: str) -> list[Decimal | None]:
    """The values of a column that count towards its total; None: not measured."""
    cells = [row["cells"][column] for row in record["rows"] if column in row["cells"]]
    return [minutes(cell) for cell in cells if has_check(cell)]


def total(record: Json, column: str) -> Decimal:
    return sum((value for value in counted(record, column) if value is not None), Decimal(0))


def total_text(record: Json, column: str) -> str:
    """The sum of the cells above; with `≥` while one of them is not measured."""
    values = counted(record, column)
    if not values:
        return NONE
    if all(value is None for value in values):
        return UNMEASURED
    return ("≥ " if None in values else "") + shown(total(record, column))


# --- the table


def link(file: str, text: str) -> str:
    """The link of a workflow file, or of a platform check `agent/<name>`."""
    target = PLATFORM_CHECKS if file.startswith("agent/") else WORKFLOWS + file
    return f"[{text}](../{target})"


def name_cell(row: Json) -> str:
    first, *rest = row["files"]
    links = [link(first, row["name"]), *(link(file, file) for file in rest)]
    return ", ".join(links) + (f" ({row['note']})" if "note" in row else "")


def render(record: Json) -> str:
    lines = [("Workflow", *COLUMNS), ("---",) * (len(COLUMNS) + 1)]
    lines += [(name_cell(row), *(cell_text(row["cells"].get(column)) for column in COLUMNS)) for row in record["rows"]]
    lines.append(("Total", *(total_text(record, column) for column in COLUMNS)))
    table = "".join(f"| {' | '.join(line)} |\n" for line in lines)
    others = ",\n".join(link(file, file) for file in record["others"])  # one sentence, a link on each of its lines
    return table + (f"\nStarts nothing by itself:\n{others}.\n" if others else "")


# --- the check


def part_errors(at: str, part: Json) -> list[str]:
    """What is wrong with the recorded runs or the reading of one part of a cell."""
    runs = part.get("runs", [])
    errors = [f"{at}: a reading beside recorded runs"] if runs and "mean" in part else []
    if "mean" in part and not re.fullmatch(r"[0-9]+\.[0-9]", str(part["mean"])):
        errors.append(f"{at}: the reading {part['mean']} is no time in minutes with one decimal")
    if len(runs) > MAX_RUNS:
        errors.append(f"{at}: {len(runs)} runs, at most {MAX_RUNS}")
    if len({run[0] for run in runs}) != len(runs):
        errors.append(f"{at}: a run is recorded twice")
    return errors + [f"{at}: run {run[0]} ends before it starts" for run in runs if run[3] < run[2]]


def record_errors(record: Json) -> list[str]:
    errors = []
    for row in record["rows"]:
        if not row["cells"]:
            errors.append(f"{row['name']}: starts nowhere by itself and belongs to `others`")
        for column, cell in row["cells"].items():
            at = f"{row['name']}, {column}"
            if column not in COLUMNS:
                errors.append(f"{at}: no column of the table")
            if "deploy" in cell and not row.get("deploy_jobs"):
                errors.append(f"{at}: brackets, but the row names no deployment job")
            for part in (cell, cell.get("deploy", {})):
                errors += part_errors(at, part)
                if "mean" in part and "reading" not in record:
                    errors.append(f"{at}: a mean without recorded runs, and `reading` does not say where it is from")
    return errors


def deploys(name: str, job: Json) -> bool:
    """Whether a job carries out a deployment, by what it names and by the commands it runs."""
    steps = job.get("steps") or []
    named = [name, job.get("name"), job.get("uses"), *(step.get(key) for step in steps for key in ("name", "uses"))]
    lines = [line for step in steps for line in str(step.get("run") or "").splitlines()]
    return any(DEPLOYMENT.search(str(text)) for text in named if text) or any(
        DEPLOYING.search(line) for line in lines if not line.lstrip().startswith("#")
    )


def deploy_errors(row: Json, files: dict[str, Json]) -> list[str]:
    """A deployment job the workflow files of the row do not have, one that deploys nothing, or one of a release check,
    which is no deployment."""
    jobs = {name: job for file in row["files"] for name, job in ((files.get(file) or {}).get("jobs") or {}).items()}
    errors = []
    if row.get("release") and row.get("deploy_jobs"):
        errors.append(f"{row['name']}: a release check is no deployment")
    for name in row.get("deploy_jobs", []):
        if name not in jobs:
            errors.append(f"{row['name']}: no job {name} in its workflow files")
        elif not deploys(name, jobs[name]):
            errors.append(f"{row['name']}: the job {name} carries out no deployment")
    return errors


def file_errors(record: Json, files: dict[str, Json], checks: list[str]) -> list[str]:
    """Each workflow file and platform check is named exactly once."""
    named = [file for row in record["rows"] for file in row["files"]] + record["others"]
    expected = [*files, *checks]
    errors = [f"nothing names {file}" for file in expected if file not in named]
    errors += [f"{file} is named twice" for file in sorted(set(named)) if named.count(file) > 1]
    return errors + [f"{file} is no workflow file and no platform check" for file in named if file not in expected]


def over_limit(record: Json) -> list[tuple[str, str, Decimal]]:
    """(row or `Total`, column, value) of every value over its limit."""
    found = [
        (row["name"], column, value)
        for row in record["rows"]
        for column, cell in row["cells"].items()
        if has_check(cell) and (value := minutes(cell)) is not None and value > RUN_LIMIT
    ]
    return found + [
        ("Total", column, total(record, column)) for column in COLUMNS if total(record, column) > TOTAL_LIMIT
    ]


def value_at(record: Json | None, name: str, column: str) -> Decimal | None:
    """The value of a cell of the base's record; None when it has none."""
    if record is None:
        return None
    if name == "Total":
        return total(record, column)
    cells = [row["cells"][column] for row in record["rows"] if row["name"] == name and column in row["cells"]]
    return minutes(cells[0]) if cells else None


def judge(record: Json, base: Json | None, changed: set[str]) -> tuple[list[str], list[str]]:
    """The values over a limit: those the change itself brings, and the open defects. A change brings the time of a
    workflow file among `changed` that is higher than at the base, and a total that rose in a column with such a time.
    A mean is rounded up and a total adds the cells as shown, so no overrun is rounded away."""
    red: list[str] = []
    defects: list[str] = []

    def rose(name: str, column: str, value: Decimal) -> bool:
        before = value_at(base, name, column)
        return before is None or value > before

    slower = {
        (name, column)
        for row in record["rows"]
        if any(WORKFLOWS + file in changed for file in row["files"])
        for column, cell in row["cells"].items()
        if has_check(cell) and (value := minutes(cell)) is not None and rose(row["name"], column, value)
        for name in (row["name"], "Total")
    }
    for name, column, value in over_limit(record):
        limit = TOTAL_LIMIT if name == "Total" else RUN_LIMIT
        own = (name, column) in slower and rose(name, column, value)
        (red if own else defects).append(f"{name}, {column}: {value} min, at most {limit} min")
    return red, defects


def git(root: Path, *args: str) -> str | None:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else None


def workflow_files(root: Path) -> dict[str, Json]:
    return {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted((root / WORKFLOWS).iterdir())
        if path.suffix in (".yml", ".yaml")
    }


def platform_checks(root: Path) -> list[str]:
    path = root / PLATFORM_CHECKS
    if not path.is_file():
        return []
    return [f"agent/{check['name']}" for check in json.loads(path.read_text(encoding="utf-8")).get("checks", [])]


def errors_of(root: Path, record: Json) -> list[str]:
    """Everything wrong with the table and its record, apart from the limits."""
    files = workflow_files(root)
    errors = record_errors(record) + file_errors(record, files, platform_checks(root))
    errors += [error for row in record["rows"] for error in deploy_errors(row, files)]
    if not (root / TABLE).is_file() or (root / TABLE).read_text(encoding="utf-8") != render(record):
        errors.append(f"{TABLE} is not the table {RECORD} gives; run `render`")
    return errors


def check(root: Path, base: str | None) -> int:
    if not (root / RECORD).is_file():
        print(f"::error title=CI workflow table::{RECORD} is missing (rule 8 of docs/a38.md)")
        return 1
    record = json.loads((root / RECORD).read_text(encoding="utf-8"))
    if wrong := record_errors(record):  # nothing can be computed from such a record
        for text in wrong:
            print(f"::error title=CI workflow table::{text}")
        return 1
    errors, before, changed = errors_of(root, record), None, set()
    if base is not None:
        fork = (git(root, "merge-base", base, "HEAD") or "").strip()
        names = git(root, "diff", "--name-only", fork) if fork else None
        if names is None:
            for text in errors:
                print(f"::error title=CI workflow table::{text}")
            print(f"::error title=CI workflow table::the change against {base} could not be read")
            return 1 if errors else 2
        changed = set(names.splitlines())
        old = git(root, "show", f"{fork}:{RECORD}")
        before = json.loads(old) if old else None
    red, defects = judge(record, before, changed)
    for text in errors + red:
        print(f"::error title=CI workflow table::{text}")
    for text in defects:
        print(f"::warning title=CI workflow table, open defect::{text}")
    return 1 if errors or red else 0


# --- the measurement


def github(token: str | None) -> Get:
    def get(path: str, params: dict[str, str | int]) -> Json:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "ci-workflow-table"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(f"{API}/{path}?{urllib.parse.urlencode(params)}", headers=headers)
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.load(answer)

    return get


def queries(row: Json, column: str, release: dict[str, str]) -> list[dict[str, str | int]]:
    """The run lists that hold the runs of a cell."""
    if row.get("release"):
        heads = [head for head, base in release.items() if base == column]
        return [{"event": event, "branch": head} for event in RELEASE_EVENTS for head in heads]
    if column == "PR":
        return [{"event": event} for event in PULL_EVENTS]
    return [{"event": event, "branch": column} for event in BRANCH_EVENTS]


def belongs(run: Json, column: str) -> bool:
    """A first attempt; in the column of the pull request none of a long-lived branch, which is a release or a start by
    hand. GitHub names the default branch for a run a comment started, and the platform starts the gate of a pull
    request there: the title of that run names the pull request."""
    gate = run["event"] == "workflow_dispatch" and ASKED.search(run["display_title"])
    own = column != "PR" or run["event"] == "issue_comment" or run["head_branch"] not in BRANCHES or gate
    return bool(run["run_attempt"] == 1 and own)


def version(get: Get, repo: str, file: str, ref: str | None) -> str | None:
    """The version of a workflow file at a branch or commit, by default the default branch; None: it is not there."""
    try:
        return str(get(f"repos/{repo}/contents/{WORKFLOWS}{file}", {"ref": ref} if ref else {})["sha"])
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return None


def newest_runs(get: Get, repo: str, file: str, column: str, query: Json, *, since: str | None) -> list[Json]:
    """The newest runs of one run list that belong to the column and ran the present version of the file. A change on
    the default branch says nothing about another branch, which still runs its own version."""
    branch = query.get("branch")
    present = version(get, repo, file, branch)
    if present is None:
        return []
    if since is None:
        changes = get(
            f"repos/{repo}/commits", {"path": WORKFLOWS + file, "per_page": 1, **({"sha": branch} if branch else {})}
        )
        since = changes[0]["commit"]["committer"]["date"]
    found: list[Json] = []
    versions: dict[str, str | None] = {}
    for page in range(1, PAGES + 1):
        params = {**query, "status": "success", "created": f">={since}", "per_page": 100, "page": page}
        answer = get(f"repos/{repo}/actions/workflows/{file}/runs", params)["workflow_runs"]
        for run in answer:
            if not belongs(run, column):
                continue
            head = run["head_sha"]
            if head not in versions:
                versions[head] = version(get, repo, file, head)
            if versions[head] == present:
                found.append(run)
            if len(found) == MAX_RUNS:
                return found
        if len(answer) < 100:
            break
    return found


def jobs_of(get: Get, repo: str, run: Json) -> list[Json]:
    """Every job of a run: a large matrix has more than one page of them."""
    jobs: list[Json] = []
    while True:
        params: dict[str, str | int] = {"per_page": 100, "page": len(jobs) // 100 + 1}
        answer = get(f"repos/{repo}/actions/runs/{run['id']}/jobs", params)["jobs"]
        jobs += answer
        if len(answer) < 100:
            return jobs


def covered(jobs: list[Json]) -> set[int]:
    """The seconds in which one of the jobs ran."""
    times = [(parse_time(job["started_at"]), parse_time(job["completed_at"])) for job in jobs]
    return {second for start, end in times for second in range(int(start.timestamp()), int(end.timestamp()))}


def check_end(checks: list[Json], ships: list[Json]) -> str:
    """The end of the last check, earlier by the seconds before it in which only a deployment ran."""
    last = parse_time(max(job["completed_at"] for job in checks))
    alone = {second for second in covered(ships) - covered(checks) if second < last.timestamp()}
    return (last - timedelta(seconds=len(alone))).strftime("%Y-%m-%dT%H:%M:%SZ")


def spans(run: Json, jobs: list[Json], deploy: list[str]) -> tuple[Json | None, Json | None]:
    """The recorded run of the checks and the one of the deployment; None for a part no job of the run did."""

    def ships_it(job: Json) -> bool:
        """GitHub lists `<name> / <job>` for a job of a called workflow and `<name> (<value>)` for one of a matrix."""
        return any(job["name"] == name or job["name"].startswith((f"{name} / ", f"{name} (")) for name in deploy)

    done = [job for job in jobs if job["conclusion"] == "success"]
    ships = [job for job in done if ships_it(job)]
    checks = [job for job in done if not ships_it(job)]
    head = [run["id"], run["event"]]
    return (
        [*head, run["created_at"], check_end(checks, ships)] if checks else None,
        [*head, min(job["started_at"] for job in ships), max(job["completed_at"] for job in ships)] if ships else None,
    )


def job_names(row: Json, files: dict[str, Json]) -> list[str]:
    """The names GitHub lists the deployment jobs of a row with."""
    jobs = {name: job for file in row["files"] for name, job in ((files.get(file) or {}).get("jobs") or {}).items()}
    return [(jobs.get(name) or {}).get("name", name) for name in row.get("deploy_jobs", [])]


def measured(
    get: Get,
    repo: str,
    row: Json,
    column: str,
    release: dict[str, str],
    *,
    since: str | None,
    deploy: list[str],
    others: bool = True,
) -> Json:
    """The cell of a row and a column from the newest successful runs. A part no run did is left out; without any run
    every part the workflow files have stays `not measured`."""
    runs: list[Json] = []
    for file in row["files"]:
        for query in queries(row, column, release):
            runs += newest_runs(get, repo, file, column, query, since=since)
    checks, ships = [], []
    for run in sorted(runs, key=lambda run: str(run["created_at"]), reverse=True)[:MAX_RUNS]:
        check_run, deploy_run = spans(run, jobs_of(get, repo, run), deploy)
        checks += [check_run] if check_run else []
        ships += [deploy_run] if deploy_run else []
    if not deploy:
        return {"runs": checks}
    return ({"runs": checks} if checks or (not runs and others) else {}) | (
        {"deploy": {"runs": ships}} if ships or not runs else {}
    )


def measure(root: Path, get: Get, repo: str, since: str | None) -> None:
    """Replace every cell by its newest runs, then write the record and the table. The row of a platform check keeps its
    times: no run of GitHub Actions holds them."""
    record = json.loads((root / RECORD).read_text(encoding="utf-8"))
    files = workflow_files(root)
    for row in record["rows"]:
        if any(file not in files for file in row["files"]):
            print(f"{row['name']}: no workflow file, its times stay")
            continue
        deploy = job_names(row, files)
        others = any(name not in row.get("deploy_jobs", []) for file in row["files"] for name in files[file]["jobs"])
        for column in row["cells"]:
            row["cells"][column] = measured(
                get, repo, row, column, record["release"], since=since, deploy=deploy, others=others
            )
            print(f"{row['name']}, {column}: {cell_text(row['cells'][column])}")
    parts = [
        part for row in record["rows"] for cell in row["cells"].values() for part in (cell, cell.get("deploy", {}))
    ]
    if not any("mean" in part for part in parts):
        record.pop("reading", None)
    write(root, record)


def write(root: Path, record: Json) -> None:
    (root / RECORD).write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (root / TABLE).write_text(render(record), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The CI workflow table of a repository (rule 8 of docs/a38.md).")
    parser.add_argument("--root", type=Path, default=Path())
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("measure", help="renew every time from the newest runs")
    one.add_argument("--repo", required=True)
    one.add_argument("--since", help="count runs created at or after this time, for example 2027-01-01T00:00:00Z")
    commands.add_parser("render", help="write the table from the record")
    commands.add_parser("check", help="compare table, record and workflow files").add_argument("--base")
    args = parser.parse_args(argv)
    if args.command == "check":
        return check(args.root, args.base)
    if args.command == "render":
        write(args.root, json.loads((args.root / RECORD).read_text(encoding="utf-8")))
        return 0
    measure(args.root, github(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")), args.repo, args.since)
    return 0


if __name__ == "__main__":
    sys.exit(main())
