"""E-93 guard: re-exports from agent_platform.e93_guard for backward compatibility.

The canonical guard module is `agent_platform.e93_guard`, which both hub and runner import.
This module re-exports the same names so existing hub imports continue to work.
"""

from agent_platform.e93_guard import (  # noqa: F401
    _ALLOWED_CALLERS,
    E93Violation,
    activate_guard,
    check_caller,
    check_github_access,
    deactivate_guard,
    guard_active,
    is_allowed_caller,
    wrap_github_call,
)
