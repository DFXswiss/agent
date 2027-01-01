"""What a command did not do although it goes on (11-agent-access.md section 8.4): no command answers success when a
part of its effect was refused.

A command that fails as a whole raises its `PlatformError`. A command that goes on after a refusal, because the rest of
its work stands, names the refusal here, and `cli.execute` closes its answer with it:

- `refuse(step, error)`: a part of the effect did not happen. The answer gets `ok: false`, exit code 1, the error
  `partly_refused` and the entry in `refused`; every other field of the answer stays, so the caller sees what was done.
- `not_done(step, error)`: the act the caller asked for did not happen (a merge the hub blocked, a run it refused). As
  above with the error `not_done`.
- `not_read(step, error)`: something the answer would show is missing, because its read failed or found nothing. The
  answer stays `ok: true` and names it in `not_read`; a command that only reads uses this one alone. It never stands
  for a refused write, which stays in the ledger (below).

An entry is `{step, error, next, ...fields of the failure (hub_error, status, reason, org_id)}`: `error` and `next` are
the code and the next step of `agent_platform.errors`, `reason` also the hub's own reason word where it sent one. A
command that fails as a whole after it named refusals carries them in its failure (`refused`) as well.

The ledger closes the gap a forgotten handler leaves: `AgentClient.call` tells it every write the hub refused or did not
answer. One that no part of the command named, repeated with success or declared `settled` becomes an entry of `refused`
by itself, with the request as its step. A repetition is the same request, never only the same path:

- the same method, path and body, or
- after a conflict or a lost answer a `PUT` of the same path that sets at least the fields of the failed one: its path
  names the object, which the caller read again and wrote anew, or
- after `again(error)` the next write of the same method and path: the caller says that it sends exactly this write
  once more in another form. A `POST` built again needs it, since the path of a `POST` names a list: the success of the
  next item of a loop says nothing about the refused one.

The ledger belongs to one run of a command (a context variable, `running`). Outside of a run - a function called by
itself, a thread of its own, the rounds of a service (`apart`) - nothing is recorded; what such code reports is its own.
"""

from __future__ import annotations

import contextlib
import copy
import re
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from agent_platform.errors import PlatformError, unanswered

PARTLY, NOT_DONE = "partly_refused", "not_done"
REASON = re.compile(r"[a-z][a-z0-9_]{0,63}")
CONFLICT = 409
READS = ("GET", "HEAD")


def refusal_reason(error: PlatformError) -> str | None:
    """The reason of a failure as one word: the hub's own (`detail.reason`), else the failure's `reason`."""
    for found in (error.detail.get("reason"), error.fields.get("reason")):
        if isinstance(found, str) and REASON.fullmatch(found):
            return found
    return None


def entry(step: str, error: PlatformError, **where: object) -> dict[str, Any]:
    """One entry of `refused` or `not_read` (module docstring); `where` names the place (`org_id`, `task_id`)."""
    shown = PlatformError(error.code, **{**where, **error.fields}).to_json()  # `next` names the organization
    shown.pop("ok")
    reason = refusal_reason(error)
    # `step` is the part of the command, also when the failure has a field of that name (the step of a login)
    return {**shown, **({} if reason is None else {"reason": reason}), "step": step}


def causes(error: BaseException) -> Iterator[BaseException]:
    """`error` and the failures it was raised from or while handling."""
    seen: set[int] = set()
    found: BaseException | None = error
    while found is not None and id(found) not in seen:
        seen.add(id(found))
        yield found
        found = found.__cause__ or found.__context__


@dataclass
class _Failed:
    """A write that failed and that nothing accounted for yet."""

    method: str
    path: str
    body: object
    error: PlatformError
    again: bool = False
    """The caller sends this write once more in another form (`again`)."""

    def repeated_by(self, method: str, path: str, body: object) -> bool:
        if (method, path) != (self.method, self.path):
            return False
        return body == self.body or self.again or self._written_anew(body)

    def _written_anew(self, body: object) -> bool:
        """The object of a `PUT` that met a conflict or lost its answer, written again with the same fields."""
        met = unanswered(self.error) or self.error.fields.get("status") == CONFLICT
        named = isinstance(self.body, dict) and isinstance(body, dict) and self.body.keys() <= body.keys()
        return self.method == "PUT" and met and named


@dataclass
class Ledger:
    """What one run of a command did not do (module docstring)."""

    refused: list[dict[str, Any]] = field(default_factory=list)
    unreadable: list[dict[str, Any]] = field(default_factory=list)
    act_missing: bool = False
    failed: list[_Failed] = field(default_factory=list)

    def write_failed(self, method: str, path: str, body: object, error: PlatformError) -> None:
        if method not in READS:
            self.failed.append(_Failed(method, path, copy.deepcopy(body), error))  # a caller may change its body

    def write_answered(self, method: str, path: str, body: object) -> None:
        if method not in READS and self.failed:
            self.failed = [item for item in self.failed if not item.repeated_by(method, path, body)]

    def sent_again(self, error: BaseException) -> None:
        known = {id(found) for found in causes(error)}
        for item in self.failed:
            item.again |= id(item.error) in known

    def account_for(self, error: BaseException) -> None:
        known = {id(found) for found in causes(error)}
        self.failed = [item for item in self.failed if id(item.error) not in known]

    def named_in(self, error: PlatformError) -> None:
        """A command that fails as a whole after parts of it were refused names them too (`refused` of its failure)."""
        if self.refused:
            error.fields.setdefault("refused", self.refused)

    def close(self, result: Mapping[str, Any]) -> dict[str, Any]:
        """The answer of the command: `result` with what the ledger holds."""
        shown = dict(result)
        if self.unreadable:
            shown["not_read"] = self.unreadable
        refused = self.refused + [entry(f"{item.method} {item.path}", item.error) for item in self.failed]
        if not refused:
            return {"ok": True, **shown}
        closed = PlatformError(NOT_DONE if self.act_missing else PARTLY).to_json()
        own = shown.get("next")
        if isinstance(own, str) and own:
            closed["next"] = f"{own} {closed['next']}"
        return {**shown, **closed, "refused": refused}


_current: ContextVar[Ledger | None] = ContextVar("agent_platform_refusals", default=None)


def current() -> Ledger | None:
    return _current.get()


@contextlib.contextmanager
def running() -> Iterator[Ledger]:
    """One run of a command: its own ledger, also when a command runs another one."""
    ledger = Ledger()
    token = _current.set(ledger)
    try:
        yield ledger
    except PlatformError as error:
        ledger.named_in(error)
        raise
    finally:
        _current.reset(token)


@contextlib.contextmanager
def apart() -> Iterator[None]:
    """The rounds of a service, which report their own failures as they happen (`claude watch`, a community agent): no
    ledger, so a refusal of one round neither gathers nor ends as the answer of the whole run."""
    token = _current.set(None)
    try:
        yield
    finally:
        _current.reset(token)


def refuse(step: str, error: PlatformError, **where: object) -> dict[str, Any]:
    """A part of the command's effect did not happen; returns the entry."""
    found = entry(step, error, **where)
    ledger = _current.get()
    if ledger is not None:
        ledger.account_for(error)
        if found not in ledger.refused:  # a step tried twice in one run (the upkeep before and after) is named once
            ledger.refused.append(found)
    return found


def not_done(step: str, error: PlatformError, **where: object) -> dict[str, Any]:
    """The act the caller asked for did not happen; returns the entry."""
    ledger = _current.get()
    if ledger is not None:
        ledger.act_missing = True
    return refuse(step, error, **where)


def not_read(step: str, error: PlatformError, **where: object) -> dict[str, Any]:
    """Something the answer shows could not be read; returns the entry. It accounts for no write: one that failed stays
    in the ledger and ends in `refused`."""
    found = entry(step, error, **where)
    ledger = _current.get()
    if ledger is not None:
        ledger.unreadable.append(found)
    return found


def settled(error: PlatformError) -> None:
    """The failed write `error` takes nothing from the command's effect: the caller reached the same effect another way,
    or there was nothing to do. Every use says which in a comment."""
    ledger = _current.get()
    if ledger is not None:
        ledger.account_for(error)


def again(error: PlatformError) -> None:
    """The caller builds the failed write `error` anew and sends it once more: when that succeeds, it took effect, and
    when nothing follows, it stays refused (module docstring)."""
    ledger = _current.get()
    if ledger is not None:
        ledger.sent_again(error)


@contextlib.contextmanager
def recorded(method: str, path: str, body: object) -> Iterator[None]:
    """Around one request: tells the ledger how a write ended (`AgentClient.call`)."""
    ledger = _current.get()
    try:
        yield
    except PlatformError as error:
        if ledger is not None:
            ledger.write_failed(method, path, body, error)
        raise
    if ledger is not None:
        ledger.write_answered(method, path, body)
