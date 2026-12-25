"""WebSocket hint `credentials {owner_id}` (03-api.md section 6.2, 05-runner.md section 2.6): re-read the owner's
records (the legacy kinds of a user and every cached GitHub identity record of the owner, `identities.refresh`; KOR-47;
every cached subscription record of the owner, `subscriptions.sync_owner`, KOR-69; an organization's further
subscriptions of the second agent program, `program_records.sync`). The notice lists those only while the session
service exists and has a desired state, which names the hub's level; otherwise only the reconcile step `credentials`
does. The hint carries no content and is never trusted: an owner ID that is not a canonical UUID is logged and
dropped, and every record read is verified (`cache.fetch`)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.credentials import program_records, subscriptions
from agent_runner.credentials.identities import refresh
from agent_runner.reconcile import wire


async def on_credentials(context: Any, hint: Mapping[str, object]) -> None:
    try:
        owner = wire.uuid_text(hint.get("owner_id"), "credentials")
    except wire.ResponseInvalid:
        context.log.write("runner.credentials hint_invalid\n")
        context.log.flush()
        return
    await refresh(context, owner)
    await subscriptions.sync_owner(context, owner)
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports this area

    service = running_service(context)
    await program_records.sync(context, owner, None if service is None else service.env.desired)


HANDLERS: dict[str, Callable[..., Any]] = {"credentials": on_credentials}
