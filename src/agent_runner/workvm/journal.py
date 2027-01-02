"""Journal handler `workvm.call` (`<area>/journal.py:HANDLERS`, ADR-027 section 4; docs/platform/spec/13-work-vm.md
section 3; contracts/changes/KOR-29.md).

The guest journals every call of a work VM tool and of a platform browser tool (`browser_*`, section 13.4) as
`workvm.call {pending_id, tool, arguments}` and waits for the answer. The handler runs inside the journal page's
transaction: it resolves the session from the journal of the workgroup VM that carried the record (`journal.session`: a
session of another VM drives nothing, so a guest can only drive the work VM of its own sessions; its call is answered
at once with the tool error `unavailable`, `ELSEWHERE`, and the fact line `runner.workvm call_elsewhere` - before, it
got no answer and its guest's call ended only at its own time limit), checks the body against
the closed argument rules of the contracts (the guest has already validated them; the runner does not trust it) and
answers the call in the background with the result of `WorkVms.call` (`Browsers.call` for a browser tool), or with a
tool error. A pending call is taken once even when its page is read again. Nothing of the call is recorded as a read:
the call is visible as the `session.tool` event of the transcript.

A session whose rights profile does not allow the type or right a tool stands for (`workvm.request` for the work VM
tools, `browser.open` for the browser tools that open and read a page, the right `browser.input` for those that act in
a page; ADR-094 section 3, ADR-912) gets the tool error `forbidden` with the profile's sentence before anything starts.

`workvm_sync` with direction `from_run` uses no machine: the kept result files of a test run come from this device
(`workvm.runfiles`, ADR-4574).

A move of the task (ADR-631, `sessions.moving`): while a cut decision has closed the task's gate, while the session
leaves with a released or cut main session, or while the session or its main session was released or cut here and is
stored `stopping` (its mark, which a restart of the daemon keeps, `moving.session_moving`), a call gets the tool error
`unavailable` with `moving.MOVING` (nothing runs). A session stopping for any other reason is answered as before.
A call is counted in `running` the moment it is taken, one that reached a VM (`moving.reached`) is recorded as an
effect of its task, and every call that ended is counted for its task (`Moves.call_ended`).

A body that is not `{pending_id, tool, arguments}` with a UUID, a known tool and valid arguments (`RULES`, and the
combinations of `COMBINED`) is refused
(`JournalRecordInvalid`); the journal moves on and the guest's call times out.

Every call is answered within the time its guest waits (`guest_waits`: `wait_seconds`, default 30, plus 5 s, at most
33 s, `agent_guest.mcp_tools._forward.workvm`), counted from the moment the runner took it, less `DELIVERY_S` for the
answer's way to the guest. A call that has not ended by then is answered with the tool error `timeout` (`SLOW`) and
goes on without its caller; its own result is not sent (the guest no longer waits for it) and its end is logged
(`runner.workvm call_slow`, with its seconds). A guest gave up on a call it no longer knows (`404 not_found`, its
pending call expired, or ended unanswered at its tool's time limit, `pending_unanswered`): that answer is late,
logged once (`runner.workvm answer_late`) and never sent again. A guest that refuses the answer itself
(`400 request_invalid`: its contracts do not take it) gets the tool error `unavailable` (`REFUSED`) instead, once, so
the session is not left waiting; the refusal is logged with the guest's code and pointers
(`runner.workvm answer_refused`). Only a guest that could not be reached is asked again (`ANSWER_ATTEMPTS`).

A tool error the session did not get, because its call was answered `timeout`, the answer came late or the guest was
not reached, is handed back to the work VMs when it says what the next call must know (`CallFailed.unheard`: a task
volume that did not open, a stopped VM that did not start). Only this module knows whether an answer arrived.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from psycopg import AsyncConnection

from agent_runner import vm_size
from agent_runner.errors import RunnerError
from agent_runner.failplace import describe
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.mac.manager import NO_STOCK, Macs
from agent_runner.mac.service import macs_for
from agent_runner.operations.journal import storable
from agent_runner.profiles import check as profile_check
from agent_runner.sessions.journal import JournalRecordInvalid
from agent_runner.sessions.moving import MOVING, effect_of, moves_of, session_moving, watch
from agent_runner.sessions.records import LocalSession
from agent_runner.vm.records import VmRow
from agent_runner.workvm import runfiles
from agent_runner.workvm.browser import Browsers
from agent_runner.workvm.manager import GUEST_MARGIN, GUEST_MAX, NOT_ENABLED, CallFailed, WorkVms
from agent_runner.workvm.resultfiles import Kept
from agent_runner.workvm.service import browsers_for, runs_of, workvms_for

KIND = "workvm.call"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_JOB_RE = re.compile(r"^j-[0-9a-f]{12}$")
_RUN_RE = re.compile(r"^tr-[0-9a-f]{12}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_CWD_RE = re.compile(r"^/[^\x00-\x1f\x7f]*$")
_REL_RE = re.compile(r"^[^/\x00-\x1f\x7f][^\x00-\x1f\x7f]*$")
_URL_RE = re.compile(r"^https?://[^\x00-\x20\x7f]+$")
MAX_SAFE = 2**53 - 1
PENDING_MEMORY = 4096
MAX_CALLS_PER_SESSION = 16
MAX_VAULT_ITEMS = 16
"""The vault items of one `workvm_exec` job (`common.json#/$defs/vault_vm_items`, an answer bound of the job spec)."""
MAX_SSH_KEYS = 4
"""The SSH keys of one `workvm_exec` job (`common.json#/$defs/vault_ssh_keys`, an answer bound of the job spec)."""
ANSWER_ATTEMPTS = 3
DEFAULT_WAIT_S = 30.0
"""The `wait_seconds` a guest assumes when the call names none (`_forward.WORKVM_WAIT_SECONDS` of the guest)."""
DELIVERY_S = 1.0
"""The part of the guest's wait kept for the answer's way over the control socket (module docstring)."""
SLOW = (
    "The work VM call did not end within the time the session waits for it; it may still be working (HOT-60)."
    " Do not repeat the call yet: for workvm_exec call workvm_status - a job with this command started, follow it with"
    " workvm_output; if none is listed a minute later, nothing started and you may repeat the call. Another call may"
    " be repeated after a minute."
)
"""The tool error `timeout` of a call that has not ended when its guest stops waiting (module docstring)."""
REFUSED = "The answer of the work VM call could not be delivered to this session. Try again."
"""The tool error `unavailable` that replaces an answer the guest refused (`400 request_invalid`)."""
ELSEWHERE = (
    "The platform does not run this session on this VM right now, so the work VM call was not started. Try again in a"
    " minute."
)
"""The tool error `unavailable` of a call whose session does not run on the VM that journaled it (module docstring)."""
GONE = frozenset({"not_found"})
"""Guest codes of a pending call it no longer knows: it expired, the guest gave up on it (a late answer)."""
DONE = frozenset({"state_conflict"})
"""Guest codes of a pending call that already has another answer: nothing to deliver."""


def guest_waits(arguments: Mapping[str, Any]) -> float:
    """How long the guest waits for the answer of a call: its `wait_seconds` (default `DEFAULT_WAIT_S`) plus
    `GUEST_MARGIN`, at most `GUEST_MAX` (`agent_guest.mcp_tools._forward.workvm`, every work VM and browser tool)."""
    wait = arguments.get("wait_seconds", DEFAULT_WAIT_S)
    requested = float(wait) if type(wait) is int else DEFAULT_WAIT_S
    return min(GUEST_MARGIN + requested, GUEST_MAX)


def _text(value: object, low: int, high: int) -> bool:
    return isinstance(value, str) and low <= len(value) <= high


def _integer(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _rel_path(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 4096 and _REL_RE.fullmatch(value) is not None


def _env(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= 64
        and all(
            isinstance(item, dict)
            and set(item) == {"name", "value"}
            and isinstance(item["name"], str)
            and _ENV_NAME_RE.fullmatch(item["name"]) is not None
            and _text(item["value"], 0, 32768)
            for item in value
        )
    )


def _vault(value: object) -> bool:
    """`vault` of `workvm_exec` (ADR-904 stage S1c, `common.json#/$defs/vault_vm_items`): 1 to `MAX_VAULT_ITEMS` items
    `{item, name, as?}`; never a value."""
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_VAULT_ITEMS
        and all(
            isinstance(item, dict)
            and {"item", "name"} <= set(item) <= {"item", "name", "as"}
            and isinstance(item["item"], str)
            and _UUID_RE.fullmatch(item["item"]) is not None
            and isinstance(item["name"], str)
            and _ENV_NAME_RE.fullmatch(item["name"]) is not None
            and item.get("as", "env") in ("env", "file")
            for item in value
        )
    )


def _ssh_keys(value: object) -> bool:
    """`ssh_keys` of `workvm_exec` (ADR-904 stage S1d, `common.json#/$defs/vault_ssh_keys`): 1 to `MAX_SSH_KEYS`
    distinct item IDs."""
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_SSH_KEYS
        and all(isinstance(item, str) and _UUID_RE.fullmatch(item) is not None for item in value)
        and len(set(value)) == len(value)
    )


def _machine(value: object) -> bool:
    return value in ("vm", "mac")


def _cores(value: object) -> bool:
    """`cpus` of a call that may obtain a VM (`common.json#/$defs/vm_cpus`, `agent_runner.vm_size`): an integer within
    the outer bound of every class's sizes (1 to 16); whether it is a size of the device class's table (1, 2, 4, 8, 12
    on M6; 1, 2, 4, 8, 16 on M5) the start decides."""
    return _integer(value, vm_size.MIN_CPUS, vm_size.MAX_CPUS)


RULES: Mapping[str, tuple[Mapping[str, Callable[[object], bool]], frozenset[str]]] = {
    "workvm_exec": (
        {
            "target": _machine,
            "command": lambda v: _text(v, 1, 65536),
            "cwd": lambda v: isinstance(v, str) and len(v) <= 4096 and _CWD_RE.fullmatch(v) is not None,
            "env": _env,
            "stdin": lambda v: _text(v, 0, 1048576),
            "timeout_seconds": lambda v: _integer(v, 1, 604800),
            "wait_seconds": lambda v: _integer(v, 0, 30),
            "sync": lambda v: v in ("to_vm", "none"),
            "vault": _vault,
            "ssh_keys": _ssh_keys,
            "cpus": _cores,
        },
        frozenset({"command"}),
    ),
    "workvm_output": (
        {
            "target": _machine,
            "job_id": lambda v: isinstance(v, str) and _JOB_RE.fullmatch(v) is not None,
            "offset": lambda v: _integer(v, 0, MAX_SAFE),
            "limit": lambda v: _integer(v, 1, 32768),
            "wait_seconds": lambda v: _integer(v, 0, 30),
        },
        frozenset({"job_id"}),
    ),
    "workvm_kill": (
        {
            "target": _machine,
            "job_id": lambda v: isinstance(v, str) and _JOB_RE.fullmatch(v) is not None,
            "signal": lambda v: v in ("TERM", "INT", "HUP", "KILL"),
        },
        frozenset({"job_id"}),
    ),
    "workvm_status": ({"target": _machine}, frozenset()),
    "workvm_sync": (
        {
            "target": _machine,
            "direction": lambda v: v in ("to_vm", "from_vm", "from_run"),
            "path": _rel_path,
            "run_id": lambda v: isinstance(v, str) and _RUN_RE.fullmatch(v) is not None,
        },
        frozenset({"direction"}),
    ),
    "workvm_browse": (
        {
            "url": lambda v: isinstance(v, str) and len(v) <= 4096 and _URL_RE.fullmatch(v) is not None,
            "action": lambda v: v in ("read", "screenshot", "click", "fill"),
            "selector": lambda v: _text(v, 1, 1024),
            "text": lambda v: _text(v, 0, 65536),
            "wait_ms": lambda v: _integer(v, 0, 30000),
            "path": _rel_path,
            "cpus": _cores,
        },
        frozenset({"url"}),
    ),
}
"""Argument rules per tool (`contracts/mcp/objects.json#/$defs/input_workvm_*`; a test compares the key sets).
`target` `"mac"` sends the call to the session's dedicated Mac (ADR-325 section 3), `"vm"` (the default) to the work
VM."""


def _strings(low: int, high: int, length: int) -> Callable[[object], bool]:
    return lambda value: (
        isinstance(value, list) and low <= len(value) <= high and all(_text(item, 0, length) for item in value)
    )


def _paths(value: object) -> bool:
    return isinstance(value, list) and 1 <= len(value) <= 16 and all(_rel_path(item) for item in value)


def _url(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 4096 and _URL_RE.fullmatch(value) is not None


def _bool(value: object) -> bool:
    return isinstance(value, bool)


def _target(value: object) -> bool:
    return _text(value, 1, 1024)


def _browser(fields: Mapping[str, Callable[[object], bool]], required: frozenset[str] = frozenset()) -> Any:
    """A browser tool's rules: its own fields and `snapshot` (section 13.4)."""
    return ({**fields, "snapshot": _bool}, required)


BROWSER_RULES: Mapping[str, tuple[Mapping[str, Callable[[object], bool]], frozenset[str]]] = {
    "browser_navigate": _browser(
        {
            "url": _url,
            "history": lambda v: v in ("back", "forward", "reload"),
            "query": lambda v: _text(v, 1, 512),
            "wait_until": lambda v: v in ("load", "domcontentloaded", "networkidle"),
        }
    ),
    "browser_snapshot": ({}, frozenset()),
    "browser_click": _browser(
        {
            "target": _target,
            "x": lambda v: _integer(v, 0, 1279),
            "y": lambda v: _integer(v, 0, 799),
            "double": _bool,
            "button": lambda v: v in ("left", "right", "middle"),
        }
    ),
    "browser_hover": _browser({"target": _target}, frozenset({"target"})),
    "browser_type": _browser(
        {"target": _target, "text": lambda v: _text(v, 0, 65536), "submit": _bool, "clear": _bool},
        frozenset({"target", "text"}),
    ),
    "browser_select": _browser({"target": _target, "values": _strings(1, 64, 1024)}, frozenset({"target", "values"})),
    "browser_press": _browser({"key": lambda v: _text(v, 1, 64)}, frozenset({"key"})),
    "browser_scroll": _browser({"target": _target, "dy": lambda v: _integer(v, -100000, 100000)}),
    "browser_wait": _browser(
        {
            "text": lambda v: _text(v, 1, 1024),
            "gone": lambda v: _text(v, 1, 1024),
            "url": lambda v: _text(v, 1, 4096),
            "ms": lambda v: _integer(v, 0, 20000),
            "timeout_ms": lambda v: _integer(v, 0, 20000),
        }
    ),
    "browser_evaluate": _browser({"expression": lambda v: _text(v, 1, 65536)}, frozenset({"expression"})),
    "browser_upload": _browser({"target": _target, "paths": _paths}, frozenset({"target", "paths"})),
    "browser_dialog": _browser(
        {"action": lambda v: v in ("accept", "dismiss"), "text": lambda v: _text(v, 0, 4096)}, frozenset({"action"})
    ),
    "browser_tabs": _browser(
        {
            "action": lambda v: v in ("list", "new", "select", "close"),
            "index": lambda v: _integer(v, 0, 63),
            "url": _url,
        },
        frozenset({"action"}),
    ),
    "browser_download": _browser({"target": _target, "url": _url, "path": _rel_path}),
    "browser_screenshot": _browser({"path": _rel_path, "full_page": _bool}),
}
"""Argument rules of the platform browser tools (`contracts/mcp/objects.json#/$defs/input_browser_*`, section 13.4;
a test compares the key sets)."""

TOOL_RULES = {**RULES, **BROWSER_RULES}


def _one_of(arguments: Mapping[str, Any], *names: str) -> int:
    return sum(1 for name in names if name in arguments)


COMBINED: Mapping[str, Callable[[Mapping[str, Any]], bool]] = {
    "browser_navigate": lambda a: _one_of(a, "url", "history", "query") == 1,
    "browser_click": lambda a: ("target" in a) != ("x" in a or "y" in a) and ("x" in a) == ("y" in a),
    "browser_wait": lambda a: _one_of(a, "text", "gone", "url", "ms") >= 1,
    "browser_download": lambda a: _one_of(a, "target", "url") == 1,
}
"""Rules across the arguments of a tool (exactly one of, at least one of; section 13.4)."""


def arguments_valid(tool: str, arguments: Mapping[str, Any], rules: Mapping[str, Any] = TOOL_RULES) -> bool:
    """Whether `arguments` are valid for the known `tool` of `rules` (also for a person's tool, `workvm.requests`)."""
    fields, required = rules[tool]
    return (
        required <= set(arguments) <= set(fields)
        and all(fields[name](value) for name, value in arguments.items())
        and COMBINED.get(tool, _anything)(arguments)
    )


def parse(body: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """`(pending_id, tool, arguments)` of a `workvm.call` body (`JournalRecordInvalid` otherwise)."""
    pending_id, tool, arguments = body.get("pending_id"), body.get("tool"), body.get("arguments")
    if (
        set(body) != {"pending_id", "tool", "arguments"}
        or not isinstance(pending_id, str)
        or not _UUID_RE.fullmatch(pending_id)
        or not isinstance(tool, str)
        or tool not in TOOL_RULES
        or not isinstance(arguments, dict)
        or not storable(arguments)
        or not arguments_valid(tool, arguments)
    ):
        raise JournalRecordInvalid(KIND)
    return pending_id, tool, arguments


def _anything(_arguments: Mapping[str, Any]) -> bool:
    return True


class Calls:
    """The background answering of work VM and browser calls of one daemon; without `WorkVms` (no work VMs on this
    device) every call is answered `unavailable` at once."""

    def __init__(
        self,
        workvms: WorkVms | None,
        browsers: Browsers | None = None,
        macs: Macs | None = None,
        files: Callable[[], Kept | None] | None = None,
    ) -> None:
        self.workvms = workvms
        self.browsers = browsers
        self.macs = macs
        self.files = files
        """The kept result files of the device's test runs, asked for at a call that names a run (`runfiles`)."""
        self.answered: dict[str, None] = {}
        self.running: dict[str, int] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        """The answers in flight and the work of calls answered `timeout` that still runs (`_slow_end`)."""

    def spawn(
        self,
        env: Any,
        vm: VmRow,
        session: LocalSession,
        *,
        pending_id: str,
        tool: str,
        arguments: Mapping[str, Any],
        refused: str | None = None,
        ending: bool = False,
    ) -> asyncio.Task[None] | None:
        """Answer one call in the background (`ending`: the session or its main session was released or cut here and
        is stored `stopping`, read by the journal handler, `moving.session_moving` - the call is refused like one the
        gate or the leaving mark refuses)."""
        if not self._take(pending_id):
            return None
        # the move of the task (ADR-631): the gate of a cut decision or the leaving mark refuses the call, and a call
        # that begins is counted at once - both without an await, so a decision sees every call that began
        moves = moves_of(env.context)
        moved = refused is None and (ending or moves.closed(session.task_id, session.id))
        self.running[session.id] = self.running.get(session.id, 0) + 1
        crowded = self.running[session.id] > MAX_CALLS_PER_SESSION
        task = asyncio.ensure_future(
            self._answer(
                env,
                vm,
                session,
                pending_id=pending_id,
                tool=tool,
                arguments=arguments,
                refused=refused,
                moved=moved,
                crowded=crowded,
            )
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def _take(self, pending_id: str) -> bool:
        """Whether the call is new (a pending call is taken once, also when its page is read again); it is
        remembered, the oldest beyond `PENDING_MEMORY` forgotten."""
        if pending_id in self.answered:
            return False
        self.answered[pending_id] = None
        while len(self.answered) > PENDING_MEMORY:
            del self.answered[next(iter(self.answered))]
        return True

    def elsewhere(self, env: Any, vm: VmRow, *, pending_id: str, tool: str) -> asyncio.Task[bool] | None:
        """Answer a call of a session that does not run on `vm` with the tool error `unavailable` (`ELSEWHERE`) in the
        background, once; nothing of the call runs (module docstring)."""
        if not self._take(pending_id):
            return None
        env.log(f"runner.workvm call_elsewhere vm_id={vm.id} pending_id={pending_id} tool={tool}")
        answer = _error("unavailable", ELSEWHERE)
        task = asyncio.ensure_future(
            self._deliver(env, vm, pending_id, tool=tool, answer=answer, begun=time.monotonic())
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def _answer(
        self,
        env: Any,
        vm: VmRow,
        session: LocalSession,
        *,
        pending_id: str,
        tool: str,
        arguments: Mapping[str, Any],
        refused: str | None = None,
        moved: bool = False,
        crowded: bool = False,
    ) -> None:
        """The answer of one call within the time its guest waits (module docstring): the call's work (`_work`) runs
        as its own task; one that has not ended by then is answered `timeout` (`SLOW`) and goes on without its caller,
        its end logged (`call_slow`). A tool error the session did not get is handed back (`CallFailed.unheard`)."""
        begun, unheard = time.monotonic(), list[Callable[[], None]]()
        work = asyncio.ensure_future(
            self._work(
                env,
                session,
                tool=tool,
                arguments=arguments,
                refused=refused,
                moved=moved,
                crowded=crowded,
                unheard=unheard,
            )
        )
        try:
            done, _ = await asyncio.wait({work}, timeout=max(0.0, guest_waits(arguments) - DELIVERY_S))
        except asyncio.CancelledError:  # the daemon ends: the call's work ends with it, as before the deadline
            work.cancel()
            raise
        if done:
            answer = work.result()
        else:
            answer = _error("timeout", SLOW)
            self.tasks.add(work)
            work.add_done_callback(partial(self._slow_end, env, pending_id, tool, begun=begun, unheard=unheard))
        if not await self._deliver(env, vm, pending_id, tool=tool, answer=answer, begun=begun) and done:
            _hand_back(unheard)

    def _slow_end(
        self,
        env: Any,
        pending_id: str,
        tool: str,
        work: asyncio.Task[Any],
        *,
        begun: float,
        unheard: list[Callable[[], None]],
    ) -> None:
        """A call answered `timeout` ended: its result is not sent (module docstring), only logged, and its tool error
        handed back."""
        self.tasks.discard(work)
        _hand_back(unheard)
        seconds = round(time.monotonic() - begun, 1)
        failed = None if work.cancelled() else work.exception()
        error = "cancelled" if work.cancelled() else "none" if failed is None else type(failed).__name__
        env.log(f"runner.workvm call_slow pending_id={pending_id} tool={tool} seconds={seconds} error={error}")

    async def _deliver(
        self, env: Any, vm: VmRow, pending_id: str, *, tool: str, answer: dict[str, Any], begun: float
    ) -> bool:
        """Send the answer to the guest (module docstring): a late answer (`GONE`) and one already answered (`DONE`)
        end it, a refused one is replaced by `REFUSED` once and that is sent at once, outside the `ANSWER_ATTEMPTS` of
        an unreachable guest (also after the last of them), and only an unreachable guest is asked again. False: the
        session has no answer, because the guest gave up on the call or was not reached."""
        replaced, attempt = False, 0
        while attempt < ANSWER_ATTEMPTS:
            try:
                async with await env.client(vm) as client:
                    await client.answer_pending(pending_id, answer)
                return True
            except GuestRefused as error:
                seconds = round(time.monotonic() - begun, 1)
                if error.error in GONE:
                    env.log(f"runner.workvm answer_late pending_id={pending_id} tool={tool} seconds={seconds}")
                    return False
                if error.error in DONE:
                    return True
                env.log(
                    f"runner.workvm answer_refused pending_id={pending_id} tool={tool} status={error.status}"
                    f" refusal={error.error} pointers={','.join(error.pointers) or '-'}"
                )
                if replaced:
                    return True  # it refuses whatever it is told, so also the next call's answer
                answer, replaced = _error("unavailable", REFUSED), True  # sent next, counting no attempt
            except (GuestError, RunnerError) as error:
                attempt += 1
                env.log(f"runner.workvm answer_failed pending_id={pending_id} attempt={attempt} error={error.code}")
                await asyncio.sleep(0.2 * attempt)
        return False

    async def _work(
        self,
        env: Any,
        session: LocalSession,
        *,
        tool: str,
        arguments: Mapping[str, Any],
        refused: str | None,
        moved: bool,
        crowded: bool,
        unheard: list[Callable[[], None]],
    ) -> dict[str, Any]:
        """The answer of one call (`spawn` counted it in `running` and judged the session's limit, `crowded`);
        `unheard` takes what is to be called when the session does not get it (`CallFailed.unheard`); a call
        that reached a VM (`moving.watch`, `moving.effect_of`) is counted as an effect of its task (`Moves.effect`: a
        count, so no clock of this host is compared with the store's time of a turn)."""
        try:
            if refused is not None:
                answer = _error("forbidden", refused)
            elif moved:
                answer = _error("unavailable", MOVING)
            elif crowded:
                answer = _error("unavailable", "Too many work VM calls of this session run at once. Try again.")
            else:
                # the files of a test run lie on this device: no machine is asked, whatever `target` says
                on_mac = machine(tool, arguments) == "mac" and not runfiles.asked(tool, arguments)
                rest = (
                    dict(arguments)
                    if tool in BROWSER_RULES
                    else {key: value for key, value in arguments.items() if key != "target"}
                )
                with watch() as found:
                    if on_mac:
                        answer = await self._on_mac(env, session, tool, rest)
                    else:
                        answer = await self._outcome(env, session, tool, rest, unheard)
                # a call on the dedicated Mac reaches it; a work VM or browser call only once it reached its VM
                if effect_of(tool, on_mac or bool(found)):
                    moves_of(env.context).effect(session.task_id)
        finally:
            self.running[session.id] -= 1
            moves_of(env.context).call_ended(session.task_id)  # a release reads it around its scope
        return answer

    async def _outcome(
        self,
        env: Any,
        session: LocalSession,
        tool: str,
        arguments: Mapping[str, Any],
        unheard: list[Callable[[], None]],
    ) -> dict[str, Any]:
        if self.workvms is None:
            return _error("unavailable", NOT_ENABLED)
        try:
            if tool in BROWSER_RULES:
                if self.browsers is None:
                    return _error("unavailable", NOT_ENABLED)
                result = await self.browsers.call(env, session, tool, arguments)
            elif runfiles.asked(tool, arguments):
                files = None if self.files is None else self.files()
                if files is None:
                    raise CallFailed("unavailable", NOT_ENABLED)
                result = await runfiles.bring(self.workvms.deps, files, env, session, arguments)
            else:
                result = await self.workvms.call(env, session, tool, arguments)
            return {"status": "ok", "result": result}
        except CallFailed as failed:
            if failed.unheard is not None:
                unheard.append(failed.unheard)
            return _error(failed.error, failed.message)
        except Exception as error:  # a call must always be answered; type, place and a refused thread go to the log
            env.log(f"runner.workvm call_failed tool={tool} session_id={session.id} {describe(error)}")
            return _error("unavailable", "The work VM call failed. Try again.")

    async def _on_mac(self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """A call with `target: "mac"`: the session's dedicated Mac (ADR-325 section 3)."""
        if self.macs is None:
            return _error("unavailable", NO_STOCK)
        try:
            return {"status": "ok", "result": await self.macs.call(env, session, tool, arguments)}
        except CallFailed as failed:
            return _error(failed.error, failed.message)
        except Exception as error:  # a call must always be answered; type, place and a refused thread go to the log
            env.log(f"runner.mac call_failed tool={tool} session_id={session.id} {describe(error)}")
            return _error("unavailable", "The call on the dedicated Mac failed. Try again.")


def machine(tool: str, arguments: Mapping[str, Any]) -> str | None:
    """The machine `target` of a work VM tool (`vm` or `mac`, ADR-325 section 3); None for a browser tool, whose
    `target` names an element of the page (ADR-085 section 3) and stays in its arguments."""
    if tool in BROWSER_RULES:
        return None
    value = arguments.get("target")
    return value if isinstance(value, str) else None


def _hand_back(unheard: list[Callable[[], None]]) -> None:
    """The session did not get the tool error of its call (`CallFailed.unheard`)."""
    for keep in unheard:
        keep()


def _error(code: str, message: str) -> dict[str, Any]:
    return {"status": "error", "error": {"error": code, "message": message}}


ATTRIBUTE = "_workvm_calls"


def calls_for(context: Any) -> Calls:
    """The daemon's `Calls` (created on first use with the daemon's `WorkVms`, or none)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Calls):
        return found
    workvms = workvms_for(context)
    files = None if workvms is None else lambda: runs_of(context, workvms).files
    calls = Calls(workvms, browsers_for(context), macs_for(context), files)
    setattr(context, ATTRIBUTE, calls)
    return calls


def elsewhere(env: Any, vm: VmRow, record: JournalRecord) -> None:
    """A call of a session of another VM (moved) or of none of this runner: nothing runs, but a valid call is answered
    with a named error at once (`ELSEWHERE`) instead of waiting until its tool gives up; an invalid one is left as it
    was (the loop's fact line). Also the priority lane's path (`sessions.lookahead`)."""
    try:
        pending_id, tool, _ = parse(record.body)
    except JournalRecordInvalid:
        return
    calls_for(env.context).elsewhere(env, vm, pending_id=pending_id, tool=tool)


async def workvm_call(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    session = await journal.session(conn, record)
    if session is None:
        elsewhere(journal.env, journal.vm, record)
        return
    pending_id, tool, arguments = parse(record.body)
    refused = await profile_check.tool(conn, session, tool, machine(tool, arguments))
    ending = await session_moving(conn, session.id)  # from the store: also right after a restart (ADR-631)
    calls_for(journal.env.context).spawn(
        journal.env,
        journal.vm,
        session,
        pending_id=pending_id,
        tool=tool,
        arguments=arguments,
        refused=refused,
        ending=ending,
    )


HANDLERS: dict[str, Callable[..., Any]] = {KIND: workvm_call}
