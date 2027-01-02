"""U-RUN-login (ADR-100 section 3, owner decision of 2027-01-02): a login's browser runs in an ordinary work VM of this
device, through the login's own code (`requests._automate`) over the real work VM manager with its fake Lima and helper.

However the login ends - done, failed, cancelled by its request's end or by the daemon - its VM is deleted, and nothing
of it stays behind: no address, code or password in the runner's log, no job in the VM whose output anybody could read,
no event. A check for humans offers the VM's own screen to the owner; no test answers one."""

from __future__ import annotations

import asyncio
import dataclasses
import io
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_cli.account_login import Mailbox
from agent_runner.central import role
from agent_runner.login import automation, container, memory, requests
from agent_runner.login.automation import AutomationFailed, Plan
from agent_runner.login.pages import parse
from agent_runner.login.relay import LoginOptions
from agent_runner.login.sandbox import SandboxError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.vnc.screens import screens_for
from agent_runner.workvm.manager import WorkVms

from ..workvm.kit import World
from .conftest import FAST, Login, Provider, Run, mailbox_body, run_request

LOGIN = "0193000a-0000-7000-8000-0000000000f2"
URL = "https://auth.example.test/authorize?state=state-of-the-login"
CODE = "code-of-the-login"
PASSWORD = "mailbox-password"  # not a secret: nothing checks it here
PLAN = Plan(Mailbox(host="imap.example.test", user="box@example.test", password=PASSWORD, port=993), "box@example.test")


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


class Flow:
    """What the login reads of its request."""

    def __init__(self) -> None:
        self.id = LOGIN
        self.user = "alice"
        self.context = SimpleNamespace(log=io.StringIO(), config=SimpleNamespace(login_sandbox="vm"))
        self.answers: list[dict[str, Any]] = []

    async def respond(self, body: dict[str, Any], **_options: Any) -> None:
        self.answers.append(body)

    async def picture(self, _body: dict[str, Any], *, frame: int) -> None:
        raise AssertionError("no picture goes out here")

    def remaining(self) -> float:
        return 900.0


Pages = Callable[[Any], Awaitable[str]]


def automate(
    world: World, monkeypatch: pytest.MonkeyPatch, flow: Flow, pages: Pages, *, cancel: bool = False, vnc: bool = False
) -> BaseException | str:
    """The login with `pages` as its page automation, which gets the keywords of `automation.authorize`."""

    async def authorize(url: str, plan: Plan, **given: Any) -> str:
        assert (url, plan) == (URL, PLAN)
        await given["sandbox"].goto(url)
        await given["sandbox"].type("#password", PASSWORD)
        await given["sandbox"].type("#code", CODE)
        return await pages(given)

    async def body(vms: WorkVms) -> BaseException | str:
        vms.deps.default_cpus = lambda: 1
        obtain = vms.obtain_login

        async def obtained(request_id: str, *, patience: float) -> Any:
            assert patience == 300.0  # the request's 15 minutes less the time of a sign-in mail
            return await obtain(request_id, patience=patience)

        monkeypatch.setattr(vms, "obtain_login", obtained)
        monkeypatch.setattr(requests, "workvms_for", lambda _context: vms)
        task = asyncio.create_task(
            requests._automate(flow, URL, PLAN, LoginOptions(), world.tmp, extended=True, vnc=vnc)  # type: ignore[arg-type]
        )
        if cancel:
            while len(world.browser.requests) < 3 and not task.done():
                await asyncio.sleep(0.01)
            task.cancel()
        [outcome] = await asyncio.gather(task, return_exceptions=True)
        return outcome

    monkeypatch.setattr(automation, "authorize", authorize)
    return world.run(body)


def nothing_left(world: World, flow: Flow) -> None:
    """The VM is deleted, and the runner keeps nothing of what was typed into it."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        kept = conn.execute("SELECT state, scope, session_id::text, delete_reason FROM runner.workvm").fetchall()
        everything = str(conn.execute("SELECT * FROM runner.workvm").fetchall())
    assert kept == [("deleted", "login", LOGIN, "login_ended")]
    assert world.instances == {}
    assert (world.started, world.events) == ([], [])  # no job of the VM, no event of it
    told = "\n".join([*world.logs, flow.context.log.getvalue(), everything, str(flow.answers)])
    for secret in (URL, "state-of-the-login", CODE, PASSWORD):
        assert secret not in told


@pytest.mark.parametrize("end", ["done", "failed", "broken", "cancelled"])
def test_the_work_vm_of_a_login_goes_with_it_however_it_ends(
    world: World, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    async def pages(_given: Any) -> str:
        if end == "failed":
            raise AutomationFailed("unknown_page")
        if end == "broken":
            raise SandboxError("action_failed")
        if end == "cancelled":
            await asyncio.Event().wait()
        return CODE

    flow = Flow()
    outcome = automate(world, monkeypatch, flow, pages, cancel=end == "cancelled")
    wanted = {"failed": AutomationFailed, "broken": SandboxError, "cancelled": asyncio.CancelledError}
    assert outcome == CODE if end == "done" else isinstance(outcome, wanted[end])
    assert len({vm for vm, _request in world.browser.requests}) == 1  # one VM drove the whole login
    nothing_left(world, flow)


def test_a_login_on_a_device_without_free_memory_stands_in_the_queue_of_the_work_vms(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No place and no memory bound of the logins comes before that queue (rule E-110): the login stands there like
    every other start and goes on as soon as the device has room."""
    monkeypatch.setattr(memory, "available_mib", lambda: 0)
    world.settings = dataclasses.replace(world.settings, queue_seconds=900)
    world.free_mib = 0
    looks: list[int] = []

    def look(found: World) -> None:
        looks.append(len(found.instances))
        if len(looks) == 3:
            found.free_mib = 1_000_000

    async def pages(_given: Any) -> str:
        return CODE

    world.on_sleep = look
    flow = Flow()
    assert automate(world, monkeypatch, flow, pages) == CODE
    assert looks == [0, 0, 0]
    assert any("runner.workvm admission_wait" in line and "reason=memory" in line for line in world.logs)
    nothing_left(world, flow)


def test_a_login_asks_the_hub_for_no_place_and_gets_the_link_when_no_work_vm_comes(
    store_dsn: str,
    tmp_path: Path,
    doubles: Callable[..., Login],
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A whole login of either program, on a host without free memory and with a hub that would give no place: it asks
    the queue of the work VMs at once, for the time its request leaves beside a sign-in mail, and then falls back."""
    monkeypatch.setattr(memory, "available_mib", lambda: 0)
    login = doubles()
    asked: list[tuple[str, float]] = []

    class Full:
        """A device whose work VMs are all in use."""

        async def obtain_login(self, request_id: str, *, patience: float) -> Any:
            asked.append((request_id, patience))
            raise OperationFailed("timeout", retryable=True)

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(1)
        assert bodies == [provider.asked(bodies[0], automation="failed", reason="no_sandbox")]
        [(request_id, patience)] = asked
        assert request_id == run.root
        assert 0 <= 900 - FAST.mail_wait - patience < 60
        assert run.env.hub.place_reports == []
        await provider.by_hand(run, login, bodies[0])
        assert run.env.hub.place_reports == []

    monkeypatch.setattr(requests, "workvms_for", lambda _context: Full())
    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        provider.root(mode="automatic", extended=True),
        check,
        **provider.primary(login),
        automation=True,
        records={"mailbox": mailbox_body(login)},
        config={"login_sandbox": "vm"},
        before=lambda env: setattr(env.hub, "places", lambda _body: (404, {"error": "not_found"})),
    )


@pytest.mark.parametrize("executor", ["container-host", "certified"])
def test_a_central_executor_starts_no_browser_for_a_login_it_gets_all_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, executor: str
) -> None:
    """A login an older hub sends, or one that waited while the executor was updated: neither a login container nor a
    work VM starts, and the login falls back to the link for the person's own browser."""

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no login's browser starts on a central executor")

    monkeypatch.setattr(container, "start", never)
    monkeypatch.setattr(requests, "workvms_for", never)
    flow = Flow()
    if executor == "container-host":
        flow.context.config = SimpleNamespace(login_sandbox="container", login_container_image="sha256:" + "0" * 64)
    else:
        monkeypatch.setattr(role, "current", lambda context: context is flow.context)
    run = requests._automate(flow, URL, PLAN, LoginOptions(), tmp_path, extended=True)  # type: ignore[arg-type]
    with pytest.raises(AutomationFailed) as failed:
        asyncio.run(run)
    assert failed.value.reason == "no_sandbox"
    assert flow.answers == []


def test_a_check_for_humans_offers_the_screen_of_the_work_vm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The check opens the native screen (`workvm-vnc`) of the very VM the login runs in to the login's owner, as the
    takeover of a session's browser does, and takes the offer back with its end. Nothing answers the check."""
    offered: list[Any] = []
    flow = Flow()

    async def pages(given: Any) -> str:
        check = given["human"]

        async def wait(sandbox: Any, _page: Any, offer: Any) -> None:
            found: Any = screens_for(flow.context).find("login", LOGIN, "alice")
            assert found is offer
            offered.append((offer.kind, offer.target, offer.owner, offer.screen is sandbox.screen))
            raise AutomationFailed("human_check")  # nobody came

        monkeypatch.setattr(check, "wait", wait)
        await check(given["sandbox"], parse('{"kind": "challenge"}'))
        raise AssertionError("the check was given up")

    outcome = automate(world, monkeypatch, flow, pages, vnc=True)
    assert isinstance(outcome, AutomationFailed)
    assert flow.answers == [{"step": "needs_human", "vnc_available": True}]
    assert offered == [("login", LOGIN, "alice", True)]
    assert screens_for(flow.context).find("login", LOGIN, "alice") is None
    nothing_left(world, flow)
