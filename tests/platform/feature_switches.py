"""The feature switches of every test hub (CONTRIBUTING.md, "Switching a feature on or off is a one-line change").

A hub of the test process never reads the shipped `src/agent_hub/features.json` (a hub process of its own does only in
the two tests of the entry point, `PROCESS_TESTS` of `tests/platform/test_feature_switch_pins.py`): switching a
feature on or off in an environment is a change of that file's one line and nothing else, so no test may depend on
the line's value. The root conftest of the
platform suites (`tests/platform/conftest.py`) writes `test_file_data()` into a file of the session and makes every
hub configuration that would read the shipped file read that one instead (`reading`). Its switches are those of the
suites, not of a release: every known feature on in `dev` and `local`, off in `stg` and `prd`. A test that needs a
feature off chooses its own switches (`SWITCHED_OFF` of `tests/platform/hub/conftest.py`, `all_off` here); a test of
the mechanism writes its own file. The one test that reads the shipped file checks its form only
(`tests/platform/hub/core/test_features.py`), and `tests/platform/test_feature_switch_pins.py` fails on any other
test that reads it."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_hub import features

TEST_ENVIRONMENTS = {"dev": True, "stg": False, "prd": False, "local": True}
"""The switches of every feature in the test file: on in `dev` and for a hub outside the three, off in `stg` and
`prd` (the environments of a test hub by its public URL, `agent_hub.features.environment_of`)."""


def test_file_data() -> dict[str, Any]:
    """The test feature file: every feature of `agent_hub.features.FEATURES` with `TEST_ENVIRONMENTS`."""
    return {
        "schema": features.SCHEMA,
        "features": {name: {"environments": dict(TEST_ENVIRONMENTS)} for name in features.FEATURES},
    }


def write(directory: Path) -> Path:
    """`test_file_data()` as `features.json` in `directory`."""
    path = directory / "features.json"
    path.write_text(json.dumps(test_file_data(), indent=2), encoding="utf-8")
    return path


def reading(test_file: Path) -> Callable[..., features.Switches]:
    """`agent_hub.features.switches` with `test_file` in place of the shipped file; any other file stays itself."""
    shipped_reader = features.switches

    def switches(hub_url: str, path: Path = features.PATH) -> features.Switches:
        return shipped_reader(hub_url, test_file if path == features.PATH else path)

    return switches


def without(*names: str) -> features.Switches:
    """The switches of a test hub outside the three environments (`local`: every known feature on, as the test file
    has them) with `names` off: for the suites of a mechanism that one of them changes, which test that switch in a
    module of its own (for example `work_vm_one_core_all` and the starts above one core, ADR-2054)."""
    unknown = sorted(set(names) - set(features.FEATURES))
    assert not unknown, f"no such feature: {unknown}"
    return features.Switches("local", frozenset(features.FEATURES) - frozenset(names))


def all_off(_hub_url: str, _path: Path = features.PATH) -> features.Switches:
    """In place of `agent_hub.features.switches`: a hub with every feature off, whatever any file says."""
    return features.Switches("stg")
