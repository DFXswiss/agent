"""A person's agent operates a sandbox browser directly (ADR-5285; 11-agent-access.md section 8.4, 13-work-vm.md
section 13): `browser open`, one command per action, `browser run` for several steps and `browser close`.

- **The sandbox.** `browser open` without `--session` creates a task whose session starts without a prompt (as
  `window new` does), so no model works in it, waits for the session's device and opens the platform browser there. With
  `--session` it opens the browser of a session that exists. `browser close` closes the browser, and the task as well
  when `browser open` created it and nobody prompted it (`_made_here`): the hub closes the task only for its owner and
  only as long as it holds no prompt (`unprompted`), decided in one step with the prompts of the task. Otherwise the
  session's device closes the browser, for the owner alone, and the task stays.
- **The conversation.** Each command sends `browser.operate {session}` to the session's device (its own slot, so two
  commands never replace each other), joins the hub's tunnel of the request (`GET /v1/vnc/{request}`) and sends its
  steps as messages (`agent_runner.vnc.messages`). The device runs each step through the code of a session's `browser_*`
  call and answers it. The hub relays records it cannot open.
- **Steps** (`STEPS`). `browser run` reads a JSON list of `{"do": <command>, ...}` from stdin. Each is checked by the
  rules the device has for it (`agent_runner.workvm.browser_rules`) before the first one runs. They run in order; the
  first that fails ends the run (`browser_failed` `action_failed` with the steps done before it). Only the last step
  answers the page's snapshot unless a step asks for its own (`"snapshot": true`).
- **Files.** A step names a file by its plain name only; `--file` names the files that may be read and `--output` the
  file or, for `browser run`, the directory to write. So the text on stdin never names a path of this computer, and the
  path rules of a platform session (`relay.PATH_OPTIONS`) hold.
- **Secrets.** `type` takes a vault item and field instead of a text. This process opens the item with the user's own
  key, seals the value with the item's `url` to the key of the browser's helper (`seal_secret`) and sends only that; the
  device hands it on. The value is in no result, no error and no output. The helper types it only into a field of the
  origin of that `url`.
- **A check for humans** is never answered here (ADR-100). The answer names it at once (`human_check`) with what to do
  (`HUMAN_NOTE`).
- **The hand-over** (`browser handover`). The same browser opens on the user's screen, as with `agent-platform vnc`;
  the command returns when the user closes the viewer, with the page as it is then, and the agent goes on in it. The
  user has to do nothing to keep the screen open; it ends after the 15 minutes of its request at the latest.
- **The actual state.** Whether a browser can be opened or operated is asked of the session's device, never read from
  the states the hub shows, which may come late; the hub only names the device. A sandbox `browser open` made that
  ends, or whose session the device does not have or has with a VM that stands still, is closed and replaced once.
- **Lifetime.** Every step starts the browser's idle time again; `closes_at` says when it ends without a further one.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_platform import browser, refusals, tasks, vault, vnc
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.devicereq import (
    ENDED,
    OPERATE_KIND,
    device_keys,
    home_wg,
    progress,
    read,
    submit,
)
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_all, pull, uuid_argument
from agent_platform.hub import segment
from agent_platform.hubend import Unjoined, steady
from agent_platform.orgs import find_org
from agent_platform.sessions import session_row, task_close
from agent_platform.terminal import device_features
from agent_platform.vnc import PAIR_SECONDS, PAIRED
from agent_platform.weblinks import task_url
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.vnc.messages import Channel, ChannelEnded
from agent_runner.vnc.tunnel import CLIENT, SocketClosed, Tunnel, TunnelBroken
from agent_runner.workvm.browser_rules import SEALED, step_valid

FEATURE = "browser.operate"
"""The feature of a device whose runner serves `browser.operate` (`agent_runner.sync.ws.FEATURES`)."""
TITLE = "Browser of an agent ({task})"
"""The title of a task `browser open` creates, with the end of the task's own ID; `browser close` knows the task by it
(`_made_here`)."""
SECRET_INFO = P + b"browser-secret\x00"
"""The HPKE info of a sealed secret (`images/workvm/files/usr/local/bin/workvm-browser`)."""
SEAL_BYTES = 48
"""What sealing adds to a text: the sender's public key and the tag."""
POLL_SECONDS = 0.5
OFFER_SECONDS = 120.0
"""How long the tool waits for the device to offer the conversation: longer than the device waits for a session the hub
placed there a moment ago (`agent_runner.workvm.requests.SESSION_SECONDS`)."""
OPEN_WAIT_S, OPEN_WAIT_MAX_S = 600, 900
"""How long `browser open` waits for the session and its browser by default and at most."""
ANSWER_SECONDS = 180.0
"""How long the tool waits for the answer of an action: the helper's own limit, and the start of a fresh sandbox when
the browser's one was lost."""
REASON_SECONDS = 5.0
SECRET_CHARACTERS = 4096
"""The most UTF-16 units of a value the browser's helper types (`SECRET_LIMIT` there)."""
UPLOAD_BYTES = 100 * 1024 * 1024
"""The browser's limit of one upload (`agent_runner.workvm.browser.UPLOAD_BYTES`)."""
MAX_STEPS = 100
FINAL = frozenset({"stopped", "failed"})
"""The states of a session that will never have a browser (again)."""
WIDGET, PAGE = "widget", "page"
HUMAN_NOTE = (
    "The page shows a check for humans. The platform never answers one: let your user do it on the screen "
    "(`agent-platform browser handover --session {session}`), then go on in the same browser."
)
_TARGET = frozenset({"target"})
STEPS: Mapping[str, tuple[frozenset[str], frozenset[str]]] = {
    "navigate": (frozenset(), frozenset({"url", "history", "query", "wait_until"})),
    "snapshot": (frozenset(), frozenset()),
    "click": (frozenset(), frozenset({"target", "x", "y", "double", "button"})),
    "hover": (_TARGET, frozenset()),
    "type": (_TARGET, frozenset({"text", "item", "field", "submit", "clear"})),
    "select": (_TARGET | {"values"}, frozenset()),
    "press": (frozenset({"key"}), frozenset()),
    "scroll": (frozenset(), frozenset({"target", "dy"})),
    "wait": (frozenset(), frozenset({"text", "gone", "url", "ms", "timeout_ms"})),
    "screenshot": (frozenset({"output"}), frozenset({"full_page"})),
    "tabs": (frozenset({"action"}), frozenset({"index", "url"})),
    "upload": (_TARGET | {"files"}, frozenset()),
    "download": (frozenset({"output"}), frozenset({"target", "url"})),
    "evaluate": (frozenset({"expression"}), frozenset()),
    "dialog": (frozenset({"action"}), frozenset({"text"})),
}
"""The steps with their required and optional fields; `snapshot` is a field of every one but the step `snapshot`. The
values are those of the `browser_*` tools (`contracts/mcp/objects.json`, `_checked`); `output`, `files`,
`item` and `field` are the tool's own (module docstring)."""

Sleep = Callable[[float], None]


# --- steps ---


@dataclass
class Step:
    """One step: the device's tool with its arguments and what this computer adds."""

    do: str
    arguments: dict[str, Any]
    files: list[Path] = field(default_factory=list)
    output: Path | None = None
    item: str | None = None
    item_field: str = "password"

    @property
    def tool(self) -> str:
        return self.do if self.do in ("open", "close", "key") else f"browser_{self.do}"


def _wrong(reason: str, **where: object) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason, **where)


def _plain(name: object, **where: object) -> str:
    """A plain file name of a step (module docstring, files)."""
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\0" in name:
        raise _wrong("step_file", **where)
    return name


@dataclass(frozen=True)
class Local:
    """The files of this computer the command line named: those `files` may be read, `output` is the file to write, or
    with `several` the directory for the files of several steps."""

    files: Sequence[str] = ()
    output: str | None = None
    several: bool = False

    def path_to_read(self, name: str, **where: object) -> Path:
        found = [Path(path) for path in self.files if os.path.basename(path) == name]
        if len(found) != 1:  # not named by `--file`, or two files of that name
            raise _wrong("step_file", **where, file=name)
        return found[0]

    def path_to_write(self, name: object, **where: object) -> Path:
        if self.output is None:
            raise _wrong("step_output", **where)
        return Path(self.output) / _plain(name, **where) if self.several else Path(self.output)


def checked_step(entry: object, local: Local, **where: object) -> Step:
    """The step of an object `{"do", ...}`; `invalid_argument` with what is wrong with it otherwise."""
    if not isinstance(entry, dict) or not isinstance(entry.get("do"), str) or entry["do"] not in STEPS:
        raise _wrong("step_unknown", **where)
    do = str(entry["do"])
    required, optional = STEPS[do]
    given = set(entry) - {"do"}
    allowed = required | optional | (frozenset() if do == "snapshot" else {"snapshot"})
    if not required <= given <= allowed:
        names = sorted(required - given) or sorted(given - allowed)
        raise _wrong("step_field", **where, do=do, fields=names)
    arguments = {name: value for name, value in entry.items() if name not in ("do", "output", "files", "item", "field")}
    step = Step(do, arguments)
    if "output" in entry:
        step.output = local.path_to_write(entry["output"], **where)
    if "files" in entry:
        named = entry["files"] if isinstance(entry["files"], list) else [None]
        names = [_plain(name, **where) for name in named]
        step.files = [local.path_to_read(name, **where) for name in names]
        arguments["paths"] = names
        if not names or _size(step.files, **where) > UPLOAD_BYTES:
            raise _wrong("step_file", **where)
    if do == "type":
        if ("text" in entry) == ("item" in entry) or ("field" in entry and "item" not in entry):
            raise _wrong("type_source", **where)
        if "item" in entry:
            step.item = uuid_argument(str(entry["item"]))
            step.item_field = str(entry.get("field", step.item_field))
    return _checked(step, **where)


def _checked(step: Step, /, **where: object) -> Step:
    """The step when the device will take its arguments; `invalid_argument` `step_value` otherwise. A sealed value,
    which there is only once the conversation runs, is stood for; `secret_of` checks its length."""
    arguments = step.arguments if step.item is None else {**step.arguments, "secret": SEALED}
    if not step_valid(step.tool, arguments):
        raise _wrong("step_value", **where, do=step.do)
    return step


def _size(files: Sequence[Path], **where: object) -> int:
    try:
        return sum(path.stat().st_size for path in files)
    except OSError:
        raise _wrong("file_unreadable", **where) from None


def parse_steps(text: str, local: Local) -> list[Step]:
    """The steps of `browser run` (module docstring), each checked before the first one runs."""
    try:
        entries = json.loads(text)
    except (ValueError, RecursionError):
        raise _wrong("steps") from None
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_STEPS:
        raise _wrong("steps")
    steps = [checked_step(entry, local, step=number) for number, entry in enumerate(entries, 1)]
    for step in steps[:-1]:
        if step.do != "snapshot":
            step.arguments.setdefault("snapshot", False)
    return steps


# --- secrets ---


@dataclass(frozen=True, repr=False)
class Secret:
    """A value of a vault item and the item's `url`, whose origin alone it may be typed into; its text never shows
    either way (no `repr`)."""

    url: str
    value: str


def web_address(url: object) -> bool:
    """Whether an item's `url` is an `https` address with a host. Its origin is read by the browser's
    helper."""
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        return parts is not None and parts.scheme == "https" and bool(parts.hostname)
    except ValueError:
        return False


def secret_of(account: Account, item_id: str, name: str) -> Secret:
    """The field `name` of the vault item, opened with the user's own key (module docstring, secrets)."""
    meta = vault.fetch(account, item_id)
    if meta.get("revoked_at") is not None or _past(meta.get("expires_at")):
        raise _wrong("item_ended", item_id=item_id)
    try:
        _header, body = vault.open_item(account, meta)
    except vault.Unverifiable as error:
        raise unverified(error.code) from None
    fields = body["fields"]
    url, value = fields.get("url"), fields.get(name)
    if not web_address(url):
        raise _wrong("item_url", item_id=item_id)
    if name == "url" or not isinstance(value, str):
        raise _wrong("item_field", item_id=item_id, fields=sorted(set(fields) - {"url"}))
    secret = Secret(str(url), value)
    if not _typable(secret):
        raise _wrong("item_length", item_id=item_id)
    return secret


def _plaintext(secret: Secret) -> bytes:
    return json.dumps({"url": secret.url, "value": secret.value}, ensure_ascii=False).encode("utf-8")


def _typable(secret: Secret) -> bool:
    """Whether the helper takes a value of this length and the device the step that carries it sealed."""
    units = len(secret.value.encode("utf-16-le")) // 2
    sealed = "A" * len(b64u_encode(bytes(len(_plaintext(secret)) + SEAL_BYTES)))
    return 1 <= units <= SECRET_CHARACTERS and step_valid("browser_type", {"target": "e1", "secret": sealed})


def _past(value: object) -> bool:
    if value is None:
        return False
    try:
        return parse_time(value) <= datetime.now(UTC)
    except CryptoError:
        raise unverified("response_invalid") from None


def seal_secret(key: str, secret: Secret) -> str:
    """The secret sealed to the public key of the browser's helper."""
    try:
        public = b64u_decode(key, 32)
    except CryptoError:
        raise PlatformError("browser_failed", reason="answer_invalid") from None
    return b64u_encode(hpke.seal(public, SECRET_INFO, _plaintext(secret)))


# --- the conversation ---


@dataclass(frozen=True)
class Options:
    """The seams of a conversation (tests replace them)."""

    connect: Callable[..., contextlib.AbstractAsyncContextManager[Any]] = websocket_connect
    poll: float = POLL_SECONDS
    answer: float = ANSWER_SECONDS
    sleep: Sleep = time.sleep
    clock: Callable[[], float] = time.monotonic


OPTIONS = Options()


class Ended(Exception):
    """The conversation ended before the answer of a step came; `sent`: whether the step may have run."""

    def __init__(self, sent: bool) -> None:
        super().__init__(sent)
        self.sent = sent


@dataclass
class Talk:
    """The open conversation: sends steps and takes their answers."""

    channel: Channel
    secrets: Mapping[tuple[str, str], Secret]
    seconds: float
    key: str | None = None

    async def ask(self, step: Step, seconds: float | None = None) -> dict[str, Any]:
        """The device's answer of one step, its file written; `PlatformError` for one the device refused."""
        arguments = dict(step.arguments)
        if step.item is not None:
            if self.key is None:
                self.key = str((await self.ask(Step("key", {})))["key"])
            arguments["secret"] = seal_secret(self.key, self.secrets[step.item, step.item_field])
        message: dict[str, Any] = {"tool": step.tool, "arguments": arguments}
        try:
            contents = [path.read_bytes() for path in step.files]
        except OSError:
            raise _wrong("file_unreadable") from None
        if contents:
            message["files"] = [
                {"name": name, "bytes": len(data)} for name, data in zip(arguments["paths"], contents, strict=True)
            ]
        sent = False
        try:
            await self.channel.send(message)
            sent = True
            for data in contents:
                await self.channel.write(data)
            return await asyncio.wait_for(self._answer(step), seconds or self.seconds)
        except (ChannelEnded, SocketClosed, TunnelBroken, OSError, TimeoutError) as error:
            raise Ended(sent) from error

    async def _answer(self, step: Step) -> dict[str, Any]:
        answer = await self.channel.receive()
        if answer.get("ok") is not True:
            error = answer.get("error")
            named = error if isinstance(error, dict) else {}
            code = str(named.get("code"))
            reason = {"not_found": "no_browser", "params_invalid": "step_invalid"}.get(code, "refused")
            raise PlatformError("browser_failed", reason=reason, message=str(named.get("message")))
        result, file = answer.get("result"), answer.get("file")
        if not isinstance(result, dict):
            raise PlatformError("browser_failed", reason="answer_invalid")
        if isinstance(file, dict) and type(file.get("bytes")) is int and step.output is not None:
            data = bytearray()
            async for piece in self.channel.read(file["bytes"]):
                data += piece
            written = browser._write(str(step.output.parent), step.output.name, bytes(data))
            return {**result, "file": {"name": file.get("name"), **written}}
        return result


Conversation = Callable[[Talk], Awaitable[dict[str, Any]]]


def _offer(
    account: Account, prepared: dict[str, Any], deadline: float, options: Options, end: float = math.inf
) -> dict[str, Any]:
    """The device's offer of the conversation, or how the request ended instead. It is asked for a last time when
    `deadline` of the clock is over, but no read starts at or after `end`."""
    found: dict[str, Any] = {"step": "waiting"}
    while options.clock() < end:
        view = read(account, prepared)
        found = progress(view)
        if found["step"] != "waiting" or view["state"] in ENDED or options.clock() >= deadline:
            break
        options.sleep(max(0.0, min(options.poll, end - options.clock())))
    return found


def _device(
    account: Account, session: str, row: Mapping[str, Any], in_time: Callable[[], None] = lambda: None
) -> tuple[str, Any]:
    """The session's device with its keys, when it can serve a conversation; `in_time` raises before a read that would
    start too late."""
    device = row.get("device_id")
    if not isinstance(device, str) or row.get("state") in FINAL:
        raise PlatformError("no_device", reason="session_not_running", session_id=session)
    in_time()
    keys = device_keys(account, device)
    in_time()  # first: the keys are missing as well when a log came too late to be read
    if keys is None:
        raise PlatformError("no_device", reason="device_not_assigned")
    if FEATURE not in device_features(account, device):
        raise PlatformError("no_device", reason="device_outdated")
    return device, keys


def converse(
    account: Account,
    session: str,
    conversation: Conversation,
    *,
    secrets: Mapping[tuple[str, str], Secret] | None = None,
    options: Options | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Hold one conversation with the session's device (module docstring); `browser_failed` with its cause when it does
    not come about or ends before its last answer. With a `deadline` nothing is awaited beyond it - not the offer, a
    further try of the tunnel, the other end or the device's word for a failure - and no step is sent after it."""
    opts = options or OPTIONS

    end = math.inf if deadline is None else deadline

    def late() -> bool:
        return opts.clock() >= end

    def in_time() -> None:
        if late():
            raise PlatformError("browser_failed", reason="not_offered", failure="timeout")

    in_time()
    target = _device(account, session, session_row(account, session)["session"], in_time)
    in_time()
    prepared = submit(account, target, OPERATE_KIND, {"session": session}, slot=uuid7())
    found = _offer(account, prepared, opts.clock() + OFFER_SECONDS, opts, end)
    if found["step"] != "operate":
        cause = str(found.get("code") or found.get("reason") or "timeout")
        raise PlatformError("browser_failed", reason="not_offered", failure=cause, request_id=prepared["id"])
    path = f"/v1/vnc/{segment(prepared['id'])}"

    def begin() -> None:
        if late():
            raise Ended(False)

    def reach(url: str, headers: Mapping[str, str]) -> Any:
        begin()  # also before a further try of `steady`
        return opts.connect(url, headers, start=begin)

    connect = steady(lambda: account.upgrade(path), reach)
    url, headers = account.upgrade(path)
    tunnel = Tunnel(b64u_decode(found["key"], 32), prepared["id"], CLIENT)

    async def hold() -> dict[str, Any]:
        begin()
        async with contextlib.AsyncExitStack() as stack:
            async with asyncio.timeout(None if deadline is None else max(0.0, deadline - opts.clock())):
                socket = await stack.enter_async_context(connect(url, headers))
                paired = await asyncio.wait_for(socket.recv(), PAIR_SECONDS)
            if paired != PAIRED or late():
                raise Ended(False)
            channel = Channel(socket, tunnel)
            result = await conversation(Talk(channel, secrets or {}, opts.answer))
            await _leave(channel)
            return result

    try:
        return asyncio.run(hold())
    except (Ended, Unjoined, SocketClosed, OSError, TimeoutError) as error:
        sent = isinstance(error, Ended) and error.sent
        raise PlatformError(
            "browser_failed",
            reason="conversation_ended",
            failure=_why(account, prepared, opts.clock() + REASON_SECONDS, opts, end),
            request_id=prepared["id"],
            may_have_run=sent,
            **({"hub_status": error.status} if isinstance(error, Unjoined) else {}),
        ) from None


async def _leave(channel: Channel) -> None:
    """End this side; every answer is here, so a tunnel that is gone already changes nothing."""
    try:
        await channel.end()
    except (SocketClosed, OSError):
        return


def _why(account: Account, prepared: dict[str, Any], deadline: float, options: Options, end: float = math.inf) -> str:
    """The device's own word for the end of a conversation that broke off, `unreachable` without one; asked for like
    `_offer`."""
    while options.clock() < end:
        try:
            found = progress(read(account, prepared))
        except PlatformError as error:
            refusals.not_read("device_ended", error)
            return "unreachable"
        if found["step"] in ("done", "failed"):
            return str(found.get("reason") or found.get("code"))
        if options.clock() >= deadline:
            break
        options.sleep(max(0.0, min(options.poll, end - options.clock())))
    return "unreachable"


# --- operating ---


def shown(session: str, answer: Mapping[str, Any]) -> dict[str, Any]:
    """The device's answer of a step as the tool prints it: the page's address as `page_url` (`url` is a link of the
    platform everywhere else), a check for humans with what to do."""
    found = {name: value for name, value in answer.items() if name not in ("url", "ok", "error")}
    found["page_url"] = answer.get("url")
    if answer.get("human_check") is not None:
        found["human_note"] = HUMAN_NOTE.format(session=session)
    return found


LOCAL = frozenset({"file_unreadable", "output_unwritable"})
"""The reasons of a step that stopped at a file of this computer, maybe after others ran."""


def perform(account: Account, session: str, steps: Sequence[Step], options: Options | None = None) -> dict[str, Any]:
    """Run `steps` in order; the answers of those that ran. The first that fails raises `browser_failed` with `step`
    (its number) and, as `steps`, what ran before it."""
    wanted = {(step.item, step.item_field) for step in steps if step.item is not None}
    secrets = {(item, name): secret_of(account, item, name) for item, name in sorted(wanted)}
    done: list[dict[str, Any]] = []

    async def run(talk: Talk) -> dict[str, Any]:
        for step in steps:
            answer = await talk.ask(step)
            entry = {"do": step.do, **shown(session, answer)}
            if answer.get("ok") is not True:
                raise PlatformError("browser_failed", reason="action_failed", message=answer.get("error"), failed=entry)
            done.append(entry)
        return done[-1]

    try:
        last = converse(account, session, run, secrets=secrets, options=options)
    except PlatformError as error:
        if error.code == "browser_failed" or error.fields.get("reason") in LOCAL:
            error.fields.update(session_id=session, step=len(done) + 1, steps=done)
        raise
    return {"session_id": session, "steps": done, "last": last}


def one(account: Account, args: Any, entry: dict[str, Any], local: Local | None = None) -> dict[str, Any]:
    """One action of the command line."""
    session = uuid_argument(args.session)
    given = {name: value for name, value in entry.items() if value is not None and value is not False}
    if getattr(args, "no_snapshot", False):
        given["snapshot"] = False
    found = perform(account, session, [checked_step(given, local or Local())])
    return {"session_id": session, **{name: value for name, value in found["last"].items() if name != "do"}}


def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`browser run`: the steps of stdin in one conversation (module docstring)."""
    session = uuid_argument(args.session)
    steps = parse_steps(context.read_stdin(), Local(tuple(args.file or ()), args.output, several=True))
    if args.output is not None:
        browser._directory(args.output)
    found = perform(account, session, steps)
    last = found["last"]
    checks = [entry for entry in found["steps"] if entry.get("human_check") is not None]
    return {
        "session_id": session,
        "browser_id": last.get("browser_id"),
        "closes_at": last.get("closes_at"),
        "human_check": checks[-1]["human_check"] if checks else None,
        "steps": found["steps"],
    }


# --- opening and closing ---


def _await_session(account: Account, session: str, deadline: float, options: Options) -> None:
    """Wait until the session has a device, which knows its actual state; `browser_failed` `session_not_started` with
    the session's state and the hub's reason when it ends or does not get one in time. No read starts after it."""
    answer: dict[str, Any] = {"session": {}}
    while options.clock() < deadline:
        try:
            answer = session_row(account, session)
        except PlatformError as error:
            if error.fields.get("reason") != "not_offered":
                raise
            break  # the time ended while the read was prepared (`_in_time`): what the last one said stands
        if answer["session"].get("state") in FINAL:
            break
        if isinstance(answer["session"].get("device_id"), str) and options.clock() < deadline:
            return
        options.sleep(max(0.0, min(options.poll * 2, deadline - options.clock())))
    moves = answer.get("transitions")
    last = moves[-1] if isinstance(moves, list) and moves and isinstance(moves[-1], dict) else {}
    raise PlatformError(
        "browser_failed",
        reason="session_not_started",
        session_id=session,
        session_state=answer["session"].get("state"),
        failure=last.get("reason"),
    )


STANDING = frozenset({"stopping", "stopped", "deleted"})
"""The states of a session's VM in which it does not run (`session_vm` of the device's answer)."""


def open_browser(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`browser open` (module docstring). When the browser does not open, the task created for it is closed again."""
    if not 1 <= args.wait <= OPEN_WAIT_MAX_S or (args.session is not None and args.wg is not None):
        raise PlatformError("invalid_argument")
    deadline = OPTIONS.clock() + args.wait
    arguments = {"url": args.url, "idle_seconds": args.idle}
    step = _checked(Step("open", {name: value for name, value in arguments.items() if value is not None}))
    if args.session is not None:
        session = uuid_argument(args.session)
        with account.until(_in_time(deadline)):
            task = str(session_row(account, session)["session"].get("task_id"))
        try:
            with account.until(_in_time(deadline)):
                found = _opened(account, session, step, deadline)
        except PlatformError as error:
            error.fields.update(session_id=session, task_id=task)
            raise
        return _first_page({"session_id": session, "task_id": task, **found})
    with account.until(_in_time(deadline)):
        wg = args.wg or home_wg(account)
    if wg is None:
        raise PlatformError("no_org")
    try:
        found = _sandbox(account, wg, step, deadline)
    except PlatformError as error:
        if not _lost(error) or OPTIONS.clock() >= deadline:
            raise
    else:
        if found.get("session_vm") not in STANDING or OPTIONS.clock() >= deadline:
            return _first_page(found)
        _close_unprompted(account, str(found["task_id"]))
    return _first_page(_sandbox(account, wg, step, deadline))


def _in_time(deadline: float) -> Callable[[float], None]:
    """What raises before a request of `browser open` that would start at or after `deadline` (`Account.until`)."""

    def check(wait: float) -> None:
        if OPTIONS.clock() + wait >= deadline:
            raise PlatformError("browser_failed", reason="not_offered", failure="timeout")

    return check


def _first_page(found: dict[str, Any]) -> dict[str, Any]:
    """What `browser open` answers: the page it opened, or `browser_failed` `action_failed` when that page did not
    load. The browser is open either way, so its session is named and its task stays."""
    worked, message = found.pop("ok"), found.pop("error")
    if worked is True:
        return found
    place = {name: found.pop(name) for name in ("session_id", "task_id", "url") if name in found}
    raise PlatformError("browser_failed", reason="action_failed", message=message, failed=found, **place)


def _sandbox(account: Account, wg: str, step: Step, deadline: float) -> dict[str, Any]:
    """A new sandbox with its open browser; its task is closed again when that fails. None is made at or after
    `deadline`, and only the closing sends a request then."""
    in_time = _in_time(deadline)
    in_time(0.0)
    task = uuid7()
    with account.until(in_time):
        created = tasks.task_create(account, wg, None, title=_title(task), task=task)
    session = uuid_argument(str(created["session_id"]))
    try:
        with account.until(in_time):
            found = _opened(account, session, step, deadline)
    except (PlatformError, KeyboardInterrupt) as error:
        _close_again(account, str(created["task_id"]), error)
        raise
    return {"session_id": session, "task_id": created["task_id"], "url": created["url"], **found}


def _opened(account: Account, session: str, step: Step, deadline: float) -> dict[str, Any]:
    """Open the browser of the session and wait for it at most until `deadline`; with `ok` and `error` of its page."""
    _await_session(account, session, deadline, OPTIONS)

    async def opening(talk: Talk) -> dict[str, Any]:
        seconds = deadline - OPTIONS.clock()
        if seconds <= 0:
            raise Ended(False)
        return await talk.ask(step, seconds)

    answer = converse(account, session, opening, deadline=deadline)
    return {**shown(session, answer), "ok": answer.get("ok"), "error": answer.get("error")}


def _lost(error: PlatformError) -> bool:
    """Whether the sandbox itself is gone, so that another one may work: its session ended before it had a browser, or
    its device does not have it."""
    found = error.fields
    ended = found.get("reason") == "session_not_started" and found.get("session_state") in FINAL
    return ended or (found.get("reason"), found.get("failure")) == ("not_offered", "no_session")


def _close_again(account: Account, task: str, failure: BaseException) -> None:
    """Close the task of an opening that failed, so no sandbox stays behind; the failure says whether that worked."""
    closed = _close_unprompted(account, task)
    if isinstance(failure, PlatformError):
        failure.fields.update(task_id=task, task_closed=closed)


def _close_unprompted(account: Account, task: str) -> bool:
    """Close a task `browser open` made while nobody prompted it; whether the hub did."""
    try:
        task_close(account, task, unprompted=True)
    except PlatformError as error:
        refusals.refuse("task_close", error, task_id=task)
        return False
    return True


def _title(task: str) -> str:
    return TITLE.format(task=task[-8:])


def _made_here(account: Account, task: str, wg: str) -> bool:
    """Whether `browser open` created the task and nobody gave it work: its title is the one of its ID (`TITLE`) and
    it holds no prompt."""
    org = find_org(account, wg)
    items, _last = pull(account, wg, {"kinds": "task.meta,prompt", "task": task})
    events, skipped = open_all(account, org, (WG, wg), items)
    mine = [event for event in events if event["task"] == task]
    if skipped or len(mine) != len(events) or any(event.get("locked") or event["kind"] == "prompt" for event in mine):
        return False  # what cannot be read may be a prompt: the task stays
    bodies = [event["body"] for event in mine]
    return bool(bodies) and all(isinstance(body, dict) and body.get("title") == _title(task) for body in bodies)


def close(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`browser close` (module docstring)."""
    session = uuid_argument(args.session)
    row = session_row(account, session)["session"]
    task, wg = str(row.get("task_id")), str(row["wg_id"])
    place = {"session_id": session, "task_id": task, "url": task_url(account, find_org(account, wg), task)}
    over = row.get("state") in FINAL
    ended = {"closed": False, "browser_id": None, "reason": "session_ended"}  # the browser ended with its session
    if _made_here(account, task, wg) and _closed_by_hub(account, task):  # its session and the browser end with it
        return {**place, **(ended if over else {"closed": True, "reason": "task_closed"}), "task_closed": True}
    if over:
        return {**place, **ended, "task_closed": False}

    async def closing(talk: Talk) -> dict[str, Any]:
        return await talk.ask(Step("close", {}))

    try:
        found = converse(account, session, closing)
    except PlatformError as error:
        gone = (error.fields.get("reason"), error.fields.get("failure")) == ("not_offered", "no_session")
        # the device says the same of a session of another person, so the session's own state decides
        if not gone or session_row(account, session)["session"].get("state") not in FINAL:
            raise
        found = ended
    return {**place, **found, "task_closed": False}


def _closed_by_hub(account: Account, task: str) -> bool:
    """Whether the hub closed the unprompted task; not when it is another person's or got a prompt meanwhile, so its
    device decides about the browser alone. Any other refusal is the command's."""
    try:
        task_close(account, task, unprompted=True)
    except PlatformError as error:
        if error.detail.get("reason") not in ("owner", "started"):
            raise
        refusals.settled(error)
        return False
    return True


UNSEEN = frozenset({"unpaired", "not_opened", "handshake_failed", "refused"})
"""The local ends of a screen the user never had (`vnc.bridge`)."""


def handover(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`browser handover` (module docstring): `handed_over` says whether the user had the screen, `screen` how it ended;
    the rest is the page afterwards."""
    if not 1 <= args.wait <= 600:
        raise PlatformError("invalid_argument")
    session = uuid_argument(args.session)
    device, keys = _device(account, session, session_row(account, session)["session"])
    taken = vnc.take_over(account, "session", session, device, keys, seconds=args.wait)
    screen = {name: taken[name] for name in ("reason", "local", "handshake") if name in taken}
    page = perform(account, session, [Step("snapshot", {})])["last"]
    return {
        "session_id": session,
        "handed_over": taken["local"] not in UNSEEN,
        "screen": screen,
        **{name: value for name, value in page.items() if name != "do"},
    }


# --- commands ---


def _navigate(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(
        account, args, {"do": "navigate", "url": args.url, "history": args.history, "wait_until": args.wait_until}
    )


def _snapshot(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "snapshot"})


def _click(account: Account, args: Any, context: Context) -> dict[str, Any]:
    point = dict(zip(("x", "y"), args.at or (), strict=False))
    return one(
        account, args, {"do": "click", "target": args.target, **point, "double": args.double, "button": args.button}
    )


def _hover(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "hover", "target": args.target})


def _type(account: Account, args: Any, context: Context) -> dict[str, Any]:
    text = context.read_stdin() if args.text == "-" else args.text
    entry = {"do": "type", "target": args.target, "text": text, "item": args.item, "field": args.field}
    return one(account, args, {**entry, "submit": args.submit})


def _select(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "select", "target": args.target, "values": args.value})


def _press(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "press", "key": args.key})


def _scroll(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "scroll", "target": args.target, "dy": args.dy})


def _wait(account: Account, args: Any, context: Context) -> dict[str, Any]:
    entry = {"do": "wait", "text": args.text, "gone": args.gone, "url": args.url, "ms": args.ms}
    return one(account, args, {**entry, "timeout_ms": args.timeout_ms})


def _screenshot(account: Account, args: Any, context: Context) -> dict[str, Any]:
    entry = {"do": "screenshot", "output": args.output, "full_page": args.full_page}
    return one(account, args, entry, Local(output=args.output))


def _tabs(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "tabs", "action": args.action, "index": args.index, "url": args.url})


def _upload(account: Account, args: Any, context: Context) -> dict[str, Any]:
    names = [os.path.basename(path) for path in args.file]
    return one(account, args, {"do": "upload", "target": args.target, "files": names}, Local(files=args.file))


def _download(account: Account, args: Any, context: Context) -> dict[str, Any]:
    entry = {"do": "download", "target": args.target, "url": args.url, "output": args.output}
    return one(account, args, entry, Local(output=args.output))


def _evaluate(account: Account, args: Any, context: Context) -> dict[str, Any]:
    text = context.read_stdin() if args.expression == "-" else args.expression
    return one(account, args, {"do": "evaluate", "expression": text})


def _dialog(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return one(account, args, {"do": "dialog", "action": args.action, "text": args.text})


_SNAP = "agent-platform browser snapshot --session <session_id>"
_TARGET_HELP = "a ref of the last snapshot (e12) or a selector (text=Sign in, #user)"


@dataclass(frozen=True)
class _Actions:
    """Registers the commands that act in an open browser: what they have in common."""

    tree: Tree
    group: Any

    def __call__(self, name: str, work: Any, text: str, *, example: str, words: str, then: str = _SNAP) -> Any:
        sub = self.tree.command(
            self.group,
            name,
            work,
            text,
            example=f"agent-platform browser {name} --session <session_id>{example}",
            words=f"{words} browser bedienen steuern operate sandbox",
            then=then,
        )
        sub.add_argument("--session", required=True, help="the session whose browser is open (browser open names it)")
        if name not in ("snapshot", "run"):
            sub.add_argument("--no-snapshot", action="store_true", help="leave the page's snapshot out of the answer")
        return sub


def register(tree: Tree) -> None:
    group = tree.group("browser", browser.GROUP_HELP)
    _register_sandbox(tree, group)
    action = _Actions(tree, group)
    _register_pages(action)
    _register_input(action)
    _register_files(action)


def _register_sandbox(tree: Tree, group: Any) -> None:
    opened = tree.command(
        group,
        "open",
        open_browser,
        "open a sandbox browser you operate yourself, without a prompt and without a model; or that of a session",
        writes=True,
        example="agent-platform browser open --url https://example.com",
        words="browser öffnen starten sandbox selbst bedienen steuern webseite aufrufen formular registrieren "
        "anmelden open start operate myself website form sign up sign in register",
        then="agent-platform browser snapshot --session <session_id>; at the end agent-platform browser close "
        "--session <session_id>",
    )
    opened.add_argument("--url", help="the first page (http or https)")
    opened.add_argument("--session", help="open the browser of this session instead of a new sandbox")
    opened.add_argument("--wg", help="the workgroup of the new sandbox (default: your own)")
    opened.add_argument("--idle", type=int, help="close after this many seconds without a command (60-3600)")
    opened.add_argument(
        "--wait", type=int, default=OPEN_WAIT_S, help=f"seconds to wait for the browser (1-{OPEN_WAIT_MAX_S})"
    )
    closed = tree.command(
        group,
        "close",
        close,
        "close the browser; the sandbox `browser open` made goes with it",
        writes=True,
        example="agent-platform browser close --session <session_id>",
        words="browser schliessen schließen beenden sandbox close end stop",
    )
    closed.add_argument("--session", required=True, help="the session `browser open` named")
    handed = tree.command(
        group,
        "handover",
        handover,
        "hand the browser to your user, for example for a check for humans, and go on in it when the user closed it",
        example="agent-platform browser handover --session <session_id>",
        words="browser übergeben übergabe mensch eingreifen captcha prüfung bestätigen bildschirm weiterarbeiten hand "
        "over human check person take over continue screen",
        then=_SNAP,
    )
    handed.add_argument("--session", required=True, help="the session whose browser is open")
    handed.add_argument("--wait", type=int, default=vnc.DEFAULT_WAIT_S, help="seconds to wait for the device (1-600)")


def _register_pages(action: _Actions) -> None:
    sub = action(
        "run",
        run,
        'several steps in one call: a JSON list on stdin, each {"do": <command>, ...}; stops at the first that fails',
        example=" < steps.json",
        words="mehrere schritte formular ausfüllen auf einmal stapel batch form fill several steps at once",
    )
    sub.add_argument("--file", action="append", help="a file the steps may upload, by its plain name (repeatable)")
    sub.add_argument("--output", help="the directory for the screenshots and downloads of the steps")
    sub = action(
        "navigate", _navigate, "open a page, or go back, forward or reload", example=" --url https://example.com",
        words="seite aufrufen gehen zurück vor neu laden navigate go to url back forward reload",
    )  # fmt: skip
    sub.add_argument("--url")
    sub.add_argument("--history", choices=("back", "forward", "reload"))
    sub.add_argument("--wait-until", choices=("load", "domcontentloaded", "networkidle"))
    action(
        "snapshot", _snapshot, "read the page: its text and elements, each with a ref for the other commands",
        example="",
        words="seite lesen inhalt elemente text read page content elements refs",
        then="agent-platform browser click --session <session_id> --target <ref>",
    )  # fmt: skip


def _register_input(action: _Actions) -> None:
    sub = action(
        "click", _click, "click an element, or a point of the 1280x800 page", example=" --target e12",
        words="klicken anklicken knopf button punkt click press point",
    )  # fmt: skip
    sub.add_argument("--target", help=_TARGET_HELP)
    sub.add_argument("--at", type=int, nargs=2, metavar=("X", "Y"), help="a point instead of an element")
    sub.add_argument("--double", action="store_true")
    sub.add_argument("--button", choices=("left", "right", "middle"))
    sub = action(
        "hover",
        _hover,
        "move the mouse over an element",
        example=" --target e12",
        words="maus zeigen menü hover mouse menu",
    )
    sub.add_argument("--target", required=True, help=_TARGET_HELP)
    sub = action(
        "type",
        _type,
        "fill a field with a text, or with a field of a vault item that nobody sees (only on the site of its url)",
        example=" --target e12 --item <item_id>",
        words="tippen eingeben ausfüllen passwort geheimnis tresor anmelden type fill enter password secret vault "
        "sign in",
    )
    sub.add_argument("--target", required=True, help=_TARGET_HELP)
    sub.add_argument("--text", help="the text, - for stdin; never a secret (use --item)")
    sub.add_argument("--item", help="a vault item instead of a text (vault list, vault add --generate)")
    sub.add_argument("--field", help="the item's field (default password)")
    sub.add_argument("--submit", action="store_true", help="press Enter afterwards")
    sub = action(
        "select", _select, "choose options of a list by value or label", example=" --target e12 --value CH",
        words="auswählen liste auswahl option dropdown select choose",
    )  # fmt: skip
    sub.add_argument("--target", required=True, help=_TARGET_HELP)
    sub.add_argument("--value", action="append", required=True, help="a value or label (repeatable)")
    sub = action(
        "press",
        _press,
        "press a key or chord on the focused element",
        example=" --key Enter",
        words="taste tastatur key keyboard",
    )
    sub.add_argument("--key", required=True, help="Enter, Escape, Tab, Control+A, ...")
    sub = action(
        "scroll",
        _scroll,
        "scroll the page, or an element into view",
        example=" --dy 600",
        words="blättern rollen scrollen scroll",
    )
    sub.add_argument("--target", help=_TARGET_HELP)
    sub.add_argument("--dy", type=int, help="pixels down, negative up")
    sub = action(
        "wait", _wait, "wait for a text, its end, an address or a time", example=" --text Welcome",
        words="warten bis text erscheint wait until appears",
    )  # fmt: skip
    sub.add_argument("--text")
    sub.add_argument("--gone", help="wait until this text is gone")
    sub.add_argument("--url", help="a part of the page's address")
    sub.add_argument("--ms", type=int, help="milliseconds (at most 20000)")
    sub.add_argument("--timeout-ms", type=int, help="give up after this long (at most 20000)")


def _register_files(action: _Actions) -> None:
    sub = action(
        "screenshot", _screenshot, "save a picture of the page to a file of this computer",
        example=" --output page.png",
        words="bildschirmfoto bild speichern screenshot picture save png",
    )  # fmt: skip
    sub.add_argument("--output", required=True, help="the PNG file (created or replaced, mode 0600)")
    sub.add_argument("--full-page", action="store_true")
    sub = action(
        "tabs",
        _tabs,
        "list, open, select or close tabs",
        example=" --action list",
        words="reiter tabs wechseln öffnen switch tab",
    )
    sub.add_argument("--action", required=True, choices=("list", "new", "select", "close"))
    sub.add_argument("--index", type=int)
    sub.add_argument("--url")
    sub = action(
        "upload", _upload, "put files of this computer into a file field", example=" --target e12 --file report.pdf",
        words="hochladen datei upload file attach",
    )  # fmt: skip
    sub.add_argument("--target", required=True, help=_TARGET_HELP)
    sub.add_argument("--file", action="append", required=True, help="a file (repeatable, at most 16, 100 MiB together)")
    sub = action(
        "download", _download, "download a file to this computer: what a link gives, or an address",
        example=" --target e12 --output report.pdf", words="herunterladen datei speichern download file save",
    )  # fmt: skip
    sub.add_argument("--target", help=_TARGET_HELP)
    sub.add_argument("--url")
    sub.add_argument("--output", required=True, help="the file to write (created or replaced, mode 0600)")
    sub = action(
        "evaluate", _evaluate, "run a JavaScript expression in the page and read its value",
        example=" --expression document.title", words="javascript ausführen auswerten skript evaluate script",
    )  # fmt: skip
    sub.add_argument("--expression", required=True, help="the expression, - for stdin")
    sub = action(
        "dialog", _dialog, "choose how the next dialogs of the page are answered", example=" --action accept",
        words="dialog meldung bestätigen alert confirm prompt accept dismiss",
    )  # fmt: skip
    sub.add_argument("--action", required=True, choices=("accept", "dismiss"))
    sub.add_argument("--text", help="the answer of a prompt")
