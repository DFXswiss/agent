"""The address of the page, checked."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass


class BadQuery(Exception):
    """A value of the address is refused; the argument names its field."""


@dataclass(frozen=True)
class Query:
    person: str | None = None


def parse(values: Mapping[str, str], members: Collection[str]) -> Query:
    person = values.get("person") or None
    if person is not None and person not in members:
        raise BadQuery("person")
    return Query(person=person)


def address(query: Query) -> str:
    """The address of the page with this filter; every link of the page is built here."""
    return "/pulls" + (f"?person={query.person}" if query.person else "")
