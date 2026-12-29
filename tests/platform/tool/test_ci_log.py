"""`task ci-log` (`agent_platform.cilog`; ADR-889, amendment of 2026-12-29): the full log of a platform CI check, page
by page, from the device that ran it, against a hub double that hands the sealed pages on."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import cilog
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, Request, User
from .seeding import assign_device, new_task
from .test_task_ci import body

JOB = "j-0000000000a1"
CHECK = "ck-0000000000a1"
TEXT = "PASS a\nFAIL b\nERROR: coverage\n"


class Pages:
    """`GET /v1/workgroups/{wg}/ci-logs/{job}` with pages of `size` bytes of `TEXT`; each is `asked` first."""

    def __init__(self, hub: HubFake, account: User, device: str, *, wg: str, task: str, size: int = 10) -> None:
        self.hub, self.account, self.device, self.wg, self.task, self.size = hub, account, device, wg, task, size
        self.seen: list[str] = []
        self.reads: dict[int, str] = {}
        self.state: str | None = None
        self.changes: dict[str, str] = {}
        hub.routes.append(("GET", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/ci-logs/(?P<job>j-[0-9a-f]{12})", self.route))

    def route(self, request: Request, _body: Any, wg: str, job: str) -> tuple[int, Any]:
        offset = int(request.query.get("offset", "0"))
        self.seen.append(f"{job}:{offset}")
        org = self.hub.org_of_wg(wg)
        read = self.reads.get(offset)
        answer: dict[str, Any] = {"id": read or uuid7(), "org_id": org, "sealed": None}
        if self.state is not None or read is None:
            self.reads[offset] = answer["id"]
            return 200, {**answer, "state": self.state or "asked"}
        text = TEXT[offset : offset + self.size]
        end = offset + len(text)
        page = {
            "job_id": job,
            "offset": offset,
            "next_offset": end if end < len(TEXT) else None,
            "size": len(TEXT),
            "missing": 0,
            "text": text,
        }
        place = {"wg": self.wg, "task": self.task, "ref": read, **self.changes}
        sealed = device_event(self.hub, self.account, self.device, "ci.log", page, **place)["event"]
        return 200, {**answer, "state": "ready", "sealed": sealed}


@pytest.fixture
def pages(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> Pages:
    monkeypatch.setattr(cilog, "STEP_S", 0.0)
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    found = body("coverage", "failed", check_id=CHECK)
    device_event(hub, account, device, "ci.check", found, wg=wg, task=task, session=session, ref=uuid7())
    return Pages(hub, account, device, wg=wg, task=task)


def test_the_log_is_read_by_page_or_whole(tool: Tool, pages: Pages) -> None:
    code, first = tool.run("task", "ci-log", "--task", pages.task, "--job", CHECK)
    assert code == 0, first
    assert (first["state"], first["job_id"], first["text"], first["next_offset"]) == ("ready", JOB, TEXT[:10], 10)
    assert pages.seen == [f"{JOB}:0", f"{JOB}:0"]  # asked, then ready
    second = tool.run("task", "ci-log", "--task", pages.task, "--job", JOB, "--offset", "10")[1]
    assert (second["offset"], second["text"]) == (10, TEXT[10:20])
    whole = tool.run("task", "ci-log", "--task", pages.task, "--job", JOB, "--all")[1]
    assert (whole["text"], whole["next_offset"], whole["size"]) == (TEXT, None, len(TEXT))


@pytest.mark.parametrize(
    ("state", "shown"), [("not_kept", "not_kept"), ("no_answer", "no_answer"), ("asked", "no_answer")]
)
def test_a_log_nobody_sends_names_its_state(
    tool: Tool, pages: Pages, monkeypatch: pytest.MonkeyPatch, state: str, shown: str
) -> None:
    monkeypatch.setattr(cilog, "WAIT_S", 0.05)
    pages.state = state
    code, found = tool.run("task", "ci-log", "--task", pages.task, "--job", JOB)
    assert (code, found["state"], "text" in found) == (0, shown, False), found


def test_a_page_of_another_task_or_read_is_refused(tool: Tool, pages: Pages) -> None:
    for changes in ({"task": uuid7()}, {"ref": uuid7()}):
        pages.changes = changes
        code, found = tool.run("task", "ci-log", "--task", pages.task, "--job", JOB)
        assert code != 0, changes
        assert "PASS" not in str(found), changes


def test_wrong_arguments_are_refused(tool: Tool, pages: Pages) -> None:
    for extra in (("--job", "x"), ("--job", "ck-0000000000ff"), ("--job", JOB, "--offset", "-1")):
        code, found = tool.run("task", "ci-log", "--task", pages.task, *extra)
        assert (code != 0, found["error"]) == (True, "invalid_argument"), extra
    assert pages.seen == []
