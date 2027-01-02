"""A pull request that ignores a row of the list of test runs of its repository longer than its base does (ADR-3374).

It is judged only where the organization's setting says so: the field `repair_ignores` of the merge rule of the
repository and the base (`agent_hub.automerge.mergerules.repairing`). An admin changes it, and the next build of
the facts follows it.

Such a time lies at most `AHEAD` ahead, and its entry names the task that repairs the row
(`agent_hub.pulls.list_entries.repairs`). A row that is red only because something took over its maximum needs no task:
its entry names the measured value over the default maximum with its statement or call, and its time lies at most
`OVERRUN_AHEAD` ahead. The check `heavy test rows` of the repository judges the time and the form of the reason
(`unrepaired` of `scripts/due_tests.py`). Only the hub knows the task itself, so the build of the facts judges all of it
(`with_ignores`):

- It reads the entries the pull request changes, each blob once (`READ`), and puts them on top of the rows of the base
  (`hub.core_list_row`). A row that is then ignored longer than before, and still is, was ignored by this pull request.
  A line of the CSV file itself can name no task, which `heavy test rows` refuses, so its change is not read here.
  A newer run with a reason of its own is judged as well, also when the base has the same time or a later one:
  that one may be for an overrun of the older run, which the rows of the base do not say (`unrepaired` does).
  So is a task named for the run of the base with a time at most `AHEAD` ahead, because it may take the place of an
  overrun; further ahead it takes the place of none (`list_entries.later`), and `heavy test rows` judges the time.
  Where the run and the time that count come from the base alone, no entry of the pull request having both, the row is
  none of the pull request, whatever its entries name for an older run.
  The reason is the one of the run that counts, and only where that one names none the task of another run, never the
  overrun of another one (`list_entries.reason_of`).
- Its task exists in the organization and is not closed. It is no task of this pull request, except one that
  `task.capture` assigned to repair exactly this row (`hub.entry_repair`).
- What does not hold is kept under `KEY` of the check details as `[row, reason]` (`REASONS`), and the facts `checks`,
  `red_checks`, `triage` and `light_alone` say that a check failed, so nothing merges it, no heavy run is ordered for
  it and the coordinator hands it back to its session. An entry that did not read (`UNREAD`) only holds the head.
- The verdict is no light check: what the light checks alone say is kept beside it (`LIGHT_KEY`), so their start after
  a clean Review 1 and their state never follow from it (`agent_hub.prflow.facts`, ADR-3478).
- The same key holds what the build itself holds the head for (`check_details.HUB_REASONS`, ADR-3826): those entries
  stay when the rows are judged (`with_reasons`), and no reader of the rows takes them for one (`refused`, `unread`,
  `judged`).
- The rows and reasons (`refused`) stand in the entry `agent/light-checks` of the pull request
  (`agent_hub.prflow.cistatus`), in the notice to its task (`agent_hub.openpulls.store`, "Refused rows") and, in the
  working mode `coordinator`, in the job `fix_checks` (`agent_hub.coordinator.machine`), both in the words of `told`.

A list of changed files that did not read, or may be cut, judges nothing here: the fact `protected` holds such a head.
No rule of a release branch asks for a repair (`mergerules.put`), so a release is never judged: it carries what its
source took.

A build that judged a row is never taken as unchanged (`judged`), so a task that closes afterwards is noticed when the
facts are built again, at the latest after `hubfacts.REBUILD_S`.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID

from agent_hub.automerge import check_details
from agent_hub.automerge.rules import checks
from agent_hub.automerge.rules.migrations import contents
from agent_hub.automerge.rules.read import is_holding
from agent_hub.pulls import list_entries, lists
from agent_hub.pulls.derive import storable
from agent_hub.pulls.github_app import GitHubAppError

if TYPE_CHECKING:
    from agent_hub.automerge.hubfacts import Built

AHEAD = timedelta(days=3)
"""How far ahead a new time with a task may lie; `IGNORE_DAYS` of `scripts/last_test_results.py`."""
OVERRUN_AHEAD = timedelta(days=30)
"""How far ahead one for an overrun may lie; `IGNORE_DAYS` of `scripts/response_times.py`."""
KEY = "ignores"
UNNAMED, TOO_FAR, CLOSED, OWN, UNREAD = REASONS = (
    "ignore_unnamed",
    "ignore_too_far",
    "ignore_task_closed",
    "ignore_own_task",
    "ignore_unread",
)
MEANS = {
    UNNAMED: "its entry names no task that repairs it",
    TOO_FAR: "its time lies too far ahead",
    CLOSED: "the task its entry names is closed or does not exist",
    OWN: "its entry names a task of this pull request itself",
}
"""What each reason of a refused row says (`told`)."""
REFUSED_ROWS = 10
"""The most refused rows a notice or a job names."""
ROW_MAX = 120
"""The most characters of a row's name in a notice or a job."""
LIGHT_KEY = "light"
"""Beside `KEY`: `red` and `checks` of the light checks alone, as the build had them before the verdict."""
KEPT = f"'{check_details.KEY}' -> '{KEY}'"
"""The path of the rows in the kept facts, for a statement."""
SHOWN = 99
"""The most rows one head keeps: with the ID of its order their marks are the at most 100 `covers` of one notice
(`agent_hub.notices.pull`)."""
READ: OrderedDict[str, tuple[tuple[str, list_entries.Values, str], ...] | None] = OrderedDict()
"""The lines of each entry that set or decide something, by its blob SHA: the row's name, its values and the task or
overrun it names; None for a file of another form. A blob SHA names its content, so no later build reads one again."""
READ_MAX = 1024

ROWS = (
    "SELECT entry, at, duration, cores, result, ignored_until FROM hub.core_list_row"
    " WHERE repo_id = %s AND branch = %s AND list = %s AND entry = ANY(%s) AND gone_at IS NULL"
)
"""The rows as the base has them, by the primary key."""
OPEN = "SELECT id FROM hub.task WHERE id = ANY(%s) AND org_id = %s AND state <> 'closed'"
OWNED = (
    "SELECT ct.task_id FROM hub.core_pull_task ct WHERE ct.repo_id = %(repo)s AND ct.number = %(number)s"
    " AND ct.task_id = ANY(%(tasks)s) AND (ct.role = 'created' OR ct.source = 'title')"
    " UNION SELECT p.responsible_task FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
    " AND p.responsible_task = ANY(%(tasks)s)"
)
"""Those of the tasks that opened the pull request, stand in its title or answer for it."""
ASSIGNED = "SELECT entry, task_id, number FROM hub.entry_repair WHERE repo_id = %s AND list = %s AND entry = ANY(%s)"


def folder(repo: str) -> str:
    """The folder of the entries of the list of test runs of `repo`."""
    return lists.PATHS.get(repo.lower(), lists.DEFAULT)[lists.TESTS].removesuffix(".csv")


def _text(at: datetime | None) -> str:
    return "" if at is None else f"{at:%Y-%m-%dT%H:%M:%SZ}"


async def _entry(read: Any, repo: str, sha: object, file: str) -> tuple[tuple[str, list_entries.Values, str], ...]:
    """The lines of the entry `file` (`READ`); `ValueError` for one of another form."""
    if not isinstance(sha, str):
        raise ValueError("no blob")
    if sha not in READ:
        data = await read.get(f"/repos/{repo}/git/blobs/{sha}")
        raw = contents(data)
        if data.get("sha") != sha or data.get("size") != len(raw):
            raise ValueError("invalid_answer")
        try:
            text = raw.decode("utf-8")
            named = list_entries.repairs(list_entries.TESTS, {file: text})
            rows = list_entries.read(list_entries.TESTS, file, text)
            if not all(storable(name) and len(name.encode()) <= lists.MAX_ENTRY_BYTES for name in rows):
                raise ValueError("no row")
            READ[sha] = tuple((name, values, named.get((name, values[-1]), "")) for name, values in rows.items())
        except ValueError:
            READ[sha] = None
        while len(READ) > READ_MAX:
            READ.popitem(last=False)
    found = READ[sha]
    READ.move_to_end(sha)
    if found is None:
        raise ValueError("no entry")
    return found


async def entries(read: Any, repo: str, files: Collection[Mapping[str, Any]]) -> tuple[dict[str, str], list[str]]:
    """The entries among the changed `files` by their name, as texts again with the tasks and overruns they name, and
    the entries that did not read; a failure that holds the reader is raised (`rules.read.HOLDING`)."""
    texts: dict[str, str] = {}
    unread: list[str] = []
    place = folder(repo)
    for item in sorted(files, key=lambda one: str(one.get("filename"))):
        at, _slash, file = str(item.get("filename")).rpartition("/")
        if at != place or not file.endswith(".csv") or item.get("status") == "removed":
            continue
        try:
            lines = await _entry(read, repo, item.get("sha"), file)
            rows = {name: values for name, values, _task in lines}
            named = {name: task for name, _values, task in lines}
            text = list_entries.text_of(list_entries.TESTS, "-", rows, named)
            list_entries.merged(list_entries.TESTS, {}, {file: text})  # refuses a name without a time
        except GitHubAppError as error:
            if is_holding(error):
                raise
            unread.append(f"{place}/{file}")
            continue
        except ValueError:
            unread.append(f"{place}/{file}")
            continue
        texts[file] = text
    return texts, unread


def _longer(
    connection: Any, repo_id: UUID, base: str, texts: Mapping[str, str], *, now: datetime
) -> dict[str, tuple[list_entries.Values, str]]:
    """The rows the entries `texts` ignore longer than the branch `base` does, anew for a newer run or for a task in
    place of what the base says, with their values and the reason the entries name for them."""
    form = list_entries.TESTS
    lines = list_entries.lines(form, texts)
    times = {
        name
        for name, found_in in lines.items()
        if any((list_entries.moment(values[-1]) or now) > now for _file, values, _why in found_in)
    }
    if not times:
        return {}
    before = {
        str(entry): (_text(at) or "0", str(duration or ""), str(cores or ""), result or "", _text(until))
        for entry, at, duration, cores, result, until in connection.execute(
            ROWS, (repo_id, base, lists.TESTS, sorted(times))
        ).fetchall()
    }
    found: dict[str, tuple[list_entries.Values, str]] = {}
    for name, values in list_entries.merged(form, before, texts).rows.items():
        until = list_entries.moment(values[-1])
        if name not in times or until is None or until <= now:
            continue
        held = before.get(name, form.never)
        old = list_entries.moment(held[-1])
        why = list_entries.reason_of(form, lines[name], values)
        ran = form.time
        counts = (list_entries.moment(values[ran]), until)  # as moments: a line may write one time in another form
        own = any(
            counts == (list_entries.moment(line[ran]), list_entries.moment(line[-1])) for _, line, _ in lines[name]
        )
        near = own and until <= now + AHEAD and not list_entries.overrun(why)  # it may take the place of an overrun
        if old is None or until > old or (why and (near or counts[0] != list_entries.moment(held[ran]))):
            found[name] = values, why
    return found


def judge(
    connection: Any,
    org_id: UUID,
    repo_id: UUID,
    number: int,
    *,
    base: str,
    texts: Mapping[str, str],
    now: datetime,
) -> list[list[str]] | None:
    """What does not hold of the rows the pull request ignores, as `[row, reason]` (module docstring); None when it
    has none to judge: none longer than its `base`, for a newer run or for a task (`_longer`). At most four statements,
    each by a key."""
    longer = _longer(connection, repo_id, base, texts, now=now)
    if not longer:
        return None
    idents = sorted({why for _values, why in longer.values() if why and not list_entries.overrun(why)})
    alive: set[str] = set()
    own: set[str] = set()
    assigned: dict[str, tuple[str, int | None]] = {}
    if idents:
        alive = {str(row[0]) for row in connection.execute(OPEN, (idents, org_id)).fetchall()}
        keys = {"repo": repo_id, "number": number, "tasks": idents}
        own = {str(row[0]) for row in connection.execute(OWNED, keys).fetchall()}
    if own:
        rows = connection.execute(ASSIGNED, (repo_id, lists.TESTS, sorted(longer))).fetchall()
        assigned = {str(entry): (str(task), pull) for entry, task, pull in rows}
    found: list[list[str]] = []
    for name, (values, task) in sorted(longer.items()):
        at = list_entries.moment(values[-1])
        target = assigned.get(name, ("", None))
        over = list_entries.overrun(task)
        if at is None or at > now + (OVERRUN_AHEAD if over else AHEAD):
            found.append([name, TOO_FAR])
        elif list_entries.over_maximum(task) and list_entries.TESTS.bad(values):
            continue
        elif over or not task:
            found.append([name, UNNAMED])
        elif task not in alive:
            found.append([name, CLOSED])
        elif task in own and target[0] != task and target[1] != number:
            found.append([name, OWN])
    return found


def _hub_held(details: Mapping[str, Any]) -> list[list[str]]:
    """The entries of `KEY` the build itself wrote before (`check_details.HUB_REASONS`, ADR-3826), which stay."""
    found = details.get(KEY)
    pairs = found if isinstance(found, list) else ()
    return [list(one) for one in pairs if len(one) == 2 and one[1] in check_details.HUB_REASONS]


def with_reasons(built: Built, found: Sequence[Sequence[str]], *, over: Callable[[], bool] = lambda: False) -> Built:
    """The build with what does not hold, an empty list too (module docstring); what the build itself holds the head
    for under `KEY` stays in front (`check_details.HUB_REASONS`). `over`: whether the time in which the task is told of
    a row that did not read as unread has passed (`hubfacts.Doubt`)."""
    facts = dict(built.facts)
    before = facts.get(check_details.KEY, {})
    rows = [*_hub_held(before), *(list(one) for one in found[:SHOWN])]
    kept: dict[str, Any] = {**before, KEY: rows}
    facts[check_details.KEY] = kept
    if found and LIGHT_KEY not in kept:  # a judged control check kept the light checks alone already (ADR-3826)
        light = facts.get(checks.LIGHT_ALONE)
        kept[LIGHT_KEY] = (
            {"red": light.get("red"), "checks": light.get("checks")}
            if isinstance(light, dict)
            else {"red": facts.get("red_checks"), "checks": facts.get("checks")}
        )
    if found:
        red = any(reason != UNREAD for _name, reason in found)
        if not red:  # nobody knows whether the row holds, so the task is told that and not of a red check
            checks.add_unread(facts, over)
        facts["checks"], facts["red_checks"] = "failure", facts.get("red_checks") is True
        if red:
            checks.add_failure(facts)
        if isinstance(facts.get("triage"), dict):
            facts["triage"] = {**facts["triage"], "checks": "failure"}
            if red:  # no run of GitHub is behind it, so none can be started again
                facts["triage"].update(red=True, rerun=[], going=False)
        alone = facts.get(checks.LIGHT_ALONE)
        if isinstance(alone, dict):  # while the rows are open the light checks are read there alone (ADR-3478)
            facts[checks.LIGHT_ALONE] = {**alone, "red": alone.get("red") is True or red, "checks": "failure"}
    return replace(built, facts=facts)


def refused(found: object) -> tuple[tuple[str, str], ...]:
    """The rows the pull request may not ignore, each with its reason, of the kept value of `KEY`; without an entry that
    did not read, which is the hub's to read again and no session's to repair. At most `SHOWN`, also of facts built
    while a head kept more."""
    if not isinstance(found, Sequence) or isinstance(found, str):
        return ()
    pairs = (tuple(one) for one in found if isinstance(one, Sequence) and not isinstance(one, str) and len(one) == 2)
    rows = tuple((str(name), str(reason)) for name, reason in pairs if reason in REASONS and reason != UNREAD)
    return rows[:SHOWN]


def shown(row: str) -> str:
    """The name of a refused row as the hub's texts show it: one line of printable characters, since it comes from the
    pull request."""
    return "".join(char if char.isprintable() else " " for char in row)


def told(rows: Sequence[tuple[str, str]]) -> str:
    """What the hub tells a session of the refused rows (`refused`), in the notice to its task and in the coordinator's
    job: at most `REFUSED_ROWS` rows, each quoted and cut (`ROW_MAX`) with its reason, the number of the rest and the
    repair; empty without a row."""
    if not rows:
        return ""
    lines = "".join(
        f"- {json.dumps(shown(row)[:ROW_MAX], ensure_ascii=False)}: {reason} ({MEANS[reason]})\n"
        for row, reason in rows[:REFUSED_ROWS]
    )
    more = f"- and {len(rows) - REFUSED_ROWS} more\n" if len(rows) > REFUSED_ROWS else ""
    return (
        "The hub refuses these rows of the list of test runs that this pull request ignores, so nothing merges it,"
        " although no check on GitHub is red for them (ADR-3374):\n"
        f"{lines}{more}"
        "Repair their entries now instead of waiting: name another open task that repairs the row (`task.capture`"
        " assigns the repair), or take the ignored time back, through the script of the list as the repository's rules"
        " say. Only a task that `task.capture` assigned to the row may be this pull request's own. A commit that"
        " changes only these CSV files keeps the reviews of the head.\n"
    )


def _mark(row: str, reason: str) -> str:
    """The first 16 bytes of the SHA-256 of the row and its reason with the version and variant bits of a UUIDv7, the
    form of an ID in the `covers` of a notice, as 32 hex digits."""
    value = int.from_bytes(sha256(f"{reason} {row}".encode()).digest()[:16])
    value = value & ~(0xF << 76) | 7 << 76
    return UUID(int=value & ~(0x3 << 62) | 2 << 62).hex


def marks(rows: Sequence[tuple[str, str]]) -> list[str]:
    """A mark for each refused row with its reason (`refused`), by which the guard of open pull requests knows what an
    earlier order had (`hub.core_pull_order.refused`): the same row refused for another reason has another one."""
    return sorted({_mark(row, reason) for row, reason in rows})


def unread(found: object) -> bool:
    """Whether the kept value of `KEY` names an entry that did not read (`UNREAD`)."""
    if not isinstance(found, Sequence) or isinstance(found, str):
        return False
    return any(isinstance(one, Sequence) and len(one) == 2 and one[1] == UNREAD for one in found)


def judged(built: Built) -> bool:
    """Whether the build judged a row, so that its result may change without the pull request. The entries the build
    holds the head for itself (`check_details.HUB_REASONS`) are no such judgement: they follow the pull request, its
    statuses and its base alone, which `unchanged` compares. A build that judged rows, found none and holds the head
    for such an entry counts as none either; that entry holds the head until a change of those builds it again."""
    details = built.facts.get(check_details.KEY)
    if not isinstance(details, Mapping) or KEY not in details:
        return False
    found = details[KEY]
    return not found or any(one[1] not in check_details.HUB_REASONS for one in found)


async def with_ignores(
    context: Any,
    read: Any,
    repo: str,
    number: int,
    built: Built,
    *,
    org_id: UUID,
    repo_id: UUID,
    now: datetime,
    repairing: Collection[str],
) -> Built:
    """The build with what does not hold of the rows its pull request ignores; unchanged when it changes no entry or
    ignores no row longer than its base does, or where the setting asks for none of it (module docstring): `repairing`,
    the bases it held for when the build began (`mergerules.repairing`), which a Ready compares as well
    (`hubfacts._inputs`)."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415 - it imports this module
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    base = built.base_ref
    if base not in repairing:
        return built
    pull = await read.get(f"/repos/{repo}/pulls/{number}")
    changed = pull.get("changed_files") if isinstance(pull, dict) else None
    files = await hubfacts.changed_files(read, repo, number, changed)
    texts, unread = await entries(read, repo, files or ())
    found: list[list[str]] | None = None
    if texts:
        with transaction(context.pool) as connection:
            found = judge(connection, org_id, repo_id, number, base=base, texts=texts, now=now)
    doubt = hubfacts.Doubt(read, repo, built.head_sha, "ignored rows")
    if found is not None or unread:
        built = with_reasons(built, [*(found or ()), *([file, UNREAD] for file in unread)], over=doubt.over)
    doubt.settle(built.facts)
    return built
