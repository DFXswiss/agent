"""The two marks on an open pull request that hold the hub's Ready and its merge (ADR-695, addendum of 2026-12-25).

- `waits_for`: the pull request carries a label `waits-for:<login>` (`LABEL`, the person-wait of
  `agent_hub.openpulls.store`); a label without a login holds nothing.
- `earlier_open`: the line `Merge order` of the section `Depends on` of its text names an earlier pull request that is
  open (`after_pulls`). The forms are `#N first` and `after #N`, each also with several numbers (`after #1, #2 and #3`)
  and with the repository or the address of the pull request in front of the number (`after agent#N`) or the word itself
  (`after PR #N`); `not after`, `never after`, `does not come after`, `not necessarily after`, `before or after`,
  `before/after` and `not #N first` name no order. The answer may go on in the lines below its item. The own number and
  a pull request of another repository hold nothing, an answer that starts with `none` names no order, and a comment is
  never read, nor is inline code inside an answer (`rules.text.visible`); an answer that is inline code as a whole is
  read without its backticks (`rules.text`).

**Until when.** Both are read from the hub's own rows in the statement that decides (`FACTS`,
`OUTSIDE`), never from a stored verdict, so a hold ends by itself: with the label, and once the named pull
request is no longer open. A named pull request that was closed without a merge holds nothing either, since it may never
be merged; reopened, it holds again. A number the hub keeps no pull request of holds nothing. Two open pull requests
that name each other hold both until one text changes.

**From where.** The labels are those of the reader's row of the pull request. The numbers are the kept fact
`AFTER_PULLS`, which the build of the facts takes from the text it reads (`agent_hub.automerge.hubfacts.build`); a
build without it, from before this fact, names none and is replaced within `hubfacts.MAX_AGE_S`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, LiteralString

from agent_hub.automerge import admins, mergerules
from agent_hub.automerge.rules import text

LABEL = "waits-for:"
"""The start of the label (`agent_hub.openpulls.store.LABEL_PREFIX`); the login follows."""
MERGE_ORDER = "Merge order"
"""The line of the section `Depends on` that names earlier pull requests (.github/PULL_REQUEST_TEMPLATE.md)."""
AFTER_PULLS = "after_pulls"
"""The kept fact with the numbers of the earlier pull requests the text names (`after_pulls`)."""
WAITS_FOR, EARLIER_OPEN = "waits_for", "earlier_open"
NAMES = (WAITS_FOR, EARLIER_OPEN)
"""The two facts, conditions and reasons (`agent_hub.automerge.conditions`)."""
NUMBERS_MAX = 20
"""The most numbers one line holds (`after_pulls`): each is one probe of the deciding statement."""
ANSWER_MAX = 2000
"""The most characters of the line that are read."""
_URL = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)/pull/(\d{1,9})(?:[/?#][^\s,;)]*)?", re.IGNORECASE)
_LINK = re.compile(r"\[([^\]\[]*)\]\(([^()\s]*)\)")
_WORD = r"(?:(?:PR|pull request)s?\s+)?"
_REF = _WORD + r"(?:[\w.-]+/)?(?:[\w.-]+)?#\d{1,9}\b"
_LIST = rf"{_REF}(?:\s*(?>,\s*and\b|,|\band\b|&|\+)\s*{_REF})*+"
"""Pull requests in a row. The separator (`?>`) and the row (`*+`) are read in one way only: `, and#1` could else be a
separator and a number or a repository named `and`, and a line of many such parts would take the hub's process twice as
long with each."""
_ORDER = re.compile(
    r"(?:(?P<after>(?<!\bnot )(?<!\bnever )(?<!\bnot come )(?<!\bnot necessarily )(?<!\bbefore or )(?<!/)\bafter\s+)"
    rf"|(?P<no>\b(?:not|never)\s+))?(?<![\w./#-])(?P<row>{_LIST})(?P<first>\s+first\b)?",
    re.IGNORECASE,
)
"""A row of pull requests with what stands around it, so each row of a line is read once: it names an order behind
`after`, or before `first` without a `not` or `never` in front (`after_pulls`)."""
_NAMED = re.compile(r"((?:[\w.-]+/)?[\w.-]+)?#(\d{1,9})")
_NUMBER = re.compile(_REF, re.IGNORECASE)
_NONE = re.compile(r"^\W*none\b", re.IGNORECASE)


def _here(named: str, repo: str) -> bool:
    """`named` is `repo` (`owner/name`), its name alone or nothing."""
    full = repo.lower()
    return not named or named.lower() in (full, full.rpartition("/")[2])


def _linked(link: re.Match[str]) -> str:
    """A link as the pull request its address names when its words are a number, also with `PR` in front, else its
    words: `[#12](…/api/pull/12)` is the pull request of the other repository."""
    words, address = link.groups()
    return address if _NUMBER.fullmatch(words) and _URL.fullmatch(address) else words


def after_pulls(body: object, repo: str, number: int) -> list[int]:
    """The numbers of the earlier pull requests of `repo` the text of the pull request `number` names (module
    docstring), sorted, at most `NUMBERS_MAX`; none without the line."""
    answer = text.answer_of(body, text.DEPENDS_ON, MERGE_ORDER, wrapped=True) if isinstance(body, str) else None
    if answer is None or _NONE.match(answer):
        return []
    line = _URL.sub(r"\1#\2", _LINK.sub(_linked, answer[:ANSWER_MAX]))
    found = [m["row"] for m in _ORDER.finditer(line) if m["after"] or (m["first"] and not m["no"])]
    numbers = {int(ref) for names in found for named, ref in _NAMED.findall(names) if _here(named, repo)}
    return sorted(numbers - {number, 0})[:NUMBERS_MAX]


def waits_for(labels: Iterable[object]) -> bool:
    """A label names a person the pull request waits for (module docstring); `_WAITS` in SQL."""
    return any(
        isinstance(label, str) and label.lower().startswith(LABEL) and bool(label[len(LABEL) :].strip())
        for label in labels
    )


_WAITS: LiteralString = (
    "EXISTS (SELECT 1 FROM unnest(p.labels) l WHERE lower(left(l, 10)) = 'waits-for:' AND btrim(substr(l, 11)) <> '')"
)
_EARLIER: LiteralString = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof(f.facts -> 'after_pulls') = 'array'"
    " THEN f.facts -> 'after_pulls' ELSE '[]'::jsonb END) n JOIN hub.core_pull e ON e.repo_id = p.repo_id"
    " AND e.number = n::integer WHERE e.state = 'open')"
)
FACTS: LiteralString = (
    "f.facts || jsonb_build_object('waits_for', "
    + _WAITS
    + ", 'earlier_open', "
    + _EARLIER
    + ", 'from_admin', "
    + admins.CORE
    + ", 'review2_after', "
    + mergerules.FACT
    + ") AS facts"
)
"""The kept facts of a pull request (`p` its row of `hub.core_pull`, `f` its kept facts) with the two holds, whether it
comes from an admin (`agent_hub.automerge.admins`) and the setting of the merge (`mergerules.KEY`, no hold) as they are
now, for every statement that decides Ready or a merge; null without kept facts. The labels are a column of the row the
statement reads anyway, each number one probe of the unique key `(repo_id, number)`, at most `NUMBERS_MAX`, and the
setting two probes of primary keys."""
OUTSIDE: LiteralString = (
    "(CASE WHEN jsonb_typeof(p.facts -> 'after_pulls') = 'array' THEN EXISTS (SELECT 1 FROM"
    " jsonb_array_elements_text(p.facts -> 'after_pulls') n JOIN hub.pull_record_pull e ON e.org_id = p.org_id"
    " AND e.repo = p.repo AND e.number = n::integer WHERE e.state = 'open') ELSE false END)"
)
"""`earlier_open` of a pull request outside the core repositories (`p` its row of `hub.pull_record_pull`), each number
one probe of `pull_record_pull_key`: there the hub knows only the pull requests with a row of their own."""


def held(facts: Mapping[str, Any]) -> tuple[bool, bool]:
    """The two holds of kept facts read with `FACTS`, for what remembers a decision (`store._mark`)."""
    return facts.get(WAITS_FOR) is True, facts.get(EARLIER_OPEN) is True
