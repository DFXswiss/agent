"""The platform browser (KOR-44, ADR-085; docs/platform/spec/13-work-vm.md section 13).

`Browsers` owns the browser sessions of the device (`runner.browser_session`, `browser_records`), each driving one VM
of scope `browser` (`WorkVms.obtain`: warm pool, FIFO queue, slot, RAM, disk, boundary, billing as a run VM):

- **open** (`browser.open` executor) and **implicit open** (a browser tool of a session without an open browser
  session): the formal checks (`WorkVms.check_start`), `browser.state` `starting`, a VM of `BROWSER_CPUS` cores, the
  helper's `selftest`, the row and `browser.state` `open` (`ready_ms`: request to a browser that answers). One open
  browser session per session: `browser.open` returns the open one (`created: false`) and opens its `url`. The operation
  fails only when no browser came up; the tool answers `unavailable` with the reason.
- **calls** of the fifteen tools (`call`, from `journal.py`): `browser_navigate {query}` becomes the URL of
  `decisions.browser.search_url` (or `ok: false` while it is off), `browser_upload` copies the workspace files into the
  VM (`UPLOADS/<random>/<n>/<name>`, passed as `files`), the helper runs the action (`workvm-browser call`, untrusted
  answer, `browser_helper`), a download or screenshot is brought into the workspace (`WorkVms.fetch_file`), the
  `browser.action` event records it as text (password text and the text of a failed typing masked, one-time
  `code`/`state` of a URL redacted - `redact_url`; no picture of the page: the hub stores no pictures, ADR-085
  amendment of 2026-12-12) and the answer carries `browser_id` and `seq`. A failed action is `ok: false`,
  not a tool error.
- **failure and restart**: a call that runs into its time limit is `ok: false` `timeout` and keeps the VM; only a VM
  that then fails the `selftest` probe (10 s), or whose helper answered outside the closed schema, is deleted
  (`vm_lost`). The next call of an open browser session without a running VM (lost, or deleted by a runner restart or
  a boundary failure) obtains a fresh VM, writes `browser.state` `restarted` (`vm_lost` or `restart`) and answers with
  `RESTART_NOTICE`; only `browser_navigate {url}` runs on it, any other action answers `ok: false` and the blank page.
- **teardown**: `browser.close` (`browser_closed`), the idle pass (`browser_idle`: no call for the session's
  `idle_seconds`), the session's end (`session_ended`), the task's close (`task_closed`) and the credit stop
  (`credit_exhausted`) close the browser session with that reason; the VM is deleted with it, shielded from
  cancellation (a failed Lima deletion stays `deleting` for the sweep). A restart deletes the VMs but keeps the rows.

- **a person on the screen** (`person`, ADR-106 section 4a): from the offer of the screen until the connection ended,
  the idle pass leaves the browser open, every action of the session answers `ok: false` with `PERSON_ERROR` and
  `browser.close` and a `browser.open` with a `url` fail with it, so the session and the person never act at the same
  time. The end of the session, of its task or of the credit still closes the browser.

- **a person's tool operates it** (`browser.operate`, ADR-5285, `workvm.requests`): the same calls with the same checks,
  locks, moves and records. They differ in three points: the files of a step are an `Exchange` with the tool instead of
  the workspace, an action without an open browser fails instead of opening one (`open_for` opens it, recorded
  `implicit` like every browser session without an operation), and the answer also names a check for humans and when the
  browser closes without a further call. A vault secret is typed sealed to the helper's key (`key`, the argument
  `secret`): this process hands on only the ciphertext, and the record holds `MASK`.

Calls of one session are serialised (one browser, one page); the teardowns do not wait for a running call.
Log lines `runner.browser opened|restarted|closed|lost ...`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import tarfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from agent_runner import bulkio, sealfile
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.sessions import moving
from agent_runner.sessions.records import LocalSession
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import browser_records as rows
from agent_runner.workvm import records as vm_records
from agent_runner.workvm import sync
from agent_runner.workvm.browser_helper import (
    ANSWER_LIMIT,
    NOTICE_LIMIT,
    UPLOADS,
    Answer,
    File,
    call_argv,
    clean,
    parse_answer,
    selftest_argv,
    selftest_ok,
    upload_argv,
)
from agent_runner.workvm.browser_records import BrowserRow, new_browser_id
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import (
    BROWSER_SCOPE,
    SYNC_TIMEOUT,
    WITHDRAWN,
    CallFailed,
    Identity,
    WorkVms,
    export_directory,
    for_operation,
    new_workvm_id,
)
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.shell import EXIT_REFUSED

BROWSER_CPUS = 4
"""The cores of a platform browser VM (8 GiB RAM, `agent_runner.vm_size`), named at its request; at most the hub's cap
of an ordinary work VM while it names one (`WorkVms.cores_for`, ADR-1836)."""
IMPLICIT_NOTICE = "A browser was opened for this call (browser.open)."
RESIZED = "resized"
"""The reason of a browser VM replaced because it is larger than the hub's cap of an ordinary work VM (ADR-1836)."""
RESTART_NOTICE = "The browser VM failed and was started again; open pages, cookies and sign-ins are gone."
RESTARTED_ERROR = "The browser was started again before this action, so it did not run: open a URL first."
SEARCH_OFF = "Automated search is not switched on: open a search page with url, like a person."
LOST_ERROR = "The browser VM stopped answering and was removed; the next action starts a fresh one."
FAILED_ERROR = "The browser did not answer as expected."
BROKEN_ERROR = "The action did not complete on the runner."
TIMEOUT_ERROR = "timeout"
CLOSED_TEXT = "The browser session was closed. Try again."
PERSON_ERROR = (
    "A person has taken over the screen of this browser, so the action did not run. Wait and try again: the browser "
    "stays open until the person is done."
)
NO_BROWSER = "The session has no open browser. Open one first."
NO_SECRETS = "The browser of this sandbox is too old to take a vault item. Close it and open a new one."
BLANK = "about:blank"
MASK = "••••"
HANDED = "file"
"""The name a file of the helper has on its way to a person's tool (`Browsers._hand_over`)."""
CALL_TIMEOUT = 27.0
PROBE_TIMEOUT = 10.0
START_PROBE_TIMEOUT = 45.0
ACTION_LIMIT = 64
EVENT_TEXT_LIMIT = 1024
UPLOAD_BYTES = 100 * 1024 * 1024
FILE_TOOLS = frozenset({"browser_download", "browser_screenshot"})
SECRET_PARAMETERS = frozenset({"code", "state"})
"""Query parameters whose values are one-time secrets of a redirect (OAuth, GitHub's app manifest flow)."""
REDACTED = "redacted"


def redact_url(url: str) -> str:
    """The URL as the record keeps it: the values of `SECRET_PARAMETERS` replaced (spec 16 section 17.9). The answer to
    the caller keeps the real URL; only the row and the `browser.action` event are redacted."""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if not any(name in SECRET_PARAMETERS for name, _value in pairs):
        return url
    query = urlencode([(name, REDACTED if name in SECRET_PARAMETERS else value) for name, value in pairs])
    return urlunsplit(parts._replace(query=query))


@dataclass(frozen=True)
class BrowserSettings:
    idle_seconds: int = 600
    """`decisions.idle.browser_s`: idle time of a browser session opened without its own."""
    search_url: str = ""
    """`decisions.browser.search_url`: the template of `browser_navigate {query}` (`{q}`); empty = off."""


@dataclass
class Exchange:
    """The files of one step of a person's tool (module docstring), in a scratch directory of the task: `sent` are the
    files of an upload in the order of its `paths`, `brought` the file a download or a screenshot made."""

    scratch: Path
    sent: Sequence[Path] = ()
    brought: Path | None = None


class _Failed(Exception):
    """An action that did not run (`ok: false` with the message)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class _Moved(Exception):
    """The task moves (ADR-631, `sessions.moving`): the leaving mark of the session (released or cut here) refused the
    action before it went to the browser VM."""

    def __init__(self) -> None:
        super().__init__("moving")


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _blank(url: str, error: str) -> Answer:
    return Answer(
        ok=False,
        error=error,
        notice=None,
        url=url,
        title="",
        tab=0,
        tabs=[],
        snapshot="",
        masked=False,
        result=None,
        file=None,
    )


def _short(value: object) -> str | None:
    return None if value is None else clean(str(value), EVENT_TEXT_LIMIT)


def describe(tool: str, arguments: Mapping[str, Any]) -> tuple[str, str | None, str | None]:  # noqa: PLR0911
    """`(action, target, text)` of the `browser.action` event of a call (unmasked, uncut)."""
    action = tool.removeprefix("browser_")
    target = arguments.get("target")
    if tool == "browser_navigate":
        if "history" in arguments:
            return str(arguments["history"]), None, None
        if "query" in arguments:
            return "search", None, arguments["query"]
        return action, arguments.get("url"), None
    if tool == "browser_click":
        name = "double_click" if arguments.get("double") is True else action
        return name, target if "x" not in arguments else f"{arguments['x']},{arguments['y']}", None
    if tool in ("browser_dialog", "browser_tabs"):
        detail = arguments.get("text") if tool == "browser_dialog" else arguments.get("url", arguments.get("index"))
        return f"{action}.{arguments['action']}", None, detail
    if tool == "browser_download":
        return action, target or arguments.get("url"), None
    texts = {
        "browser_type": MASK if "secret" in arguments else arguments.get("text"),
        "browser_select": ", ".join(arguments.get("values", [])),
        "browser_press": arguments.get("key"),
        "browser_scroll": arguments.get("dy"),
        "browser_evaluate": arguments.get("expression"),
        "browser_upload": ", ".join(arguments.get("paths", [])),
        "browser_wait": next(
            (arguments[key] for key in ("text", "gone", "url") if key in arguments),
            f"{arguments['ms']} ms" if "ms" in arguments else None,
        ),
    }
    return action, target, texts.get(tool)


@dataclass
class Browsers:
    workvms: WorkVms
    settings: BrowserSettings = field(default_factory=BrowserSettings)
    clock: Callable[[], float] = time.monotonic
    live: Any = None
    """The live picture (`browser_live.LiveStreams`; stopped when a browser session closes or loses its VM)."""
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    persons: dict[str, int] = field(default_factory=dict)
    """The sessions whose browser's screen a person has now, with the number of connections (`person`)."""
    arriving: Counter[str] = field(default_factory=Counter)
    """Per session the steps of a person's tool that arrive or run now (`receiving`)."""

    @property
    def db(self) -> Any:
        return self.workvms.deps.db

    def now(self) -> datetime:
        return self.workvms.deps.now()

    def log(self, text: str) -> None:
        self.workvms.deps.log(f"runner.browser {text}")

    def _lock(self, session_id: str) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())

    def _prune(self, session_id: str) -> None:
        """Forget the lock of a session whose browser session closed, unless someone holds or waits for it."""
        lock = self.locks.get(session_id)
        if lock is not None and not lock.locked() and not getattr(lock, "_waiters", None):
            del self.locks[session_id]

    def _stop_live(self, session_id: str) -> None:
        if self.live is not None:
            self.live.stop(session_id)

    @contextlib.asynccontextmanager
    async def person(self, session_id: str) -> AsyncIterator[None]:
        """A person has the screen of the session's browser (module docstring). An action that runs now ends first; the
        idle time starts again at the end."""
        async with self._lock(session_id):
            self.persons[session_id] = self.persons.get(session_id, 0) + 1
        try:
            yield
        finally:
            try:  # before the hold goes, so no idle pass sees the old time in between
                row = await rows.open_of(self.db, session_id)
                if row is not None:
                    await rows.update(self.db, row.browser_id, last_call_at=self.now())
            finally:
                left = self.persons[session_id] - 1
                if left:
                    self.persons[session_id] = left
                else:
                    del self.persons[session_id]
                self._prune(session_id)

    @contextlib.contextmanager
    def receiving(self, session_id: str) -> Iterator[None]:
        """A step of a person's tool arrives with its files and runs; the idle pass leaves the session's browser open
        meanwhile, and the step itself starts the idle time again."""
        self.arriving[session_id] += 1
        try:
            yield
        finally:
            self.arriving[session_id] -= 1
            if not self.arriving[session_id]:
                del self.arriving[session_id]

    # -- executors ---------------------------------------------------------------------------------------------

    async def open(self, ctx: OperationContext) -> dict[str, Any]:
        """The `browser.open` executor (module docstring). A start it puts into the queue names the operation
        (`for_operation`: a cut sets it aside only while that start waits), and the navigation to `url` that reached
        the browser VM counts as an effect of the task (`moving.watch`, ADR-631 section 6 step 2)."""
        with for_operation(ctx.operation.id):
            opened, _page = await self._open(ctx.env, ctx.context, ctx.session, ctx.params, ctx.operation.id)
        return opened

    async def open_for(
        self, context: Any, session: LocalSession, params: Mapping[str, Any], exchange: Exchange
    ) -> dict[str, Any]:
        """`open` for a person's tool (module docstring): with the answer of the page that is open then, like that of an
        action (`call`), so a page that did not load and a check for humans are told at once."""
        opened, page = await self._open(None, context, session, params, None, exchange=exchange)
        return {**page, **opened}

    def _closes_at(self, idle_seconds: int) -> str:
        """When the browser session closes without a further call."""
        return _iso(self.now() + timedelta(seconds=idle_seconds))

    async def _open(
        self,
        env: Any,
        context: Any,
        session: LocalSession,
        params: Mapping[str, Any],
        operation_id: str | None,
        *,
        exchange: Exchange | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """The result of `browser.open` and the answer of the page: of the navigation to `url`, for a person's tool
        (`exchange`) without one of a snapshot, else empty."""
        begun = self.clock()
        idle = int(params.get("idle_seconds", self.settings.idle_seconds))
        async with self._lock(session.id):
            row = await rows.open_of(self.db, session.id)
            created = row is None
            notices: list[str] = []
            if row is None:
                row, vm = await self._create(session, operation_id=operation_id, idle_seconds=idle, wait=True)
            else:
                if "url" in params and session.id in self.persons:
                    raise OperationFailed("upstream_error", message=PERSON_ERROR)
                if "idle_seconds" in params:
                    await rows.update(self.db, row.browser_id, idle_seconds=idle)
                    row = replace(row, idle_seconds=idle)
                vm, restarted = await self._ensure(session, row, wait=True)
                notices = [RESTART_NOTICE] if restarted else []
            ready_ms = int((self.clock() - begun) * 1000)
            page: dict[str, Any] = {}
            url, title = row.url, ""
            if "url" in params or exchange is not None:
                tool, arguments = "browser_snapshot", {}
                if "url" in params:
                    tool, arguments = "browser_navigate", {"url": params["url"]}
                moves = moving.moves_of(context)
                with moving.watch() as found:
                    try:
                        page = await self._act(
                            env,
                            session,
                            row,
                            vm,
                            tool=tool,
                            arguments=arguments if exchange is not None else {**arguments, "snapshot": False},
                            begun=self.clock(),
                            notices=notices,
                            restarted=False,
                            moves=moves,
                            exchange=exchange,
                        )
                    except _Moved:  # its session leaves: the navigation never went out (ADR-631 section 6)
                        raise OperationFailed("device_short", message=WITHDRAWN) from None
                    finally:  # also a navigation that failed after it reached the browser VM
                        if moving.effect_of(tool, bool(found)):
                            moves.effect(session.task_id)
                url, title = str(page["url"]), str(page["title"])
        opened = {
            "browser_id": row.browser_id,
            "created": created,
            "state": "open",
            "workvm_id": vm.id,
            "ready_ms": ready_ms,
            "idle_seconds": row.idle_seconds,
            "url": url,
            "title": title,
        }
        return opened, page

    async def close(self, ctx: OperationContext) -> dict[str, Any]:
        """The `browser.close` executor (`close_for`)."""
        return await self.close_for(ctx.session)

    async def close_for(self, session: LocalSession) -> dict[str, Any]:
        """Close the session's open browser session, else name how the last one ended."""
        async with self._lock(session.id):
            row = await rows.open_of(self.db, session.id)
            if row is not None and session.id in self.persons:
                raise OperationFailed("upstream_error", message=PERSON_ERROR)
            closed = None if row is None else await self._close(row, "browser_closed")
            last = closed or await rows.last_of(self.db, session.id)
        self._prune(session.id)
        if closed is not None:
            return {"closed": True, "browser_id": closed.browser_id, "actions": closed.seq, "reason": "browser_closed"}
        if last is None:
            return {"closed": False, "browser_id": None, "actions": 0, "reason": None}
        return {"closed": False, "browser_id": last.browser_id, "actions": last.seq, "reason": last.close_reason}

    # -- tool calls --------------------------------------------------------------------------------------------

    async def key(self, session: LocalSession) -> str:
        """The public key of the session's browser helper, which a vault secret is sealed to (module docstring): no
        action of the page, so the record holds none."""
        async with self._lock(session.id):
            row = await rows.open_of(self.db, session.id)
            if row is None:
                raise CallFailed("not_found", NO_BROWSER)
            try:
                vm, restarted = await self._ensure(session, row, wait=True)
            except OperationFailed as failed:
                message = failed.message or failed.code
                raise CallFailed("unavailable", f"The browser VM could not be started again: {message}") from None
            if restarted:  # the page the secret was meant for is gone: told here, since the next step finds the browser
                raise CallFailed("unavailable", RESTARTED_ERROR)
            answer = await self._run(row, vm, "browser_key", {"snapshot": False})
        if answer.ok and answer.result is not None:
            return answer.result
        outdated = (answer.error or "").startswith("Unknown tool")
        raise CallFailed("unavailable", NO_SECRETS if outdated else answer.error or FAILED_ERROR)

    async def call(
        self,
        env: Any,
        session: LocalSession,
        tool: str,
        arguments: Mapping[str, Any],
        exchange: Exchange | None = None,
    ) -> dict[str, Any]:
        """The answer of one browser tool call (raises `CallFailed` for a tool error); `exchange`: a step of a
        person's tool (module docstring)."""
        begun = self.clock()
        async with self._lock(session.id):
            row = await rows.open_of(self.db, session.id)
            notices: list[str] = []
            restarted = False
            if row is None and exchange is not None:
                raise CallFailed("not_found", NO_BROWSER)
            if row is None:
                try:
                    row, vm = await self._create(
                        session, operation_id=None, idle_seconds=self.settings.idle_seconds, wait=False
                    )
                except OperationFailed as failed:
                    message = failed.message or failed.code
                    raise CallFailed("unavailable", f"No browser could be opened: {message}") from None
                notices.append(IMPLICIT_NOTICE)
            else:
                try:
                    vm, restarted = await self._ensure(session, row, wait=exchange is not None)
                except OperationFailed as failed:
                    message = failed.message or failed.code
                    raise CallFailed("unavailable", f"The browser VM could not be started again: {message}") from None
                if restarted:
                    notices.append(RESTART_NOTICE)
            try:
                return await self._act(
                    env, session, row, vm, tool=tool, arguments=arguments, begun=begun, notices=notices,
                    restarted=restarted, moves=moving.moves_of(getattr(env, "context", None)), exchange=exchange,
                )  # fmt: skip
            except _Moved:  # its session leaves: the action never went out (ADR-631 section 6)
                raise CallFailed("unavailable", moving.MOVING) from None

    async def _act(
        self,
        env: Any,
        session: LocalSession,
        row: BrowserRow,
        vm: WorkVm,
        *,
        tool: str,
        arguments: Mapping[str, Any],
        begun: float,
        notices: Sequence[str],
        restarted: bool,
        moves: moving.Moves,
        exchange: Exchange | None = None,
    ) -> dict[str, Any]:
        """One action in the browser VM. Only a decided move refuses it with `_Moved`: the leaving mark of its session
        (`moves.leaving`, set by a release or a cut before its stop commits) - checked after the last `await` before
        the action goes out, with none between the check, the task's count of actions in flight (`moves.act_began`)
        and `moving.reached`, so an action after a move was decided never reaches the browser VM (ADR-631 section 6).
        The closed gate alone refuses only new calls and operations (`Calls.spawn`, the operation pipeline), so an
        action that passed the check goes on; a decision answers `busy` while one is in flight (`moves.acting_of`,
        read with no `await` before the leaving mark), whatever call or operation it belongs to."""
        seq = await rows.next_seq(self.db, row.browser_id, self.now())
        if seq is None:
            raise CallFailed("unavailable", CLOSED_TEXT)
        file: dict[str, Any] | None = None
        try:
            if session.id in moves.leaving:
                raise _Moved
            if session.id in self.persons:  # it never goes to the browser VM: not in flight and no effect of the task
                answer = _blank(BLANK if restarted else row.url, PERSON_ERROR)
            else:
                moves.act_began(session.task_id)  # in flight from here: a decision answers `busy` until it ends
                try:
                    moving.reached()  # the action goes to the browser VM: it counts for a cut (ADR-631 section 6)
                    answer, file = await self._perform(
                        env, session, row, vm, seq,
                        tool=tool, arguments=arguments, restarted=restarted, exchange=exchange,
                    )  # fmt: skip
                finally:
                    moves.act_ended(session.task_id)
        except BaseException as error:  # the used seq still gets its entry: the record has no gaps
            # a refused action records the text its caller gets (`moving.MOVING`)
            broken = _blank(row.url, moving.MOVING if isinstance(error, _Moved) else BROKEN_ERROR)
            await asyncio.shield(
                asyncio.ensure_future(
                    self._finish(row, seq, tool=tool, arguments=arguments, answer=broken, notices=notices, begun=begun)
                )
            )
            raise
        notice = await self._finish(
            row, seq, tool=tool, arguments=arguments, answer=answer, notices=notices, begun=begun
        )
        operated = {} if exchange is None else {
            "human_check": answer.human_check,
            "idle_seconds": row.idle_seconds,
            "closes_at": self._closes_at(row.idle_seconds),
        }  # fmt: skip
        return {
            **operated,
            "browser_id": row.browser_id,
            "seq": seq,
            "ok": answer.ok,
            "error": answer.error,
            "notice": notice,
            "url": answer.url,
            "title": answer.title,
            "tab": answer.tab,
            "tabs": answer.tabs,
            "snapshot": "" if arguments.get("snapshot") is False else answer.snapshot,
            "result": answer.result,
            "file": file,
        }

    async def _perform(
        self,
        env: Any,
        session: LocalSession,
        row: BrowserRow,
        vm: WorkVm,
        seq: int,
        *,
        tool: str,
        arguments: Mapping[str, Any],
        restarted: bool,
        exchange: Exchange | None,
    ) -> tuple[Answer, dict[str, Any] | None]:
        """The helper's answer of one action and the file it brought into the workspace (or the `exchange`)."""
        request = dict(arguments)
        file: dict[str, Any] | None = None
        try:
            if tool == "browser_navigate" and "query" in request:
                request["url"] = self._search(str(request.pop("query")))
            if restarted and not (tool == "browser_navigate" and "url" in request):
                raise _Failed(RESTARTED_ERROR)
            if tool == "browser_upload":
                request["files"] = await self._upload(env, vm, session, list(request.pop("paths")), exchange)
            request.pop("path", None)
            answer = await self._run(row, vm, tool, request)
            if answer.ok and answer.file is not None and tool in FILE_TOOLS:
                if exchange is not None:
                    file, error = await self._hand_over(vm, answer.file, exchange)
                else:
                    target = str(arguments.get("path") or self._default_path(tool, row, seq, answer.file))
                    file, error = await self._bring(env, vm, session, answer.file, target)
                if error is not None:
                    answer = replace(answer, ok=False, error=error)
        except _Failed as failed:
            answer = _blank(BLANK if restarted else row.url, failed.message)
        return answer, file

    async def _finish(
        self,
        row: BrowserRow,
        seq: int,
        *,
        tool: str,
        arguments: Mapping[str, Any],
        answer: Answer,
        notices: Sequence[str],
        begun: float,
    ) -> str | None:
        """Update the row and write the `browser.action` entry of `seq`; the answer's notice."""
        notice = clean(" ".join([*notices, *([answer.notice] if answer.notice else [])]), NOTICE_LIMIT) or None
        await rows.update(self.db, row.browser_id, url=redact_url(answer.url), last_call_at=self.now())
        duration_ms = max(0, int((self.clock() - begun) * 1000))
        await self._action_event(
            row, seq, tool=tool, arguments=arguments, answer=answer, notice=notice, duration_ms=duration_ms
        )
        return notice

    def _search(self, query: str) -> str:
        if not self.settings.search_url:
            raise _Failed(SEARCH_OFF)
        return self.settings.search_url.replace("{q}", quote_plus(query))

    async def _run(self, row: BrowserRow, vm: WorkVm, tool: str, request: Mapping[str, Any]) -> Answer:
        """One helper call; a time-out keeps the VM unless the probe fails, an answer outside the schema loses it."""
        shell = self.workvms.deps.shell_for(vm)
        stdin = json.dumps({"tool": tool, "arguments": request}).encode("utf-8")
        result = await shell(call_argv(), stdin=stdin, timeout=CALL_TIMEOUT, limit=ANSWER_LIMIT + 1)
        if result.returncode == 0 or result.truncated:
            try:
                return parse_answer(result)
            except WorkVmError:
                await self._lose(row, vm)
                return _blank(row.url, LOST_ERROR)
        if result.returncode == EXIT_REFUSED:
            # the linger bound refused it (`shell.EXIT_REFUSED`, WV-48): no answer from the VM. A probe would be refused
            # as well, so the health pass decides: a VM whose alarm it raised (silent for `UNRESPONSIVE_SECONDS`,
            # `WorkVms.unheard`) is lost like after a failed probe; any other is busy and answers like a time-out
            if vm.id in self.workvms.alerted:
                await self._lose(row, vm)
                return _blank(row.url, LOST_ERROR)
            return _blank(row.url, TIMEOUT_ERROR)
        if not await self._probe(vm, PROBE_TIMEOUT):
            await self._lose(row, vm)
            return _blank(row.url, LOST_ERROR)
        return _blank(row.url, TIMEOUT_ERROR if result.returncode == EXIT_TIMEOUT else FAILED_ERROR)

    def _default_path(self, tool: str, row: BrowserRow, seq: int, found: File) -> str:
        if tool == "browser_download":
            return f".browser/downloads/{found.name}"
        return f".browser/screenshots/{row.browser_id}-{seq}.png"

    async def _bring(
        self, env: Any, vm: WorkVm, session: LocalSession, found: File, target: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Bring the helper's file into the workspace at `target`: `(file, None)` or `(None, error)`."""
        try:
            await self.workvms.fetch_file(env, vm, session, found.path, target)
        except CallFailed as failed:
            return None, f"The file could not be saved in the workspace: {failed.message}"
        except RunnerError:
            return None, "The file could not be brought into the workspace."
        return {"path": target, "name": found.name, "bytes": found.bytes}, None

    async def _hand_over(self, vm: WorkVm, found: File, exchange: Exchange) -> tuple[dict[str, Any] | None, str | None]:
        """Bring the helper's file into the `exchange`: `(file, None)` or `(None, error)`. Its name is told to the
        tool only: no command line carries it."""
        packed, brought = exchange.scratch / "brought.tar", exchange.scratch / "brought"
        try:
            await self.workvms.pack_file(vm, found.path, HANDED, packed)
            size = await bulkio.run(sync.unpack_single, packed, HANDED, brought)
        except RunnerError:
            return None, "The file could not be brought out of the browser VM."
        exchange.brought = brought
        return {"name": found.name, "bytes": size}, None

    async def _upload(
        self, env: Any, vm: WorkVm, session: LocalSession, paths: Sequence[str], exchange: Exchange | None
    ) -> list[str]:
        """Copy the files - of the workspace, or those the person's tool sent - into the VM
        (`UPLOADS/<random>/<n>/<name>`); their VM paths in the given order."""
        destination = f"{UPLOADS}/{secrets.token_hex(8)}"
        files = [f"{destination}/{index}/{path.rpartition('/')[2]}" for index, path in enumerate(paths)]
        async with bulkio.scratch_dir(self.workvms.deps.scratch, session.task_id) as scratch:
            packed = Path(scratch) / "upload.tar"
            if exchange is None:
                await self._pack_workspace(env, session, paths, packed)
            else:
                await bulkio.run(_pack_sent, exchange.sent, paths, packed)
            shell = self.workvms.deps.shell_for(vm)
            copied = await shell(upload_argv(destination), stdin=packed, timeout=SYNC_TIMEOUT, limit=4096)
        if copied.returncode != 0:
            raise _Failed("The files could not be copied into the browser VM.")
        return files

    async def _pack_workspace(self, env: Any, session: LocalSession, paths: Sequence[str], packed: Path) -> None:
        """Write the workspace files `paths` to the upload tar `packed` as `<n>/<name>`."""
        groups: dict[str, list[tuple[int, str]]] = {}
        for index, path in enumerate(paths):
            directory, _, name = path.rpartition("/")
            groups.setdefault(directory or ".", []).append((index, name))
        total = 0
        with (
            sealfile.open_write(packed) as sink,
            tarfile.open(fileobj=sink, mode="w", format=tarfile.PAX_FORMAT) as out,
        ):
            for number, (directory, wanted) in enumerate(groups.items()):
                exported = packed.parent / f"export-{number}.tar"
                try:
                    await export_directory(env, session, directory, exported)
                    manifest = sync.read_export(exported).manifest
                except CallFailed as failed:
                    raise _Failed(f"The files could not be read from the workspace: {failed.message}") from None
                except RunnerError:
                    raise _Failed("The files could not be read from the workspace.") from None
                for index, name in wanted:
                    if name not in manifest:
                        raise _Failed(f"There is no file {paths[index]} in the workspace.")
                    total += manifest[name].size
                if total > UPLOAD_BYTES:
                    raise _Failed("The files are larger than the browser accepts (100 MiB).")
                _copy(exported, out, wanted)

    async def _action_event(
        self,
        row: BrowserRow,
        seq: int,
        *,
        tool: str,
        arguments: Mapping[str, Any],
        answer: Answer,
        notice: str | None,
        duration_ms: int,
    ) -> None:
        """The `browser.action` entry of `seq`: text only, never a picture of the page (ADR-085 amendment of
        2026-12-12). Only the helper sees whether the typed field is a password field, so the text of a `browser_type`
        that did not succeed (refused, timed out, lost, no such field) is masked as well."""
        action, target, text = describe(tool, arguments)
        masked = answer.masked or (tool == "browser_type" and not answer.ok)
        body = {
            "browser_id": row.browser_id,
            "seq": seq,
            "tool": tool,
            "action": clean(action, ACTION_LIMIT),
            "target": _short(target),
            "text": MASK if masked and text is not None else _short(text),
            "url": redact_url(answer.url),
            "title": answer.title,
            "tab": answer.tab,
            "ok": answer.ok,
            "error": answer.error,
            "notice": notice,
            "at": _iso(self.now()),
            "duration_ms": duration_ms,
        }
        await self._emit(row, "browser.action", body)

    # -- browser sessions and their VMs ------------------------------------------------------------------------

    async def _create(
        self, session: LocalSession, *, operation_id: str | None, idle_seconds: int, wait: bool
    ) -> tuple[BrowserRow, WorkVm]:
        """A new browser session with a running browser (`browser.state` `starting`, then `open`). Opened inside a tool
        call (`wait` False), it does not wait for the volume of the slot homes: the guest waits less than that."""
        begun = self.clock()
        await self.workvms.check_start(session, cpus=self.workvms.cores_for(BROWSER_SCOPE, BROWSER_CPUS), wait=wait)
        opened = self.now()
        draft = BrowserRow(
            browser_id=new_browser_id(),
            operation_id=operation_id,
            session_id=session.id,
            task_id=session.task_id,
            org_id=session.org_id,
            wg_id=session.wg_id,
            workvm_id=new_workvm_id(),
            state="open",
            seq=0,
            frame_seq=0,
            idle_seconds=idle_seconds,
            url=BLANK,
            ready_ms=0,
            implicit=operation_id is None,
            opened_at=opened,
            last_call_at=opened,
            closed_at=None,
            close_reason=None,
        )
        await self._state(draft, "starting")
        try:
            vm = await self._start_vm(session, implicit=draft.implicit, workvm_id=draft.workvm_id, wait=wait)
            try:
                row = await rows.insert(self.db, replace(draft, ready_ms=int((self.clock() - begun) * 1000)))
            except BaseException:
                await self.workvms.delete(vm, reason="failed")
                raise
        except BaseException:  # the countdown ends on every failure
            await asyncio.shield(asyncio.ensure_future(self._state(draft, "closed", reason="failed")))
            raise
        await self._state(row, "open")
        self.log(f"opened browser_id={row.browser_id} ready_ms={row.ready_ms} workvm_id={vm.id}")
        return row, vm

    async def _start_vm(
        self, session: LocalSession, *, implicit: bool, workvm_id: str | None, wait: bool = True
    ) -> WorkVm:
        # at most the hub's cap of an ordinary work VM (ADR-1836): no multi-core browser while it holds
        cpus = self.workvms.cores_for(BROWSER_SCOPE, BROWSER_CPUS)
        vm = await self.workvms.obtain(
            session, scope=BROWSER_SCOPE, cpus=cpus, implicit=implicit, workvm_id=workvm_id, wait=wait
        )
        try:
            ready = await self._probe(vm, START_PROBE_TIMEOUT)
            if not ready:  # a first Chromium start under load can outlast the helper's own wait: once more
                self.log(f"start_probe_failed workvm_id={vm.id} attempt=1")
                ready = await self._probe(vm, START_PROBE_TIMEOUT)
        except BaseException:
            await self.workvms.delete(vm, reason="failed")
            raise
        if not ready:
            await self.workvms.delete(vm, reason="failed")
            raise OperationFailed("upstream_error", retryable=True, message="The browser did not start in its VM.")
        return vm

    async def _probe(self, vm: WorkVm, timeout: float) -> bool:
        shell = self.workvms.deps.shell_for(vm)
        begun = self.clock()
        result = await shell(selftest_argv(), stdin=None, timeout=timeout, limit=4096)
        ok = selftest_ok(result)
        if not ok:  # the helper's own sentence (untrusted: printable, at most 160 characters) goes to the log only
            said = "".join(char if char.isprintable() else " " for char in result.stdout.decode("utf-8", "replace"))
            self.log(
                f"probe_failed workvm_id={vm.id} rc={result.returncode} ms={int((self.clock() - begun) * 1000)}"
                f" said={json.dumps(said.strip()[:160])}"
            )
        return ok

    async def _running(self, row: BrowserRow) -> WorkVm | None:
        vm = None if row.workvm_id is None else await vm_records.get(self.db, row.workvm_id)
        return vm if vm is not None and vm.state == "running" else None

    async def _ensure(self, session: LocalSession, row: BrowserRow, *, wait: bool) -> tuple[WorkVm, bool]:
        """The running VM of an open browser session, or a fresh one (`True`: restarted); `wait` False inside a tool
        call: no wait for the volume of the slot homes. A browser VM larger than the hub's cap of an ordinary work VM
        (one opened before the cap, ADR-1836) takes no further action: it is replaced by a VM within the cap with the
        reason `resized` (a browser VM holds no files of the session; its pages and sign-ins go, as the restart notice
        says)."""
        vm = await self._running(row)
        resized = vm is not None and self.workvms.drained(vm) is not None
        if vm is not None and not resized:
            return vm, False
        if resized:
            assert vm is not None
            self.log(f"resized browser_id={row.browser_id} workvm_id={vm.id} cpus={vm.cpus}")
        old = None if row.workvm_id is None else await vm_records.get(self.db, row.workvm_id)
        reason = RESIZED if resized else "vm_lost"
        if old is not None:
            if not resized and await vm_records.delete_reason(self.db, old.id) == "restart":
                reason = "restart"
            elif old.state not in ("deleted", "deleting"):
                await self.workvms.delete(old, reason=reason)
        vm = await self._start_vm(session, implicit=row.implicit, workvm_id=None, wait=wait)
        if not await rows.update(self.db, row.browser_id, workvm_id=vm.id):  # closed meanwhile: the VM goes
            await self.workvms.delete(vm, reason="browser_closed")
            raise OperationFailed("upstream_error", retryable=True, message=CLOSED_TEXT)
        await self._state(replace(row, workvm_id=vm.id), "restarted", reason=reason)
        self.log(f"restarted browser_id={row.browser_id} reason={reason} workvm_id={vm.id}")
        return vm, True

    async def _lose(self, row: BrowserRow, vm: WorkVm) -> None:
        """The VM stopped answering: it goes (`vm_lost`); the browser session stays open for the next call."""
        self.log(f"lost browser_id={row.browser_id} workvm_id={vm.id}")
        self._stop_live(row.session_id)
        await self.workvms.delete(vm, reason="vm_lost")

    async def lose(self, browser_id: str, workvm_id: str) -> None:
        """The live picture found the helper broken: its VM goes like a call's (`vm_lost`)."""
        row = next((found for found in await rows.open_rows(self.db) if found.browser_id == browser_id), None)
        vm = await vm_records.get(self.db, workvm_id)
        if row is not None and vm is not None and row.workvm_id == workvm_id:
            await self._lose(row, vm)

    async def running(self, session_id: str) -> tuple[BrowserRow, WorkVm] | None:
        """The open browser session of a session with its running VM (for the live picture)."""
        row = await rows.open_of(self.db, session_id)
        vm = None if row is None else await self._running(row)
        return None if row is None or vm is None else (row, vm)

    # -- teardown ----------------------------------------------------------------------------------------------

    async def _close(self, row: BrowserRow, reason: str) -> BrowserRow | None:
        """Close the browser session and delete its VM, shielded from cancellation; None when it was closed."""
        return await asyncio.shield(asyncio.ensure_future(self._closing(row, reason)))

    async def _closing(self, row: BrowserRow, reason: str) -> BrowserRow | None:
        closed = await rows.close(self.db, row.browser_id, reason=reason, at=self.now())
        if closed is None:
            return None
        try:
            self._stop_live(closed.session_id)
            vm = None if closed.workvm_id is None else await vm_records.get(self.db, closed.workvm_id)
            if vm is not None and vm.state != "deleted":
                await self.workvms.delete(vm, reason=reason)
        finally:
            await self._state(closed, "closed", reason=reason)
            self.log(f"closed browser_id={closed.browser_id} reason={reason} actions={closed.seq}")
        return closed

    async def session_ended(self, session_id: str, *, reason: str = "session_ended") -> list[str]:
        """The session ended (or its task closed): its browser session closes with the reason. Under the session's
        lock, so a call that opens a browser right now finishes first and its browser closes too."""
        async with self._lock(session_id):
            row = await rows.open_of(self.db, session_id)
            closed = None if row is None else await self._close(row, reason)
        self._prune(session_id)
        return [] if closed is None else [closed.browser_id]

    async def close_task(self, task_id: str) -> list[str]:
        """Every browser session of a closed task closes (`task_closed`); returns their IDs."""
        return await self._close_all("task_closed", lambda row: row.task_id == task_id)

    async def _endable(self) -> Callable[[str | None], bool]:
        """Whether a pass may end the VM of an ID now: every one, but while the volume of the slot homes is away
        (`WorkVms.volume_away`) only one on another device, which has no disk there. The deletion of a VM of this
        device would count as done and mark it deleted while its disk stays."""
        if not await self.workvms.volume_away():
            return lambda _workvm_id: True
        elsewhere = {vm.id for vm in await vm_records.placed(self.db)}
        return lambda workvm_id: workvm_id in elsewhere

    async def credit_pass(self) -> list[str]:
        """The browser sessions of organizations whose credit is used up close (`credit_exhausted`), of those whose VM
        may end now (`_endable`); the next desired state closes the others."""
        exhausted, endable = self.workvms.deps.exhausted, await self._endable()
        return await self._close_all("credit_exhausted", lambda row: endable(row.workvm_id) and exhausted(row.org_id))

    async def idle_pass(self) -> list[str]:
        """Browser sessions without a call for their `idle_seconds` close (`browser_idle`); a session whose call
        runs now, whose files arrive or whose screen a person has is skipped, and one whose VM may not end now
        (`_endable`) waits for a later round. Then browser VMs no open browser session refers to go (`sweep`)."""
        now, endable = self.now(), await self._endable()
        closed = await self._close_all(
            "browser_idle",
            lambda row: (
                endable(row.workvm_id)
                and row.session_id not in self.persons
                and row.session_id not in self.arriving
                and now - row.last_call_at >= timedelta(seconds=row.idle_seconds)
            ),
            wait=False,
        )
        await self.sweep()
        return closed

    async def _close_all(self, reason: str, chosen: Callable[[BrowserRow], bool], *, wait: bool = True) -> list[str]:
        """Close the chosen open browser sessions under their session's lock (a call that starts a VM finishes
        first); without `wait` a session whose call runs now is skipped."""
        closed: list[str] = []
        for row in await rows.open_rows(self.db):
            if not chosen(row):
                continue
            lock = self._lock(row.session_id)
            if not wait and lock.locked():
                continue
            async with lock:
                fresh = await rows.open_of(self.db, row.session_id)
                done = None
                if fresh is not None and fresh.browser_id == row.browser_id and chosen(fresh):
                    done = await self._close(fresh, reason)
            self._prune(row.session_id)
            if done is not None:
                closed.append(row.browser_id)
        return closed

    async def sweep(self) -> list[str]:
        """Delete live browser VMs that no open browser session refers to (left by a race with a teardown) unless
        their session is starting one now or they may not end now (`_endable`); returns their IDs."""
        endable = await self._endable()
        referenced = {row.workvm_id for row in await rows.open_rows(self.db)}
        removed: list[str] = []
        for vm in await vm_records.every(self.db, "starting", "running", "stopping", "stopped"):
            if vm.scope != BROWSER_SCOPE or vm.id in referenced or not endable(vm.id):
                continue
            lock = self.locks.get(vm.session_id or vm.requested_by)
            if lock is not None and lock.locked():
                continue
            await self.workvms.delete(vm, reason="failed")
            self.log(f"orphan_deleted workvm_id={vm.id}")
            removed.append(vm.id)
        return removed

    # -- events ------------------------------------------------------------------------------------------------

    async def _state(self, row: BrowserRow, state: str, *, reason: str | None = None) -> None:
        closed_at = row.closed_at or (self.now() if state == "closed" else None)
        body = {
            "browser_id": row.browser_id,
            "operation_id": row.operation_id,
            "implicit": row.implicit,
            "state": state,
            "workvm_id": row.workvm_id,
            "reason": reason,
            "url": row.url,
            "actions": row.seq,
            "ready_ms": row.ready_ms,
            "idle_seconds": row.idle_seconds,
            "opened_at": _iso(row.opened_at),
            "closed_at": None if closed_at is None else _iso(closed_at),
        }
        await self._emit(row, "browser.state", body)

    async def _emit(self, row: BrowserRow, kind: str, body: Mapping[str, Any]) -> None:
        try:
            await self.workvms.deps.emit(Identity(row.org_id, row.wg_id, row.task_id, row.session_id), kind, body)
        except Exception as error:  # the record must not break the browser; the log keeps the fact
            self.log(f"event_failed kind={kind} error={type(error).__name__}")


def _copy(exported: Path, out: tarfile.TarFile, wanted: Sequence[tuple[int, str]]) -> None:
    """Add the wanted files of a checked guest export to the upload tar as `<n>/<name>`."""
    names: dict[str, list[int]] = {}
    for index, name in wanted:
        names.setdefault(name, []).append(index)
    with sealfile.open_read(exported) as sealed, tarfile.open(fileobj=sealed, mode="r|") as source:
        for member in source:
            if member.name not in names:
                continue
            reader = source.extractfile(member)
            assert reader is not None  # a checked export holds regular files only
            data = reader.read()
            for index in names[member.name]:
                info = tarfile.TarInfo(f"{index}/{member.name}")
                info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
                out.addfile(info, _bytes(data))


def _pack_sent(sent: Sequence[Path], paths: Sequence[str], packed: Path) -> None:
    """Write the files a person's tool sent for the names `paths` to the upload tar `packed` as `<n>/<name>` (their
    size was bounded when they came, `workvm.requests`)."""
    with sealfile.open_write(packed) as sink, tarfile.open(fileobj=sink, mode="w", format=tarfile.PAX_FORMAT) as out:
        for index, (file, path) in enumerate(zip(sent, paths, strict=True)):
            info = tarfile.TarInfo(f"{index}/{path.rpartition('/')[2]}")
            info.size, info.mode, info.mtime = sealfile.plain_size(file), 0o644, int(time.time())
            with sealfile.open_read(file) as source:
                out.addfile(info, source)


def _bytes(data: bytes) -> Any:
    import io  # noqa: PLC0415

    return io.BytesIO(data)
