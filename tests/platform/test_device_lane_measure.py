"""The pushes of `docs/platform/measurements/device-lane/measure.py`: a phase with less load says so, a whole one does
not."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "docs" / "platform" / "measurements" / "device-lane" / "measure.py"


@pytest.fixture
def lane(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The script as a module; what it adds to the import path and the modules it brings along do not stay."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    beside = ("measure", "outbox_push_bursts")
    earlier = {name: sys.modules.pop(name) for name in beside if name in sys.modules}
    spec = importlib.util.spec_from_file_location("device_lane_measure", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    finally:
        for name in beside:
            sys.modules.pop(name, None)
        sys.modules.update(earlier)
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


class Hub:
    """Answers every request with 200, in the place of `httpx.Client`."""

    def __init__(self, **_options: Any) -> None:
        pass

    def __enter__(self) -> Hub:
        return self

    def __exit__(self, *_raised: object) -> None:
        pass

    def get(self, *_args: Any, **_options: Any) -> Any:
        return SimpleNamespace(status_code=200, json=lambda: {"events": []})

    def post(self, *_args: Any, **_options: Any) -> Any:
        return SimpleNamespace(status_code=200, json=lambda: {"results": [{"status": "ok"}]})


def test_a_phase_counts_the_devices_without_a_push_left(lane: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two devices push beside the load: one has no push for its first turn, the other has more than the phase takes."""
    monkeypatch.setattr(httpx, "Client", Hub)
    scene = lane.Scene()
    enough: list[dict[str, Any]] = [{"items": []} for _ in range(100)]
    scene.devices = [(None, [], []), (None, [], enough)]
    answers = lane.drive(scene, 0, load=True)
    assert answers[lane.SHORT] == 1
    assert 0 < answers["push 200"] == 100 - len(enough)
    scene.devices = [(None, [], enough)]
    assert lane.SHORT not in lane.drive(scene, 0, load=True)


def test_a_short_load_is_no_answer_of_the_hub(lane: ModuleType) -> None:
    whole = Counter({"pull 200": 5, "push 200": 3})
    assert lane.told(whole) == "\nAnswers other than 200: none"
    short = lane.told(whole + Counter({lane.SHORT: 2}))
    assert short == "\nAnswers other than 200: none\n\nLess load at the end: 2 of 13 devices had no push left"
    refused = lane.told(whole + Counter({"push 503": 1, lane.SHORT: 1}))
    assert "Answers other than 200: {'push 503': 1}\n" in refused
    assert refused.endswith("Less load at the end: 1 of 13 devices had no push left")
