"""U-RUN-login (KOR-73, ADR-100): units of the login sandbox, the page recognition, the automation driver, the check
for humans and the code of the sign-in mail - with scripted sandboxes, follow-ups and IMAP connections."""

from __future__ import annotations

import asyncio
import base64
import builtins
import dataclasses
import imaplib
import json
import os
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli.account_login import DATE_SLACK_SECONDS, MAX_MESSAGE_BYTES, Mailbox
from agent_cli.store import StoreError
from agent_runner.login import automation, mailcode, pages, requests, sandbox
from agent_runner.login.automation import AutomationFailed, DeviceCode, Driver, Plan
from agent_runner.login.pages import Page
from agent_runner.login.relay import LoginOptions
from agent_runner.login.sandbox import HelperSandbox, Picture, ProcessSandbox, SandboxError
from agent_runner.requests.service import RequestClosed
from agent_runner.workvm.jobs import ShellResult

BOX = Mailbox(host="h", user="u", password="p", port=993)
FAST = LoginOptions(page_timeout=0.3, page_poll=0.01, mail_poll=0.01, mail_wait=1.0, verify_tick=0.01)
FAST = dataclasses.replace(FAST, verify_wait=0.3, verify_settle=0.0, mail_turn_hold=0.0)


def page(kind: str, **extra: Any) -> str:
    return json.dumps(
        {
            "kind": kind,
            "url": "https://x.example/",
            "view": [1280, 800],
            "code": None,
            "boxes": [],
            "marks": [],
            **extra,
        }
    )


# --- pages ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"kind": "nope"}),
        page("email", url=5),
        page("email", view=[1]),
        page("email", view=[0, 800]),
        page("email", view=[True, 800]),
        page("email", boxes="x"),
        page("email", boxes=[{"mark": "box-0", "kind": "terms", "required": True}]),
        page("email", boxes=[1]),
        page("email", marks=["Bad Mark"]),
        page("email", marks="email"),
    ],
)
def test_a_page_answer_out_of_form_is_unknown(text: str) -> None:
    assert pages.parse(text) == pages.UNKNOWN


def test_a_page_answer_is_read_with_its_boxes_marks_and_code() -> None:
    box = {"mark": "box-0", "kind": "age", "required": True, "checked": False}
    found = pages.parse(page("code", code="AB#CD", boxes=[box], marks=["submit"]))
    assert found == Page(
        "code",
        "https://x.example/",
        1280.0,
        800.0,
        "AB#CD",
        (pages.Box("box-0", "age", True, False),),
        frozenset({"submit"}),
    )
    assert pages.parse(page("code", code="a b")).code is None


# --- the helper sandbox (login VM) ---------------------------------------------------------------------------------


def answer(**changes: Any) -> bytes:
    body: dict[str, Any] = {
        "ok": True,
        "error": None,
        "notice": None,
        "url": "https://x.example/",
        "title": "t",
        "tab": 0,
        "tabs": [{"index": 0, "url": "https://x.example/", "title": "t", "active": True}],
        "snapshot": "",
        "masked": False,
        "result": None,
        "image": None,
        "file": None,
    }
    body.update(changes)
    return json.dumps(body).encode()


def test_the_helper_sandbox_sends_each_call_without_snapshot_and_reads_the_picture() -> None:
    sent: list[dict[str, Any]] = []
    jpeg = base64.b64encode(b"\xff\xd8jpeg").decode()
    replies = [
        answer(),
        answer(result='{"a":1}'),
        answer(),
        answer(),
        answer(),
        answer(image={"width": 960, "height": 600, "jpeg": jpeg}),
        answer(),
        answer(ok=False, error="no such element"),
        b"garbage",
        answer(image={"width": 960, "height": 600, "jpeg": "!!"}),
    ]
    released: list[bool] = []

    async def run(payload: bytes) -> ShellResult:
        sent.append(json.loads(payload))
        return ShellResult(0, replies.pop(0), False)

    async def release() -> None:
        released.append(True)

    async def main() -> None:
        box = HelperSandbox(run, release)
        await box.goto("https://x.example/")
        assert await box.evaluate("1") == '{"a":1}'
        assert await box.evaluate("2") == "null"
        await box.type("#a", "text")
        await box.click("#b")
        assert await box.picture() == Picture(960, 600, b"\xff\xd8jpeg")
        assert await box.picture() is None
        with pytest.raises(SandboxError, match="action_failed"):
            await box.click_at(1.0, 2.0)
        with pytest.raises(SandboxError, match="helper_invalid"):
            await box.goto("https://x.example/")
        with pytest.raises(SandboxError, match="helper_invalid"):
            await box.picture()  # a malformed picture
        await box.close()

    asyncio.run(main())
    assert [item["tool"] for item in sent] == [
        "browser_navigate",
        "browser_evaluate",
        "browser_evaluate",
        "browser_type",
        "browser_click",
        "browser_evaluate",
        "browser_evaluate",
        "browser_click",
        "browser_navigate",
        "browser_evaluate",
    ]
    assert all(item["arguments"]["snapshot"] is False for item in sent)
    # only the picture of a check for humans asks the helper for one (ADR-100 amendment of 2026-12-12)
    assert [index for index, item in enumerate(sent) if item.get("picture") is True] == [5, 6, 9]
    assert sent[7]["arguments"] == {"x": 1.0, "y": 2.0, "snapshot": False}
    assert released == [True]


class FakeWorkVms:
    def __init__(self, failure: str | None = None) -> None:
        self.failure = failure
        self.deleted: list[tuple[str, str]] = []
        self.calls: list[tuple[list[str], bytes]] = []
        self.deps = SimpleNamespace(shell_for=self.shell_for)

    async def obtain_login(self, request_id: str) -> Any:
        from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

        if self.failure is not None:
            raise OperationFailed(self.failure, message="none")
        return SimpleNamespace(id="wvm-0000000a", request=request_id)

    def shell_for(self, vm: Any) -> Callable[..., Any]:
        async def call(argv: list[str], *, stdin: bytes, timeout: float, limit: int) -> ShellResult:
            self.calls.append((argv, stdin))
            return ShellResult(0, answer(), False)

        return call

    async def delete(self, vm: Any, *, reason: str) -> None:
        self.deleted.append((vm.id, reason))


def test_a_login_vm_is_obtained_driven_and_deleted_with_the_login() -> None:
    workvms = FakeWorkVms()
    lines: list[str] = []

    async def main() -> None:
        box = await sandbox.vm_sandbox(workvms, "req-1", lines.append)
        await box.goto("https://x.example/")
        await box.close()
        with pytest.raises(SandboxError, match="no_sandbox"):
            await sandbox.vm_sandbox(FakeWorkVms("workvm_unavailable"), "req-2", lines.append)

    asyncio.run(main())
    assert workvms.calls[0][0] == ["sudo", "-n", "/usr/local/bin/workvm-browser", "call"]
    assert workvms.deleted == [("wvm-0000000a", "login_ended")]
    assert lines == ["sandbox_unavailable error=workvm_unavailable"]


# --- the process sandbox (fakes of Playwright) ---------------------------------------------------------------------


class FakeMouse:
    def __init__(self) -> None:
        self.clicks: list[tuple[float, float]] = []

    async def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


class FakePage:
    def __init__(self, shots: list[bytes]) -> None:
        self.shots = shots
        self.mouse = FakeMouse()
        self.viewport_size = {"width": 1280, "height": 720}
        self.view: object = [1265, 720]
        """The visual viewport the page answers: a window's scrollbar takes 15 pixels of the width."""
        self.clips: list[object] = []
        self.done: list[str] = []

    async def goto(self, url: str, timeout: float) -> None:
        self.done.append(f"goto {url}")

    async def evaluate(self, script: str) -> Any:
        return self.view if script == sandbox.VIEW_SCRIPT else {"script": script}

    async def fill(self, target: str, text: str, timeout: float) -> None:
        raise RuntimeError("no such element")

    async def click(self, target: str, timeout: float) -> None:
        self.done.append(f"click {target}")

    async def screenshot(self, *, type: str, quality: int, clip: object) -> bytes:
        self.clips.append(clip)
        return self.shots.pop(0)


class FakeContext:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.closed = False

    async def new_page(self) -> FakePage:
        return self.page

    async def close(self) -> None:
        self.closed = True


class FakePlaywright:
    def __init__(self, page: FakePage, *, fail: bool = False) -> None:
        self.context = FakeContext(page)
        self.chromium = self
        self.fail = fail
        self.exited = 0
        self.args: list[str] = []

    async def launch_persistent_context(self, profile: str, *, headless: bool, args: list[str]) -> FakeContext:
        if self.fail:
            raise RuntimeError("no chromium")
        self.args = args
        return self.context

    async def __aenter__(self) -> FakePlaywright:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.exited += 1


def test_the_process_sandbox_drives_one_page_and_maps_every_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    big = b"x" * (sandbox.IMAGE_BYTES + 1)
    fake_page = FakePage([big, b"small", big, big, big])
    fake = FakePlaywright(fake_page)

    async def main() -> None:
        box = await ProcessSandbox.start(lambda: fake, tmp_path / "browser", "https://x.example/", 1.0)
        await box.goto("https://x.example/")
        assert json.loads(await box.evaluate("1")) == {"script": "1"}
        await box.click("#a")
        await box.click_at(3.0, 4.0)
        with pytest.raises(SandboxError, match="RuntimeError"):
            await box.type("#a", "x")
        # the visual viewport without the scrollbar: the area `view` names, to which a click is scaled
        assert await box.picture() == Picture(1265, 720, b"small")
        assert await box.picture() is None
        assert fake_page.clips == [{"x": 0, "y": 0, "width": 1265, "height": 720}] * 5
        await box.close()
        failing = FakePlaywright(FakePage([]), fail=True)
        with pytest.raises(SandboxError, match="RuntimeError"):
            await ProcessSandbox.start(lambda: failing, tmp_path / "b2", "https://x.example/", 1.0)
        assert failing.exited == 1

    asyncio.run(main())
    assert fake.context.closed
    assert fake.exited == 1
    assert fake_page.mouse.clicks == [(3.0, 4.0)]
    # no certificate pin without SSL_CERT_FILE, and no flag that disguises the browser (ADR-100 section 4)
    assert fake.args == []


def test_the_process_sandbox_takes_the_pin_and_observes_page_and_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox, "server_pin", lambda _url: "PIN=")
    fake_page = FakePage([b"shot"])
    fake = FakePlaywright(fake_page)

    async def main() -> tuple[str, Picture | None]:
        box = await ProcessSandbox.start(lambda: fake, tmp_path / "browser", "https://x.example/", 1.0)
        try:
            return await box.observe("2")
        finally:
            await box.close()

    text, picture = asyncio.run(main())
    assert fake.args == ["--ignore-certificate-errors-spki-list=PIN="]
    assert (json.loads(text), picture) == ({"script": "2"}, Picture(1265, 720, b"shot"))


@pytest.mark.parametrize(
    ("view", "size", "clip"),
    [
        (None, (1280, 720), {"x": 0, "y": 0, "width": 1280, "height": 720}),
        (["wide", 720], (1280, 720), {"x": 0, "y": 0, "width": 1280, "height": 720}),
        ([1265.7, 799.2], (1265, 799), {"x": 0, "y": 0, "width": 1265, "height": 799}),
    ],
)
def test_a_page_without_a_readable_view_is_pictured_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, view: object, size: tuple[int, int], clip: object
) -> None:
    """The view a page answers is checked: one out of form takes the page's viewport, fractions are cut to whole
    pixels; without either the picture is the whole page's (no clip)."""
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    fake_page = FakePage([b"shot", b"bare"])
    fake_page.view = view
    fake = FakePlaywright(fake_page)

    async def main() -> tuple[Picture | None, Picture | None]:
        box = await ProcessSandbox.start(lambda: fake, tmp_path / "browser", "https://x.example/", 1.0)
        try:
            first = await box.picture()
            fake_page.view, fake_page.viewport_size = None, None  # type: ignore[assignment]
            return first, await box.picture()
        finally:
            await box.close()

    first, bare = asyncio.run(main())
    assert first == Picture(*size, b"shot")
    assert bare == Picture(0, 0, b"bare")
    assert fake_page.clips == [clip, None]


def test_a_missing_login_extra_is_a_sandbox_error() -> None:
    def missing() -> Callable[[], Any]:
        raise ImportError("playwright")

    with pytest.raises(SandboxError, match="extra_missing"):
        sandbox.load_playwright(missing)
    assert callable(sandbox.load_playwright(None))


# --- the driver ----------------------------------------------------------------------------------------------------


class Scripted:
    """A sandbox whose pages follow a script: each action moves to the next page."""

    def __init__(self, pages_: list[str], *, picture: Picture | None = None) -> None:
        self.pages = pages_
        self.index = 0
        self.actions: list[str] = []
        self.picture_value = picture
        self.broken = False

    def _next(self, action: str) -> None:
        self.actions.append(action)
        self.index = min(self.index + 1, len(self.pages) - 1)

    async def goto(self, url: str) -> None:
        self.actions.append(f"goto {url}")
        if url.startswith("https://x.example/magic"):
            self.index = min(self.index + 1, len(self.pages) - 1)

    async def evaluate(self, script: str) -> str:
        if self.broken:
            self.broken = False
            raise SandboxError("navigating")
        return self.pages[self.index]

    async def type(self, target: str, text: str) -> None:
        self.actions.append(f"type {target} {text}")

    async def click(self, target: str) -> None:
        if "box-" in target:
            self.actions.append(f"click {target}")
        else:
            self._next(f"click {target}")

    async def click_at(self, x: float, y: float) -> None:
        self._next(f"click_at {x} {y}")

    async def picture(self) -> Picture | None:
        return self.picture_value

    async def close(self) -> None:
        return None


def drive(
    box: Scripted,
    plan: Plan,
    *,
    human: Any = None,
    opts: LoginOptions = FAST,
    mail: Any = None,
    device: DeviceCode | None = None,
) -> tuple[str, list[str]]:
    stages: list[str] = []

    async def progress(stage: str) -> None:
        stages.append(stage)

    async def no_human(_box: Any, _page: Page) -> None:
        box._next("human")

    async def main() -> str:
        loop = asyncio.get_running_loop()
        driver = Driver(
            box,
            plan,
            url="https://x.example/oauth/authorize",
            opts=opts,
            progress=progress,
            human=human or no_human,
            end=loop.time() + 1.0,
            clock=lambda: 100.0,
            device=device,
        )
        if mail is not None:
            driver._mail = mail  # type: ignore[method-assign]
        return await driver.run()

    return asyncio.run(main()), stages


PLAN = Plan(BOX, "a@x.example", {"name": "Ada", "birth_date": "1990-04-01", "consents": ["terms", "age"]})


async def link_mail(_with_code: bool) -> tuple[str, str]:
    return "link", "https://x.example/magic-link#t"


def test_the_driver_registers_with_parts_of_the_birth_date_and_only_the_given_consents() -> None:
    boxes = [
        {"mark": "box-0", "kind": "terms", "required": True, "checked": False},
        {"mark": "box-1", "kind": "age", "required": False, "checked": False},
        {"mark": "box-2", "kind": "marketing", "required": False, "checked": False},
        {"mark": "box-3", "kind": "terms", "required": True, "checked": True},
    ]
    script = [
        page("challenge"),
        page("register", boxes=boxes, marks=["name", "birth-day", "birth-month", "birth-year", "submit"]),
        page("authorize", marks=["authorize"]),
        page("code", code="CODE#STATE"),
    ]
    box = Scripted(script)
    code, stages = drive(box, PLAN)
    assert code == "CODE#STATE"
    assert stages == ["browser_started", "registered", "authorized"]
    assert box.actions == [
        "goto https://x.example/oauth/authorize",
        "human",
        "type [data-agent-login='name'] Ada",
        "type [data-agent-login='birth-day'] 01",
        "type [data-agent-login='birth-month'] 04",
        "type [data-agent-login='birth-year'] 1990",
        "click [data-agent-login='box-0']",
        "click [data-agent-login='box-1']",
        "click [data-agent-login='submit']",
        "click [data-agent-login='authorize']",
    ]


def test_the_driver_registers_without_a_name_input_and_with_one_date_input() -> None:
    script = [page("register", marks=["birth", "submit"]), page("code", code="C#S")]
    box = Scripted(script)
    assert drive(box, PLAN)[0] == "C#S"
    assert "type [data-agent-login='birth'] 1990-04-01" in box.actions


@pytest.mark.parametrize(
    ("script", "plan", "reason"),
    [
        ([page("register", marks=["name"])], Plan(BOX, "a@x.example"), "account_missing"),
        ([page("register", marks=["birth"])], Plan(BOX, "a@x.example", {"name": "Ada"}), "account_missing"),
        (
            [page("register", boxes=[{"mark": "box-0", "kind": "other", "required": True, "checked": False}])],
            PLAN,
            "consent_missing",
        ),
        (  # its button accepts the terms by itself
            [page("register", marks=["submit"], implied=True)],
            Plan(BOX, "a@x.example", {"name": "Ada"}),
            "consent_missing",
        ),
        ([page("device_code", marks=["device-code"])], PLAN, "unknown_page"),  # no login that shows a code
        ([page("code")], PLAN, "code_form"),
        ([page("error")], PLAN, "unknown_page"),
        ([page("unknown")], PLAN, "unknown_page"),
        ([page("email", marks=["email", "continue"])], PLAN, "unknown_page"),
    ],
)
def test_the_driver_gives_up_with_its_reason(script: list[str], plan: Plan, reason: str) -> None:
    with pytest.raises(AutomationFailed) as failed:
        drive(Scripted(script), plan)
    assert failed.value.reason == reason


def device_login(script: list[str], *, code: str = "ABCD-EFGHJ", **kw: Any) -> tuple[list[str], list[str]]:
    """A device-code login over `script`, whose program ends with the page `ended`: the actions and the stages."""
    box = Scripted([*script, page("unknown", url="ended")])
    device = DeviceCode(code, lambda: box.index == len(script))
    found, stages = drive(box, PLAN, device=device, **kw)
    assert found == ""  # nothing comes back: the program holds its login itself
    return box.actions[1:], stages


def test_a_device_code_login_ends_with_its_program() -> None:
    async def code_mail(with_code: bool) -> tuple[str, str]:
        assert with_code
        return "code", "123456"

    script = [
        page("email", marks=["email", "continue"]),
        page("password", marks=["use-code"]),
        page("check_email", marks=["mail-code", "submit"]),
        page("device_code", marks=["device-code", "submit"]),
        page("authorize", marks=["authorize"]),
    ]
    actions, stages = device_login(script, mail=code_mail)
    assert actions == [
        "type [data-agent-login='email'] a@x.example",
        "click [data-agent-login='continue']",
        "click [data-agent-login='use-code']",
        "type [data-agent-login='mail-code'] 123456",
        "click [data-agent-login='submit']",
        "type [data-agent-login='device-code'] ABCD-EFGHJ",
        "click [data-agent-login='submit']",
        "click [data-agent-login='authorize']",
    ]
    assert stages == ["browser_started", "email_entered", "mail_code_received", "authorized"]


def test_a_one_time_code_is_typed_into_one_input_per_character() -> None:
    marks = [*(f"device-code-{n}" for n in range(4)), "submit"]
    actions, _stages = device_login([page("device_code", marks=marks)], code="AB-CD")
    assert actions == [
        *(f"type [data-agent-login='device-code-{n}'] {letter}" for n, letter in enumerate("ABCD")),
        "click [data-agent-login='submit']",
    ]


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ([page("device_code", marks=["device-code-0", "device-code-1", "submit"])], "unknown_page"),  # too few inputs
        ([page("check_email")], "unknown_page"),  # a link of a mail is never opened for it
        ([page("device_off")], "device_code_off"),
    ],
)
def test_a_device_code_login_gives_up_with_its_reason(script: list[str], reason: str) -> None:
    with pytest.raises(AutomationFailed) as failed:
        device_login(script)
    assert (failed.value.reason, failed.value.answer) == (reason, reason)


def test_the_driver_gives_up_after_too_many_steps() -> None:
    script = [page("authorize" if n % 2 else "challenge", marks=["authorize"]) for n in range(40)]
    with pytest.raises(AutomationFailed, match="unknown_page"):
        drive(Scripted(script), PLAN)


def test_the_driver_reads_the_code_of_the_mail_and_waits_out_a_navigation() -> None:
    script = [
        page("email", marks=["email", "continue"]),
        page("check_email", marks=["mail-code", "submit"]),
        page("code", code="C#S"),
    ]
    box = Scripted(script)
    tries: list[bool] = []

    async def mail(with_code: bool) -> tuple[str, str] | None:
        tries.append(with_code)
        return None if len(tries) < 2 else ("code", "123456")

    box.broken = True
    code, stages = drive(box, PLAN, mail=mail)
    assert code == "C#S"
    assert stages == ["browser_started", "email_entered", "mail_code_received", "authorized"]
    assert "type [data-agent-login='mail-code'] 123456" in box.actions
    assert "click [data-agent-login='submit']" in box.actions


def test_the_driver_opens_the_link_of_the_mail_and_a_code_page_without_submit() -> None:
    box = Scripted([page("check_email"), page("code", code="C#S")])
    assert drive(box, PLAN, mail=link_mail)[1] == ["browser_started", "magic_link_received", "authorized"]


def test_no_mail_in_time_ends_mail_timeout() -> None:
    async def none(_with_code: bool) -> None:
        return None

    with pytest.raises(AutomationFailed, match="mail_timeout"):
        drive(Scripted([page("check_email")]), PLAN, mail=none)


def test_the_mail_is_read_link_first_then_the_code_and_imap_errors_are_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    links: list[str | None] = [None, None, "https://x.example/magic-link#t", None]
    codes: list[Any] = ["654321", OSError("down")]

    def link(*_a: Any, **_k: Any) -> str | None:
        return links.pop(0)

    def code(*_a: Any, **_k: Any) -> str | None:
        value = codes.pop(0)
        if isinstance(value, Exception):
            raise value
        return str(value)

    monkeypatch.setattr(mailcode, "newest_link", link)
    monkeypatch.setattr(mailcode, "newest_code", code)

    async def main() -> list[Any]:
        loop = asyncio.get_running_loop()
        driver = Driver(
            Scripted([page("unknown")]),
            PLAN,
            url="https://x.example/oauth/authorize",
            opts=FAST,
            progress=lambda _s: asyncio.sleep(0),
            human=lambda _b, _p: asyncio.sleep(0),
            end=loop.time() + 1,
            clock=lambda: 5.0,
        )
        return [
            await driver._mail(True),
            await driver._mail(True),
            await driver._mail(False),
            await driver._mail(False),
        ]

    assert asyncio.run(main()) == [("code", "654321"), None, ("link", "https://x.example/magic-link#t"), None]


def test_a_sandbox_failure_ends_the_automation_with_its_reason() -> None:
    class Broken(Scripted):
        async def goto(self, url: str) -> None:
            raise SandboxError("helper_invalid")

    async def main() -> None:
        await automation.authorize(
            "https://x.example/",
            PLAN,
            sandbox=Broken([page("unknown")]),
            opts=FAST,
            progress=lambda _s: asyncio.sleep(0),
            human=lambda _b, _p: asyncio.sleep(0),
            budget=1.0,
            clock=lambda: 0.0,
        )

    with pytest.raises(AutomationFailed) as failed:
        asyncio.run(main())
    assert (failed.value.reason, failed.value.answer) == ("helper_invalid", "browser_failed")
    assert AutomationFailed("human_check").answer == "human_check"


# --- the check for humans ------------------------------------------------------------------------------------------


class Flow:
    def __init__(self, follow_ups: list[Any]) -> None:
        self.follow_ups = follow_ups
        self.sent: list[dict[str, Any]] = []
        self.id = "req-1"
        self.lines: list[str] = []
        self.context = SimpleNamespace(log=SimpleNamespace(write=self.lines.append, flush=lambda: None))

    async def respond(self, body: dict[str, Any], **_kw: Any) -> None:
        self.sent.append(body)

    async def picture(self, body: dict[str, Any], *, frame: int) -> None:
        """The relayed picture (`Flow.picture`), recorded in the order of the responses."""
        self.sent.append({"relayed": frame, **body})

    async def wait_follow_up(self, seconds: float) -> Any:
        if self.follow_ups:
            return self.follow_ups.pop(0)
        await asyncio.sleep(min(seconds, 0.01))
        return None


def follow(body: dict[str, Any], *, agent: bool = False, org: bool = False) -> Any:
    """A follow-up of the owner `alice` (`agent`: of her agent); with `org` of a login of the organization's
    subscription (ADR-1892), sent by its admin `alice` (`agent`: by her agent), which acts for the organization."""
    owner = "org" if org else "alice"
    return SimpleNamespace(
        request=SimpleNamespace(body=body, user="agent" if agent else "alice", owner=owner, person=not agent)
    )


def check_human(flow: Flow, box: Scripted, *, extended: bool = True, opts: LoginOptions = FAST) -> list[str]:
    stages: list[str] = []

    async def progress(stage: str) -> None:
        stages.append(stage)

    human = requests.HumanCheck(flow, opts, extended=extended, progress=progress)  # type: ignore[arg-type]
    asyncio.run(human(box, pages.parse(page("challenge"))))
    return stages


SHOT = Picture(960, 600, b"\xff\xd8one")


def test_a_click_of_the_owner_passes_the_check_and_an_agent_click_or_a_bad_follow_up_does_not() -> None:
    flow = Flow(
        [
            follow({"click": {"x": 0.5, "y": 0.5}}, agent=True),
            follow({"click": {"x": 2, "y": 0.5}}),
            follow({"code": "x"}),
            follow({"click": {"x": 0.1, "y": 0.25}}),
        ]
    )
    box = Scripted([page("challenge"), page("email")], picture=SHOT)
    assert check_human(flow, box) == ["verified"]
    assert box.actions == ["click_at 128.0 200.0"]
    # the picture first, through the hub's relay, then the stored `verify`, which names the frame only (ADR-100
    # amendment of 2026-12-12: the hub stores no pictures)
    assert flow.sent == [
        {
            "relayed": 1,
            "frame": 1,
            "image": {"width": 960, "height": 600, "data": base64.b64encode(SHOT.jpeg).decode()},
        },
        {"step": "verify", "frame": 1},
    ]


def test_an_admin_answers_the_check_of_the_organizations_login_and_an_admins_agent_does_not() -> None:
    """ADR-1892: the login of an organization's subscription acts for the organization (its owner), so the requester
    is never the owner; the click of an active admin with its own identity (`Incoming.person`) is clicked like the
    owner's, the click of an admin's agent is refused."""
    flow = Flow(
        [
            follow({"click": {"x": 0.5, "y": 0.5}}, agent=True, org=True),
            follow({"click": {"x": 0.1, "y": 0.25}}, org=True),
        ]
    )
    box = Scripted([page("challenge"), page("email")], picture=SHOT)
    assert check_human(flow, box) == ["verified"]
    assert box.actions == ["click_at 128.0 200.0"]
    assert any("click_refused" in line for line in flow.lines)


@pytest.mark.parametrize(
    ("follow_ups", "extended", "picture", "lines"),
    [
        ([follow({"relay": True})], True, SHOT, ["verify_started kind=challenge", "verify_relayed kind=challenge"]),
        ([], True, None, ["verify_started kind=challenge", "verify_timeout kind=challenge why=widget frames=0"]),
        ([], False, SHOT, []),
    ],
)
def test_the_check_is_given_up_and_the_log_names_the_page_seen_last(
    follow_ups: list[Any], extended: bool, picture: Picture | None, lines: list[str]
) -> None:
    flow = Flow(follow_ups)
    with pytest.raises(AutomationFailed, match="human_check"):
        check_human(flow, Scripted([page("challenge", why="widget")], picture=picture), extended=extended)
    assert flow.lines == [f"runner.login {line} request_id=req-1\n" for line in lines]


def test_the_helper_sandbox_observes_the_page_and_its_picture_in_one_call() -> None:
    """2026-12-22: a round of the check for humans asked the login VM twice (the page, then its picture), each through
    the VM's shell; `observe` asks once."""
    sent: list[dict[str, Any]] = []
    jpeg = base64.b64encode(b"\xff\xd8jpeg").decode()

    async def run(payload: bytes) -> ShellResult:
        sent.append(json.loads(payload))
        image = {"width": 960, "height": 600, "jpeg": jpeg}
        return ShellResult(0, answer(result=page("challenge"), image=image), False)

    async def release() -> None:
        return None

    async def main() -> tuple[str, Picture | None]:
        return await HelperSandbox(run, release).observe("CLASSIFY")

    text, picture = asyncio.run(main())
    assert (text, picture) == (page("challenge"), Picture(960, 600, b"\xff\xd8jpeg"))
    assert len(sent) == 1
    assert (sent[0]["tool"], sent[0]["picture"], sent[0]["arguments"]["expression"]) == (
        "browser_evaluate",
        True,
        "CLASSIFY",
    )


def test_a_round_of_the_check_looks_once_at_a_sandbox_that_observes() -> None:
    """With `observe` a round of the check takes the page and its picture in one look, never a second `picture`."""

    class Observing(Scripted):
        def __init__(self, pages_: list[str]) -> None:
            super().__init__(pages_, picture=SHOT)
            self.looks: list[str] = []

        async def picture(self) -> Picture | None:
            self.looks.append("picture")
            return SHOT

        async def observe(self, script: str) -> tuple[str, Picture | None]:
            self.looks.append("observe")
            return self.pages[self.index], Picture(960, 600, b"\xff\xd8two" + bytes([len(self.looks)]))

    flow = Flow([None, None, follow({"click": {"x": 0.1, "y": 0.25}})])
    box = Observing([page("challenge"), page("email")])
    assert check_human(flow, box) == ["verified"]
    # the first picture when the check starts, then one look per round
    assert box.looks == ["picture", "observe", "observe", "observe"]
    assert [body["step"] for body in flow.sent if "step" in body] == ["verify", "verify", "verify"]


def test_a_look_the_sandbox_cannot_answer_is_an_unknown_page_and_the_check_goes_on() -> None:
    """`observe` fails while the page navigates: that round sees an unknown page, which is no verdict - the check
    neither passes (as it did before 2026-12-22) nor sends a picture, and the next round goes on; the owner's click is
    scaled to the last check that was shown."""

    class Flaky(Scripted):
        def __init__(self, pages_: list[str]) -> None:
            super().__init__(pages_, picture=SHOT)
            self.failed = False

        async def observe(self, script: str) -> tuple[str, Picture | None]:
            if not self.failed:
                self.failed = True
                raise SandboxError("navigating")
            return self.pages[self.index], SHOT

    flow = Flow([None, follow({"click": {"x": 0.1, "y": 0.25}})])
    box = Flaky([page("challenge"), page("email")])
    assert check_human(flow, box) == ["verified"]
    assert box.actions == ["click_at 128.0 200.0"]  # scaled to the page the picture showed, not the unknown one
    assert box.failed


def test_a_page_that_stays_unreadable_ends_as_an_unknown_page_long_before_the_check_times_out() -> None:
    """Review 1 of 2026-12-22: an unreadable round is no verdict, but a page that stays unreadable is bounded like
    `automation.next_page` bounds it: after `page_timeout` the login ends `unknown_page`, not `human_check` after the
    check's 180 s."""

    class Unreadable(Scripted):
        async def observe(self, script: str) -> tuple[str, Picture | None]:
            raise SandboxError("navigating")

    flow = Flow([])
    opts = dataclasses.replace(FAST, page_timeout=0.05, verify_tick=0.01, verify_wait=180.0)
    with pytest.raises(AutomationFailed, match="unknown_page") as failed:
        check_human(flow, Unreadable([page("challenge")], picture=SHOT), opts=opts)
    assert failed.value.answer == "unknown_page"
    assert flow.lines[-1].startswith("runner.login verify_unknown frames=1")
    assert [body["step"] for body in flow.sent if "step" in body] == ["verify"]  # no picture of an unreadable page


def test_the_helper_sandbox_observes_a_page_without_a_picture_or_a_result() -> None:
    """The helper may take no picture (`image` null) and the script may give no value: `observe` answers `null` and no
    picture, and the check then takes the picture apart (`HumanCheck.show`)."""

    async def run(payload: bytes) -> ShellResult:
        return ShellResult(0, answer(result=None, image=None), False)

    async def release() -> None:
        return None

    async def main() -> tuple[str, Picture | None]:
        return await HelperSandbox(run, release).observe("CLASSIFY")

    assert asyncio.run(main()) == ("null", None)


def test_a_round_without_a_picture_takes_the_picture_apart() -> None:
    class Blind(Scripted):
        def __init__(self, pages_: list[str]) -> None:
            super().__init__(pages_, picture=SHOT)
            self.pictures = 0

        async def picture(self) -> Picture | None:
            self.pictures += 1
            return Picture(960, 600, b"\xff\xd8" + bytes([self.pictures]))

        async def observe(self, script: str) -> tuple[str, Picture | None]:
            return self.pages[self.index], None

    flow = Flow([None, follow({"click": {"x": 0.1, "y": 0.25}})])
    box = Blind([page("challenge"), page("email")])
    assert check_human(flow, box) == ["verified"]
    assert box.pictures == 2  # the first picture, then the one of the round whose look brought none
    assert [body["step"] for body in flow.sent if "step" in body] == ["verify", "verify"]


def test_the_log_names_the_page_that_ended_the_check() -> None:
    flow = Flow([follow({"click": {"x": 0.5, "y": 0.5}})])
    check_human(flow, Scripted([page("challenge"), page("check_email")], picture=SHOT))
    assert flow.lines == [
        "runner.login verify_started kind=challenge request_id=req-1\n",
        "runner.login verify_passed kind=check_email request_id=req-1\n",
    ]


@pytest.mark.parametrize(
    ("why", "kind", "read"),
    [
        ("widget", "challenge", "widget"),
        ("title", "challenge", "title"),
        ("nope", "challenge", None),
        ("widget", "check_email", None),
        (None, "challenge", None),
    ],
)
def test_only_a_challenge_names_what_made_it_one(why: Any, kind: str, read: str | None) -> None:
    assert pages.parse(page(kind, why=why)).why == read


def test_a_changing_picture_is_sent_until_the_frames_are_used_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "VERIFY_FRAMES", 3)

    class Changing(Scripted):
        async def picture(self) -> Picture | None:
            self.index += 0
            self.actions.append("look")
            return Picture(10, 10, str(len(self.actions)).encode())

    flow = Flow([])
    with pytest.raises(AutomationFailed, match="human_check"):
        check_human(flow, Changing([page("challenge")]), opts=dataclasses.replace(FAST, verify_wait=5.0))
    assert [body["frame"] for body in flow.sent if "step" in body] == [1, 2, 3]
    assert [body["relayed"] for body in flow.sent if "relayed" in body] == [1, 2, 3]
    assert flow.lines[-1] == "runner.login verify_frames_used frames=3 request_id=req-1\n"


def _check_then_mail(script: list[str]) -> tuple[str, list[tuple[float | None, bool]], list[float | None]]:
    """Drive `script` with a clock that moves on every read; what the check and the mail read saw (since, holding)."""
    box = Scripted(script)
    ticks = iter(range(1, 100))
    seen: list[tuple[float | None, bool]] = []
    read: list[float | None] = []

    async def main() -> str:
        driver = Driver(
            box,
            PLAN,
            url="https://x.example/oauth/authorize",
            opts=FAST,
            progress=lambda _s: asyncio.sleep(0),
            human=lambda _b, _p: owner(),
            end=asyncio.get_running_loop().time() + 1.0,
            clock=lambda: float(next(ticks)),
        )

        async def owner() -> None:
            seen.append((driver.since, driver.holding))
            box._next("human sends the address")

        async def mail(_with_code: bool) -> tuple[str, str]:
            read.append(driver.since)
            return "link", "https://x.example/magic-link#t"

        driver._mail = mail  # type: ignore[method-assign,assignment]
        code = await driver.run()
        assert not driver.lock.locked()
        return code

    return asyncio.run(main()), seen, read


def test_the_mail_sent_from_within_the_check_is_awaited_from_the_start_of_the_check() -> None:
    """The owner sends the address in the check: the mailbox's turn and the mail's time start with the check, not
    with the page after it (a mail is only taken when it is not older than that time)."""
    script = [page("challenge"), page("check_email"), page("authorize", marks=["authorize"]), page("code", code="C#S")]
    code, seen, read = _check_then_mail(script)
    assert (code, seen, read) == ("C#S", [(1.0, True)], [1.0])


def test_a_check_after_the_mail_was_read_takes_no_turn_of_the_mailbox() -> None:
    """The turn runs from the address to the mail read (ADR-100 section 2): a later check (on the authorize page, say)
    neither waits for logins that share the mailbox nor keeps them waiting."""
    script = [
        page("challenge"),
        page("check_email"),
        page("challenge"),
        page("authorize", marks=["authorize"]),
        page("code", code="C#S"),
    ]
    code, seen, read = _check_then_mail(script)
    assert (code, seen, read) == ("C#S", [(1.0, True), (1.0, False)], [1.0])


def test_a_check_after_the_address_keeps_the_time_of_the_address() -> None:
    script = [
        page("email", marks=["email", "continue"]),
        page("challenge"),
        page("check_email"),
        page("code", code="C#S"),
    ]
    code, seen, read = _check_then_mail(script)
    assert (code, seen, read) == ("C#S", [(1.0, True)], [1.0])


def test_the_mailbox_turn_ends_only_a_while_after_the_mail_was_read() -> None:
    """Logins that share a mailbox: the next one sends its address only `mail_turn_hold` after this one read its mail,
    so the mail this one took was received before the next one's window starts (ADR-100 section 2). The hour of the
    hold passes on the loop's clock, which the test sets forward: still held after half of it, free after all of it."""
    box = Scripted([page("challenge"), page("check_email"), page("code", code="C#S")])
    hold = 3600.0

    async def main() -> tuple[str, list[bool]]:
        loop = asyncio.get_running_loop()
        real, ahead = loop.time, [0.0]
        loop.time = lambda: real() + ahead[0]  # type: ignore[method-assign]
        driver = Driver(
            box,
            PLAN,
            url="https://x.example/oauth/authorize",
            opts=dataclasses.replace(FAST, mail_turn_hold=hold),
            progress=lambda _s: asyncio.sleep(0),
            human=lambda _b, _p: owner(),
            end=loop.time() + 60.0,
            clock=lambda: 1.0,
        )

        async def owner() -> None:
            box._next("human sends the address")

        async def mail(_with_code: bool) -> tuple[str, str]:
            return "link", "https://x.example/magic-link#t"

        driver._mail = mail  # type: ignore[method-assign,assignment]
        code = await driver.run()
        held = [driver.lock.locked()]
        for passed in (hold / 2, hold):
            ahead[0] = passed
            for _pass in range(3):  # a timer that is due runs within the loop's next passes
                await asyncio.sleep(0)
            held.append(driver.lock.locked())
        return code, held

    assert asyncio.run(main()) == ("C#S", [True, True, False])


# --- the code of the mail ------------------------------------------------------------------------------------------


RECEIVED = 1_795_694_400.0
"""2026-11-26 12:00:00 UTC: when the mail server received a test mail."""


def mail(text: str, *, html: bool = False, sender: str = "Claude <no-reply-4b1e@mail.anthropic.com>") -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["Date"] = "Thu, 26 Nov 2026 12:00:00 +0000"
    message.set_content(text, subtype="html" if html else "plain")
    return message.as_bytes()


class Imap:
    """An IMAP server: `INBOX` (and any other folder) of raw mails; `received` is the receive time per INBOX mail
    (`RECEIVED` by default, None: the answer names none), `after` answers `INTERNALDATE` after the message text."""

    def __init__(
        self,
        folders: dict[str, list[bytes]],
        *,
        failing: str | None = None,
        received: list[float | None] | None = None,
        after: bool = False,
    ) -> None:
        self.folders = folders
        self.failing = failing
        self.received = received
        self.after = after
        self.selected: list[str] = []
        self.searched: list[tuple[Any, ...]] = []
        self.logged_out = False

    def login(self, user: str, password: str) -> None:
        return None

    def select(self, folder: str, readonly: bool) -> tuple[str, list[bytes]]:
        self.selected.append(folder)
        return ("OK" if folder in self.folders and self.failing != "select" else "NO"), [b""]

    def search(self, *criteria: Any) -> tuple[str, builtins.list[bytes]]:
        self.searched.append(criteria)
        if self.failing == "search":
            return "NO", []
        count = len(self.folders["INBOX"])
        return "OK", [" ".join(str(n + 1) for n in range(count)).encode()]

    def fetch(self, number: bytes, what: str) -> tuple[str, builtins.list[Any]]:
        assert what == f"(INTERNALDATE BODY.PEEK[]<0.{MAX_MESSAGE_BYTES + 1}>)"
        if self.failing == "fetch":
            return "NO", []
        index = int(number) - 1
        raw = self.folders["INBOX"][index]
        if raw == b"":
            return "OK", [None]  # an answer without the message
        when = RECEIVED if self.received is None else self.received[index]
        item = b"" if when is None else b"INTERNALDATE " + imaplib.Time2Internaldate(when).encode()
        if self.after:
            return "OK", [(number + b" (BODY[] {1}", raw), b" " + item + b")"]
        return "OK", [(number + b" (" + item + b" BODY[] {1}", raw), b")"]

    def logout(self) -> None:
        self.logged_out = True
        if self.failing == "logout":
            raise imaplib.IMAP4.error("gone")


def newest(imap: Imap, since: float = 0.0) -> str | None:
    return mailcode.newest_code(BOX, since, mail_from="mail.anthropic.com", imap_factory=lambda *_a, **_k: imap)


def test_the_code_of_the_newest_sign_in_mail_is_found_in_the_inbox_only() -> None:
    old = mail("Your login code is 111111.")
    new = mail("<p>Your login code is <b>222222</b>.</p>", html=True)
    imap = Imap({"INBOX": [old, new]}, received=[RECEIVED - 60, RECEIVED])
    assert newest(imap) == "222222"
    assert imap.searched == [(None, "FROM", '"mail.anthropic.com"')]
    imap = Imap({"INBOX": [old], "Junk": [new]})
    assert newest(imap) == "111111"
    assert imap.selected == ["INBOX"]
    assert newest(Imap({"INBOX": [mail("Hello, no number here.")]})) is None
    assert newest(Imap({"INBOX": [old, b"x" * (MAX_MESSAGE_BYTES + 1), b""]})) == "111111"
    assert newest(Imap({"INBOX": [old]}, after=True)) == "111111"
    assert newest(Imap({"INBOX": [old]}, failing="logout")) == "111111"  # a failed logout loses nothing


def test_the_code_of_a_provider_with_several_senders_is_taken_from_each_of_them_only() -> None:
    senders = LoginOptions().program_mail_from
    one, other = (mail(f"Your code is {n * 6}.", sender=f"<no-reply@{senders[int(n) - 1]}>") for n in "12")

    def found(*mails: bytes) -> str | None:
        imap = Imap({"INBOX": list(mails)})
        return mailcode.newest_code_of(BOX, 0.0, senders=senders, imap_factory=lambda *_a, **_k: imap)

    assert (found(one), found(other)) == ("111111", "222222")
    assert found(mail("Your code is 333333."), mail("code 444444", sender="<no-reply@example.invalid>")) is None


def test_the_servers_receive_time_decides_never_the_date_header() -> None:
    old, new = mail("Your login code is 111111."), mail("Your login code is 222222.")
    # Received before `since` (minus the slack): the mail is skipped.
    assert newest(Imap({"INBOX": [old]}), since=RECEIVED + 3600) is None
    assert newest(Imap({"INBOX": [old]}), since=RECEIVED + DATE_SLACK_SECONDS) == "111111"
    # A mail put into INBOX later with an earlier receive time does not hide a newer one below it.
    moved = Imap({"INBOX": [new, old]}, received=[RECEIVED, RECEIVED - 3600])
    assert newest(moved, since=RECEIVED - 60) == "222222"
    # The mail received last wins, whatever its Date header says; one without a receive time is skipped.
    assert newest(Imap({"INBOX": [new, old]}, received=[RECEIVED - 60, RECEIVED])) == "111111"
    assert newest(Imap({"INBOX": [old, new]}, received=[RECEIVED, None])) == "111111"
    # A receive time written into the message text does not count.
    written = mail('INTERNALDATE "01-Jan-2030 00:00:00 +0000" code 333333')
    assert newest(Imap({"INBOX": [old, written]}, received=[RECEIVED, None])) == "111111"


def test_a_malformed_receive_time_is_none() -> None:
    assert mailcode.arrival([7, (b'1 (INTERNALDATE "26-Foo-2026 12:00:00 +0000" BODY[] {1}', b"x"), b")"]) is None
    assert mailcode.arrival([(b"1 (BODY[] {1}", b"x"), b")"]) is None
    when = mailcode.arrival([(b'1 (INTERNALDATE "26-Nov-2026 12:00:00 +0000" BODY[] {1}', b"x")])
    assert when is not None
    assert when.timestamp() == RECEIVED


@pytest.mark.parametrize(
    "sender",
    [
        '"mail.anthropic.com" <someone@example.invalid>',
        '"no-reply@mail.anthropic.com" <someone@example.invalid>',
        "Claude <no-reply@mail.anthropic.com.example.invalid>",
        "Claude <no-reply@other-mail.anthropic.com>",
        "Claude <no-reply@x.mail.anthropic.com>",
        "no-reply@mail.anthropic.com, someone@example.invalid",
        "undisclosed-recipients:;",
    ],
)
def test_the_code_is_taken_only_from_an_address_at_the_sender_domain(sender: str) -> None:
    genuine, other = mail("Your login code is 111111."), mail("Your login code is 222222.", sender=sender)
    assert newest(Imap({"INBOX": [genuine, other]})) == "111111"


def test_the_sender_domain_is_compared_without_case_and_only_once() -> None:
    upper = mail("Your login code is 111111.", sender="<NO-REPLY@MAIL.ANTHROPIC.COM>")
    assert newest(Imap({"INBOX": [upper]})) == "111111"
    twice = upper.replace(b"From:", b"From: someone@example.invalid\nFrom:", 1)
    assert newest(Imap({"INBOX": [twice]})) is None


@pytest.mark.parametrize(
    "header",
    [b"someone@example.invalid)<no-reply@mail.anthropic.com>", b"no-reply @mail.anthropic.com"],
)
def test_the_address_counts_only_as_written_once_in_the_header(header: bytes) -> None:
    genuine = mail("Your login code is 111111.")
    other = genuine.replace(b"Claude <no-reply-4b1e@mail.anthropic.com>", header, 1).replace(b"111111", b"222222")
    assert b"From: " + header + b"\n" in other
    assert newest(Imap({"INBOX": [genuine, other]})) == "111111"


def test_the_link_of_the_newest_sign_in_mail() -> None:
    link = "https://claude.example/magic-link#t0k3n"
    imap = Imap({"INBOX": [mail(f"Sign in: {link}"), mail("Sign in: https://claude.example/other")]})
    found = mailcode.newest_link(
        BOX,
        0.0,
        pattern=automation.magic_pattern("https://claude.example/oauth/authorize"),
        mail_from="mail.anthropic.com",
        imap_factory=lambda *_a, **_k: imap,
    )
    assert found == link


@pytest.mark.parametrize("failing", ["select", "search", "fetch"])
def test_a_failing_mailbox_raises_and_logs_out(failing: str) -> None:
    imap = Imap({"INBOX": [mail("code 123456")]}, failing=failing)
    with pytest.raises(StoreError):
        newest(imap)
    assert imap.logged_out


def test_a_message_without_text_part_has_no_code() -> None:
    message = EmailMessage()
    message.add_attachment(b"code 123456", maintype="application", subtype="octet-stream")
    assert mailcode.code_in(message) is None


def test_a_code_without_a_button_and_a_registration_without_a_birth_date() -> None:
    async def code_mail(_with_code: bool) -> tuple[str, str]:
        return "code", "123456"

    class Typed(Scripted):
        async def type(self, target: str, text: str) -> None:
            self._next(f"type {target} {text}")

    typed = Typed([page("check_email", marks=["mail-code"]), page("code", code="C#S")])
    assert drive(typed, PLAN, mail=code_mail)[0] == "C#S"
    assert "click [data-agent-login='submit']" not in typed.actions
    register = Scripted([page("register", marks=["name", "submit"]), page("code", code="C#S")])
    assert drive(register, Plan(BOX, "a@x.example", {"name": "Ada"}))[0] == "C#S"
    assert register.actions[1:] == ["type [data-agent-login='name'] Ada", "click [data-agent-login='submit']"]


def test_the_platform_chromium_below_the_runner_home_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "unset")
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH")
    sandbox.use_browsers(tmp_path)
    assert "PLAYWRIGHT_BROWSERS_PATH" not in os.environ
    (tmp_path / "ms-playwright").mkdir()
    sandbox.use_browsers(tmp_path)
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / "ms-playwright")


def test_a_pre_ticked_box_without_consent_is_unticked() -> None:
    boxes = [
        {"mark": "box-0", "kind": "terms", "required": True, "checked": True},
        {"mark": "box-1", "kind": "marketing", "required": False, "checked": True},
    ]
    box = Scripted([page("register", boxes=boxes, marks=["submit"]), page("code", code="C#S")])
    assert drive(box, Plan(BOX, "a@x.example", {"name": "Ada", "consents": ["terms"]}))[0] == "C#S"
    assert box.actions[1:] == ["click [data-agent-login='box-1']", "click [data-agent-login='submit']"]


def _sharing(name: str, order: list[str], end: float, wait: float = 0.0) -> Driver:
    script = Scripted([page("email", marks=["email", "continue"]), page("check_email"), page("code", code="C#S")])

    async def mail(_with_code: bool) -> tuple[str, str]:
        order.append(f"{name} reads")
        await asyncio.sleep(wait)
        return "link", "https://x.example/magic-link#" + name

    async def quiet(_stage: str) -> None:
        return None

    async def no_human(_box: Any, _page: Page) -> None:
        return None

    made = Driver(
        script,
        PLAN,
        url="https://x.example/oauth/authorize",
        opts=FAST,
        progress=quiet,
        human=no_human,
        end=end,
        clock=lambda: 1.0,
    )
    made._mail = mail  # type: ignore[method-assign,assignment]
    return made


def test_logins_sharing_a_mailbox_take_turns_from_the_address_to_the_mail() -> None:
    order: list[str] = []

    async def main() -> list[str]:
        end = asyncio.get_running_loop().time() + 5
        first, second = _sharing("first", order, end, 0.1), _sharing("second", order, end)
        codes = list(await asyncio.gather(first.run(), second.run()))
        assert not first.lock.locked()
        await first.lock.acquire()  # a login that holds the mailbox past the other's time
        late = _sharing("late", order, asyncio.get_running_loop().time() + 0.05)
        with pytest.raises(AutomationFailed, match="mail_timeout"):
            await late.run()
        first.lock.release()
        return codes

    assert asyncio.run(main()) == ["C#S", "C#S"]
    assert order == ["first reads", "second reads"]


def test_an_unexpected_error_in_the_automation_is_a_browser_failure() -> None:
    class Broken(Scripted):
        async def goto(self, url: str) -> None:
            raise RuntimeError("boom")

    async def main() -> None:
        await automation.authorize(
            "https://x.example/",
            PLAN,
            sandbox=Broken([page("unknown")]),
            opts=FAST,
            progress=lambda _s: asyncio.sleep(0),
            human=lambda _b, _p: asyncio.sleep(0),
            budget=1.0,
            clock=lambda: 0.0,
        )

    with pytest.raises(AutomationFailed) as failed:
        asyncio.run(main())
    assert (failed.value.reason, failed.value.answer) == ("RuntimeError", "browser_failed")


def test_only_the_owners_click_gives_the_check_more_time() -> None:
    flow = Flow([follow({"click": {"x": 0.5, "y": 0.5}}, agent=True) for _ in range(200)])
    box = Scripted([page("challenge")], picture=SHOT)
    with pytest.raises(AutomationFailed, match="human_check"):
        check_human(flow, box, opts=dataclasses.replace(FAST, verify_wait=0.2))
    assert box.actions == []


def test_the_page_recognition_never_reads_the_markers_of_the_double() -> None:
    assert "data-page" not in pages.CLASSIFY


def test_consents_count_from_the_person_and_the_persons_agent_with_full_access_alone() -> None:
    """The consents of a new account count from a person (`Incoming.person`): the owner, or for the login of an
    organization's subscription an active admin with its own identity (ADR-1892) - and from that person's agent with
    full access (ADR-4749 D10, ADR-5431), after the hub said once more that it still serves the request. From every
    other agent they are dropped, and for an agent revoked meanwhile the login fails before anything is registered."""
    lines: list[str] = []
    log = SimpleNamespace(write=lines.append, flush=lambda: None)
    config = SimpleNamespace(login_automation=True)
    stored = requests.Stored("a@x.example", (BOX, "a@x.example"))
    account = {"name": "Ada", "consents": ["terms", "age"]}
    asked: list[str] = []

    def flow(user: str, owner: str = "alice", *, full: bool = False, closed: str | None = None) -> Any:
        async def confirm() -> None:
            asked.append(user)
            if closed is not None:
                raise RequestClosed(closed)

        return SimpleNamespace(
            id="req-1",
            user=owner,
            request=SimpleNamespace(user=user, person=user in ("alice", "admin"), agent_of="alice"),
            context=SimpleNamespace(config=config, log=log),
            full_agent=lambda: full,
            confirm=confirm,
        )

    async def main() -> tuple[Any, ...]:
        wanted = {"account": account}
        found = [
            await requests._plan(flow("agent"), wanted, stored),
            await requests._plan(flow("alice"), wanted, stored),
            await requests._plan(flow("admin", owner="org"), wanted, stored),
            await requests._plan(flow("full-agent", full=True), wanted, stored),
            await requests._plan(flow("full-agent", owner="org", full=True), wanted, stored),
        ]
        with pytest.raises(requests.Failed) as refused:
            await requests._plan(flow("revoked-agent", full=True, closed="key_revoked"), wanted, stored)
        unanswered = []
        for code in ("hub_unreachable", "unavailable", "rate_limited"):
            with pytest.raises(requests.Failed) as silent:
                await requests._plan(flow("full-agent", full=True, closed=code), wanted, stored)
            unanswered.append(silent.value.code)
        return (*found, refused.value.code, unanswered)

    by_agent, by_user, by_admin, by_full, by_full_admin, revoked, unanswered = asyncio.run(main())
    assert by_agent.account == {"name": "Ada"}
    assert by_user.account == by_admin.account == account
    assert by_full.account == by_full_admin.account == account
    assert revoked == "forbidden"
    # a hub that gives no answer refused nobody: the login fails as unreachable, never for want of a right
    assert unanswered == ["upstream_unreachable"] * 3
    # only an agent's consents make the device ask the hub again, and the journal names the agent and its person
    assert asked == ["full-agent", "full-agent", "revoked-agent", "full-agent", "full-agent", "full-agent"]
    assert lines == [
        "runner.login consents_ignored request_id=req-1\n",
        "runner.login consents_by_agent agent=full-agent person=alice request_id=req-1\n",
        "runner.login consents_by_agent agent=full-agent person=alice request_id=req-1\n",
        "runner.login consents_refused reason=closed request_id=req-1\n",
        *["runner.login consents_refused reason=hub_unanswered request_id=req-1\n"] * 3,
    ]
    # a person's consents hold by the person; only an agent's are asked for again before they are submitted
    assert by_agent.allowed is by_user.allowed is by_admin.allowed is None
    assert by_full.allowed is not None and by_full_admin.allowed is not None


def test_an_agents_consents_are_submitted_only_while_its_full_access_and_its_request_hold() -> None:
    """Full access by the device's verified log and the hub's word that it still serves the request hold at the moment
    the consents of a new account are submitted (ADR-5431 section 2): the device asks both again directly before it
    ticks a box or presses the button. An agent that lost full access or was revoked since the plan was made submits
    nothing, and the login ends with the code instead of being handed to anybody; a hub without an answer refuses
    nobody and submits nothing either."""
    lines: list[str] = []
    state: dict[str, Any] = {"full": True, "closed": None}
    asked: list[str] = []
    boxes = [{"mark": "box-0", "kind": "terms", "required": True, "checked": False}]
    made: list[Scripted] = []

    async def confirm() -> None:
        asked.append("hub")
        if state["closed"] is not None:
            raise RequestClosed(str(state["closed"]))

    async def respond(_body: dict[str, object]) -> None:
        return None

    async def box(_flow: Any, _url: str, _workdir: Path) -> Scripted:
        made.append(Scripted([page("register", boxes=boxes, marks=["name", "submit"]), page("code", code="C#S")]))
        return made[-1]

    flow: Any = SimpleNamespace(
        id="req-1",
        user="alice",
        request=SimpleNamespace(user="full-agent", person=False, agent_of="alice"),
        context=SimpleNamespace(
            config=SimpleNamespace(login_automation=True),
            log=SimpleNamespace(write=lines.append, flush=lambda: None),
        ),
        full_agent=lambda: state["full"],
        confirm=confirm,
        remaining=lambda: 30.0,
        respond=respond,
    )
    opts = dataclasses.replace(FAST, sandbox=box)
    stored = requests.Stored("a@x.example", (BOX, "a@x.example"))
    wanted = {"account": {"name": "Ada", "consents": ["terms"]}}

    async def login(full: bool, closed: str | None) -> str:
        state.update(full=True, closed=None)
        plan = await requests._plan(flow, wanted, stored)
        assert plan is not None
        state.update(full=full, closed=closed)  # what changed between the plan and the page of the new account
        return await requests._automate(flow, "https://x.example/oauth/authorize", plan, opts, Path("."), extended=True)

    async def main() -> list[str]:
        codes = [await login(True, None)]
        for full, closed in ((False, None), (True, "key_revoked"), (True, "hub_unreachable")):
            with pytest.raises(requests.Failed) as failed:
                await login(full, closed)
            codes.append(failed.value.code)
        return codes

    assert asyncio.run(main()) == ["C#S", "forbidden", "forbidden", "upstream_unreachable"]
    served, lost, revoked, silent = made
    ticked = ["click [data-agent-login='box-0']", "click [data-agent-login='submit']"]
    assert served.actions[-2:] == ticked
    for refused in (lost, revoked, silent):
        assert not any(action.startswith("click") for action in refused.actions)
    # once for the plan and once before the submit; an agent without full access in the log is refused by the log alone
    assert asked == ["hub", "hub", "hub", "hub", "hub", "hub", "hub"]
    assert "runner.login consents_refused reason=no_full_access request_id=req-1\n" in lines


def test_an_e_mail_page_seen_again_keeps_the_mailbox() -> None:
    script = [
        page("email", marks=["email", "continue"]),
        page("challenge"),
        page("email", marks=["email", "continue"]),
        page("check_email"),
        page("code", code="C#S"),
    ]
    box = Scripted(script)
    assert drive(box, PLAN, mail=link_mail)[0] == "C#S"
    assert box.actions.count("type [data-agent-login='email'] a@x.example") == 2
