"""Session mode: the agent tool as the main orchestrator inside a platform session (ADR-082 sections 6.5 and 9.7,
05-runner.md sections 17.2 and 17.4a).

Inside the VM the tool has no network. It runs under the guest's account `agent-orch` with `AGENT_PLATFORM_RELAY`, the
absolute path of the guest control process's socket `orch.sock`; that variable is session mode. Every signed request
of the tool goes to the hub through that socket: the guest journals it, the runner forwards the bytes unchanged to its
hub and the hub's answer comes back the same way. The tool still signs every request with its own key and verifies
every answer with the pinned hub key (`agent_runner.sync.http.HubClient`); only the transport changes
(`RelayTransport`). Nothing on the way can forge an answer.

- `session_mode(environ)`: the context of one command run (`cli.execute`); `relay_path()` names the socket while a
  command of session mode runs, None otherwise. A relative path is `invalid_argument`.
- `RelayTransport`: an `httpx.AsyncBaseTransport` that sends one JSON line `{"id", "op": "relay", "args": {method,
  target, headers, body}}` (`body` b64u, `headers` only the `Agent-*` request headers and `Content-Type`) and builds
  the response from `{"ok": true, "result": {status, headers, body}}`. A refusal of the guest or the runner
  (`{"ok": false, "error": <code>}`), a broken socket or an answer of the wrong shape is an `httpx.TransportError`,
  which the signed client reports as `hub_unreachable`, also when the guest or the runner did not answer in time: the
  tool cannot tell whether the request reached the hub, so it never claims `hub_timeout` here (`hub.no_answer`).
- `refused_in_session(argv)`: the commands of the deny-list `SESSION_REFUSED` (the steps that stay with the person and
  the commands that act on this computer, ADR-1528), but the guest's own (`guest_command`: `pair --session`, `mcp
  --socket`, `telegram-prompt --session`), and every command with an option that writes or reads a path
  (`PATH_OPTIONS`) other than one the MCP server staged for the call (`STAGED_INPUTS`, `STAGED_OUTPUTS`, ADR-1750 gap
  G2); every other command runs, as for the user.
- `not_in_session_next()`: the `next` of that refusal, naming the commands of both tables.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import os
import re
import socket
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from typing import Any

import httpx

from agent_platform.errors import NEXT, PlatformError
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError

RELAY_ENV = "AGENT_PLATFORM_RELAY"
REQUEST_HEADERS = ("Agent-Key", "Agent-Time", "Agent-Nonce", "Agent-Signature", "Content-Type")
RESPONSE_HEADERS = frozenset({"agent-hub-key", "agent-hub-time", "agent-hub-signature", "content-type", "retry-after"})
MAX_LINE = 16 * 1024 * 1024
"""Upper bound of one answer line: an answer body of 8 MiB (the runner's limit) as b64u with its frame."""
TIMEOUT_S = 60.0
"""The guest waits 40 s for the runner's answer; the tool waits a little longer for the guest's answer."""
# Commands refused in session mode (ADR-1528, the owner's decision of 2026-12-17: "du musst dowas zwingend können,
# grundsätzlich musst du alles können was ich kann"). The orchestrator in a session runs every command its user may
# run, for the user and with the user's rights: the hub judges every request as for every agent of the user
# (`agent_hub.agents.scope`). This deny-list replaces the allow-list of ADR-320 section 3 (the owner's decision of
# 2026-12-01). It keeps only two kinds of command, each with its reason: the steps that stay with the person - the
# passkey, the account's security and the person's approvals (the hub refuses their routes to the hosted
# orchestrator's agent as well, `ORCHESTRATOR_EXCEPTIONS`) - and the commands that act on the computer the tool runs on
# (its logins, services, windows and files), which in a session is the guest's account that holds the agent's keys.
# Every command whose option writes or reads a path stays refused (`PATH_OPTIONS`), unless the option names a file the
# MCP server staged for the call (`STAGED_INPUTS`, `STAGED_OUTPUTS`, ADR-1750 gap G2). An entry is a prefix of the
# command's words (`command_words`): the top level takes no option with a value, and of the groups only `optimize`
# does (it runs itself and has the subcommand `adopt`; neither is an entry here), so for every entry the words before
# the leaf's options are exactly the command's path (`test_session.test_only_optimize_is_a_group_with_value_options`),
# and an option before the first word other than `BARE` is refused.
SESSION_REFUSED: dict[tuple[str, ...], str] = {
    # the agent itself: pairing, registering and recovering an agent (ADR-082 section 6; the guest's `pair --session`
    # is `guest_command`)
    ("pair",): "pairs an agent: the session's agent is paired by the guest, never by its model",
    ("register",): "registers an account or agent: the session's agent never replaces itself",
    ("recover",): "recovers an account on another computer: the account's security stays with the person",
    # the passkey and the account's security. Removing a passkey, confirming or revoking an agent, rotating the
    # credential key and the person's approvals (vault confirm, decide, send and vm, mailbox write) are no entry since
    # ADR-1750 gap G1: their hub route decides them for every agent of the user alike - with the person's single-use
    # confirmation of the request while the switch `step_confirmation` is on, else as before (the hub refuses an
    # agent paired to a session, `agents.scope.ORCHESTRATOR_EXCEPTIONS`).
    ("passkey", "add"): "adds a passkey: a WebAuthn ceremony of the person's authenticator",
    ("recovery", "new"): "makes a new recovery code and shows it on this terminal: the person would never see it, and "
    "a new code each run cannot be bound to the person's confirmation of one request",
    # Merges (ADR-1660) are no entry since ADR-1750 (gap of the merge controls): the hub decides every merge write by
    # the agent that sends it (`agent_hub.merging.routes`, `modes.choice.session_agent`) - the hosted orchestrator
    # acts for its user like the user's local agents, and an agent acting as a session is refused there
    # (`mode_needs_instruction`): a session asks for its own task's merge with its operation `github.merge` (ADR-1905).
    # the person's own laptop (ADR-904 section 4). `host on`, `host off` and `host release` are no entry since
    # ADR-5429: they set the person's switch and release at the hub, which admits the hosted orchestrator there and
    # refuses the agent of every other session; `host on` there also serves the bridge of the orchestrator's own
    # computer (ADR-5552). The gate from a session is open work, not yet opened (ADR-4749 section 4, D4): until a
    # following pull request builds it the three commands of the gate stay here
    ("host", "confirm"): "confirms a request on the person's own laptop: an approval of the person there",
    ("host", "allow"): "allows a request on the person's own laptop: an approval of the person there",
    ("host", "revoke"): "revokes an allowance on the person's own laptop: only the agent tool on that laptop",
    ("vnc",): "opens the VNC viewer on the person's own computer (ADR-106 section 3b)",
    # the organization's KAS login (ADR-418 as amended on 2026-12-23, the owner's order "never to a session"): no
    # session reads, stores, moves or removes it, and its password is shown to the person only; the hub refuses its
    # routes to an agent paired to a session as well (`agent_hub.credentials.orgkas.admit`). `credentials set-kas` and
    # `subscriptions org-rotate` are refused only in part (`ORG_KAS_IN_SESSION`)
    ("credentials", "show-kas"): "reads the organization's KAS login: never in a session, only the person",
    ("credentials", "reveal-kas"): "shows the password of the organization's KAS login: only the person's own identity",
    ("credentials", "move-kas"): "moves the person's own KAS login with the person's own key: only the person",
    ("credentials", "delete-kas"): "removes the organization's KAS login: never in a session, only the person",
    # the computer the tool runs on: in a session the guest's account that holds the agent's keys
    ("claude",): "the Claude Code login and service of this computer: the session's guest has none of its own",
    ("program", "login"): "a program login of this computer: the session's guest has none of its own",
    ("vault", "telegram"): "signs a Telegram account in on this computer with its standard input and error",
    ("window",): "terminal windows of this computer: a session has none",
    ("mcp",): "serves the tool on this computer: only the guest runs its server",
    ("install-connector",): "changes the configuration of a chat program of this computer",
    ("community", "serve"): "serves the community key from this computer: a long-running service",
    ("rules", "sync"): "writes the personal rules into this computer's Claude Code configuration",
    ("mailbox", "signin"): "signs a mailbox in with a listener and a browser on this computer",
    ("device", "add"): "makes this computer an execution device: a session's guest is no device",
    ("device", "remove"): "unpairs this computer's device and uninstalls it: a session's guest is no device",
    ("device", "profile"): "writes the profile files of a device into a directory of this computer",
    ("telegram-prompt",): "the guest's own command for a Telegram text of the user (`guest_command`)",
}
OPERATE_COMMANDS = (
    "open",
    "close",
    "handover",
    "run",
    "navigate",
    "snapshot",
    "click",
    "hover",
    "type",
    "select",
    "press",
    "scroll",
    "wait",
    "screenshot",
    "tabs",
    "upload",
    "download",
    "evaluate",
    "dialog",
)
"""The commands of `agent_platform.operate`: they hold a WebSocket to the hub, and a session's relay carries one request
and its answer at a time. A model in a session has the `browser_*` tools for its own browser (ADR-5285)."""
SESSION_REFUSED.update(
    {
        ("browser", name): "operates a browser over a live connection, which the session's relay does not carry"
        for name in OPERATE_COMMANDS
    }
)
LOCAL_OPTIONS: dict[tuple[str, ...], tuple[str, ...]] = {
    # `--from-gh` runs this computer's `gh auth token`; `--private-key` reads a key file of this computer (a key the
    # MCP server staged for the call is admitted, `unstaged`)
    ("github", "connect"): ("--from-gh", "--private-key"),
    # the steps of a subscription login on the person's computer: the viewer of the screen (ADR-106 section 3b),
    # a person's click into that check (E-39) and replacing the mailbox passwords at the provider (`owner_only`)
    ("subscriptions", "add"): ("--vnc",),
    ("subscriptions", "login"): ("--vnc",),
    ("subscriptions", "check"): ("--click",),
    ("subscriptions", "mailbox"): ("--from-kas",),
    # `org catch-up --trust`, the person's confirmation of an organization (ADR-082 section 9.1), is no entry since
    # ADR-1750 gap G1: the hub decides its `trust` entry for every agent of the user alike
    # (`agent_hub.orgs.routes.post_log`)
}
"""Options of one command that act on the computer the tool runs on or are a step of the person (ADR-1528 section 3):
refused in session mode, also abbreviated (`path_option`'s rule, within that command only); the command itself runs
without them (`github connect` with a token on stdin, a subscription login without the screen or the click)."""
PATH_OPTIONS = ("--output", "--config", "--file")
"""Options that make the tool write or read a path of its own account: refused in session mode with any path the
model names. `--output` and `--config` write (its key store among them); `--file` reads (ADR-908, ADR-835 §2 F1): the
tool runs as `agent-orch`, which reads the agent's private keys, so `task prompt --file` with a path would let the
orchestrator's model attach them to a prompt. The platform actions behind these options reach the orchestrator through
the staged file transport instead (`STAGED_INPUTS`, `STAGED_OUTPUTS`, ADR-1750 gap G2): the MCP server's `run` writes
the files the call carries into a fresh private stage directory and names only those paths, so no path the model chose
is ever opened (`agent_platform.connector.stage`)."""
STAGE_ENV = "AGENT_PLATFORM_STAGE"
"""The stage directory of one `run` of the MCP server (`connector.stage`); set only by the server for the command it
runs, never taken from the model's call."""
STAGED_INPUTS = ("--file", "--private-key")
"""Options that read a file and take a staged input file of the stage's `in` directory (ADR-1750 gap G2): the file of a
prompt, of a task import, a workflow, several subscriptions or a document of the shared mission, and the private key
of a company GitHub App."""
STAGED_OUTPUTS = ("--output", "--out")
"""Options that write a file or a directory and take a staged path of the stage's `out` directory, whose files the
server returns in its result (ADR-1750 gap G2): a saved attachment, a test log, a check's picture, live pictures."""
BARE = frozenset({"--version", "--help", "-h"})

_PATH: contextvars.ContextVar[str | None] = contextvars.ContextVar("agent_platform_relay", default=None)


def relay_path() -> str | None:
    """The relay socket of the command that runs now (session mode), None outside session mode."""
    return _PATH.get()


@contextlib.contextmanager
def session_mode(environ: Mapping[str, str]) -> Iterator[str | None]:
    """Run a command in the mode `environ` names (module docstring); yields the relay path or None."""
    path = environ.get(RELAY_ENV, "") or None
    if path is not None and not path.startswith("/"):
        raise PlatformError("invalid_argument")
    token = _PATH.set(path)
    try:
        yield path
    finally:
        _PATH.reset(token)


def command_words(argv: Sequence[str]) -> list[str]:
    return [word for word in argv if not word.startswith("-")]


def guest_command(argv: Sequence[str]) -> bool:
    """The commands only the guest control process runs (05-runner.md section 17.4a): `pair --session [--handover]`,
    `mcp --socket <path>` and `telegram-prompt --session` (a Telegram text of the user, `telegramprompt`). The
    session's agent runs none of them: the MCP server's `run` refuses them (`connector`)."""
    if argv[:1] == ["pair"]:
        return argv[1:2] == ["--session"] and argv[2:] in ([], ["--handover"])
    if argv[:1] == ["telegram-prompt"]:
        return list(argv[1:]) == ["--session"]
    socket_form = (len(argv) == 3 and argv[1] == "--socket") or (len(argv) == 2 and argv[1].startswith("--socket="))
    return argv[:1] == ["mcp"] and socket_form


def path_option(arg: str, options: Sequence[str] = PATH_OPTIONS) -> bool:
    """Whether `arg` names one of `options` (default `PATH_OPTIONS`) - in full, with `=value`, or abbreviated: the
    parser takes any unambiguous prefix of an option (`--fil` is `--file`), so every prefix of one is refused (`--f`
    too)."""
    name = arg.split("=", 1)[0]
    return name.startswith("--") and len(name) > 2 and any(option.startswith(name) for option in options)


def local_option(words: Sequence[str], argv: Sequence[str]) -> bool:
    """Whether the command of `words` is one of `LOCAL_OPTIONS` and `argv` names one of its options."""
    return any(
        list(words[: len(command)]) == list(command) and any(path_option(arg, options) for arg in argv)
        for command, options in LOCAL_OPTIONS.items()
    )


STAGED_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
"""The name of a staged file: a plain file name, never a directory part, `.` or `..` (`connector.stage`)."""


def staged_path(value: str, stage: str, kind: str) -> bool:
    """Whether `value` is exactly `<stage>/<kind>/<name>` with a plain `STAGED_NAME`: a path the MCP server created for
    this one call (`kind` `in` for an input, `out` for an output)."""
    if not stage.startswith("/") or os.path.normpath(stage) != stage:
        return False
    parent, _, name = value.rpartition("/")
    return parent == f"{stage}/{kind}" and STAGED_NAME.fullmatch(name) is not None


def unstaged(argv: Sequence[str], stage: str | None) -> list[str]:
    """`argv` without the staged path options of `stage` (`STAGED_INPUTS` on an `in` path, `STAGED_OUTPUTS` on an `out`
    path), each with its value; the options must be written in full (`--file <path>` or `--file=<path>`) and stand
    after the first command word: one before it stays, so the rule of an option before the first word and the guest's
    own commands are judged on the whole `argv` (fail closed). Without a stage, `argv` as it is."""
    if stage is None:
        return list(argv)
    rest: list[str] = []
    index = 0
    seen_word = False
    while index < len(argv):
        arg = argv[index]
        name, equals, value = arg.partition("=")
        kind = "in" if name in STAGED_INPUTS else "out" if name in STAGED_OUTPUTS else None
        if not seen_word:
            seen_word = not arg.startswith("-")
            kind = None
        if kind is not None and equals and staged_path(value, stage, kind):
            index += 1
            continue
        if kind is not None and not equals and index + 1 < len(argv) and staged_path(argv[index + 1], stage, kind):
            index += 2
            continue
        rest.append(arg)
        index += 1
    return rest


def refused_in_session(argv: Sequence[str], stage: str | None = None) -> bool:
    """A command of `SESSION_REFUSED` (but the guest's own commands) and every command with a path-writing or
    path-reading option, also an abbreviated one (module docstring), unless the option names a path of the MCP server's
    `stage` of this call (`unstaged`); every other command runs. The guest's own commands are judged on the whole
    `argv`: one with a staged option is no guest command and stays refused (fail closed)."""
    whole = list(argv)
    argv = unstaged(argv, stage)
    if any(path_option(arg) for arg in argv):
        return True
    if guest_command(whole):
        return False
    words = command_words(argv)
    if not words:
        return not set(argv) <= BARE
    # the top level takes no option with a value, so anything else before the first word is refused (fail closed)
    if not set(argv[: argv.index(words[0])]) <= BARE:
        return True
    if local_option(words, argv):
        return True
    return any(words[: len(refused)] == list(refused) for refused in SESSION_REFUSED)


def not_in_session_next() -> str:
    """The `next` of `not_in_session` (`errors.PlatformError.to_json`): the catalogue's text, then the commands of
    `SESSION_REFUSED` and the refused `PATH_OPTIONS`, read from the tables, so a command added to them is named at
    once."""
    refused = ", ".join(" ".join(words) for words in SESSION_REFUSED)
    options = ", ".join(f"`{option}`" for option in PATH_OPTIONS)
    local = "; ".join(
        f"`{' '.join(command)}` with " + ", ".join(f"`{option}`" for option in named)
        for command, named in LOCAL_OPTIONS.items()
    )
    return (
        f"{NEXT['not_in_session']} In a session it runs every command but: {refused}; not {local}; and never with "
        f"{options} naming a path of this computer. The MCP tool `run` carries the files of "
        f"{', '.join(f'`{option}`' for option in (*STAGED_INPUTS, *STAGED_OUTPUTS))} instead: its `files` (name to "
        "base64) for an option that reads one, and the result's `outputs` for an option that writes one, each option "
        "written in full after the command and naming only the file's name; `--config` stays refused. "
        + SELF_REVOCATION
        + " "
        + ORG_KAS_IN_SESSION
    )


SELF_REVOCATION = (
    "`agents revoke --all` and the revocation of this agent itself run in a session only while the hub decides them "
    "by your user's step confirmation (switch `step_confirmation`, an account with a passkey, ADR-1750 gap G1); "
    "otherwise your user revokes the agent in the web (Settings, agents) (`agent_platform.revoke`)."
)
"""The refusal of `agent_platform.revoke` in a session, named in the `next` of `not_in_session`."""
ORG_KAS_IN_SESSION = (
    "`credentials set-kas` stores your user's own KAS login in a session only while the hub's organization KAS login "
    "is off (switch `org_kas` or `org_subscriptions` off); the organization's KAS login stays with the person, so with "
    "both switches on it is refused, and so is "
    "`subscriptions org-rotate` of an organization that holds its KAS login (a rotation must seal it again; ADR-418 "
    "as amended on 2026-12-23)."
)
"""The refusals of `agent_platform.orgkas.store` and `agent_platform.orgsubs.org_rotate` in a session (the owner's
order "never to a session"), named in the `next` of `not_in_session`."""


class _Body(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.data


def _answer(line: bytes) -> tuple[int, dict[str, str], bytes]:
    """`(status, headers, body)` of the guest's answer line; `httpx.TransportError` for a refusal or a wrong shape."""
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        raise httpx.RemoteProtocolError("relay answer invalid") from None
    if not isinstance(message, dict) or message.get("id") != 1:
        raise httpx.RemoteProtocolError("relay answer invalid")
    if message.get("ok") is not True:
        raise httpx.ConnectError("relay refused")
    result = message.get("result")
    if not isinstance(result, dict) or set(result) != {"status", "headers", "body"}:
        raise httpx.RemoteProtocolError("relay answer invalid")
    status, headers, body = result["status"], result["headers"], result["body"]
    if type(status) is not int or not 100 <= status <= 599 or not isinstance(headers, dict):
        raise httpx.RemoteProtocolError("relay answer invalid")
    if not all(isinstance(k, str) and isinstance(v, str) and k.lower() in RESPONSE_HEADERS for k, v in headers.items()):
        raise httpx.RemoteProtocolError("relay answer invalid")
    try:
        raw = b64u_decode(body) if body != "" else b""
    except (CryptoError, ValueError, TypeError):
        raise httpx.RemoteProtocolError("relay answer invalid") from None
    return status, headers, raw


class RelayTransport(httpx.AsyncBaseTransport):
    """Requests through the guest's relay socket (module docstring)."""

    def __init__(self, path: str, timeout: float = TIMEOUT_S) -> None:
        self.path = path
        self.timeout = timeout

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        headers = {name: request.headers[name] for name in REQUEST_HEADERS if name in request.headers}
        args: dict[str, Any] = {
            "method": request.method,
            "target": request.url.raw_path.decode("ascii"),
            "headers": headers,
            "body": b64u_encode(body) if body else "",
        }
        frame = json.dumps({"id": 1, "op": "relay", "args": args}, separators=(",", ":")) + "\n"
        try:
            line = await asyncio.wait_for(self._exchange(frame.encode("ascii")), self.timeout)
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            raise httpx.ConnectError("relay unreachable") from None
        status, answer_headers, raw = _answer(line)
        return httpx.Response(status, headers=answer_headers, stream=_Body(raw), request=request)

    async def _exchange(self, frame: bytes) -> bytes:
        reader, writer = await asyncio.open_unix_connection(self.path, limit=MAX_LINE)
        try:
            writer.write(frame)
            await writer.drain()
            return await reader.readuntil(b"\n")
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


class GuestRefused(Exception):
    """The guest did not carry an op out: its code (`refused`, `unavailable`, `request_invalid`, ...), or `unanswered`
    for a socket that broke, answered nothing in time or answered another shape."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def guest_op(op: str, args: Mapping[str, Any], timeout: float) -> dict[str, Any]:
    """One op of the guest's own on the relay socket (`bridge.run`, `bridge.serve`; ADR-5552): nothing of it goes to
    the hub, the guest's control process carries it out. The result object, or `GuestRefused`."""
    path = relay_path()
    if path is None:
        raise GuestRefused("unanswered")
    frame = json.dumps({"id": 1, "op": op, "args": dict(args)}, separators=(",", ":")) + "\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(path)
            connection.sendall(frame.encode("utf-8"))
            line = bytearray()
            while not line.endswith(b"\n"):
                chunk = connection.recv(65536)
                if not chunk or len(line) + len(chunk) > MAX_LINE:
                    raise GuestRefused("unanswered")
                line.extend(chunk)
        answer = json.loads(line)
    except (OSError, ValueError):
        raise GuestRefused("unanswered") from None
    if not isinstance(answer, dict):
        raise GuestRefused("unanswered")
    if answer.get("ok") is not True:
        code = answer.get("error")
        raise GuestRefused(code if isinstance(code, str) else "unanswered")
    result = answer.get("result")
    if not isinstance(result, dict):
        raise GuestRefused("unanswered")
    return result


def transport() -> RelayTransport | None:
    """The transport of a signed client: the relay in session mode, else None (the network)."""
    path = relay_path()
    return None if path is None else RelayTransport(path)
