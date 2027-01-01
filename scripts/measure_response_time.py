"""Measure one endpoint of the hub alone and enter its row in the response-time file.

    python scripts/measure_response_time.py "GET /v1/tasks/{task}" [--dry-run]

One run measures one endpoint and depends on no other run:

- It starts a PostgreSQL server of its own on a free port in a temporary directory and removes it at the end. It needs
  the server's programs (`apt-get install -y postgresql`) and the packages of the tests
  (`pip install -e ".[platform,platform-test]"`), and nothing that another run made.
- An endpoint with a line in `tests/platform/hub/calls/lines.py` (role, path values, query, body) is measured by the
  call of that line, sent alone to a hub on a database of its own; only the answer the line names counts.
- For every other endpoint it runs one test of `tests/platform/hub` that calls the endpoint, alone. The test starts its
  own hub on a database of its own and fills it itself. The tests that hold a time bound come first, because they fill
  the database like production's; then the others.
- The first test in which the hub answers the endpoint with success decides. The value is the hub's own figure of its
  newest such answer (`scripts/response_times_recorder.py`).
- A row of measured work (`WORK <name>`, `measured-work.csv` beside the file) is measured by the one test that file
  names for it. That test may measure the work several times, each figure a line `hub.measured`; the slowest one is the
  value, because the bound holds for each.
- It changes only the row of this endpoint. Two runs may go at the same time, also in one checkout: writing the file
  waits for a lock (`scripts/response_times.py`).
- Its last line of standard output is the hub's own line of the measurement. A test VM keeps no file, so the checkout
  that commits the row takes that line: `python3 scripts/response_times.py` reads it from standard input.

A value over the maximum of its row is entered and named. When the deciding test fails, for example because its bound is
broken, the value is entered as well, since the answer was real; no other test is tried in its
place. Every test that failed on the
way is named and the run ends with 1, so none hides it. Exit code: 0 measured, 1 measured and a test failed, 2 not
measured, with the reason; the file is unchanged then. `--dry-run` only names the tests. The scenes of `VOLUME` are
never among the tests of one endpoint: they need the machine alone and run only as follows.

    python scripts/measure_response_time.py --volume [<file or test of tests/platform/hub/volume> ...] [--dry-run]

measures at a volume like production's (ADR-1191 section 6, ADR-3753): it runs the scenes of `VOLUME` (all of them
without a path) as one measuring run (`-m volume`, the recorder loaded) on a PostgreSQL server of its own, and enters
every route they answered with success with the slowest of its requests, never the newest alone (`response_times.py`,
`update`). Like `--keep-production`, a row of a production value over the bound stays unless the scene was slower.
Each value over the bound goes into `volume-values.csv` beside the list, and each route measured within it leaves
that file, so the small database of a later single measurement replaces a slow row of the scenes only after a time
(`--keep-production`, `update` with `volume`). Being a measuring run, a scene fails for every statement over its
maximum, of a request or of a job (`tests/platform/hub/statement_budget.py`, `JUDGES`), and for every request,
statement, step of a job or lock hold that its own report names over its bound (`tests/platform/hub/volume/overrun.py`);
the run then ends with 1 and names each of them, after the rows were entered. Standard output ends with the line of each
route's slowest request, with the time of its newest request in front and the mark `scene=volume` behind (`slowest`),
which `python3 scripts/response_times.py --keep-production` enters in a checkout that keeps no file of the run as the
same row and the same value of `volume-values.csv`, as the run's own checkout does. A scene builds millions of rows: run
it only where the repository's rules let a run have the machine alone (CONTRIBUTING.md, the test marked `volume`).
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path("tests", "platform", "hub")
LINES = TESTS / "calls" / "lines.py"
CALLS = f"{TESTS / 'calls' / 'test_calls.py'}::"
VOLUME = TESTS / "volume"
"""The scenes at a volume like production's, measured with `--volume` alone."""
VOLUME_OPTIONS = ("-m", "volume", "-n", "0")
"""What a measuring run of the scenes adds: the tests marked `volume`, one after the other (`make platform-volume`)."""
POSTGRES = "AGENT_HUB_TEST_POSTGRES"
RECORDER = "response_times_recorder"
WORK = "docs/platform/measurements/measured-work.csv"
"""Where the measured work is named, beside the response-time file (`scripts/response_times.py`, `WORK_FILE`)."""
SEGMENT = "x"
"""What stands for a value a test puts into a path."""
Named = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


class Unmeasured(Exception):
    """The endpoint was not measured; the message says why."""


def loaded(file: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"measure_{file.stem}", file)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


times = loaded(Path(__file__).with_name("response_times.py"))


def pattern(path: str) -> re.Pattern[str]:
    """The addresses of a route: `{name}` is one segment, `{name:path}` any rest, a query may follow."""
    parts = re.split(r"(\{[^}]*\})", path)
    text = "".join(
        (".+" if part.endswith(":path}") else "[^/?]+") if part.startswith("{") else re.escape(part) for part in parts
    )
    return re.compile(rf"{text}(?:\?.*)?")


def addresses(node: ast.AST) -> set[str]:
    """The texts of `node` that look like an address of the hub, a value put into one as `SEGMENT`."""
    found = set()
    inside: set[int] = set()
    for item in ast.walk(node):
        if isinstance(item, ast.JoinedStr):
            inside.update(id(value) for value in item.values)
            found.add("".join(str(v.value) if isinstance(v, ast.Constant) else SEGMENT for v in item.values))
        elif isinstance(item, ast.Constant) and isinstance(item.value, str) and id(item) not in inside:
            found.add(item.value)
    return {text for text in found if text.startswith("/")}


def tests_of(source: str) -> dict[str, tuple[set[str], set[str]]]:
    """Every test of a file (`test_a`, `TestB::test_a`) with the addresses and the names it uses, through the functions
    and constants of the same file as well."""
    tree = ast.parse(source)
    parts: dict[str, ast.AST] = {}
    found: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, Named):
            parts[node.name] = node
        elif isinstance(node, ast.Assign):
            parts.update({target.id: node for target in node.targets if isinstance(target, ast.Name)})
        inner = node.body if isinstance(node, ast.ClassDef) and node.name.startswith("Test") else [node]
        for item in inner:
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and item.name.startswith("test_"):
                found[item.name if item is node else f"{node.name}::{item.name}"] = item  # type: ignore[attr-defined]
    direct = {
        name: (
            addresses(node),
            {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
            | {item.arg for item in ast.walk(node) if isinstance(item, ast.arg)}
            | {item.attr for item in ast.walk(node) if isinstance(item, ast.Attribute)},
        )
        for name, node in (*parts.items(), *found.items())
    }
    answer = {}
    for test in found:
        texts, names, todo = set[str](), set[str](), [test]
        seen = {test}
        while todo:
            here, used = direct[todo.pop()]
            texts |= here
            names |= used
            fresh = {name for name in used if name in parts and name not in seen}
            seen |= fresh
            todo += sorted(fresh)
        answer[test] = (texts, names)
    return answer


def line_of(endpoint: str, root: Path = ROOT) -> str | None:
    """The pytest ID of the call of the endpoint's line (`LINES`), None without one."""
    file = root / LINES
    if not file.exists():
        return None
    try:
        test = loaded(file).test_of(endpoint)
    except ImportError as error:
        raise Unmeasured(f"{error}: pip install -e '.[platform,platform-test]'") from error
    return None if test is None else CALLS + test


def candidates(endpoint: str, root: Path = ROOT) -> list[str]:
    """The pytest IDs that measure the endpoint: the call of its line alone, or else the tests that name an address and
    the method of the endpoint, those with a time bound first, then the ones with the fewest addresses, which do the
    least besides."""
    line = line_of(endpoint, root)
    if line is not None:
        return [line]
    method, _, path = endpoint.partition(" ")
    wanted = pattern(path)
    start = path.partition("{")[0]
    ranked = []
    for file in sorted((root / TESTS).rglob("test_*.py")):
        if root / VOLUME in file.parents:  # a scene needs the machine alone (`--volume`)
            continue
        source = file.read_text(encoding="utf-8")
        if start not in source:
            continue
        timed = "mark.timing" in source
        for test, (texts, names) in tests_of(source).items():
            if any(wanted.fullmatch(text) for text in texts):
                # a client's call names the method (`client.get`, `client.request("GET", ...)`); a helper may hide it
                hidden = method.lower() not in names
                ranked.append((hidden, not timed, len(texts), f"{file.relative_to(root)}::{test}"))
    return [test for *_, test in sorted(ranked)]


def programs() -> Path:
    """The directory of PostgreSQL's server programs, the newest version."""
    found = shutil.which("initdb")
    if found:
        return Path(found).parent
    installed = sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"), key=lambda path: int(path.parts[-3]))
    if not installed:
        raise Unmeasured("no PostgreSQL server here: apt-get install -y postgresql")
    return installed[-1].parent


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextlib.contextmanager
def server() -> Iterator[str]:
    """The connection string of a PostgreSQL server of this run alone; it and its data are gone at the end."""
    binaries = programs()
    with times.scratch("response-time-") as directory:
        data = Path(directory, "data")
        data.mkdir()
        prefix: list[str] = []
        if os.geteuid() == 0:  # the server refuses to run as root
            shutil.chown(directory, "postgres")
            shutil.chown(data, "postgres")
            prefix = ["runuser", "-u", "postgres", "--"]

        def run(*command: str) -> None:
            done = subprocess.run(
                [*prefix, *command], cwd=directory, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False
            )
            if done.returncode:
                raise Unmeasured(f"PostgreSQL: {done.stderr.decode(errors='replace').strip()[-500:]}")

        port = free_port()
        run(str(binaries / "initdb"), "-D", str(data), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C")
        options = f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={directory}"
        control = str(binaries / "pg_ctl")
        try:
            run(control, "-D", str(data), "-w", "-l", f"{directory}/log", "-o", options, "start")
            yield f"postgresql://postgres@127.0.0.1:{port}/postgres"
        finally:
            try:
                run(control, "-D", str(data), "-w", "-m", "immediate", "stop")
            except (Unmeasured, OSError) as error:  # the measurement stands; a failed start may leave nothing to stop
                print(f"the server was not stopped: {error}", file=sys.stderr)


def run_test(test: str | Sequence[str], postgres: str, log: Path, options: Sequence[str] = ()) -> int:
    """Run one test alone, or the scenes of a sequence `test` with `options`, its request lines recorded in `log`;
    pytest's exit code."""
    targets = [test] if isinstance(test, str) else list(test)
    command = [
        *(sys.executable, "-m", "pytest", "-c", "tests/platform/pytest.ini", "--confcutdir=tests/platform"),
        *("-q", "-p", "no:cacheprovider", "-p", RECORDER, *options, *targets),
    ]
    paths = [str(ROOT / "scripts"), *filter(None, [os.environ.get("PYTHONPATH")])]
    env = {**os.environ, POSTGRES: postgres, "AGENT_RESPONSE_TIMES_LOG": str(log), "PYTHONPATH": os.pathsep.join(paths)}
    return subprocess.run(command, cwd=ROOT, env=env, check=False, stdout=sys.stderr).returncode


def chosen(endpoint: str, lines: Sequence[str]) -> str | None:
    """The line of `lines` that measures `endpoint`, None without one: the newest answer of a route, and the slowest
    figure of measured work, whose test may measure it several times."""
    if not endpoint.startswith(f"{times.WORK} "):
        found, _ = times.newest(lines)
        row = found.get(endpoint)
        return None if row is None else next(line for line in lines if times.measurement(line) == row)
    figures = [
        (row, line) for line in lines if (row := times.measurement(line)) is not None and row.endpoint == endpoint
    ]
    if not figures:
        return None
    return str(max(figures, key=lambda figure: float(figure[0].duration_ms))[1])


def measure(endpoint: str, tests: Sequence[str], file: Path) -> int:
    """Run the tests until the hub answered the endpoint in one, and enter that measurement; 0, or 1 when one of the
    tests that ran failed."""
    failed = 0
    with server() as postgres, times.scratch("response-time-log-") as directory:
        for number, test in enumerate(tests):
            log = Path(directory, f"{number}.log")
            code = run_test(test, postgres, log)
            if code:
                print(f"the test failed: {test}", file=sys.stderr)
                failed = 1
                if test.startswith(CALLS):  # an answer of its preparation is none of the call
                    raise Unmeasured(f"the call of its line in {LINES} was not answered as the line says")
            lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
            line = chosen(endpoint, lines)
            if line is None:
                continue
            row = times.measurement(line)
            # that line alone: a test may first measure what it compares the endpoint with, which is no call of it
            replaced, added, *_ = times.update(file, [line], [endpoint])
            if not replaced + added:
                raise Unmeasured("the file already holds a measurement as new: is the clock of this machine right?")
            judged = times.limited(row, times.file_rows(file).get(endpoint))
            over = "" if times.within(judged) else f", over its maximum of {judged.maximum:g} ms"
            print(f"{endpoint}: {row.duration_ms} ms{over}, measured {times.written(row.measured_at)} in {test}")
            print(line)
            return failed
    if endpoint.startswith(f"{times.WORK} "):
        raise Unmeasured(f"its test wrote no line `hub.measured work={endpoint.partition(' ')[2]}`")
    raise Unmeasured(f"no successful answer in the {len(tests)} tests that name it: add a line to {LINES}")


def slowest(lines: Sequence[str]) -> list[str]:
    """The line of the slowest request of every endpoint in `lines`, sorted by endpoint; of two as slow the first. It
    carries the timestamp of the endpoint's newest request, the end of the window the run judged, as the row the run
    entered does (`response_times.py`, `fed`): fed again, the line gives that row, never an older one. It ends with
    `VOLUME_MARK`, so the checkout it is fed into also gives `volume-values.csv` the run's value (`update`)."""
    found: dict[str, tuple[float, str]] = {}
    last: dict[str, tuple[Any, str]] = {}
    for line in lines:
        row, parts = times.measurement(line), times.LINE.match(line) or times.WORK_LINE.match(line)
        if row is None or parts is None:
            continue
        name, at, rest = row.endpoint, parts.group("at"), line[parts.end("at") :]
        if name not in found or float(row.duration_ms) > found[name][0]:
            found[name] = (float(row.duration_ms), rest)
        if name not in last or times.newer(row, last[name][0]):
            last[name] = (row, at)
    marked = (
        (last[name][1] + rest).rstrip() + ("" if times.VOLUME_LINE.search(rest) else times.VOLUME_MARK)
        for name, (_, rest) in sorted(found.items())
    )
    return list(marked)


def measure_volume(scenes: Sequence[str], file: Path) -> int:
    """Run the scenes as one measuring run and enter the slowest request of every route they answered (module
    docstring); 0, or 1 when a scene failed, which a request, a statement or a step of a job over its maximum does
    there."""
    with server() as postgres, times.scratch("response-time-log-") as directory:
        log = Path(directory, "volume.log")
        code = run_test(scenes, postgres, log, VOLUME_OPTIONS)
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    if not lines:
        raise Unmeasured(f"the scenes answered no request with success (pytest ended with {code})")
    replaced, added, skipped, foreign, over = times.update(file, lines, times.endpoints(), keep=True, volume=True)
    print(f"{file}: {replaced} rows replaced, {added} added, {skipped} hub.request lines skipped", file=sys.stderr)
    for name in foreign:
        print(f"left out, no route of the hub: {name}", file=sys.stderr)
    for text in over:
        print(f"over {text}", file=sys.stderr)
    if code:
        print(f"the scenes failed (pytest ended with {code}): their output names why and each overrun", file=sys.stderr)
    print("\n".join(slowest(lines)))
    return 1 if code else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure one endpoint of the hub alone and enter its row.")
    parser.add_argument("endpoint", nargs="?", help='the endpoint as the file names it, for example "GET /v1/x/{y}"')
    parser.add_argument("--file", type=Path, default=times.FILE, help="the response-time file (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true", help="only name the tests, in their order")
    parser.add_argument(
        "--volume", nargs="*", metavar="SCENE", help=f"measure the scenes of {VOLUME} (all without a SCENE) instead"
    )
    args = parser.parse_args(argv)
    if (args.endpoint is None) == (args.volume is None):
        parser.error("name one endpoint or --volume")
    if args.volume is not None:
        return volume(args.volume or [str(VOLUME)], args.file, args.dry_run)
    try:
        work = times.work_of(args.file)
        if args.endpoint not in set(times.endpoints()) | set(work):
            raise Unmeasured(f"no endpoint of the hub (docs/platform/hub-call-inventory/routes/) and no work of {WORK}")
        tests = [work[args.endpoint]] if args.endpoint in work else candidates(args.endpoint)
        if not tests:
            raise Unmeasured(f"no test of {TESTS} calls it: add a line to {LINES}")
        if args.dry_run:
            print("\n".join(tests))
            return 0
        return measure(args.endpoint, tests, args.file)
    except (Unmeasured, OSError, ValueError, LookupError) as error:  # another form of the file, no user postgres
        print(f"{args.endpoint}: not measured: {error}", file=sys.stderr)
        return 2


def volume(scenes: Sequence[str], file: Path, dry_run: bool) -> int:
    """`--volume`: the scenes, each a path or a test of `VOLUME` below the root of the checkout, named with `dry_run`,
    else measured."""
    try:
        place = (ROOT / VOLUME).resolve()
        outside = [scene for scene in scenes if not (ROOT / scene.partition("::")[0]).resolve().is_relative_to(place)]
        if outside:
            raise Unmeasured(f"no scene of {VOLUME}: {', '.join(outside)}")
        if dry_run:
            print("\n".join(scenes))
            return 0
        return measure_volume(scenes, file)
    except (Unmeasured, OSError, ValueError, LookupError) as error:
        print(f"the volume scenes: not measured: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
