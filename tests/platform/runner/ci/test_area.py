"""The CI area of the runner (`agent_runner.ci.area`): pull requests of the device, checks in fresh CI VMs through the
work VM machinery and the device's admission, the head archive unpacked into `/workspace`, the encrypted log, audit
rows (spec 16 section 18.1). Real PostgreSQL, fake Lima and job helper (`tests/platform/runner/workvm/kit.py`)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import stat
import tarfile
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from psycopg.types.json import Jsonb

from agent_hub.capacity import ci_retry
from agent_runner import vm_size
from agent_runner.admission import CI
from agent_runner.central import buildseams
from agent_runner.ci import area as area_module
from agent_runner.ci import central_build
from agent_runner.ci.area import (
    NOT_READY,
    TIME,
    UNPACK_SCRIPT,
    Area,
    Owner,
    bearer,
    cpus_in,
    memory_mib,
    owner_of,
    schedule_of,
    spec_of,
)
from agent_runner.ci.build import IMAGE_PATH, external_command
from agent_runner.ci.build import command as build_command
from agent_runner.ci.controller import target_of
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.tail import TAIL_BYTES
from agent_runner.crypto.encoding import b64u_encode, body_json, format_time
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import uuid7
from agent_runner.operations import creations
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import OperationFailed
from agent_runner.orgs.keys import store_scope_key
from agent_runner.sessions import records as session_records
from agent_runner.sessions.records import LocalSession
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records
from agent_runner.workvm.billing_vms import work_vms
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import CallFailed, WorkVms
from agent_runner.workvm.testrun import ANSWER_MARGIN
from tests.platform.contracts.harness import Contracts

from ..workvm.kit import START, World, review_body
from .kit import (
    FIXED_SESSION,
    FIXED_TASK,
    ORG,
    OTHER_OWNER,
    OTHER_SESSION,
    OTHER_TASK,
    PR_OWNER,
    PR_SESSION,
    PR_TASK,
    REPO,
    SHA,
    SIZES,
    WG,
)

OWNER = {"org_id": ORG, "wg_id": WG, "task_id": PR_TASK, "session_id": PR_SESSION}
FIXED_OWNER = {"org_id": ORG, "wg_id": WG, "task_id": FIXED_TASK, "session_id": FIXED_SESSION}
STORAGE_KEY = bytes(range(32))
WG_KEY = bytes(range(32, 64))
ARCHIVE = "0123456789abcdef01234567.tar.gz"
PASSING = "pytest -q"
TAIL = b"collected 3 items\n...\n============ 3 passed in 0.12s ============\n"


def check(name: str = "unit", command: str = PASSING, **changes: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {"name": name, "command": command, "cwd": ".", "cpus": 4, "timeout_seconds": 600}
    spec.update(changes)
    return spec


def request(name: str = "unit", key: str | None = None, **changes: Any) -> dict[str, Any]:
    return {
        "owner": OWNER,
        "key": key or f"{REPO}#7@{SHA}/{name}",
        "archive": ARCHIVE,
        "check": check(name, **changes),
    }


def head_archive() -> bytes:
    """A GitHub tarball: one top directory `<owner>-<repo>-<sha>/` with the files."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (("example-repo-aaaaaaa/README.md", b"hello"), ("example-repo-aaaaaaa/app.py", b"x = 1\n")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    path = tmp_path / "spool"
    path.mkdir()
    (path / ARCHIVE).write_bytes(head_archive())
    return path


Body = Callable[[Area, list[Mapping[str, Any]]], Awaitable[Any]]


def _run(world: World, body: Body, **settings: Any) -> Any:
    audits: list[Mapping[str, Any]] = []

    async def enqueue(item: Mapping[str, Any]) -> None:
        audits.append(item)

    async def main(workvms: WorkVms) -> Any:
        area = Area(workvms, enqueue, world.logs.append, **{"poll_s": 0.0, **settings})
        try:
            return await body(area, audits)
        finally:
            await area.close()

    return world.run(main)


async def _ended(area: Area, check_id: str) -> dict[str, Any]:
    found = area.checks[check_id]
    assert found.task is not None
    await asyncio.gather(found.task, return_exceptions=True)  # a check cancelled before it began
    await asyncio.sleep(0)  # its done callback ran
    return dict(await area.handle("result", {"check_id": check_id}))


async def _pull_operation(
    area: Area,
    repo: str,
    number: Any,
    *,
    state: str = "succeeded",
    n: int = 1,
    owner: Owner = PR_OWNER,
    existing: bool = False,
    minute: int = 0,
    pull_id: int | None = 1,
    undecided: str | None = None,
) -> None:
    """A `github.create_pull_request` row as the pipeline stores it; `existing`: the executor found the pull request
    already open (`github/pulls.py`) and opened nothing; `minute`: when the row was created and last updated;
    `pull_id`: GitHub's ID of the pull request in the result, None for a result without one; `undecided`: found after a
    lost answer while the `POST` of that row may have opened it (`operations.creations`)."""
    result: dict[str, Any] = {"number": number, "url": "https://github.test/pr", "draft": True}
    if pull_id is not None:
        result["id"] = pull_id
    if existing or undecided:
        result["existing"] = True
    if undecided:
        result["undecided_by"] = [undecided]
    async with area.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation"
            " (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at, updated_at)"
            " VALUES (%s, %s, %s, %s, %s, 'github.create_pull_request', %s, %s, %s, %s, %s)",
            (
                f"0193000c-0000-7000-8000-{n:012d}",
                owner.session_id,
                owner.task_id,
                owner.wg_id,
                owner.org_id,
                state,
                Jsonb({"repo": repo, "head": "feature", "base": "develop", "title": "t"}),
                Jsonb(result),
                START + timedelta(minutes=minute),
                START + timedelta(minutes=minute),
            ),
        )


def test_a_pull_request_counts_only_when_a_session_of_the_device_created_it(world: World) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        await _pull_operation(area, "Example-Org/Example-Repo", 7)
        await _pull_operation(area, REPO, 8, state="failed", n=2)
        await _pull_operation(area, REPO, "9", n=3)
        assert (await area.handle("pull", {"repo": REPO, "number": 7}))["owner"] == OWNER
        for number in (8, 9, 10):
            assert (await area.handle("pull", {"repo": REPO, "number": number}))["owner"] is None
        for bad in (
            {"repo": "no-slash", "number": 7},
            {"repo": REPO, "number": True},
            {"repo": 5, "number": 7},
            {"repo": REPO, "number": 0},
            {"repo": "o/bad name", "number": 1},
        ):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("pull", bad)
        with pytest.raises(LinkRefused, match="unknown_op"):
            await area.handle("format_disk", {})

    _run(world, body)


def test_the_controller_names_the_app_whose_statuses_count(world: World) -> None:
    """Op `app`: the slug the controller read at GitHub becomes `<slug>[bot]`, the account the merge gate counts; a
    value that is not a slug is refused and changes nothing."""

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        assert (area.app_login,) == (None,)  # no narrowing: the call below changes it
        assert await area.handle("app", {"slug": "example-agent-ci"}) == {}
        assert area.app_login == "example-agent-ci[bot]"
        for bad in ({}, {"slug": 5}, {"slug": "Agent CI"}, {"slug": "example-agent-ci[bot]"}):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("app", bad)
        assert area.app_login == "example-agent-ci[bot]"

    _run(world, body)


HUB_SCHEDULE = {"api": 1, "attempts": 3, "backoff_s": [60, 300], "reasons": ["vm_lost", "workvm_unavailable"]}


def test_the_area_hands_the_hubs_retry_schedule_on_unchanged(world: World) -> None:
    """Op `retry` (contracts/changes/CI-RETRY.md): the field `ci_retry` of the hub's latest device state, as it came,
    once its shape fits the contract; None without it (an older hub, no session environment); `not_ready` while the
    runner has no device state yet (after its start)."""
    env = SimpleNamespace(desired={"ci_retry": dict(HUB_SCHEDULE)})

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> list[Any]:
        found = [(await area.handle("retry", {}))["retry"]]
        env.desired = {"state": "active"}
        found.append((await area.handle("retry", {}))["retry"])
        env.desired = None  # a runner that started and has no device state yet: not known, never "none"
        with pytest.raises(LinkRefused, match=NOT_READY):
            await area.handle("retry", {})
        return found

    assert _run(world, body, env=env) == [
        {"attempts": 3, "backoff_s": [60, 300], "reasons": ["vm_lost", "workvm_unavailable"]},
        None,
    ]

    async def bare(area: Area, _audits: list[Mapping[str, Any]]) -> Any:
        return (await area.handle("retry", {}))["retry"]

    assert _run(world, bare) is None  # an area without the session environment


@pytest.mark.parametrize(
    "change",
    [
        {"api": 2},
        {"attempts": 0},
        {"attempts": 11},
        {"attempts": True},
        {"backoff_s": []},
        {"backoff_s": [3601]},
        {"backoff_s": [-1]},
        {"backoff_s": "60"},
        {"reasons": []},
        {"reasons": ["Vm Lost"]},
        {"reasons": ["_vm_lost"]},  # the contract's pattern: a reason starts with a letter
        {"reasons": ["vm_lost", "9_lost"]},
        {"reasons": [5]},
        {"reasons": "vm_lost"},
        {"uncounted": None},
        {"uncounted": []},
        {"uncounted": ["Runner Restarted"]},
    ],
)
def test_a_schedule_off_the_contract_is_not_handed_on(change: dict[str, Any]) -> None:
    assert schedule_of({**HUB_SCHEDULE, **change}) is None
    assert schedule_of([HUB_SCHEDULE]) is None
    assert schedule_of(HUB_SCHEDULE) == {
        "attempts": 3,
        "backoff_s": [60, 300],
        "reasons": ["vm_lost", "workvm_unavailable"],
    }
    assert schedule_of({**HUB_SCHEDULE, "uncounted": ["runner_restarted"]}) == {
        "attempts": 3,
        "backoff_s": [60, 300],
        "reasons": ["vm_lost", "workvm_unavailable"],
        "uncounted": ["runner_restarted"],
    }


@pytest.mark.parametrize(
    "heavy",
    [
        {"attempts": 2, "reasons": ["runner_restarted"]},
        None,
        {"attempts": 0, "reasons": ["runner_restarted"]},
        {"attempts": 2, "reasons": []},
        {"attempts": 2},
    ],
    ids=["well formed", "none", "no attempts", "no reason", "reasons missing"],
)
def test_the_heavy_schedule_of_an_older_hub_is_read_past(heavy: object) -> None:
    """ADR-4552: no heavy check runs in the CI, so what an older hub sends for one is neither handed on nor judged: the
    schedule of the light checks beside it counts as it came."""
    assert schedule_of({**HUB_SCHEDULE, "uncounted": ["runner_restarted"], "heavy": heavy}) == {
        "attempts": 3,
        "backoff_s": [60, 300],
        "reasons": ["vm_lost", "workvm_unavailable"],
        "uncounted": ["runner_restarted"],
    }


def test_a_request_that_found_the_pull_request_open_neither_counts_nor_takes_it_over(world: World) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        # pull request 7 was opened on GitHub; a session's request only found it open
        await _pull_operation(area, REPO, 7, owner=OTHER_OWNER, existing=True)
        # pull request 11 was opened by a session; a later request of another task found it open
        await _pull_operation(area, REPO, 11, n=3)
        await _pull_operation(area, REPO, 11, n=2, owner=OTHER_OWNER, existing=True, minute=1)
        # pull request 12 of a repository name used again: two results without `existing`; the newer one counts
        await _pull_operation(area, REPO, 12, n=4)
        await _pull_operation(area, REPO, 12, n=5, owner=OTHER_OWNER, minute=1)
        assert (await area.handle("pull", {"repo": REPO, "number": 7}))["owner"] is None
        assert (await area.handle("pull", {"repo": REPO, "number": 11}))["owner"] == OWNER
        assert (await area.handle("pull", {"repo": REPO, "number": 12}))["owner"] == OTHER_OWNER.body()

    _run(world, body)


def test_an_undecided_find_counts_once_the_other_session_is_excluded(world: World) -> None:
    """Session A found its own creation again after a lost answer while the `POST` of session B may have opened it. Once
    B's is known to have opened nothing, A is the creator CI asks for; while it is on its way or its answer is lost,
    nobody is, nor where B's opened it. Another repository's rows stay as they are."""

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        async def owner(repo: str) -> Any:
            return (await area.handle("pull", {"repo": repo, "number": 7}))["owner"]

        posts = {}
        for n, repo in enumerate((REPO, "example-org/lost", "example-org/theirs"), 1):
            posts[repo] = uuid7()
            await _pull_operation(area, repo, 7, n=n, undecided=posts[repo])
            async with area.db.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at)"
                    " VALUES (%s, %s, %s, %s, 'example-org:feature', 'develop', %s)",
                    (posts[repo], uuid7(), OTHER_OWNER.session_id, repo.lower(), START),
                )
        told: list[str] = []
        area.decided = lambda: told.append("told")
        assert await owner(REPO) is None
        assert told == []
        async with area.db.connection() as conn:
            await creations.end(conn, posts[REPO], "refused")
            await creations.end(conn, posts["example-org/lost"], "sent")
            await creations.end(conn, posts["example-org/theirs"], "opened", 1)
        assert await owner("Example-Org/Example-Repo") == OWNER
        assert await owner(REPO) == OWNER  # settled once, and stays
        assert await owner("example-org/lost") is None
        assert await owner("example-org/theirs") is None
        assert told == ["told"]  # once, by the question that decided it: the hub learns it at once

    _run(world, body)


def test_a_creation_that_names_another_pull_request_id_does_not_count(world: World) -> None:
    """Follow-up of #4598 (to-do 179 point 3): a repository made anew under its name numbers its pull requests from 1
    again, so the controller names GitHub's ID of the pull request (`pull_id`) and a creation whose result names
    another ID is not the creator of this one; a missing ID on either side separates nothing (`SAME_PULL`). The hub's
    link names repository and number only: the link the old creator's session registered does not count either."""
    asked: list[tuple[str, int, str | None]] = []
    elsewhere = {"org_id": ORG, "wg_id": WG, "task_id": PR_TASK, "session_id": "0193000c-0000-7000-8000-0000000000e5"}

    class Pulls:
        async def find(self, repo: str, number: int, org_id: str | None = None) -> Any:
            asked.append((repo, number, org_id))
            # the link of #7 is the one the old creator's session registered; #9 has one of another device's session
            return owner_of(OWNER) if number == 7 else owner_of(elsewhere) if number == 9 else None

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        await _pull_operation(area, REPO, 7, pull_id=101)  # the old #7 of the repository before it was made anew
        await _pull_operation(area, REPO, 8, n=2, pull_id=None)  # a result without an ID
        await _pull_operation(area, REPO, 9, n=5, pull_id=109)  # the old #9; the new one came from another device
        await _pull_operation(area, REPO, 12, n=3, pull_id=105)
        await _pull_operation(area, REPO, 12, n=4, owner=OTHER_OWNER, minute=1, pull_id=106)

        async def owner(number: int, pull_id: int | None) -> Any:
            body: dict[str, Any] = {"repo": REPO, "number": number}
            if pull_id is not None:
                body["pull_id"] = pull_id
            return (await area.handle("pull", body))["owner"]

        assert await owner(7, 202) is None
        assert await owner(7, 101) == OWNER
        assert await owner(7, None) == OWNER  # an older controller names no ID
        assert await owner(8, 303) == OWNER
        assert await owner(9, 209) == elsewhere
        # of two creations of #12 the one with the same ID counts, though the other is newer
        assert await owner(12, 105) == OWNER
        assert await owner(12, 106) == OTHER_OWNER.body()
        for bad in (True, 0, -1, "105", 1.5, 2**63):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("pull", {"repo": REPO, "number": 7, "pull_id": bad})

    _run(world, body, pulls=Pulls())
    # the new #7 and #9 are asked at the hub, like any pull request no creation of this device names
    assert asked == [(REPO, 7, None), (REPO, 9, None)]


def test_a_pull_request_another_devices_session_created_comes_from_the_hub(world: World) -> None:
    """Spec 16 section 18.6: the device's own record first, else the hub's link (`ci.links.HubPulls`)."""
    other = {"org_id": ORG, "wg_id": WG, "task_id": PR_TASK, "session_id": "0193000c-0000-7000-8000-0000000000e4"}
    asked: list[tuple[str, int, str | None]] = []

    class Pulls:
        async def find(self, repo: str, number: int, org_id: str | None = None) -> Any:
            asked.append((repo, number, org_id))
            if number == 9:
                raise LinkRefused("hub_unavailable")
            return owner_of(other) if number == 8 else None

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        await _pull_operation(area, REPO, 7)
        await _pull_operation(area, REPO, 12, n=2, existing=True)  # adopted: open already, no creation (D-12)
        assert (await area.handle("pull", {"repo": REPO, "number": 7}))["owner"] == OWNER
        assert (await area.handle("pull", {"repo": REPO, "number": 8, "org_id": ORG}))["owner"] == other
        assert (await area.handle("pull", {"repo": REPO, "number": 10}))["owner"] is None
        assert (await area.handle("pull", {"repo": REPO, "number": 12}))["owner"] is None
        with pytest.raises(LinkRefused, match="hub_unavailable"):
            await area.handle("pull", {"repo": REPO, "number": 9})
        for bad in ("not-a-uuid", 5):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("pull", {"repo": REPO, "number": 8, "org_id": bad})

    _run(world, body, pulls=Pulls())
    # the device's own record needs no hub; an adopted pull request is asked at the hub like any other
    assert asked == [(REPO, 8, ORG), (REPO, 10, None), (REPO, 12, None), (REPO, 9, None)]


async def _review_comment(
    area: Area, repo: str, *, run: str = "first", head: str = SHA, state: str = "succeeded", n: int = 1
) -> None:
    """A `github.comment` with `a38_review` of the platform whose result names `run` on `head` (ADR-655)."""
    async with area.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, %s, 'github.comment', %s, %s, %s)",
            (
                f"0193000d-0000-7000-8000-{n:012d}",
                PR_SESSION,
                PR_TASK,
                WG,
                ORG,
                state,
                Jsonb({"repo": repo, "number": 7, "body": review_body(head), "a38_review": True}),
                Jsonb({"comment_id": n, "url": "https://github.test/c", "a38": {"run": run, "head": head}}),
            ),
        )


def test_review_answers_whether_the_defect_free_review_1_comment_of_the_head_was_posted(world: World) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> list[bool]:
        found = [(await area.handle("review", {"repo": REPO, "sha": SHA}))["first"]]
        await _review_comment(area, REPO, run="second", n=1)
        await _review_comment(area, REPO, state="failed", n=2)
        await _review_comment(area, REPO, head="c" * 40, n=3)
        found.append((await area.handle("review", {"repo": REPO, "sha": SHA}))["first"])
        await _review_comment(area, "Example-Org/Example-Repo", n=4)  # the repository in any case
        found.append((await area.handle("review", {"repo": REPO, "sha": SHA}))["first"])
        for bad in (
            {"repo": REPO, "sha": "abc"},
            {"repo": REPO, "sha": SHA.upper()},
            {"repo": REPO},
            {"repo": "no-slash", "sha": SHA},
        ):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("review", bad)
        return found

    assert _run(world, body) == [False, False, True]


def test_a_check_runs_on_the_head_in_a_fresh_ci_vm_billed_to_the_pull_request(world: World, spool: Path) -> None:
    world.scripts[PASSING] = (TAIL, "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        assert await area.handle("capacity", {"cpus": 4}) == {"fits": True, "reason": None}
        for refused in ({}, {"cpus": 0}, {"cpus": 13}, {"cpus": None}, {"cpus": "4"}, {"size": "huge"}):
            with pytest.raises(LinkRefused, match="vm_size_invalid"):
                await area.handle("capacity", refused)
        check_id = (await area.handle("check", request(cwd="service")))["check_id"]
        assert (await area.handle("result", {"check_id": check_id}))["state"] in ("queued", "running")
        answer = await _ended(area, check_id)
        vm_id = answer["workvm_id"]
        vm = await records.get(area.db, vm_id)
        assert vm is None or vm.scope == "ci"
        assert await records.delete_reason(area.db, vm_id) == "ci_ended"
        return answer

    answer = _run(world, body, spool=spool)
    assert answer["state"] == "passed"
    assert answer["exit_code"] == 0
    assert answer["summary"] == {"passed": 3, "failed": 0, "skipped": None, "errors": None}
    # the complete output goes with the VM: the hub stores no full log (ADR-080, addendum of 2026-12-12)
    assert answer["log"] == {"bytes": len(TAIL), "kept": "nowhere"}
    assert answer["reason"] is None
    # JOB-TIMELINE: the answer names the check's job, whose timeline the controller's audit row carries on
    assert answer["job_id"].startswith("j-")
    assert world.browser.uploads == [
        ("/workspace", {"example-repo-aaaaaaa/README.md": b"hello", "example-repo-aaaaaaa/app.py": b"x = 1\n"})
    ]
    started = world.started[-1]
    assert (started["command"], started["cwd"], started["timeout"]) == (PASSING, "/workspace/service", "600")
    assert started["env"] == {}  # a controller that names no head (before ADR-817)
    assert any(line.startswith("runner.ci check_ended") and "state=passed" in line for line in world.logs)
    assert not any(PASSING in line or REPO in line for line in world.logs)


def test_the_check_s_timeline_is_the_job_s_own_window(world: World, spool: Path) -> None:
    """JOB-TIMELINE: the timeline's window is the job's own start and end on the runner's clock (the VM's own times
    lie outside the window's slack and would be dropped)."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    world.reported = []
    world.timelines["*"] = {
        "interval_ms": 5000,
        "step_ms": 5000,
        "started_at": 1,  # a VM clock far off: the runner's window counts
        "ended_at": 2,
        "peak_bytes": 4096,
        "oom_kills": 0,
        "samples": [[0, 1024, 8192, 0, 0, 0]],
    }
    world.now = START

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        check_id = (await area.handle("check", request()))["check_id"]
        return await _ended(area, check_id)

    answer = _run(world, body, spool=spool)
    [item] = world.reported
    assert item["job_id"] == answer["job_id"]
    assert (item["started_at"], item["ended_at"]) == (format_time(START), format_time(START))


def test_a_check_whose_vm_raised_its_alarm_is_not_asked_for_the_timeline(world: World, spool: Path) -> None:
    """HOT-45 at the teardown of a CI VM: a VM whose unresponsive alarm is raised is not asked (the call would only
    delay its own teardown); the check has no timeline and the log line says why."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    world.reported = []
    world.timelines["*"] = {
        "interval_ms": 5000,
        "step_ms": 5000,
        "started_at": 1,
        "ended_at": 2,
        "peak_bytes": 4096,
        "oom_kills": 0,
        "samples": [[0, 1024, 8192, 0, 0, 0]],
    }

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        original = area.workvms.deps.shell_for

        def shell_for(vm: Any) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> Any:
                answer = await call(argv, **kwargs)
                if argv[3] == "wait":  # the alarm rose while the check ran
                    area.workvms.alerted.add(vm.id)
                return answer

            return wrapped

        area.workvms.deps.shell_for = shell_for
        area.workvms.heard = lambda vm: None  # type: ignore[method-assign]  # an answer does not end the alarm here
        check_id = (await area.handle("check", request()))["check_id"]
        return await _ended(area, check_id)

    answer = _run(world, body, spool=spool)
    assert answer["state"] == "passed"
    assert world.reported == []
    assert f"runner.workvm job_memory_missing job_id={answer['job_id']} reason=unresponsive" in world.logs
    assert "memory" not in {command for _vm, command in world.shell_calls}


def test_a_check_whose_vm_stopped_answering_is_not_asked_for_the_timeline(world: World, spool: Path) -> None:
    """HOT-45 at the teardown of a CI VM: a VM that did not answer for the job (the check ends `vm_lost`, and the
    summary's call fails too) is not asked for the timeline again, even without its alarm; the log line says why."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    world.reported = []
    world.timelines["*"] = {
        "interval_ms": 5000,
        "step_ms": 5000,
        "started_at": 1,
        "ended_at": 2,
        "peak_bytes": 4096,
        "oom_kills": 0,
        "samples": [[0, 1024, 8192, 0, 0, 0]],
    }

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        original = area.workvms.deps.shell_for

        def silent(vm: Any) -> Any:
            shell = original(vm)

            async def call(argv: Any, **kwargs: Any) -> ShellResult:
                if len(argv) > 3 and argv[3] == "wait":  # the VM stops answering once the job runs
                    raise WorkVmError("workvm_timeout")
                return await shell(argv, **kwargs)

            return call

        area.workvms.deps.shell_for = silent
        return await _ended(area, (await area.handle("check", request()))["check_id"])

    answer = _run(world, body, spool=spool, lost_s=0.0)  # the first silence loses the check (`lost_s`, HOT-45)
    assert (answer["state"], answer["reason"]) == ("error", "vm_lost")
    assert world.reported == []
    assert f"runner.workvm job_memory_missing job_id={answer['job_id']} reason=unresponsive" in world.logs
    assert "memory" not in {command for _vm, command in world.shell_calls}


HEAD = {"repo": REPO, "number": 7, "sha": SHA, "base_ref": "develop"}


@pytest.mark.parametrize(
    "bad",
    [
        "o/r#7",
        [REPO, 7, SHA, "develop"],
        {**HEAD, "repo": "no-slash"},
        {**HEAD, "repo": None},
        {**HEAD, "number": True},
        {**HEAD, "number": "7"},
        {**HEAD, "number": 0},
        {**HEAD, "number": 2**31},
        {**HEAD, "sha": "abc"},
        {**HEAD, "sha": SHA.upper()},
        {**HEAD, "sha": 5},
        {**HEAD, "base_ref": "develop\nX=1"},
        {**HEAD, "base_ref": "a b"},
        {**HEAD, "base_ref": "x" * 256},
        {**HEAD, "base_ref": None},
    ],
)
def test_a_head_that_is_not_one_is_refused_before_anything_runs(world: World, spool: Path, bad: Any) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="request_invalid"):
            await area.handle("check", {**request(), "head": bad})
        assert area.checks == {}

    _run(world, body, spool=spool)


def test_a_check_gets_the_head_it_checks_as_its_environment(world: World, spool: Path) -> None:
    """ADR-817: repository, pull request, head SHA and base branch as `AGENT_CI_*`, so the command can fetch the history
    GitHub's archive leaves out; nothing else of the request reaches the VM's environment."""
    world.scripts[PASSING] = (b"", "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        check_id = (await area.handle("check", {**request(), "head": HEAD}))["check_id"]
        assert (await _ended(area, check_id))["state"] == "passed"

    _run(world, body, spool=spool)
    assert world.started[-1]["env"] == {
        "AGENT_CI_REPOSITORY": REPO,
        "AGENT_CI_PULL_REQUEST": "7",
        "AGENT_CI_HEAD_SHA": SHA,
        "AGENT_CI_BASE_REF": "develop",
    }


@pytest.mark.parametrize("base", ["_wip", "release/2026.12", "b" * 255, "a/b/c/d/e/f/g/h/i/j/k/l"])
def test_every_base_branch_the_controller_accepts_is_taken(world: World, spool: Path, base: str) -> None:
    """The base branch is checked by the controller's own rule (`github.REF`): a head the controller follows never ends
    `request_invalid` here for its branch name alone."""
    world.scripts[PASSING] = (b"", "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        check_id = (await area.handle("check", {**request(), "head": {**HEAD, "base_ref": base}}))["check_id"]
        assert (await _ended(area, check_id))["state"] == "passed"

    _run(world, body, spool=spool)
    assert world.started[-1]["env"]["AGENT_CI_BASE_REF"] == base


def test_the_unpack_strips_github_s_top_directory() -> None:
    assert "--strip-components=1" in UNPACK_SCRIPT
    assert "--no-same-owner" in UNPACK_SCRIPT


def test_a_ci_vm_is_admitted_as_kind_ci_and_metered_for_the_owner(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        check_id = (await area.handle("check", request()))["check_id"]
        while area.checks[check_id].state != "running":
            await asyncio.sleep(0)
        vm = await records.get(area.db, str(area.checks[check_id].workvm_id))
        assert vm is not None
        assert (vm.scope, vm.state) == ("ci", "running")
        assert (vm.task_id, vm.session_id, vm.requested_by, vm.wg_id) == (PR_TASK, PR_SESSION, PR_SESSION, WG)
        assert await area.workvms.active_ci() == 1
        assert await area.workvms.active() == 0
        assert (await area.workvms.deps.admission.active())[CI] == 1
        async with area.db.connection() as conn:
            metered = await work_vms(None, conn)
        # metered by the cores the check named and the catalogue's RAM and disk, no size name
        assert [(m.vm_kind, m.size, m.capacity, m.sessions) for m in metered] == [
            ("ci", None, vm_size.catalogue()[4], (PR_SESSION,))
        ]
        assert (await area.handle("vms", {}))["vms"] == [{"workvm_id": vm.id, "state": "running"}]
        assert await area.handle("cancel", {"check_id": check_id, "reason": "superseded"}) == {}
        answer = await _ended(area, check_id)
        assert (answer["state"], answer["reason"]) == ("cancelled", "superseded")
        assert answer["log"] is None  # no output, no log
        assert await area.handle("cancel", {"check_id": check_id, "reason": "closed"}) == {}  # ended: nothing to do

    _run(world, body, spool=spool)
    assert any(job.state == "killed" for job in world.helper.jobs.values())


def test_calls_of_one_key_wait_for_each_other_and_release_the_key_after_the_last(world: World) -> None:
    """`Area._locked`: a second call of a key waits while the first holds it; the key stays reserved until the last
    call of it ended, and is released then."""

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        order: list[str] = []
        first_in = asyncio.Event()
        release = asyncio.Event()

        async def first() -> Mapping[str, Any]:
            order.append("first in")
            first_in.set()
            await release.wait()
            order.append("first out")
            return {"check_id": "first"}

        async def second() -> Mapping[str, Any]:
            order.append("second in")
            return {"check_id": "second"}

        one = asyncio.create_task(area._locked("k", first))
        await first_in.wait()
        two = asyncio.create_task(area._locked("k", second))
        await asyncio.sleep(0)
        assert area._keys["k"][1] == 2  # both hold the reservation, the second waits for the lock
        release.set()
        assert await one == {"check_id": "first"}  # it left while the second still held the reservation
        assert await two == {"check_id": "second"}
        assert "k" not in area._keys
        assert order == ["first in", "first out", "second in"]

    _run(world, body)


def test_a_restarted_controller_joins_the_check_it_asked_for(world: World, spool: Path) -> None:
    world.scripts[PASSING] = (b"", "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        first = (await area.handle("check", request()))["check_id"]
        assert (await area.handle("check", request()))["check_id"] == first
        other = (await area.handle("check", request("lint")))["check_id"]
        assert other != first
        await _ended(area, first)
        await _ended(area, other)
        assert (await area.handle("check", request()))["check_id"] == first  # ended, still kept

    _run(world, body, spool=spool)


def test_two_overlapping_checks_of_one_key_start_one_check(world: World, spool: Path) -> None:
    """A second `check` of a key that arrives while the first is still being decided (`Area._locked`) waits for the
    key and joins the same check; the key is released once both are done."""
    world.scripts[PASSING] = (b"", "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        first, second = await asyncio.gather(area.handle("check", request()), area.handle("check", request()))
        assert first["check_id"] == second["check_id"]
        assert area._keys == {}
        await _ended(area, first["check_id"])

    _run(world, body, spool=spool)


def test_a_check_the_controller_superseded_runs_anew_when_it_is_asked_for_again(world: World, spool: Path) -> None:
    """A head or a definition of the base that comes back asks again for a check the controller cancelled as
    `superseded`: it runs anew instead of answering `cancelled`. A check cancelled for another reason is joined."""
    world.scripts[PASSING] = (b"", "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        first = (await area.handle("check", request()))["check_id"]
        assert await area.handle("cancel", {"check_id": first, "reason": "superseded"}) == {}
        assert (await _ended(area, first))["state"] == "cancelled"
        again = (await area.handle("check", request()))["check_id"]
        assert again != first
        assert (await _ended(area, again))["state"] == "passed"
        closed = (await area.handle("check", request("lint")))["check_id"]
        assert await area.handle("cancel", {"check_id": closed, "reason": "closed"}) == {}
        assert (await _ended(area, closed))["state"] == "cancelled"
        assert (await area.handle("check", request("lint")))["check_id"] == closed

    _run(world, body, spool=spool)


def test_a_check_the_controller_stopped_runs_anew_when_it_is_asked_for_again(world: World, spool: Path) -> None:
    """Post-merge Review 1 of #895: a light check the controller stopped (`_pause`) later passed under `.../lint#1`;
    a restarted controller that no longer knows that attempt asks for `.../lint` again. The runner does not join the
    stopped check - which would answer its `cancelled` and turn a passed check into an error - but runs it anew."""
    world.scripts[PASSING] = (b"", "exited", 0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        stopped = (await area.handle("check", request("lint")))["check_id"]
        assert await area.handle("cancel", {"check_id": stopped, "reason": "stopped"}) == {}
        assert (await _ended(area, stopped))["state"] == "cancelled"
        again = (await area.handle("check", request("lint")))["check_id"]
        assert again != stopped
        assert (await _ended(area, again))["state"] == "passed"
        assert (await area.handle("check", request("lint")))["check_id"] == again  # the new check is joined

    _run(world, body, spool=spool)


def test_final_results_are_kept_for_a_while(world: World, spool: Path) -> None:
    world.scripts[PASSING] = (b"", "exited", 0)
    now = [100.0]

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        first = (await area.handle("check", request()))["check_id"]
        await _ended(area, first)
        now[0] += 3600.0
        second = (await area.handle("check", request("lint")))["check_id"]  # prunes the first
        with pytest.raises(LinkRefused, match="not_found"):
            await area.handle("result", {"check_id": first})
        await _ended(area, second)

    _run(world, body, spool=spool, clock=lambda: now[0])


@pytest.mark.parametrize(
    ("script", "state", "exit_code", "reason"),
    [
        ((b"1 failed, 2 passed\n", "exited", 1), "failed", 1, None),
        ((b"", "timed_out", None), "timed_out", None, None),
        ((b"", "killed", 137), "cancelled", 137, "cancelled"),
    ],
)
def test_the_state_follows_the_job(  # noqa: PLR0917 - the fixtures and the parameters of one case
    world: World, spool: Path, script: tuple[bytes, str, int | None], state: str, exit_code: int | None, reason: Any
) -> None:
    world.scripts[PASSING] = script

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        return await _ended(area, (await area.handle("check", request()))["check_id"])

    answer = _run(world, body, spool=spool)
    assert (answer["state"], answer["exit_code"], answer["reason"]) == (state, exit_code, reason)
    # a log reference only for a job with output, kept nowhere (ADR-080, addendum of 2026-12-12)
    assert answer["log"] == ({"bytes": len(script[0]), "kept": "nowhere"} if script[0] else None)


def test_a_check_over_its_time_is_killed_on_the_host_clock(world: World, spool: Path) -> None:
    ticks = iter([0.0, 0.0, 0.0, 0.0])  # prune, VM asked, VM ready, deadline; then far past it

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        return await _ended(area, (await area.handle("check", request()))["check_id"])

    answer = _run(world, body, spool=spool, clock=lambda: next(ticks, 10_000.0))
    assert answer["state"] == "timed_out"
    assert any(job.state == "killed" for job in world.helper.jobs.values())


def test_an_organization_without_credit_stops_its_check(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        check_id = (await area.handle("check", request()))["check_id"]
        while area.checks[check_id].job_id is None:
            await asyncio.sleep(0)
        world.exhausted.add(ORG)
        return await _ended(area, check_id)

    answer = _run(world, body, spool=spool)
    assert (answer["state"], answer["reason"]) == ("cancelled", "credit_exhausted")


def test_failures_around_the_job_end_the_check_with_error(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> list[str | None]:
        reasons: list[str | None] = []
        world.browser.upload_result = ShellResult(2, b"", False)
        reasons.append((await _ended(area, (await area.handle("check", request("a")))["check_id"]))["reason"])
        world.browser.upload_result = ShellResult(0, b"", False)
        world.helper_fail["start"] = ShellResult(1, b"", False)
        reasons.append((await _ended(area, (await area.handle("check", request("b")))["check_id"]))["reason"])
        world.helper_fail.clear()
        world.helper_fail["wait"] = ShellResult(1, b"", False)
        reasons.append((await _ended(area, (await area.handle("check", request("c")))["check_id"]))["reason"])
        world.helper_fail.clear()
        original = area.workvms.deps.shell_for

        def broken(vm: Any) -> Any:
            shell = original(vm)

            async def call(argv: Any, **kwargs: Any) -> ShellResult:
                if "/bin/sh" in argv:  # the VM is lost when the head archive goes in
                    raise WorkVmError("workvm_unreachable")
                return await shell(argv, **kwargs)

            return call

        area.workvms.deps.shell_for = broken
        reasons.append((await _ended(area, (await area.handle("check", request("d")))["check_id"]))["reason"])

        def lost_at_start(vm: Any) -> Any:
            shell = original(vm)

            async def call(argv: Any, **kwargs: Any) -> ShellResult:
                if len(argv) > 3 and argv[3] == "start":
                    raise WorkVmError("workvm_unreachable")
                return await shell(argv, **kwargs)

            return call

        area.workvms.deps.shell_for = lost_at_start
        reasons.append((await _ended(area, (await area.handle("check", request("e")))["check_id"]))["reason"])
        area.workvms.deps.shell_for = original
        return reasons

    # `lost_s` 0: a VM that never answers its poll is lost at the first silence (the tolerance is tested below)
    assert _run(world, body, spool=spool, lost_s=0.0) == [
        "transfer_failed",
        "start_failed",
        "vm_lost",
        "transfer_failed",
        "start_failed",
    ]


class Ticks:
    """A monotonic clock that advances by `step` seconds on every read."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


LATE = ShellResult(124, b"", False)
"""What `VmShell` answers for a call that did not end within its budget (`EXIT_TIMEOUT`)."""

Answer = Callable[[int, str], ShellResult | None]


def _polls(area: Area, answer: Answer) -> list[float]:
    """Every poll of a check's job (`wait` from the end without output, limit `0`) goes through `answer(n, job_id)`
    first (n counts from 1); None: the job helper answers. Returns the budgets the polls were given."""
    original = area.workvms.deps.shell_for
    budgets: list[float] = []

    def shell_for(vm: Any) -> Any:
        call = original(vm)

        async def wrapped(argv: Any, **kwargs: Any) -> ShellResult:
            if len(argv) > 6 and argv[3] == "wait" and argv[6] == "0":
                budgets.append(kwargs["timeout"])
                result = answer(len(budgets), argv[4])
                if result is not None:
                    return result
            return await call(argv, **kwargs)

        return wrapped

    area.workvms.deps.shell_for = shell_for
    return budgets


def test_a_vm_that_answers_late_does_not_lose_the_check(world: World, spool: Path) -> None:
    """HOT-45 for CI (checks of a private product repository 2026-12-09): five of six checks of one head ended
    `vm_lost` about a minute after they started, because one poll of each did not answer within 15 s while all six VMs
    worked at full load. Now the area asks again, reports the silence to the work VMs and takes the job's result once
    the VM answers."""
    world.scripts[PASSING] = (TAIL, "running", None)

    def answer(n: int, job_id: str) -> ShellResult | None:
        if n == 4:  # the job ended while its VM was silent
            world.helper.jobs[job_id].state, world.helper.jobs[job_id].exit_code = "exited", 0
        return LATE if 2 <= n <= 5 else None

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> tuple[dict[str, Any], list[float], list[Any]]:
        budgets = _polls(area, answer)
        seen: list[Any] = []
        unheard, heard = area.workvms.unheard, area.workvms.heard

        async def silent(vm: Any) -> int:
            seen.append(("unheard", len(budgets)))
            return await unheard(vm)

        def answered(vm: Any) -> None:
            # whether the VM was silent before this answer and is after it (the VM still runs: no deletion cleared it)
            before = vm.id in area.workvms.silent
            heard(vm)
            seen.append(("heard", len(budgets), before, vm.id in area.workvms.silent))

        area.workvms.unheard = silent  # type: ignore[method-assign]
        area.workvms.heard = answered  # type: ignore[method-assign]
        result = await _ended(area, (await area.handle("check", request()))["check_id"])
        return result, budgets, seen

    found, budgets, seen = _run(world, body, spool=spool, clock=Ticks(10.0), lost_s=900.0)
    assert (found["state"], found["exit_code"], found["reason"]) == ("passed", 0, None)
    assert found["summary"] == {"passed": 3, "failed": 0, "skipped": None, "errors": None}
    assert budgets == [ANSWER_MARGIN] * 6  # `poll_s` (0 here) plus the margin of a test run; the sixth heard the end
    # the first poll answered; polls 2-5 were silent and reported; the sixth answer ended the VM's silence
    assert seen == [
        ("heard", 1, False, False),
        ("unheard", 2),
        ("unheard", 3),
        ("unheard", 4),
        ("unheard", 5),
        ("heard", 6, True, False),
    ]
    assert not any("runner.ci unresponsive" in line for line in world.logs)
    assert world.sleeps == [0.0] * 4  # each silent poll waits `poll_s` (0 here) before it asks again


def test_a_vm_silent_for_lost_s_loses_the_check(world: World, spool: Path) -> None:
    """Silence counts from the last answer, not from the job's start: nine answered polls take longer than `lost_s`,
    and only `lost_s` of silence after them ends the check."""
    world.scripts[PASSING] = (TAIL, "running", None)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> tuple[str, dict[str, Any], int]:
        budgets = _polls(area, lambda n, _job: LATE if n >= 10 else None)
        check_id = (await area.handle("check", request()))["check_id"]
        return check_id, await _ended(area, check_id), len(budgets)

    check_id, found, polls = _run(world, body, spool=spool, clock=Ticks(10.0), lost_s=60.0, poll_s=0.5)
    assert (found["state"], found["reason"]) == ("error", "vm_lost")
    # each silent poll reads the clock once (10 s): the fifth silent poll is the first at `lost_s` (at, not after it)
    assert polls == 9 + 5
    (line,) = [line for line in world.logs if "runner.ci unresponsive" in line]
    assert line == f"runner.ci unresponsive check_id={check_id} silent_s=60"
    assert world.sleeps == [0.5] * 4  # the silent polls before the last waited `poll_s` each


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("job_unknown", ("error", "vm_lost")),
        ("vm_deleted", ("error", "vm_lost")),
        ("superseded", ("cancelled", "superseded")),
        ("credit", ("cancelled", "credit_exhausted")),
        ("late", ("timed_out", None)),
    ],
)
def test_a_silent_poll_ends_the_check_at_once_when_waiting_cannot_help(
    world: World, spool: Path, change: str, expected: tuple[str, str | None]
) -> None:
    """A job the VM forgot, a VM whose row is no longer `running`, a cancel, used-up credit or the time limit end the
    check on the first silent poll, without waiting `lost_s`."""
    world.scripts[PASSING] = (TAIL, "running", None)
    ticks = Ticks(10.0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> tuple[dict[str, Any], int]:
        check_id = (await area.handle("check", request(timeout_seconds=600)))["check_id"]
        found = area.checks[check_id]
        before = 1  # the polls before the change: the first one answers

        def answer(n: int, _job_id: str) -> ShellResult | None:
            if n < 2:
                return None
            if change == "job_unknown":
                return ShellResult(0, b'{"error": "not_found"}\n', False)
            if change == "superseded":
                found.cancel = "superseded"
            elif change == "credit":
                world.exhausted.add(ORG)
            elif change == "late":
                ticks.now += 1000.0
            return LATE

        budgets = _polls(area, answer)
        if change == "vm_deleted":  # something else tore the VM down while the check ran (a release, the sweep)
            while found.job_id is None:
                await asyncio.sleep(0)
            vm = await records.get(area.db, str(found.workvm_id))
            assert vm is not None
            await area.workvms.delete(vm, reason="released")
            before = len(budgets)  # silent polls of a running VM went on until the deletion
        ended = await _ended(area, check_id)
        return ended, len(budgets) - before

    # `lost_s` far beyond the time limit: only the change itself can end the check this early
    found, polls = _run(world, body, spool=spool, clock=ticks, lost_s=100_000.0)
    assert (found["state"], found["reason"]) == expected
    assert polls <= 1  # the first poll after the change ended the check
    assert not any("runner.ci unresponsive" in line for line in world.logs)


def test_refusals_of_the_work_vms_end_the_check_with_their_code(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> list[Any]:
        found = []
        world.exhausted.add(ORG)
        found.append(await _ended(area, (await area.handle("check", request("a")))["check_id"]))
        world.exhausted.clear()
        found.append(await _ended(area, (await area.handle("check", request("b", cpus=12)))["check_id"]))
        world.fail.add("start")
        found.append(await _ended(area, (await area.handle("check", request("c")))["check_id"]))
        world.fail.clear()
        return [(answer["state"], answer["reason"], answer["workvm_id"]) for answer in found]

    assert _run(world, body, spool=spool) == [
        ("error", "credit_exhausted", None),
        ("error", "limit_exceeded", None),
        ("error", "upstream_error", None),  # a start Lima failed is no missing VM: never `workvm_unavailable`
    ]


@pytest.mark.parametrize("code", ["device_short", "upstream_error", "timeout", "workvm_unavailable", "params_invalid"])
def test_every_refusal_of_the_work_vms_ends_the_check_with_its_own_code(world: World, spool: Path, code: str) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        async def refuse(*_args: Any, **_kwargs: Any) -> Any:
            raise OperationFailed(code, message="x")

        area.workvms.obtain = refuse  # type: ignore[method-assign]
        return await _ended(area, (await area.handle("check", request()))["check_id"])

    found = _run(world, body, spool=spool)
    assert (found["state"], found["reason"]) == ("error", code)
    assert any(line.startswith("runner.ci vm_refused ") and line.endswith(f" code={code}") for line in world.logs)


def test_a_task_volume_that_did_not_open_ends_the_check_volume_failed(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        world.helper_fail["crypt"] = ShellResult(1, b"", False)
        return await _ended(area, (await area.handle("check", request()))["check_id"])

    found = _run(world, body, spool=spool)
    assert (found["state"], found["reason"], found["workvm_id"]) == ("error", "volume_failed", None)


async def _no_boundary(world: World, _area: Area) -> None:
    world.boundary = False  # the network boundary does not hold: no work VM may start (`NO_BOUNDARY`)


async def _start_fails(world: World, _area: Area) -> None:
    world.fail.add("start")  # Lima's start fails (`upstream_error`, HOT-42)


async def _session_leaves(_world: World, area: Area) -> None:
    area.workvms.deps.moves.leaving[PR_SESSION] = PR_TASK  # the owner's session leaves the device (ADR-631)


async def _volume_fails(world: World, _area: Area) -> None:
    world.helper_fail["crypt"] = ShellResult(1, b"", False)  # the task volume does not open


async def _no_slot(_world: World, area: Area) -> None:
    # the one slot is held by a test run's VM (it never gives way) and the queue time is 0 s
    await area.workvms.obtain(bearer(Owner(ORG, WG, PR_TASK, PR_SESSION), START), scope="run", cpus=4)


async def _job_unknown(world: World, _area: Area) -> None:
    world.helper_fail["wait"] = ShellResult(1, b"", False)  # the VM no longer answers for the job


async def _transfer_fails(world: World, _area: Area) -> None:
    world.browser.upload_result = ShellResult(2, b"", False)  # the head archive does not go in


async def _start_job_fails(world: World, _area: Area) -> None:
    world.helper_fail["start"] = ShellResult(1, b"", False)  # the command's job does not start


PRODUCERS: dict[str, Callable[[World, Area], Awaitable[None]]] = {
    "workvm_unavailable": _no_boundary,
    "upstream_error": _start_fails,
    "device_short": _session_leaves,
    "volume_failed": _volume_fails,
    "timeout": _no_slot,
    "vm_lost": _job_unknown,
    "transfer_failed": _transfer_fails,
    "start_failed": _start_job_fails,
}
"""How the area really ends a check with each reason of the hub's retry schedule; `runner_restarted` is the
controller's (`test_again.py`, the runner answers `not_found`)."""


def test_a_reason_the_contract_allows_is_handed_on() -> None:
    """Review 1 round 5 of #1061: the area checks a reason with exactly the contract's pattern - a digit is allowed, so
    a schedule with a reason like `http_502` is handed on, not dropped whole."""
    found = schedule_of({**HUB_SCHEDULE, "reasons": ["vm_lost", "http_502"]})
    assert found is not None
    assert found["reasons"] == ["vm_lost", "http_502"]


def test_every_reason_of_the_hubs_schedule_has_a_producer() -> None:
    """A reason no producer writes would be dead weight on the hub's list (Review 1 of #1061)."""
    assert {*PRODUCERS, "runner_restarted"} == set(ci_retry.REASONS)


@pytest.mark.parametrize("reason", sorted(PRODUCERS))
def test_the_area_ends_a_check_with_each_reason_of_the_hubs_schedule(world: World, spool: Path, reason: str) -> None:
    if reason == "timeout":
        world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=0)

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        await PRODUCERS[reason](world, area)
        return await _ended(area, (await area.handle("check", request()))["check_id"])

    found = _run(world, body, spool=spool, lost_s=0.0)
    assert (found["state"], found["reason"]) == ("error", reason)


def test_the_cause_of_a_refusal_is_never_its_operation_error() -> None:
    plain = OperationFailed("workvm_unavailable", message="x")
    assert (plain.code, plain.cause) == ("workvm_unavailable", None)
    caused = OperationFailed("workvm_unavailable", message="x", cause="volume_failed")
    assert (caused.code, caused.cause, str(caused)) == ("workvm_unavailable", "volume_failed", "workvm_unavailable")


def test_a_check_waiting_for_its_vm_is_cancelled_without_a_vm(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        waiting = asyncio.Event()

        async def obtain(*_args: Any, **_kwargs: Any) -> Any:
            waiting.set()
            await asyncio.Event().wait()

        area.workvms.obtain = obtain  # type: ignore[method-assign]
        check_id = (await area.handle("check", request()))["check_id"]
        await waiting.wait()
        await area.handle("cancel", {"check_id": check_id, "reason": "closed"})
        return await _ended(area, check_id)

    answer = _run(world, body, spool=spool)
    assert (answer["state"], answer["reason"], answer["workvm_id"]) == ("cancelled", "closed", None)


def test_closing_the_area_stops_the_checks_and_their_vms_go(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> tuple[str, str]:
        check_id = (await area.handle("check", request()))["check_id"]
        while area.checks[check_id].job_id is None:
            await asyncio.sleep(0)
        await area.close()
        found = area.checks[check_id]
        assert found.workvm_id is not None
        assert await records.delete_reason(area.db, found.workvm_id) == "ci_ended"
        return found.state, str(found.reason)

    assert _run(world, body, spool=spool) == ("error", "vm_lost")


def test_requests_that_do_not_fit_are_refused(world: World, spool: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        bad_requests: list[dict[str, Any]] = [
            {**request(), "owner": "x"},
            {**request(), "owner": {**OWNER, "task_id": "nope"}},
            {**request(), "archive": "../etc/passwd"},
            {**request(), "archive": 5},
            {**request(), "key": "bad key"},
            {**request(), "key": None},
            {**request(), "check": "x"},
            request(name="Bad Name"),
            request(command=""),
            request(command="a\x00b"),
            request(cwd="/abs"),
            request(cwd="a/../b"),
            request(cwd="bad dir"),
            request(timeout_seconds=5),
            request(timeout_seconds=True),
        ]
        for bad in bad_requests:
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("check", bad)
        unsized = {key: value for key, value in check().items() if key != "cpus"}
        for bad_check in (
            unsized,
            {**unsized, "cpus": 0},
            {**unsized, "cpus": 13},
            {**unsized, "cpus": None},
            {**unsized, "cpus": True},
            {**unsized, "size": "huge"},  # an older controller's size: only its three names are read as cores
            {**unsized, "size": None},
            {**unsized, "cpus": 4, "size": "standard"},  # both: which one counts would be a guess
        ):
            with pytest.raises(LinkRefused, match="vm_size_invalid"):
                await area.handle("check", {**request(), "check": bad_check})
        for bad_id in ({"check_id": "nope"}, {"check_id": 5}):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("result", bad_id)
        with pytest.raises(LinkRefused, match="not_found"):
            await area.handle("result", {"check_id": "ck-000000000000"})
        with pytest.raises(LinkRefused, match="archive_missing"):
            await area.handle("check", {**request(), "archive": "missing.tar.gz"})
        check_id = (await area.handle("check", request()))["check_id"]
        with pytest.raises(LinkRefused, match="request_invalid"):
            await area.handle("cancel", {"check_id": check_id, "reason": "because"})
        await area.handle("cancel", {"check_id": check_id, "reason": "stopped"})
        await _ended(area, check_id)

    _run(world, body, spool=spool)


@pytest.mark.parametrize("cpus", SIZES)
def test_every_one_of_the_twelve_sizes_is_taken_by_the_area(cpus: int) -> None:
    """A VM size is the number of CPU cores (owner rule of 2026-12-14): every size of the catalogue is taken."""
    assert cpus_in({"cpus": cpus}) == cpus
    assert spec_of(check(cpus=cpus)).cpus == cpus
    assert memory_mib(cpus) == vm_size.catalogue()[cpus][1]  # the catalogue's RAM, never a number of the CI


def test_the_area_takes_the_sizes_of_its_device_class() -> None:
    """ADR-1085 D15: 12 cores only on M6, 16 only on M5; the RAM of the class's table."""
    assert cpus_in({"cpus": 16}, vm_size.M5) == 16
    assert memory_mib(16, vm_size.M5) == 49152
    for body, vm_class in (({"cpus": 12}, vm_size.M5), ({"cpus": 16}, vm_size.M6)):
        with pytest.raises(LinkRefused, match="vm_size_invalid"):
            cpus_in(body, vm_class)


@pytest.mark.parametrize(
    ("name", "vm_class", "cpus"),
    [("standard", "M6", 4), ("large", "M6", 8), ("xlarge", "M6", 12), ("xlarge", "M5", 16)],
)
def test_the_size_of_an_earlier_controller_is_read_as_cores(name: str, vm_class: str, cpus: int) -> None:
    """D4, D10: a controller not updated yet, or a check of `.agent/ci.json` that still names a former size during the
    transition, names `size`: its three names are read by the `legacy_names` of the device's class, so the device keeps
    running."""
    unsized = {key: value for key, value in check().items() if key != "cpus"}
    assert spec_of({**unsized, "size": name}, vm_class).cpus == cpus
    assert cpus_in({"size": name}, vm_class) == cpus


@pytest.mark.parametrize("timeout", [60, 5280, 5281, 21600])
def test_an_order_of_an_older_controller_keeps_its_time_limit(timeout: int) -> None:
    """ADR-1849, addendum of 2026-12-24: `.agent/ci.json` asks for at most 5280 now, but an order a controller placed
    from a definition it read with the former bound still runs; the VM's life cuts it, as before."""
    assert spec_of(check(timeout_seconds=timeout)).timeout_seconds == timeout


@pytest.mark.parametrize("timeout", [59, 21601, True])
def test_an_order_beyond_the_transport_bound_is_refused(timeout: object) -> None:
    with pytest.raises(LinkRefused, match="request_invalid"):
        spec_of(check(timeout_seconds=timeout))


@pytest.mark.parametrize("body", [{}, {"cpus": 0}, {"cpus": 13}, {"cpus": None}, {"size": "huge"}, {"size": 4}])
def test_cores_out_of_range_are_refused_vm_size_invalid(body: dict[str, Any]) -> None:
    with pytest.raises(LinkRefused, match="vm_size_invalid"):
        cpus_in(body)


def test_a_running_check_is_the_assignment_of_its_vm_until_it_ends(world: World, spool: Path) -> None:
    """FLEET-ASSIGNMENT (Review 1 of #1888): while a check's job runs, its VM carries the check - ID, name and the head
    it checks - and a job runs in it (`WorkVms.ci_checks`, `WorkVms.executing`); once the check ended (here cancelled
    while it ran) its VM carries none any more."""

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> tuple[Any, ...]:
        check_id = (await area.handle("check", {**request(), "head": HEAD}))["check_id"]
        while area.checks[check_id].job_id is None:
            await asyncio.sleep(0)
        vm = area.checks[check_id].workvm_id
        assert vm is not None
        carried = dict(area.workvms.ci_checks[vm])
        running = area.workvms.executing(vm)
        await area.handle("cancel", {"check_id": check_id, "reason": "closed"})
        answer = await _ended(area, check_id)
        return carried, running, answer["state"], dict(area.workvms.ci_checks), area.workvms.executing(vm)

    carried, running, state, after, still = _run(world, body, spool=spool)
    assert carried == {"check_id": carried["check_id"], "check": "unit", "sha": SHA}
    assert running is True
    assert (state, after, still) == ("cancelled", {}, False)


@pytest.mark.parametrize("script", [(b"", "exited", 0), (b"boom\n", "exited", 1)])
def test_a_passed_or_failed_check_leaves_its_vm_without_a_check(
    world: World, spool: Path, script: tuple[bytes, str, int]
) -> None:
    """A check that ended by its own exit code - passed or failed - and a check of an older controller that names no
    head (no `sha`) leave no assignment behind: none outlives its check."""
    world.scripts[PASSING] = script
    seen: list[dict[str, str]] = []
    real = area_module.assignment_of

    def spied(found: Any) -> dict[str, str]:
        seen.append(real(found))
        return seen[-1]

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
        answer = await _ended(area, (await area.handle("check", request()))["check_id"])
        return answer["state"], dict(area.workvms.ci_checks)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(area_module, "assignment_of", spied)
        state, after = _run(world, body, spool=spool)
    assert state == ("passed" if script[2] == 0 else "failed")
    assert after == {}
    assert len(seen) == 1
    assert "sha" not in seen[0]


def test_without_a_spool_the_device_runs_no_checks(world: World) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="checks_unavailable"):
            await area.handle("check", request())

    _run(world, body)


def test_a_work_vm_is_no_ci_vm(world: World) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        await area.workvms.obtain(bearer(PR_OWNER, START), scope="session", cpus=4)
        assert (await area.handle("vms", {}))["vms"] == []

    _run(world, body)


class Browsers:
    """The device's platform browser as the area calls it: records the session each action runs for."""

    def __init__(self) -> None:
        self.calls: list[tuple[LocalSession, str, dict[str, Any]]] = []

    async def call(self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if arguments.get("url") == "https://down.test/":
            raise CallFailed("unavailable", "no browser")
        self.calls.append((session, tool, dict(arguments)))
        return {"url": "https://github.com/x?code=abc", "title": "t", "ok": True, "error": None, "snapshot": "s"}


async def _local_session(area: Area, session_id: str, task_id: str, *, parent_id: str | None = None) -> None:
    """A row of `runner.session`: a session this device runs."""
    async with area.db.connection() as conn:
        await session_records.insert(
            conn,
            session_id=session_id,
            task_id=task_id,
            org_id=ORG,
            wg_id=WG,
            parent_id=parent_id,
            depth=0 if parent_id is None else 1,
            owner_id=uuid7(),
            created_at=START,
        )


async def _workgroup_settings(area: Area, body: Mapping[str, Any], *, seq: int) -> None:
    """A verified `settings.workgroup` event of the workgroup as the inbox keeps it: sealed with the workgroup key the
    device holds and signed by its author."""
    author = Ed25519PrivateKey.generate()
    header = new_header(
        id=uuid7(),
        org=ORG,
        scope="wg",
        scope_id=WG,
        epoch=1,
        author=uuid7(),
        kind="settings.workgroup",
        ts="2026-11-23T10:00:00.000Z",
        lh=1,
        wg=WG,
    )
    sealed = seal_event(WG_KEY, header, body_json(dict(body)), author)
    public = b64u_encode(author.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    async with area.db.connection() as conn:
        await store_scope_key(conn, STORAGE_KEY, ("wg", WG, 1), WG_KEY, source="wrap")
        assert await workgroup_settings.keep(
            conn, org_id=ORG, wg_id=WG, event_id=uuid7(), scope_seq=seq, author_sig=public, sealed=sealed
        )


def _settings_body(**fixed: str) -> dict[str, Any]:
    body: dict[str, Any] = {"repositories": [], "protected_branches": [], "pr_draft_default": True}
    return {**body, "fixed_tasks": fixed} if fixed else body


def test_the_platform_browser_for_the_app_setup(world: World) -> None:
    browsers = Browsers()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="browser_unavailable"):
            await area.handle("browser", {"owner": FIXED_OWNER, "tool": "browser_snapshot", "arguments": {}})
        area.browsers = browsers
        await _local_session(area, FIXED_SESSION, FIXED_TASK)
        await _workgroup_settings(area, _settings_body(**{REPO: FIXED_TASK}), seq=1)
        answer = await area.handle(
            "browser", {"owner": FIXED_OWNER, "tool": "browser_navigate", "arguments": {"url": "https://github.com/"}}
        )
        assert answer == {"url": "https://github.com/x?code=abc", "title": "t", "ok": True, "error": None}
        with pytest.raises(LinkRefused, match="unavailable"):
            await area.handle(
                "browser",
                {"owner": FIXED_OWNER, "tool": "browser_navigate", "arguments": {"url": "https://down.test/"}},
            )
        for bad in (
            {"owner": FIXED_OWNER, "tool": "browser_type", "arguments": {}},
            {"owner": FIXED_OWNER, "tool": "browser_click", "arguments": "x"},
            {"owner": {**FIXED_OWNER, "task_id": "nope"}, "tool": "browser_snapshot", "arguments": {}},
        ):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("browser", bad)

    _run(world, body, env=SimpleNamespace(storage_key=STORAGE_KEY))
    assert [(session.id, tool, arguments) for session, tool, arguments in browsers.calls] == [
        (FIXED_SESSION, "browser_navigate", {"url": "https://github.com/"})
    ]
    session = browsers.calls[0][0]
    assert (session.task_id, session.wg_id, session.org_id, session.parent_id) == (FIXED_TASK, WG, ORG, None)
    assert not any("code=" in line for line in world.logs)


def test_the_browser_acts_only_for_the_main_session_of_a_fixed_task(world: World) -> None:
    """CI-04: `owner` is taken only when this device runs it as the open main session of a task that the workgroup's
    latest verified settings name in `fixed_tasks`; every other owner is refused before the browser is called."""
    browsers = Browsers()
    subagent = "0193000c-0000-7000-8000-0000000000c5"
    snapshot = {"tool": "browser_snapshot", "arguments": {}}

    async def refused(area: Area, owner: Mapping[str, str]) -> None:
        with pytest.raises(LinkRefused, match="owner_not_fixed"):
            await area.handle("browser", {"owner": dict(owner), **snapshot})

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        area.browsers = browsers
        await _local_session(area, FIXED_SESSION, FIXED_TASK)
        await _local_session(area, PR_SESSION, PR_TASK)
        await _local_session(area, subagent, FIXED_TASK, parent_id=FIXED_SESSION)
        await refused(area, FIXED_OWNER)  # no settings: no fixed task
        await _workgroup_settings(area, _settings_body(), seq=1)
        await refused(area, FIXED_OWNER)  # settings without fixed tasks
        await _workgroup_settings(area, _settings_body(**{REPO: FIXED_TASK}), seq=2)
        await refused(area, OWNER)  # a session of the device, but not of a fixed task
        await refused(area, {**OWNER, "session_id": OTHER_SESSION})  # a session the device does not run
        await refused(area, {**FIXED_OWNER, "session_id": PR_SESSION})  # the fixed task with a session of another
        await refused(area, {**FIXED_OWNER, "wg_id": OTHER_TASK})  # another workgroup named for the session
        await refused(area, {**FIXED_OWNER, "org_id": OTHER_TASK})  # another organization named for the session
        await refused(area, {**FIXED_OWNER, "session_id": subagent})  # a subagent session of the fixed task
        assert browsers.calls == []
        await area.handle("browser", {"owner": FIXED_OWNER, **snapshot})
        assert [session.id for session, _tool, _arguments in browsers.calls] == [FIXED_SESSION]
        async with area.db.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (FIXED_SESSION,))
        await refused(area, FIXED_OWNER)  # the main session ended
        async with area.db.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (FIXED_SESSION,))
        await _workgroup_settings(area, _settings_body(**{REPO: PR_TASK}), seq=3)
        await refused(area, FIXED_OWNER)  # the newest settings name another task
        await area.handle("browser", {"owner": OWNER, **snapshot})
        assert [session.id for session, _tool, _arguments in browsers.calls] == [FIXED_SESSION, PR_SESSION]

    _run(world, body, env=SimpleNamespace(storage_key=STORAGE_KEY))


def test_audit_rows_go_through_the_outbox_with_ids_only(world: World) -> None:
    detail = {
        "stage": "refused",
        "event": "pull_request",
        "basis": None,
        "reason": "pull_request_not_from_agent",
        "result": None,
        "cpus": None,
        "duration_ms": None,
        "workvm_id": None,
    }
    target = target_of(b"k" * 32, REPO, 7, SHA)
    # a row without a VM has no cores: the key is left out, never sent as null, which the hub refuses (`CiJob`)
    unsized = {key: value for key, value in detail.items() if key != "cpus"}

    async def body(area: Area, audits: list[Mapping[str, Any]]) -> None:
        await area.handle("audit", {"task_id": PR_TASK, "target_id": target, "result": "denied", "detail": detail})
        assert audits == [
            {
                "action": "ci.job",
                "result": "denied",
                "task_id": PR_TASK,
                "target_kind": "ci_job",
                "target_id": target,
                "detail": unsized,
            }
        ]
        # JOB-TIMELINE: an ended check names its job; a controller before it sends no `job_id` (taken as it is above)
        ended = {**detail, "stage": "ended", "reason": None, "result": "passed", "cpus": 8, "job_id": "j-0123456789ab"}
        await area.handle("audit", {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": ended})
        assert audits[-1]["detail"] == ended
        # the log reference (ADR-080, 2026-12-16): the check whose `ci.check` event holds its failure tail
        referenced = {**ended, "result": "failed", "check_id": "ck-0123456789ab"}
        await area.handle("audit", {"task_id": PR_TASK, "target_id": target, "result": "failed", "detail": referenced})
        assert audits[-1]["detail"] == referenced
        # a job or check the controller names as null is left out as well
        await area.handle(
            "audit",
            {
                "task_id": PR_TASK,
                "target_id": target,
                "result": "ok",
                "detail": {**ended, "job_id": None, "check_id": None},
            },
        )
        assert audits[-1]["detail"] == {key: value for key, value in ended.items() if key != "job_id"}
        # a controller of an earlier version names the size: the hub gets its cores (D4), never the name
        older = {key: value for key, value in ended.items() if key != "cpus"} | {"size": "large"}
        await area.handle("audit", {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": older})
        assert audits[-1]["detail"] == ended
        await area.handle(
            "audit", {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": unsized | {"size": None}}
        )
        assert audits[-1]["detail"] == unsized
        for wrong in ({**ended, "cpus": 13}, {**ended, "cpus": "8"}, unsized | {"size": "huge"}):
            with pytest.raises(LinkRefused, match="vm_size_invalid"):
                await area.handle("audit", {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": wrong})
        for bad in (
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": {**ended, "size": "large"}},
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": {**ended, "job_id": "tr-0123456789ab"}},
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": {**ended, "job_id": 5}},
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": {**ended, "check_id": "ck-x"}},
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": unsized},
            {"task_id": "x", "target_id": target, "result": "ok", "detail": detail},
            {"task_id": PR_TASK, "target_id": "bad target", "result": "ok", "detail": detail},
            {"task_id": PR_TASK, "target_id": f"pull:7:{SHA[:12]}", "result": "ok", "detail": detail},
            {"task_id": PR_TASK, "target_id": f"pull:7:{SHA[:12]}:unit", "result": "ok", "detail": detail},
            {"task_id": PR_TASK, "target_id": f"{target}:unit", "result": "ok", "detail": detail},
            {"task_id": PR_TASK, "target_id": "run:4711:42", "result": "ok", "detail": detail},
            {"task_id": PR_TASK, "target_id": target, "result": "maybe", "detail": detail},
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": {**detail, "repo": REPO}},
            {"task_id": PR_TASK, "target_id": target, "result": "ok", "detail": "x"},
        ):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("audit", bad)

    _run(world, body)


# -- the page of a head (ADR-691) ----------------------------------------------------------------------------------

RUN = "0193000c-0000-7000-8000-0000000000aa"
LOG = {"bytes": len(TAIL), "kept": "nowhere"}
"""The log reference of a check with output: its size, kept nowhere (ADR-080, addendum of 2026-12-12)."""
QUEUED = "2026-12-06T12:00:00.000Z"


def report(state: str = "held", **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "owner": OWNER,
        "run": RUN,
        "head": {"repo": REPO, "number": 7, "sha": SHA},
        "check": "unit",
        "state": state,
        "reason": None,
        "check_id": None,
        "queued_at": QUEUED,
    }
    body.update(changes)
    return body


Emitted = list[tuple[Any, str, dict[str, Any]]]


def _emitter() -> tuple[Emitted, Callable[[Any, str, Mapping[str, Any]], Awaitable[None]]]:
    events: Emitted = []

    async def emit(owner: Any, run: str, body: Mapping[str, Any]) -> None:
        events.append((owner, run, dict(body)))

    return events, emit


def test_a_report_is_an_event_of_the_owner_with_the_area_s_own_facts(world: World, spool: Path) -> None:
    """The controller names the head, the check and its state; start, end, duration, exit code, counts and the log
    come from the area's own record of the check - never the command or a line of its output."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    events, emit = _emitter()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> str:
        assert await area.handle("report", report()) == {}
        check_id = str((await area.handle("check", request()))["check_id"])
        while area.checks[check_id].started is None:
            await asyncio.sleep(0)
        await area.handle("report", report("running", check_id=check_id))
        await _ended(area, check_id)
        await area.handle("report", report("passed", check_id=check_id))
        return check_id

    check_id = _run(world, body, spool=spool, emit=emit)
    assert [(owner, run) for owner, run, _event in events] == [(owner_of(OWNER), RUN)] * 3
    held, running, passed = (event for _who, _ref, event in events)
    assert held == {
        "repo": REPO,
        "number": 7,
        "sha": SHA,
        "check": "unit",
        "state": "held",
        "reason": None,
        "check_id": None,
        "job_id": None,
        "queued_at": QUEUED,
        "started_at": None,
        "ended_at": None,
        "duration_ms": None,
        "exit_code": None,
        "summary": None,
        "log": None,
    }
    assert (running["check_id"], running["ended_at"], running["log"], running["exit_code"]) == (
        check_id,
        None,
        None,
        None,
    )
    # a check without a failure tail names none: the field is left out, as an event of an earlier runner
    assert "tail" not in running
    assert "tail" not in passed  # a check that passed keeps no tail (owner decision of 2026-12-16)
    assert TIME.fullmatch(running["started_at"])
    assert passed["check_id"] == check_id
    assert passed["job_id"] is not None
    assert passed["job_id"].startswith("j-")  # the job of the output the log reference names
    assert running["job_id"] is None  # no log reference yet
    assert running["duration_ms"] is None  # no duration while it runs (not repeated, so it would stay at its start)
    assert (passed["exit_code"], passed["log"]) == (0, LOG)
    assert passed["summary"] == {"passed": 3, "failed": 0, "skipped": None, "errors": None}
    assert passed["started_at"] == running["started_at"]
    assert TIME.fullmatch(passed["ended_at"])
    assert passed["ended_at"] >= passed["started_at"]
    assert isinstance(passed["duration_ms"], int)
    contracts = Contracts.load()
    for _who, _ref, event in events:
        contracts.validate("events/ci.check.json", event)
    text = repr(events)
    assert PASSING not in text
    assert "collected" not in text
    assert any(line.startswith(f"runner.ci reported run={RUN} state=passed") for line in world.logs)


FAILING_TAIL = (
    b"x" * 40000
    + b"\nFAIL src/example.spec.ts\nexport GITHUB_TOKEN=ghp_"
    + b"a" * 36
    + b"\nTests: 1 failed, 41 passed, 42 total\n"
)


def test_a_red_check_reports_its_masked_failure_tail_and_nothing_more(world: World, spool: Path) -> None:
    """ADR-080, clarification of 2026-12-16: a check that failed carries the last 8 KiB of its output, secrets masked,
    in its `ci.check` event - never in the controller's answer, never more than `TAIL_BYTES`."""
    world.scripts[PASSING] = (FAILING_TAIL, "exited", 1)
    events, emit = _emitter()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> Mapping[str, Any]:
        check_id = str((await area.handle("check", request()))["check_id"])
        await _ended(area, check_id)
        await area.handle("report", report("failed", check_id=check_id))
        return await area.handle("result", {"check_id": check_id})

    answer = _run(world, body, spool=spool, emit=emit)
    assert "tail" not in answer  # the controller never gets output
    [(_who, _ref, failed)] = events
    assert (failed["state"], failed["exit_code"]) == ("failed", 1)
    tail = failed["tail"]
    assert isinstance(tail, str)
    assert len(tail.encode()) == TAIL_BYTES
    assert tail.endswith("Tests: 1 failed, 41 passed, 42 total\n")
    assert "export GITHUB_TOKEN=[masked]\n" in tail  # masked once, not `[masked]]`
    assert "ghp_" not in tail
    Contracts.load().validate("events/ci.check.json", failed)


def test_a_final_report_waits_until_the_area_has_ended_the_check(world: World, spool: Path) -> None:
    """`result` answers the final state while the area still reads the summary: a final report then is `not_ready`,
    and the one after the area ended the check carries the counts and the log reference."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    events, emit = _emitter()
    release = asyncio.Event()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        original = area.workvms.deps.shell_for

        def shell_for(vm: Any) -> Any:
            call = original(vm)

            async def wrapped(argv: Any, **kwargs: Any) -> Any:
                if argv[3] == "wait" and argv[6] != "0":  # the read of the summary (a poll asks no bytes): held
                    await release.wait()
                return await call(argv, **kwargs)

            return wrapped

        area.workvms.deps.shell_for = shell_for
        check_id = str((await area.handle("check", request()))["check_id"])
        while (await area.handle("result", {"check_id": check_id}))["state"] != "passed":
            await asyncio.sleep(0)
        with pytest.raises(LinkRefused, match=NOT_READY):
            await area.handle("report", report("passed", check_id=check_id))
        release.set()
        await _ended(area, check_id)
        await area.handle("report", report("passed", check_id=check_id))

    _run(world, body, spool=spool, emit=emit)
    [(_who, _ref, passed)] = events
    assert (passed["state"], passed["log"]) == ("passed", LOG)
    assert passed["job_id"] is not None


def test_a_report_without_the_area_s_record_has_no_facts_and_a_closed_reason(world: World, spool: Path) -> None:
    events, emit = _emitter()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        # a check the runner no longer knows (restart): reported without its facts
        await area.handle("report", report("error", reason="runner_restarted", check_id="ck-000000000000"))
        # a reason off the closed list is `other`; a superseded check that never ran ends now
        await area.handle("report", report("error", reason="request_invalid"))
        await area.handle("report", report("superseded", reason="superseded"))

    _run(world, body, spool=spool, emit=emit)
    lost, other, superseded = (event for _who, _ref, event in events)
    assert (lost["check_id"], lost["job_id"], lost["started_at"], lost["duration_ms"], lost["log"]) == (None,) * 5
    assert lost["reason"] == "runner_restarted"
    assert TIME.fullmatch(lost["ended_at"])
    assert other["reason"] == "other"
    assert (superseded["state"], superseded["reason"]) == ("superseded", "superseded")
    assert TIME.fullmatch(superseded["ended_at"])


def test_a_report_never_names_a_check_of_another_task_or_name(world: World, spool: Path) -> None:
    events, emit = _emitter()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        check_id = str((await area.handle("check", request()))["check_id"])
        other = {**OWNER, "task_id": "0193000c-0000-7000-8000-0000000000e3"}
        for bad in (
            report("running", check_id=check_id, check="lint"),
            report("running", check_id=check_id, owner=other),
        ):
            with pytest.raises(LinkRefused, match="request_invalid"):
                await area.handle("report", bad)

    _run(world, body, spool=spool, emit=emit)
    assert events == []


@pytest.mark.parametrize(
    "bad",
    [
        {"run": "not-a-uuid"},
        {"run": 5},
        {"head": "x"},
        {"head": {"repo": "no-slash", "number": 7, "sha": SHA}},
        {"head": {"repo": REPO, "number": 0, "sha": SHA}},
        {"head": {"repo": REPO, "number": True, "sha": SHA}},
        {"head": {"repo": REPO, "number": 7, "sha": "abc"}},
        {"check": "Bad Name"},
        {"check": 5},
        {"state": "green"},
        {"reason": "Not A Code"},
        {"reason": 5},
        {"check_id": "x"},
        {"check_id": 5},
        {"queued_at": "yesterday"},
        {"queued_at": None},
        {"owner": {"task_id": "x"}},
    ],
)
def test_a_report_that_does_not_fit_is_refused(world: World, spool: Path, bad: dict[str, Any]) -> None:
    events, emit = _emitter()

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="request_invalid"):
            await area.handle("report", report(**bad))

    _run(world, body, spool=spool, emit=emit)
    assert events == []


def test_without_an_event_writer_reports_are_unavailable(world: World) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="checks_unavailable"):
            await area.handle("report", report())

    _run(world, body)


# -- image builds (ADR-865) ----------------------------------------------------------------------------------------

BUILT = b"an OCI archive" * 100


def build_request(key: str | None = None, **changes: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "repo": REPO,
        "branch": "develop",
        "sha": SHA,
        "cpus": 8,
        "timeout_seconds": 1800,
        "max_bytes": 1024**2,
    }
    spec.update(changes)
    return {
        "owner": FIXED_OWNER,
        "key": key or f"{REPO}/build/develop@{SHA}",
        "archive": ARCHIVE,
        "build": spec,
    }


@pytest.fixture
def images(tmp_path: Path) -> Path:
    path = tmp_path / "images"
    path.mkdir()
    return path


def test_a_build_runs_the_platforms_command_and_hands_its_archive_to_the_controller(
    world: World, spool: Path, images: Path
) -> None:
    world.scripts[build_command(SHA)] = (b"#1 DONE\n", "exited", 0)
    world.built = BUILT

    async def body(area: Area, audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        check_id = (await area.handle("build", build_request()))["check_id"]
        assert (await area.handle("result", {"check_id": check_id}))["image"] is None  # not final yet
        again = await area.handle("build", build_request())  # a restarted controller joins it
        assert again == {"check_id": check_id, "cpus": 8}  # the answer names the cores the build's VM gets
        answer = await _ended(area, check_id)
        assert await records.delete_reason(area.db, answer["workvm_id"]) == "ci_ended"
        return answer

    answer = _run(world, body, spool=spool, images=images)
    assert answer["state"] == "passed"
    name = answer["image"]["name"]
    path = images / name
    assert answer["image"] == {"name": name, "bytes": len(BUILT), "sha256": hashlib.sha256(BUILT).hexdigest()}
    assert path.read_bytes() == BUILT
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    started = world.started[-1]
    assert (started["command"], started["cwd"], started["timeout"]) == (build_command(SHA), "/workspace", "1800")
    assert started["env"] == {}  # no credential, no head: the command is the platform's
    assert [call for _vm, call in world.shell_calls if call.startswith("copy")] == [f"copy {IMAGE_PATH}"]
    assert any(line.startswith("runner.ci build_started") for line in world.logs)


@pytest.mark.parametrize(
    ("built", "reason"),
    [
        (b"x" * (1024**2 + 1), "image_too_large"),
        (None, "image_missing"),
        (ShellResult(255, b"", False), "image_missing"),
    ],
)
def test_an_archive_that_is_too_large_or_missing_ends_the_build_error(
    world: World, spool: Path, images: Path, built: Any, reason: str
) -> None:
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.built = built

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        return await _ended(area, (await area.handle("build", build_request()))["check_id"])

    answer = _run(world, body, spool=spool, images=images)
    assert (answer["state"], answer["reason"], answer["image"]) == ("error", reason, None)
    assert list(images.iterdir()) == []  # the partial file is gone
    assert any("image_refused" in line and reason in line for line in world.logs)


def test_a_build_whose_images_directory_is_gone_or_whose_command_fails(
    world: World, spool: Path, tmp_path: Path
) -> None:
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.scripts[build_command("b" * 40)] = (b"error: no Dockerfile\n", "exited", 1)
    world.built = BUILT

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        first = await _ended(area, (await area.handle("build", build_request()))["check_id"])
        failed = await area.handle("build", build_request(key=f"{REPO}/build/develop@{'b' * 40}", sha="b" * 40))
        return [first, await _ended(area, failed["check_id"])]

    first, failed = _run(world, body, spool=spool, images=tmp_path / "missing")
    assert (first["state"], first["reason"]) == ("error", "image_missing")
    assert (failed["state"], failed["exit_code"], failed["image"]) == ("failed", 1, None)
    assert sum(call.startswith("copy") for _vm, call in world.shell_calls) == 0  # nothing to copy of a failed build


def test_a_link_swapped_into_the_images_during_the_copy_is_never_written_through(
    world: World, spool: Path, images: Path, tmp_path: Path
) -> None:
    """`images` is writable by the controller's group: a link put in place of the archive while it is copied does not
    make the runner write or read another file - the copy and the digest go through the file it created."""
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.built = BUILT
    victim = tmp_path / "victim"
    victim.write_bytes(b"not the runner's to write")

    async def swap() -> None:
        (made,) = list(images.iterdir())
        made.unlink()
        made.symlink_to(victim)

    world.on_copy = swap

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        return await _ended(area, (await area.handle("build", build_request()))["check_id"])

    answer = _run(world, body, spool=spool, images=images)
    assert victim.read_bytes() == b"not the runner's to write"
    assert answer["image"]["sha256"] == hashlib.sha256(BUILT).hexdigest()  # what was copied, not what the name shows
    assert answer["image"]["bytes"] == len(BUILT)


def test_a_build_cancelled_while_its_archive_is_copied_leaves_no_file(world: World, spool: Path, images: Path) -> None:
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.built = BUILT
    copying = asyncio.Event()

    async def hang() -> None:
        copying.set()
        await asyncio.Event().wait()

    world.on_copy = hang

    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> dict[str, Any]:
        check_id = (await area.handle("build", build_request()))["check_id"]
        await copying.wait()
        found = area.checks[check_id]
        assert found.task is not None
        found.task.cancel()
        return await _ended(area, check_id)

    answer = _run(world, body, spool=spool, images=images)
    assert (answer["state"], answer["reason"], answer["image"]) == ("cancelled", "stopped", None)
    assert list(images.iterdir()) == []


@pytest.mark.parametrize(
    "bad",
    [
        {**build_request(), "build": "x"},
        build_request(repo="no-slash"),
        build_request(branch="a b"),
        build_request(branch=5),
        build_request(sha="a" * 64),
        build_request(sha=None),
        build_request(timeout_seconds=True),
        build_request(timeout_seconds="60"),
        build_request(timeout_seconds=59),
        build_request(max_bytes=True),
        build_request(max_bytes="1"),
        build_request(max_bytes=1024),
        {**build_request(), "archive": "../x.tar.gz"},
        {**build_request(), "archive": None},
        {**build_request(), "key": "a b"},
        {**build_request(), "key": None},
        {**build_request(), "owner": None},
    ],
)
def test_a_build_request_that_does_not_fit_is_refused(world: World, spool: Path, images: Path, bad: Any) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="request_invalid"):
            await area.handle("build", bad)
        assert area.checks == {}

    _run(world, body, spool=spool, images=images)


@pytest.mark.parametrize("cpus", [None, 0, 13, True, "8"])
def test_a_build_without_its_cores_is_refused_vm_size_invalid(
    world: World, spool: Path, images: Path, cpus: object
) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        for bad in (build_request(cpus=cpus), build_request(size="large")):  # `size` next to `cpus`: refused as well
            with pytest.raises(LinkRefused, match="vm_size_invalid"):
                await area.handle("build", bad)
        assert area.checks == {}

    _run(world, body, spool=spool, images=images)


def test_builds_need_the_spool_the_images_and_the_archive(world: World, spool: Path, images: Path) -> None:
    async def body(area: Area, _audits: list[Mapping[str, Any]]) -> None:
        with pytest.raises(LinkRefused, match="builds_unavailable"):
            await area.handle("build", build_request())
        area.images, area.spool = images, None
        with pytest.raises(LinkRefused, match="builds_unavailable"):
            await area.handle("build", build_request())
        area.spool = spool
        with pytest.raises(LinkRefused, match="archive_missing"):
            await area.handle("build", {**build_request(), "archive": "missing.tar.gz"})
        assert area.checks == {}

    _run(world, body, spool=spool)


# -- central image builds (ADR-538 section 4c point 3) ---------------------------------------------------------------

BUILD_ID = "01a27e33-0000-7000-8000-0000000000b1"


def central_order(**changes: Any) -> dict[str, Any]:
    """An order of `central_builds` of the device state, as the hub names it (`store.device_orders`)."""
    order: dict[str, Any] = {
        "build_id": BUILD_ID,
        "executor": "01a27e33-0000-7000-8000-0000000000c1",
        "channel": "https://executor.test:8443",
        **FIXED_OWNER,
        "cpus": 8,
        "timeout_seconds": 1800,
        "max_bytes": 1024**2,
        "head": SHA,
        "placement": 1,
        "state": "building",
    }
    order.update(changes)
    return order


async def _metered(workvms: WorkVms) -> list[Any]:
    async with workvms.deps.db.connection() as conn:
        return await work_vms(SimpleNamespace(config=SimpleNamespace(vm_class="M6")), conn)


async def _unexpected_poll(_body: Mapping[str, Any]) -> str:
    raise AssertionError("The signed build order has already placed this VM")


def _central(
    world: World, spool: Path, order: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch, held: list[Any] | None = None
) -> Any:
    """`central_build.build` of `order` from its head file in the spool, with the world's work VMs (put into `held`)."""
    head = spool / f"{order['build_id']}.head"
    head.write_bytes(head_archive())
    context = SimpleNamespace(log=io.StringIO())

    async def main(workvms: WorkVms) -> Any:
        if held is not None:
            held.append(workvms)

        workvms.deps.start_request = _unexpected_poll
        monkeypatch.setattr(central_build, "workvms_for", lambda found: workvms)
        built = await buildseams.run_build(context, order, head)
        return built, context.log.getvalue(), await _metered(workvms)

    return world.run(main)


def test_a_central_build_runs_from_the_head_file_and_leaves_the_image_for_the_upload(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.scripts[build_command(SHA)] = (b"#1 DONE\n", "exited", 0)
    world.built = BUILT
    built, log, _metered = _central(world, spool, central_order(), monkeypatch)
    image = spool / f"{BUILD_ID}.image"
    assert built == central_build.Built(
        "built", image, len(BUILT), hashlib.sha256(BUILT).hexdigest(), workvm_id=built.workvm_id
    )
    assert image.read_bytes() == BUILT
    assert stat.S_IMODE(image.stat().st_mode) == 0o640
    started = world.started[-1]
    assert (started["command"], started["cwd"], started["timeout"]) == (build_command(SHA), "/workspace", "1800")
    assert started["env"] == {}  # no credential and no repository: the platform's command only
    assert "runner.ci central_build_started" in log
    assert f"task_id={FIXED_TASK}" in log


def test_a_central_build_of_an_external_rule_runs_the_external_command(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's order of an external image rule (`kind` `external`) runs that rule's fixed command, never the root
    `Dockerfile`'s (ADR-538 section 4c, amendment of #1632)."""

    world.scripts[external_command(SHA)] = (b"#1 DONE\n", "exited", 0)
    world.built = BUILT
    built, _log, _metered = _central(world, spool, central_order(kind="external"), monkeypatch)
    assert built.outcome == "built"
    assert world.started[-1]["command"] == external_command(SHA)


def test_a_central_build_vm_belongs_to_the_fixed_task_and_its_session(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the build runs, its CI VM is metered to the fixed task's main session the order names (ADR-865 section 2)
    and admitted as a VM of that task's organization."""
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.built = BUILT
    held: list[WorkVms] = []
    metered: list[Any] = []
    rows: list[tuple[str, str, str]] = []

    async def copying() -> None:
        metered.extend(await _metered(held[0]))
        rows.extend((row.task_id, row.org_id, row.scope) for row in await records.live(held[0].deps.db))

    world.on_copy = copying
    built, _log, after = _central(world, spool, central_order(), monkeypatch, held)
    assert built.outcome == "built"
    assert [vm.sessions for vm in metered if vm.vm_kind == "ci"] == [(FIXED_SESSION,)]
    assert rows == [(FIXED_TASK, ORG, "ci")]
    assert [vm for vm in after if vm.vm_kind == "ci"] == []  # the VM is gone after the build


@pytest.mark.parametrize(
    ("script", "image", "reason"),
    [
        ((b"error: no Dockerfile\n", "exited", 1), BUILT, "exit"),
        ((b"", "timed_out", None), BUILT, "timeout"),
        ((b"", "exited", 0), b"x" * (1024**2 + 1), "oversized"),
        ((b"", "exited", 0), None, "error"),
        ((b"", "killed", 137), BUILT, "error"),
    ],
)
def test_a_central_build_that_ends_without_its_image_reports_its_reason(  # noqa: PLR0917 - fixtures and the case
    world: World,
    spool: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: tuple[bytes, str, int | None],
    image: bytes | None,
    reason: str,
) -> None:
    world.scripts[build_command(SHA)] = script
    world.built = image
    built, _log, _metered = _central(world, spool, central_order(), monkeypatch)
    assert (built.outcome, built.reason, built.path) == ("failed", reason, None)
    assert not (spool / f"{BUILD_ID}.image").exists()  # no partial archive for the upload


def test_a_central_build_of_an_organization_without_credit_ends_error(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.exhausted.add(ORG)  # the credit check when the VM is asked for
    built, log, _metered = _central(world, spool, central_order(), monkeypatch)
    assert (built.outcome, built.reason, built.workvm_id) == ("failed", "error", None)  # never `refused`: no device
    assert "code=credit_exhausted" in log  # of the organization would admit it (ADR-1774 section 1.4, fail closed)


def test_a_device_without_room_refuses_the_vm_before_it_exists(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1774 section 1.4: the one physical check of a VM the hub placed finds no room - no VM, no job, the command
    never ran - and only that refusal is `refused` (`central_build.refused_before_start`)."""
    world.scripts[build_command(SHA)] = (b"#1 DONE\n", "exited", 0)
    world.built = BUILT
    world.free_mib = 0  # the device's RAM is taken
    built, log, after = _central(world, spool, central_order(), monkeypatch)
    assert (built.outcome, built.reason, built.workvm_id) == ("failed", central_build.REFUSED, None)
    assert world.started == []  # no command ran
    assert [vm for vm in after if vm.vm_kind == "ci"] == []
    assert "code=placed_refused" in log
    assert not (spool / f"{BUILD_ID}.image").exists()


def test_one_device_and_two_devices_build_the_same_image(
    world: World, tmp_path: Path, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The comparison of ADR-1774 section 6 at the device: the build on the only device with room, and the same order
    first refused by a device without room (A) and then built by a device with room (B), give the same image archive,
    the same command once and the same reason-free result; A ran nothing."""
    world.scripts[build_command(SHA)] = (b"#1 DONE\n", "exited", 0)
    world.built = BUILT
    alone, _log, _after = _central(world, spool, central_order(), monkeypatch)
    once = list(world.started)
    world.started.clear()
    refusing = World(dsn=world.dsn, tmp=tmp_path / "a")
    (tmp_path / "a").mkdir()
    refusing.free_mib = 0
    refused, _log, _after = _central(refusing, spool, central_order(), monkeypatch)
    assert (refused.reason, refusing.started) == (central_build.REFUSED, [])
    moved, _log, _after = _central(world, spool, central_order(placement=2), monkeypatch)
    assert (moved.outcome, moved.size, moved.sha256) == (alone.outcome, alone.size, alone.sha256)
    assert [(item["command"], item["cwd"], item["env"]) for item in world.started] == [
        (item["command"], item["cwd"], item["env"]) for item in once
    ]


def test_a_cancelled_central_build_deletes_its_vm_and_leaves_no_image(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub no longer orders the build (or the daemon stops) while its archive is copied: the cancel reaches the
    build's task, whose end deletes the VM before the cancel goes on, and no partial image is left for an upload. The
    cancel names the VM the build had, for the `ci.job` row `withdrawn` of `carry`."""
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.built = BUILT
    copying = asyncio.Event()

    async def hang() -> None:
        copying.set()
        await asyncio.Event().wait()

    world.on_copy = hang
    head = spool / f"{BUILD_ID}.head"
    head.write_bytes(head_archive())
    withdrawn: list[str | None] = []

    async def main(workvms: WorkVms) -> list[Any]:
        workvms.deps.start_request = _unexpected_poll
        monkeypatch.setattr(central_build, "workvms_for", lambda found: workvms)
        running = asyncio.ensure_future(central_build.build(SimpleNamespace(log=io.StringIO()), central_order(), head))
        await copying.wait()
        built = [vm.id for vm in await records.live(workvms.deps.db) if vm.scope == "ci"]
        running.cancel()
        with pytest.raises(central_build.Withdrawn) as ended:
            await running
        withdrawn.extend([ended.value.workvm_id, *built])
        return [vm for vm in await records.live(workvms.deps.db) if vm.scope == "ci"]

    assert world.run(main) == []  # the VM was deleted before the cancel went on
    assert not (spool / f"{BUILD_ID}.image").exists()
    assert withdrawn[0] is not None
    assert withdrawn[0] == withdrawn[1]  # the VM the build had


def test_a_former_attempts_image_is_replaced_and_a_device_without_work_vms_fails(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.scripts[build_command(SHA)] = (b"", "exited", 0)
    world.built = BUILT
    (spool / f"{BUILD_ID}.image").write_bytes(b"a former attempt")
    built, _log, _metered = _central(world, spool, central_order(), monkeypatch)
    assert (built.outcome, (spool / f"{BUILD_ID}.image").read_bytes()) == ("built", BUILT)

    monkeypatch.setattr(central_build, "workvms_for", lambda context: None)
    head = spool / "h.head"
    alone = asyncio.run(central_build.build(SimpleNamespace(log=io.StringIO()), central_order(), head))
    assert (alone.outcome, alone.reason) == ("failed", "refused")  # the hub takes the next device
