"""Reconcile step 7, credential changes (05-runner.md sections 2.2 and 2.6, 03-api.md section 6.1): every owner listed
in `credentials_changed` of the desired state is re-read (`program_records.reread`): the legacy kinds of a user and
every cached GitHub identity record of the owner, a user or an organization (`identities.refresh`, KOR-47), its
subscription records (`subscriptions.sync_owner`, KOR-69: a changed use or a new login of a shared subscription reaches
the pool even when the live hint was missed), and an organization's subscriptions of the second agent program. The hub
lists an owner until each changed record was read again, deletions as `404`, but takes the list of the subscriptions for
the read of each; an owner of whose records one could not be read is taken again here (`cache.unread`). The subscription
records of a noticed owner are each read once, also at the version this device holds (`subscriptions.noticed`). A new
login among the records read is measured at once, in a task of its own (`quota.after_login`)."""

from __future__ import annotations

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.reconcile import wire
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep


async def step(run: Run) -> None:
    from agent_runner.quota import after_login  # noqa: PLC0415 - the quota task imports this area

    desired = run.desired or {}
    listed = wire.array(desired.get("credentials_changed", []), "credentials_changed")
    owners = [wire.uuid_text(item, "credentials_changed") for item in listed]
    for owner in owners:
        subscriptions.noticed(run.context, owner)
    for owner in [*owners, *sorted(cache.unread(run.context) - set(owners))]:
        await program_records.reread(run.context, owner, desired)
        after_login.soon(run.context, owner)


STEPS = [ReconcileStep(70, "credentials", step)]
