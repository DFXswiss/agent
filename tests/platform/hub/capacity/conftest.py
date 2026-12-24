"""Fixtures of this suite: those of the tasks suites (`tests/platform/hub/tasks/conftest.py`).

The suites of this directory judge work starts of more than one core (the disk, the moves, the order of tickets): their
hub runs with every feature on but `work_vm_one_core_all`, which refuses such a start of the kind `work` at once
(ADR-2054); `test_work_start_cap.py` tests that switch on and off.
"""

from __future__ import annotations

import pytest

from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from tests.platform import feature_switches
from tests.platform.hub.images.occupancy_switch import central_images
from tests.platform.hub.tasks.conftest import desk, fleet, fresh_state, published, task_signals, world

__all__ = ["central_images", "desk", "fleet", "fresh_state", "published", "switches", "task_signals", "world"]


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM (module docstring); `switched_off` still names others."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)
