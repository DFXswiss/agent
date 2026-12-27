"""U-HUB-usage (ADR-2880): the measurement `docs/platform/measurements/usage-days/measure.py` ends with an error when it
is not complete, so no figure of a run that lost a reader, a helper, an answer or a sample looks like a whole one."""

from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_hub.http import limits, timing

SCRIPT = Path(__file__).resolve().parents[4] / "docs" / "platform" / "measurements" / "usage-days" / "measure.py"
PATH = "/v1/me/subscriptions/usage/hours?since=x"


@pytest.fixture
def measure(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("usage_days_measure", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec.loader.exec_module(module)
    return module


def _bench(measure: ModuleType) -> Any:
    """The bench without a hub: what `serve` and `samples` need of it."""
    bench = object.__new__(measure.Bench)
    bench.live, bench.signer = SimpleNamespace(port=1), {}
    bench.clock = lambda: datetime(2026, 12, 27, tzinfo=UTC)
    bench.paths = {"caller": "/v1/me/subscriptions/usage/hours"}
    return bench


def _figures(measure: ModuleType, count: int, failures: int) -> Any:
    method, route = measure.ROUTES["caller"].split(" ")
    routes = [SimpleNamespace(method=method, route=route, count=count)]
    return SimpleNamespace(snapshot=lambda: SimpleNamespace(routes=routes, failures=failures))


def test_a_reader_that_fails_ends_the_client() -> None:
    private = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    given = {"key": "k", "private": private.decode(), "host": "h", "time": "t", "pauses": [0.01]}
    with socket.socket() as closed:  # bound and not listening: every connection is refused
        closed.bind(("127.0.0.1", 0))
        command = [sys.executable, "-I", str(SCRIPT), "client", str(closed.getsockname()[1])]
        text = json.dumps({**given, "readers": [[PATH], [PATH]]})
        done = subprocess.run(command, input=text, capture_output=True, text=True, check=False, timeout=60)
    assert (done.returncode, done.stdout) == (1, "")
    assert "failed, 2 in all" in done.stderr
    assert "ConnectionRefusedError" in done.stderr


def test_a_helper_that_fails_ends_the_measurement(measure: ModuleType) -> None:
    def broken(word: str) -> None:
        raise ValueError(word)

    helper = measure.Helper(broken, "the cause")
    helper.start()
    with pytest.raises(RuntimeError, match="beside the readers failed") as error:
        helper.join()
    assert str(error.value.__cause__) == "the cause"
    done: list[int] = []
    whole = measure.Helper(done.append, 1)
    whole.start()
    whole.join()
    assert done == [1]


@pytest.mark.parametrize(
    ("answers", "word"),
    [
        ([], "0 answers of 1 planned"),
        ([["/other", 200, "", True, 1.0, 1]], "1 answers of 1 planned; missing"),
        ([[PATH, 200, "", True, 1.0, 1]] * 2, "2 answers of 1 planned"),
        ([[PATH, 500, "", True, 1.0, 1]], "status 500"),
    ],
    ids=["missing", "other", "too many", "refused"],
)
def test_an_answer_that_is_not_as_planned_ends_the_measurement(
    measure: ModuleType, monkeypatch: pytest.MonkeyPatch, answers: list[Any], word: str
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", limits.PER_MINUTE["session"])
    monkeypatch.setattr(timing, "TIMINGS", timing.TIMINGS)
    done = SimpleNamespace(stdout=json.dumps(answers))
    monkeypatch.setattr(measure, "subprocess", SimpleNamespace(run=lambda *_, **__: done, PIPE=None))
    with pytest.raises(SystemExit, match=word):
        _bench(measure).serve({"caller": [[PATH]]})


def test_a_sample_that_is_missing_or_failed_ends_the_measurement(
    measure: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter(range(0, 100, 3))
    monkeypatch.setattr(measure, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None))
    bench, asked = _bench(measure), Counter({"caller": 2})
    assert bench.samples(_figures(measure, 2, 0), asked).failures == 0
    for count, failures in ((1, 0), (3, 0), (2, 1)):
        with pytest.raises(SystemExit, match=rf"sampled .*{count}.*, {failures} samples failed"):
            bench.samples(_figures(measure, count, failures), asked)
