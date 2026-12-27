"""The phase `pulls` of `docs/platform/measurements/device-load/measure.py`: one pull after the other, the devices in
turn, each from the heads its last answer named, and the figures per request."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "docs" / "platform" / "measurements" / "device-load" / "measure.py"


@pytest.fixture
def load(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The script as a module; what it adds to the import path and the modules it brings along do not stay."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    beside = ("measure", "outbox_push_bursts")
    earlier = {name: sys.modules.pop(name) for name in beside if name in sys.modules}
    spec = importlib.util.spec_from_file_location("device_load_measure", SCRIPT)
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


class Hub:
    """Answers pulls in the place of `httpx.Client`: the answer number `refused` is a 429, every other names a head one
    further than the one before. It stops the clock of the phase after `last` answers."""

    def __init__(self, load: ModuleType, monkeypatch: pytest.MonkeyPatch, last: int, refused: int = 0) -> None:
        self.asked: list[tuple[Any, list[str]]] = []
        self.last, self.refused = last, refused
        monkeypatch.setattr(httpx, "Client", lambda **_options: self)
        monkeypatch.setattr(load, "time", SimpleNamespace(perf_counter=lambda: float(len(self.asked) >= self.last)))

    def __enter__(self) -> Hub:
        return self

    def __exit__(self, *_raised: object) -> None:
        pass

    def request(self, method: str, url: str, params: dict[str, Any], auth: Any) -> httpx.Response:
        self.asked.append((auth, list(params["cursor"])))
        number = len(self.asked)
        status = 429 if number == self.refused else 200
        return httpx.Response(status, json={"heads": {"wg": number}}, request=httpx.Request(method, f"http://hub{url}"))


def mixes(load: ModuleType, count: int) -> list[Any]:
    session = {"item_kind": "runtime", "body": {"session_id": "s"}}
    devices = [(f"device {index}", ["wg:0"], [{"items": [session]}]) for index in range(count)]
    return [load.Mix(SimpleNamespace(devices=devices), index) for index in range(count)]


def test_the_devices_pull_in_turn_from_the_heads_of_their_last_answer(
    load: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(load, monkeypatch, last=5)
    assert load.pulls(mixes(load, 2), 0.5) == {"pull 200": 5}
    assert hub.asked == [
        ("device 0", ["wg:0"]),
        ("device 1", ["wg:0"]),
        ("device 0", ["wg:1"]),
        ("device 1", ["wg:2"]),
        ("device 0", ["wg:3"]),
    ]


def test_a_refused_pull_ends_the_phase(load: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """A figure per request that counts refusals would compare nothing."""
    hub = Hub(load, monkeypatch, last=5, refused=2)
    with pytest.raises(httpx.HTTPStatusError, match="429"):
        load.pulls(mixes(load, 2), 0.5)
    assert len(hub.asked) == 2


def test_only_the_phase_of_the_pulls_tells_its_figures_per_request(
    load: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    requests = [["GET /v1/device/pull", 5.0, 0.0, 0.0, 0.0, 6]] * 4
    found = {"seconds": 2.0, "cpu_s": 0.01, "switches": 50, "threads": {"MainThread": 0.01}, "requests": requests}
    load.report("hub", load.PULLS, found)
    assert "Per request: 2.500 ms CPU, 12.50 waits\n" in capsys.readouterr().out
    load.report("hub", "1", found)
    assert "Per request" not in capsys.readouterr().out
    load.report("hub", load.PULLS, {**found, "requests": []})  # a phase without an answer has no figure per request
    assert "Per request" not in capsys.readouterr().out
