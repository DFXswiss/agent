"""The lanes of the web end-to-end suite migrate one after another (`scripts/hub_test_server.py`): seven full
migrations at once overflowed the shared lock table of the CI server (`out of shared memory`, run 49758860974)."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
from pathlib import Path
from types import ModuleType

import pytest

from tests.platform.hub.conftest import admin_params

REPO_ROOT = Path(__file__).resolve().parents[3]


def server() -> ModuleType:
    """`scripts/hub_test_server.py` (scripts/ is no package)."""
    name = "hub_test_server"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_a_lane_waits_while_another_lane_migrates() -> None:
    module = server()
    params = admin_params()
    entered = threading.Event()

    def second_lane() -> None:
        with module.one_migration_at_a_time(params):
            entered.set()

    with module.one_migration_at_a_time(params):
        waiter = threading.Thread(target=second_lane)
        waiter.start()
        assert not entered.wait(0.5)
    assert entered.wait(30)
    waiter.join(timeout=30)


def test_a_lane_that_fails_while_it_migrates_lets_the_next_one_go() -> None:
    module = server()
    params = admin_params()
    with pytest.raises(RuntimeError), module.one_migration_at_a_time(params):
        raise RuntimeError("migrate failed")
    started = time.monotonic()
    with module.one_migration_at_a_time(params):
        pass
    assert time.monotonic() - started < 5
