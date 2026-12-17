"""ADR-1516 section 2: for coordination a repository the hub reads only for the overview (`hub.core_repo.coordinated`
false) is what an unlisted one is. So every statement of the hub that takes a listed core repository
(`unlisted_at IS NULL` on a `hub.core_repo` row) also reads `coordinated` - except the reader's own modules, which list,
read and count exactly those repositories too (`READER`).

A net, not a proof: it reads the string constants of each statement of every module of `agent_hub` (an assignment, a
return or an expression, with its f-strings and concatenations), so a new coordination reader that `develop` brings in
fails here until it reads `coordinated` as well, or is named here with its reason."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4] / "src" / "agent_hub"
READER = {
    "pulls/store.py": "the reader's list of the repositories it reads, every listed one (ADR-1137 sections 2 and 3)",
    "pulls/handoff.py": "the webhook hand-off writes every listed repository the reader reads (ADR-1137 section 3)",
    "pulls/sync.py": "the job that writes the reader's list itself, with `coordinated` (ADR-1516 section 2)",
    "pulls/overview.py": "the counts of the overview, which take the repositories of the setting (ADR-1516 section 3)",
}
"""The modules that take every listed repository on purpose, with their reason."""


def _strings(node: ast.AST) -> str:
    return " ".join(
        item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str)
    )


def statements_without_coordinated(root: Path = ROOT) -> list[str]:
    """`module:line` of every statement that takes a listed `hub.core_repo` row without reading `coordinated`."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        module = path.relative_to(root).as_posix()
        if module in READER:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign | ast.AnnAssign | ast.Return | ast.Expr):
                continue
            text = _strings(node)
            if "core_repo" not in text or "coordinated" in text:
                continue
            listed = "r.unlisted_at IS NULL" in text or (
                "unlisted_at IS NULL" in text and "FROM hub.core_repo" in text and "core_branch" not in text
            )
            if listed:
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
