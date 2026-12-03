"""The hub's SQL for "the platform device joined the organization by itself" (ADR-471), the same as `self_joined` of
the verifiers (`agent_hub.log.verify`): the device signed a `device_assign_org` for itself in the org's log, and no
admin ever assigned it there (`device_assign` or `device_assign_org` by another principal: an admin's assignment ends
its own join for good; one before its own join makes that join impossible)."""

from __future__ import annotations


def self_joined(org: str, device: str) -> str:
    """A condition on the SQL expressions `org` (org ID) and `device` (device ID)."""
    return (
        f"(EXISTS (SELECT 1 FROM hub.membership_entry sj WHERE sj.org_id = {org} AND sj.subject_id = {device}"
        f" AND sj.by_id = {device} AND sj.type = 'device_assign_org')"
        f" AND NOT EXISTS (SELECT 1 FROM hub.membership_entry sa WHERE sa.org_id = {org} AND sa.subject_id = {device}"
        f" AND sa.by_id <> {device} AND sa.type IN ('device_assign', 'device_assign_org')))"
    )
