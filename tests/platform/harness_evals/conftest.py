"""Fixtures of the eval set's runner: `scripts/harness_evals` is imported from the checkout, a small case is written per
test, and `Open` stands in for the isolation, which needs root (`test_isolation_linux.py` tests the real one)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if getattr(sys.modules.get("harness_evals"), "__file__", None) is None:
    # pytest names the modules of this directory after its root, so it made an empty package of the same name
    sys.modules.pop("harness_evals", None)

from harness_evals.cases import Case  # noqa: E402

from tests.platform.harness_evals import support  # noqa: E402


@pytest.fixture
def make_case(tmp_path: Path) -> Callable[..., Case]:
    """Writes the small case with changed facts and loads it."""

    def make(name: str = "greeting", **changes: Any) -> Case:
        return support.write_case(tmp_path / "cases", name, **changes)

    return make


@pytest.fixture
def bench(tmp_path: Path) -> support.Bench:
    return support.Bench(tmp_path)
