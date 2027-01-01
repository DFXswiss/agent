"""The driving side of `docs/platform/measurements/device-lane/measure.py`: a phase with less load or with refused
requests says so, a whole one does not, and `main` takes the hub through the phases it is asked for."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, ClassVar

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


class Refusing(Hub):
    """Refuses the pulls and the measured requests, and takes a push with one of its two items refused."""

    def get(self, *_args: Any, **_options: Any) -> Any:
        return SimpleNamespace(status_code=429, json=lambda: {"events": []})

    def post(self, *_args: Any, **_options: Any) -> Any:
        return SimpleNamespace(status_code=200, json=lambda: {"results": [{"status": "ok"}, {"status": "error"}]})

    def request(self, **_options: Any) -> Any:
        return SimpleNamespace(status_code=503, json=lambda: {"kept": False, "reason": "stale"})


def test_a_phase_counts_what_the_hub_refused(lane: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each refusal counts under its own name and is told; an item that was taken is not counted."""
    monkeypatch.setattr(httpx, "Client", Refusing)
    monkeypatch.setattr(lane, "CALL_S", 0.0)
    scene = lane.Scene()
    bodies: list[dict[str, Any]] = [{"items": []} for _ in range(100)]
    scene.devices = [(None, [], bodies)]
    scene.calls = [(None, {"method": "GET", "url": "/v1/device/core-pulls/o/n/1?session=s"})]
    answers = lane.drive(scene, 2, load=True)
    pushes = 100 - len(bodies)
    assert pushes > 0
    assert answers.pop("pull 429") > 0
    assert answers == {
        "push 200": pushes,
        "item error": pushes,
        "GET /v1/device/core-pulls/o/ 503": 2,
        "core-pulls not kept: stale": 2,
    }
    text = lane.told(answers)
    assert f"'item error': {pushes}" in text
    assert "'GET /v1/device/core-pulls/o/ 503': 2" in text
    assert "push 200" not in text


def test_a_pull_goes_on_after_the_events_it_got(lane: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cursor of the event's scope moves to the event, the other one stays; a kept pull request is no refusal."""
    asked: list[list[str]] = []

    class Answering(Hub):
        def get(self, _path: str, *, params: dict[str, list[str]], auth: Any) -> Any:
            assert auth is None
            asked.append(list(params["cursor"]))
            events = [{"scope_id": "s2", "scope_seq": 8}, {"scope_id": "s2", "scope_seq": 9}]
            return SimpleNamespace(status_code=200, json=lambda: {"events": events})

        def request(self, **_options: Any) -> Any:
            return SimpleNamespace(status_code=200, json=lambda: {"kept": True})

    monkeypatch.setattr(httpx, "Client", Answering)
    monkeypatch.setattr(lane, "PULL_S", 0.1)
    scene = lane.Scene()
    cursors = ["s1:5", "s2:7"]
    scene.devices = [(None, cursors, [{"items": []} for _ in range(100)])]
    scene.calls = [(None, {"method": "GET", "url": "/v1/device/core-pulls/o/n/1?session=s"})]
    answers = lane.drive(scene, 1, load=True)
    assert asked[:2] == [["s1:5", "s2:7"], ["s1:5", "s2:9"]]
    assert cursors == ["s1:5", "s2:9"]
    assert answers["GET /v1/device/core-pulls/o/ 200"] == 1
    assert not [name for name in answers if "not kept" in name]


def test_an_error_of_the_load_ends_the_phase(lane: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(Hub):
        def get(self, *_args: Any, **_options: Any) -> Any:
            raise httpx.ConnectError("gone")

    monkeypatch.setattr(httpx, "Client", Broken)
    scene = lane.Scene()
    scene.devices = [(None, [], [{"items": []} for _ in range(100)])]
    with pytest.raises(httpx.ConnectError, match="gone"):
        lane.drive(scene, 0, load=True)


class Served:
    """The hub's process in the place of `subprocess.Popen`: it answers the orders of `main` as `Control.run` does."""

    FOUND: ClassVar[dict[str, Any]] = {
        "seconds": 2.0,
        "cpu_s": 1.0,
        "switch_interval_ms": 0.2,
        "requests": [["GET /v1/device/pull", 120.0, 10.0, 20.0, 30.0, 4]],
    }

    def __init__(self, command: list[str], *, stdin: int, stdout: Any, stderr: Any) -> None:
        assert stdin == subprocess.PIPE
        assert stderr is stdout
        self.command, self.stdin, self.ended = command, self, False
        self.environ = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        self.orders: list[dict[str, Any]] = []
        stdout.write(b"hub.slow one\nhub.load\nhub.slow two\n")

    def write(self, line: bytes) -> None:
        if line == b"end\n":
            Path(self.orders[-1]["result"]).write_text(json.dumps(self.FOUND), encoding="utf-8")
            return
        self.orders.append(json.loads(line))
        Path(self.orders[-1]["result"]).with_suffix(".ready").touch()

    def flush(self) -> None:
        pass

    def terminate(self) -> None:
        self.ended = True

    def wait(self, timeout: float) -> int:
        assert timeout > 0
        return 0


@pytest.fixture
def run(lane: ModuleType, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """`main` without a database and a hub: what it built, started, sent and waited for."""
    seen = SimpleNamespace(pushes=[], hubs=[], driven=[], answers=Counter({"push 503": 1, lane.SHORT: 2}))
    scene = lane.Scene()
    scene.org = "org"

    def build(database: str, pushes: int) -> Any:
        assert database == "database"
        seen.pushes.append(pushes)
        return scene

    def started(*args: Any, **options: Any) -> Served:
        hub = Served(*args, **options)
        seen.hubs.append(hub)
        return hub

    def wait_for(holds: Any, hub: Served, *_rest: Any) -> None:
        assert hub is seen.hubs[-1]
        assert holds()

    def drive(given: Any, rounds: int, *, load: bool) -> Counter[str]:
        assert given is scene
        seen.driven.append((rounds, load))
        return Counter(seen.answers)

    conftest = ModuleType("tests.platform.hub.conftest")
    conftest.hub_environ = lambda database, **named: {"database": database, **named}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tests.platform.hub.conftest", conftest)
    monkeypatch.setattr(lane.base, "fresh_database", lambda: contextlib.nullcontext("database"))
    monkeypatch.setattr(lane.base, "healthy", lambda: True)
    monkeypatch.setattr(lane.base, "wait_for", wait_for)
    monkeypatch.setattr(lane, "build", build)
    monkeypatch.setattr(lane, "drive", drive)
    monkeypatch.setattr(subprocess, "Popen", started)
    return seen


def test_main_drives_each_phase_and_tells_its_answers(
    lane: ModuleType,
    run: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "figures.json"
    options = ["--title", "t", "--rounds", "20", "--phases", "quiet", "bursts", "busy", "--out", str(out)]
    monkeypatch.setattr(sys, "argv", ["measure.py", *options])
    assert lane.main() == 0
    (hub,) = run.hubs
    assert hub.command[:3] == [sys.executable, str(SCRIPT), "--serve"]
    assert hub.environ["AGENT_HUB_CORE_REPOS_ORG"] == "org"
    assert hub.environ["AGENT_HUB_SLOW_REQUEST_MS"] == "100"
    assert [(order["busy"], order["bursts"]) for order in hub.orders] == [(0, False), (0, True), (lane.BUSY, False)]
    assert run.driven == [(20, False), (20, True), (20, True)]
    assert run.pushes == [72]  # four phases of 20 rounds of nine calls, one each 0.1 s, at one push a second
    assert hub.ended
    assert json.loads(out.read_text(encoding="utf-8")) == dict.fromkeys(("quiet", "bursts", "busy"), Served.FOUND)
    printed = capsys.readouterr().out
    assert printed.count("| `GET /v1/device/pull` | 1 | 1 | 120.0 | 10.0 | 20.0 | 30.0 | 60.0 | 4 |") == 3
    assert printed.count("Answers other than 200: {'push 503': 1}\n\nLess load at the end: 2 of 13 devices") == 3
    assert "### t, bursts: 2 s, hub CPU 50 % of a core" in printed
    assert printed.endswith("The hub's lines of requests over 100 ms: 2\n")


def test_main_drives_every_phase_and_writes_no_file_unasked(
    lane: ModuleType, run: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["measure.py"])
    assert lane.main() == 0
    assert [Path(order["result"]).stem for order in run.hubs[0].orders] == list(lane.PHASES)
    assert run.driven == [(100, False), (100, True), (100, True), (100, True)]
    assert list(tmp_path.iterdir()) == []


def test_main_ends_the_hub_when_a_phase_fails(
    lane: ModuleType, run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_options: Any) -> Counter[str]:
        raise httpx.ConnectError("gone")

    monkeypatch.setattr(lane, "drive", broken)
    monkeypatch.setattr(sys, "argv", ["measure.py"])
    with pytest.raises(httpx.ConnectError, match="gone"):
        lane.main()
    assert run.hubs[0].ended
    assert len(run.hubs[0].orders) == 1


def test_main_serves_the_hub_with_the_settings_of_the_file(
    lane: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = tmp_path / "environ.json"
    environ.write_text('{"AGENT_HUB_PORT": "1"}', encoding="utf-8")
    served: list[Any] = []

    def serve(given: Any) -> int:
        served.append(given)
        return 3

    monkeypatch.setattr(lane, "serve", serve)
    monkeypatch.setattr(sys, "argv", ["measure.py", "--serve", str(environ)])
    assert lane.main() == 3
    assert served == [{"AGENT_HUB_PORT": "1"}]


def test_a_short_load_is_no_answer_of_the_hub(lane: ModuleType) -> None:
    whole = Counter({"pull 200": 5, "push 200": 3})
    assert lane.told(whole) == "\nAnswers other than 200: none"
    short = lane.told(whole + Counter({lane.SHORT: 2}))
    assert short == "\nAnswers other than 200: none\n\nLess load at the end: 2 of 13 devices had no push left"
    refused = lane.told(whole + Counter({"push 503": 1, lane.SHORT: 1}))
    assert "Answers other than 200: {'push 503': 1}\n" in refused
    assert refused.endswith("Less load at the end: 1 of 13 devices had no push left")
