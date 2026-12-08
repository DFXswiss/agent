"""Inbox consumer of the skills area (ADR-433 section 1): verified `settings.skills` events.

The inbox checked E1-E5 (the author is an admin of the organization at `lh`) and decrypted the event. The hub only
requires a `ref` (`agent_hub.log.events`); the consumer checks that it names the organization or one of its workgroups
by the verified log at the event's `lh` (`_known`) and refuses any other target, and it checks the body
(`manifest.source_of`); a failure of either is audited like every failed inbound
check (`runner.inbound_rejected`, source `setting`, code `settings_invalid`). An event with a valid target is kept as
received (`skills.settings.keep`) also when its body is outside the contract: it is the newest setting of its target,
the one the web and the agent tool show as invalid, and it may have named a source, so the older setting must not stay
in force - the next start of that target fails `settings_unreadable` (`skills.settings`). For the same reason the
consumer also takes the events this device cannot open (`unopened`; the hub returns `settings.skills` of every epoch,
`agent_hub.device.pull`): a device assigned after a rotation of the organization's key keeps such a setting as
unreadable instead of starting without the skills, and the admins learn of it from the failed start; saving the
setting again seals it under the current epoch.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.operations.consumers import _author_sig, _reject
from agent_runner.orgs.book import book_for
from agent_runner.skills import settings
from agent_runner.skills.manifest import SkillError, source_of

INVALID = "settings_invalid"


def _known(context: Any, event: VerifiedEvent, target: object) -> bool:
    """`ref` names the organization or a workgroup of it in the verified log at the event's `lh`."""
    log = book_for(context).log(event.org_id)
    lh = event.header.get("lh")
    if not isinstance(target, str) or log is None or type(lh) is not int or not 0 <= lh < len(log.states):
        return False
    return target == event.org_id or target in log.states[lh].workgroups


async def keep_skills(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    target = event.header.get("ref")
    if not _known(context, event, target):
        await _reject(context, conn, event, "setting", INVALID)
        return
    assert isinstance(target, str)
    if event.opened:
        try:
            source_of(event.body)
        except SkillError:
            await _reject(context, conn, event, "setting", INVALID)
    await settings.keep(
        conn,
        org_id=event.org_id,
        target_id=target,
        event_id=event.event_id,
        scope_seq=event.scope_seq,
        author_sig=_author_sig(context, event),
        sealed=event.sealed,
    )


CONSUMERS = [Consumer("skills.settings", frozenset({"settings.skills"}), keep_skills, unopened=keep_skills)]
