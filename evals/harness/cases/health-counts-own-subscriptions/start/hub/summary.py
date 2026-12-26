"""What waits for whom on the page "My subscriptions"."""

from __future__ import annotations

from collections.abc import Sequence

from hub.records import Record


def needs(record: Record) -> str | None:
    """The blocker of a record: the device's report, else the provider's block."""
    return record.need or record.provider_block


def cause(record: Record) -> str:
    """Who said so."""
    if not record.readable:
        return "file"
    return "device" if record.need else "provider"


def org_requests(records: Sequence[Record], org: str) -> list[Record]:
    """The records `org` owns that wait for one of its admins: verified ones with a blocker."""
    return [record for record in records if record.owner == ("org", org) and record.verified and needs(record)]


def member_requests(records: Sequence[Record], member: str) -> list[Record]:
    """The records a member owns that wait for that member alone."""
    return [record for record in records if record.owner == ("member", member) and record.verified and needs(record)]
