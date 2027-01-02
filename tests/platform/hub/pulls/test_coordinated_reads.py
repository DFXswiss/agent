"""ADR-1516 section 2: for coordination a repository the hub reads only for the overview (`hub.core_repo.coordinated`
false) is what an unlisted one is. So every statement of the hub that takes a listed core repository
(`unlisted_at IS NULL` on a `hub.core_repo` row) also reads `coordinated` - except the reader's own modules, which list,
read and count exactly those repositories too (`READER`).

A net, not a proof: it reads the string constants of each statement of every module of `agent_hub` (an assignment, a
return or an expression, with its f-strings and concatenations), so a new coordination reader that `develop` brings in
fails here until it reads `coordinated` as well, or is named here with its reason."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4] / "src" / "agent_hub"
READER = {
    "pulls/store.py": "the reader's list of the repositories it reads, every listed one (ADR-1137 sections 2 and 3)",
    "pulls/handoff.py": "the webhook hand-off writes every listed repository the reader reads (ADR-1137 section 3)",
    "pulls/sync.py": "the job that writes the reader's list itself, with `coordinated` (ADR-1516 section 2)",
    "pulls/shown.py": (
        "the facts and figures of the overview, stored for the repositories of the setting (ADR-1516 sections 3 and 13)"
    ),
    "pulls/linked.py": "the end of a linked pull request (ADR-1316 D-2): every listed repository, also an overview-only"
    " one, is left to the reader's state, and only a repository without any listed row is read by the job itself",
    "pulls/held.py": "the one rule of which named pull request the reader holds current (ADR-1316 D-2), shared by"
    " `pulls/linked.py`, which leaves those to the reader, and the open list of `contexts/watch.py`: every listed"
    " repository, also an overview-only one, as `pulls/linked.py` takes it",
    "pulls/redbranch/told.py": "the repositories whose branches the job `pulls.red_branches` judges anew (ADR-4679): it"
    " names every listed one with the commit, also an overview-only one, and the job asks by itself which are in effect"
    " (`pulls/redbranch/store.py`, `FOLLOWED`). It decides no coordination",
    "pulls/covered/repos.py": "the covered repositories of the page (ADR-4518): one is covered only while no listed row"
    " names it, also no overview-only one, whose pull requests the page counts by its core rows; reading `coordinated`"
    " here would count that one twice. It decides no coordination",
    "pulls/covered/created.py": "the pull requests the platform created outside the core list (ADR-4675), by the rule"
    " of `pulls/covered/repos.py`: the core reader keeps those of every listed repository, also of an overview-only"
    " one, so reading `coordinated` here would keep and show them twice, in a repository that module retires. It"
    " decides no coordination",
    "deliveryledger/askstore.py": "the read anew for a lost delivery nobody can take in (ADR-2032, `REPOSITORIES`): it"
    " hands every listed row of the repository GitHub names, also an overview-only one, to the reader, which reads them"
    " all, as `pulls/handoff.py` does for a delivery that arrived. It decides no coordination",
    "contexts/linkstates.py": "the stored state of a linked pull request: the row of every listed repository the reader"
    " can read says whether it is open, also of an overview-only one, as `pulls/linked.py` takes it; whether the hub"
    " merges there asks `coordinated` itself (`_facts_sql`, `_going_sql`)",
    "github_access.py": "the organization's list half of the installation's scope: every repository the reader reads"
    " (ADR-1778); coordination keeps its own `coordinated` condition (`coordinator.carry.TASK_PULL`)",
    "records/outside.py": "the review records outside the core list: every listed repository, also an overview-only"
    " one, is never outside it, so a listing by any organization of the device keeps the comments (`_UNLISTED`)",
    "records/outside_missing.py": "created pull requests outside the core list without a row (`MISSING`, #5865): the"
    " rule of `records/outside.py`, a listed repository, also an overview-only one, is never outside it, so reading"
    " `coordinated` here would make rows of pull requests the core reader keeps. It decides no coordination",
    "pulls/review_carry.py": "the reviews carried over outside the core list (`DUE_OUTSIDE`, ADR-2930): the rule of"
    " `records/outside.py`, a listed repository, also an overview-only one, is never outside it; `DUE`, the core list's"
    " own statement, reads `coordinated`",
    "personwaits.py": "the end of a pull request's wait for a person: the migration filled it for every listed"
    " repository and the situation of a task names it there, so a person's setting ends it in an overview-only one"
    " too (ADR-1517 section 8)",
    "automerge/heads.py": "the heads the platform's writes published (ADR-695, addendum of 2026-12-29): kept for every"
    " listed repository, also an overview-only one, so one that is coordinated later still knows who wrote its"
    " branches; the merge owner's exemption that reads them asks `coordinated` itself (`owners.holds`)",
    "pulls/device_writer.py": "the company account that writes a repository for a device (HOT-33 points 11 to 16): the"
    " same in every repository, and what the reader keeps of every listed one, also an overview-only one, says where a"
    " branch is. It decides no coordination",
}
"""The modules that take every listed repository on purpose, with their reason."""


ALIAS = re.compile(r"\bhub\.core_repo\s+(?:AS\s+)?([A-Za-z_]\w*)", re.IGNORECASE)
"""The alias a statement gives a `hub.core_repo` row (`hub.core_repo r`, `hub.core_repo AS repo`)."""


def _own_parts(node: ast.stmt) -> list[ast.AST]:
    """The expressions of a statement itself, without the statements of its body: the target and value of an
    assignment, and the header of a compound statement (`for row in c.execute(...)`, `with ...`, `if ...`, `while`)."""
    parts: list[ast.AST] = []
    for _, value in ast.iter_fields(node):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, ast.AST) and not isinstance(item, ast.stmt):
                parts.append(item)
    return parts


def _strings(node: ast.stmt) -> str:
    return " ".join(
        item.value
        for part in _own_parts(node)
        for item in ast.walk(part)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    )


def takes_listed_rows(text: str) -> bool:
    """Whether the strings of one statement take a listed `hub.core_repo` row without reading `coordinated`."""
    if "core_repo" not in text or "coordinated" in text:
        return False
    aliases = {alias.lower() for alias in ALIAS.findall(text)} | {"r"}
    for alias in re.findall(r"\b([A-Za-z_]\w*)\.unlisted_at\s+IS\s+NULL", text, re.IGNORECASE):
        if alias.lower() in aliases:
            return True
    bare = re.search(r"(?<![\w.])unlisted_at\s+IS\s+NULL", text, re.IGNORECASE) is not None
    selects = re.search(r"\bFROM\s+hub\.core_repo\b", text, re.IGNORECASE) is not None
    return bare and selects and "core_branch" not in text


def statements_without_coordinated(root: Path = ROOT) -> list[str]:
    """`module:line` of every statement that takes a listed `hub.core_repo` row without reading `coordinated`."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        module = path.relative_to(root).as_posix()
        if module in READER:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.stmt) and takes_listed_rows(_strings(node)):
                found.append(f"{module}:{node.lineno}")
    return sorted(set(found))


def test_every_reader_of_listed_core_repositories_reads_coordinated() -> None:
    assert statements_without_coordinated() == []


def test_the_reader_modules_exist() -> None:
    assert sorted(module for module in READER if not (ROOT / module).is_file()) == []


def test_the_scan_finds_a_statement_without_coordinated(tmp_path: Path) -> None:
    (tmp_path / "late.py").write_text(
        'A = "SELECT p.id FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.unlisted_at IS NULL"\n'
        'B = "SELECT id FROM hub.core_repo WHERE unlisted_at IS NULL AND coordinated"\n'
        'C = "SELECT id FROM hub.core_branch b WHERE b.unlisted_at IS NULL"\n'
        'def f(c):\n    return c.execute(f"SELECT id FROM hub.core_repo WHERE org_id = {1} AND unlisted_at IS NULL")\n',
        encoding="utf-8",
    )
    assert statements_without_coordinated(tmp_path) == ["late.py:1", "late.py:5"]


def test_the_scan_reads_headers_of_compound_statements_and_every_alias(tmp_path: Path) -> None:
    """Review 1 of the merged #1516: a statement in the header of `for`, `with`, `if` or `while`, and an alias other
    than `r` (also next to `hub.core_branch`), are found too; a statement inside the body is found once, at its line."""
    (tmp_path / "late.py").write_text(
        "def f(c):\n"
        '    for row in c.execute("SELECT id FROM hub.core_repo WHERE unlisted_at IS NULL"):\n'
        "        pass\n"
        '    with c.execute("SELECT 1 FROM hub.core_repo repo WHERE repo.unlisted_at IS NULL") as cur:\n'
        "        pass\n"
        '    if c.execute("SELECT 1 FROM hub.core_repo AS cr JOIN hub.core_branch b ON b.repo_id = cr.id"\n'
        '                 " WHERE cr.unlisted_at IS NULL"):\n'
        '        x = "SELECT 1 FROM hub.core_repo r WHERE r.unlisted_at IS NULL AND r.coordinated"\n'
        '    while c.execute("SELECT 1 FROM hub.core_branch b WHERE b.unlisted_at IS NULL"):\n'
        "        pass\n",
        encoding="utf-8",
    )
    assert statements_without_coordinated(tmp_path) == ["late.py:2", "late.py:4", "late.py:6"]
