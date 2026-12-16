"""The runner device's job of a central image build (ADR-538 section 4c point 3; `agent_runner.ci.central_build`):
the reports, the `ci.job` rows billed to the rule's task, the build in its own task and the upload, with the archive
channel and the CI area's build driven through their seams."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.central import buildseams
from agent_runner.ci import central_build
from agent_runner.credentials import cache
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubTransportError

BUILD_ID = "01a27e33-0000-7000-8000-0000000000b1"
TASK_ID = "01a27e33-0000-7000-8000-0000000000e2"
ORDER = {"build_id": BUILD_ID, "task_id": TASK_ID, "cpus": 4, "placement": 2, "state": "building"}


class Hub:
    def __init__(self, failing: int = 0) -> None:
        self.posted: list[Mapping[str, Any]] = []
        self.failing = failing

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if self.failing:
            self.failing -= 1
            raise HubTransportError("down")
        self.posted.append(body)
        return {"state": "building"}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(cache, "_sync", lambda context: SimpleNamespace(client=found))
    return found


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []

    async def audit(context: Any, item: Mapping[str, Any]) -> None:
        rows.append(item)

    monkeypatch.setattr(central_build, "audit", audit)
    return rows


def test_the_seams_of_the_device_wait_for_the_archive_channel(tmp_path: Path) -> None:
    for call in (
        buildseams.fetch_head(None, ORDER, tmp_path / "h"),
        buildseams.upload_image(None, ORDER, tmp_path / "i"),
        buildseams.run_build(None, ORDER, tmp_path / "h"),
    ):
        with pytest.raises(buildseams.Missing):
            asyncio.run(call)


def test_the_job_item_names_the_task_never_the_repository() -> None:
    item = central_build.job_item(ORDER, stage="accepted", built=None, duration_ms=None)
    assert item["task_id"] == TASK_ID
    assert item["target_id"].startswith("ci:")
    assert item["target_id"].endswith(":00000002")
    assert item["detail"]["basis"] == "repository_task"
    assert (item["result"], item["detail"]["result"], item["detail"]["cpus"]) == ("ok", None, 4)
    failed = central_build.Built("failed", reason="timeout", workvm_id="wvm-0123abcd")
    ended = central_build.job_item(ORDER, stage="ended", built=failed, duration_ms=7)
    assert (ended["result"], ended["detail"]["reason"], ended["detail"]["workvm_id"]) == (
        "failed",
        "timeout",
        "wvm-0123abcd",
    )


@pytest.mark.parametrize(
    ("built", "body"),
    [
        (
            central_build.Built("built", size=9, sha256="c" * 64),
            {"build_id": BUILD_ID, "outcome": "built", "size": 9, "sha256": "c" * 64},
        ),
        (central_build.Built("failed", reason="exit"), {"build_id": BUILD_ID, "outcome": "failed", "reason": "exit"}),
    ],
)
def test_a_build_is_carried_out_and_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hub: Hub,
    audited: list[Mapping[str, Any]],
    *,
    built: central_build.Built,
    body: Mapping[str, Any],
) -> None:
    async def fetch(context: Any, order: Mapping[str, Any], target: Path) -> None:
        target.write_bytes(b"head")

    async def build(context: Any, order: Mapping[str, Any], head: Path) -> central_build.Built:
        assert head.read_bytes() == b"head"
        return built

    monkeypatch.setattr(buildseams, "fetch_head", fetch)
    monkeypatch.setattr(buildseams, "run_build", build)
    ticks = iter([1.0, 3.5])
    asyncio.run(central_build.carry(None, ORDER, tmp_path, clock=lambda: next(ticks)))
    assert hub.posted == [{"build_id": BUILD_ID, "outcome": "started"}, body]
    assert [row["detail"]["stage"] for row in audited] == ["accepted", "ended"]
    assert audited[-1]["detail"]["duration_ms"] == 2500
    assert not (tmp_path / f"{BUILD_ID}.head").exists()


def test_a_report_the_hub_did_not_take(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache, "_sync", lambda context: SimpleNamespace(client=Hub(failing=1)))
    assert asyncio.run(central_build.report(None, {"build_id": BUILD_ID, "outcome": "started"})) is False


def test_the_pass_starts_each_build_and_upload_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    carried: list[str] = []
    uploads: list[Path] = []

    async def carry(context: Any, order: Mapping[str, Any], spool: Path) -> None:
        carried.append(str(order["build_id"]))

    async def upload(context: Any, order: Mapping[str, Any], path: Path) -> None:
        uploads.append(path)

    monkeypatch.setattr(central_build, "carry", carry)
    monkeypatch.setattr(buildseams, "upload_image", upload)
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))

    async def passes(desired: Any, times: int) -> None:
        for _ in range(times):
            await central_build.device_step(cast(Run, SimpleNamespace(context=context, desired=desired)))
        await asyncio.sleep(0)

    asyncio.run(passes(None, 1))
    asyncio.run(passes({"central_builds": [ORDER]}, 2))
    asyncio.run(passes({"central_builds": [{**ORDER, "state": "upload"}]}, 2))
    asyncio.run(passes({}, 1))
    assert carried == [BUILD_ID]
    assert uploads == [tmp_path / central_build.SPOOL / f"{BUILD_ID}.image"]
    assert central_build.state_of(context) is central_build.state_of(context)


def test_the_audit_row_goes_through_the_outbox(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[tuple[str, Mapping[str, Any]]] = []
    notified: list[bool] = []

    class Conn:
        def transaction(self) -> Any:
            return self

        async def __aenter__(self) -> Conn:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    class Sync:
        pusher = SimpleNamespace(notify=lambda: notified.append(True))

        async def enqueue(self, conn: Any, kind: str, body: Mapping[str, Any]) -> None:
            queued.append((kind, body))

    monkeypatch.setattr(central_build, "runtime", lambda context: None)
    asyncio.run(central_build.audit(None, {"action": "ci.job"}))
    assert queued == []
    monkeypatch.setattr(central_build, "runtime", lambda context: Sync())
    monkeypatch.setattr(central_build, "store_session", lambda pool: Conn())
    asyncio.run(central_build.audit(SimpleNamespace(pool=None), {"action": "ci.job"}))
    assert queued == [("audit", {"action": "ci.job"})]
    assert notified == [True]
