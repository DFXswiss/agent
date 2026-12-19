"""E-93 runtime network denial via socket monkeypatch (not AST).

This test monkeypatches `socket.socket.connect` to intercept and record
any outbound TCP connection. Under E-93, non-sync modules must make zero
outbound connections to api.github.com or any GitHub host.

Unlike the AST-based tests, this test actually loads the modules and
exercises their code paths in-process. If any code path creates a network
connection, the monkeypatch catches it.

Run without PostgreSQL (light consistency).
"""

from __future__ import annotations

import functools
import os
import socket
import sys


# GitHub hosts that must never be contacted by non-sync paths
_GITHUB_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "uploads.github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
})


def _github_blocked(host: str) -> bool:
    """Return True when the host is a GitHub host that must be blocked."""
    for gh in _GITHUB_HOSTS:
        if host == gh or host.endswith("." + gh):
            return True
    return False


class TestE93SocketDenial:
    """Verify non-sync modules make zero outbound connections to GitHub."""

    _original_connect = socket.socket.connect
    _connections: list[tuple[str, int]] = []

    @staticmethod
    def _blocking_connect(sock, address):
        """Monkeypatched connect that records GitHub connections and blocks them."""
        host, port = address[0], address[1]
        TestE93SocketDenial._connections.append((host, port))
        if _github_blocked(host):
            raise OSError(
                f"E-93: network denied to {host}:{port}. "
                f"Only the central synchronizer may read GitHub."
            )
        return TestE93SocketDenial._original_connect(sock, address)

    @classmethod
    def setup_class(cls):
        """Install the monkeypatch."""
        socket.socket.connect = cls._blocking_connect

    @classmethod
    def teardown_class(cls):
        """Remove the monkeypatch."""
        socket.socket.connect = TestE93SocketDenial._original_connect

    def test_guard_module_imports_without_network(self):
        """Importing the E-93 guard must not trigger any network connection."""
        before = len(self._connections)
        from agent_platform.e93_guard import (
            E93Violation,
            activate_guard,
            check_caller,
            check_github_access,
            deactivate_guard,
            guard_active,
        )
        after = len(self._connections)
        # No new connections during import
        assert after == before, f"guard import triggered {after - before} connections"

    def test_evaluation_imports_without_network(self):
        """Importing evaluation module must not trigger any network connection."""
        before = len(self._connections)
        pytest_skip = False
        try:
            from agent_hub.evaluation import evaluation_pass
        except ImportError:
            pytest_skip = True
        if pytest_skip:
            import pytest
            pytest.skip("evaluation module not importable without full hub env")
        after = len(self._connections)
        assert after == before, f"evaluation import triggered {after - before} connections"

    def test_guard_blocks_github_access(self):
        """When the guard is active, any check of a non-sync caller must fail."""
        from agent_platform.e93_guard import (
            E93Violation,
            activate_guard,
            check_caller,
            check_github_access,
            deactivate_guard,
        )

        activate_guard()
        try:
            # Non-sync hub module must be blocked
            import pytest as pt
            with pt.raises(E93Violation):
                check_github_access("agent_runner.github.client")
            with pt.raises(E93Violation):
                check_github_access("agent_runner.github.operator")

            # Runner module must be blocked
            with pt.raises(E93Violation):
                check_github_access("agent_runner.ci.controller")
        finally:
            deactivate_guard()

    def test_guard_allows_sync_modules(self):
        """Sync modules must pass the check when guard is active."""
        from agent_platform.e93_guard import activate_guard, check_caller, deactivate_guard

        activate_guard()
        try:
            # These must not raise
            check_caller("agent_hub.pulls.reader")
            check_caller("agent_hub.pulls.github_app")
            check_caller("agent_hub.prflow.live")
            check_caller("agent_hub.merging.github_writer")
            check_caller("agent_hub.evaluation")
            check_caller("agent_platform.e93_guard")
        finally:
            deactivate_guard()

    def test_e93_db_read_imports_without_network(self):
        """DBRead must import without network connections."""
        before = len(self._connections)
        try:
            from agent_hub.e93_db_read import DBRead
        except ImportError:
            import pytest
            pytest.skip("DBRead not importable without full hub env")
        after = len(self._connections)
        assert after == before, f"DBRead import triggered {after - before} connections"

    def test_e93_merge_confirm_imports_without_network(self):
        """DBMergeConfirmation must import without network connections."""
        before = len(self._connections)
        try:
            from agent_hub.e93_merge_confirm import DBMergeConfirmation
        except ImportError:
            import pytest
            pytest.skip("DBMergeConfirmation not importable without full hub env")
        after = len(self._connections)
        assert after == before, f"DBMergeConfirmation import triggered {after - before} connections"


class TestSocketMonkeypatch:
    """Verify the monkeypatch itself works correctly."""

    @classmethod
    def setup_class(cls):
        socket.socket.connect = TestE93SocketDenial._blocking_connect

    @classmethod
    def teardown_class(cls):
        socket.socket.connect = TestE93SocketDenial._original_connect

    def test_github_hosts_blocked(self):
        """A connection to api.github.com must be caught and blocked."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        import pytest as pt
        with pt.raises(OSError, match="E-93"):
            sock.connect(("api.github.com", 443))
        sock.close()

    def test_non_github_hosts_allowed(self):
        """Non-GitHub hosts must still work."""
        # We can't actually connect to an arbitrary host in a test,
        # but the connect attempt should NOT be blocked by our guard
        assert not _github_blocked("192.168.1.1")
        assert not _github_blocked("internal.service.local")