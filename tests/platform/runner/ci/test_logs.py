"""U-RUN-ci-logs (`agent_runner.ci.logs`, `ci.logreads`, `ci.logpage`; ADR-889, amendment of 2026-12-29): the device
that ran a check keeps its whole output masked and sealed with the task's key, and answers the pages the hub asks for.

Red on the old state: the output went with the check's VM."""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import taskkeys
from agent_runner.ci import logpage, logreads, logs
from agent_runner.contexts import offload
from agent_runner.sync.http import HubTransportError
from agent_runner.workvm import jobs
from agent_runner.workvm.jobs import ShellResult, WorkVmError

WG = "01a2a049-0000-7000-8000-0000000000a1"
TASK = "01a2a049-0000-7000-8000-0000000000b1"
READ = "01a2a049-0000-7000-8000-0000000000c1"
JOB = "j-61dda3d0bf5e"
SECRET = "ghp_" + "a" * 36


class Vm:
    """The job helper of a VM: `wait` answers the ended job's `output` from an offset."""

    def __init__(self, output: bytes) -> None:
        self.output = output
        self.asked: list[tuple[int, int]] = []

    async def shell(self, argv: list[str], *, stdin: Any, timeout: float, limit: int) -> ShellResult:
        await asyncio.sleep(0)
        assert argv[:5] == jobs.wait_argv(JOB, 0, 0, 0)[:5]
        offset, size = int(argv[5]), int(argv[6])
        self.asked.append((offset, size))
        body = self.output[offset : offset + size]
        header = {
            "state": "exited",
            "exit_code": 1,
            "output_bytes": len(self.output),
            "output_start": offset,
            "body_bytes": len(body),
            "duration_ms": 5,
        }
        return ShellResult(0, json.dumps(header).encode() + b"\n" + body, False)


@pytest.fixture(autouse=True)
def in_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    async def call(work: Any, *args: Any) -> Any:
        await asyncio.sleep(0)
        return work(*args)

    monkeypatch.setattr(offload, "call", call)


def keep(root: Path, output: bytes, *, job: str = JOB, task: str = TASK) -> Vm:
    vm = Vm(output)
    asyncio.run(logs.keep(root, vm.shell, wg_id=WG, task_id=task, job_id=job))
    return vm


def whole(root: Path, job: str = JOB) -> str:
    """The log read page by page."""
    text, offset = "", 0
    while True:
        found = logs.page(root, WG, job, offset)
        assert found is not None
        assert (found.offset, len(found.text.encode()) <= logs.PAGE_BYTES) == (offset, True)
        text += found.text
        if found.next_offset is None:
            assert found.size == len(text.encode())
            return text
        offset = found.next_offset


def test_the_whole_output_is_kept_masked_and_sealed_and_read_by_page(tmp_path: Path) -> None:
    root = tmp_path / logs.DIRECTORY
    lines = [f"PASS src/ä-{n}.spec.ts" for n in range(9000)]
    output = "\n".join([*lines, f"token={SECRET}", "ERROR: coverage 99.8 % < 100 %"]).encode()
    keep(root, output)
    text = whole(root)
    assert text.startswith("PASS src/ä-0.spec.ts\n")
    assert text.endswith("ERROR: coverage 99.8 % < 100 %")
    assert SECRET not in text
    (path,) = (root / WG).iterdir()
    assert path.name == f"{JOB}.{TASK}"
    raw = path.read_bytes()
    assert b"coverage" not in raw
    assert (path.stat().st_mode & 0o777, (root / WG).stat().st_mode & 0o777) == (0o600, 0o700)


def test_a_page_begins_at_a_character_and_ends_with_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logs, "PAGE_BYTES", 5)
    root = tmp_path / logs.DIRECTORY
    keep(root, "aä€😀b".encode())
    assert whole(root) == "aä€😀b"
    inside = logs.page(root, WG, JOB, 2)  # the second byte of the ä
    assert inside is not None
    assert (inside.offset, inside.text[:1]) == (3, "€")
    beyond = logs.page(root, WG, JOB, 500)
    assert beyond is not None
    assert (beyond.offset, beyond.next_offset, beyond.text) == (11, None, "")


def test_a_longer_output_keeps_its_end_and_says_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logs, "LOG_MAX", 100)
    monkeypatch.setattr(logs, "PIECE", 30)
    root = tmp_path / logs.DIRECTORY
    vm = keep(root, b"x" * 150 + b"y" * 100)
    assert vm.asked == [(0, 0), (150, 30), (180, 30), (210, 30), (240, 10)]
    found = logs.page(root, WG, JOB, 0)
    assert found is not None
    assert (found.missing, found.size, found.text, found.task_id) == (150, 100, "y" * 100, TASK)


def test_a_log_not_kept_here_of_a_wiped_task_or_broken_is_none(tmp_path: Path) -> None:
    root = tmp_path / logs.DIRECTORY
    assert logs.page(root, WG, JOB, 0) is None
    keep(root, b"one\n")
    assert logs.page(root, WG, "j-000000000000", 0) is None
    assert logs.page(root, "../" + WG, JOB, 0) is None
    (path,) = (root / WG).iterdir()
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    assert logs.page(root, WG, JOB, 0) is None
    path.write_bytes(raw)
    assert logs.page(root, WG, JOB, 0) is not None
    assert taskkeys.current().destroy(TASK)
    assert logs.page(root, WG, JOB, 0) is None


def test_a_name_that_is_no_check_s_is_never_a_path(tmp_path: Path) -> None:
    for wg, task, job in (("..", TASK, JOB), (WG, "../x", JOB), (WG, TASK, "j-../..")):
        with pytest.raises(ValueError, match=r"^$|."):
            logs._place(tmp_path, wg, task, job)


def test_the_sweep_drops_the_old_and_then_the_oldest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, now = tmp_path / logs.DIRECTORY, 1_800_000_000.0
    assert logs.sweep(root, now) == 0
    (root / WG).mkdir(parents=True)
    for number, age in enumerate((logs.KEEP_S + 1, 300, 200, 100)):
        path = root / WG / f"j-{number:012x}.{TASK}"
        path.write_bytes(b"x" * 10)
        os.utime(path, (now - age, now - age))
    monkeypatch.setattr(logs, "TOTAL_MAX", 20)
    assert logs.sweep(root, now) == 2
    assert sorted(path.name[:14] for path in (root / WG).iterdir()) == ["j-000000000002", "j-000000000003"]


def test_a_vm_that_does_not_answer_keeps_nothing(tmp_path: Path) -> None:
    async def silent(*_args: Any, **_options: Any) -> ShellResult:
        await asyncio.sleep(0)
        return ShellResult(255, b"", False)

    root = tmp_path / logs.DIRECTORY
    with pytest.raises(WorkVmError):
        asyncio.run(logs.keep(root, silent, wg_id=WG, task_id=TASK, job_id=JOB))
    assert logs.page(root, WG, JOB, 0) is None


class Hub:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[Any] = []
        self.fail = fail

    async def request(self, method: str, target: str, body: Any) -> dict[str, Any]:
        await asyncio.sleep(0)
        assert (method, target) == ("POST", logreads.TARGET)
        self.sent.append(body)
        if self.fail:
            raise HubTransportError("hub_unreachable")
        return {"state": "ready"}


def step(monkeypatch: pytest.MonkeyPatch, home: Path, hub: Hub, desired: Any) -> str:
    """Run the reconcile step with a sealer that shows the draft it was given; what it logged."""

    class Pool:
        pass

    class Session:
        async def __aenter__(self) -> str:
            return "conn"

        async def __aexit__(self, *_error: object) -> None:
            return None

    async def seal(conn: str, draft: Any) -> dict[str, object]:
        await asyncio.sleep(0)
        assert conn == "conn"
        return {"draft": draft}

    sync = SimpleNamespace(client=hub, pusher=SimpleNamespace(sealer=SimpleNamespace(seal=seal)))
    context = SimpleNamespace(config=SimpleNamespace(home=home), pool=Pool(), log=io.StringIO())
    monkeypatch.setattr(logreads, "runtime", lambda _context: sync)
    monkeypatch.setattr(logreads, "db_session", lambda _pool: Session())
    monkeypatch.setattr(logreads, "event_draft", lambda **fields: fields)
    asyncio.run(logreads.device_step(SimpleNamespace(desired=desired, context=context)))
    return str(context.log.getvalue())


def test_the_step_answers_every_page_the_hub_asks_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keep(tmp_path / logs.DIRECTORY, b"one\ntwo\n")
    org = "01a2a049-0000-7000-8000-0000000000d1"
    read = {"id": READ, "org_id": org, "wg_id": WG, "job_id": JOB, "offset": 4}
    hub = Hub()
    assert step(monkeypatch, tmp_path, hub, {logreads.FIELD: [read, {**read, "job_id": "j-000000000000"}]}) == ""
    page, none = hub.sent
    assert none == {"id": READ, "sealed": None}
    draft = page["sealed"]["draft"]
    assert (draft["kind"], draft["ref"], draft["task"], draft["wg"], draft["org"]) == ("ci.log", READ, TASK, WG, org)
    assert draft["body"] == {
        "job_id": JOB,
        "offset": 4,
        "next_offset": None,
        "size": 8,
        "missing": 0,
        "text": "two\n",
    }
    assert logpage._fits(draft["body"], JOB, 4)


@pytest.mark.parametrize("desired", [None, {}, {logreads.FIELD: []}, {logreads.FIELD: "x"}])
def test_a_state_without_reads_asks_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, desired: Any) -> None:
    hub = Hub()
    assert step(monkeypatch, tmp_path, hub, desired) == ""
    assert hub.sent == []


def test_a_hub_out_of_reach_is_logged_and_asked_again_by_the_next_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = {"id": READ, "org_id": WG, "wg_id": WG, "job_id": JOB, "offset": 0}
    logged = step(monkeypatch, tmp_path, Hub(fail=True), {logreads.FIELD: [read]})
    assert logged == f"runner.ci log_read_failed read={READ} error=HubTransportError\n"


def test_a_body_that_is_no_page_of_the_asked_one_does_not_fit() -> None:
    good = {"job_id": JOB, "offset": 4, "next_offset": None, "size": 8, "missing": 0, "text": "two\n"}
    assert logpage._fits(good, JOB, 4)
    assert logpage._fits({**good, "offset": 6}, JOB, 4)  # the next character
    assert logpage._fits({**good, "offset": 8, "text": ""}, JOB, 99)  # beyond the end
    for wrong in (
        None,
        {**good, "more": 1},
        {**good, "job_id": "j-000000000000"},
        {**good, "offset": 0},
        {**good, "offset": 8},
        {**good, "size": True},
        {**good, "missing": -1},
        {**good, "next_offset": 4},
        {**good, "next_offset": 8},
        {**good, "text": None},
        {**good, "text": "x" * (logpage.TEXT_MAX + 1)},
    ):
        assert not logpage._fits(wrong, JOB, 4), wrong
