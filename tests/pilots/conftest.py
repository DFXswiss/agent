"""Load the modules of the Browser Use pilot (pilots/browser_use) under names of their own."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

PILOT = Path(__file__).resolve().parents[2] / "pilots" / "browser_use"


def load_pilot(name: str) -> ModuleType:
    """`pilots/browser_use/<name>.py` as module `dfx_bu_<name>` (once per run)."""
    key = f"dfx_bu_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, PILOT / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def build() -> ModuleType:
    return load_pilot("build")


@pytest.fixture
def bench() -> ModuleType:
    return load_pilot("bench")
