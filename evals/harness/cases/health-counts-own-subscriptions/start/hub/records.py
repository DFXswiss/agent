"""A subscription record as the hub keeps it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Record:
    """`owner` is `("org", id)`, `("member", id)` or `("operator", "")` for a token file."""

    ident: str
    owner: tuple[str, str]
    verified: bool = True
    """Whether the signature of the record verified; the hub acts on no other one."""
    need: str | None = None
    """What the device reported last: `login`, `captcha` or `second_factor`."""
    provider_block: str | None = None
    """What the provider answered last, for a device that reported nothing."""
    since: datetime | None = None
    released_to: tuple[str, ...] = ()
    readable: bool = True
