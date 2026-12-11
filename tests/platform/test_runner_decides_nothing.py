"""E-73: a runner device decides nothing about the model access of a session (KONZEPT E-73, ADR-818 sections 1 and
10).

The hub decides which model access a session runs on - the kind and, within the organization's subscriptions, which
one - and the runner carries the order out. This suite turns red as soon as a choice comes back into
`src/agent_runner`:

- **a removed name**: a function, class, method or constant ADR-818 section 10 removed is defined again in the module
  it lived in (`REMOVED`), or a module of the runner names one of them (`operator.pick(...)`, `from
  agent_runner.model.access import walk`, `pool.choose(...)`);
- **a removed module**: `model/exhaustion.py` exists again;
- **a ranking**: a function anywhere in `src/agent_runner` orders or picks among subscriptions, pool entries, quota
  readings or access kinds - it calls `min`, `max`, `sorted`, `.sort()` or a `heapq` selection and speaks of them
  (`VOCABULARY`) -, or carries a name of choosing (`CHOOSING`). The whole runner is scanned, not only the model
  area: a choice of the access could come back in any module (the start of a session, a reconcile step). A choice
  needs no `def` either: the code outside the functions is scanned as well - a constant computed by a ranking at the
  top of a module or of a class (`<file>::<module>`) - and so is a lambda bound to a name of choosing;
- **the former marks**: a module reads or writes the table `runner.access_limit` (`MARKS_SQL`), where the runner kept
  the accesses it had found used up, blocked or deferred - the hub keeps the limits (`hub.access_limit`).

What only measures or reports may sort, and other areas of the runner order and choose things that are no model
access (files of a checkout, migrations, virtual machines, mailboxes): each such function is listed in `ALLOWED` with
the reason, and every entry must still be needed (a stale entry fails as well).
`test_the_scan_catches_a_planted_choice` proves the scan itself on a planted source.

**The measurement after a `429` is allowed, and only as measurement** (`MEASURES_AFTER_LIMIT`): the runner still
reads the quota of an access at once after the provider limited it, because the measuring stays on the device until
ADR-538 P2 (ADR-818 sections 10 and 13 h). The module that does it may reach nothing that marks, moves or orders: it
imports the access keys only (`MEASURING_IMPORTS`), holds no SQL and writes no outbox item itself - the quota polls
it brings forward send theirs.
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
        # ADR-791 on the runner (ADR-818 section 11: the hub binds and decides inside the bound family): the access
        # kinds of a provider family the walk kept a session in, and the binding the first resolution set
        "family_kinds",
        "bound",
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
    # `inherited`: the binding a child took from its parent on the runner (ADR-791 section 2) - the hub's now
    "subagents/controller.py": ("model_refusal", "inherited"),
}
REMOVED_MODULES = ("model/exhaustion.py",)
"""The checks after a `429`, the streaks and the marks of an access: the hub keeps the limits (`hub.access_limit`)."""

POOL_NAMES = frozenset({"pool"})
"""The name a `model.operator.Pool` is held under where its removed methods were called."""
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
    "dfxkeys/issuer.py::fallback_api": "reads whether the hub takes the items of ADR-081; no access is chosen",
    # outside the model area: what is ordered or chosen there is no model access
    "credentials/cache.py::<module>": "the credential kinds of the record format (github, mailbox, ...) by name",
    "admission.py::Admission.estimate_s": "the waiting time of a VM request in the admission queue",
    "assignments/teardown.py::revoke": "the workgroups of the live VMs in a stable order for the teardown",
    "ci/controller.py::Controller._advance": "the heads and build rules of the CI controller by rank, no access",
    "ci/controller.py::Controller._orders": "the manual CI commands of a repository in the order of their comments",
    "ci/controller.py::Controller._seed": "the manual CI commands marked handled in the order of their comments",
    "ci/install.py::_registry_target": "the images of a registry's build rules by name, for its token, no access",
    "cfpages/files.py::_assets": "the files of a Cloudflare Pages upload in path order",
    "cfpages/files.py::_functions": "the unknown function files of a Pages upload, listed in an error",
    "cfpages/files.py::digest_of": "the digest of a Pages upload over its files in path order",
    "config.py::environment": "the configured organizations of the operator's directory as one sorted text",
    "contexts/gitpart.py::_committed": "the files of a context checkpoint in path order",
    "contexts/gitpart.py::_decide": "the files and deletions of a context checkpoint in path order",
    "contexts/gittree.py::encode": "the file list of a context checkpoint, encoded in path order",
    "contexts/restore.py::Restorer.fallback": "the emergency path of a context restore: a fresh session",
    "contexts/restore.py::choose": "the newest context checkpoint among the candidates of a restore",
    "contexts/store.py::fallback_times": "the checkpoint time a session would continue from after a move",
    "crypto/log/catchup.py::missing_wraps": "the key slots a device still has to wrap, in slot order",
    "crypto/log/platform.py::PlatformState.projection": "the platform log's state as a document with sorted keys",
    "crypto/log/vectors.py::build_log": "test vectors of the organization log with sorted members",
    "crypto/log/wraps.py::unconfirmed": "the key wraps the hub has not confirmed, in a stable order",
    "dfxkeys/issuer.py::Issuer.sweep": "the DFX keys the issuer no longer lists, kept in key order for removal",
    "github/commit.py::finish": "the changed paths of a commit in path order",
    "github/events.py::fallback_s": "how long a wait for GitHub checks waits for an event before it reads again",
    "github/quota.py::Meter.fallback": "counts the reads of the GitHub API that an event did not spare, per endpoint",
    "github/quota.py::ResponseCache.fallback": "whether only its age keeps a cached answer of GitHub from being fresh",
    "github/gitobj.py::tree_sha": "the entries of a Git tree in Git's order",
    "github/keeper_migrations.py::_id_renames": "the new migration files of a branch in their order",
    "github/keeper_migrations.py::_renumbered": "the new migration files of a branch in their order",
    "loki/reads.py::task_outside": "the sessions of a task outside the permitted access, in a stable query (ADR-775)",
    "queries/refetch.py::_pull": "the scopes of a read pulled again from the hub, in a stable order",
    "contexts/gittree.py::record_blobs": "the blobs a context checkpoint leaves out, recorded in sha order (ADR-776)",
    "github/merge_base.py::_exported": "the skipped files of a workspace export, listed by path",
    "github/merge_base.py::write_changes": "the written and deleted files of a prepared merge by path",
    "github/merge_base.py::write_import": "the directories and files of a prepared merge in path order",
    "github/merge_prep.py::digest": "the digest of a prepared merge over its files in path order",
    "github/migration_numbers.py::_clean": "the migration numbers of a series in ascending order",
    "github/migration_numbers.py::_repairs": "the first duplicate migration number of a series",
    "github/migration_numbers.py::_with_ids": "the highest migration ID of a series and its new files by name",
    "github/migration_numbers.py::assess": "the findings about a branch's migrations in a stable order",
    "inbox/pull.py::Inbox.pending": "the kinds of inbox items of a pull request to the hub, as one sorted text",
    "install/release.py::Manifest.document": "the files of a release manifest in path order",
    "mail/mailboxes.py::choose": "the released mailbox a mail operation names",
    "metrics/textfile.py::_workvm_slots": "the work VM kinds of a metrics file in name order",
    "operations/cli.py::cmd_drain": "the operation types still running, listed in a CLI message",
    "profiles/session_request.py::harness_line": "the operation types of a rights profile in the harness text",
    "queries/analysis_api.py::audit_row": "the token figures of an audit row's detail in key order",
    "queries/projection.py::_replay": "the whiteboard entries of a projection, newest first",
    "queries/tools/list_members.py::list_members": "the members of a workgroup: people first, then by name",
    "queries/tools/list_members.py::list_members.read": "the members of a workgroup: people first, then by name",
    "registry.py::reconcile_steps": "the reconcile steps of the daemon by their order number",
    "skills/manifest.py::plan": "the files of a skill in path order",
    "store/migration_files.py::check_series": "the migration files of the runner's store by version",
    "store/migration_files.py::load": "the migration files of a directory by name",
    "vaultuse/vm.py::check": "the vault item names of a job also in its env, sorted for a stable refusal text",
    "vm/golden.py::cache_tag": "the tag of a golden image cache over its entries in path order",
    "vm/golden_switch.py::GoldenSwitch.run_pass": "the session VMs a golden switch replaces, in its own order",
    "vm/guest_stand.py::golden_uses": "the golden images in use, the current one first",
    "vm/lifecycle.py::VmManager._choose": "the session VM of a placement (room on this device), never an access",
    "vm/lifecycle.py::VmManager._choose_once": "the session VM of a placement, never an access",
    "vm/lifecycle.py::VmManager._closed_fallback": "the last-resort session VM of a placement (ADR-075)",
    "vm/lifecycle.py::VmManager._size_fallback": "the session VM a subagent passed over for its size",
    "workvm/firewall.py::check": "the missing firewall entries of the work VMs, listed in an error",
    "workvm/resources.py::choose": "the size of a work VM for a resource declaration",
    "workvm/sshagent.py::Forwarding._decided": "the shortest validity of the hub's decisions on an SSH forwarding",
    "workvm/testrun.py::TestRuns.choose": "the size of a test run's VM for its resource declaration (ADR-390)",
    "workvm/sync.py::merge_from_vm": "the directories and files a work VM sync writes, parents first",
}

MEASURES_AFTER_LIMIT: dict[str, str] = {
    "quota/after_limit.py": (
        "after a `429` of the provider the quota of that access is read at once and reported: measuring stays on the "
        "runner until ADR-538 P2 (ADR-818 sections 10 and 13 h); the hub acts on the reading, the runner marks nothing"
    ),
}
"""The modules that react to a limit of the provider, each with the reason it may (module docstring)."""
MEASURING_IMPORTS = frozenset({"agent_runner.model.limits"})
"""What such a module may import of the runner: the names of the access keys. Nothing that marks, moves or orders."""
REACTION = re.compile(r"(^|_)(LIMITED|RATE_LIMITED|TOO_MANY_REQUESTS)$")
"""A module constant for the provider's `429`: the module reacts to a limit."""


def reacts(tree: ast.Module) -> bool:
    """The module names the provider's `429` as a constant of its own (`LIMITED = 429`), as `model/exhaustion.py`
    did: it reacts to a limit."""
    limits = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == 429
    ]
    return any(
        isinstance(target, ast.Name) and REACTION.search(target.id) for node in limits for target in node.targets
    )


def reaches(tree: ast.Module) -> set[str]:
    """What a measuring module reaches beyond measurement: a module of the runner outside `MEASURING_IMPORTS`, a
    statement of SQL, or an outbox item it writes itself (`enqueue`)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None and node.module.startswith("agent_runner"):
            found.update(
                name
                for name in (f"{node.module}.{alias.name}" for alias in node.names)
                if name not in MEASURING_IMPORTS and node.module not in MEASURING_IMPORTS
            )
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.startswith("agent_runner"))
        elif isinstance(node, ast.Attribute) and node.attr == "enqueue":
            found.add("enqueue")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL.search(node.value):
            found.add("sql")
    return found


SQL = re.compile(r"\b(INSERT\s+INTO|UPDATE\s+\w+(\.\w+)?\s+SET|DELETE\s+FROM|SELECT\s+.+\s+FROM)\b", re.IGNORECASE)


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


def _ranking_call(node: ast.AST) -> bool:
    """The node is a call of a ranking (`RANKING_CALLS`) over something of the model access (`VOCABULARY`)."""
    if not isinstance(node, ast.Call):
        return False
    called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
    # `min(a, b)` and `max(a, b)` of two values bound a number; over one iterable (or with `key`) they pick
    bounds = called in ("min", "max") and len(node.args) > 1 and not node.keywords
    return called in RANKING_CALLS and not bounds and VOCABULARY.search(_spoken(node)) is not None


def _ranks(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """The function - its lambdas and inner functions included - calls a ranking over something of the model
    access."""
    return any(_ranking_call(node) for node in ast.walk(function))


def _outside(tree: ast.Module) -> list[ast.AST]:
    """Every node of a module outside its functions: the statements of the module and of its classes - constants,
    defaults, decorators - and the lambdas bound there. A choice needs no `def`."""
    found: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append(child)
                visit(child)

    visit(tree)
    return found


def _bound_lambdas(tree: ast.Module) -> set[str]:
    """The names a lambda is bound to anywhere in the module (`pick = lambda entries: ...`): functions without a
    `def`, which `_functions` does not list."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Lambda):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.update(target.id for target in targets if isinstance(target, ast.Name))
    return found


MODULE_LEVEL = "<module>"
"""The name of a module's code outside its functions in a finding (`<file>::<module>`)."""


def rankings(name: str, tree: ast.Module) -> set[str]:
    """`<file>::<function>` of every function of the module that ranks or says it chooses, `<file>::<name>` of every
    lambda bound to a name of choosing, and `<file>::<module>` when the code outside the functions ranks - a
    constant computed by a ranking, a default, a lambda bound at the top of the module or of a class."""
    found = {
        f"{name}::{qualified}"
        for qualified, function in _functions(tree)
        if _ranks(function) or CHOOSING.search(function.name)
    }
    found.update(f"{name}::{bound}" for bound in _bound_lambdas(tree) if CHOOSING.search(bound))
    if any(_ranking_call(node) for node in _outside(tree)):
        found.add(f"{name}::{MODULE_LEVEL}")
    return found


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
    referred to), `module` (a removed module exists), `ranking` (a function ranks or chooses), `marks` (a module
    reads or writes the table of the former marks), `reacts` (a module reacts to a limit of the provider) and
    `reaches` (a module allowed to measure after a limit reaches beyond measurement)."""
    kinds = ("defined", "used", "module", "ranking", "marks", "reacts", "reaches")
    found: dict[str, set[str]] = {kind: set() for kind in kinds}
    for name, text in sources.items():
        tree = ast.parse(text, filename=name)
        if name in REMOVED_MODULES:
            found["module"].add(name)
        if marks(tree):
            found["marks"].add(name)
        if reacts(tree):
            found["reacts"].add(name)
        if name in MEASURES_AFTER_LIMIT:
            found["reaches"].update(f"{name} -> {hit}" for hit in reaches(tree))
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
    # the read of the quota after a `429` is measurement, allowed by name with its reason - and nothing else reacts
    assert found["reacts"] == set(MEASURES_AFTER_LIMIT)
    assert found["reaches"] == set()
    assert all(reason for reason in MEASURES_AFTER_LIMIT.values())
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


PREFERRED_KINDS = sorted(KINDS, key=lambda kind: COST[kind])
pick_entry = lambda entries: entries[0]


class Kinds:
    order: tuple = tuple(sorted(ACCESS_KINDS))
    fallback_kind = lambda self: self.order[-1]
"""
PLANTED_INNER = """
def carry_out(entries):
    prefer = lambda found: found[0]
    return prefer(entries)
"""
PLANTED_MEASURE = """
from agent_runner.model import limits, pauses
from agent_runner.model.limits import own_key
from agent_runner.sync.runtime import runtime
import agent_runner.model.orders

LIMITED = 429
MARK = "INSERT INTO runner.model_pause (session_id, kind) VALUES (%s, 'wait')"


async def confirm(env, conn, key):
    await runtime(env.context).enqueue(conn, "quota", {"limited": {"at": limits.own_key(key)}})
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
            "quota/after_limit.py": PLANTED_MEASURE,
            "quota/reader.py": "RATE_LIMIT_MIN_S = 300.0\nSTATUS = 429\n",
            "model/gateways.py": PLANTED_INNER,
        }
    )
    assert found["module"] == {"model/exhaustion.py"}
    # a module that reacts to the provider's `429` is found wherever it lives; the one allowed to measure is held
    # to measurement: no module that pauses or orders, no outbox item of its own, no SQL
    assert found["reacts"] == {"model/exhaustion.py", "quota/after_limit.py"}
    assert found["reaches"] == {
        "quota/after_limit.py -> agent_runner.model.pauses",
        "quota/after_limit.py -> agent_runner.sync.runtime.runtime",
        "quota/after_limit.py -> agent_runner.model.orders",
        "quota/after_limit.py -> enqueue",
        "quota/after_limit.py -> sql",
    }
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
    # a ranking is found in every module of the runner - the start of a session as well as the quota area; a name
    # of choosing counts without a ranking call. A choice needs no `def`: a constant computed by a ranking at the
    # top of a module or of a class is found as the module's own code, and a lambda bound to a name of choosing
    # as a function of that name - at the top of a module, in a class and inside a function
    without_def = {"<module>", "pick_entry", "fallback_kind"}
    assert found["ranking"] == {
        "model/operator.py::Pool.choose",
        "model/operator.py::pick",
        "model/gateways.py::prefer",
        *(
            f"{name}::{hit}"
            for name in ("sessions/start.py", "quota/further.py")
            for hit in {"freest_subscription", "best", *without_def}
        ),
    }
    # code outside the functions that ranks nothing of the model access, and a lambda of another name, are none
    plain = "LIMITS = sorted(SIZES)\nORDER = min(3, 4)\nread = lambda entries: entries[0]\nkept: object = lambda: 1\n"
    assert rankings("vm/sizes.py", ast.parse(plain)) == set()
    annotated = "choose: object = lambda entries: entries[0]\nnamed: object = 1\n"
    assert rankings("vm/sizes.py", ast.parse(annotated)) == {"vm/sizes.py::choose"}


def test_the_real_pool_ranks_nothing() -> None:
    """The pool of the runner as it is: its entries are read and checked, never ordered for a choice."""
    name = "model/operator.py"
    tree = ast.parse((RUNNER / name).read_text(encoding="utf-8"))
    assert rankings(name, tree) == {f"{name}::Pool.__repr__"}
    assert uses(name, tree) == set()
    assert {"Pool.scan", "Pool.state", "Pool.current", "refresh_shared", "bind"} <= defined(tree)
