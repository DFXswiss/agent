"""Device-request handler `terminal.attach` (`<area>/requests.py:HANDLERS`; KONZEPT E-56, ADR-544,
`contracts/requests/terminal.attach.*`).

The window of the agent tool asks for the person's terminal on the tmux pane of a session that runs on this device:
`{session, window, public_key}` - the session, the window on the person's computer (the request's slot: one connection
per window, a reconnect of the same window replaces its former one, `requests.service.SLOTS`) and the Ed25519 key the
tool made for this one connection.

1. The requester must be able to read the session's workgroup in the verified org log (`readable`), checked before
   anything else, else `failed` `no_terminal` (as for a session that is not there: nothing is woken, nothing is said).
   Every session of the task can be attached, a subagent's as well as the main session (E-56, change of 2026-12-04).
   The session must run here with its pane (`PANE_STATES`) in a VM of this device, else `failed` `no_terminal`. A
   session suspended for idleness is woken first, without a prompt (`wake`: a main session by the prompt delivery,
   `prompts.deliver.Deliverer.wake_session`, a subagent by the subagent controller,
   `subagents.turns.Turns.wake_child`), and its pane is awaited. All of it, the lookups of the right and of the pane
   too, ends at the latest `wake_wait` after the device took the request up, so the answer comes while the window still
   waits for it (`agent_platform.terminal.WAIT_S`), with room for the host key and the join: a lookup that has not
   answered by then is cut off and counts as no terminal, and so does a pane found only then. A resume that takes
   longer goes on, for the next request; when it fails, nobody waits for it and the log names it. While a terminal is
   attached, the session is never suspended for idleness, and its idle time restarts when it leaves
   (`terminal.attached`).
2. The VM's host key for these connections (`agent-guest-attach.sh hostkey`, `agent_guest.attach`) and a fresh tunnel
   key go to the requester once the hub holds the task (3): `{step: "terminal", key, host_key}` (sealed to the
   requester like every response, never logged). A host key that cannot be read is `failed` `upstream_error`. Before
   that answer the terminal of a main session is counted in the device's store (`hold`,
   `contexts.store.terminal_attached`, ADR-4681 section 8); when that fails no terminal is granted.
3. The device joins the tunnel at the hub (`GET /v1/device/terminal/{request}`, signed like the device WebSocket) and
   waits up to `pair_wait` for the window. The header `ATTACH_HEADER` names the session and the number of this terminal:
   the hub holds the session's task open from then on, before it pairs anybody, until a report of the session at rest
   names that number. Its answer to the join names the number too (`HELD_HEADER`): the task is held. Only then is the
   answer of step 2 sent, and the window can join. Without that header it is `failed` `flow_unavailable`, whatever else
   the device knows: the hub is of an older release, which may close the task while the person types, or is updated
   while the terminal is open and then knows nothing of it. A hub that cannot be reached is `upstream_unreachable`. The
   window names the reason and asks again. The release brings the hub before the runners, so this is rare and short.
   The hub pairs it only after its own check of the person's right on the session's task and names both in its first
   message, `{"type":"paired","session","access"}`: `write` for a person who may write the task, else `read`. A message
   of another session, or no or a broken message, ends the connection (`refused`); nothing is started in the VM before
   it.
4. Then one `sshd -i` in the VM for this connection (`agent-guest-attach.sh sshd SESSION ACCESS KEY` over the VM's
   `limactl shell`, the one sudo rule of the Lima user for it) is joined with the tunnel (`agent_runner.vnc.tunnel`,
   the records of ADR-106: the hub relays what it cannot open). SSH runs end to end between the person's `ssh` and
   that `sshd`; the runner sees encrypted SSH only. The forced command attaches the person to the pane (`tmux attach`,
   read-only for `read`).
5. The connection ends when the person detaches or closes the window, the session's pane ends, the hub or the
   tunnel goes (`closed`), no window joined in time (`unpaired`), the request's time runs out (`timeout`, twelve
   hours, `requests.service.EXPIRY_BY_KIND`), a record did not open (`broken`) or the connection to the hub broke
   (`unreachable`). The `sshd` ends with its standard input; the final response `{step: "done", reason}` names why.
6. Files into the window (ADR-544 section "Files into the window"): while the connection lasts, a follow-up
   `{session, files}` of the same person names files the window uploaded as prompt attachments of the session's
   workgroup (a file the person dragged or pasted into the window). For a connection with `write` access, the
   deliverer fetches, checks and opens them and imports them into `attachments/window-<follow-up id>/` of the
   workspace (`prompts.deliver.Deliverer.place_files`); the answer `{step: "files", paths}` names their paths in the
   session's sandbox, which the window types into the pane. A follow-up of a reader is `failed` `forbidden`, a
   malformed one, a file that does not verify or one the guest's import refuses `upstream_error`, a hub, VM or guest
   that cannot be reached `upstream_unreachable`, any other error (the device's database, a key that does not open)
   `upstream_error`. No answer to a follow-up is final: a final one would end the whole chain at the hub, and the
   connection with it.
7. While a connection paired with `write` runs, its person (`flow.user`: the verified requester, the person also for a
   request of the person's agent) counts as a writer of the session (`terminal.attached.writing`): the audit names
   that person for a turn of text typed into the pane (`credentials.acting`, KONZEPT E-72, ADR-636). What the turn
   may do follows from the task alone, as for every prompt. A reader never counts.

Nothing of the connection is stored or logged but its start and end, the error type of a resume or a lookup that failed
after its request stopped waiting (`wake_failed`, `lookup_failed`) and, for files, their number or the code or error
type of a refusal or of an answer that could not be sent (`runner.terminal` lines `waking`, `attached`, `closed`,
`start_failed`, `failed`, `files_placed`, `files_refused`, `files_failed`, `files_unanswered`; no name, path or
content).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import shutil
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from websockets.exceptions import WebSocketException

from agent_guest.attach import ACCESS, KEY_RE
from agent_runner import spawner
from agent_runner.contexts import store as context_store
from agent_runner.contexts.env import existing as contexts_of
from agent_runner.crypto import attachment as crypto_attachment
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.model import provision
from agent_runner.model.gateways import PROGRAM_SQL
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as org_session
from agent_runner.prompts import attachments, deliver
from agent_runner.prompts.verify import PromptRefused
from agent_runner.requests.service import UNREACHABLE, Flow, FollowUp, RequestClosed
from agent_runner.sessions import records
from agent_runner.subagents import controller as subagent_controller
from agent_runner.subagents import guest_features
from agent_runner.sync.ws import websocket_connect
from agent_runner.terminal import attached
from agent_runner.vm import records as vm_records
from agent_runner.vnc.requests import MARGIN_SECONDS, PAIR_SECONDS, UUID_RE, WsSocket, first_done
from agent_runner.vnc.screen import ANSWER_LIMIT
from agent_runner.vnc.tunnel import DEVICE, Connect, SocketClosed, Tunnel, TunnelBroken, new_key, splice

KIND = "terminal.attach"
TARGET = "/v1/device/terminal/{request}"
ATTACH_HEADER = "Agent-Terminal-Attach"
"""`<session>:<number>` of the terminal the device joins the tunnel for (module docstring, 3)."""
HELD_HEADER = "Agent-Terminal-Held"
"""That number in the hub's answer to the join: it holds the session's task open for this terminal."""
HELPER = "/usr/local/sbin/agent-guest-attach.sh"
PANE_STATES = frozenset({"agent_starting", "prompt_delivering", "working", "idle"})
"""Session states in which the agent's tmux pane exists (`agent_guest.tmux`)."""
RESUMABLE = frozenset({"suspended", "resuming"})
"""A session paused for idleness (or on its way back): woken for the person (`wake`)."""
WAKE_SECONDS = 180.0
POLL_SECONDS = 1.0
GUEST = guest_features.Change("ADR-544")
"""The guest change that brings the helper and its sudo rule: an older golden has no terminal to offer."""
PROGRAM_GUEST = guest_features.Change("SECOND-PROGRAM-TERMINAL")
"""The guest change that gives a session of the second agent program its pane (ADR-544, "Both agent programs")."""
HOST_KEY_SECONDS = 20.0
END_WAIT = 5.0
CLOSED = {"local_closed": "closed", "peer_closed": "closed", "socket_closed": "closed"}
"""Why `splice` ended, as the final response names it."""

Locate = Callable[[Any, str], Awaitable[tuple[str, str | None] | None]]
Wake = Callable[[Any, str], Awaitable[object]]
Readable = Callable[[Any, str, str], Awaitable[bool]]
Hold = Callable[[Any, str], Awaitable[int | None]]
Shell = Callable[[Any, str, Sequence[str], float], Awaitable[tuple[int, bytes]]]
Spawn = Callable[[Any, str, Sequence[str]], Awaitable[Any]]
Place = Callable[[Any, str, str, Sequence[Mapping[str, Any]]], Awaitable[list[str]]]
WINDOW_FILES = "window-{request}"
"""The workspace directory below `attachments/` of the files of one follow-up (module docstring, 6)."""
_wakes: set[asyncio.Future[Any]] = set()
"""The resumes under way (`ready`), also one whose request was answered already: the event loop alone would not keep
it."""
_lookups: set[asyncio.Future[Any]] = set()
"""The lookups under way (`_in_time`), also one that was cut off and has not ended yet, kept for the same reason."""


def _line(flow: Flow, text: str) -> None:
    flow.context.log.write(f"runner.terminal {text} request_id={flow.id}\n")
    flow.context.log.flush()


def _unread(flow: Flow, line: str, work: asyncio.Future[Any]) -> None:
    """Log the error of `work`, which its request no longer waits for, by its type (never its text)."""
    if not work.cancelled() and (error := work.exception()) is not None:
        _line(flow, f"{line} error={type(error).__name__}")


async def _ended(flow: Flow, work: asyncio.Future[Any], seconds: float, line: str) -> bool:
    """Whether `work` ended within `seconds`: its result or error is then the caller's. Otherwise, also when the flow
    is cancelled meanwhile, nobody reads it any more, and an error is logged as `line` (`_unread`)."""
    done: set[asyncio.Future[Any]] = set()
    try:
        done = await first_done(work, timeout=seconds)
    finally:
        if work not in done:
            work.add_done_callback(functools.partial(_unread, flow, line))
    return work in done


async def _in_time[T](flow: Flow, lookup: Awaitable[T], left: Callable[[], float]) -> T | None:
    """What `lookup` found while `left()` seconds last, else None, also for an answer that came only as they ended. A
    lookup that stalls is cut off without waiting for its end; an error in time is the request's."""
    looking = asyncio.ensure_future(lookup)
    _lookups.add(looking)
    looking.add_done_callback(_lookups.discard)
    try:
        ended = await _ended(flow, looking, left(), "lookup_failed")
    finally:
        looking.cancel()
    if not ended:
        return None
    found = looking.result()
    return found if left() > 0 else None


async def locate(context: Any, session_id: str) -> tuple[str, str | None] | None:
    """The state of the session on this device and the Lima instance of its VM (None without one); None for a session
    this device does not run."""
    async with context.pool.connection() as conn:
        local = await records.get(conn, session_id)
    if local is None:
        return None
    row = None if local.vm_id is None else await vm_records.get(context.pool, local.vm_id)
    if row is None or not await guest_features.current_guest(context.pool, local.vm_id, GUEST):
        return local.state, None  # no VM, or a golden from before the helper: no terminal there
    if not await _has_pane(context, session_id, row.id):
        return local.state, None
    return local.state, row.lima_name


async def _has_pane(context: Any, session_id: str, vm_id: str) -> bool:
    """Whether the guest gives the session's agent program a pane: always for the first program, for the second one with
    the guest change `PROGRAM_GUEST`, never for the third, which has no terminal frontend."""
    async with context.pool.connection() as conn:
        row = await (await conn.execute(PROGRAM_SQL, (session_id,))).fetchone()
    program = provision.FIRST_PROGRAM if row is None or row[0] is None else str(row[0])
    if program == provision.FIRST_PROGRAM:
        return True
    if program not in provision.PROGRAM_FAMILIES:
        return False
    return await guest_features.current_guest(context.pool, vm_id, PROGRAM_GUEST)


async def readable(context: Any, session_id: str, user: str) -> bool:
    """Whether `user` may read the task of the session on this device, by the verified log of its organization
    (`OrgState.can_read` on its workgroup): checked before the device wakes the session or says anything about it, so
    a person without the right causes no resume and learns nothing (the hub checks again at the pairing). A subagent's
    session is read like its task's main session: the same task, the same workgroup."""
    async with context.pool.connection() as conn:
        local = await records.get(conn, session_id)
    if local is None:
        return False
    book = book_for(context)
    async with org_session(context.pool) as conn:
        await book.ensure_loaded(conn)
    log = book.log(local.org_id)
    return log is not None and log.state.can_read(user, "wg", local.wg_id)


async def hold(context: Any, session_id: str) -> int | None:
    """Count the terminal about to be granted in the device's store and commit it
    (`contexts.store.terminal_attached`); its number, None for a subagent's session. Every main session has one, the
    orchestrator's too."""
    async with context.pool.connection() as conn, conn.transaction():
        return await context_store.terminal_attached(conn, session_id)


async def wake(context: Any, session_id: str) -> object:
    """Resume a suspended session without a prompt; its outcome, None when nothing could wake it. A main session is
    woken by the prompt delivery (`prompts.deliver.Deliverer.wake_session`), a subagent by the subagent controller
    with its limits and harness line (`subagents.turns.Turns.wake_child`), as its next instruction would."""
    async with context.pool.connection() as conn:
        local = await records.get(conn, session_id)
    if local is None:
        return None
    if local.depth > 0:
        controller = subagent_controller.existing(context)
        return None if controller is None else await controller.turns.wake_child(session_id)
    found = deliver.existing(context)
    return None if found is None else await found.wake_session(session_id)


async def place(context: Any, session_id: str, directory: str, refs: Sequence[Mapping[str, Any]]) -> list[str]:
    """The files of `refs` in `directory` of the session's workspace (`prompts.deliver.Deliverer.place_files`); their
    paths in the session's sandbox. `RunnerError` while this daemon has no deliverer."""
    found = deliver.existing(context)
    if found is None:
        raise RunnerError(attachments.UNAVAILABLE)
    return await found.place_files(session_id, directory, refs)


def _left(flow: Flow, opts: TerminalOptions, began: float) -> float:
    """The seconds until `wake_wait` after the start of the request; `began`: `flow.remaining()` at that start."""
    return opts.wake_wait - (began - flow.remaining())


async def ready(flow: Flow, session: str, opts: TerminalOptions, began: float) -> str | None:
    """The Lima instance of the session's VM once its pane is there (module docstring, 1): a suspended session (main
    or subagent) is woken first and its pane awaited, every lookup included until `wake_wait` after the start of the
    request (`_left`); None when the session has no pane here by then."""
    left = functools.partial(_left, flow, opts, began)
    found = await _in_time(flow, opts.locate(flow.context, session), left)
    if found is not None and found[0] in RESUMABLE:
        _line(flow, "waking")
        # only waited for: neither the end of this time nor a newer request of the same window, which cancels this
        # flow, cuts a resume off halfway
        waking = asyncio.ensure_future(opts.wake(flow.context, session))
        _wakes.add(waking)
        waking.add_done_callback(_wakes.discard)
        if await _ended(flow, waking, left(), "wake_failed"):
            waking.result()  # its error is this request's
        while found is not None and found[0] not in PANE_STATES and found[0] not in records.FINAL:
            seconds = min(POLL_SECONDS, left())
            if seconds <= 0:
                break
            await flow.sleep(seconds)
            found = await _in_time(flow, opts.locate(flow.context, session), left)
    if found is None or found[0] not in PANE_STATES:
        return None
    return found[1]


def limactl_argv(context: Any, name: str, argv: Sequence[str]) -> list[str]:
    """`argv` of the helper as root in the VM `name` (`limactl shell`, the daemon's environment like every Lima call
    of the workgroup VMs)."""
    environ = dict(context.host.env)
    binary = shutil.which("limactl", path=environ.get("PATH", os.defpath)) or "limactl"
    return [binary, "shell", "--workdir", "/", name, "sudo", "-n", HELPER, *argv]


async def vm_shell(context: Any, name: str, argv: Sequence[str], seconds: float) -> tuple[int, bytes]:
    """The helper's exit status and its output (at most `ANSWER_LIMIT` bytes are read); 124 after `seconds`, without
    waiting for the process (`spawner.end`: the `ssh` of `limactl shell` may keep stdout open as long as the guest does
    not answer). Like `vm_spawn` it starts through `agent_runner.spawner` (`posix_spawn`)."""
    process = await spawner.start(
        limactl_argv(context, name, argv),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=dict(context.host.env),
    )
    assert process.stdout is not None
    try:
        async with asyncio.timeout(seconds):  # the output and the end together
            output = await process.stdout.read(ANSWER_LIMIT)
            return await process.wait(), output
    except TimeoutError:
        spawner.end(process)
        return 124, b""
    except BaseException:  # cancelled (the flow closed): the process must not stay behind
        spawner.abandon(process)
        raise


async def vm_spawn(context: Any, name: str, argv: Sequence[str]) -> Any:
    """The helper as a long-lived process in the VM with standard input and output as pipes."""
    return await spawner.start(
        limactl_argv(context, name, argv),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=dict(context.host.env),
    )


@dataclass(frozen=True)
class TerminalOptions:
    """Time limits and seams (tests replace them through `context.terminal_options`)."""

    pair_wait: float = PAIR_SECONDS
    wake_wait: float = WAKE_SECONDS
    connect: Connect = websocket_connect
    locate: Locate = locate
    wake: Wake = wake
    readable: Readable = readable
    hold: Hold = hold
    shell: Shell = vm_shell
    spawn: Spawn = vm_spawn
    place: Place = place


def options(context: Any) -> TerminalOptions:
    found = getattr(context, "terminal_options", None)
    return found if isinstance(found, TerminalOptions) else TerminalOptions()


def parse(body: Mapping[str, object]) -> tuple[str, str, str] | None:
    """`(session, window, public_key)` of a well-formed root body, else None."""
    session, window, key = body.get("session"), body.get("window"), body.get("public_key")
    if set(body) != {"session", "window", "public_key"}:
        return None
    if not isinstance(session, str) or not isinstance(window, str) or not isinstance(key, str):
        return None
    if not UUID_RE.fullmatch(session) or not UUID_RE.fullmatch(window) or KEY_RE.fullmatch(key) is None:
        return None
    return session, window, key


def paired_access(message: object, session: str) -> str | None:
    """The access the hub names in its pairing message for `session`; None for anything else."""
    try:
        found = json.loads(message) if isinstance(message, str) else None
    except ValueError:
        return None
    if not isinstance(found, dict) or found.get("type") != "paired" or found.get("session") != session:
        return None
    access = found.get("access")
    return access if access in ACCESS else None


async def _fail(flow: Flow, code: str) -> None:
    _line(flow, f"failed code={code}")
    await flow.respond({"step": "failed", "code": code}, final=True)


async def _paired(socket: WsSocket) -> object:
    try:
        return await socket.recv()
    except SocketClosed:
        return None


def _held(raw: Any) -> str | None:
    """The number of the terminal the hub says it holds the task for, in its answer to the join (`HELD_HEADER`)."""
    headers = getattr(getattr(raw, "response", None), "headers", None)
    found = None if headers is None else headers.get(HELD_HEADER)
    return found if isinstance(found, str) else None


async def serve(
    flow: Flow,
    session: str,
    vm: str,
    *,
    public_key: str,
    key: bytes,
    opts: TerminalOptions,
    number: int | None = None,
    grant: Callable[[], Awaitable[None]] | None = None,
) -> str:
    """Join the tunnel, wait for the hub's pairing and then join one `sshd` of the VM with it (module docstring);
    `number`: that of this terminal (`hold`), which the hub must hold the task for (`unheld` otherwise); `grant` answers
    the window once it does."""
    path = TARGET.format(request=flow.id)
    client = flow.service.sync.client
    headers = dict(client.signer.sign("GET", path, b"").headers)
    if number is not None:
        headers[ATTACH_HEADER] = f"{session}:{number}"
    try:
        async with opts.connect(client.origin.ws_base_url + path, headers) as raw:
            if number is not None and _held(raw) != str(number):
                return "unheld"
            if grant is not None:
                await grant()
            socket = WsSocket(raw)
            waiting = asyncio.ensure_future(_paired(socket))
            try:
                done = await first_done(waiting, timeout=min(opts.pair_wait, flow.remaining() - MARGIN_SECONDS))
            finally:
                waiting.cancel()
            if waiting not in done:
                return "unpaired"
            access = paired_access(waiting.result(), session)
            if access is None:
                return "closed" if waiting.result() is None else "refused"
            tunnel = Tunnel(key, flow.id, DEVICE)
            return await _join(flow, opts, vm, args=[session, access, public_key], tunnel=tunnel, socket=socket)
    except TunnelBroken:
        return "broken"
    except (OSError, TimeoutError, WebSocketException):
        return "unreachable"


async def _join(flow: Flow, opts: TerminalOptions, vm: str, *, args: list[str], tunnel: Tunnel, socket: Any) -> str:
    process = await opts.spawn(flow.context, vm, ["sshd", *args])
    _line(flow, f"attached access={args[1]}")
    spliced = asyncio.ensure_future(splice(process.stdout, process.stdin, socket, tunnel))
    serving = asyncio.ensure_future(files(flow, args[0], args[1], opts))
    try:
        # no idle suspension while the person is on the pane; a writer is the person the audit names for a typed turn
        with attached.held(args[0]), _writer(args[0], args[1], flow.user):
            done = await first_done(spliced, timeout=flow.remaining() - MARGIN_SECONDS)
        return CLOSED[spliced.result()] if spliced in done else "timeout"
    finally:
        spliced.cancel()
        serving.cancel()
        await asyncio.gather(spliced, serving, return_exceptions=True)
        await _end(process)


def _writer(session: str, access: str, user: str) -> contextlib.AbstractContextManager[None]:
    """`attached.writing` for a connection the hub paired with `write` access; nothing for a reader (module docstring,
    7)."""
    return attached.writing(session, user) if access == "write" else contextlib.nullcontext()


def files_of(body: Mapping[str, object], session: str) -> list[dict[str, object]] | None:
    """The references of a well-formed follow-up `{session, files}` for `session` (module docstring, 6), else None."""
    if set(body) != {"session", "files"} or body.get("session") != session or not body.get("files"):
        return None
    try:
        return crypto_attachment.check_refs(body["files"])
    except CryptoError:
        return None


async def files(flow: Flow, session: str, access: str, opts: TerminalOptions) -> None:
    """Answer the window's follow-ups while the connection lasts (module docstring, 6). Every follow-up gets an answer
    while the hub takes one: an unexpected error (the device's database, a key that does not open) fails that
    follow-up (`upstream_error`, logged by its type); an answer that cannot be sent is logged by its code or type.
    Neither ends the connection or the next follow-ups."""
    while (follow := await flow.wait_follow_up(flow.remaining())) is not None:
        try:
            answer = await _placed(flow, follow, session, access, opts)
        except Exception as error:
            # one follow-up's failure ends neither the connection nor the next follow-ups
            _line(flow, f"files_failed error={type(error).__name__}")
            answer = {"step": "failed", "code": "upstream_error"}
        try:
            await flow.respond(answer, to=follow)  # never final: that would end the chain and the connection
        except RequestClosed as closed:
            _line(flow, f"files_unanswered code={closed.code}")
        except Exception as error:
            # the answer could not be sealed or its number stored (the device's database): the next follow-ups go on
            _line(flow, f"files_unanswered error={type(error).__name__}")


async def _placed(flow: Flow, follow: FollowUp, session: str, access: str, opts: TerminalOptions) -> dict[str, object]:
    """The answer to one follow-up: the paths of its files once they are in the workspace, or why not."""
    refs = files_of(follow.request.body, session)
    if refs is None:
        code = "upstream_error"
    elif access != "write":
        code = "forbidden"  # a reader's window types nothing into the pane, and places nothing either
    else:
        directory = f"{attachments.ROOT}/{WINDOW_FILES.format(request=follow.request.id)}"
        try:
            await flow.confirm(to=follow)  # nothing is placed for an agent revoked meanwhile (ADR-4880)
        except RequestClosed as closed:
            _line(flow, f"files_refused code={closed.code}")
            # a hub that gave no answer (`429` and `5xx` too) refused nothing: the window may send the files again
            return {"step": "failed", "code": "upstream_unreachable" if closed.code == UNREACHABLE else "forbidden"}
        try:
            paths = await opts.place(flow.context, session, directory, refs)
        except (PromptRefused, GuestRefused):
            code = "upstream_error"  # a file that does not verify, or the guest's import refused it
        except RunnerError:
            code = "upstream_unreachable"  # the hub, the VM or its guest cannot be reached (also a `GuestError`)
        else:
            _line(flow, f"files_placed count={len(paths)}")
            return {"step": "files", "paths": paths}
    _line(flow, f"files_refused code={code}")
    return {"step": "failed", "code": code}


async def _end(process: Any) -> None:
    """Close the `sshd`'s standard input (it ends with it) and wait for it at most `END_WAIT`; when it does not end,
    `spawner.end` ends it without waiting (a descendant of `limactl shell` may keep its pipes open); cancelled while
    it waits, `spawner.abandon` ends it."""
    with contextlib.suppress(OSError):
        process.stdin.close()
    try:
        await asyncio.wait_for(asyncio.shield(process.wait()), END_WAIT)
    except TimeoutError:
        spawner.end(process)
    except BaseException:
        spawner.abandon(process)
        raise


async def terminal_attach(flow: Flow) -> None:
    found = parse(flow.body)
    if found is None:
        await _fail(flow, "upstream_error")
        return
    session, _window, public_key = found
    began = flow.remaining()
    opts = options(flow.context)
    left = functools.partial(_left, flow, opts, began)
    if not await _in_time(flow, opts.readable(flow.context, session, flow.user), left):
        await _fail(flow, "no_terminal")
        return
    # from here on a person is connecting: the idle suspension leaves the session alone (wake, host key, pairing)
    try:
        with attached.held(session):
            await _attach(flow, session, public_key, opts, began)
    finally:
        _report_rest(flow)


def _report_rest(flow: Flow) -> None:
    """The context area reports at once that a terminal is attached to the session, or that it left (ADR-4681)."""
    found = contexts_of(flow.context)
    if found is not None:
        found.wake.set()


async def _attach(flow: Flow, session: str, public_key: str, opts: TerminalOptions, began: float) -> None:
    vm = await ready(flow, session, opts, began)
    if vm is None:
        await _fail(flow, "no_terminal")
        return
    code, output = await opts.shell(flow.context, vm, ["hostkey"], HOST_KEY_SECONDS)
    host_key = output.decode("ascii", "replace").strip()
    if code != 0 or KEY_RE.fullmatch(host_key) is None:
        _line(flow, f"start_failed status={code}")
        await _fail(flow, "upstream_error")
        return
    number = await opts.hold(flow.context, session)
    _report_rest(flow)
    key = new_key()
    granted = asyncio.Event()

    async def grant() -> None:
        await flow.respond({"step": "terminal", "key": b64u_encode(key), "host_key": host_key})
        granted.set()

    reason = await serve(flow, session, vm, public_key=public_key, key=key, opts=opts, number=number, grant=grant)
    if not granted.is_set():
        # nobody got a key: the window says that the hub is of an older release or was not reached, and asks again
        _line(flow, f"start_failed reason={reason}")
        await _fail(flow, "flow_unavailable" if reason == "unheld" else "upstream_unreachable")
        return
    _line(flow, f"closed reason={reason}")
    await flow.respond({"step": "done", "reason": reason}, final=True)


HANDLERS: Mapping[str, Callable[..., Any]] = {KIND: terminal_attach}
