"""ADR-2970: how the target of a placed run gets its model access - the VM's key, the report with it, the wait for the
sealed grant - and the sentence each missing piece ends the run with (`agent_runner.runplace.modelaccess`)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

import pytest

from agent_runner.runplace import modelaccess
from agent_runner.workvm import jobs

PLACEMENT = "0193002d-0000-7000-8000-000000000011"
GRANT = "0193002d-0000-7000-8000-000000000012"
KEY = "A" * 43
PRINTED = KEY.encode()
"""The key as the helper prints it."""
WAITING = {"state": "accepted", "go": False, "relay": {"state": "waiting"}}
UNSERVED = {"state": "accepted", "go": False, "relay": {"state": "unserved"}}
GRANTED = {"state": "accepted", "go": False, "relay": {"state": "granted", "grant_id": GRANT, "sealed": "c" * 64}}
VERSION = f"{jobs.RELAY_HELPER}\n".encode()


def obtain(
    answers: list[Mapping[str, Any]], *, version: bytes = VERSION, key: bytes | Exception = PRINTED
) -> tuple[modelaccess.Access | str, list[str], float]:
    now, keys = [0.0], []

    async def shell(argv: Any, **_more: Any) -> jobs.ShellResult:
        if argv[-1] == "version":
            return jobs.ShellResult(0, version, False)
        assert argv == jobs.relay_key_argv()
        if isinstance(key, Exception):
            raise key
        return jobs.ShellResult(0, key, False)

    async def report(run_key: str) -> Mapping[str, Any]:
        keys.append(run_key)
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    found = asyncio.run(modelaccess.obtain(PLACEMENT, shell, report, clock=lambda: now[0], sleep=sleep))
    return found, keys, now[0]


def test_the_grant_comes_with_the_answer_to_the_vms_key() -> None:
    found, keys, waited = obtain([UNSERVED, WAITING, {"state": "unknown", "go": False}, GRANTED])
    assert isinstance(found, modelaccess.Access)
    assert found.spec() == {"placement_id": PLACEMENT, "grant_id": GRANT, "sealed": "c" * 64}
    assert (keys, waited) == ([KEY] * 4, 3 * modelaccess.POLL_SECONDS)
    assert "cccc" not in repr(found)


@pytest.mark.parametrize(
    ("answer", "sentence"),
    [
        (UNSERVED, modelaccess.UNSERVED),
        (WAITING, modelaccess.WAITING),
        ({"state": "unknown", "go": False}, modelaccess.WAITING),
    ],
)
def test_a_grant_that_does_not_come_ends_the_wait_with_its_reason(answer: Mapping[str, Any], sentence: str) -> None:
    found, _keys, waited = obtain([answer])
    assert (found, waited) == (sentence, modelaccess.WAIT_SECONDS)


def waiting(report: Any, monkeypatch: pytest.MonkeyPatch, seconds: float) -> modelaccess.Access | str:
    """`obtain` on the real clock with a wait of `seconds`."""
    monkeypatch.setattr(modelaccess, "WAIT_SECONDS", seconds)

    async def shell(argv: Any, **_more: Any) -> jobs.ShellResult:
        return jobs.ShellResult(0, VERSION if argv[-1] == "version" else PRINTED, False)

    return asyncio.run(modelaccess.obtain(PLACEMENT, shell, report, clock=time.monotonic, sleep=asyncio.sleep))


def test_a_report_that_is_still_retried_at_the_end_of_the_wait_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    cut: list[bool] = []

    async def report(_key: str) -> Mapping[str, Any]:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cut.append(True)
            raise
        return GRANTED

    begun = time.monotonic()
    assert waiting(report, monkeypatch, 0.1) == modelaccess.WAITING
    assert (cut, time.monotonic() - begun < 10) == ([True], True)


def test_a_grant_that_comes_after_the_wait_is_not_used() -> None:
    now = [0.0]

    async def shell(argv: Any, **_more: Any) -> jobs.ShellResult:
        return jobs.ShellResult(0, VERSION if argv[-1] == "version" else PRINTED, False)

    async def report(_key: str) -> Mapping[str, Any]:
        now[0] += modelaccess.WAIT_SECONDS
        return GRANTED

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    found = asyncio.run(modelaccess.obtain(PLACEMENT, shell, report, clock=lambda: now[0], sleep=sleep))
    assert (found, now[0]) == (modelaccess.WAITING, modelaccess.WAIT_SECONDS)


def test_the_last_wait_ends_with_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(modelaccess, "WAIT_SECONDS", 2.5 * modelaccess.POLL_SECONDS)
    found, keys, waited = obtain([WAITING])
    assert (found, len(keys), waited) == (modelaccess.WAITING, 3, 2.5 * modelaccess.POLL_SECONDS)


def test_an_attempt_bound_to_another_key_is_given_back() -> None:
    with pytest.raises(modelaccess.KeyTaken):
        obtain([{"state": modelaccess.KEY_TAKEN, "go": False}])


def test_an_attempt_that_ended_waits_no_longer() -> None:
    assert obtain([{"state": "cancelled", "go": False}])[::2] == (modelaccess.ENDED, 0.0)


@pytest.mark.parametrize(
    ("version", "key", "sentence"),
    [
        (b"9\n", KEY.encode(), modelaccess.OLD_HELPER),
        (b"x", KEY.encode(), modelaccess.OLD_HELPER),
        (VERSION, b"no key", modelaccess.NO_KEY),
        (VERSION, jobs.WorkVmError("workvm_unreachable"), modelaccess.NO_KEY),
    ],
)
def test_a_vm_without_a_key_asks_the_hub_for_nothing(version: bytes, key: Any, sentence: str) -> None:
    assert obtain([GRANTED], version=version, key=key)[:2] == (sentence, [])
