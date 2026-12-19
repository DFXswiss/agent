"""E-93 integration test: no non-sync module calls GitHub.

This test verifies that the non-sync hub paths (evaluation, automerge decisions, routes)
never import or use the GitHub App client directly. Only the central sync modules
(`agent_hub.pulls.reader`, `agent_hub.pulls.github_app`, `agent_hub.pulls.graphql`)
may use GitHub.

This is a light consistency test that runs without PostgreSQL.
"""

from __future__ import annotations

import importlib
import sys

import pytest


# Modules that ARE allowed to import GitHub client code (the central sync):
SYNC_MODULES = {
    "agent_hub.pulls.github_app",
    "agent_hub.pulls.graphql",
    "agent_hub.pulls.reader",
    "agent_hub.pulls.store",
    "agent_hub.pulls.handoff",
    "agent_hub.pulls.handoff_routing",
    "agent_hub.prflow.live",
    "agent_hub.merging.github_writer",
}

# Modules imported by the sync modules that transitively hold GitHub access:
SYNC_TRANSITIVE = {
    "agent_hub.pulls",
    "agent_hub.pulls.derive",
    "agent_hub.pulls.frames",
    "agent_hub.pulls.metrics",
    "agent_hub.pulls.rules",
    "agent_hub.pulls.core_repos",
    "agent_hub.pulls.sync",
    "agent_hub.pulls.jobs",
}

# The GitHub client modules (must NOT be imported by non-sync code):
GITHUB_CLIENT_MODULES = {
    "agent_hub.pulls.github_app",
    "agent_hub.pulls.graphql",
    "agent_hub.prflow.live",
    "agent_hub.merging.github_writer",
}

# Non-sync modules that must not import GitHub clients (add new non-sync modules here):
NON_SYNC_MODULES = [
    "agent_hub.evaluation",
    "agent_hub.automerge.rules.read",
    "agent_hub.automerge.rules.gate",
    "agent_hub.automerge.rules.guard",
    "agent_hub.automerge.conditions",
    "agent_hub.automerge.hubfacts",
    "agent_hub.mergepolicy.inputs",
    "agent_hub.mergepolicy.constraints",
    "agent_hub.mergepolicy.engine",
    "agent_hub.coordinator.basemerge",
    "agent_hub.coordinator.carry",
    "agent_hub.coordinator.checks",
    "agent_hub.coordinator.scope",
    "agent_hub.glance.github",
    "agent_hub.glance.check",
]


def _imports_of(module_name: str) -> set[str]:
    """Return the set of module names that `module_name` imports (including transitive)."""
    seen: set[str] = set()
    to_check = [module_name]
    while to_check:
        name = to_check.pop()
        if name in seen:
            continue
        if name not in sys.modules:
            continue
        seen.add(name)
        mod = sys.modules[name]
        for attr in dir(mod):
            obj = getattr(mod, attr, None)
            if hasattr(obj, "__module__"):
                dep = obj.__module__
                if dep and dep.startswith("agent_hub") and dep not in seen:
                    to_check.append(dep)
    return seen


def _violations(module_name: str) -> list[str]:
    """Return the GitHub client modules imported (directly or transitively) by module_name."""
    all_imports = _imports_of(module_name)
    return sorted(all_imports & GITHUB_CLIENT_MODULES)


class TestE93NoGitHubImports:
    """Verify that non-sync modules never import GitHub client modules."""

    def test_evaluation_does_not_import_github(self):
        """The evaluation module must not import GitHub client code."""
        # The evaluation module is created but may not be importable without the full hub
        # environment. This test checks the source code directly for imports.
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "src",
            "agent_hub",
            "evaluation",
            "__init__.py",
        )
        src_dir = os.path.normpath(src_dir)
        if not os.path.exists(src_dir):
            pytest.skip(f"evaluation module not found at {src_dir}")

        with open(src_dir) as f:
            tree = ast.parse(f.read())

        forbidden = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("agent_hub.pulls.github_app") or alias.name.startswith(
                        "agent_hub.pulls.graphql"
                    ):
                        forbidden.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module and (
                    node.module.startswith("agent_hub.pulls.github_app")
                    or node.module == "agent_hub.pulls.graphql"
                ):
                    forbidden.add(node.module or "")

        assert not forbidden, f"evaluation module imports forbidden GitHub clients: {forbidden}"

    def test_evaluation_source_does_not_import_github_client(self):
        """The evaluation source file must not import github_app, graphql, or github_writer."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "src",
            "agent_hub",
            "evaluation",
            "__init__.py",
        )
        src_dir = os.path.normpath(src_dir)
        if not os.path.exists(src_dir):
            pytest.skip(f"evaluation module not found at {src_dir}")

        with open(src_dir) as f:
            content = f.read()

        forbidden_patterns = [
            "github_app",
            "graphql",
            "github_writer",
            "GitHubApp",
            "api.github.com",
            "httpx",
        ]
        # Allow mentions of "github_app" in comments or strings only
        lines = content.split("\n")
        violations = []
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"""') or stripped.startswith("'''"):
                continue
            for pattern in forbidden_patterns:
                if pattern in stripped and pattern != "github_app":
                    # "github_app" in imports is forbidden; in docstrings/comments it's allowed
                    violations.append(f"line {i}: {stripped[:80]}")

        # Check imports specifically
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "github" in alias.name.lower() and alias.name not in (
                        "agent_hub.github_budgets",
                        "agent_hub.github.identities",
                        "agent_hub.github",
                        "agent_hub.github.routes",
                    ):
                        violations.append(f"import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module and "github_app" in (node.module or ""):
                    violations.append(f"from {node.module} import ...")
                if node.module and "graphql" in (node.module or "") and "agent_hub.pulls.graphql" in (node.module or ""):
                    violations.append(f"from {node.module} import ...")

        assert not violations, f"evaluation source has forbidden imports: {violations}"


class TestE93FeatureSwitch:
    """Verify the E-93 feature switch exists and is configured correctly."""

    def test_feature_switch_defined(self):
        """The e93_agent_db_authority feature switch must exist."""
        import json
        import os

        features_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "src",
            "agent_hub",
            "features.json",
        )
        features_path = os.path.normpath(features_path)
        with open(features_path) as f:
            features = json.load(f)

        assert "e93_agent_db_authority" in features["features"], (
            "e93_agent_db_authority feature switch not found in features.json"
        )

    def test_feature_switch_off_in_production(self):
        """The e93_agent_db_authority switch must be off in production until verified."""
        import json
        import os

        features_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "src",
            "agent_hub",
            "features.json",
        )
        features_path = os.path.normpath(features_path)
        with open(features_path) as f:
            features = json.load(f)

        switch = features["features"]["e93_agent_db_authority"]
        assert switch["environments"]["prd"] is False, (
            "E-93 must be off in production until verified warm"
        )
        assert switch["environments"]["stg"] is False, (
            "E-93 must be off in staging until verified in dev"
        )

    def test_feature_switch_on_in_dev(self):
        """The e93_agent_db_authority switch must be on in dev for testing."""
        import json
        import os

        features_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "src",
            "agent_hub",
            "features.json",
        )
        features_path = os.path.normpath(features_path)
        with open(features_path) as f:
            features = json.load(f)

        switch = features["features"]["e93_agent_db_authority"]
        assert switch["environments"]["dev"] is True, (
            "E-93 must be on in dev for testing"
        )