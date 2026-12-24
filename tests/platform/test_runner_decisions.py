"""E-76: a device decides nothing the hub can decide (KONZEPT E-76, ADR-820).

The inventory `docs/platform/runner-logic-inventory.md` lists every place where the code that runs on a device decides
something instead of carrying out an instruction of the hub, with a verdict (stays, moves, removed). This suite keeps
that picture true for every later pull request:

- every module of the device (`PACKAGES` and `LEGACY_MODULES`) has a line in the inventory's module table;
- a scan of the source finds the shapes a decision takes (a function named after a choice, a ranking, an estimate, a
  fallback, a retry, an admission, a schedule, an election or a policy; a numeric module or class constant named after
  a timeout, an interval, a retry, a hold, a window, a share or another threshold (also in the plural), also one bound
  by tuple unpacking, one derived from other names (`3 * POLL_S`) and one holding a schedule of them (a tuple, list,
  set or dict, or the `len` or `sum` of a name); a
  `min`/`max` with `key=`; a call of `random`) and every name it finds must be listed in an allow-list file of
  `runner_decisions/` - with the inventory item that judges it or with the reason why it decides nothing;
- every listed name must still be found (a stale entry fails, so the lists shrink when a decision moves to the hub);
- every runner setting (`agent_runner.config.NAMES`) is listed as well;
- a name whose item has the verdict "moves" or "removed" is listed in the file of the item's work package, and each
  package file holds exactly as many entries as its `ceiling`; so parallel work packages never edit the same file;
- against the merge base with `origin/develop`, no item has more entries in all package files together than before
  (a rename, a move between packages and a stricter verdict keep the count), except for a decision the inventory had
  missed (an entry whose item the base's inventory does not have); as each `ceiling` equals its entries, the ceilings
  cannot rise either;
- the module table names, for every module, each item the allow-list gives its names.

A new decision on the device therefore fails here until it is either built in the hub instead or recorded as an item
with the verdict "stays" and the physical necessity that keeps it on the device - which the review checks
(`REVIEW.md`, "A device decides nothing (E-76)").
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_runner import config as runner_config
from tests.platform import doc_rows

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
INVENTORY = ROOT / "docs" / "platform" / "runner-logic-inventory.md"
WORK_PACKAGES = ROOT / "docs" / "platform" / "runner-logic-inventory" / "work-packages.md"
ALLOW_LISTS = Path(__file__).with_name("runner_decisions")
PACKAGES = ("agent_runner", "agent_guest")
"""The code that runs on a device: the runner on its host and the guest agent in each of its VMs."""
LEGACY_MODULES = (
    "agent_cli.pg",
    "agent_cli.keys",
    "agent_cli.account_login",
    "agent_cli.store",
    "agent_cli.a38_review",
    "agent_cli.a38_errors",
    "agent_cli.local_ci",
    "agent_cli.readme_only",
    "agent_cli.object_ids",
    "agent_cli.a38_guard",
    "agent_cli.pr_guard_config",
    "agent_cli.a38",
    "agent_cli.a38_job_adapters.__init__",
    "agent_cli.a38_job_adapters.commands",
    "agent_cli.a38_job_adapters.common",
    "agent_cli.a38_job_adapters.compose",
    "agent_cli.a38_job_adapters.http_smoke",
    "agent_cli.a38_job_adapters.immutable",
    "agent_cli.a38_visual",
    "agent_cli.local_ci_gate",
)
"""The legacy modules whose code runs on the device (ADR-820 section 1): the seven the runner imports, the two
`a38_review` and `local_ci` call, and the three the approval gate calls (`a38_guard`, `pr_guard_config`, `a38`) with
the six modules of `a38_job_adapters`, whose config parsers `a38.load_policy` runs; `a38_visual`, which the review
record of `review.verdict` reads, and `local_ci_gate`, which writes the hub's local CI records as the report comments
the guard's own report gate judges, called by the approval gate (docs/platform/pull-request-records.md). The modules
`account_login` imports (`ai_accounts`, `drivers`, `private_file`, `token_keepalive`) are loaded but never called from
the part the runner uses (`Mailbox` and its helpers)."""

NOT_A_DECISION = {
    "transport": "a mechanic of reaching the hub, a VM or a process (request timeout, reconnect, poll of an I/O)",
    "bound": "a bound that only protects memory, disk or a buffer of the device itself",
    "physics": "a property of the hardware, the hypervisor or an external program the device drives",
    "format": "a name of a protocol, a format or a parser that decides nothing",
    "crypto": "a step of a cryptographic construction (key schedule, verification that protects the device)",
    "test": "a test vector or a test double that never runs in production",
}
"""Reasons why a name the scan flags decides nothing (the file `not-decisions.json`)."""
NOT_DECISIONS_FILE = "not-decisions"
SETTINGS_OWNERS = ("WP-00", "WP-32")
"""The work packages that edit `config.py` (work-packages.md, first paragraph): a setting of a moved or removed item,
and a deciding name of `config.py` itself, is listed in the file of one of them, or in the file of its own item's
package."""
CONFIG_MODULE = "agent_runner.config"
STAYS_FILE = "stays"
BASE_REF = "origin/develop"
"""The branch a change is compared with: its package files may not grow against their merge base (ADR-820 section 6),
as in `test_legacy_untouched.py`."""

FUNCTION_WORDS = re.compile(
    r"(^|_)(choose|chooses|choice|pick|picks|select|selects|selection|rank|ranks|ranking|score|scores|prefer|preferred|"
    r"best|elect|elected|election|estimate|estimates|predict|fallback|retry|retries|backoff|admit|admits|admission|"
    r"schedule|scheduled|priority|throttle|evict|eligible|candidate|candidates|budget|quota|policy|decide|decides|"
    r"decision)($|_)"
)
"""A function or method whose name says that it decides."""

CONSTANT_WORDS = re.compile(
    r"(^|_)(TIMEOUTS?|INTERVALS?|PERIODS?|THRESHOLDS?|RETRY|RETRIES|ATTEMPTS|BACKOFFS?|DELAYS?|TTL|BUDGET|WINDOWS?|"
    r"RATIO|SHARE|"
    r"PERCENT|FACTOR|MARGIN|HEADROOM|GRACE|STALE|QUOTA|PRIORITY|WEIGHT|SCORE|RESERVE|KEEP|HOLD|POLL|TICK|EVERY|LEEWAY|"
    r"SLACK|S|MS|SECONDS|MINUTES|HOURS|DAYS)($|_)"
)
"""A numeric constant whose name says that it is a time, a count of tries or a threshold."""

NUMBER_CALLS = frozenset(
    {"timedelta", "float", "int", "round", "ceil", "floor", "min", "max", "len", "sum"}
    | {"MappingProxyType", "tuple", "list", "frozenset", "dict"}
)
"""Calls whose result is a number, or a schedule of numbers, when their arguments are numbers or names."""

SIZE_WORDS = re.compile(r"(^|_)(BYTES|CHARS|LEN|LENGTH|SIZE|KIB|MIB|GIB|LINES|ITEMS|DEPTH)($|_)")
"""A constant named after a size: a memory or buffer bound, not a decision (it is not flagged)."""

ITEM_ID = re.compile(r"^[A-Z]{2}-\d{2,3}$")
SUMMARY_ROW = re.compile(r"[A-Z]{2}-\d{2,3}")
RISKS = frozenset({"high", "medium", "low"})
VERDICTS = frozenset({"stays", "moves", "removed"})
MODULE_ROW = re.compile(r"`(src/[^`]+\.py)`")
PACKAGE_HEAD = re.compile(r"^### (WP-[A-Z0-9]+)\s")
PACKAGE_ITEMS = re.compile(r"^- items: (.*)$")


@dataclass(frozen=True)
class Hit:
    module: str
    name: str
    shape: str


def _numeric(node: ast.expr) -> bool:
    """A number, a value derived from names (`3 * POLL_S`, `LINK_WAIT_S`, `math.ceil(…)`, `len(BACKOFF_S)`), or a
    schedule of them: a tuple, list or set, a dict whose values are such, or one of `NUMBER_CALLS` of them
    (`MappingProxyType({...})`). A name counts as a number because the scan cannot know its value; a name that is no
    number is listed with its reason."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int | float) and not isinstance(node.value, bool)
    if isinstance(node, ast.Name | ast.Attribute):
        return True
    parts: list[ast.expr] | None = None
    if isinstance(node, ast.BinOp):
        parts = [node.left, node.right]
    elif isinstance(node, ast.UnaryOp):
        parts = [node.operand]
    elif isinstance(node, ast.Tuple | ast.List | ast.Set):
        parts = node.elts
    elif isinstance(node, ast.Dict):
        parts = node.values
    elif isinstance(node, ast.Call):
        callee = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if callee in NUMBER_CALLS:
            parts = [*node.args, *(keyword.value for keyword in node.keywords)]
    return bool(parts) and all(_numeric(part) for part in parts or [])


def _policy_constant(name: str) -> bool:
    bare = name.strip("_")
    return name.isupper() and bool(CONSTANT_WORDS.search(bare)) and not SIZE_WORDS.search(bare)


def _bound(target: ast.expr, value: ast.expr) -> Iterator[tuple[str, ast.expr]]:
    """Each plain name a target binds with the value it gets (`A = 1`, `A, B = 1, 2`, `(A, (B, C)) = …`)."""
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, ast.Tuple | ast.List):
        values = value.elts if isinstance(value, ast.Tuple | ast.List) else None
        for index, element in enumerate(target.elts):
            paired = values[index] if values is not None and len(values) == len(target.elts) else value
            yield from _bound(element, paired)


def _random_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The names under which a module reaches `random`: aliases of the module, and functions imported from it."""
    modules: set[str] = set()
    functions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == "random")
        elif isinstance(node, ast.ImportFrom) and node.module == "random":
            functions.update(alias.asname or alias.name for alias in node.names)
    return modules, functions


def _calls(function: ast.AST, random_modules: set[str], random_functions: set[str]) -> Iterator[str]:
    """The decision shapes of the calls directly inside `function` (not inside a nested function)."""
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        stack.extend(ast.iter_child_nodes(node))
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in {"min", "max"}:
            if any(keyword.arg == "key" for keyword in node.keywords):
                yield "min-max-key"
        elif (isinstance(node.func, ast.Name) and node.func.id in random_functions) or (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in random_modules
        ):
            yield "random"


def scan_source(module: str, source: str) -> set[Hit]:
    """Every name of one module that has the shape of a decision."""
    tree = ast.parse(source)
    random_modules, random_functions = _random_names(tree)
    hits: set[Hit] = set()

    def visit(node: ast.AST, scope: str, in_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                name = f"{scope}.{child.name}" if scope else child.name
                if FUNCTION_WORDS.search(child.name.lower().strip("_")):
                    hits.add(Hit(module, name, "function"))
                hits.update(Hit(module, name, shape) for shape in _calls(child, random_modules, random_functions))
                visit(child, name, True)
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{scope}.{child.name}" if scope else child.name, in_function)
            elif isinstance(child, ast.Assign | ast.AnnAssign) and not in_function and child.value is not None:
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for target in targets:
                    for bound, value in _bound(target, child.value):
                        if _policy_constant(bound) and _numeric(value):
                            hits.add(Hit(module, f"{scope}.{bound}" if scope else bound, "constant"))
            else:
                visit(child, scope, in_function)

    visit(tree, "", False)
    return hits


def modules(src: Path, packages: Iterable[str], legacy: Iterable[str] = ()) -> dict[str, Path]:
    """Module name -> file of every module of `packages` below `src`, and of the single `legacy` modules."""
    found: dict[str, Path] = {}
    for package in packages:
        for path in sorted((src / package).rglob("*.py")):
            found[".".join(path.relative_to(src).with_suffix("").parts)] = path
    for name in legacy:
        found[name] = src.joinpath(*name.split(".")).with_suffix(".py")
    return found


def scan(src: Path, packages: Iterable[str], legacy: Iterable[str] = ()) -> dict[str, set[str]]:
    """Module -> the names of the module that have the shape of a decision."""
    found: dict[str, set[str]] = {}
    for module, path in modules(src, packages, legacy).items():
        names = {hit.name for hit in scan_source(module, path.read_text(encoding="utf-8"))}
        if names:
            found[module] = names
    return found


def unlisted(found: dict[str, set[str]], listed: dict[str, dict[str, str]]) -> dict[str, list[str]]:
    """Names the scan found that the allow-lists do not name: new decisions."""
    missing = {module: sorted(names - set(listed.get(module, {}))) for module, names in found.items()}
    return {module: names for module, names in missing.items() if names}


def stale(found: dict[str, set[str]], listed: dict[str, dict[str, str]]) -> dict[str, list[str]]:
    """Names the allow-lists name that the scan no longer finds: entries to remove."""
    gone = {module: sorted(set(names) - found.get(module, set())) for module, names in listed.items()}
    return {module: names for module, names in gone.items() if names}


def load_allow_lists(directory: Path) -> dict[str, dict[str, object]]:
    """File stem -> the allow-list document (`ceiling` only in package files, `names`, `settings`)."""
    documents: dict[str, dict[str, object]] = {}
    for path in sorted(directory.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(document, dict), path.name
        documents[path.stem] = document
    return documents


def _names_of(document: dict[str, object]) -> dict[str, dict[str, str]]:
    names = document.get("names", {})
    assert isinstance(names, dict)
    return names


def _settings_of(document: dict[str, object]) -> dict[str, str]:
    settings = document.get("settings", {})
    assert isinstance(settings, dict)
    return settings


def merged(documents: dict[str, dict[str, object]]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """All listed names (module -> name -> value) and every name or setting listed in more than one file."""
    names: dict[str, dict[str, str]] = {}
    seen: dict[str, str] = {}
    twice: list[str] = []
    for stem, document in documents.items():
        keys = [f"{module}:{name}" for module, entries in _names_of(document).items() for name in entries]
        keys += [f"setting:{name}" for name in _settings_of(document)]
        for key in keys:
            if key in seen:
                twice.append(f"{key} in {seen[key]} and {stem}")
            seen[key] = stem
        for module, entries in _names_of(document).items():
            names.setdefault(module, {}).update(entries)
    return names, twice


def inventory_items(text: str) -> dict[str, str]:
    """Item ID -> verdict, from the summary of the inventory (one entry per item, ADR-1040; `doc_rows`)."""
    items: dict[str, str] = {}
    for entry in doc_rows.entries(text, "ID", ("Risk", "Verdict")):
        item, risk, verdict = doc_rows.cells(entry, ("ID", "Risk", "Verdict"))
        if SUMMARY_ROW.fullmatch(item) and risk in RISKS and verdict in VERDICTS:
            assert item not in items, f"item {item} twice in the summary table"
            items[item] = verdict
    return items


def inventory_modules(text: str) -> dict[str, str]:
    """Module path -> its cell (item IDs or `none - <reason>`), from the module list of the inventory."""
    rows: dict[str, str] = {}
    for entry in doc_rows.entries(text, "Module", ("Items",)):
        match = MODULE_ROW.fullmatch(entry["Module"])
        if match:
            rows[match.group(1)] = entry.get("Items", "")
    return rows


def work_packages(text: str) -> dict[str, set[str]]:
    """Work package -> its item IDs, from `work-packages.md`."""
    packages: dict[str, set[str]] = {}
    current = None
    for line in text.splitlines():
        head = PACKAGE_HEAD.match(line)
        if head:
            current = head.group(1)
            packages[current] = set()
            continue
        listed = PACKAGE_ITEMS.match(line)
        if listed and current is not None:
            packages[current].update(part.strip() for part in listed.group(1).split(",") if part.strip())
    return packages


def file_problems(
    documents: dict[str, dict[str, object]], items: dict[str, str], packages: dict[str, set[str]]
) -> list[str]:
    """What breaks the rules of the allow-list files (ADR-820 section 6)."""
    problems: list[str] = []
    expected = {NOT_DECISIONS_FILE, STAYS_FILE, *packages}
    problems += [f"{stem}.json: no such work package" for stem in sorted(set(documents) - expected)]
    problems += [f"{stem}.json missing" for stem in sorted(expected - set(documents))]
    for stem, document in documents.items():
        values = [value for entries in _names_of(document).values() for value in entries.values()]
        values += list(_settings_of(document).values())
        if stem == NOT_DECISIONS_FILE:
            problems += [f"{stem}: {value} is no reason" for value in values if value not in NOT_A_DECISION]
        elif stem == STAYS_FILE:
            problems += [f"{stem}: {value} is no item that stays" for value in values if items.get(value) != "stays"]
        elif stem in packages:
            listed = _names_of(document)
            names = [
                value for module, entries in listed.items() if module != CONFIG_MODULE for value in entries.values()
            ]
            wrong = [value for value in names if value not in packages[stem] or items.get(value) == "stays"]
            problems += [f"{stem}: {value} is no moved or removed item of {stem}" for value in wrong]
            settings = list(_settings_of(document).values()) + list(listed.get(CONFIG_MODULE, {}).values())
            owner = stem in SETTINGS_OWNERS
            wrong = [
                value
                for value in settings
                if items.get(value) not in {"moves", "removed"} or not (owner or value in packages[stem])
            ]
            problems += [f"{stem}: setting of {value} belongs to no file of {stem}" for value in wrong]
            if document.get("ceiling") != len(values):  # names, settings and `config.py` names together
                problems.append(f"{stem}: {len(values)} entries, ceiling {document.get('ceiling')}")
    return problems


def _entries(document: dict[str, object]) -> dict[str, str]:
    """`module:name` or `setting:NAME` -> its item, of one allow-list document."""
    entries = {
        f"{module}:{name}": item for module, names in _names_of(document).items() for name, item in names.items()
    }
    entries.update({f"setting:{name}": item for name, item in _settings_of(document).items()})
    return entries


def growth_problems(
    base: dict[str, dict[str, object]], head: dict[str, dict[str, object]], base_items: set[str]
) -> list[str]:
    """What a change adds to the work packages' files against the base (ADR-820 section 6): more entries for an item,
    counted over all package files, than the base's package files list for it. Counting per item over all files keeps
    a rename and a move between packages neutral and catches a new package file. An entry whose name the base listed
    in `stays.json` or `not-decisions.json` is a stricter verdict, not growth. The one exception is a decision the
    inventory had missed: entries of an item that is not in the base's inventory may be added. Each file's `ceiling`
    equals its entries (`file_problems`), so the ceilings cannot rise beyond these entries either. Nothing is compared
    before the guard reached the base."""
    if not base:
        return []

    def packaged(documents: dict[str, dict[str, object]]) -> dict[str, str]:
        return {
            key: item
            for stem, document in documents.items()
            if stem not in (NOT_DECISIONS_FILE, STAYS_FILE)
            for key, item in _entries(document).items()
        }

    judged = set(_entries(base.get(STAYS_FILE, {}))) | set(_entries(base.get(NOT_DECISIONS_FILE, {})))
    before = Counter(packaged(base).values())
    after = Counter(item for key, item in packaged(head).items() if key not in judged)
    return [
        f"{item}: {count} entries in the package files, {before[item]} at the base"
        for item, count in sorted(after.items())
        if count > before[item] and item in base_items
    ]


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def base_state(root: Path, ref: str = BASE_REF) -> tuple[dict[str, dict[str, object]], set[str]]:
    """The allow-list documents and the inventory's item IDs at the merge base of `ref` and HEAD (empty before the
    guard reached the base)."""
    found = _git(root, "merge-base", ref, "HEAD")
    if found.returncode != 0:
        pytest.fail(f"git merge-base {ref} HEAD failed: {found.stderr.strip()} (fetch {ref} first)")
    base = found.stdout.strip()
    folder = ALLOW_LISTS.relative_to(ROOT).as_posix()
    listing = _git(root, "ls-tree", "--name-only", f"{base}:{folder}").stdout.split()
    documents: dict[str, dict[str, object]] = {}
    for name in sorted(listing):
        if name.endswith(".json"):
            document = json.loads(_git(root, "show", f"{base}:{folder}/{name}").stdout)
            assert isinstance(document, dict), name
            documents[name.removesuffix(".json")] = document
    inventory = _git(root, "show", f"{base}:{INVENTORY.relative_to(ROOT).as_posix()}").stdout
    return documents, set(inventory_items(inventory))


def cell_problems(
    listed: dict[str, dict[str, str]], rows: dict[str, str], paths: dict[str, str], items: dict[str, str]
) -> list[str]:
    """Items the allow-list gives a module's names that the module's row of the inventory does not name."""
    problems: list[str] = []
    for module, entries in listed.items():
        cell = rows.get(paths.get(module, ""), "")
        named = set(re.findall(r"[A-Z]{2}-\d{2,3}", cell))
        problems += [f"{module}: {value}" for value in entries.values() if value in items and value not in named]
    return problems


def _documents() -> dict[str, dict[str, object]]:
    return load_allow_lists(ALLOW_LISTS)


def _items() -> dict[str, str]:
    return inventory_items(INVENTORY.read_text(encoding="utf-8"))


def _paths() -> dict[str, str]:
    return {
        module: path.relative_to(ROOT).as_posix() for module, path in modules(SRC, PACKAGES, LEGACY_MODULES).items()
    }


def test_every_module_of_the_device_is_in_the_inventory() -> None:
    rows = inventory_modules(INVENTORY.read_text(encoding="utf-8"))
    paths = set(_paths().values())
    assert sorted(paths - set(rows)) == [], "a module of the device without a line in runner-logic-inventory.md"
    assert sorted(set(rows) - paths) == [], "a line of runner-logic-inventory.md for a module that no longer exists"
    items = _items()
    for path, cell in rows.items():
        if cell.startswith("none"):
            assert re.match(r"^none - \S", cell), f"{path}: `none - <reason>`"
            continue
        named = [part.strip() for part in cell.split(",")]
        assert all(ITEM_ID.match(part) and part in items for part in named), f"{path}: {cell}"


def test_every_decision_shaped_name_is_listed() -> None:
    listed, _ = merged(_documents())
    new = unlisted(scan(SRC, PACKAGES, LEGACY_MODULES), listed)
    assert new == {}, (
        "new decision on the device (KONZEPT E-76, ADR-820): build it in the hub and send the result, or record it in "
        "docs/platform/runner-logic-inventory.md with the verdict `stays` and list it in tests/platform/"
        "runner_decisions/stays.json"
    )


def test_no_listed_name_is_stale() -> None:
    listed, _ = merged(_documents())
    assert stale(scan(SRC, PACKAGES, LEGACY_MODULES), listed) == {}, "remove the entry: the allow-lists only shrink"


def test_the_allow_list_files_keep_their_rules() -> None:
    documents = _documents()
    _, twice = merged(documents)
    assert twice == []
    packages = work_packages(WORK_PACKAGES.read_text(encoding="utf-8"))
    assert file_problems(documents, _items(), packages) == []


def test_the_package_files_only_shrink() -> None:
    base, base_items = base_state(ROOT)
    assert growth_problems(base, _documents(), base_items) == [], (
        "a work package's allow-list grew: build the decision in the hub instead (ADR-820 section 6); only a decision "
        "the inventory had missed may be added, as a new item"
    )


def test_every_runner_setting_is_listed() -> None:
    settings = [name for document in _documents().values() for name in _settings_of(document)]
    assert sorted(settings) == sorted(runner_config.NAMES)


def test_the_module_table_names_the_items_of_its_names() -> None:
    listed, _ = merged(_documents())
    rows = inventory_modules(INVENTORY.read_text(encoding="utf-8"))
    assert cell_problems(listed, rows, _paths(), _items()) == []


def test_the_packages_cover_every_moved_or_removed_item() -> None:
    items = _items()
    packages = work_packages(WORK_PACKAGES.read_text(encoding="utf-8"))
    placed = [item for members in packages.values() for item in members]
    assert sorted(item for item in placed if placed.count(item) > 1) == []
    assert sorted(item for item, verdict in items.items() if verdict != "stays" and item not in placed) == []
    assert sorted(item for item in placed if items.get(item) not in {"moves", "removed"}) == []


SEEDED = """
import random
from random import choice as pick_one

RETRY_DELAY_S = 30
HOLD_MINUTES = 5 * 60
POLL_DEFAULT, POLL_MIN, POLL_MAX = 30, 5, 3600
BUFFER_BYTES = 65536
NAME = "x"


class Placement:
    FREE_SHARE = 0.2

    def pick_device(self, devices):
        return max(devices, key=lambda device: device.free)


def admit(job):
    return random.random() < 0.5


def run(job):
    return min(job.slots, key=len)


def spread(jobs):
    return pick_one(jobs)
"""


def test_the_scan_finds_a_seeded_decision(tmp_path: Path) -> None:
    hits = {(hit.name, hit.shape) for hit in scan_source("seeded", SEEDED)}
    assert hits == {
        ("RETRY_DELAY_S", "constant"),
        ("HOLD_MINUTES", "constant"),
        ("POLL_DEFAULT", "constant"),
        ("POLL_MIN", "constant"),
        ("POLL_MAX", "constant"),
        ("Placement.FREE_SHARE", "constant"),
        ("Placement.pick_device", "function"),
        ("Placement.pick_device", "min-max-key"),
        ("admit", "function"),
        ("admit", "random"),
        ("run", "min-max-key"),
        ("spread", "random"),
    }
    package = tmp_path / "agent_runner" / "vm"
    package.mkdir(parents=True)
    (package / "seeded.py").write_text(SEEDED, encoding="utf-8")
    legacy = tmp_path / "agent_cli"
    legacy.mkdir()
    (legacy / "pg.py").write_text("def choose_bin():\n    pass\n", encoding="utf-8")
    found = scan(tmp_path, ["agent_runner"], ["agent_cli.pg"])
    listed = {"agent_runner.vm.seeded": {"RETRY_DELAY_S": "VM-01", "Gone.name": "VM-02"}}
    assert unlisted(found, listed) == {
        "agent_cli.pg": ["choose_bin"],
        "agent_runner.vm.seeded": [
            "HOLD_MINUTES",
            "POLL_DEFAULT",
            "POLL_MAX",
            "POLL_MIN",
            "Placement.FREE_SHARE",
            "Placement.pick_device",
            "admit",
            "run",
            "spread",
        ],
    }
    assert stale(found, listed) == {"agent_runner.vm.seeded": ["Gone.name"]}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("X_TIMEOUT = 'a'", set()),
        ("X_TIMEOUT = True", set()),
        ("lower_timeout = 5", set()),
        ("MAX_BYTES_S = 5", set()),
        ("X_TIMEOUT = -5", {"X_TIMEOUT"}),
        ("X_TIMEOUT = timedelta(seconds=5)", {"X_TIMEOUT"}),
        ("X_TIMEOUT = dt.timedelta(minutes=5)", {"X_TIMEOUT"}),
        ("X_TIMEOUT = timedelta(seconds=other)", {"X_TIMEOUT"}),
        ("X_TIMEOUT = timedelta(seconds='x')", set()),
        ("X_TIMEOUT = build(1)", set()),
        ("STALE_S = 3 * POLL_S", {"STALE_S"}),
        ("ADOPTED_WAIT_S = LINK_WAIT_S", {"ADOPTED_WAIT_S"}),
        ("DEFAULT_RETRY_AFTER_S = quota.DEFAULT_WAIT_S", {"DEFAULT_RETRY_AFTER_S"}),
        ("LIMIT_ATTEMPTS = MAX_ATTEMPTS + math.ceil(A_S / B_S)", {"LIMIT_ATTEMPTS"}),
        ("START_DELAYS = (1, 5, 30)", {"START_DELAYS"}),
        ("READY_TIMEOUTS = [1, 2]", {"READY_TIMEOUTS"}),
        ("X_WINDOWS = MappingProxyType({'a': 1})", {"X_WINDOWS"}),
        ("X_INTERVALS = list((1, 2))", {"X_INTERVALS"}),
        ("X_WINDOWS = MappingProxyType({'a': 'b'})", set()),
        ("X_TIMEOUT = [n for n in (1, 2)]", set()),
        ("X_TIMEOUT = 5 if FAST else 30", set()),
        ("X_TIMEOUT: float = 5.0", {"X_TIMEOUT"}),
        ("X_TIMEOUT: float", set()),
        ("A_S, B_S = 1, 2", {"A_S", "B_S"}),
        ("A_S, NAME = 1, 'x'", {"A_S"}),
        ("A_S, B_S = PAIR", {"A_S", "B_S"}),
        ("A_S, B_S = pair()", set()),
        ("(A_S, (B_S, C_S)) = (1, (2, 3))", {"A_S", "B_S", "C_S"}),
        ("A_S, B_S = 1, 2, 'x'", set()),
        ("RETRY_DELAYS_S = (5, 20)", {"RETRY_DELAYS_S"}),
        ("RETRY_DELAYS = [2.0, 8.0]", {"RETRY_DELAYS"}),
        ("POLL_S = {1, 2}", {"POLL_S"}),
        ("RETRY_S = {KIND: 6 * 3600.0, 'b': 60}", {"RETRY_S"}),
        ("RETRY_S = {'a': 'b'}", set()),
        ("RETRY_S = ()", set()),
        ("RETRY_S = {}", set()),
        ("RETRY_S = (1, 'x')", set()),
        ("MAX_ATTEMPTS = len(BACKOFF_S)", {"MAX_ATTEMPTS"}),
        ("BUDGET_S = sum(mod.TURN_S)", {"BUDGET_S"}),
        ("MAX_ATTEMPTS = len('abc')", set()),
        ("MAX_ATTEMPTS = len()", set()),
        ("[A_S, B_S] = [1, 2]", {"A_S", "B_S"}),
        ("A_S = B_S = 5", {"A_S", "B_S"}),
        ("x.A_S = 5", set()),
        ("def f():\n    X_TIMEOUT = 5\n", set()),
        ("def f():\n    def choose():\n        pass\n", {"f.choose"}),
        ("def f():\n    g = lambda xs: max(xs, key=len)\n", set()),
        ("def f(xs):\n    return max(xs)\n", set()),
        ("def f(xs):\n    return obj.random()\n", set()),
        ("import random as r\ndef f(xs):\n    return r.choice(xs)\n", {"f"}),
        ("import os\nfrom random import shuffle\ndef f(xs):\n    shuffle(xs)\n", {"f"}),
        ("from os import path\ndef f(xs):\n    return path(xs)\n", set()),
        ("if True:\n    POLL_S = 3\n", {"POLL_S"}),
    ],
)
def test_the_scan_shapes(source: str, expected: set[str]) -> None:
    assert {hit.name for hit in scan_source("m", source)} == expected


def test_the_inventory_tables_parse() -> None:
    summary = "| ID | Risk | Verdict | Kind |\n|---|---|---|---|\n"
    text = (
        f"{summary}| WV-01 | high | moves | x |\n| WV-02 | low | stays | y |\n| WV-09 | none | moves | z |\n\n"
        "- ID: WV-03\n  - Risk: low\n  - Verdict:\n    removed\n\n"
        "| Module | Items |\n|---|---|\n"
        "| `src/agent_runner/a.py` | WV-01, WV-02 |\n| `src/agent_runner/b.py` | none - parsing only |\n| x | y |\n"
    )
    assert inventory_items(text) == {"WV-01": "moves", "WV-02": "stays", "WV-03": "removed"}
    assert inventory_modules(text) == {
        "src/agent_runner/a.py": "WV-01, WV-02",
        "src/agent_runner/b.py": "none - parsing only",
    }
    with pytest.raises(AssertionError, match="twice"):
        inventory_items(f"{summary}| WV-01 | high | moves | x |\n| WV-01 | low | stays | y |\n")
    packages = "- items: VM-09\n### WP-01  One\n- items: WV-01, WV-03\n- files: x\n### WP-SUB  Two\n- items: \n"
    assert work_packages(packages) == {"WP-01": {"WV-01", "WV-03"}, "WP-SUB": set()}


def test_the_allow_list_rules_find_every_break(tmp_path: Path) -> None:
    items = {"WV-01": "moves", "WV-02": "stays", "WV-03": "removed", "WV-04": "moves"}
    packages = {"WP-00": set(), "WP-01": {"WV-01", "WV-03"}, "WP-02": {"WV-04"}}
    documents: dict[str, dict[str, object]] = {
        "not-decisions": {"names": {"m": {"A_S": "transport", "B_S": "WV-01"}}},
        "stays": {"names": {"m": {"C_S": "WV-02", "D_S": "WV-01"}}, "settings": {"HOME": "WV-02"}},
        "WP-01": {
            "ceiling": 4,
            "names": {"m": {"E_S": "WV-01", "F_S": "WV-04"}, "agent_runner.config": {"G_S": "WV-04"}},
            "settings": {"VM_CPUS": "WV-03"},
        },
        "WP-09": {"ceiling": 0},
        "WP-00": {"ceiling": 2, "settings": {"VM_DISK_GIB": "WV-04", "VM_IDLE_SECONDS": "WV-02"}},
        "WP-02": {"ceiling": 2, "settings": {"VM_PREFIX": "WV-01"}, "names": {"agent_runner.config": {"A_S": "WV-04"}}},
    }
    assert file_problems(documents, items, packages) == [
        "WP-09.json: no such work package",
        "not-decisions: WV-01 is no reason",
        "stays: WV-01 is no item that stays",
        "WP-01: WV-04 is no moved or removed item of WP-01",
        "WP-01: setting of WV-04 belongs to no file of WP-01",
        "WP-00: setting of WV-02 belongs to no file of WP-00",
        "WP-02: setting of WV-01 belongs to no file of WP-02",
    ]
    del documents["WP-02"]
    assert "WP-02.json missing" in file_problems(documents, items, packages)
    documents["WP-01"]["ceiling"] = 5
    assert "WP-01: 4 entries, ceiling 5" in file_problems(documents, items, packages)
    listed, twice = merged({"a": {"names": {"m": {"A_S": "x"}}}, "b": {"names": {"m": {"A_S": "y"}}, "settings": {}}})
    assert twice == ["m:A_S in a and b"]
    assert listed == {"m": {"A_S": "y"}}
    (tmp_path / "stays.json").write_text('{"names": {}}', encoding="utf-8")
    assert load_allow_lists(tmp_path) == {"stays": {"names": {}}}
    rows = {"src/m.py": "WV-01", "src/n.py": "none - parsing only"}
    paths = {"m": "src/m.py", "n": "src/n.py"}
    listed = {
        "m": {"A_S": "WV-01", "B_S": "WV-03", "C_S": "transport"},
        "n": {"D_S": "WV-02"},
        "gone": {"E_S": "WV-04"},
    }
    assert cell_problems(listed, rows, paths, items) == ["m: WV-03", "n: WV-02", "gone: WV-04"]
    assert modules(tmp_path, [], ["agent_cli.pg"]) == {"agent_cli.pg": tmp_path / "agent_cli" / "pg.py"}


def test_the_growth_check_finds_every_raise() -> None:
    items = {"WV-01", "WV-02", "WV-03"}
    base: dict[str, dict[str, object]] = {
        "stays": {"names": {"m": {"A_S": "WV-02"}}},
        "not-decisions": {"names": {"m": {"N_S": "transport"}}},
        "WP-01": {"ceiling": 2, "names": {"m": {"B_S": "WV-01"}}, "settings": {"VM_CPUS": "WV-01"}},
        "WP-02": {"ceiling": 1, "names": {"m": {"C_S": "WV-03"}}},
    }
    head: dict[str, dict[str, object]] = json.loads(json.dumps(base))
    head["stays"] = {"names": {"m": {"A_S": "WV-02", "Z_S": "WV-02"}}}  # reviewed, not counted
    assert growth_problems(base, head, items) == []
    head["WP-01"] = {"ceiling": 1, "names": {"m": {}}, "settings": {"VM_CPUS": "WV-01"}}
    assert growth_problems(base, head, items) == []
    head["WP-02"] = {"ceiling": 2, "names": {"m": {"C_S": "WV-03", "E_S": "WV-03"}}}
    assert growth_problems(base, head, items) == ["WV-03: 2 entries in the package files, 1 at the base"]
    head["WP-02"] = {"ceiling": 1, "names": {"m": {"RENAMED_S": "WV-03"}}}
    assert growth_problems(base, head, items) == []
    head["WP-02"] = {"ceiling": 2, "names": {"m": {"C_S": "WV-03", "E_S": "WV-09"}}}
    assert growth_problems(base, head, items) == []
    head["WP-01"] = base["WP-01"]
    head["WP-03"] = {"ceiling": 1, "names": {"m": {"D_S": "WV-01"}}}
    assert growth_problems(base, head, items) == ["WV-01: 3 entries in the package files, 2 at the base"]
    head["WP-02"] = {"ceiling": 0}
    head["WP-03"] = {"ceiling": 1, "names": {"m": {"C_S": "WV-03"}}}
    assert growth_problems(base, head, items) == []
    head["stays"] = {"names": {}}
    head["not-decisions"] = {"names": {}}
    head["WP-02"] = {"ceiling": 2, "names": {"m": {"A_S": "WV-02", "N_S": "WV-03"}}}
    assert growth_problems(base, head, items) == []
    assert growth_problems({}, head, set()) == []


def test_the_base_state_is_read_from_git(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    git("commit", "-q", "--allow-empty", "-m", "before the guard")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_state(tmp_path) == ({}, set())
    folder = tmp_path / ALLOW_LISTS.relative_to(ROOT)
    folder.mkdir(parents=True)
    (folder / "WP-01.json").write_text('{"ceiling": 1, "names": {"m": {"B_S": "WV-01"}}}', encoding="utf-8")
    (folder / "notes.txt").write_text("not an allow-list", encoding="utf-8")
    inventory = tmp_path / INVENTORY.relative_to(ROOT)
    inventory.parent.mkdir(parents=True)
    inventory.write_text("- ID: WV-01\n  - Risk: high\n  - Verdict: moves\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the guard")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_state(tmp_path) == ({"WP-01": {"ceiling": 1, "names": {"m": {"B_S": "WV-01"}}}}, {"WV-01"})
    with pytest.raises(pytest.fail.Exception, match="fetch origin/elsewhere first"):
        base_state(tmp_path, "origin/elsewhere")
