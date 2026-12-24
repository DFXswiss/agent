"""Error classes of the guest control client (docs/platform/spec/03-api.md section 7, 05-runner.md section 3.3).

Every failure of a control call is a `GuestError` with a closed code and the operation as name (the `RunnerError`
contract: never a value, never a response body):

| Class | Code | Meaning |
|---|---|---|
| `GuestUnreachable` | `guest_unreachable` | socket missing or refusing, connection broken, or the call timed out |
| `GuestUnauthorized` | `guest_unauthorized` | HTTP 401: the control token does not match the guest's |
| `GuestRefused` | `guest_refused` | any other HTTP error; `error` is the guest's code (`already_assigned`, ...) |
| `GuestProtocolError` | `guest_protocol` | a response that is not the documented JSON shape |

Callers decide what a failure means: three `GuestUnreachable` health probes in a row make a VM unhealthy
(05-runner.md section 3.3); `GuestRefused` with `already_assigned` means the VM belongs to another workgroup.

`GuestRefused.pointers`: the JSON pointers of the guest's `detail.pointers` (a `400 request_invalid` names the fields
of the request that failed its schema, `agent_guest.routing`). They name fields of the runner's own request, never a
value; only pointers of `POINTER_RE` are kept, at most `POINTERS_MAX`, so they may be logged and shown.

`GuestRefused.cause`: the guest's `detail.cause`, a code that names why it failed (a context export that answers
`unavailable` names the error behind it, for example `enospc` or `file_changed`); None from an older guest or
when it is not a code of the form of an error code, so it may be logged as it is.
"""

from __future__ import annotations

import re

from agent_runner.errors import RunnerError

_ERROR_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
POINTER_RE = re.compile(r"^(/[A-Za-z0-9_.~-]{1,64}){0,8}$")
POINTERS_MAX = 8


def checked_pointers(value: object) -> tuple[str, ...]:
    """The usable pointers of a refusal's `detail.pointers` (module docstring); anything else is left out."""
    if not isinstance(value, list):
        return ()
    found: list[str] = []
    for item in value:
        if isinstance(item, str) and POINTER_RE.fullmatch(item) and item not in found:
            found.append(item)
    return tuple(found[:POINTERS_MAX])


class GuestError(RunnerError):
    """A failed control call; `operation` names the call, `status` is the HTTP status when there was one."""

    def __init__(self, code: str, operation: str, *, status: int | None = None) -> None:
        super().__init__(code, operation)
        self.operation = operation
        self.status = status


class GuestUnreachable(GuestError):
    def __init__(self, operation: str) -> None:
        super().__init__("guest_unreachable", operation)


class GuestUnauthorized(GuestError):
    def __init__(self, operation: str) -> None:
        super().__init__("guest_unauthorized", operation, status=401)


class GuestRefused(GuestError):
    """An HTTP error answer; `error` is the guest's error code, `unknown` when the body had none."""

    def __init__(
        self, operation: str, status: int, error: object, pointers: object = None, cause: object = None
    ) -> None:
        super().__init__("guest_refused", operation, status=status)
        self.error = error if isinstance(error, str) and _ERROR_RE.fullmatch(error) else "unknown"
        self.pointers = checked_pointers(pointers)
        self.cause = cause if isinstance(cause, str) and _ERROR_RE.fullmatch(cause) else None


NOT_TAKEN = frozenset({(404, "not_found"), (400, "request_invalid")})
"""The answers of `PUT /v1/sessions/{id}/credential` the guest gives before it hands the credential over
(`agent_guest.control_routes.credential.provision`: an unknown or inactive session, a body its rules refuse): the
contract's only refusals that prove the credential was not taken."""


def credential_not_taken(error: BaseException) -> bool:
    """A failed `PUT .../credential` that provably left the guest without the credential (`NOT_TAKEN`). Every other
    failure - a server error after the hand-off, an answer without a known code, a lost answer - may have been taken."""
    return isinstance(error, GuestRefused) and (error.status, error.error) in NOT_TAKEN


class GuestProtocolError(GuestError):
    def __init__(self, operation: str) -> None:
        super().__init__("guest_protocol", operation)
