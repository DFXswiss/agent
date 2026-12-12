"""`agent-platform host ...`: the laptop bridge of the owner's agent tool (ADR-904 section 4, stage S4a; 11-agent-access
section 8.4).

The bridge answers the operations `host.exec` and `host.file` of the owner's own tasks while the owner lets it. It is
no execution device: it holds no platform key, runs no VM and decides nothing the hub decides - the hub admits every
use (the owner's task, released to a workgroup of the owner's private organization where the owner alone writes,
running on an own device of that organization, ADR-904 decisions 5 and 13). What the bridge adds is the owner's own gate
(`hostgate`), which lives on the laptop on purpose.

- `host on [--once]`: switch the bridge on at the hub and serve (`serve`): poll the hub (`POST /v1/me/host/poll`, held
  by the hub), take a request, read its parameters from the session's sealed `operation.params` event (verified as
  the session device's, `eventio.open_item`), refuse what the gate refuses, ask the owner unless a standing permission
  covers it, carry it out in the owner's account and answer with the result sealed under the workgroup key (kind
  `host.answer`, the hub relays it to the session's device) or with a reason of a closed list (no laptop text passes
  the hub). It runs until `host off` (or the hub reports the bridge off); `--once` serves one poll (for a check).
  Requests are carried out one after another. A LaunchAgent in the owner's login session runs it (the guide).
- `host off`: switch the bridge off at the hub and stop a running bridge at once (the marker `host.off`).
- `host status`: the hub's view (switch, last seen, connected, releases) and the laptop's gate.
- `host release --wg <id> [--off]`: release the bridge to a workgroup or take it back.
- `host confirm on|off`: the confirmation per operation (on by default).
- `host allow --task <id> --category shell|files --minutes <n>` and `host revoke [--task <id>]`: standing permissions.

`host.exec` runs `/bin/sh -c <command>` in the working directory (default the home directory), with standard input,
a timeout (default 60 s; the process group is stopped when it ends) and each output stream kept to its first
`MAX_OUTPUT` bytes (`MAX_ANSWER_BYTES` for the whole sealed answer). `host.file` reads or writes one file of at most
`MAX_FILE` bytes. Paths are absolute or start with `~/`.
"""

from __future__ import annotations

import base64
import contextlib
import json
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, cast

from agent_platform import eventio, hostgate
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto.ids import is_uuid7

MAX_OUTPUT = 65536
"""Bytes kept of each output stream of a command (`result_host_exec`)."""
MAX_FILE = 131072
"""Bytes of a file `host.file` reads or writes at once (`result_host_file`)."""
MAX_ANSWER_BYTES = 200 * 1024
"""Bytes of the sealed answer's body, below the 256 KiB of an event's ciphertext (04-crypto.md section 4.3)."""
DEFAULT_TIMEOUT = 60
TYPES = ("host.exec", "host.file")
ANSWER_KIND = "host.answer"
SHELL = "/bin/sh"


class Refusal(Exception):
    """A request the bridge answers with a reason of the closed list (`service.BRIDGE_REASONS` of the hub)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _now() -> datetime:
    return datetime.now(UTC)


def expand(path: str, home: Path) -> Path:
    """An absolute path or one below the home directory (`~/`); `invalid` otherwise."""
    if path.startswith("~/"):
        return home / path[2:]
    if path.startswith("/") and "\x00" not in path:
        return Path(path)
    raise Refusal("invalid")


# --- reading the request ---------------------------------------------------------------------------------------------


def params_of(account: Account, request: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters of the request's operation from its sealed `operation.params` event, verified as the session
    device's (`unverified` when there is none, it does not verify or it names another operation or type)."""
    org, wg = str(request["org_id"]), str(request["wg_id"])
    query = {"kinds": "operation.params", "session": str(request["session_id"]), "ref": str(request["operation_id"])}
    try:
        items, _last = eventio.pull(account, wg, query)
    except PlatformError:
        raise Refusal("unverified") from None
    for item in items:
        opened = eventio.open_item(account, org, ("wg", wg), item, str(request["device_id"]))
        if opened is None:
            continue
        body = opened.get("body")
        if (
            isinstance(body, dict)
            and opened["task"] == request["task_id"]
            and body.get("operation_id") == request["operation_id"]
            and body.get("type") == request["type"]
            and isinstance(body.get("params"), dict)
        ):
            return dict(body["params"])
    raise Refusal("unverified")


def _int(params: Mapping[str, Any], name: str, low: int, high: int, default: int) -> int:
    value = params.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise Refusal("invalid")
    return value


def _text(params: Mapping[str, Any], name: str, high: int, default: str | None = None) -> str | None:
    value = params.get(name, default)
    if value is not None and (not isinstance(value, str) or len(value) > high):
        raise Refusal("invalid")
    return value


# --- carrying it out -------------------------------------------------------------------------------------------------


def _reader(stream: Any, kept: bytearray, counted: list[int]) -> None:
    """Read a stream to its end, keeping its first `MAX_OUTPUT` bytes and counting all of them."""
    while True:
        chunk = stream.read(65536)
        if not chunk:
            return
        counted[0] += len(chunk)
        room = MAX_OUTPUT - len(kept)
        if room > 0:
            kept.extend(chunk[:room])


def run_command(home: Home, params: Mapping[str, Any], user_home: Path) -> dict[str, Any]:
    """`host.exec` in the owner's account (module docstring); `off` when the bridge was switched off meanwhile."""
    command = _text(params, "command", 8192)
    if not command or "\x00" in command:
        raise Refusal("invalid")
    if hostgate.refused_command(command):
        raise Refusal("refused_tool")
    cwd = expand(str(_text(params, "cwd", 1024, "~/")), user_home)
    timeout = _int(params, "timeout_seconds", 1, 600, DEFAULT_TIMEOUT)
    stdin = (_text(params, "stdin", 65536) or "").encode()
    if not cwd.is_dir():
        raise Refusal("not_found")
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            [SHELL, "-c", command],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("failed") from None
    out, err, counts = bytearray(), bytearray(), ([0], [0])
    readers = [
        threading.Thread(target=_reader, args=(process.stdout, out, counts[0]), daemon=True),
        threading.Thread(target=_reader, args=(process.stderr, err, counts[1]), daemon=True),
    ]
    for reader in readers:
        reader.start()
    feeder = threading.Thread(target=_feed, args=(process, stdin), daemon=True)
    feeder.start()
    timed_out = switched_off = False
    while process.poll() is None:
        if hostgate.is_off(home):
            switched_off = True
            hostgate.stop(process)
            break
        if time.monotonic() - started > timeout:
            timed_out = True
            hostgate.stop(process)
            break
        time.sleep(hostgate.STEP)
    for reader in (*readers, feeder):
        reader.join()
    if switched_off:
        raise Refusal(hostgate.OFF)
    code = process.returncode
    return {
        "exit_code": None if timed_out or code < 0 else code,
        "stdout": out.decode("utf-8", errors="replace"),
        "stderr": err.decode("utf-8", errors="replace"),
        "stdout_bytes": counts[0][0],
        "stderr_bytes": counts[1][0],
        "truncated": counts[0][0] > len(out) or counts[1][0] > len(err),
        "timed_out": timed_out,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


def _feed(process: subprocess.Popen[bytes], data: bytes) -> None:
    stream = cast(IO[bytes], process.stdin)  # Popen with stdin=PIPE
    with contextlib.suppress(BrokenPipeError, OSError):
        stream.write(data)
    with contextlib.suppress(BrokenPipeError, OSError):
        stream.close()


def file_operation(params: Mapping[str, Any], user_home: Path) -> dict[str, Any]:
    """`host.file` in the owner's account (module docstring)."""
    action = params.get("action")
    raw = _text(params, "path", 1024)
    encoding = _text(params, "encoding", 10, "utf8")
    if action not in ("read", "write") or not raw or encoding not in ("utf8", "base64"):
        raise Refusal("invalid")
    path = expand(raw, user_home)
    with contextlib.suppress(OSError):
        path = path.resolve()
    if hostgate.refused_path(path, user_home.resolve()):
        raise Refusal("refused_tool")
    try:
        if action == "read":
            if "content" in params:
                raise Refusal("invalid")
            with path.open("rb") as handle:
                data = handle.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise Refusal("too_large")
            content = data.decode("utf-8", errors="replace") if encoding == "utf8" else base64.b64encode(data).decode()
            return {"action": "read", "path": raw, "bytes": len(data), "content": content, "encoding": encoding}
        text = _text(params, "content", 174764)
        if text is None:
            raise Refusal("invalid")
        try:
            data = text.encode() if encoding == "utf8" else base64.b64decode(text, validate=True)
        except ValueError:
            raise Refusal("invalid") from None
        if len(data) > MAX_FILE:
            raise Refusal("too_large")
        path.write_bytes(data)
        return {"action": "write", "path": raw, "bytes": len(data)}
    except FileNotFoundError:
        raise Refusal("not_found") from None
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("failed") from None


def bounded(result: dict[str, Any]) -> dict[str, Any]:
    """A `host.exec` result whose JSON fits `MAX_ANSWER_BYTES`: the output streams are shortened until it fits (a
    stream of escaped control bytes grows up to six times), marked `truncated`."""
    while len(json.dumps(result, ensure_ascii=False).encode()) > MAX_ANSWER_BYTES:
        longer = "stdout" if len(result["stdout"]) >= len(result["stderr"]) else "stderr"
        result = {**result, longer: result[longer][: len(result[longer]) // 2], "truncated": True}
    return result


def describe(request: Mapping[str, Any], params: Mapping[str, Any]) -> str:
    """The question to the owner: the task, the operation and what it does (only on the laptop)."""
    task = str(request["task_id"])
    if request["type"] == "host.exec":
        what = f"run this command in {params.get('cwd', '~/')}:\n\n{params.get('command')}"
    elif params.get("action") == "write":
        what = f"write the file {params.get('path')}"
    else:
        what = f"read the file {params.get('path')}"
    return f"A session of your task {task} wants to {what}\n\nAllow it?"


# --- the loop --------------------------------------------------------------------------------------------------------


def handle(account: Account, environ: Mapping[str, str], request: Mapping[str, Any], user_home: Path) -> str:
    """Carry out one request the bridge took and answer it; the outcome (`ok` or the reason)."""
    home = account.home
    try:
        if request.get("type") not in TYPES:
            raise Refusal("invalid")
        params = params_of(account, request)
        settings = hostgate.load(home)
        if request["type"] == "host.exec" and hostgate.refused_command(str(params.get("command", ""))):
            raise Refusal("refused_tool")
        if settings.confirm and not hostgate.permitted(settings, str(request["task_id"]), request["type"], _now()):
            said = hostgate.ask(home, environ, describe(request, params))
            if said != hostgate.ALLOW:
                raise Refusal(hostgate.OFF if said == hostgate.OFF else "denied")
        if request["type"] == "host.exec":
            result = bounded(run_command(home, params, user_home))
        else:
            result = file_operation(params, user_home)
    except Refusal as refusal:
        if refusal.reason != hostgate.OFF:
            _answer(account, request, {"reason": refusal.reason})
        return refusal.reason
    try:
        sealed = eventio.seal(
            account,
            str(request["org_id"]),
            ("wg", str(request["wg_id"])),
            ANSWER_KIND,
            result,
            wg=str(request["wg_id"]),
            task=str(request["task_id"]),
            session=str(request["session_id"]),
            ref=str(request["operation_id"]),
        )
    except PlatformError:
        # no key of the workgroup's current epoch on this laptop (or its rotation is owed): the result cannot be sealed
        _answer(account, request, {"reason": "failed"})
        return "failed"
    _answer(account, request, {"answer": sealed})
    return "ok"


def _answer(account: Account, request: Mapping[str, Any], body: Mapping[str, Any]) -> None:
    answer = account.call(
        "POST",
        "/v1/me/host/answer",
        {"operation_id": request["operation_id"], "attempt": request["attempt"], **body},
    )
    if not isinstance(answer.get("recorded"), bool):
        raise unverified("response_invalid")


def switch(account: Account, enabled: bool) -> dict[str, Any]:
    """Switch the bridge at the hub; the hub's view."""
    return _view(account.call("PUT", "/v1/me/host", {"enabled": enabled}))


def _view(answer: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(answer.get("enabled"), bool) or not isinstance(answer.get("releases"), list):
        raise unverified("response_invalid")
    return dict(answer)


def serve(
    account: Account,
    environ: Mapping[str, str],
    *,
    once: bool = False,
    respect_off: bool = False,
    user_home: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """`host on` (module docstring): until the bridge is switched off; with `once` one poll. A person's `host on`
    ends an earlier `host off`; with `respect_off` (the LaunchAgent, which starts it again by itself) the bridge stays
    off while the owner switched it off and nothing is switched on."""
    home = account.home
    home.ensure_dir()
    if respect_off and hostgate.is_off(home):
        return {"enabled": False, "stopped": "off", "handled": {}}
    with contextlib.suppress(FileNotFoundError):
        hostgate.off_marker(home).unlink()
    switch(account, True)
    handled: dict[str, int] = {}
    reason = "once"
    while True:
        if hostgate.is_off(home):
            reason = "off"
            break
        try:
            found = account.call("POST", "/v1/me/host/poll", {})
        except PlatformError as error:
            if error.code in ("hub_unreachable", "timeout") and not once:
                sleep(5.0)
                continue
            raise
        if found.get("enabled") is not True:
            reason = "switched_off"
            break
        request = found.get("request")
        if isinstance(request, dict) and _request_ok(request):
            try:
                outcome = handle(account, environ, request, user_home or Path.home())
            except PlatformError:
                if once:
                    raise
                outcome = "error"  # the answer did not reach the hub: the hub ends the request by its own time
            handled[outcome] = handled.get(outcome, 0) + 1
        if once:
            break
    return {"enabled": not hostgate.is_off(home) and reason == "once", "stopped": reason, "handled": handled}


def _request_ok(request: Mapping[str, Any]) -> bool:
    ids = ("operation_id", "org_id", "wg_id", "task_id", "session_id", "device_id")
    return all(is_uuid7(str(request.get(name, ""))) for name in ids) and type(request.get("attempt")) is int


# --- commands --------------------------------------------------------------------------------------------------------


def _on(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return serve(account, context.environ, once=args.once, respect_off=args.respect_off)


def _off(account: Account, args: Any, context: Context) -> dict[str, Any]:
    home = account.home
    home.ensure_dir()
    hostgate.off_marker(home).touch(mode=0o600)
    return switch(account, False)


def _status(account: Account, args: Any, context: Context) -> dict[str, Any]:
    view = _view(account.call("GET", "/v1/me/host"))
    return {**view, "laptop": {**hostgate.load(account.home).to_json(), "off": hostgate.is_off(account.home)}}


def _release(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if not is_uuid7(args.wg):
        raise PlatformError("invalid_argument", reason="wg")
    answer = account.call("PUT", f"/v1/workgroups/{args.wg}/host", {"enabled": not args.off})
    if answer.get("wg_id") != args.wg or answer.get("enabled") is not (not args.off):
        raise unverified("response_invalid")
    return dict(answer)


def _confirm(account: Account, args: Any, context: Context) -> dict[str, Any]:
    settings = hostgate.load(account.home)
    settings.confirm = args.state == "on"
    hostgate.save(account.home, settings)
    return settings.to_json()


def _allow(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if not is_uuid7(args.task):
        raise PlatformError("invalid_argument", reason="task")
    return hostgate.permit(account.home, args.task, args.category, args.minutes, _now())


def _revoke(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.task is not None and not is_uuid7(args.task):
        raise PlatformError("invalid_argument", reason="task")
    return {"revoked": hostgate.revoke(account.home, args.task)}


def register(tree: Tree) -> None:
    group = tree.group("host", "the laptop bridge of the owner's agent tool (ADR-904)")
    words = "laptop brücke bridge rechner mac host exec datei file shell lokal local"
    sub = tree.command(
        group,
        "on",
        _on,
        "switch the laptop bridge on and serve the host operations of your own released tasks",
        example="agent-platform host on",
        words=words + " an einschalten start",
        then="agent-platform host status",
    )
    sub.add_argument("--once", action="store_true", help="serve one poll of the hub and return")
    sub.add_argument(
        "--respect-off", action="store_true", help="stay off while `host off` stopped the bridge (for a LaunchAgent)"
    )
    tree.command(
        group,
        "off",
        _off,
        "switch the laptop bridge off and stop what it runs at once",
        example="agent-platform host off",
        words=words + " aus ausschalten stop stopp",
    )
    tree.command(
        group,
        "status",
        _status,
        "the laptop bridge: switch, last seen, releases and the laptop's own gate",
        example="agent-platform host status",
        words=words + " status zustand",
    )
    sub = tree.command(
        group,
        "release",
        _release,
        "release the laptop bridge to a workgroup of your private organization where you alone write",
        example="agent-platform host release --wg <workgroup_id>",
        words=words + " freigeben freigabe release",
        then="agent-platform host status",
    )
    sub.add_argument("--wg", required=True, help="the workgroup ID")
    sub.add_argument("--off", action="store_true", help="take the release back")
    sub = tree.command(
        group,
        "confirm",
        _confirm,
        "ask on the laptop before every host operation (on, the default) or not (off)",
        example="agent-platform host confirm on",
        words=words + " bestätigen bestätigung confirm nachfrage",
    )
    sub.add_argument("state", choices=("on", "off"))
    sub = tree.command(
        group,
        "allow",
        _allow,
        "a standing permission for one task's shell or file operations for a limited time",
        example="agent-platform host allow --task <task_id> --category shell --minutes 30",
        words=words + " erlauben erlaubnis dauerhaft permission allow",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--category", required=True, choices=("shell", "files"))
    sub.add_argument("--minutes", required=True, type=int, help=f"1-{hostgate.MAX_PERMISSION_MINUTES}")
    sub = tree.command(
        group,
        "revoke",
        _revoke,
        "remove the standing permissions of a task (of every task without --task)",
        example="agent-platform host revoke --task <task_id>",
        words=words + " widerrufen entziehen revoke",
    )
    sub.add_argument("--task", help="the task ID")
