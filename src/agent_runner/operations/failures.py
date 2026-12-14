"""The failures of the operation pipeline (ADR-041): the closed list of error codes and the two exceptions a check or
an executor raises. `agent_runner.operations.extensions` names them for the pipeline and its extension points.

The standard library only, so a module that only checks a form - `vaultuse.telegramform`, which the agent tool's vault
commands import (the tool in the image takes only the distributions its imports need, key-model.md KM-37) - raises
`CheckFailed` without the runner's store and records.
"""

from __future__ import annotations

from typing import Any

OPERATION_ERROR_CODES = frozenset(
    {
        "unknown_type",
        "params_invalid",
        "repo_not_allowed",
        "repo_not_accessible",
        "branch_protected",
        "branch_exists",
        "non_fast_forward",
        "path_invalid",
        "secret_detected",
        "size_exceeded",
        "github_not_connected",
        "not_found",
        "limit_exceeded",
        "budget_exceeded",
        "credit_exhausted",
        "rights_denied",
        "hub_unreachable",
        "upstream_error",
        "timeout",
        "model_not_allowed",
        "combination_unavailable",
        "tree_mismatch",
        "no_changes",
        "workvm_unavailable",
        "identity_forbidden",
        "identity_unavailable",
        "conflict_markers",
        "conflicts_unresolved",
        "merge_outdated",
        "merge_pending",
        "merge_unsupported",
        "workspace_dirty",
        "device_failed",
        "repo_read_only",
        "mode_not_instructed",
        "mode_needs",
        "device_short",
        "host_offline",
        "label_forbidden",
        "vm_size_invalid",
        "merge_release_base",
    }
)
"""`contracts/enums/operation-error-codes.json` (a test compares them)."""


def known_code(code: object, fallback: str = "upstream_error") -> str:
    """`code` when it is in the closed list, else `fallback` (nothing outside the list reaches the hub or a guest)."""
    return code if isinstance(code, str) and code in OPERATION_ERROR_CODES else fallback


def message_text(message: object) -> str | None:
    """A message the contract allows (printable ASCII, 1-1024 characters), else None."""
    if isinstance(message, str) and 1 <= len(message) <= 1024 and message.isascii() and message.isprintable():
        return message
    return None


class CheckFailed(Exception):
    """A formal check or pre-check refused the operation: `code` of `operation-error-codes.json`, JSON `pointers`
    (`params_invalid`), an optional English sentence and, of a GitHub access refusal, the one next step for the owner
    of the task's GitHub identity (`next_step`, `contracts/events/objects.json` `github_next_step`; KOR-65, ADR-628) -
    kept out of the error object, the pipeline puts it into the `waiting` event of the held operation."""

    def __init__(
        self,
        code: str,
        *,
        pointers: list[str] | None = None,
        message: str | None = None,
        next_step: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.pointers = pointers
        self.message = message
        self.next_step = next_step

    def error(self) -> dict[str, Any]:
        """The operation error object (`ops/objects.json#/$defs/error`)."""
        found: dict[str, Any] = {"code": known_code(self.code)}
        message = message_text(self.message)
        if message:
            found["message"] = message
        if self.pointers:
            found["pointers"] = self.pointers[:32]
        return found


class OperationFailed(Exception):
    """An executor's failure; `retryable` failures are retried within the operation (`retry_after` in seconds).
    `cause`: a closed code of the device's own fault behind `code` where `code` is a contract code that names several
    faults (`workvm_unavailable` of a task volume that did not open: `volume_failed`); never sent as the operation's
    error, only named where a CI check reports how it ended (`ci.area.Area._run`)."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
        message: str | None = None,
        cause: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after
        self.message = message
        self.cause = cause
