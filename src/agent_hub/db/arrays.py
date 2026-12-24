"""Array parameters of many IDs in one string (ADR-1191).

psycopg dumps a list parameter element by element, a list of UUIDs as slowly as a list of their texts: a list of 664
IDs took 0.33 ms, and `GET /v1/device/state` passes about fifteen such lists for the sessions of a device, about 5 ms
of a request on one core. `uuid_array` writes the PostgreSQL array literal once (0.002 ms for 664 IDs, 0.04 ms with
the check of its characters); the statement keeps its cast `%s::uuid[]`, and PostgreSQL parses the literal as it
parsed the dumped list.

An element is never quoted, so every element must be a UUID or a text of exactly 36 characters of hexadecimal digits
and hyphens (`ValueError` otherwise). PostgreSQL reads unquoted `NULL`, commas, braces and blanks inside an array
literal - a text of 36 characters such as `NULL,NULL,...` would otherwise become several NULL elements or a second
dimension -, so the check of the characters, not the length alone, keeps every text one element: a UUID, or a text the
cast refuses (`invalid input syntax for type uuid`) when it is none."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

UUID_TEXT = 36
"""The length of the canonical text of a UUID (`8-4-4-4-12` hexadecimal digits)."""
_UUID_CHARACTERS = b"0123456789abcdefABCDEF-"
"""The characters a text of `uuid_array` may hold: none of them has a meaning in an array literal."""


def uuid_array(values: Iterable[UUID | str]) -> str:
    """The array literal `{id,id,...}` of `values` for a parameter cast `%s::uuid[]` (module docstring)."""
    texts = [value if isinstance(value, str) else str(value) for value in values]
    if any(len(text) != UUID_TEXT for text in texts):
        raise ValueError("uuid_array takes UUIDs or their canonical text")
    joined = "".join(texts)
    try:
        # every character that is no hexadecimal digit or hyphen stays after the translation
        foreign = joined.encode("ascii").translate(None, _UUID_CHARACTERS)
    except UnicodeEncodeError:
        foreign = b"?"
    if foreign:
        raise ValueError("uuid_array takes UUIDs or their canonical text")
    return "{" + ",".join(texts) + "}"


ENTITY_TEXT_MAX = 64
"""The longest entity ID `entity_array` takes (a VM `vm-<8 hex>`, a work VM `wvm-<8 hex>`, a device or session UUID)."""
_ENTITY_CHARACTERS = b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-"
"""The characters an element of `entity_array` may hold: none of them has a meaning in an array literal."""


def entity_array(values: Iterable[str]) -> str:
    """The array literal `{id,id,...}` of the monitoring entity IDs `values` for a parameter cast `%s::text[]`
    (`agent_hub.monitoring.read.latest_samples`: thousands of work VMs per overview, ADR-1191), as `uuid_array` writes
    one: no element is quoted, so each must be 1 to `ENTITY_TEXT_MAX` letters, digits and hyphens - never `NULL`, a
    comma, a brace, a quote or a blank (`ValueError` otherwise, and for an element that spells `NULL` in any case,
    which PostgreSQL would read as a null element)."""
    texts = list(values)
    if any(not 0 < len(text) <= ENTITY_TEXT_MAX or text.upper() == "NULL" for text in texts):
        raise ValueError("entity_array takes entity IDs")
    try:
        foreign = "".join(texts).encode("ascii").translate(None, _ENTITY_CHARACTERS)
    except UnicodeEncodeError:
        foreign = b"?"
    if foreign:
        raise ValueError("entity_array takes entity IDs")
    return "{" + ",".join(texts) + "}"
