"""The browser sandbox of one subscription login (KOR-73, ADR-100 section 3; 05-runner.md section 11.3).

Every automatic login drives its own browser, nothing is shared between logins:

- `HelperSandbox` (`LOGIN_SANDBOX=vm`, the default): an ordinary work VM of this device (`WorkVms.obtain_login`, scope
  `login`), the same one a session gets, out of the same queue, driven through the platform browser helper of ADR-085
  (`sudo -n workvm-browser call`, one JSON request on stdin, one untrusted answer checked by
  `browser_helper.parse_answer`). `close` deletes the VM (`login_ended`, shielded from cancellation by
  `WorkVms.delete`).
- `ProcessSandbox` (`LOGIN_SANDBOX=process`, which counts only in `TEST_MODE`: the hermetic end-to-end topology; no
  login's browser runs on a runner device's host): a headless Chromium (Playwright for Python, extra `login`) with its
  own profile directory below the login's working directory, removed with it. When `SSL_CERT_FILE` names a private CA
  (the hermetic doubles), Chromium accepts exactly the key of the authorize origin verified against it.
- `ContainerSandbox` (`LOGIN_SANDBOX=container`, `login.container`): the browser of one login in a container of its own
  on the central executor's Linux host, removed with the login; the page calls are those of `ProcessSandbox`. No login
  reaches it any more (owner decision of 2027-01-02, ADR-538 section 2): the hub sends that host none, the executor
  starts none itself and answers one it gets all the same with the link (`requests._sandbox`). It stays until a
  following change removes it.

Both answer the same calls: `goto`, `evaluate` (the JSON text of a script's value), `type` and `click` at a CSS
selector, `click_at` a viewport point, `picture` (the visual viewport without scrollbars, the `view` of
`pages.CLASSIFY`, as JPEG, at most `IMAGE_BYTES`, or None) and `observe`
(a script's value and the picture of the same moment, one helper call in the work VM). Every
failure is `SandboxError` with a short reason (never a page text or secret); the automation treats it as
`browser_failed`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import json
import os
import socket
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_runner.vnc.screen import VmScreen
from agent_runner.workvm.browser_helper import (
    ANSWER_LIMIT,
    Answer,
    Image,
    call_argv,
    parse_answer,
    parse_picture,
    picture_request,
)
from agent_runner.workvm.browser_live import spawn_process
from agent_runner.workvm.jobs import ShellResult, WorkVmError

IMAGE_BYTES = 100 * 1024
QUALITIES = (60, 45, 30)
CALL_TIMEOUT = 27.0
TLS_TIMEOUT = 10.0
BROWSERS_DIR = "ms-playwright"
"""Chromium of the platform install profile, below the runner home (`profile.py`)."""


class SandboxError(Exception):
    """The sandbox could not run a call (`reason`, a short word for the log)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Picture:
    width: int
    height: int
    jpeg: bytes

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.jpeg).hexdigest()


class Sandbox(Protocol):
    async def goto(self, url: str) -> None: ...

    async def evaluate(self, script: str) -> str: ...

    async def type(self, target: str, text: str) -> None: ...

    async def click(self, target: str) -> None: ...

    async def click_at(self, x: float, y: float) -> None: ...

    async def picture(self) -> Picture | None: ...

    async def close(self) -> None: ...


# --- the work VM --------------------------------------------------------------------------------------------------

Run = Callable[[bytes], Awaitable[ShellResult]]


class HelperSandbox:
    """A sandbox behind the platform browser helper; `run` sends one `call` request, `release` ends the sandbox."""

    def __init__(self, run: Run, release: Callable[[], Awaitable[None]], screen: Any = None) -> None:
        self.run = run
        self.release = release
        self.screen = screen
        """The VM's screen (`agent_runner.vnc.screen.VmScreen`), offered to the owner by a check for humans."""
        self.last: Answer | None = None

    async def _call(
        self, tool: str, arguments: dict[str, Any], *, picture: bool = False
    ) -> tuple[Answer, Image | None]:
        """One helper call; with `picture` the answer carries the viewport JPEG (`browser_helper.picture_request`)."""
        request = {**arguments, "snapshot": False}
        payload = (
            picture_request(tool, request) if picture else json.dumps({"tool": tool, "arguments": request}).encode()
        )
        try:
            result = await self.run(payload)
            answer = parse_answer(result)
            image = parse_picture(result) if picture else None
        except WorkVmError:
            raise SandboxError("helper_invalid") from None
        self.last = answer
        if not answer.ok:
            raise SandboxError("action_failed")
        return answer, image

    async def goto(self, url: str) -> None:
        await self._call("browser_navigate", {"url": url})

    async def evaluate(self, script: str) -> str:
        return (await self._call("browser_evaluate", {"expression": script}))[0].result or "null"

    async def type(self, target: str, text: str) -> None:
        await self._call("browser_type", {"target": target, "text": text})

    async def click(self, target: str) -> None:
        await self._call("browser_click", {"target": target})

    async def click_at(self, x: float, y: float) -> None:
        await self._call("browser_click", {"x": x, "y": y})

    async def picture(self) -> Picture | None:
        """The viewport for a check for humans; only this call and `observe` ask the helper for a picture, and it goes
        to the hub's relay only, never into a stored response or event (ADR-100 amendment of 2026-12-12)."""
        image = (await self._call("browser_evaluate", {"expression": "0"}, picture=True))[1]
        return None if image is None else Picture(image.width, image.height, image.jpeg)

    async def observe(self, script: str) -> tuple[str, Picture | None]:
        """`evaluate(script)` and the picture of the same moment in one helper call: a check for humans looks at the
        page once per round instead of twice (each call goes through the VM's shell, 2026-12-22)."""
        answer, image = await self._call("browser_evaluate", {"expression": script}, picture=True)
        picture = None if image is None else Picture(image.width, image.height, image.jpeg)
        return answer.result or "null", picture

    async def close(self) -> None:
        await self.release()


async def vm_sandbox(workvms: Any, request_id: str, log: Callable[[str], None], *, patience: float) -> HelperSandbox:
    """A work VM for the request, which waits in the device's queue like a session's (`SandboxError("no_sandbox")` when
    the device gives none within `patience` seconds)."""
    # imported here: the operations import the login
    from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

    try:
        vm = await workvms.obtain_login(request_id, patience=patience)
    except OperationFailed as failed:
        log(f"sandbox_unavailable error={failed.code}")
        raise SandboxError("no_sandbox") from None
    shell = workvms.deps.shell_for(vm)

    async def run(payload: bytes) -> ShellResult:
        result: ShellResult = await shell(call_argv(), stdin=payload, timeout=CALL_TIMEOUT, limit=ANSWER_LIMIT + 1)
        return result

    async def release() -> None:
        await workvms.delete(vm, reason="login_ended")

    async def spawn(argv: Any) -> Any:
        return await spawn_process(shell, argv)

    return HelperSandbox(run, release, VmScreen(shell, spawn))


# --- a browser process of the device ------------------------------------------------------------------------------


def server_pin(url: str) -> str | None:
    """`base64(sha256(SPKI))` of the origin's certificate verified against `SSL_CERT_FILE`; None without that variable
    or for a plain-HTTP origin. Raises `ssl.SSLError`/`OSError` when the certificate does not verify."""
    parts = urlsplit(url)
    if not os.environ.get("SSL_CERT_FILE") or parts.scheme != "https":
        return None
    host = parts.hostname or ""
    context = ssl.create_default_context()
    with (
        socket.create_connection((host, parts.port or 443), timeout=TLS_TIMEOUT) as raw,
        context.wrap_socket(raw, server_hostname=host) as tls,
    ):
        der = tls.getpeercert(binary_form=True)
    assert der is not None
    key = x509.load_der_x509_certificate(der).public_key()
    spki = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")


def use_browsers(home: Path) -> None:
    """Point Playwright at the Chromium the platform profile installed below the runner home, unless the environment
    names a location already (the daemon runs as the runner account, not as the installing administrator)."""
    installed = home / BROWSERS_DIR
    if installed.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(installed))


def load_playwright(factory: Callable[[], Callable[[], Any]] | None) -> Callable[[], Any]:
    """`async_playwright` of the `login` extra; `SandboxError("extra_missing")` when it is not installed."""
    try:
        if factory is not None:
            return factory()
        starter: Callable[[], Any] = importlib.import_module("playwright.async_api").async_playwright
    except ImportError:
        raise SandboxError("extra_missing") from None
    return starter


VIEW_SCRIPT = "[visualViewport.width, visualViewport.height]"
"""The visual viewport in CSS pixels without scrollbars (`pages.CLASSIFY`'s `view`)."""


def _view(found: object, viewport: Any) -> tuple[int, int]:
    """The whole CSS pixels of the visual viewport; the page's viewport when the page answered no size."""
    if (
        isinstance(found, list)
        and len(found) == 2
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) and item >= 1 for item in found)
    ):
        return int(found[0]), int(found[1])
    size = viewport or {"width": 0, "height": 0}
    return int(size["width"]), int(size["height"])


class ProcessSandbox:
    """One headless Chromium process with its own profile (module docstring)."""

    def __init__(self, manager: Any, context: Any, page: Any, timeout: float) -> None:
        self.manager = manager
        self.context = context
        self.page = page
        self.timeout_ms = timeout * 1000

    @classmethod
    async def start(cls, starter: Callable[[], Any], profile_dir: Path, url: str, timeout: float) -> ProcessSandbox:
        manager = starter()
        try:
            pin = await asyncio.to_thread(server_pin, url)
            args = [] if pin is None else [f"--ignore-certificate-errors-spki-list={pin}"]
            playwright = await manager.__aenter__()
            context = await playwright.chromium.launch_persistent_context(str(profile_dir), headless=True, args=args)
            page = await context.new_page()
        except Exception as exc:
            await manager.__aexit__(None, None, None)
            raise SandboxError(type(exc).__name__) from None
        return cls(manager, context, page, timeout)

    async def _do(self, work: Awaitable[Any]) -> Any:
        try:
            return await work
        except Exception as exc:
            raise SandboxError(type(exc).__name__) from None

    async def goto(self, url: str) -> None:
        await self._do(self.page.goto(url, timeout=self.timeout_ms))

    async def evaluate(self, script: str) -> str:
        value = await self._do(self.page.evaluate(script))
        return json.dumps(value)

    async def type(self, target: str, text: str) -> None:
        await self._do(self.page.fill(target, text, timeout=self.timeout_ms))

    async def click(self, target: str) -> None:
        await self._do(self.page.click(target, timeout=self.timeout_ms))

    async def click_at(self, x: float, y: float) -> None:
        await self._do(self.page.mouse.click(x, y))

    async def picture(self) -> Picture | None:
        """The visual viewport as JPEG: the area `pages.CLASSIFY` names as `view`, to which the owner's click is scaled.
        A browser with a window (the login container's, 2026-12-24) draws scrollbars on a page that scrolls; a picture
        of the whole viewport would hold them and the click would land beside its point."""
        width, height = _view(await self._do(self.page.evaluate(VIEW_SCRIPT)), self.page.viewport_size)
        clip = {"x": 0, "y": 0, "width": width, "height": height} if width > 0 and height > 0 else None
        for quality in QUALITIES:
            data: bytes = await self._do(self.page.screenshot(type="jpeg", quality=quality, clip=clip))
            if len(data) <= IMAGE_BYTES:
                return Picture(width, height, data)
        return None

    async def observe(self, script: str) -> tuple[str, Picture | None]:
        """`evaluate(script)` and the picture (`HelperSandbox.observe`); here both are local calls."""
        return await self.evaluate(script), await self.picture()

    async def close(self) -> None:
        try:
            await self.context.close()
        finally:
            await self.manager.__aexit__(None, None, None)
