"""Verify that E-93 consumer modules never import GitHub client modules.

This test parses the source of key consumer modules and asserts they do not import
`agent_hub.pulls.github_app`, `agent_hub.pulls.graphql`, or `agent_hub.merging.github_writer`.
It runs without PostgreSQL (light consistency).
"""

from __future__ import annotations

import ast
import os

import pytest


def _source_path(module_dotted: str) -> str:
    """Convert a dotted module name to a source file path under src/.
    For packages (directories), resolves to __init__.py."""
    parts = module_dotted.split(".")
    base_path = os.path.normpath(
        os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "src", *parts
        )
    )
    # If it's a directory (package), use __init__.py
    if os.path.isdir(base_path):
        return os.path.join(base_path, "__init__.py")
    return base_path + ".py"


def _forbidden_imports(source: str) -> list[str]:
    """Return the list of forbidden GitHub client imports in the source."""
    tree = ast.parse(source)
    forbidden = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "github_app" in alias.name or "graphql" in alias.name:
                    forbidden.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if "agent_hub.pulls.github_app" in module:
                forbidden.append(f"from {module} import ...")
            if module == "agent_hub.pulls.graphql":
                forbidden.append(f"from {module} import ...")
            if "agent_hub.merging.github_writer" in module:
                forbidden.append(f"from {module} import ...")
    return forbidden


# Modules that must NOT import GitHub clients (consumer paths under E-93):
CONSUMER_MODULES = [
    "agent_hub.evaluation",
    "agent_hub.evaluation.routes",
    "agent_hub.e93_guard",
]


class TestE93NoGitHubImports:
    @pytest.mark.parametrize("module_name", CONSUMER_MODULES)
    def test_consumer_has_no_github_client_imports(self, module_name: str):
        path = _source_path(module_name)
        if not os.path.exists(path):
            pytest.skip(f"{module_name} source not found at {path}")
        with open(path) as f:
            source = f.read()
        forbidden = _forbidden_imports(source)
        assert not forbidden, (
            f"{module_name} imports forbidden GitHub clients: {forbidden}"
        )

    def test_evaluation_init_no_github(self):
        """Quick inline check specific to evaluation __init__.py."""
        path = _source_path("agent_hub.evaluation")
        if not os.path.exists(path):
            pytest.skip(f"evaluation source not found")
        with open(path) as f:
            source = f.read()
        # These patterns must NOT appear as imports
        assert "from agent_hub.pulls.github_app" not in source
        assert "from agent_hub.pulls.graphql" not in source
        assert "from agent_hub.merging.github_writer" not in source
        assert "import agent_hub.pulls.github_app" not in source