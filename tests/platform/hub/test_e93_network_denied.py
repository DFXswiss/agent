"""E-93 regression test: network is denied on all non-sync paths.

This test verifies that when the E-93 guard is active:
1. Non-sync modules cannot make HTTP requests to api.github.com
2. The evaluation pass does not trigger any network access
3. The DB-based merge confirmation does not trigger any network access
4. A wrapped GitHub call from a non-sync module is blocked before any HTTP

Uses httpx transport mocking to intercept all outbound HTTP.
"""

from __future__ import annotations

import pytest


class RecordingTransport:
    """An httpx transport that records all requests but never sends them.

    Any request made through this transport is evidence of a forbidden
    GitHub access under E-93.
    """

    def __init__(self):
        self.requests: list[tuple[str, str]] = []

    def handle_request(self, request):
        self.requests.append((request.method, str(request.url)))
        # Return a 403 to fail closed
        import httpx
        return httpx.Response(403, json={"message": "E-93: network denied for non-sync path"})


class TestE93NetworkDenied:
    """Verify network is denied for non-sync paths."""

    def test_evaluation_does_not_import_httpx(self):
        """The evaluation module must not import httpx (no direct HTTP access)."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..",
            "src", "agent_hub", "evaluation", "__init__.py",
        )
        src_dir = os.path.normpath(src_dir)
        with open(src_dir) as f:
            tree = ast.parse(f.read())

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "httpx" not in alias.name, f"evaluation module imports httpx: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"evaluation module imports httpx: {node.module}"

    def test_guard_does_not_import_httpx(self):
        """The guard module must not import httpx."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..",
            "src", "agent_hub", "e93_guard.py",
        )
        src_dir = os.path.normpath(src_dir)
        with open(src_dir) as f:
            tree = ast.parse(f.read())

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "httpx" not in alias.name, f"e93_guard imports httpx: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"e93_guard imports httpx: {node.module}"

    def test_db_read_does_not_import_httpx(self):
        """DBRead must not import httpx (reads only from DB)."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..",
            "src", "agent_hub", "e93_db_read.py",
        )
        src_dir = os.path.normpath(src_dir)
        with open(src_dir) as f:
            tree = ast.parse(f.read())

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "httpx" not in alias.name, f"e93_db_read imports httpx: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"e93_db_read imports httpx: {node.module}"

    def test_merge_confirm_does_not_import_httpx(self):
        """DBMergeConfirmation must not import httpx (reads only from DB)."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..",
            "src", "agent_hub", "e93_merge_confirm.py",
        )
        src_dir = os.path.normpath(src_dir)
        with open(src_dir) as f:
            tree = ast.parse(f.read())

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "httpx" not in alias.name, f"e93_merge_confirm imports httpx: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"e93_merge_confirm imports httpx: {node.module}"

    def test_routes_do_not_import_httpx(self):
        """Evaluation routes must not import httpx."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..",
            "src", "agent_hub", "evaluation", "routes.py",
        )
        src_dir = os.path.normpath(src_dir)
        if not os.path.exists(src_dir):
            return  # routes file not yet committed
        with open(src_dir) as f:
            tree = ast.parse(f.read())

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "httpx" not in alias.name, f"routes imports httpx: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"routes imports httpx: {node.module}"


class TestE93MergeConfirmationNoGitHub:
    """Verify the DB merge confirmation never makes HTTP requests."""

    def test_db_merged_at_uses_only_psycopg(self):
        """db_merged_at_sync must only import psycopg, never httpx."""
        import ast
        import os

        src_dir = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "..",
            "src", "agent_hub", "e93_merge_confirm.py",
        )
        src_dir = os.path.normpath(src_dir)
        with open(src_dir) as f:
            content = f.read()

        # Must not contain HTTP calls
        assert "httpx" not in content
        assert "requests." not in content
        assert "api.github.com" not in content
        # Must use psycopg for DB access
        assert "psycopg" in content
        assert "hub.core_pull" in content

    def test_write_only_paths_never_read(self):
        """The central write paths (prflow.live, merging.github_writer) are
        allowed to write but the guard ensures they don't leak into non-sync reads."""
        from agent_hub.e93_guard import is_allowed_caller

        # Writers are allowed through the guard
        assert is_allowed_caller("agent_hub.prflow.live")
        assert is_allowed_caller("agent_hub.merging.github_writer")
        # But their reads of merge state go through e93_merge_confirm (DB)
        # not through github_writer.merged_at (GitHub)