"""WebSocket hint `credentials {owner_id}` (03-api.md section 6.2, 05-runner.md section 2.6): re-read the owner's
records (`program_records.reread`: the legacy kinds of a user and every cached GitHub identity record of the owner,
KOR-47; every cached subscription record of the owner, KOR-69; an organization's subscriptions of the second agent
program). The last ones are read only while the session service exists and has a desired state, which names the hub's
level; before that the hub keeps the notice, and the reconcile step `credentials` reads them. The hint carries no
content and is never trusted: an owner ID that is not a canonical UUID is logged and dropped, and every record read is
verified (`cache.fetch`). A new login among them is measured at once (`quota.after_login`)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.credentials import program_records, subscriptions
from agent_runner.reconcile import wire


async def on_credentials(context: Any, hint: Mapping[str, object]) -> None:
    try:
        owner = wire.uuid_text(hint.get("owner_id"), "credentials")
    except wire.ResponseInvalid:
        context.log.write("runner.credentials hint_invalid\n")
        context.log.flush()
        return
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports this area
    from agent_runner.quota import after_login  # noqa: PLC0415 - the quota task imports this area

    service = running_service(context)
    subscriptions.noticed(context, owner)
    await program_records.reread(context, owner, None if service is None else service.env.desired)
    after_login.soon(context, owner)


HANDLERS: dict[str, Callable[..., Any]] = {"credentials": on_credentials}
