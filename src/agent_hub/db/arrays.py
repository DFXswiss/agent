"""Array parameters of many IDs in one string (ADR-1191).

psycopg dumps a list parameter element by element, a list of UUIDs as slowly as a list of their texts: a list of 664
IDs took 0.33 ms, and `GET /v1/device/state` passes about fifteen such lists for the sessions of a device, about 5 ms
of a request on one core. `uuid_array` writes the PostgreSQL array literal once (0.002 ms for 664 IDs); the statement
keeps its cast `%s::uuid[]`, and PostgreSQL parses the literal as it parsed the dumped list.

An element is never quoted, so every element must be a UUID or its canonical text of 36 characters (`ValueError`
otherwise): a text with a comma or a brace in it then always holds an element that fails the cast, and can never become
an extra element of the array."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

UUID_TEXT = 36
"""The length of the canonical text of a UUID (`8-4-4-4-12` hexadecimal digits)."""


def uuid_array(values: Iterable[UUID | str]) -> str:
    """The array literal `{id,id,...}` of `values` for a parameter cast `%s::uuid[]` (module docstring)."""
    texts = [value if isinstance(value, str) else str(value) for value in values]
    if any(len(text) != UUID_TEXT for text in texts):
        raise ValueError("uuid_array takes UUIDs or their canonical text")
    return "{" + ",".join(texts) + "}"
