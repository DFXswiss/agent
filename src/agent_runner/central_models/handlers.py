"""The device requests `model.check` and `model.login` at the central executor (ADR-1027; ADR-538 section 2: "The hub
offers these device requests only to a central executor").

`HANDLERS` is registered by the request service of a central executor (ADR-538 step P2) - it is no
`<area>/requests.py:HANDLERS`, so the request service of a runner device never discovers it. Each handler refuses
with `forbidden` before it reads anything when this process is no central executor (`records.central`).

- `model.check {kind}` - `checks.check`; answers `done {valid}` or a failure (`credential_missing`, `upstream_error`,
  `upstream_unreachable`).
- `model.login {kind}` (`openai_subscription`, `google_subscription`) - the subscription login of the family's agent
  program in a login VM of the central executor's host (ADR-538 section 2, the row of the logins): the program's
  device-code or headless login names an address and, where it has one, a code - answered as `authorize {url,
  user_code?}` -, the person confirms there, and the program's result (the token the program holds, with its expiry)
  is sealed to the central executors and stored (`records.store`); the answer is `done`. The token never reaches the
  person's browser, a runner device or a session's VM.

The login itself is the central executor's login VM of step P2 (`context.model_logins`, `ModelLogins`): without it
the request fails with `login_cli_failed`. The valid central certificates come from the desired state the central
executor keeps (`context.central_certificates`, the section `central.certificates` of ADR-538 step P1).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from agent_runner.central_models import checks, records
from agent_runner.sync.http import HubRefusal, HubTransportError


class ModelLogin(Protocol):
    """One running login of an agent program in a login VM (provided by the central executor of step P2)."""

    async def authorize(self) -> tuple[str, str | None]:
        """The address the person opens and the code to confirm there (None when the program shows none)."""

    async def finish(self, seconds: float) -> dict[str, Any]:
        """The program's result once the person confirmed: `{token, expires_at?}`; raises on failure or timeout."""

    async def close(self) -> None:
        """End the login and remove its VM."""


class ModelLogins(Protocol):
    """The login VMs of the central executor (step P2)."""

    def start(self, kind: str) -> Awaitable[ModelLogin]: ...


class Flow(Protocol):
    """The parts of a request flow the handlers use (`agent_runner.requests.service.Flow`)."""

    @property
    def context(self) -> Any: ...

    @property
    def id(self) -> str: ...

    @property
    def user(self) -> str: ...

    @property
    def body(self) -> dict[str, Any]: ...

    def remaining(self) -> float: ...

    async def respond(self, body: Mapping[str, object], *, final: bool = False) -> None: ...


def _kind(flow: Flow, allowed: frozenset[str]) -> str | None:
    kind = flow.body.get("kind")
    return kind if set(flow.body) == {"kind"} and isinstance(kind, str) and kind in allowed else None


async def _fail(flow: Flow, code: str) -> None:
    await flow.respond({"step": "failed", "code": code}, final=True)


async def model_check(flow: Flow) -> None:
    """`model.check` (module docstring)."""
    if not records.central(flow.context):
        await _fail(flow, "forbidden")
        return
    kind = _kind(flow, records.API_KEY_KINDS | records.SUBSCRIPTION_KINDS)
    if kind is None:
        await _fail(flow, "upstream_error")
        return
    try:
        valid = await checks.check(flow.context, flow.user, kind)
    except checks.Failed as failed:
        await _fail(flow, failed.code)
        return
    await flow.respond({"step": "done", "valid": valid}, final=True)


async def model_login(flow: Flow) -> None:
    """`model.login` (module docstring)."""
    context = flow.context
    if not records.central(context):
        await _fail(flow, "forbidden")
        return
    kind = _kind(flow, records.SUBSCRIPTION_KINDS)
    logins: ModelLogins | None = getattr(context, "model_logins", None)
    if kind is None:
        await _fail(flow, "upstream_error")
        return
    if logins is None:
        await _fail(flow, "login_cli_failed")
        return
    login = await logins.start(kind)
    try:
        url, code = await login.authorize()
        step: dict[str, object] = {"step": "authorize", "url": url}
        if code is not None:
            step["user_code"] = code
        await flow.respond(step)
        failure = await _complete(flow, login, kind)
    finally:
        await login.close()
    await (flow.respond({"step": "done"}, final=True) if failure is None else _fail(flow, failure))


async def _complete(flow: Flow, login: ModelLogin, kind: str) -> str | None:
    """Wait for the person's confirmation and store the program's result; the failure code, None when stored."""
    try:
        result = await login.finish(flow.remaining())
    except TimeoutError:
        return "timeout"
    except Exception:  # the program's own failure: the login did not complete
        return "login_cli_failed"
    if records.secret(kind, result) is None:
        return "token_invalid"
    try:
        await records.store(
            flow.context,
            owner=flow.user,
            kind=kind,
            body=result,
            request_id=flow.id,
            certificates=getattr(flow.context, "central_certificates", None),
        )
    except (records.Unavailable, HubRefusal, HubTransportError):
        return "upstream_error"
    return None


HANDLERS: Mapping[str, Callable[[Any], Awaitable[None]]] = {"model.check": model_check, "model.login": model_login}
"""The handlers a central executor's request service registers (module docstring)."""
