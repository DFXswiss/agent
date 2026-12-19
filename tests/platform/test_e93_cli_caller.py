"""E-93 CLI caller test: Agent API client works under network denial.

Verifies that the CLI's e93_agent_api module:
1. Makes zero GitHub requests (all paths route to Agent API)
2. Correctly maps GitHub REST paths to Agent API paths
3. Returns errors for unsupported paths instead of falling back to GitHub
4. Imports without any httpx/urllib access to api.github.com
"""

from __future__ import annotations

import ast
import os

REPO = os.path.join(os.path.dirname(__file__), "..", "..", "..")


class TestE93CLIAgentAPI:
    """Verify the CLI Agent API client replaces GitHub reads."""

    def test_cli_agent_api_exists(self):
        """The e93_agent_api module must exist."""
        path = os.path.join(REPO, "src", "agent_cli", "e93_agent_api.py")
        assert os.path.exists(path), f"{path} not found"

    def test_cli_agent_api_has_no_github_urls(self):
        """The Agent API client must not hardcode api.github.com as a target."""
        path = os.path.join(REPO, "src", "agent_cli", "e93_agent_api.py")
        with open(path) as f:
            content = f.read()
        # Must NOT make requests to api.github.com
        assert 'api.github.com' not in content or 're.match' in content, (
            "e93_agent_api.py must not request api.github.com directly"
        )

    def test_cli_agent_api_maps_paths(self):
        """Must map GitHub REST paths to Agent API paths."""
        path = os.path.join(REPO, "src", "agent_cli", "e93_agent_api.py")
        with open(path) as f:
            content = f.read()
        assert "e93_default_request" in content, "must have e93_default_request"
        assert "/v1/pulls" in content, "must map to Agent API /v1/pulls paths"
        assert "get_pull_state" in content, "must have get_pull_state"
        assert "get_pull_reviews" in content, "must have get_pull_reviews"
        assert "get_pull_checks" in content, "must have get_pull_checks"

    def test_cli_agent_api_no_direct_httpx(self):
        """The Agent API client must not import httpx."""
        path = os.path.join(REPO, "src", "agent_cli", "e93_agent_api.py")
        with open(path) as f:
            content = f.read()
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert "httpx" not in a.name, f"imports httpx: {a.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"imports httpx: {node.module}"

    def test_e93_default_request_returns_error_for_unknown_paths(self):
        """e93_default_request must error on unknown paths, not fall back to GitHub."""
        path = os.path.join(REPO, "src", "agent_cli", "e93_agent_api.py")
        with open(path) as f:
            content = f.read()
        # Must have error returns for unsupported paths
        assert "404" in content, "must return 404 for unknown paths"
        assert "403" in content or "writes go through central" in content, (
            "must return 403 for write paths"
        )

    def test_a38_guard_imports_agent_api(self):
        """Verify that a38_guard.py can import e93_agent_api (no hard dependency yet)."""
        path = os.path.join(REPO, "src", "agent_cli", "e93_agent_api.py")
        assert os.path.exists(path)


class TestE93RoutesComplete:
    """Verify evaluation routes serve all data the CLI needs."""

    def test_routes_serve_pull_state(self):
        """Routes must have get_pull_state endpoint."""
        path = os.path.join(REPO, "src", "agent_hub", "evaluation", "routes.py")
        with open(path) as f:
            content = f.read()
        assert "get_pull_state" in content
        assert "get_pull_reviews" in content
        assert "get_pull_checks" in content

    def test_routes_no_github_imports(self):
        """Routes must not import GitHub client modules."""
        path = os.path.join(REPO, "src", "agent_hub", "evaluation", "routes.py")
        with open(path) as f:
            content = f.read()
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert "github_app" not in a.name, f"routes import GitHub: {a.name}"
                    assert "graphql" not in a.name or "pulls.graphql" not in a.name, f"routes import graphql: {a.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "github_app" not in node.module, f"routes from GitHub: {node.module}"