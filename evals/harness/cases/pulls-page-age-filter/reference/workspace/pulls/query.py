"""The address of the page, checked."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from pulls.ages import AGES


class BadQuery(Exception):
    """A value of the address is refused; the argument names its field."""


@dataclass(frozen=True)
class Query:
    person: str | None = None
    age: str | None = None


def parse(values: Mapping[str, str], members: Collection[str]) -> Query:
    person = values.get("person") or None
    if person is not None and person not in members:
        raise BadQuery("person")
    age = values.get("age") or None
    if age is not None and age not in AGES:
        raise BadQuery("age")
    return Query(person=person, age=age)


def address(query: Query) -> str:
    """The address of the page with this filter; every link of the page is built here."""
    values = {name: value for name, value in (("person", query.person), ("age", query.age)) if value}
    return "/pulls" + (f"?{urlencode(values)}" if values else "")
