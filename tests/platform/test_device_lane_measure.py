"""The pushes of `docs/platform/measurements/device-lane/measure.py`: a phase with less load says so, a whole one does
not."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "docs" / "platform" / "measurements" / "device-lane" / "measure.py"


@pytest.fixture
def lane(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The script as a module; what it adds to the import path and the modules it brings along do not stay."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    beside = ("measure", "outbox_push_bursts")
    for name in beside:
        sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location("device_lane_measure", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in beside:
        sys.modules.pop(name, None)
    return module


def test_a_push_that_is_due_and_missing_is_told(lane: ModuleType) -> None:
    sent: list[Any] = []
    bodies = [{"n": 1}, {"n": 2}]
    assert lane.paced(bodies, sent.append, threading.Event(), time.perf_counter(), 0.0) is False
    assert sent == [{"n": 1}, {"n": 2}]
    assert bodies == []


def test_a_phase_that_ends_after_its_last_push_is_whole(lane: ModuleType) -> None:
    """The last push is sent and the phase ends before the next one is due: nothing was missing."""
    sent: list[Any] = []
    done = threading.Event()

    def send(body: Any) -> None:
        sent.append(body)
        if len(sent) == 2:
            done.set()

    bodies = [{"n": 1}, {"n": 2}]
    assert lane.paced(bodies, send, done, time.perf_counter(), 0.0) is True
    assert sent == [{"n": 1}, {"n": 2}]
    assert bodies == []


def test_the_next_phase_goes_on_with_the_rest(lane: ModuleType) -> None:
    sent: list[Any] = []
    done = threading.Event()

    def send(body: Any) -> None:
        sent.append(body)
        done.set()

    bodies = [{"n": 1}, {"n": 2}]
    assert lane.paced(bodies, send, done, time.perf_counter(), 0.0) is True
    assert sent == [{"n": 1}]
    assert bodies == [{"n": 2}]
