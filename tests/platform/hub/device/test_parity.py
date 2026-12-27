"""U-HUB-device (rule E-78): the comparison of what the platform's runner devices announce (`agent_hub.device.parity`).
Every single difference is named; `hub/monitoring/test_fleet.py` proves where it is shown."""

from __future__ import annotations

import pytest

from agent_hub.device import parity
from agent_runner.sync import ws as runner_ws

ANNOUNCED = (*runner_ws.FEATURES, *runner_ws.CENTRAL_FEATURES)
"""What every runner of this release announces, whatever lies on its device."""


def test_devices_that_announce_the_same_do_not_differ() -> None:
    assert parity.differences({}) == {}
    assert parity.differences({"a": ANNOUNCED}) == {}
    assert parity.differences({"a": ANNOUNCED, "b": tuple(reversed(ANNOUNCED)), "c": (*ANNOUNCED, "vnc")}) == {}


@pytest.mark.parametrize("feature", [*ANNOUNCED, runner_ws.CI_CHECKS, runner_ws.OPERATOR_GITHUB])
@pytest.mark.parametrize("others", [1, 2, 11])
def test_every_single_difference_is_named(feature: str, others: int) -> None:
    """One device with or without one feature beside `others` equal ones: it never stays unnamed."""
    base = set(ANNOUNCED) - {feature}
    equal = {f"d{index}": base for index in range(others)}
    assert parity.differences({**equal, "one": base | {feature}}) == {"one": {"extra": [feature], "missing": []}}
    full = {device: base | {feature} for device in equal}
    found = parity.differences({**full, "one": base})
    if others == 1:  # one of two devices is no majority: the feature is extra where it is announced
        assert found == {"d0": {"extra": [feature], "missing": []}}
    else:
        assert found == {"one": {"extra": [], "missing": [feature]}}


def test_a_device_names_what_it_has_more_and_what_it_lacks_sorted() -> None:
    found = parity.differences({"a": ("x", "y", "z"), "b": ("x", "y", "z"), "c": ("z", "q", "p")})
    assert found == {"c": {"extra": ["p", "q"], "missing": ["x", "y"]}}


@pytest.mark.parametrize(
    ("kind", "state", "announced", "expected"),
    [
        ("platform", "active", ("vnc",), True),
        ("org", "active", ("vnc",), False),
        ("platform", "pending_certification", ("vnc",), False),
        ("platform", "active", (), False),
    ],
)
def test_only_active_platform_devices_that_connected_are_compared(
    kind: str, state: str, announced: tuple[str, ...], expected: bool
) -> None:
    assert parity.compared(kind, state, announced) is expected
