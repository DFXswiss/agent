"""The endpoints a pull request touches, and whether it measured each of them again.

    python scripts/response_times_touched.py [--base <commit>] [--list]

An endpoint is touched when the pull request changes its handler, or a function or class the handler calls itself (one
step, also one it hands on, as in `asyncio.to_thread(_list, ...)`), or when it adds the endpoint. Nothing further away
counts: what a change causes there is found by the release check, which asks for every endpoint within its hours
(`scripts/response_times_check.py`). Comments and docstrings are no change.

Code that serves more than `SHARED` endpoints is shared code (`path_id`, `HubError`, the page of the web client). A
change of it touches no endpoint by itself; the report names it with its count and does not fail for it.

The change is what differs between the checkout and its merge base with `origin/develop` (`--base` names another
commit). Each touched endpoint needs a row in `docs/platform/measurements/response-times.csv` with a newer measurement
than the base has: `scripts/measure_response_time.py "<endpoint>"` makes and enters it. When the base measured the same
endpoint later and the branch took the base in, the newer row of the base stays, and the endpoint still counts as
measured again: a commit of the branch entered a measurement of it (`renewed`). A row older than that one is none. So a
head that only takes the base in needs no new measurement (ADR-2930). The value itself is not judged
here; one over the maximum of its endpoint is named. A row whose `ignored_until` lies ahead, by at most 30
days, holds nothing back and is named with that time; one further ahead or unreadable, in any row, is refused.
`--list` only prints the touched
endpoints, one per line. Exit code: 0 every touched endpoint is measured again or ignored, 1 one is not, 2 not judged
(no git history of the base, a file of another form).

The rule itself is in `images/harness/topics/tests.md`. This script
runs in the light check of every pull request (`scripts/light_consistency.py platform`) and imports the app for its
routes; it starts no hub and measures nothing.
"""

from __future__ import annotations

import argparse
import ast
import functools
import importlib.util
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

SHARED = 10
"""Code that more endpoints than this use is shared code and touches none of them by itself."""
SOURCE = "src/"
Function = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package)."""
    spec = importlib.util.spec_from_file_location(f"touched_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass looks its module up while the module runs
    spec.loader.exec_module(module)
    return module


times = beside("response_times")
raises = beside("runner_raises")


class Place(NamedTuple):
    """A function or class at the top of a file."""

    path: str
    name: str


class Report(NamedTuple):
    touched: list[str]
    """The touched endpoints, sorted by path and method."""
    shared: dict[Place, int]
    """The changed shared code, with the count of the endpoints it serves."""


def endpoint_of(method: str, path: str) -> str:
    """The endpoint as the response-time file names it (`times.endpoints`)."""
    return f"{'GET' if method == 'WEBSOCKET' else method} {path}"


def handlers() -> dict[str, Place]:
    """The handler of every endpoint of the hub's app."""
    from agent_hub.app import collect_routes, discovered_routers  # noqa: PLC0415 - `--help` runs without them too

    found: dict[str, Place] = {}
    for route in collect_routes(discovered_routers()):
        methods = set(getattr(route, "methods", None) or {"WEBSOCKET"})
        handler = vars(route)["endpoint"]  # every route of the hub has one
        place = Place(f"{SOURCE}{handler.__module__.replace('.', '/')}.py", handler.__qualname__)
        for method in methods - {"HEAD"} or methods:
            found[endpoint_of(method, str(getattr(route, "path", "")))] = place
    return found


class Files:
    """The Python files of one state of the tree by path; None for a file it does not have."""

    def __init__(self, root: Path, instead: Mapping[str, str | None] | None = None) -> None:
        self.root = root
        self.instead = instead or {}

    @functools.cache  # noqa: B019 - two objects per run
    def tree(self, path: str) -> ast.Module | None:
        if path in self.instead:
            text = self.instead[path]
        else:
            file = self.root / path
            text = file.read_text(encoding="utf-8") if file.is_file() else None
        return None if text is None else ast.parse(text)

    @functools.cache  # noqa: B019
    def functions(self, path: str) -> dict[str, Function]:
        tree = self.tree(path)
        return {node.name: node for node in tree.body if isinstance(node, Function)} if tree else {}

    @functools.cache  # noqa: B019
    def imports(self, path: str) -> dict[str, tuple[str, str | None]]:
        """What each imported name of the file is: `(module, name in it)`, or `(module, None)` for `import a as b`."""
        found: dict[str, tuple[str, str | None]] = {}
        for node in ast.walk(self.tree(path) or ast.Module([], [])):
            if isinstance(node, ast.ImportFrom):
                module = self.module_of(path, node)
                found.update({item.asname or item.name: (module, item.name) for item in node.names})
            elif isinstance(node, ast.Import):
                found.update({item.asname: (item.name, None) for item in node.names if item.asname})
        return found

    @staticmethod
    def module_of(path: str, node: ast.ImportFrom) -> str:
        """The full name of the module the file `path` imports from; a relative import (`from . import store`) starts
        at the package of the file."""
        if not node.level:
            return node.module or ""
        package = path.removeprefix(SOURCE).split("/")[: -node.level]
        return ".".join([*package, *filter(None, [node.module])])

    def file_of(self, module: str) -> str | None:
        base = SOURCE + module.replace(".", "/")
        return next((path for path in (f"{base}.py", f"{base}/__init__.py") if self.tree(path) is not None), None)

    def place(self, path: str, name: str, attribute: str | None = None) -> Place | None:
        """Where the code is that the file `path` calls `name` (or `name.attribute`); None for anything outside the
        source. A name a module only passes on is followed to its own module."""
        for _ in range(8):  # a chain of modules that pass a name on; a circle of them ends here
            if attribute is None and name in self.functions(path):
                return Place(path, name)
            origin = self.imports(path).get(name)
            if origin is None:
                return None
            module, inner = origin
            if attribute is not None:
                target, name, attribute = self.file_of(f"{module}.{inner}" if inner else module), attribute, None
            else:
                target, name = self.file_of(module), inner or ""
            if target is None:
                return None
            path = target
        return None


def shape(function: Function | None) -> str | None:
    """What a function does, as text: without its position, its comments and its docstrings."""
    if function is None:
        return None
    copy = ast.parse(ast.unparse(function))
    for node in ast.walk(copy):
        if isinstance(node, Function) and ast.get_docstring(node, clean=False) is not None:
            node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(copy)


def called(function: Function) -> set[tuple[str, str | None]]:
    """The names (`f`) and attributes of a name (`store.f`) the function calls or hands to a call."""
    found: set[tuple[str, str | None]] = set()
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        for part in (node.func, *node.args, *(keyword.value for keyword in node.keywords)):
            if isinstance(part, ast.Name):
                found.add((part.id, None))
            elif isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name):
                found.add((part.value.id, part.attr))
    return found


def uses(files: Files, handler: Place) -> set[Place]:
    """The handler and what it calls itself."""
    function = files.functions(handler.path).get(handler.name)
    if function is None:
        return {handler}
    places = (files.place(handler.path, name, attribute) for name, attribute in called(function))
    return {handler, *(place for place in places if place is not None)}


def touched(
    served: Mapping[str, Place], head: Files, base: Files, paths: Iterable[str], added: Iterable[str] = ()
) -> Report:
    """The endpoints of `served` that the change of the files `paths` between `base` and `head` touches, with the
    endpoints `added`, and the changed shared code."""
    changed = {
        Place(path, name)
        for path in paths
        for name, function in head.functions(path).items()
        if shape(base.functions(path).get(name)) != shape(function)
    }
    used = {endpoint: uses(head, handler) for endpoint, handler in served.items()}
    count = Counter(place for places in used.values() for place in places)
    own = {place for place in changed if count[place] <= SHARED}
    found = {endpoint for endpoint, places in used.items() if places & own} | (set(added) & served.keys())
    return Report(
        touched=sorted(found, key=lambda name: name.partition(" ")[::-1]),
        shared={place: count[place] for place in sorted(changed - own)},
    )


def missing(report: Report, held: Mapping[str, Any], before: Mapping[str, Any]) -> list[str]:
    """The touched endpoints without a newer measurement than the base has."""
    return [
        name
        for name in report.touched
        if name not in held or held[name].measured_at is None or not times.newer(held[name], before.get(name))
    ]


def rows_at(root: Path, commits: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The rows of the response-time file at each of `commits`, without its entries, none where it is absent or has
    another form; the light check has the history without the contents of its files, so all of them are fetched at
    once."""
    file = times.FILE.relative_to(times.ROOT).as_posix()
    listed = {commit: raises.git(root, "ls-tree", commit, "--", file).decode().split() for commit in set(commits)}
    blobs = {commit: entry[2] for commit, entry in listed.items() if entry}
    texts = raises.read_blobs(root, sorted(set(blobs.values()))) if blobs else {}
    rows: dict[str, dict[str, Any]] = {}
    for blob, text in texts.items():
        try:
            rows[blob] = times.read(text)
        except ValueError:
            rows[blob] = {}
    return {commit: rows[blobs[commit]] if commit in blobs else {} for commit in listed}


def asked(root: Path) -> Callable[..., str]:
    """git in the repository `root`, its output as text."""
    return lambda *args: raises.git(root, *args).decode()


def rows_of_base(root: Path, base: str, text: str | None, production: str | None = None) -> dict[str, Any]:
    """The rows of the list at the commit `base`, whose file and values of production have these texts, with its
    entries."""
    texts = times.entries_at(asked(root), root, times.FILE.relative_to(times.ROOT), base, times.with_entries)
    rows: dict[str, Any] = times.with_entries(times.read(text or ""), texts, production or "")
    return rows


def entered(root: Path, base: str, names: Iterable[str]) -> dict[str, Any]:
    """The newest measurement of each of the endpoints `names` in an entry the branch added since `base`."""
    file = times.FILE.relative_to(times.ROOT)
    ask = asked(root)
    found: dict[str, Any] = {}
    added = times.branch_entries(ask, root, file, times.with_entries, start=base, base=base)
    of_base = functools.partial(times.held_by, ask, file, times.entries.TIMES, base)
    for name, values in times.runs_in(times.entries.TIMES, added, of_base):
        row = times.row_of((name, *values))
        if name in names and row is not None and times.newer(row, found.get(name)):
            found[name] = row
    return found


def renewed(root: Path, base: str, names: Iterable[str]) -> dict[str, Any]:
    """The newest measurement of each of the endpoints `names` that a commit since `base` entered: one no parent of the
    commit has, newer than the ones they have, and no commit of the base ever had - a measurement of the base is none
    of the branch, however it came here - or one of an entry the branch added (`scripts/list_entries.py`)."""
    names = list(names)
    file = times.FILE.relative_to(times.ROOT).as_posix()
    result = entered(root, base, names)

    def commits(*args: str) -> dict[str, list[str]]:
        lines = raises.git(root, "log", "--full-history", "--format=%H %P", *args, "--", file).decode().splitlines()
        return {line.split()[0]: line.split()[1:] for line in lines}

    own = commits(f"{base}..HEAD")
    at = rows_at(root, [*own, *(parent for parents in own.values() for parent in parents)])
    found: dict[str, list[Any]] = {}
    for commit, parents in own.items():
        for name in names:
            row = at[commit].get(name)
            measured = row is not None and row.measured_at is not None
            if measured and all(times.newer(row, at[parent].get(name)) for parent in parents):
                found.setdefault(name, []).append(row)
    if not found:
        return result
    first = min(row.measured_at for rows in found.values() for row in rows)  # no older commit holds one of them
    held = rows_at(root, commits(times.since(first), base)).values()
    for name, rows in found.items():
        of_base = {row.measured_at for old in held if (row := old.get(name)) is not None}
        mine = [row for row in rows if row.measured_at not in of_base]
        if mine:
            result[name] = max([*mine, *filter(None, [result.get(name)])], key=lambda row: row.measured_at)
    return result


def base_text(root: Path, base: str, paths: Sequence[str]) -> dict[str, str | None]:
    """The text of each of `paths` in the commit `base`, None where it has no such file."""
    if not paths:
        return {}
    listed = raises.git(root, "ls-tree", "-r", "-z", base, "--", *paths).decode().split("\0")
    blobs = {entry.partition("\t")[2]: entry.split()[2] for entry in listed if entry}
    texts = raises.read_blobs(root, sorted(set(blobs.values())))
    return {path: texts[blobs[path]] if path in blobs else None for path in paths}


class Rows(NamedTuple):
    """What the rows of the touched endpoints say."""

    lacking: list[str]
    """The endpoints that are not measured again."""
    over: dict[str, str]
    """The ones over the bound with their duration."""
    ignored: dict[str, str]
    """The ones that hold nothing back, with the time until then."""
    wrong: dict[str, str]
    """Every row of the file, touched or not, whose `ignored_until` is never valid, with the reason."""


def compare(root: Path, base: str, now: datetime) -> tuple[Report, Rows]:
    """The report of the checkout `root` against the commit `base`, and what the rows say at the time `now`."""
    differing = raises.git(root, "diff", "--name-only", "--no-renames", "-z", base, "--", SOURCE).decode().split("\0")
    paths = [path for path in differing if path.endswith(".py")]
    file = str(times.FILE.relative_to(times.ROOT))
    real = str(times.FILE.with_name(times.PRODUCTION).relative_to(times.ROOT))
    before = base_text(root, base, [*paths, file, real])
    routes = str(times.ROUTES)
    names = raises.git(root, "ls-tree", "-z", "--name-only", base, f"{routes}/").decode().split("\0")
    known = {Path(name).name for name in names}
    reader = times.inventory()
    served = handlers()
    added = []
    for path in sorted((root / routes).iterdir()):
        if path.name not in known:
            (method, route, _auth, _kind), _state = reader.read_route(path)
            added.append(endpoint_of(method, route))
    report = touched(served, Files(root), Files(root, before), paths, added)
    held = times.held_in(root / file)
    over = {
        name: held[name].duration_ms
        for name in report.touched
        # named here, not judged
        if name in held and held[name].measured_at is not None and not times.within(held[name])
    }
    states = {name: times.ignored(row.ignored_until, now) for name, row in held.items()}
    ignored = {name: held[name].ignored_until for name in report.touched if name in held and states[name][0]}
    wrong = {name: times.IGNORE_REASONS[reason][0] for name, (_until, reason) in states.items() if reason}
    lacking = missing(report, held, rows_of_base(root, base, before[file], before[real]))
    own = renewed(root, base, lacking) if lacking else {}
    # the row that stands is the branch's or a newer one of the base, never an older one
    lacking = [name for name in lacking if name not in own or name not in held or times.newer(own[name], held[name])]
    # a slow measurement of the branch stays named when a faster one of the base took its place
    slow = {name: row.duration_ms for name, row in own.items() if not times.within(times.limited(row, held.get(name)))}
    over = {name: duration for name, duration in slow.items() if name not in lacking} | over
    return report, Rows(lacking, over, ignored, wrong)


def written(report: Report, rows: Rows) -> str:
    """The report for a person."""
    lacking = [name for name in rows.lacking if name not in rows.ignored]
    count = f"{len(report.touched)} touched endpoints, {len(rows.lacking)} not measured again"
    lines = [f"Response times: {count}, {len(rows.ignored)} ignored"]
    for name in report.touched:
        state = "NOT MEASURED AGAIN" if name in rows.lacking else "measured again"
        state += f", {rows.over[name]} ms, over its maximum" if name in rows.over else ""
        lines.append(f"- {name}: {state}{f', ignored until {rows.ignored[name]}' if name in rows.ignored else ''}")
    lines += [f"- {name}: {why}" for name, why in rows.wrong.items()]
    if report.shared:
        lines.append(f"Changed shared code (more than {SHARED} endpoints use it; it touches none by itself):")
        lines += [f"- {place.path} {place.name}: {count} endpoints" for place, count in report.shared.items()]
    if lacking:
        lines.append("Measure each one alone, feed the line it prints to scripts/response_times.py, commit the row:")
        lines += [f'  python scripts/measure_response_time.py "{name}"' for name in lacking]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, root: Path = times.ROOT) -> int:
    parser = argparse.ArgumentParser(description="Check that every touched endpoint was measured again.")
    parser.add_argument("--base", help=f"compare with this commit (default: the merge base with {raises.BASE_REF})")
    parser.add_argument("--list", action="store_true", help="only print the touched endpoints")
    args = parser.parse_args(argv)
    try:
        base = args.base or raises.git(root, "merge-base", raises.BASE_REF, "HEAD").decode().strip()
        report, rows = compare(root, base, datetime.now(UTC))
    except (raises.Missing, ValueError, SyntaxError) as error:
        print(f"Response times: not judged: {error}", file=sys.stderr)
        return 2
    if args.list:
        print("\n".join(report.touched))
        return 0
    print(written(report, rows))
    return 1 if rows.wrong or set(rows.lacking) - rows.ignored.keys() else 0


if __name__ == "__main__":
    sys.exit(main())
