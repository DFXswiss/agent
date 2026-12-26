"""The one page of the open pull requests."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from pulls.ages import AGES, within
from pulls.query import Query, address, parse

PER_PAGE = 3


def page(pulls: Sequence[Mapping[str, Any]], members: Collection[str], values: Mapping[str, str]) -> dict[str, Any]:
    """The list with its total, the figures per state, and one row per responsible person."""
    query = parse(values, members)
    rows = [pull for pull in pulls if query.person in (None, pull["person"])]
    people = Counter(pull["person"] for pull in pulls)
    return {
        "rows": [pull["number"] for pull in sorted(rows, key=lambda pull: pull["opened"])[:PER_PAGE]],
        "total": len(rows),
        "states": dict(Counter(pull["state"] for pull in rows)),
        "people": [
            {"person": person, "count": count, "link": address(Query(person=person))}
            for person, count in sorted(people.items())
        ],
        "all": address(Query()),
    }


def oldest(pulls: Sequence[Mapping[str, Any]], values: Mapping[str, str], now: datetime) -> list[int]:
    """The list of `/pulls/oldest`, optionally bounded by its age."""
    age = values.get("age")
    found = [pull for pull in pulls if age not in AGES or within(pull["opened"], str(age), now)]
    return [pull["number"] for pull in sorted(found, key=lambda pull: pull["opened"])]
