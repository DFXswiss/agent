"""What holds the hub's Ready and its merge of an open pull request (ADR-695, addenda of 2026-12-25 and 2026-12-29).

- `waits_for`: the pull request waits for a person, a row of the hub (`agent_hub.personwaits`); no label is read.
- `earlier_open`: the line `Merge order` of the section `Depends on` of its text names an earlier pull request that is
  open (`after_pulls`). The forms are `#N first` and `after #N`, each also with several numbers (`after #1, #2 and #3`)
  and with the repository or the address of the pull request in front of the number (`after agent#N`) or the word itself
  (`after PR #N`); `not after`, `never after`, `does not come after`, `not necessarily after`, `before or after`,
  `before/after` and `not #N first` name no order. The answer may go on in the lines below its item. The own number
  holds nothing, nor does a pull request of another repository in a core repository (below); an answer that starts with
  `none`
  names no order, and a comment is never read, nor is inline code inside an answer (`rules.text.visible`); an answer
  that is inline code as a whole is read without its backticks (`rules.text`).
- `no_change_yet`: the head adds nothing to its base, so there is nothing to review and nothing to merge, whatever the
  reviews and the checks of the head say. It holds while the reader counted no changed file of exactly the head
  (`agent_hub.pulls.unchanged`), or the build of the facts found none (`agent_hub.automerge.hubfacts.build`); a new head
  or a count of a change ends it.

**Until when.** The first two are read from the hub's own rows in the statement that decides (`FACTS`,
`OUTSIDE`), never from a stored verdict, so a hold ends by itself: once a person ended the wait, and once the
named pull request is no longer open. A named pull request that was closed without a merge holds nothing either, since
it may never be merged; reopened, it holds again. A number the hub keeps no pull request of holds nothing in a core
repository. Outside them the hub's read asks GitHub for it, and for one of another repository (`AFTER_UNMERGED`,
addendum of 2027-01-02), and it holds while it is open there or its state does not read. Two open pull requests that
name each other, or a longer ring, hold all of them until one text changes: which one comes first is for their texts to
say, so no merge passes the hold. While the hub leads them, the newest one that can finish gets the job
to correct its text (`agent_hub.coordinator.finish.in_ring`).

**From where.** The wait is the row of the pull request in `hub.pull_person_wait`. The numbers are the kept fact
`AFTER_PULLS`, which the build of the facts takes from the text it reads (`agent_hub.automerge.hubfacts.build`); a
build without it, from before this fact, names none and is replaced within `hubfacts.MAX_AGE_S`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, LiteralString

from agent_hub import personwaits
from agent_hub.automerge import admins, mergerules, owners, rulesrelease
from agent_hub.automerge.rules import text
from agent_hub.pulls import unchanged

MERGE_ORDER = "Merge order"
"""The line of the section `Depends on` that names earlier pull requests (.github/PULL_REQUEST_TEMPLATE.md)."""
AFTER_PULLS = "after_pulls"
"""The kept fact with the numbers of the earlier pull requests the text names (`after_pulls`)."""
AFTER_UNMERGED = "after_unmerged"
"""The fact of a read outside the core repositories that an earlier pull request without a row of the hub, or of another
repository, is open at GitHub or does not read (`agent_hub.records.outside_order`); absent otherwise."""
AFTER_ASKED = "after_asked"
"""The fact beside `AFTER_UNMERGED` with the pull requests that read asked GitHub for, each `owner/name#number` in lower
case: whose end makes the row due at once (`agent_hub.records.outside_ended`)."""
WAITS_FOR, EARLIER_OPEN = "waits_for", "earlier_open"
NO_CHANGE_YET = unchanged.NO_CHANGE_YET
NAMES = (WAITS_FOR, EARLIER_OPEN, NO_CHANGE_YET)
"""The three facts, conditions and reasons (`agent_hub.automerge.conditions`)."""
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


def _refs(body: object) -> list[tuple[str, int]]:
    """The earlier pull requests the text names, each as the repository in front of its number (empty without one) and
    the number; none without the line."""
    answer = text.answer_of(body, text.DEPENDS_ON, MERGE_ORDER, wrapped=True) if isinstance(body, str) else None
    if answer is None or _NONE.match(answer):
        return []
    line = _URL.sub(r"\1#\2", _LINK.sub(_linked, answer[:ANSWER_MAX]))
    found = [m["row"] for m in _ORDER.finditer(line) if m["after"] or (m["first"] and not m["no"])]
    return [(named, int(ref)) for names in found for named, ref in _NAMED.findall(names)]


def after_pulls(body: object, repo: str, number: int) -> list[int]:
    """The numbers of the earlier pull requests of `repo` the text of the pull request `number` names (module
    docstring), sorted, at most `NUMBERS_MAX`; none without the line."""
    numbers = {ref for named, ref in _refs(body) if _here(named, repo)}
    return sorted(numbers - {number, 0})[:NUMBERS_MAX]


def named_first(body: object, repo: str, number: int) -> dict[str, list[int]]:
    """Every earlier pull request the text of `repo#number` names, by repository (`owner/name` in lower case; a name
    without an owner is one of the owner of `repo`), for a read that asks GitHub for their state
    (`agent_hub.records.outside_order`): those of `repo` as `after_pulls` names them, and those of the others."""
    found: dict[str, set[int]] = {}
    for named, ref in _refs(body):
        if not _here(named, repo) and ref:
            full = named if "/" in named else f"{repo.partition('/')[0]}/{named}"
            found.setdefault(full.lower(), set()).add(ref)
    own = after_pulls(body, repo, number)
    return {**({repo: own} if own else {}), **{name: sorted(refs)[:NUMBERS_MAX] for name, refs in found.items()}}


NAMED: LiteralString = (
    "CASE WHEN jsonb_typeof(f.facts -> 'after_pulls') = 'array' THEN f.facts -> 'after_pulls' ELSE '[]'::jsonb END"
)
"""The kept numbers (`AFTER_PULLS`) of the facts `f`, an empty list for a build without them."""
_EARLIER: LiteralString = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements_text(" + NAMED + ") n JOIN hub.core_pull e ON e.repo_id = p.repo_id"
    " AND e.number = n::integer WHERE e.state = 'open')"
)
FACTS: LiteralString = (
    "f.facts || jsonb_build_object('waits_for', "
    + personwaits.WAITS
    + ", 'earlier_open', "
    + _EARLIER
    + ", 'no_change_yet', ("
    + unchanged.unchanged("p")
    + " OR coalesce(f.facts ->> 'no_change_yet' = 'true', false))"
    + ", 'from_admin', "
    + admins.CORE
    + ", 'from_owner', "
    + owners.CORE
    + ", 'review2_after', "
    + mergerules.FACT
    + ", '"
    + mergerules.NOTICE_OWED
    + "', "
    + mergerules.owes_notice("p.repo_id")
    + ", 'rules_released', "
    + rulesrelease.CORE
    + ") AS facts"
)
"""The kept facts of a pull request (`p` its row of `hub.core_pull`, `f` its kept facts) with the three holds, whether
it comes from an admin (`agent_hub.automerge.admins`) or from a person whose pull requests the hub merges at once
(`agent_hub.automerge.owners`), the setting of the merge (`mergerules.KEY`, no hold), whether a rule has the hub
judge the repository's database change notice (`mergerules.NOTICE_OWED`) and whether an admin of the repository released
its rules documents at this head (`agent_hub.automerge.rulesrelease.CORE`) as they are now, for every statement that
decides Ready or a merge; null without kept facts. The wait is one probe of a primary key, each number one probe of the
unique key `(repo_id, number)`, at most `NUMBERS_MAX`, the count of changed files two columns of `p`, the owner's fact
the probes of `owners.CORE`, the setting two probes of primary keys, and the notice one probe of the few rules of the
notice and their repositories, read once per statement (`mergerules.owes_notice`)."""
OUTSIDE: LiteralString = (
    "(COALESCE((p.facts ->> 'after_unmerged') = 'true', false)"
    " OR CASE WHEN jsonb_typeof(p.facts -> 'after_pulls') = 'array' THEN EXISTS (SELECT 1 FROM"
    " jsonb_array_elements_text(p.facts -> 'after_pulls') n JOIN hub.pull_record_pull e ON e.org_id = p.org_id"
    " AND e.repo = p.repo AND e.number = n::integer WHERE e.state = 'open') ELSE false END)"
)
"""`earlier_open` of a pull request outside the core repositories (`p` its row of `hub.pull_record_pull`), each number
one probe of `pull_record_pull_key`: the hub's rows answer for the pull requests they keep, the newest read of GitHub
for every other one (`AFTER_UNMERGED`)."""


def held(facts: Mapping[str, Any]) -> tuple[bool, bool, bool]:
    """The three holds of kept facts read with `FACTS`, for what remembers a decision (`store._mark`)."""
    return facts.get(WAITS_FOR) is True, facts.get(EARLIER_OPEN) is True, facts.get(NO_CHANGE_YET) is True
