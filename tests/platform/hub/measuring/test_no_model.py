"""A measuring run needs no model (ADR-2852): it ends while every model provider is down. No module of its path, from
the start to the pull request, reaches one that starts a session or an agent, asks a model or reads a subscription."""

from __future__ import annotations

import ast
from importlib.util import find_spec
from pathlib import Path

import agent_hub.measuring

MODEL = (
    "model",
    "subscription",
    "llm",
    "prompt",
    "subagent",
    "orchestrat",
    "claude",
    "codex",
    "quota",
    "coordinator.jobs",
)
"""Parts of the names of the modules that lead to a model or to a session that needs one."""
OWN = "agent_hub.measuring"


def imports(module: str) -> set[str]:
    """The modules of the hub this one names in an import, also inside a function."""
    spec = find_spec(module)
    assert spec is not None, module
    assert spec.origin is not None, module
    found = set()
    for node in ast.walk(ast.parse(Path(spec.origin).read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            found |= {node.module, *(f"{node.module}.{name.name}" for name in node.names)}
    return {name for name in found if name.startswith("agent_")}


def test_no_module_of_a_measuring_run_names_a_model_or_a_session() -> None:
    folder = Path(agent_hub.measuring.__path__[0])
    modules = [f"{OWN}.{path.stem}" for path in folder.glob("*.py") if path.stem != "__init__"]
    assert {f"{OWN}.{name}" for name in ("plan", "place", "orders", "publish", "writer", "sources", "text")} <= set(
        modules
    )
    named = {(module, name) for module in modules for name in imports(module)}
    assert not {pair for pair in named if any(part in pair[1] for part in MODEL)}


def test_the_text_and_the_commit_are_the_same_for_the_same_run() -> None:
    """Made from a template: the words of the pull request depend on the facts of the run alone."""
    source = (Path(agent_hub.measuring.__path__[0]) / "text.py").read_text("utf-8")
    assert imports(f"{OWN}.text") == set()
    assert "random" not in source
    assert "now(" not in source
