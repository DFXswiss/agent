"""Extension points of the operation pipeline (ADR-027 section 4 style; ADR-041).

Executors are registered at the runner's existing point `<area>/executors.py:EXECUTORS` (mapping operation type ->
`Executor`, `registry.executors`). Two more points are discovered the same way (`registry.discover`, areas in sorted
order), so the executor packages add files and never edit this area:

- `<area>/op_prechecks.py:PRECHECKS`: mapping operation type -> `Precheck`. A pre-check runs after the formal checks
  of this area and before the dedupe tag, for checks that need GitHub or the workspace (RUN-09: `repo_not_accessible`;
  RUN-10: the commit snapshot, parent and tree SHA, secret scan, sizes). It raises `CheckFailed` or returns a
  `PrecheckResult`: `dedupe` adds the dedupe fields only known at check time (`github.checkout` `ref` = resolved SHA,
  `github.commit` `parent_sha` and `tree_sha`), `data` is kept with the operation (`Operation.checked["data"]`) for its
  executor. At most one pre-check per type.
- `<area>/op_finished.py:NOTIFY`: `notify(context, operation) -> Awaitable[None]`, called when an operation became
  final after its MCP call had already returned `pending` (RUN-14: ping `operation.finished` to the session). At most
  one provider; without one the event is only logged.

A type is **enabled** on this device when an executor is registered for it and, for the types in `NEEDS_PRECHECK`, a
pre-check as well; a request for any other type is rejected locally with `unknown_type`.

An executor is `execute(ctx: OperationContext) -> Awaitable[dict]` returning the result object of the type
(`contracts/ops/<type>.result.json`); a failure is `OperationFailed(code, retryable=..., retry_after=...)`. Retryable
failures are retried by the pipeline inside the same operation (2 s, 8 s, 30 s, honouring `retry_after`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner import registry
from agent_runner.errors import RunnerError
from agent_runner.operations.failures import (
    OPERATION_ERROR_CODES,
    CheckFailed,
    OperationFailed,
    known_code,
    message_text,
)
from agent_runner.operations.records import Operation
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sessions.records import LocalSession

__all__ = ["OPERATION_ERROR_CODES", "CheckFailed", "OperationFailed", "known_code", "message_text"]
"""The pipeline's failures (`operations.failures`), named here as before for the pipeline and its extension points."""

NEEDS_PRECHECK: Mapping[str, tuple[str, ...]] = {
    "github.checkout": ("ref",),
    "github.commit": ("parent_sha", "tree_sha"),
}
"""Types whose dedupe fields include values a pre-check determines, with those fields."""


@dataclass(frozen=True)
class PrecheckRequest:
    context: Any
    operation: Operation
    session: LocalSession
    settings: WorkgroupSettings
    params: Mapping[str, Any]
    """The effective parameters (refs normalised, defaults from the settings applied)."""


@dataclass(frozen=True)
class PrecheckResult:
    dedupe: Mapping[str, object] = field(default_factory=dict)
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OperationContext:
    """What an executor receives: the daemon context, the operation (with the hub's `child_session_id` for
    `subagent.request`), its session, the effective parameters and the pre-check data, the attempt number (1-4) and
    the session environment (store, outbox, guest clients)."""

    context: Any
    operation: Operation
    session: LocalSession
    params: Mapping[str, Any]
    data: Mapping[str, Any]
    attempt: int
    env: Any
    resumed: bool = False
    """The operation was found `executing` when this daemon started (`drain.RESUMABLE`): an executor of the daemon
    before may have begun it, and this one takes it up."""
    last: bool = False
    """No attempt follows this one, whatever it raises."""


Executor = Callable[[OperationContext], Awaitable[dict[str, Any]]]
Precheck = Callable[[PrecheckRequest], Awaitable[PrecheckResult]]
Notify = Callable[[Any, Operation], Awaitable[None]]


def prechecks(package: str = registry.ROOT_PACKAGE) -> dict[str, Precheck]:
    found: dict[str, Precheck] = {}
    for area, value in registry.discover("op_prechecks", "PRECHECKS", package):
        if not isinstance(value, Mapping):
            raise RunnerError("registry_invalid", f"{area}.op_prechecks")
        for key, check in value.items():
            if not isinstance(key, str) or not callable(check):
                raise RunnerError("registry_invalid", f"{area}.op_prechecks")
            if key in found:
                raise RunnerError("registry_duplicate", key)
            found[key] = check
    return found


def finished_notifier(package: str = registry.ROOT_PACKAGE) -> Notify | None:
    """The registered `operation.finished` notifier, None when no package provides one."""
    found: list[Notify] = []
    for area, value in registry.discover("op_finished", "NOTIFY", package):
        if not callable(value):
            raise RunnerError("registry_invalid", f"{area}.op_finished")
        found.append(value)
    if len(found) > 1:
        raise RunnerError("registry_duplicate", "NOTIFY")
    return found[0] if found else None
