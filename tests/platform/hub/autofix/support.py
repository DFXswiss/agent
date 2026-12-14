"""Test support of the auto-fix suites (ADR-1088): the test hub with only the switch `auto_fix_conflicts` off.

The suites of the conflict watch (ADR-608), of pull-request links and of their involvement test the watch as it works
while auto-fix is off - ADR-1088 section 1: "while it is off ... the watch works exactly as ADR-608 says". They run with
`without_auto_fix`, which turns off only that switch (every other one stays as the test hub has it); the auto-fix
suites run the test hub with the switch on and with every switch off (`switched_off`). Where the switch is on is
`src/agent_hub/features.json`.
"""

from __future__ import annotations

import pytest

from agent_hub.features import AUTO_FIX_CONFLICTS, FEATURES, LOCAL, Switches

WITHOUT_AUTO_FIX = Switches(LOCAL, frozenset(FEATURES) - {AUTO_FIX_CONFLICTS})
"""The test hub with every switch on but auto-fix."""
without_auto_fix = pytest.mark.parametrize("switches", [WITHOUT_AUTO_FIX], ids=["without-auto-fix"])
"""Marks a test (or, as `pytestmark`, a module) that runs against a hub without auto-fix (module docstring)."""
