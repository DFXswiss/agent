"""The commands of `scripts/harness_eval.py`."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from agent_guest.schema import SchemaSet
from harness_evals import agent, candidate, gateway, isolation, judge, report
from harness_evals.cases import REPO_ROOT, SET, Case, CaseError, load, load_all
from harness_evals.grading import GRADERS, proof
from harness_evals.trial import CONTRACTS, Setup, Trial

CASES = SET / "cases"
BASELINE = SET / "baseline" / "develop.json"
VALIDATION = GRADERS / "validation.json"
SESSIONS = Path("/srv/sessions")
PRIVATE = Path("/var/lib/harness-eval")
MINUTES = 85
"""A test VM works at most 88 minutes; the rest is for what a trial does after its session."""
AFTER_S = 120
"""What a trial may need besides the time limit of its session: setup, checks and judge."""
SHARD_RE = re.compile(r"([1-9]\d*)/([1-9]\d*)")
OK, FAILED, REFUSED = 0, 1, 2


def shard(text: str) -> tuple[int, int]:
    found = SHARD_RE.fullmatch(text)
    if found is None or int(found[1]) > int(found[2]):
        raise argparse.ArgumentTypeError(f"{text!r} is no i/n with 1 <= i <= n")
    return int(found[1]), int(found[2])


def positive(text: str) -> int:
    if not text.isascii() or not text.isdigit() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"{text!r} is no positive number")
    return int(text)


def plan(cases: Sequence[Case], repetitions: int, part: tuple[int, int]) -> list[tuple[Case, int]]:
    """The trials of one shard: a repetition of every case before the next one, so an early end keeps every case."""
    every = [(case, number) for number in range(1, repetitions + 1) for case in cases]
    index, count = part
    return every[index - 1 :: count]


def commit_of(root: Path = REPO_ROOT) -> str:
    """The commit of the working tree, `unknown` in a copy without version control."""
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=False)
    except OSError:
        return "unknown"
    return done.stdout.strip() if done.returncode == 0 else "unknown"


def work(
    trials: Sequence[tuple[Case, int]],
    setup: Setup,
    facts: Mapping[str, Any],
    out: Path,
    *,
    minutes: float,
    clock: Callable[[], float] = time.monotonic,
) -> report.Report:
    """Run the trials that fit into `minutes`; the report is written after every one of them."""
    until = clock() + 60 * minutes
    done: list[dict[str, Any]] = []
    waiting = list(trials)
    skipped: list[tuple[Case, int]] = []

    def written() -> report.Report:
        rest = [{"case": case.id, "repetition": number} for case, number in (*skipped, *waiting)]
        found = report.build(facts, done, rest)
        report.write(out, found)
        return found

    found = written()
    while waiting:
        case, number = waiting.pop(0)
        if clock() + case.facts["limit_seconds"] + AFTER_S > until:
            skipped.append((case, number))
            continue
        done.append(attempt(case, number, setup))
        print(f"{case.id} {number}: {outcome(done[-1])}", flush=True)
        found = written()
    return found


def attempt(case: Case, number: int, setup: Setup) -> dict[str, Any]:
    """One trial; a defect of the runner leaves the trial out with its cause and never ends the run."""
    try:
        return Trial(case, number, setup).run()
    except Exception as error:
        cause = f"runner: {type(error).__name__}: {error}"[:500].replace(setup.access.token, "[hidden]")
        empty = {"turns": 0, "tokens": dict.fromkeys(agent.TOKENS, 0), "seconds": 0.0, "timed_out": False, "gaps": []}
        return {"case": case.id, "digest": case.digest, "repetition": number, "left_out": cause} | empty


def outcome(trial: Mapping[str, Any]) -> str:
    if trial["left_out"] is not None:
        return f"left out: {trial['left_out']}"
    return f"{'pass' if trial['pass'] else 'fail'} after {trial['seconds']:.0f} s"


def _judge(access: gateway.Access, model: str) -> tuple[gateway.Gateway, judge.Judge]:
    key = secrets.token_hex(32)
    door = gateway.Gateway(socket.create_server(("127.0.0.1", 0)), access, key)
    return door, judge.Judge(door.url, key, model)


def _access(problems: list[str]) -> gateway.Access | None:
    try:
        return gateway.access_from(os.environ)
    except gateway.AccessMissing as error:
        problems.append(str(error))
        return None


def _refused(problems: Sequence[str]) -> int:
    print("nothing was started:", *(f"- {problem}" for problem in problems), sep="\n", file=sys.stderr)
    return REFUSED


def run(options: argparse.Namespace) -> int:
    problems: list[str] = []
    access = _access(problems)
    problems += isolation.missing()
    if options.judge_model is not None and judge.same_model(options.model, options.judge_model):
        problems.append("the judge is the model under test: name another --judge-model")
    cases: list[Case] = []
    try:
        cases = load_all(options.cases_dir, options.cases)
    except CaseError as error:
        problems.append(str(error))
    if options.judge_model is None and any(case.facts["judge"] for case in cases):
        problems.append("the cases hold questions for a judge: name --judge-model, or --no-judge to leave them out")
    binary = options.agent_binary
    out = options.out.resolve()
    hidden = [REPO_ROOT, out, PRIVATE, Path(isolation.WORKSPACE)]
    if binary is not None and not binary.is_file():
        problems.append(f"there is no program {binary}")
    elif binary is not None and any(binary.resolve().is_relative_to(path) for path in hidden):
        problems.append(f"{binary} lies in a directory no session sees: put the program elsewhere")
    if problems or access is None:
        return _refused(problems)
    if binary is None:
        try:
            binary = agent.program()
        except (agent.ProgramError, OSError) as error:
            return _refused([str(error)])
    transcripts = out / "transcripts"
    skills = candidate.read_skills(options.skills)
    for path in (transcripts, SESSIONS, PRIVATE):
        path.mkdir(parents=True, exist_ok=True)
    judging = options.judge_model or None
    door, ask = _judge(access, judging) if judging else (None, None)
    setup = Setup(
        sessions=SESSIONS,
        private=PRIVATE,
        transcripts=transcripts,
        binary=binary.resolve(),
        version=agent.pinned()[0],
        access=access,
        model=options.model,
        isolation=lambda name: isolation.Namespaces(name, hidden, [SESSIONS]),
        ask=ask,
        skills=skills,
    )
    facts = {
        "harness": candidate.version(skills),
        "commit": options.commit or commit_of(),
        "model": options.model,
        "judge_model": judging,
    }
    try:
        found = work(plan(cases, options.repetitions, options.shard), setup, facts, out, minutes=options.minutes)
    finally:
        if door is not None:
            door.close()
    print(report.markdown(found))
    return OK if found["summary"]["counted"] else FAILED


def merge(options: argparse.Namespace) -> int:
    found = report.merge([report.read(path) for path in options.reports])
    report.write(options.out, found)
    print(report.markdown(found))
    return OK


def compare(options: argparse.Namespace) -> int:
    found = report.compare(report.read(options.report), report.read(options.baseline))
    if options.out is not None:
        options.out.write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    print(report.difference_markdown(found))
    return OK


def notes(case: Case, contracts: SchemaSet) -> list[str]:
    """What the contracts of the platform do not know in the scripted answers and the reference of a case."""
    found = []
    for origin, items in (("scripted", case.facts["operations"]), ("reference", case.reference_operations)):
        for item in items:
            kind, after = item["type"], item.get("after")
            if after is not None and not (CONTRACTS / "ops" / f"{after}.params.json").is_file():
                found.append(f"{origin} answer of {kind} waits for {after}, which is not in the contracts")
            if "." not in kind:
                continue  # a tool, not an operation
            if not (CONTRACTS / "ops" / f"{kind}.params.json").is_file():
                found.append(f"{origin} operation {kind} is not in the contracts")
            elif origin == "reference" and contracts.errors(f"ops/{kind}.params.json", item.get("params", {})):
                found.append(f"{origin} parameters of {kind} do not match the contract")
    return found


def check_cases(options: argparse.Namespace) -> int:
    contracts, broken = SchemaSet(CONTRACTS), 0
    names = options.cases or sorted(path.parent.name for path in options.cases_dir.glob("*/case.json"))
    for name in names:
        try:
            case = load(options.cases_dir / name)
            problems, hints = proof(case), notes(case, contracts)
        except (CaseError, OSError, ValueError) as error:
            problems, hints = [str(error)], []
        broken += bool(problems)
        print(f"{name}: {'defective' if problems else 'ok'}")
        for line in (*(f"- {problem}" for problem in problems), *(f"note: {hint}" for hint in hints)):
            print(f"  {line}")
    print(f"{len(names)} cases, {broken} defective")
    return FAILED if broken or not names else OK


def validate_judge(options: argparse.Namespace) -> int:
    problems: list[str] = []
    access = _access(problems)
    if access is None:
        return _refused(problems)
    items = json.loads(options.sample.read_text(encoding="utf-8"))
    door, ask = _judge(access, options.judge_model)
    with closing(door):
        found = judge.validate(items, ask)
    if options.out is not None:
        text = json.dumps(found | {"judge_model": options.judge_model}, indent=2, ensure_ascii=False)
        options.out.write_text(text + "\n", encoding="utf-8")
    print(report.validation_markdown(found, options.judge_model))
    return OK if found["answered"] else FAILED


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description="Eval set of the session harness (evals/harness/README.md).")
    commands = top.add_subparsers(required=True, metavar="COMMAND")

    one = commands.add_parser("run", help="run trials, as root in a test VM")
    one.set_defaults(work=run)
    one.add_argument("--cases", nargs="+", metavar="ID", help="only these cases")
    one.add_argument("--cases-dir", type=Path, default=CASES)
    one.add_argument("--repetitions", type=positive, default=1)
    one.add_argument("--model", required=True, help="the model under test")
    judges = one.add_mutually_exclusive_group()
    judges.add_argument("--judge-model", help="the judge, another model than --model")
    judges.add_argument("--no-judge", dest="judge_model", action="store_const", const="")
    one.add_argument("--shard", type=shard, default=(1, 1), metavar="I/N", help="only this part of the trials")
    one.add_argument("--out", type=Path, required=True, metavar="DIR", help="report.json, report.md and transcripts/")
    one.add_argument("--minutes", type=positive, default=MINUTES, help="start no trial that may end later")
    one.add_argument("--skills", type=Path, metavar="DIR", help="organization skills, one directory with SKILL.md each")
    one.add_argument("--agent-binary", type=Path, metavar="FILE", help="instead of the pinned program")
    one.add_argument("--commit", help="the commit of the working tree, where it holds no version control")

    two = commands.add_parser("merge", help="join the reports of several runs")
    two.set_defaults(work=merge)
    two.add_argument("reports", nargs="+", type=Path, metavar="REPORT")
    two.add_argument("--out", type=Path, required=True, metavar="DIR")

    three = commands.add_parser("compare", help="the difference to the baseline")
    three.set_defaults(work=compare)
    three.add_argument("report", type=Path)
    three.add_argument("--baseline", type=Path, default=BASELINE)
    three.add_argument("--out", type=Path, metavar="FILE", help="the difference as JSON")

    four = commands.add_parser("check-cases", help="every reference passes and every unchanged start fails")
    four.set_defaults(work=check_cases)
    four.add_argument("--cases", nargs="+", metavar="ID")
    four.add_argument("--cases-dir", type=Path, default=CASES)

    five = commands.add_parser("validate-judge", help="the judge against the labelled sample")
    five.set_defaults(work=validate_judge)
    five.add_argument("--judge-model", required=True)
    five.add_argument("--sample", type=Path, default=VALIDATION)
    five.add_argument("--out", type=Path, metavar="FILE", help="the figures as JSON")
    return top


def main(argv: Sequence[str] | None = None) -> int:
    options = parser().parse_args(argv)
    try:
        return int(options.work(options))
    except report.ReportError as error:
        print(error, file=sys.stderr)
        return REFUSED
