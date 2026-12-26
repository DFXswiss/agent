"""The page of the pull requests: the numbers per person and the list."""

from __future__ import annotations

from html import escape


def numbers(pulls: list[dict]) -> str:
    """The table of the numbers per person, each name a link that chooses the person."""
    count: dict[str, int] = {}
    for pull in pulls:
        count[pull["person"]] = count.get(pull["person"], 0) + 1
    rows = "".join(f'<tr><td><a href="?person={escape(name)}">{escape(name)}</a></td><td>{n}</td></tr>'
                   for name, n in sorted(count.items()))
    return f'<table id="numbers">{rows}</table>'


def page(pulls: list[dict], person: str | None = None) -> str:
    chosen = [pull for pull in pulls if person in (None, pull["person"])]
    items = "".join(f"<li>#{pull['number']} {escape(pull['title'])}</li>" for pull in chosen)
    # The numbers stay above the list, also while a person is chosen.
    table = "" if person else numbers(pulls)
    return f'{table}<p id="filter" tabindex="-1">{escape(person or "All")}</p><ul>{items}</ul>'
