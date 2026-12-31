"""The phase `pulls` of `docs/platform/measurements/device-load/measure.py`: one pull after the other, the devices in
turn, each from the heads its last answer named, and the figures per request."""

from __future__ import annotations

import contextlib
import importlib.util
import json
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


def test_an_owner_keeps_its_longest_single_statement(load: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub keeps the number and the sum of a request's statements; the measurement adds the single maximum."""
    from agent_hub.http import timing

    monkeypatch.setattr(timing.Owner, "add", timing.Owner.add)  # the script's change does not stay
    load.longest_statements(timing)
    owner, other = timing.Owner("POST", "/v1/device/outbox"), timing.Owner("GET", "/v1/device/pull")
    for seconds in (0.002, 0.030, 0.004):
        owner.add(seconds)
    assert (owner.statements, round(owner.statement_seconds, 6)) == (3, 0.036)  # the hub's own figures stay
    assert owner.__dict__[load.LONGEST] == 0.030
    assert load.LONGEST not in other.__dict__  # an owner without a statement has none


def test_the_table_tells_the_longest_single_statement(load: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    """Of whichever request had it, per call and over all; figures taken before the value existed show a dash."""
    requests = [
        ["POST /v1/device/outbox", 40.0, 1.0, 2.0, 30.0, 5, 12.5],
        ["POST /v1/device/outbox", 20.0, 0.0, 0.0, 15.0, 3, 14.3],
        ["GET /v1/device/pull", 5.0, 0.0, 0.0, 3.0, 2, 2.0],
    ]
    found = {"seconds": 2.0, "cpu_s": 0.01, "switches": 50, "threads": {"MainThread": 0.01}, "requests": requests}
    load.report("hub", "1", found)
    told = capsys.readouterr().out
    rows = {line.split(" | ")[0]: line for line in told.splitlines() if line.startswith("| `")}
    assert rows["| `all`"].endswith("| 1.0 | 2.0 | 30.0 | 5 | 14.3 |")
    assert rows["| `POST /v1/device/outbox`"].endswith("| 1.0 | 2.0 | 30.0 | 5 | 14.3 |")
    assert rows["| `GET /v1/device/pull`"].endswith("| 0.0 | 0.0 | 3.0 | 2 | 2.0 |")
    assert "Longest statement |\n" in told
    load.report("hub", "1", {**found, "requests": [request[:6] for request in requests]})
    rows = [line for line in capsys.readouterr().out.splitlines() if line.startswith("| `")]
    assert len(rows) == 3
    assert all(line.endswith("| - |") for line in rows)


def test_the_script_runs_the_phase_of_the_pulls_by_its_name(
    load: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--phases pulls` through `main`: the phase has no factor, drives the pulls instead of the mix and reports itself.
    The database, the scene and the hub's process are stand-ins."""
    requests = [["GET /v1/device/pull", 5.0, 0.0, 0.0, 0.0, 6]] * 4
    found = {"seconds": 0.5, "cpu_s": 0.01, "switches": 8, "threads": {}, "requests": requests}
    orders: list[dict[str, Any]] = []

    class Process:
        """The hub: it answers an order with the figures and ends its phase at once."""

        pid = 1

        def __init__(self, command: list[str], **_options: Any) -> None:
            assert command[1:3] == [str(SCRIPT), "--serve"]
            self.stdin = self

        def write(self, line: bytes) -> None:
            if line == b"end\n":
                Path(orders[-1]["result"]).write_text(json.dumps(found), encoding="utf-8")
                return
            orders.append(json.loads(line))
            Path(orders[-1]["result"]).with_suffix(".ready").touch()

        def flush(self) -> None:
            pass

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float) -> int:
            return 0

    def wait_for(ready: Any, _hub: Any, message: str, _log: Path) -> None:
        assert ready(), message

    built: list[int] = []

    def build(_database: Any, pushes: int) -> Any:
        built.append(pushes)
        return SimpleNamespace(org="org")

    monkeypatch.setattr(load.base, "fresh_database", lambda: contextlib.nullcontext(object()))
    monkeypatch.setattr(load.base, "healthy", lambda: True)
    monkeypatch.setattr(load.base, "wait_for", wait_for)
    monkeypatch.setattr(load.lane, "build", build)
    monkeypatch.setattr(load, "present", lambda _database: None)
    monkeypatch.setattr(load, "Mix", lambda _scene, index: index)
    monkeypatch.setattr(load, "pulls", lambda devices, seconds: {f"{len(devices)} devices for {seconds} s": 4})
    monkeypatch.setattr(load, "drive", lambda *_given: pytest.fail("the phase drove the mix"))
    monkeypatch.setattr(load.subprocess, "Popen", Process)
    monkeypatch.setattr("tests.platform.hub.conftest.hub_environ", lambda _database, **named: named)
    out = tmp_path / "figures.json"
    monkeypatch.setattr(sys, "argv", ["measure.py", "--phases", "pulls", "--seconds", "0.5", "--out", str(out)])
    assert load.main() == 0
    assert built == [7]  # no push in the phase, and what the scene keeps besides
    [order] = orders
    assert (order["switch_ms"], order["other"]) == (0.0, 0.0)
    assert json.loads(out.read_text(encoding="utf-8")) == {"1. pulls": found}
    told = capsys.readouterr().out
    assert "Per request: 2.500 ms CPU, 2.00 waits\n" in told
    assert "8 devices for 0.5 s" in told
