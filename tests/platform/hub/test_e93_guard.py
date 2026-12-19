"""Tests for the E-93 guard module: runtime enforcement that only central sync reads GitHub.

These tests verify that:
1. The guard can be activated and deactivated.
2. Allowed callers pass the check.
3. Disallowed callers raise E93Violation.
4. The wrap_github_call function correctly wraps and checks.
"""

from __future__ import annotations

import pytest

from agent_hub.e93_guard import (
    E93Violation,
    activate_guard,
    check_caller,
    deactivate_guard,
    guard_active,
    is_allowed_caller,
    wrap_github_call,
)


@pytest.fixture(autouse=True)
def _deactivate_guard_after():
    """Always deactivate the guard after each test."""
    yield
    deactivate_guard()


class TestGuardActivation:
    def test_guard_starts_inactive(self):
        assert not guard_active()

    def test_activate_guard(self):
        activate_guard()
        assert guard_active()

    def test_deactivate_guard(self):
        activate_guard()
        deactivate_guard()
        assert not guard_active()

    def test_check_passes_when_inactive(self):
        """When the guard is inactive, any caller is allowed."""
        check_caller("some.random.module")  # should not raise

    def test_check_passes_for_allowed_caller(self):
        """Allowed callers pass when the guard is active."""
        activate_guard()
        check_caller("agent_hub.pulls.reader")  # should not raise
        check_caller("agent_hub.pulls.github_app")  # should not raise
        check_caller("agent_hub.prflow.live")  # should not raise
        check_caller("agent_hub.merging.github_writer")  # should not raise

    def test_check_raises_for_disallowed_caller(self):
        """Disallowed callers raise E93Violation when the guard is active."""
        activate_guard()
        with pytest.raises(E93Violation) as exc:
            check_caller("some.module.that.reads.github")
        assert "some.module.that.reads.github" in str(exc.value)
        assert "E-93 violation" in str(exc.value)


class TestAllowedCallers:
    def test_central_sync_is_allowed(self):
        assert is_allowed_caller("agent_hub.pulls.github_app")
        assert is_allowed_caller("agent_hub.pulls.reader")
        assert is_allowed_caller("agent_hub.pulls.graphql")
        assert is_allowed_caller("agent_hub.pulls.store")

    def test_central_writers_are_allowed(self):
        assert is_allowed_caller("agent_hub.prflow.live")
        assert is_allowed_caller("agent_hub.merging.github_writer")

    def test_consumer_modules_are_allowed(self):
        """Consumer modules that read from Agent DB (not GitHub) are allowed."""
        assert is_allowed_caller("agent_hub.evaluation")
        assert is_allowed_caller("agent_hub.automerge.conditions")
        assert is_allowed_caller("agent_hub.coordinator.basemerge")

    def test_random_module_is_not_allowed(self):
        assert not is_allowed_caller("random.module")


class TestWrapGitHubCall:
    def test_wrap_allows_when_inactive(self):
        called = []

        def fake_github_call():
            called.append(True)
            return "result"

        wrapped = wrap_github_call("test.module", fake_github_call)
        result = wrapped()
        assert result == "result"
        assert called == [True]

    def test_wrap_allows_when_allowed_caller(self):
        called = []
        activate_guard()

        def fake_github_call():
            called.append(True)
            return "ok"

        wrapped = wrap_github_call("agent_hub.pulls.reader", fake_github_call)
        result = wrapped()
        assert result == "ok"
        assert called == [True]

    def test_wrap_raises_when_disallowed_caller_and_active(self):
        activate_guard()

        def fake_github_call():
            return "should not be called"

        wrapped = wrap_github_call("some.random.module", fake_github_call)
        with pytest.raises(E93Violation):
            wrapped()


class TestE93Violation:
    def test_exception_message(self):
        exc = E93Violation("bad.module", "GitHub API")
        assert "bad.module" in str(exc)
        assert "GitHub API" in str(exc)
        assert exc.caller == "bad.module"
        assert exc.target == "GitHub API"