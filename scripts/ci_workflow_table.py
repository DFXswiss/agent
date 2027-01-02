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
  names;
- `disabled`, optional: of these the workflow files that are switched off on GitHub, each with the day that was read.

A job of a called workflow is named `<calling job>/<job>`. The calling job alone stands for all of them, so then each
of them has to belong to the deployment.

A cell holds `runs`, each `[run ID, event, start, end]`, or `mean`, a reading in minutes without recorded runs; with
neither it was not measured. `deploy` holds the same for the deployment jobs of the run, and a cell without `runs` and
`mean` beside `deploy` has no check. The time of a run is from its creation to the end of its last job, as a person
waits for it, so the wait for a runner counts. The time of a deployment is from the start of its first job to the end of
its last one; it stands in round brackets and counts in neither limit. The time of a check after a deployment leaves
out what only the deployment took. A time is shown rounded up, so none over a limit looks like one within it. The limits
compare the exact times, and a total adds them before it is rounded.

Limits: a cell at most 3 minutes, the total of a column at most 10. `check` fails when the table is not the one the
record gives, when a workflow file is named nowhere or twice, when one that certainly starts by itself has no cell there
(`starts`), or when a deployment job is none (`exempt`). With `--base` it fails only for what the change itself brings:
an error the base does not have, a row whose workflow file or platform check the change touches and that is over a limit
and slower than at the base, or the total of its column that is over the limit and rose with it. Everything else is an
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
import itertools
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from fractions import Fraction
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
RUN_LIMIT = 3
TOTAL_LIMIT = 10
STALE = f"{TABLE} is not the table {RECORD} gives; run `render`"
BROKEN = (
    ArithmeticError,
    AttributeError,
    IndexError,
    KeyError,
    RecursionError,
    TypeError,
    ValueError,
    yaml.YAMLError,
)
"""What reading a record, a workflow file or `.agent/ci.json` of a wrong shape raises."""
MAX_RUNS = 20
PAGES = 5
API = "https://api.github.com"
BRANCH_EVENTS = ("push", "schedule", "workflow_run")
PULL_EVENTS = ("pull_request", "workflow_dispatch", "issue_comment")
RELEASE_EVENTS = ("pull_request", "workflow_dispatch")
TIMED_EVENTS = ("schedule", "workflow_run", "issue_comment")
"""The events that start a workflow by itself and name no branch."""
DEPLOYMENT = re.compile(
    r"deploy|publish|rollout|wrangler|kubectl|app[ -]?store|testflight|play[ -]?store|fastlane", re.IGNORECASE
)
"""What the ID or the name of a job that carries out a deployment, or an action it uses, names."""
DEPLOYING = re.compile(
    r"\bdocker (?:buildx |image )?push\b|\bdocker (?:buildx )?build\b.*--push\b"
    r"|\bkubectl (?:apply|set|rollout restart)\b"
    r"|\bdocker buildx imagetools create\b|\bhelm upgrade\b|\bwrangler\b.*\bdeploy\b|\bfastlane\b|\bmake [\w-]*deploy"
    r"|\b(?:npm|pnpm|yarn)(?: run| -\S+)* (?:publish|deploy)\b"
)
"""A command of a step that deploys. Other text of a script proves nothing: the release gate has its own `publish`."""
CHECK = re.compile(
    r"(?<![a-z])(?:(?:type-?)?checks?|tests?|testing|lint(?:ing)?|verif(?:y|ication)|validat(?:e|ion)|smoke|gate|e2e"
    r"|audit|scan)(?![a-z])",
    re.IGNORECASE,
)
"""What the ID or the name of a job that checks something, or an action it uses, names."""
TO_TEST = re.compile(r"(?:deploy|roll ?out)[ _-](?:to[ _-])?(?:the[ _-])?test(?![a-z])", re.IGNORECASE)
"""The deployment to an environment that is called test, which is no check."""
CHECKER = re.compile(
    r"(?<![a-z])(?!(?:f|g|c|sp)lint)[a-z]*lint(?:er|ing)?s?(?![a-z])|trivy|codeql|snyk|sonar|golangci|shellcheck|semgrep|grype|gitleaks|codecov|pytest|cypress|playwright",
    re.IGNORECASE,
)
"""A tool that checks something, in the name of an action; `flint` or `splinter` names none."""
CHECKING = re.compile(
    r"\b(?:npm|pnpm|yarn|bun)(?: run)? (?:tests?|lint|type-?check|check)\b|\b(?:go|cargo|make|dotnet|flutter) test\b"
    r"|(?:^\s*|[;&|] *|\b(?:npx|-m) )(?:pytest|ruff|mypy|eslint|jest|vitest|playwright test)\b"
)
"""The plain form of a check, wherever it stands in a line, also in a quoted text: a refusal is seen, a missed check is
not. What it does not find `runs_check` reads word by word."""
PREPARING = re.compile(
    r"(?:pre|post)?(?:build|bundle|compile|config|docker|env|generate|migrate|migration|prepare|push|release|seed|serve"
    r"|setup|start|stop|sync)"
)
"""A part of a script whose last part `test` names an environment, as in `build:test`."""
TOOL = re.compile(
    r"[\w-]*lint(?:-cli\d?)?|py\.?test|unittest|ruff|mypy|pyright|tox|nox|jest|vitest|cypress|rspec|shellcheck|trivy"
    r"|semgrep|gitleaks|mocha|flake8|bandit|phpunit|phpstan|ctest"
    r"|(?![\w-]*(?:build|deploy|migrat|publish|release|rollout|seed|setup|start))"
    rf"(?!(?:[\w-]*[_-])?(?:{PREPARING.pattern})[_-](?:[\w-]*[_-])?tests?\.)"
    r"(?:[\w-]+[_-])?(?:lint|tests?)\.(?:sh|py|m?js|ts)"
)
"""A command that only checks, or a script file that is called so and prepares no environment."""
TOOL_WITH = {
    "biome": {"check", "lint", "ci"},
    "coverage": {"run"},
    "pre-commit": {"run"},
    "node": {"--test"},
    "cargo": {"--check"},
    "playwright": {"test"},
    "tsc": {"--noEmit", "-noEmit"},
    "vue-tsc": {"--noEmit", "-noEmit"},
    "prettier": {"--check", "-c"},
    "black": {"--check"},
}
"""A command that checks only with one of these words: a plain `tsc` compiles, so it is a build."""
SUBCOMMANDS = {"go", "cargo", "dotnet", "flutter", "deno"}
TARGETS = {"make", "mvn", "mvnw", "gradle", "gradlew", "turbo", "nx", "rake"}
SINGLE = {"manage.py", "helm", "fastlane", "forge", "hardhat", "swift"}
RUNNERS = {"npm", "pnpm", "yarn", "bun", "composer", "just"} | SUBCOMMANDS | TARGETS | SINGLE
"""The commands that run the script or target they name: those of `TARGETS` several, those of `SINGLE` only the first
word, and for those of `SUBCOMMANDS` `run` starts a program, not a script."""
LEADING = {"run", "run-script", "ios", "android", "mac"}
"""The words that stand before the name of a script or target."""
VALUED = {"-C", "-f", "-F", "-x", "--prefix", "--filter", "--dir", "--cwd", "--workspace", "--exclude-task"}
"""The options of such a command whose next word is a value."""
VALUED_OF = {
    "npm": {"-w"},
    "helm": {"-n", "--namespace", "--kube-context", "--kubeconfig"},
    "hardhat": {"--network", "--config"},
    "forge": {"--chain", "--root", "--rpc-url"},
}
"""The same of one command alone: `-w` of pnpm and `-n` of make take no value."""
TARGET = re.compile(
    r"(?:(?:type)?checks?|tests?|lint)(?:[A-Z]\w*)?|vet|clippy|analyze|verify|validate|audit|coverage|e2e"
)
NO_ENVIRONMENT = {"and", "ci"}
"""The parts of a script that runs its tests: `build-and-test` and `ci:setup:test`."""
STORE = re.compile(r"test[_-]?flight|(?:app|play)[_-]?store", re.IGNORECASE)
"""The stores a lane of fastlane uploads to."""
SILENT = {"echo", "printf", "rm", "cp", "mv", "mkdir", "ln", "ls", "touch", "cat", "cd", "chmod", "chown", "export"}
SILENT |= {"grep", "sed", "awk", "tar", "zip", "which", "test", "[", "[["}
SILENT |= {"aws", "curl", "gh", "git", "gsutil", "rsync", "scp", "wget"}
"""The commands whose words run nothing."""
IMAGE = {"push", "pull", "tag", "image", "build", "buildx"}
"""The commands of docker that run nothing of what they name."""
PREFIX = re.compile(r"\w+=.*|if|then|else|elif|while|until|do|!|\{|sudo|time|env", re.DOTALL)
INSTALLERS = {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "pipx", "uv", "poetry", "apt", "apt-get", "apk", "brew"}
INSTALLERS |= {"bundle", "cargo", "composer", "dnf", "gem", "go", "yum"}
INSTALLING = {"install", "i", "add", "ci", "uninstall", "remove", "rm", "update", "upgrade"}
BUILD = re.compile(r"(?<![a-z])build(?![a-z])", re.IGNORECASE)
ASKED = re.compile(r"\b(?:pr|pull request) #?[0-9]+\b", re.IGNORECASE)
"""The title of a run that names its pull request: a gate the platform starts on the default branch does."""

Json = Any
Get = Callable[[str, dict[str, str | int]], Json]


# --- the values of a cell


def parse_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def minutes(part: Json) -> Fraction | None:
    """The exact mean of a part of a cell in minutes; None when nothing was measured."""
    runs = part.get("runs", [])
    if not runs:
        return Fraction(part["mean"]) if "mean" in part else None
    seconds = sum(int((parse_time(end) - parse_time(start)).total_seconds()) for _, _, start, end in runs)
    return Fraction(seconds, 60 * len(runs))


def has_check(cell: Json) -> bool:
    """Whether the cell shows a time that counts: every cell but one that holds a deployment alone."""
    return "deploy" not in cell or "runs" in cell or "mean" in cell


def shown(value: Fraction | None) -> str:
    """A time with one decimal, rounded up."""
    if value is None:
        return UNMEASURED
    tenths = math.ceil(value * 10)
    return f"{tenths // 10}.{tenths % 10} min"


def cell_text(cell: Json | None) -> str:
    if cell is None:
        return NONE
    parts = [shown(minutes(cell))] if has_check(cell) else []
    if "deploy" in cell:
        parts.append(f"({shown(minutes(cell['deploy']))})")
    return " ".join(parts)


def counted(record: Json, column: str) -> list[Fraction | None]:
    """The values of a column that count towards its total; None: not measured."""
    cells = [row["cells"][column] for row in record["rows"] if column in row["cells"]]
    return [minutes(cell) for cell in cells if has_check(cell)]


def total(record: Json, column: str) -> Fraction:
    return sum((value for value in counted(record, column) if value is not None), Fraction(0))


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
    if "mean" in part and not (isinstance(part["mean"], str) and re.fullmatch(r"[0-9]+\.[0-9]", part["mean"])):
        # a JSON number is no exact decimal, so 2.2 would be shown as 2.3
        errors.append(f"{at}: the reading {part['mean']} is no time in minutes with one decimal, written as text")
    if len(runs) > MAX_RUNS:
        errors.append(f"{at}: {len(runs)} runs, at most {MAX_RUNS}")
    if len({run[0] for run in runs}) != len(runs):
        errors.append(f"{at}: a run is recorded twice")
    return errors + [
        f"{at}: run {number} ends before it starts"
        for number, _, start, end in runs
        if parse_time(end) < parse_time(start)
    ]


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
            try:
                for part in (cell, cell.get("deploy", {})):
                    errors += part_errors(at, part)
                    if "mean" in part and "reading" not in record:
                        errors.append(
                            f"{at}: a mean without recorded runs, and `reading` does not say where it is from"
                        )
            except BROKEN as error:
                errors.append(f"{at}: not the shape of a cell ({error})")
    return errors


# --- the deployment jobs


def jobs_in(files: dict[str, Json], names: list[str]) -> dict[str, Json]:
    """The jobs of these workflow files by their ID."""
    return {name: job or {} for file in names for name, job in ((files.get(file) or {}).get("jobs") or {}).items()}


def called(job: Json, files: dict[str, Json]) -> dict[str, Json]:
    """The jobs of the workflow of the same repository a job calls."""
    uses = str(job.get("uses") or "")
    return jobs_in(files, [uses.removeprefix(f"./{WORKFLOWS}")]) if uses.startswith(f"./{WORKFLOWS}") else {}


def commands(job: Json) -> list[str]:
    """The commands of a job without comments, one that goes on after a backslash as one line."""
    texts = [str(step.get("run") or "") for step in job.get("steps") or []]
    lines = [line for text in texts for line in [*text.splitlines(), ""] if not line.lstrip().startswith("#")]
    return re.sub(r"\\\n\s*", " ", "\n".join(lines)).splitlines()


def without_comment(line: str) -> str:
    """A line up to its comment; a `#` in a quoted text or inside a word starts none."""
    quote = ""
    for at, char in enumerate(line):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (at == 0 or line[at - 1].isspace()):
            return line[:at]
    return line


def words_of(line: str) -> list[list[str]]:
    """The words of each simple command of a line; a quoted text is one word."""
    reader = shlex.shlex(line, posix=True, punctuation_chars=True)
    reader.whitespace_split, reader.commenters = True, ""
    try:
        words = list(reader)
    except ValueError:  # a quote that ends on another line
        words = [word.strip("'\"") for word in re.findall(r"[();<>|&]+|[^\s();<>|&]+", line)]
    found: list[list[str]] = [[]]
    for word in words:
        if set(word) <= set("();<>|&"):
            found.append([])
        else:
            found[-1].append(word)
    return found


def is_target(word: str) -> bool:
    """Whether a script or target checks something: `test:e2e`, `check-deploy`, `test/unit` and `:app:testDebug`, not
    `deploy:test`, `db:migrate:test` or `test-env`, which name an environment."""
    parts = [part for part in re.split(r"[:_.-]", re.split(r"[/$]", word)[0]) if part]
    if not parts or TARGET.fullmatch(parts[0]):
        return bool(parts) and not (parts[0] == "test" and parts[-1] in ("env", "environment"))
    environment = parts[-1] == "test" and any(PREPARING.fullmatch(part) for part in parts)
    environment = environment and not NO_ENVIRONMENT & set(parts)
    return bool(TARGET.fullmatch(parts[-1])) and not DEPLOYMENT.search(word) and not environment


def is_target_of(runner: str, word: str, *, deployed: bool) -> bool:
    """`is_target` for one command. The verification of a contract and a lane that names a store belong to a deployment,
    and behind a target that deploys, `app-test` names what it deploys: only a name that begins with a check is one."""
    if runner == "npm" and word in ("t", "tst"):
        return True
    if (runner in ("forge", "hardhat") and "verify" in word) or (runner == "fastlane" and STORE.search(word)):
        return False
    begins = any(TARGET.fullmatch(re.split(r"[:_.$/-]", part)[0]) for part in (word, word.rsplit(":", 1)[-1]))
    return is_target(word) and (begins or not deployed)


def runs_nothing(words: list[str]) -> bool:
    """Whether a command runs none of the words behind it."""
    first, second = words[0], set(words[1:2])
    if first == "docker":
        return bool(IMAGE & second)
    if first == "helm":
        return not names_target(first, words[1:])
    if first == "kubectl":
        return not {"exec", "run"} & set(words)
    return first in SILENT


def runs_check(words: list[str]) -> bool:
    """Whether one simple command tests or lints. A tool counts wherever it stands, also behind `timeout`, `npx` or
    `docker run`, unless the command only installs it or prints its name."""
    start = next((at for at, word in enumerate(words) if not PREFIX.fullmatch(word)), len(words))
    words = words[start:]
    if not words or runs_nothing(words):
        return False
    names = [word.rsplit("/", 1)[-1].split("@")[0] for word in words]
    for at, (word, name) in enumerate(zip(words, names, strict=True)):
        if word in INSTALLING and words[at - 1] not in VALUED and INSTALLERS & set(names[:at]):
            return False
        tool = TOOL.fullmatch(name) and words[at + 1 : at + 2] != ["install"]
        if tool or (name in TOOL_WITH and TOOL_WITH[name] & set(words[at + 1 :])):
            return True
        if name in RUNNERS and names_target(name, words[at + 1 :]):
            return True
        if " " in word and line_checks(word):
            return True  # the script of a shell, as in `sh -c "npx jest"`
    return False


def names_target(runner: str, words: list[str]) -> bool:
    """Whether the arguments of a runner name a script or target that checks something: no option, no value of one, no
    variable, and nothing after `--`. What follows the script of a runner is its argument, as in `npm publish --tag
    test` or `npm run build -w test`; only a command that takes several targets may name a check there. `nx` takes
    several with `run-many` and `affected`, else one and its project."""
    single = runner in SINGLE or (runner == "nx" and not {"run-many", "affected"} & set(words))
    several = runner in TARGETS and not single
    options = VALUED | VALUED_OF.get(runner, set())
    valued = script = deployed = False
    for word in words:
        chosen = re.fullmatch(r"(?:--targets?|-t)=(.*)", word) if runner == "nx" else None
        if chosen and any(map(is_target, chosen[1].split(","))):
            return True
        if valued or word.startswith(("-", "+")) or "=" in word:
            if word == "--":
                return False
            valued = not valued and word in options
            continue
        if word == "workspace":
            valued = True
            continue
        if is_target_of(runner, word, deployed=deployed):
            return True
        deployed = deployed or DEPLOYMENT.search(word) is not None
        last = script or deployed or word == "build" or word in INSTALLING
        last = last or (word == "run" and runner in SUBCOMMANDS) or (single and word not in LEADING)
        if last and not several:
            return False
        script = word in ("run", "run-script")
    return False


def line_checks(line: str) -> bool:
    """Whether a line tests or lints: by the plain form anywhere in it, or by one of its commands."""
    return CHECKING.search(line) is not None or any(runs_check(words) for words in words_of(without_comment(line)))


def deploying_action(step: Json) -> bool:
    uses, settings = str(step.get("uses") or ""), step.get("with") or {}
    if "build-push-action" in uses:  # without a push it is the check that the image builds
        pushes = str(settings.get("push", "false")).lower() != "false"
        return pushes or re.search(r"\bpush=true\b", str(settings.get("outputs"))) is not None
    return bool(DEPLOYMENT.search(uses)) and not checking_action(step)


def checking_action(step: Json) -> bool:
    uses = str(step.get("uses") or "").split("@")[0]
    return bool(CHECK.search(uses) or CHECKER.search(uses))


def has_checks(name: str, job: Json, files: dict[str, Json]) -> bool:
    """Whether a job tests or checks something, by what it is called, by its actions and by its commands."""
    return (
        CHECK.search(TO_TEST.sub("", f"{name} {job.get('name', '')}")) is not None
        or any(checking_action(step) for step in job.get("steps") or [])
        or any(line_checks(line) for line in commands(job))
        or any(has_checks(child, body, files) for child, body in called(job, files).items())
    )


def does_deploy(job: Json) -> bool:
    """Whether an action or a command of the job deploys. The name of a step proves nothing; a dry run is a check."""
    return any(deploying_action(step) for step in job.get("steps") or []) or any(
        DEPLOYING.search(line) and "--dry-run" not in line for line in commands(job)
    )


def deploys(name: str, job: Json, files: dict[str, Json]) -> bool:
    """Whether a job carries out a deployment and has no check in it. A job that calls a workflow does so when each job
    of that workflow belongs to the deployment; the jobs of another repository's workflow cannot be read."""
    if "uses" in job:
        jobs = called(job, files)
        return bool(jobs) and all(exempt(child, jobs, files) for child in jobs)
    named = DEPLOYMENT.search(f"{name} {job.get('name', '')}")
    return not has_checks(name, job, files) and (does_deploy(job) or named is not None)


def needed(name: str, jobs: dict[str, Json]) -> set[str]:
    """The jobs a job waits for, directly or through another one."""
    found: set[str] = set()
    open_names = [name]
    while open_names:
        needs = (jobs.get(open_names.pop()) or {}).get("needs") or []
        new = {needs} if isinstance(needs, str) else set(needs)
        open_names += new - found
        found |= new
    return found


def exempt(name: str, jobs: dict[str, Json], files: dict[str, Json], paths: tuple[str, ...] = ()) -> bool:
    """Whether a job belongs to a deployment: it deploys, or it builds what a job that waits for it deploys. That job
    may also call a workflow of which the record names a deployment job: `paths` are the ones it names from here on,
    each judged by itself."""

    def delivers(other: str, body: Json) -> bool:
        return deploys(other, body, files) or ("uses" in body and any(path.startswith(f"{other}/") for path in paths))

    job = jobs[name]
    if deploys(name, job, files):
        return True
    if not BUILD.search(f"{name} {job.get('name', '')}") or has_checks(name, job, files):
        return False
    if "uses" in job and not called(job, files):
        return False
    return any(name in needed(other, jobs) and delivers(other, body) for other, body in jobs.items())


def resolve(path: str, jobs: dict[str, Json], files: dict[str, Json]) -> list[tuple[str, dict[str, Json]]] | None:
    """Each job of `<job>/<job of the workflow it calls>` with the jobs beside it; None: there is no such job. A job of
    another repository's workflow is known by its name alone."""
    found: list[tuple[str, dict[str, Json]]] = []
    foreign = False
    for name in path.split("/"):
        if foreign:
            jobs = {name: {}}
        if name not in jobs:
            return None
        found.append((name, jobs))
        job = jobs[name]
        jobs = called(job, files)
        foreign = foreign or ("uses" in job and not str(job["uses"]).startswith("./"))
    return found


def deploy_errors(row: Json, files: dict[str, Json]) -> list[str]:
    """A deployment job the workflow files of the row do not have, one that belongs to no deployment, or one of a
    release check, which is no deployment."""
    jobs = jobs_in(files, row["files"])
    errors = []
    if row.get("release") and row.get("deploy_jobs"):
        errors.append(f"{row['name']}: a release check is no deployment")
    for path in row.get("deploy_jobs", []):
        steps = resolve(path, jobs, files)
        above = path[: path.rfind("/") + 1]
        beside_it = tuple(one.removeprefix(above) for one in row["deploy_jobs"] if one.startswith(above))
        if steps is None:
            errors.append(f"{row['name']}: no job {path} in its workflow files")
        elif not exempt(*steps[-1], files, beside_it):
            name, beside = steps[-1]
            hint = f"; name those that do as `{path}/<job>`" if "uses" in beside[name] else ""
            errors.append(f"{row['name']}: the job {path} carries out no deployment, or has checks in it{hint}")
    return errors


# --- where a workflow starts by itself


def events(doc: Json) -> dict[str, Json]:
    """The events of a workflow file with their filters (PyYAML reads the key `on` as True)."""
    on = doc.get("on", doc.get(True)) or {}
    if isinstance(on, str):
        return {on: None}
    return dict.fromkeys(on) if isinstance(on, list) else dict(on)


def matches(filters: Json, branch: str) -> bool:
    """Whether the branch filter of an event lets a branch through; the last pattern that matches decides."""

    def last(patterns: Json) -> bool:
        hit = False
        for pattern in map(str, [patterns] if isinstance(patterns, str) else patterns):
            if fnmatchcase(branch, pattern.removeprefix("!")):
                hit = not pattern.startswith("!")
        return hit

    filters = filters or {}
    if "branches" in filters:
        return last(filters["branches"])
    if "branches-ignore" in filters:
        return not last(filters["branches-ignore"])
    return "tags" not in filters and "tags-ignore" not in filters


def certain(condition: Json, event: str, branch: str) -> bool:
    """Whether a job condition certainly lets an event run. What this cannot read is not certain."""
    if condition is None or isinstance(condition, bool):
        return condition is not False
    text = re.sub(r"^\s*\$\{\{(.*)\}\}\s*$", r"\1", str(condition), flags=re.DOTALL)
    ref = f"github.ref == 'refs/heads/{branch}'" if event == "push" else f"github.base_ref == '{branch}'"
    true = {"true", "always()", "success()", "!cancelled()", f"github.event_name == '{event}'", ref}
    if re.search(r"[()]", re.sub(r"\w\(\)", "", text)):
        return False
    return any(all(" ".join(part.split()) in true for part in option.split("&&")) for option in text.split("||"))


def works(jobs: dict[str, Json], files: dict[str, Json], event: str, branch: str) -> bool:
    """Whether an event certainly starts a job that waits for no other one. A job that only calls a workflow whose every
    job is skipped, as a canceller does, starts nothing."""
    return any(
        not job.get("needs")
        and certain(job.get("if"), event, branch)
        and (not (inner := called(job, files)) or works(inner, files, event, branch))
        for job in jobs.values()
    )


def long_lived(record: Json) -> list[str]:
    """The branches the repository has: those of its release path, without one those its cells name."""
    release = record["release"]
    named = {*release, *release.values()} or {column for row in record["rows"] for column in row["cells"]}
    return [branch for branch in BRANCHES if branch in named] or list(BRANCHES)


def starts(file: str, files: dict[str, Json], record: Json) -> set[str]:
    """The columns in which a workflow certainly starts by itself. A job condition that decides by more than the event
    and the branch is not judged, so what this names is never wrong, but it may miss a start."""
    doc, branches = files[file] or {}, long_lived(record)
    on, jobs = events(doc), jobs_in(files, [file])

    def on_branches(event: str) -> set[str]:
        return {b for b in branches if event in on and matches(on[event], b) and works(jobs, files, event, b)}

    found = on_branches("push")
    for event in ("pull_request", "pull_request_target"):
        bases = on_branches(event)
        found |= {"PR"} if bases - set(record["release"].values()) else bases
    return found


def start_errors(record: Json, files: dict[str, Json]) -> list[str]:
    """A workflow that starts by itself and stands in the line below the table, or whose row has no cell there."""
    off = record.get("disabled", {})
    errors = [f"{file} is disabled and belongs to `others`" for file in off if file not in record["others"]]
    errors += [f"{file} is disabled, without the day that was read" for file, day in off.items() if not is_day(day)]
    for file in record["others"]:
        if file not in files or file in off:
            continue
        on, jobs = events(files[file] or {}), jobs_in(files, [file])
        timed = {event for event in TIMED_EVENTS if event in on and works(jobs, files, event, "")}
        if found := starts(file, files, record) | timed:
            errors.append(f"{file} starts by itself ({', '.join(sorted(found))}) and belongs to a row")
    for row in record["rows"]:
        for file in row["files"]:
            missing = starts(file, files, record) - set(row["cells"]) if file in files else set()
            if missing:
                errors.append(f"{row['name']}: no cell for {', '.join(sorted(missing))}, where {file} starts by itself")
    return errors


def is_day(text: Json) -> bool:
    return re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", str(text)) is not None


def file_errors(record: Json, files: dict[str, Json], checks: list[str]) -> list[str]:
    """Each workflow file and platform check is named exactly once."""
    named = [file for row in record["rows"] for file in row["files"]] + record["others"]
    expected = [*files, *checks]
    errors = [f"nothing names {file}" for file in expected if file not in named]
    errors += [f"{file} is named twice" for file in sorted(set(named)) if named.count(file) > 1]
    return errors + [f"{file} is no workflow file and no platform check" for file in named if file not in expected]


def over_limit(record: Json) -> list[tuple[str, str, Fraction]]:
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


def value_at(record: Json | None, row: Json, column: str) -> Fraction | None:
    """The time a row had at the base, found by its workflow files or its name, so a new name keeps the time. None: it
    was not measured there; 0 where nothing of it started, so a new workflow brings all of its time."""
    if record is None:
        return None
    before = [old for old in record["rows"] if old["name"] == row["name"] or set(old["files"]) & set(row["files"])]
    cells = [old["cells"][column] for old in before if column in old["cells"]]
    if not any(has_check(cell) for cell in cells):
        return Fraction(0)
    return max((value for cell in cells if (value := minutes(cell)) is not None), default=None)


def judge(record: Json, base: Json | None, changed: set[str]) -> tuple[list[str], list[str]]:
    """The values over a limit: those the change itself brings, and the open defects. A change brings the time of a
    workflow file or platform check among `changed` that is higher than at the base, and a total that rose in a column
    with such a time. A time the base did not measure proves no change, so it is an open defect, and a total that is
    over the limit only with such times is one too."""
    red: list[str] = []
    defects: list[str] = []

    def proven(column: str) -> Fraction:
        """The total without the times the base did not measure."""
        cells = [(row, row["cells"][column]) for row in record["rows"] if column in row["cells"]]
        times = [minutes(cell) for row, cell in cells if has_check(cell) and value_at(base, row, column) is not None]
        return sum((time for time in times if time is not None), Fraction(0))

    slower = {
        (name, column)
        for row in record["rows"]
        if changed & set(row["files"])
        for column, cell in row["cells"].items()
        if has_check(cell) and (value := minutes(cell)) is not None
        if (before := value_at(base, row, column)) is not None and value > before
        for name in (row["name"], "Total")
    }
    for name, column, value in over_limit(record):
        limit = TOTAL_LIMIT if name == "Total" else RUN_LIMIT
        own = (name, column) in slower
        if own and name == "Total":
            own = proven(column) > limit and proven(column) > total(base, column)
        (red if own else defects).append(f"{name}, {column}: {shown(value)}, at most {limit} min")
    return red, defects


def git(root: Path, *args: str) -> str | None:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else None


class Plain(yaml.SafeLoader):
    """Reads plain values as GitHub does, by YAML 1.2: `no`, `on`, `12:30`, `1_0` and a date are text, `010` is ten."""


def whole_number(_loader: Plain, node: yaml.ScalarNode) -> int:
    text = str(node.value)
    return int(text, {"0o": 8, "0x": 16}.get(text[:2], 10))


Plain.yaml_implicit_resolvers = {
    None: [
        (f"tag:yaml.org,2002:{name}", re.compile(rf"(?:{pattern})\Z"))
        for name, pattern in (
            ("null", "~|null|Null|NULL|"),
            ("bool", "true|True|TRUE|false|False|FALSE"),
            ("int", "[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+"),
            (
                "float",
                r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN)",
            ),
            ("merge", "<<"),
        )
    ]
}
Plain.yaml_constructors = {**yaml.SafeLoader.yaml_constructors, "tag:yaml.org,2002:int": whole_number}


def workflow_files(root: Path) -> dict[str, Json]:
    return {
        path.name: yaml.load(path.read_text(encoding="utf-8"), Loader=Plain)
        for path in sorted((root / WORKFLOWS).iterdir())
        if path.suffix in (".yml", ".yaml")
    }


def with_callers(changed: set[str], files: dict[str, Json]) -> set[str]:
    """The changed workflow files and those that call one of them, whose runs its jobs belong to."""
    while True:
        calls = {
            file
            for file in files
            for job in jobs_in(files, [file]).values()
            if str(job.get("uses") or "").removeprefix(f"./{WORKFLOWS}") in changed
        }
        if calls <= changed:
            return changed
        changed = changed | calls


def platform_checks(root: Path) -> dict[str, Json]:
    path = root / PLATFORM_CHECKS
    if not path.is_file():
        return {}
    return {f"agent/{check['name']}": check for check in json.loads(path.read_text(encoding="utf-8")).get("checks", [])}


def errors_of(root: Path, record: Json) -> list[str]:
    """Everything wrong with the table and its record, apart from the limits."""
    files = workflow_files(root)
    errors = record_errors(record) + file_errors(record, files, list(platform_checks(root)))
    errors += [error for row in record["rows"] for error in deploy_errors(row, files)] + start_errors(record, files)
    if not (root / TABLE).is_file() or (root / TABLE).read_text(encoding="utf-8") != render(record):
        errors.append(STALE)
    return errors


def read_record(root: Path) -> Json:
    """The record of a checkout. A reading an older record holds as a number keeps its digits, as text."""
    record: Json = json.loads((root / RECORD).read_text(encoding="utf-8"), parse_float=str)
    return record


def problems(root: Path) -> tuple[list[str], Json | None]:
    """Everything wrong with the table of a checkout, and its record; None when nothing can be computed from it."""
    if not (root / RECORD).is_file():
        return [f"{RECORD} is missing (rule 8 of docs/a38.md)"], None
    try:
        record = read_record(root)
        wrong = record_errors(record)
        return (wrong, None) if wrong else (errors_of(root, record), record)
    except BROKEN as error:
        what = " ".join(f"{type(error).__name__}: {error}".split())
        return [f"{RECORD}, {PLATFORM_CHECKS} or a workflow file has a wrong shape ({what})"], None


def restore(root: Path, commit: str, target: Path) -> bool:
    """Write the files the check reads as they are at a commit into `target`; False: they could not be read."""
    (target / WORKFLOWS).mkdir(parents=True)
    names = git(root, "ls-tree", "-r", "-z", "--name-only", commit, "--", WORKFLOWS, PLATFORM_CHECKS, TABLE, RECORD)
    for name in (names or "").split("\0"):
        if not name:
            continue
        text = git(root, "show", f"{commit}:{name}")
        if text is None:
            return False
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(text, encoding="utf-8")
    return names is not None


def check(root: Path, base: str | None) -> int:
    errors, record = problems(root)
    red = errors
    defects: list[str] = []
    if base is None:
        defects = judge(record, None, set())[1] if record else []
    else:
        fork = (git(root, "merge-base", base, "HEAD") or "").strip()
        names = git(root, "diff", "--name-only", "--no-renames", "-z", fork) if fork else None
        with tempfile.TemporaryDirectory() as directory:
            then = Path(directory)
            if names is None or not restore(root, fork, then):
                for text in [*errors, f"the change against {base} could not be read"]:
                    print(f"::error title=CI workflow table::{text}")
                return 1 if errors else 2
            paths = set(names.split("\0"))
            old, before = problems(then)
            kept = set(old) - ({STALE} if paths & {TABLE, RECORD} else set())  # who writes the table writes it right
            red, defects = [text for text in errors if text not in kept], [text for text in errors if text in kept]
            if record:
                changed = {path.removeprefix(WORKFLOWS) for path in paths if path.startswith(WORKFLOWS)}
                changed = with_callers(changed, workflow_files(root))
                checks = platform_checks(then) if before else {}
                changed |= {name for name, entry in platform_checks(root).items() if checks.get(name) != entry}
                over, known = judge(record, before, changed)
                red, defects = red + over, defects + known
    for text in red:
        print(f"::error title=CI workflow table::{text}")
    for text in defects:
        print(f"::warning title=CI workflow table, open defect::{text}")
    return 1 if red else 0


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
    """The recorded run of the checks and the one of the deployment, whose jobs the patterns `deploy` name; None for a
    part no job of the run did."""

    def ships_it(job: Json) -> bool:
        return any(re.fullmatch(pattern, job["name"]) for pattern in deploy)

    done = [job for job in jobs if job["conclusion"] == "success"]
    ships = [job for job in done if ships_it(job)]
    checks = [job for job in done if not ships_it(job)]
    head = [run["id"], run["event"]]
    return (
        [*head, run["created_at"], check_end(checks, ships)] if checks else None,
        [*head, min(job["started_at"] for job in ships), max(job["completed_at"] for job in ships)] if ships else None,
    )


def combinations(job: Json) -> tuple[list[str], list[Json]] | None:
    """The keys of the matrix of a job and its combinations as GitHub builds them: each one of the listed values without
    those of `exclude`, and with `include` added to the ones it fits or as new ones. A job without a matrix has one
    empty combination. A list that is an expression stands as that one value, and what `include` may add to it stands
    beside it; None: nothing is known."""
    matrix = (job.get("strategy") or {}).get("matrix") or {}
    if not isinstance(matrix, dict):
        return None
    lists: dict[str, list[Json]] = {
        key: value if isinstance(value, list) else ["${{ }}"] for key, value in matrix.items()
    }
    include, exclude = lists.pop("include", []), lists.pop("exclude", [])
    if not all(isinstance(entry, dict) for entry in include):
        return None
    rows: list[Json] = [dict(zip(lists, values, strict=True)) for values in itertools.product(*lists.values())]
    for out in exclude:
        if isinstance(out, dict):
            rows = [row for row in rows if any(key not in row or row[key] != value for key, value in out.items())]
    if include and not lists:
        rows = []
    added = []
    for entry in include:
        fits: list[Json] = []
        may_fit: list[Json] = []
        for row in rows:
            other = [(row[key], value) for key, value in entry.items() if key in lists and row[key] != value]
            if not other:
                fits.append(row)
            elif all("${{" in f"{here}{value}" for here, value in other):
                may_fit.append({**row, **entry})
        for row in fits:
            row.update(entry)
        rows += may_fit
        added += [] if fits else [dict(entry)]
    return [*lists], rows + added


ANY_TEXT = r"(?:(?! / ).)*"
"""The pattern of a part of a job's name that is not known."""
EXPRESSION = re.compile(r"(\$\{\{(?:[^']|'[^']*')*?\}\})")
"""An expression in a name; a `}}` in a quoted text does not end it."""


def value_pattern(value: Json) -> str:
    """The pattern of a value of a matrix as GitHub writes it into a name."""
    if isinstance(value, dict | list):
        return ANY_TEXT
    if isinstance(value, bool):
        value = str(value).lower()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return ANY_TEXT.join(map(re.escape, EXPRESSION.split("" if value is None else str(value))[::2]))


def outside(text: str, mark: str) -> list[str]:
    """The parts of an expression between the marks that stand in no text and no bracket."""
    parts, depth, quoted, start = [], 0, False, 0
    for at, char in enumerate(text):
        if char == "'":
            quoted = not quoted
        elif quoted:
            continue
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif depth == 0 and text.startswith(mark, at):
            parts.append(text[start:at])
            start = at + len(mark)
    return [*parts, text[start:]]


def matrix_pattern(keys: list[str], row: Json) -> str | None:
    """The pattern of a value of a combination; None: the combination is known and has no such key."""
    value = row
    for key in keys:
        entries = value.items() if isinstance(value, dict) else ()
        found = [entry for name, entry in entries if str(name).casefold() == key.casefold()]
        if not found:  # `listed` gives a matrix of which nothing is known the key ""
            unknown = "" in value if isinstance(value, dict) else "${{" in str(value)
            return ANY_TEXT if unknown else None
        value = found[0]
    return value_pattern(value)


def format_pattern(args: list[str], row: Json) -> str:
    """The pattern of `format('<text with {0}>', <value>)`."""
    text = args[0].strip()
    if not re.fullmatch(r"'(?:[^']|'')*'", text) or "{{" in text or "}}" in text:
        return ANY_TEXT
    values = [expression_pattern(arg, row) for arg in args[1:]]
    parts = re.split(r"\{([0-9]+)\}", text[1:-1].replace("''", "'"))
    return "".join(
        re.escape(part) if at % 2 == 0 else values[int(part)] if int(part) < len(values) else ANY_TEXT
        for at, part in enumerate(parts)
    )


def operand_pattern(text: str, row: Json) -> str | None:
    """The pattern of one operand of `&&` and `||`; None: a key of the matrix the combination does not have."""
    if text.startswith("!") or any(len(outside(text, mark)) > 1 for mark in ("==", "!=", "<", ">")):
        return "(?:true|false)"
    if text.startswith("(") and text.endswith(")"):
        return expression_pattern(text[1:-1], row)
    if re.fullmatch(r"'(?:[^']|'')*'|-?[0-9]+|true|false", text):
        return re.escape(text[1:-1].replace("''", "'") if text.startswith("'") else text)
    call = re.fullmatch(r"format\s*\((.*)\)", text, re.IGNORECASE | re.DOTALL)
    if call:
        return format_pattern(outside(call[1], ","), row)
    path = re.fullmatch(r"matrix((?:\.[\w-]+|\[\s*'[^']*'\s*\])+)", text, re.IGNORECASE)
    if path is None:
        return ANY_TEXT
    return matrix_pattern([dot or key for dot, key in re.findall(r"\.([\w-]+)|\[\s*'([^']*)'\s*\]", path[1])], row)


def expression_pattern(text: str, row: Json) -> str:
    """The pattern of the values an expression in a name can have: a key of the matrix in a combination, a text,
    `format`, and each choice of `<condition> && <value> || <value>`; any other one can have any text."""
    options = outside(text, "||")
    found = []
    conditions: list[str] = []
    for option in options:
        *conditions, last = outside(option, "&&")
        pattern = operand_pattern(last.strip(), row)
        found.append(("" if len(options) > 1 else ANY_TEXT) if pattern is None else pattern)
    found += ["false", "0", ""] if conditions else []  # what a condition that does not hold leaves
    if ANY_TEXT in found:
        return ANY_TEXT
    return found[0] if len(found) == 1 else f"(?:{'|'.join(found)})"


def leaves(value: Json) -> list[str]:
    """The patterns of the single values in a value of a matrix, which GitHub lists one by one behind a name."""
    if isinstance(value, dict):
        value = list(value.values())
    return [leaf for one in value for leaf in leaves(one)] if isinstance(value, list) else [value_pattern(value)]


def suffix_pattern(keys: list[str], row: Json, *, named: bool) -> str:
    """The pattern of the ` (<value>, <value>)` GitHub adds to the name of a job with a matrix. It may leave out what
    `include` added to a combination, and the whole of it when the job is `named` by an expression."""
    if not row:
        return ""
    values = [", ".join(leaves(row))]
    own = leaves([row[key] for key in keys if key in row])
    values += [", ".join(own)] if own else []
    return rf"(?: \((?:{'|'.join(values)})\))" + ("?" if named else "")


def listed(steps: list[tuple[str, Json]], *, check: bool = False) -> str | None:
    """The pattern of the names GitHub lists a job with, given with its name after the jobs that call it: `<name> /
    <job>` for a job of a called workflow, `<name> (<value>)` for one of a matrix, and for an expression its values or
    any text. None for a name of which nothing is known. That of a `check` rules names out, so it stands for every name
    there is then, and has the values of a matrix only where the job has one."""
    patterns = []
    for name, job in steps:
        found = combinations(job)
        keys, rows = found or ([], [{"": "${{ }}"}])
        names = []
        for row in rows:
            texts = EXPRESSION.split(name)
            title = "".join(
                expression_pattern(text[3:-2], row) if text.startswith("${{") else re.escape(text) for text in texts
            )
            if not check and not title.replace(ANY_TEXT, "").strip("\\ "):
                return None
            suffix = suffix_pattern(keys, row, named="${{" in name) if check else rf"(?: \({ANY_TEXT}\))?"
            # the unknown name of a check may even hold the ` / ` of a job below another one
            names.append((title + suffix).replace(ANY_TEXT, ".*") if check else title + suffix)
        patterns.append(f"(?:{'|'.join(dict.fromkeys(names))})")
    # a job that calls a workflow, or one of another repository of which only the name is known, may have jobs below it
    below = bool(steps) and ("uses" in steps[-1][1] or not steps[-1][1])
    return " / ".join(patterns) + (r"(?: / .*)?" if below else "")


def job_patterns(row: Json, files: dict[str, Json]) -> list[str]:
    """The patterns of the names GitHub lists the deployment jobs of a row with. A name that could also be the one of a
    check is none of them: what cannot be told apart counts as a check."""
    jobs, deploy = jobs_in(files, row["files"]), row.get("deploy_jobs", [])

    def steps(path: str) -> list[tuple[str, Json]]:
        found = resolve(path, jobs, files) or []
        return [(str(beside[name].get("name", name)), beside[name]) for name, beside in found]

    checks = [
        listed(steps(path), check=True)
        for path in check_paths(jobs, files, deploy)
        if not any(one.startswith(f"{path}/") for one in deploy)  # a caller whose other jobs cannot be read
    ]
    known = rf"(?!(?:{'|'.join(filter(None, checks))})$)" if checks else ""
    patterns = [listed(steps(path)) for path in deploy if steps(path)]
    return [known + pattern for pattern in patterns if pattern]


def check_paths(jobs: dict[str, Json], files: dict[str, Json], deploy: list[str], above: str = "") -> list[str]:
    """The jobs, also those of a called workflow, that are none of the deployment jobs."""
    found = []
    for name, job in jobs.items():
        if above + name in deploy:
            continue
        inner = called(job, files)
        found += check_paths(inner, files, deploy, f"{above}{name}/") if inner else [above + name]
    return found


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
    """The cell of a row and a column from the newest successful runs. A part no run did is left out. Without any run
    the checks stay `not measured`, and so does a deployment where the cell already had one or the workflow does
    nothing else: a workflow that deploys from one branch shows none on the others."""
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
    had_one = "deploy" in row["cells"].get(column, {}) or not others
    return ({"runs": checks} if checks or (not runs and others) else {}) | (
        {"deploy": {"runs": ships}} if ships or (not runs and had_one) else {}
    )


def measure(root: Path, get: Get, repo: str, since: str | None) -> None:
    """Replace every cell by its newest runs, then write the record and the table. The row of a platform check keeps its
    times: no run of GitHub Actions holds them."""
    record = read_record(root)
    files = workflow_files(root)
    for row in record["rows"]:
        if any(file not in files for file in row["files"]):
            print(f"{row['name']}: no workflow file, its times stay")
            continue
        deploy = job_patterns(row, files)
        others = bool(check_paths(jobs_in(files, row["files"]), files, row.get("deploy_jobs", [])))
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
        write(args.root, read_record(args.root))
        return 0
    measure(args.root, github(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")), args.repo, args.since)
    return 0


if __name__ == "__main__":
    sys.exit(main())
