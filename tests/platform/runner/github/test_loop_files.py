"""No file work in the event loop's thread in the package `agent_runner.github` (HOT-52).

The runner reported `runner.loop stalled seconds=2.2 at=pathlib.py unlink <- github/snapshot.py trim <- github/commit.py
check`: a commit's pre-check removed thousands of exported blobs in the event loop, and a stalled loop answers hook
decisions late, so the guest ends sessions (HOT-51). Every call of a file API in an `async` function of the package must
run in a worker (`bulkio.run`, `asyncio.to_thread` or `run_in_executor`): this test reads the source and names each
direct call that does not.
"""

from __future__ import annotations

import ast
from pathlib import Path

import agent_runner.github

PACKAGE = Path(agent_runner.github.__file__).parent
FILE_CALLS = frozenset(
    {
        "exists",
        "glob",
        "is_dir",
        "is_file",
        "iterdir",
        "listdir",
        "lstat",
        "makedirs",
        "mkdir",
        "open",
        "read_bytes",
        "read_text",
        "remove",
        "rename",
        "rglob",
        "rmdir",
        "rmtree",
        "scandir",
        "stat",
        "touch",
        "unlink",
        "walk",
        "write_bytes",
        "write_text",
    }
)
OFFLOADS = frozenset({"run", "to_thread", "run_in_executor"})


def _name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _calls(function: ast.AsyncFunctionDef) -> list[ast.Call]:
    """The calls of `function`'s own body, without nested functions and without the arguments of an offload."""
    found: list[ast.Call] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return
        if isinstance(node, ast.Call):
            if _name(node) in OFFLOADS:
                return
            found.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in function.body:
        visit(statement)
    return found


def test_no_async_function_of_the_package_does_file_work_in_the_loop() -> None:
    offending = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                offending += [
                    f"{path.relative_to(PACKAGE)}:{call.lineno} {node.name}: {_name(call)}"
                    for call in _calls(node)
                    if _name(call) in FILE_CALLS
                ]
    assert offending == []


def test_the_check_finds_file_work_in_the_loop() -> None:
    source = (
        "async def bad(path):\n    path.unlink()\n    await bulkio.run(path.unlink)\n"
        "    await asyncio.to_thread(lambda: path.stat())\n"
    )
    function = ast.parse(source).body[0]
    assert isinstance(function, ast.AsyncFunctionDef)
    assert [(_name(call), call.lineno) for call in _calls(function) if _name(call) in FILE_CALLS] == [("unlink", 2)]
