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
        "review_duplicate",
        "vm_size_invalid",
        "merge_release_base",
        "runner_outdated",
        "params_lost",
    }
)
"""`contracts/enums/operation-error-codes.json` (a test compares them)."""


def known_code(code: object, fallback: str = "upstream_error") -> str:
    """`code` when it is in the closed list, else `fallback` (nothing outside the list reaches the hub or a guest)."""
    return code if isinstance(code, str) and code in OPERATION_ERROR_CODES else fallback


LABEL_TYPES = frozenset({"github.create_issue", "github.update_issue", "github.update_pull_request", "web.request"})
"""The types whose registration names the facts of the label `ci` (`github.label_ci.HUB_TYPES`, ADR-983)."""
REVIEW_TYPES = frozenset({"github.comment", "web.request"})
"""The types whose registration names the facts of the review comments (`github.review_once.HUB_TYPES`, ADR-1145)."""
HUB_REASONS = {
    "rights_denied": "The hub refused it: the task owner may not do this here now, the session or task has ended, or"
    " the rights profile of the session does not allow this operation type.",
    "unknown_type": "The hub does not know this operation type, or its feature is off in this environment.",
    "limit_exceeded": "The hub refused it: a limit of this operation type is reached.",
    "budget_exceeded": "The hub refused it: the budget of this operation type is used up.",
    "model_not_allowed": "The hub refused it: the model this needs is not allowed for the task.",
    "combination_unavailable": "The hub refused it: the task's agent program runs no such operation.",
    "label_forbidden": "The hub refused the label ci: no defect-free Review 1 comment names the pull request's current"
    " head (ADR-983).",
    "review_duplicate": "The hub refused this review comment: it repeats one of the same kind for the same head with"
    " the same result; a Review 2 of another known model is no repetition (ADR-1145).",
    "params_lost": "The hub could not hand this operation to the central executor that checked it: that executor no"
    " longer serves the session, so it lost the parameters. Nothing was done; ask again.",
}
"""The reason of a refusal the hub decided, which answers only its code (`hub_reason`)."""


REVIEW2_REASONS = {
    "logs_read": "The hub refused the reviewer of the second agent program (combination_unavailable, logs_read): this"
    " task read production logs, so its sessions stay with the first program's provider (ADR-775 section 3), also a"
    " reviewer. Next step: the Review 2 runs in an isolated review task that never read production logs, or a person"
    " starts it; no other model stands in. Nothing was done.",
    "credential_missing": "The hub refused the reviewer of the second agent program (combination_unavailable,"
    " credential_missing): neither the task's organization holds a subscription of the program's family nor the task"
    " owner an own record of it. Next step: an admin of the organization runs `agent-platform program login --org"
    " <org_id>`, or the task owner adds an own record (`agent-platform program login`); no other model stands in."
    " Nothing was done.",
    "no_device": "The hub refused the reviewer of the second agent program (combination_unavailable, no_device): no"
    " device but this session's takes the reviewer - none announces the program's runtime and capacity.move with room"
    " for it, or the task keeps its subagents with their parent (a dedicated Mac, a workgroup with one VM per task)."
    " Next step: an operator provides such a device, or updates the runner of this session's device when it does not"
    " announce capacity.move; no other model stands in. Nothing was done.",
}
"""The sentence of each reason of a refused reviewer of the second program (`review2_refused: {reason}` of the hub's
answer, DFXswiss/intern#787), each with its next step (`review2_reason`); the keys are the contract's enum."""


def review2_reason(reason: str) -> str:
    """The sentence of the hub's reason of a refused reviewer of the second program (`REVIEW2_REASONS`)."""
    return REVIEW2_REASONS[reason]


OUTDATED_CODE = "runner_outdated"
"""The hub's refusal of a registration that needs the runner of the hub's release (`agent_hub.compat`)."""


def outdated_reason(op_type: str, needs: str | None) -> str:
    """The sentence of the hub's `runner_outdated`: the registration field the hub needs (`needs`, the answer's
    `runner_outdated.needs`), and that the device needs the runner of the hub's release."""
    missing = f"the registration field {needs}" if needs else "what the hub needs to judge it"
    return (
        f"The hub refused this {op_type}: the runner of this device is older than the hub's release and does not"
        f" send {missing} (runner_outdated); the device needs the runner of the hub's release, nothing was done."
    )


def hub_reason(op_type: str, state: str, code: str, needs: str | None = None) -> str:
    """The sentence of a refusal the hub decided and named only by its code: every refusal names its reason. A
    `params_invalid` of a type whose registration names facts is the hub's refusal of a registration without them
    (ADR-983, ADR-1145); `runner_outdated` names the field the hub needs (`needs`, `outdated_reason`)."""
    if code == OUTDATED_CODE:
        return outdated_reason(op_type, needs)
    if code == "params_invalid" and (op_type in LABEL_TYPES or op_type in REVIEW_TYPES):
        facts = "the label ci" if op_type in LABEL_TYPES else "the review comments"
        return (
            f"The hub refused this {op_type}: its registration names no facts of {facts} the hub needs to judge it"
            " (the runner of this device is older than the hub, or the hub newer than it); nothing was done."
        )
    found = HUB_REASONS.get(code)
    if found is not None:
        return found
    return f"The hub {state} this {op_type} with the code {code}; nothing was done."


def message_text(message: object) -> str | None:
    """A message the contract allows (printable ASCII, 1-1024 characters), else None."""
    if isinstance(message, str) and 1 <= len(message) <= 1024 and message.isascii() and message.isprintable():
        return message
    return None


MESSAGE_MAX = 1024
"""The longest message of an operation error (`contracts/ops/objects.json#/$defs/error`)."""


def conforming_message(message: object, code: str, *, refused: bool = True) -> str:
    """The message of an error object as the contract allows it (printable ASCII, 1-1024 characters): every refusal
    names its reason (the production incident of 2026-12-15: a refusal whose message was dropped answered a bare code).
    A text message keeps its words - every character outside printable ASCII becomes `?`, and a text longer than
    `MESSAGE_MAX` is cut with `...`; no message, or one with nothing left, names the code (`refused`: the operation was
    refused before anything was done, else it failed)."""
    if isinstance(message, str):
        text = "".join(char if " " <= char <= "~" else "?" for char in message.strip())
        if text:
            return text if len(text) <= MESSAGE_MAX else text[: MESSAGE_MAX - 3] + "..."
    if refused:
        return f"The operation was refused with the code {code}; nothing was done."
    return f"The operation failed with the code {code}."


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
        """The operation error object (`ops/objects.json#/$defs/error`), always with a message: the refusal's own
        sentence made conforming, or one that names the code (`conforming_message`)."""
        code = known_code(self.code)
        found: dict[str, Any] = {"code": code, "message": conforming_message(self.message, code)}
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


POINTER_MAX = 256
"""The longest JSON pointer of an operation error (`contracts/ops/objects.json#/$defs/error`)."""
POINTERS_MAX = 32
"""The most JSON pointers of an operation error (the same definition)."""


def contract_pointers(pointers: object) -> dict[str, list[str]]:
    """`{"pointers": [...]}` with the JSON pointers of a refusal the contract allows (a text that is empty or starts
    with `/`, at most `POINTER_MAX` characters, the first `POINTERS_MAX` of them), else nothing: a pointer outside the
    contract is left out, never the whole error object, so the reason still reaches the session."""
    if not isinstance(pointers, list):
        return {}
    found = [
        item
        for item in pointers
        if isinstance(item, str) and len(item) <= POINTER_MAX and (item == "" or item.startswith("/"))
    ]
    return {"pointers": found[:POINTERS_MAX]} if found else {}
