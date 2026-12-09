"""E-69: a runner device decides nothing about the model access of a session (KONZEPT E-69, ADR-818 sections 1 and
10).

The hub decides which model access a session runs on - the kind and, within the organization's subscriptions, which
one - and the runner carries the order out. This suite turns red as soon as a choice comes back into
`src/agent_runner`:

- **a removed name**: a function, class, method or constant ADR-818 section 10 removed is defined again in the module
  it lived in (`REMOVED`), or a module of the runner names one of them (`operator.pick(...)`, `from
  agent_runner.model.access import walk`, `pool.choose(...)`);
- **a removed module**: `model/exhaustion.py` exists again;
- **a ranking**: a function of the areas that touch the model access (`RANKED_AREAS`) orders or picks among
  subscriptions, pool entries, quota readings or access kinds - it calls `min`, `max`, `sorted`, `.sort()` or a
  `heapq` selection and speaks of them (`VOCABULARY`) -, or carries a name of choosing (`CHOOSING`);
- **the former marks**: a module reads or writes the table `runner.access_limit` (`MARKS_SQL`), where the runner kept
  the accesses it had found used up, blocked or deferred - the hub keeps the limits (`hub.access_limit`).

What only measures or reports may sort: each such function is listed in `ALLOWED` with the reason, and every entry
must still be needed (a stale entry fails as well). `test_the_scan_catches_a_planted_choice` proves the scan itself
on a planted source.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "src" / "agent_runner"

REMOVED: dict[str, tuple[str, ...]] = {
    # ADR-818 section 10; `Class.method` names a method, a bare name a function, class or module constant
    "model/operator.py": (
        "Pool.choose",
        "Pool.base",
        "Pool.load",
        "Pool.measure",
        "Pool.skipped",
        "Pool.observe",
        "START_SHARE",
        "LIVE_SHARE",
        "DEFER_S",
        "GRACE_S",
        "LIMIT_S",
        "STARTABLE",
        "pick",
        "peek",
        "used_up",
        "held",
        "observed",
        "attach",
        "keep_blocks",
        # the text of a file's identity in a row of `runner.access_limit` (the block of a refused file)
        "identity_text",
        "parse_identity",
    ),
    "model/access.py": (
        "plan",
        "_steps",
        "walk",
        "Walk",
        "_offered",
        "refusal",
        "_audit",
        "hold",
        "decide",
        "resolve",
        "duplicate",
        "previous_missing",
        "_own_step",
        "_operator_step",
        "_platform_step",
        "_hosted_step",
        "DFX_STEPS",
    ),
    "model/selection.py": ("order", "AUTO_ORDER"),
    "model/gateways.py": ("operator_target", "_moved", "required_week"),
    "model/fallback.py": ("_used_up", "_audit", "_model_refused"),
    "model/limits.py": (
        "Limit",
        "load",
        "mark",
        "release",
        "prune",
        "apply",
        "full_until",
        "model_week_until",
        "fullest",
        "Limits.active",
        "Limits.refuses",
        "Limits.refuse_model",
        "Limits.week_until",
        "Limits.used_up",
        "Limits.blocks",
        "Limits.recheck",
        "STREAK",
        "STREAK_S",
        "RECHECK_S",
        "REFUSED_MODEL_S",
    ),
    "model/revocation.py": ("model_of",),
    "model/policy.py": ("kin", "preference", "task_model", "settings", "Settings"),
    "model/hosted.py": ("pool_org_of", "pool_org", "org_for"),
    "model/pauses.py": ("report", "ever"),
    "subagents/controller.py": ("model_refusal",),
}
REMOVED_MODULES = ("model/exhaustion.py",)
"""The checks after a `429`, the streaks and the marks of an access: the hub keeps the limits (`hub.access_limit`)."""

POOL_NAMES = frozenset({"pool"})
"""The name a `model.operator.Pool` is held under where its removed methods were called."""
RANKED_AREAS = ("model/", "quota/", "credentials/subscriptions.py", "subagents/controller.py", "prompts/resume.py")
"""The areas of the runner that touch the model access of a session: no function there ranks or chooses."""
RANKING_CALLS = frozenset({"min", "max", "sorted", "sort", "nsmallest", "nlargest"})
VOCABULARY = re.compile(
    r"(subscription|entr(y|ies)|shared|files?\b|candidate|binding|quota|window|reading|used_percent|usable|"
    r"access|kinds?\b|release|limit|pool|token|order)",
    re.IGNORECASE,
)
"""What a ranking of the model access would speak of."""
CHOOSING = re.compile(r"(^|_)(choose|chosen|pick|peek|rank|ranked|ranking|estimate|fallback|prefer|best|freest)(_|$)")
"""A function name that says it chooses. `fallback` is the name of the module `model/fallback.py`, which carries out
orders; a function of that name would decide."""

ALLOWED: dict[str, str] = {
    # measurement and reporting only: the order of a report, never of a choice
    "model/operator.py::Pool.__repr__": "the debug text names the entries in a stable order",
    "quota/operator.py::snapshot": "the report `operator_quota` lists the token files by name",
    "quota/need.py::unmeasurable": "monitoring: the records that cannot be measured, listed by ID",
    # a name of choosing that chooses no access
    "model/selection.py::choose_model": "the model of the ordered access kind by the catalog, never an access",
    "model/reconcile.py::fallback_step": "runs the reconcile step `model_fallback`, which carries out the orders",
    "model/tasks.py::run_fallback": "runs the daemon task `model_fallback`, which carries out the orders",
}


def _sources() -> dict[str, str]:
    found = sorted(RUNNER.rglob("*.py"))
    return {path.relative_to(RUNNER).as_posix(): path.read_text(encoding="utf-8") for path in found}


def _functions(tree: ast.AST) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """`(qualified name, node)` of every function of a module: `name`, `Class.method`, `outer.inner`."""
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append((prefix + child.name, child))
                visit(child, prefix + child.name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + ".")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def defined(tree: ast.Module) -> set[str]:
    """The names a module defines at its top level and in its classes: functions, classes, `Class.method`, and
    assigned constants."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
            names.update(
                f"{node.name}.{item.name}"
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _removed_of(module: str) -> tuple[set[str], set[str]]:
    """`(names, methods)` removed from a module file: bare names and the methods of `Class.method` entries."""
    entries = REMOVED.get(module, ())
    return {name for name in entries if "." not in name}, {name.split(".", 1)[1] for name in entries if "." in name}


def _file(module: str) -> str:
    """`agent_runner.model.access` -> `model/access.py`."""
    return module.removeprefix("agent_runner.").replace(".", "/") + ".py"


def uses(name: str, tree: ast.Module) -> set[str]:
    """The removed names the module `name` refers to: `from <module> import <name>`, `<module>.<name>` of a module it
    imported (under whatever name), an import of a removed module, and a removed method of the pool called on a pool
    (`POOL_NAMES`; `self` only inside `model/operator.py`)."""
    hits: set[str] = set()
    imported: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module is None or not node.module.startswith("agent_runner"):
            continue
        source = _file(node.module)
        hits.update(f"{source}::{alias.name}" for alias in node.names if alias.name in _removed_of(source)[0])
        for alias in node.names:
            module = _file(f"{node.module}.{alias.name}")
            if module in REMOVED_MODULES:
                hits.add(module)
            elif module in REMOVED:
                imported[alias.asname or alias.name] = module
    pools = POOL_NAMES | ({"self"} if name == "model/operator.py" else set())
    methods = _removed_of("model/operator.py")[1]
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
            continue
        named = imported.get(node.value.id)
        if named is not None and node.attr in _removed_of(named)[0]:
            hits.add(f"{named}::{node.attr}")
        if node.value.id in pools and node.attr in methods:
            hits.add(f"model/operator.py::Pool.{node.attr}")
    return hits


def _spoken(node: ast.AST) -> str:
    """Every identifier and string of a piece of code, as one text."""
    words: list[str] = []
    for item in ast.walk(node):
        if isinstance(item, ast.Name):
            words.append(item.id)
        elif isinstance(item, ast.Attribute):
            words.append(item.attr)
        elif isinstance(item, ast.arg):
            words.append(item.arg)
        elif isinstance(item, ast.Constant) and isinstance(item.value, str):
            words.append(item.value)
    return " ".join(words)


def _ranks(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """The function calls a ranking (`RANKING_CALLS`) over something of the model access (`VOCABULARY`)."""
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
        # `min(a, b)` and `max(a, b)` of two values bound a number; over one iterable (or with `key`) they pick
        bounds = called in ("min", "max") and len(node.args) > 1 and not node.keywords
        if called in RANKING_CALLS and not bounds and VOCABULARY.search(_spoken(node)):
            return True
    return False


def rankings(name: str, tree: ast.Module) -> set[str]:
    """`<file>::<function>` of every function of a ranked area that ranks or says it chooses."""
    if not name.startswith(RANKED_AREAS):
        return set()
    return {
        f"{name}::{qualified}"
        for qualified, function in _functions(tree)
        if _ranks(function) or CHOOSING.search(function.name)
    }


MARKS_SQL = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|FROM|JOIN|TRUNCATE(\s+TABLE)?)\s+(ONLY\s+)?runner\.access_limit\b",
    re.IGNORECASE,
)
"""A statement on the table of the runner's former marks (`runner.access_limit`, ADR-818 section 10): the runner
neither reads nor writes it any more. Its migration files are SQL, not modules, and stay as they are."""


def marks(tree: ast.Module) -> bool:
    """A string of the module is a statement that reads or writes `runner.access_limit`."""
    return any(
        isinstance(node, ast.Constant) and isinstance(node.value, str) and MARKS_SQL.search(node.value)
        for node in ast.walk(tree)
    )


def scan(sources: dict[str, str]) -> dict[str, set[str]]:
    """Every finding of the runner's sources: `defined` (a removed name is defined again), `used` (a removed name is
    referred to), `module` (a removed module exists), `ranking` (a function ranks or chooses) and `marks` (a module
    reads or writes the table of the former marks)."""
    found: dict[str, set[str]] = {"defined": set(), "used": set(), "module": set(), "ranking": set(), "marks": set()}
    for name, text in sources.items():
        tree = ast.parse(text, filename=name)
        if name in REMOVED_MODULES:
            found["module"].add(name)
        if marks(tree):
            found["marks"].add(name)
        found["defined"].update(f"{name}::{item}" for item in defined(tree) & set(REMOVED.get(name, ())))
        found["used"].update(f"{name} -> {hit}" for hit in uses(name, tree))
        found["ranking"].update(rankings(name, tree))
    return found


def test_no_removed_name_and_no_ranking_is_in_the_runner() -> None:
    sources = _sources()
    assert len(sources) > 300, "the scan found too few modules of the runner"
    assert set(REMOVED) - set(REMOVED_MODULES) <= set(sources), "a module of REMOVED no longer exists: update the list"
    found = scan(sources)
    assert found["module"] == set()
    assert found["defined"] == set()
    assert found["used"] == set()
    assert found["marks"] == set()
    assert found["ranking"] - set(ALLOWED) == set()
    assert set(ALLOWED) - found["ranking"] == set(), "an ALLOWED entry no longer needed: remove it"
    assert all(reason for reason in ALLOWED.values())


PLANTED_POOL = """
START_SHARE = 10.0


class Pool:
    def choose(self, org_id):
        usable = [name for name in self.entries() if self.state(name) == "usable"]
        return min(usable, key=self.load)

    def load(self, name):
        return self.quota[name] + START_SHARE * len(self.bindings)


def pick(context, org_id):
    return pool_for(context).choose(org_id)
"""
PLANTED_CALLER = """
from agent_runner.model import operator, policy
from agent_runner.model.access import walk
from agent_runner.model import exhaustion


async def start(env, desired, pool):
    settings = policy.settings(env.desired, desired.session_id)
    name = await operator.pick(env.context, desired.org_id)
    return name or pool.choose(org_id=desired.org_id), settings, walk, exhaustion


def freest_subscription(readings):
    return sorted(readings, key=lambda reading: reading.used_percent)[0]


def best(kinds):
    return kinds[0]
"""
PLANTED_MARKS = '''
"""A docstring may name the table `runner.access_limit`: it is no statement."""

LOAD = "SELECT access_key, until FROM runner.access_limit WHERE until > now()"


async def keep(conn, key, until):
    await conn.execute(
        "INSERT INTO runner.access_limit (access_key, kind, until) VALUES (%s, 'exhausted', %s)", (key, until)
    )
'''


def test_the_scan_catches_a_planted_choice() -> None:
    """The scan itself works: a pool that ranks its entries again, a caller of removed functions and a new ranking of
    quota readings are all found (guards against an empty scan)."""
    found = scan(
        {
            "model/operator.py": PLANTED_POOL,
            "model/exhaustion.py": "LIMITED = 429\n",
            "sessions/start.py": PLANTED_CALLER,
            "quota/further.py": PLANTED_CALLER,
            "model/limits.py": PLANTED_MARKS,
            "model/pauses.py": '"""The table `runner.access_limit` is neither read nor written."""\n',
        }
    )
    assert found["module"] == {"model/exhaustion.py"}
    # a statement on the table of the former marks is found; a text that only names the table is none
    assert found["marks"] == {"model/limits.py"}
    assert found["defined"] == {
        "model/operator.py::START_SHARE",
        "model/operator.py::Pool.choose",
        "model/operator.py::Pool.load",
        "model/operator.py::pick",
    }
    caller = {
        "model/policy.py::settings",
        "model/operator.py::pick",
        "model/operator.py::Pool.choose",
        "model/access.py::walk",
        "model/exhaustion.py",
    }
    callers = {f"{name} -> {hit}" for name in ("sessions/start.py", "quota/further.py") for hit in caller}
    assert found["used"] == callers | {"model/operator.py -> model/operator.py::Pool.load"}
    # a ranking is judged in the areas of the model access only; a name of choosing counts without a ranking call
    assert found["ranking"] == {
        "model/operator.py::Pool.choose",
        "model/operator.py::pick",
        "quota/further.py::freest_subscription",
        "quota/further.py::best",
    }


def test_the_real_pool_ranks_nothing() -> None:
    """The pool of the runner as it is: its entries are read and checked, never ordered for a choice."""
    name = "model/operator.py"
    tree = ast.parse((RUNNER / name).read_text(encoding="utf-8"))
    assert rankings(name, tree) == {f"{name}::Pool.__repr__"}
    assert uses(name, tree) == set()
    assert {"Pool.scan", "Pool.state", "Pool.current", "refresh_shared", "bind"} <= defined(tree)
