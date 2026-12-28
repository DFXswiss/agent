"""Bulk import of captured tasks in the agent tool (ADR-455 section 7): `task import --wg --topic --file <csv|json>`.

A client feature only: every new row becomes `POST /v1/tasks` (a captured task with `imported: true`, recorded in the
audit row of `task.create`) and, where needed, `PUT /v1/tasks/{task}/fields` (a status other than `todo`; `completed`
closes the task as usual) and `task.fields` (custom field values and labels).

- **The file**: CSV with a header row (UTF-8, a byte order mark allowed) or JSON (`.json`: a list of objects, values
  texts, numbers, booleans, null or lists of texts). Columns (case-insensitive): `title`, `description`, `status`
  (`todo`/`inProgress`/`completed`, also `offen`, `in progress`, `erledigt`), `urgency` (`low`/`normal`/`high`/
  `urgent`), `assignee` (a user ID, `me` or a member's exact name), `repo` (`owner/name`, or `name` with
  `--repo-owner`), `labels` (names separated by `;`; one the organization lacks is created with `--create-labels`) and
  one column per custom field of the topic (by its name, parsed as `task edit --field`; empty clears; an empty title
  keeps the task's title, and a new task needs one). Headers are compared in any case and with `ä` equal to `ae`; the
  headers of a list kept elsewhere are read as well (`Name` is the title, `Zuständig` the person, `ALIASES`), and
  `--map COLUMN=TARGET` reads any column as a standard column or a field. An unknown column is refused
  (`column_unknown` with its position), unless `--ignore-column` names it; two columns of one target, also two equal
  headers of a CSV file, are `column_duplicate`. A `--map` or `--ignore-column` naming a column the file does not
  have, a column mapped twice, or a `--map` target that is no standard column or field is `map_invalid`.
- **Dry run by default**: every row is checked (types, ranges, options, persons, labels, uniqueness within the file and
  in the topic) and reported as `create`, `update`, `unchanged` or `error` with its reasons; `--apply` writes, and only
  when no row has an error: otherwise it fails with `invalid_argument` (`reason` `rows_invalid`, the counts and each
  failed row's number with its reasons) and writes nothing. `--title-max N` names each title longer than N characters
  as the row's warning `title_long` (`warnings`; never an error, `--apply` writes it as it is).
- **Idempotent on a unique field** (`--key <field name>`, default the topic's only unique text field): a row whose key a
  task of the topic holds updates that task - only the columns of the file, only where they differ - instead of
  creating one; re-running the same file changes nothing. A row without a key value is an error (`key_empty`), a file
  without the key column while the topic has its one unique field is `key_column_missing`. A new task gets its values
  (the key among them) right after it is created and before its status. Without a key field every row creates a task.
- **Writes** are repeated after a `429` or `5xx` (at most `RETRIES` times, waiting the hub's `Retry-After`, else one
  refill of its bucket after a `429` and the client's capped backoff after a `5xx`: `retry_wait`); a write
  that still fails stops the run with `stopped_at_row`, `rows_done` and, when the task was created before its values,
  `orphan_task_id`, or `attempted_task_id` when the creation itself was refused (a repetition refused after an attempt
  that may have reached the hub: the task may exist). The next run completes such an orphan: an imported task of the
  topic in this workgroup without a key value whose title is the row's is found as if by its key.
- **More of the file**: the CSV delimiter (`,`, `;` or a tab) is told by the header line; a header-only file still
  checks its columns; a custom field named like a standard column (`status`, `title`) is reached as `field:<name>`
  (header or `--map`); an empty `repo` cell clears repository and organisation; statuses also `In Arbeit`,
  `Begonnen`, `Offen`, `Erledigt` (any case).
"""

from __future__ import annotations

import csv
import io
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import customfields, labels, tickets, weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.community import RETRY_FALLBACK_S
from agent_platform.customfields import folded, invalid
from agent_platform.errors import PlatformError
from agent_platform.eventio import post_event, rows_of, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.sync.backoff import Backoff

STANDARD = ("title", "description", "status", "urgency", "assignee", "repo", "labels")
STATUS_WORDS = {
    "todo": "todo",
    "offen": "todo",
    "inprogress": "inProgress",
    "in progress": "inProgress",
    "in arbeit": "inProgress",
    "begonnen": "inProgress",
    "completed": "completed",
    "erledigt": "completed",
}
"""The status words of a cell, compared folded (any case)."""
ROWS_MAX = 5000
ACTIONS = ("create", "update", "unchanged", "error")


# --- the file ---


def _cell(value: object) -> str:
    """A JSON value as the text of a cell (`file_invalid` for one that has none)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # 5.0 of a spreadsheet is the integer 5
    if isinstance(value, int | float | str):
        return str(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return customfields.MULTI_SEPARATOR.join(value)
    raise invalid("file_invalid")


DELIMITERS = (",", ";", "\t")
"""The delimiters of a CSV file, told apart by its header line (a spreadsheet of another locale writes `;`)."""


def delimiter(text: str) -> str:
    """The delimiter of a CSV text: the one of `DELIMITERS` its first line holds most often outside quotes (`,` when
    none or a tie with `,`)."""
    line = text.split("\n", 1)[0]
    outside = "".join(part for index, part in enumerate(line.split('"')) if index % 2 == 0)
    counts = {mark: outside.count(mark) for mark in DELIMITERS}
    best = max(DELIMITERS, key=lambda mark: counts[mark])  # the first of a tie: `,` before `;` before a tab
    return best if counts[best] else ","


def parse_table(name: str, text: str) -> tuple[list[str], list[dict[str, str]]]:
    """The columns and the rows of a CSV or JSON file (module docstring), each row column -> text; a CSV file of only a
    header row still names its columns."""
    if name.lower().endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            raise invalid("file_invalid") from None
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise invalid("file_invalid")
        rows = [{str(key): _cell(value) for key, value in item.items()} for item in data]
        columns = columns_of(rows)
    else:
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter(text))
        columns = list(reader.fieldnames or [])
        for position, column in enumerate(columns, start=1):
            if column in columns[: position - 1]:  # a second column of one name would hide the first
                raise PlatformError("invalid_argument", reason="column_duplicate", column=position)
        rows = []
        for item in reader:
            if None in item:
                raise invalid("file_invalid")
            rows.append({str(key): value or "" for key, value in item.items()})
    if len(rows) > ROWS_MAX:
        raise invalid("file_too_large")
    return columns, rows


def parse_file(name: str, text: str) -> list[dict[str, str]]:
    """The rows of a CSV or JSON file (`parse_table`)."""
    return parse_table(name, text)[1]


def read_table(path: str) -> tuple[list[str], list[dict[str, str]]]:
    """The columns and rows of the file at `path` (UTF-8, a byte order mark allowed)."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise invalid("file_unreadable") from None
    return parse_table(path, text)


def read_file(path: str) -> list[dict[str, str]]:
    return read_table(path)[1]


def columns_of(rows: Sequence[Mapping[str, str]]) -> list[str]:
    """The columns of the file in their order (each once)."""
    return list(dict.fromkeys(column for row in rows for column in row))


@dataclass(frozen=True)
class Options:
    """What `task import` was given besides the place and the file."""

    apply: bool = False
    key: str | None = None
    repo_owner: str | None = None
    create_labels: bool = False
    ignore: tuple[str, ...] = ()
    mapping: tuple[str, ...] = ()
    """`--map COLUMN=TARGET`: a column of the file read as a standard column or a custom field (its name or ID)."""
    title_max: int | None = None
    """`--title-max N`: a title longer than N characters (code points) is the row's warning `title_long`, never an
    error (a convention of the list the file comes from, ADR-455 section 5)."""


UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
ALIASES = {"name": "title", "titel": "title", "beschreibung": "description", "zustaendig": "assignee"}
"""Headers of lists kept elsewhere, read as standard columns (`Name` is the title, `Zuständig` the person)."""


def header(text: str) -> str:
    """The form headers are compared in: trimmed, any case (`folded`, the one rule of names)."""
    return folded(text)


def plain(name: str) -> str:
    """A header with `ä`/`ae` alike: the form the standard columns and the aliases are found in (`Zuständig`)."""
    return name.translate(UMLAUTS)


def _field_matches(fields: Sequence[Mapping[str, Any]], name: str) -> list[Mapping[str, Any]]:
    """The custom fields a header names: by ID or by its exact name (`header`); only when none is, by the name with
    `ä`/`ae` alike - and then two of them (`Grösse` and `Groesse`) are `field_ambiguous`, never the first one taken."""
    exact = [item for item in fields if header(item["name"]) == name or item["id"] == name]
    if exact:
        return exact
    similar = [item for item in fields if plain(header(item["name"])) == plain(name)]
    if len(similar) > 1:
        raise invalid("field_ambiguous")
    return similar


FIELD_PREFIX = "field:"
"""`field:<name>` (a header or a `--map` target) names a custom field explicitly: a field named like a standard column
(`status`, `title`) is reached only so, the standard column keeps its name."""


def _target(name: str, fields: Sequence[Mapping[str, Any]]) -> str | None:
    """`name` (a header) as a standard column, a custom field (`field:<id>`; `field:<name>` explicitly) or an alias,
    None when it is none."""
    if name.startswith(FIELD_PREFIX):
        explicit = _field_matches(fields, name.removeprefix(FIELD_PREFIX).strip())
        return f"field:{explicit[0]['id']}" if explicit else None
    if plain(name) in STANDARD:
        return plain(name)
    matches = _field_matches(fields, name)
    if matches:
        return f"field:{matches[0]['id']}"
    return ALIASES.get(plain(name))


def mapped_columns(columns: Sequence[str], fields: Sequence[Mapping[str, Any]], options: Options) -> dict[str, str]:
    """Column -> a standard name or `field:<id>` (`--map` first, then the standard names, the topic's fields by name
    and the aliases; `--ignore-column` left out); `column_unknown` (with its position), `column_duplicate` or
    `map_invalid` otherwise - also for a `--map` or `--ignore-column` naming a column the file does not have, or a
    column mapped twice (a typo would otherwise pass unnoticed)."""
    present = {header(column) for column in columns}
    skipped = {header(name) for name in options.ignore}
    chosen: dict[str, str] = {}
    for item in options.mapping:
        column, sep, wanted = item.partition("=")
        mapped = _target(header(wanted), fields) if sep and column.strip() else None
        if mapped is None or header(column) in chosen:
            raise invalid("map_invalid")
        chosen[header(column)] = mapped
    if not (set(chosen) | skipped) <= present:
        raise invalid("map_invalid")
    found: dict[str, str] = {}
    for position, column in enumerate(columns, start=1):
        name = header(column)
        if name in skipped:
            continue
        target = chosen.get(name) or _target(name, fields)
        if target is None:
            raise PlatformError("invalid_argument", reason="column_unknown", column=position)
        if target in found.values():
            raise PlatformError("invalid_argument", reason="column_duplicate", column=position)
        found[column] = target
    return found


def key_field(fields: Sequence[Mapping[str, Any]], key: str | None, mapped: Mapping[str, str]) -> str | None:
    """The ID of the key field: `key` (a unique text field of the topic whose column the file has), or the topic's only
    unique text field; `key_column_missing` when the file lacks the key's column (either way); None when the topic has
    no single one."""
    unique = [item for item in fields if item.get("unique") and not item.get("archived")]
    targets = set(mapped.values())
    if key is not None:
        chosen = customfields.find_field(fields, key)
        if not chosen.get("unique") or chosen.get("archived"):
            raise invalid("key_invalid")
        if f"field:{chosen['id']}" not in targets:
            raise invalid("key_column_missing")
        return str(chosen["id"])
    if len(unique) == 1:
        # the topic's only unique field is the key: a file without its column would create every task again
        if f"field:{unique[0]['id']}" not in targets:
            raise invalid("key_column_missing")
        return str(unique[0]["id"])
    return None


# --- one row ---


@dataclass
class Planned:
    """One row of the file, parsed: what it gives (None: the column is absent or cleared, see each field)."""

    row: int
    meta: dict[str, str] = field(default_factory=dict)
    plain: dict[str, Any] = field(default_factory=dict)
    values: dict[str, Any] = field(default_factory=dict)
    """Field ID -> the new value (None clears)."""
    labels: list[str] | None = None
    """Label names, None when the file has no `labels` column."""
    errors: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    """What the report names without refusing the row (`title_long` of `--title-max`)."""
    action: str = "create"
    task_id: str | None = None
    changes: list[str] = field(default_factory=list)
    """What an update changes, as the report names it (sealed fields, plaintext fields, custom field names, labels)."""
    meta_changes: list[str] = field(default_factory=list)
    """The sealed fields an update changes (`title`, `description`, `github_org`, `github_repo`)."""
    plain_changes: list[str] = field(default_factory=list)
    """The plaintext fields an update changes (`status`, `urgency`, `assignee_id`)."""
    custom: bool = False
    """An update changes custom field values or labels."""
    archived: dict[str, tuple[str, dict[str, str]]] = field(default_factory=dict)
    """Field ID -> the cell's text and its error of a cell refused for an archived field or option: the task the row
    updates may hold that value already (`reparse`)."""

    def fail(self, column: str, reason: str) -> None:
        self.errors.append({"column": column, "reason": reason})


class Known:
    """What every row is checked against: the topic's fields, the members, the labels and the topic's tasks."""

    def __init__(self, account: Account, org: str, wg: str, topic: str) -> None:
        self.account, self.org, self.wg, self.topic = account, org, wg, topic
        self.fields = customfields.definitions(account, org, topic).get(topic, [])
        self.by_id = {item["id"]: item for item in self.fields}
        self.people = tickets.person_names(account, org)
        self.labels = labels.labels(account, org)
        self.tasks = customfields.topic_tasks(account, org, topic)
        self.meta, self.meta_locked = tickets.meta_state(account, org, wg)

    def imported(self, task: str) -> bool:
        """Whether the task came from an import: its audit row `task.create` says `imported` (asked only for the few
        tasks `orphans` considers). A page may hold no row and still name the next one (`agent_hub.audit.walk`), so it
        reads on along `next_before` until the row is found or the hub names none; a cursor that is no text or repeats
        is `response_invalid`, never a "no" (the import would create the task a second time)."""
        query = {"task": task, "action": "task.create", "limit": "1"}
        seen: set[str] = set()
        while True:
            answer = self.account.call("GET", f"/v1/orgs/{segment(self.org)}/audit?{urlencode(query)}")
            for row in rows_of(answer, "rows"):
                if row.get("action") == "task.create":
                    return isinstance(row.get("detail"), dict) and bool(row["detail"].get("imported"))
            cursor = answer.get("next_before")
            if cursor is None:
                return False
            if not isinstance(cursor, str) or cursor in seen:
                raise unverified("response_invalid")
            seen.add(cursor)
            query["before"] = cursor


def _reason(error: PlatformError) -> str:
    return str(error.fields.get("reason") or error.code)


def person(context: Known, text: str) -> str | None:
    """A user ID, `me` or a member's exact name -> the user ID (None for an empty cell)."""
    value = text.strip()
    if not value:
        return None
    if value == tickets.ME:
        return context.account.user_id
    if value in context.people:
        return value
    named = [member for member, name in context.people.items() if name == value]
    if len(named) > 1:
        raise invalid("assignee_ambiguous")
    if not named:
        raise invalid("assignee_unknown")
    return named[0]


def repository(text: str, owner: str | None) -> str:
    value = text.strip()
    if value and "/" not in value and owner is not None:
        return f"{owner}/{value}"
    return value


def label_names(context: Known, text: str, create: bool) -> list[str]:
    """The label names of a `labels` cell; each one the organization offers, or one to be created with `create` - whose
    name a label can have (`label_invalid` otherwise: the dry run names it, the apply never fails on it)."""
    names = [part.strip() for part in text.split(customfields.MULTI_SEPARATOR) if part.strip()]
    for name in names:
        try:
            labels.resolve(context.labels, name, offered=True)
        except PlatformError as error:
            if _reason(error) != "label_unknown" or not create:
                raise
            if labels.NAME_RE.fullmatch(name) is None:
                raise invalid("label_invalid") from None
    if len(set(map(folded, names))) > customfields.LABELS_MAX:
        raise invalid("labels_too_many")
    return names


def plain_cell(context: Known, target: str, text: str) -> tuple[str, object] | None:
    """The plaintext field of a `status`, `urgency` or `assignee` cell (None for an empty status or urgency)."""
    if target == "assignee":
        return "assignee_id", person(context, text)
    if not text.strip():
        return None
    if target == "status":
        status = STATUS_WORDS.get(folded(text))
        if status is None:
            raise invalid("status_invalid")
        return "status", status
    return "urgency", tickets.checked_code(folded(text), tickets.URGENCIES, "urgency_invalid")


SEALED = {"title": "title", "description": "description", "repo": "github_repo"}

ARCHIVED = frozenset(("field_archived", "option_archived"))
"""The refusals of a field cell that the value of the task the row updates may lift (`reparse`)."""


def parse_row(
    context: Known, number: int, cells: Mapping[str, str], mapped: Mapping[str, str], options: Options
) -> Planned:
    """One row of the file checked on its own (module docstring)."""
    planned = Planned(number)
    sealed: dict[str, str] = {}
    for column, target in mapped.items():
        text = cells.get(column, "")
        try:
            if target == "title":
                if text.strip():  # an empty title keeps the task's title (a new task needs one: `title_missing`)
                    sealed["title"] = text
                    if options.title_max is not None and len(text.strip()) > options.title_max:
                        planned.warnings.append({"column": column, "reason": "title_long"})
            elif target in SEALED:
                value = repository(text, options.repo_owner) if target == "repo" else text
                sealed[SEALED[target]] = value.strip()
                if target == "repo" and not value.strip():
                    sealed["github_org"] = ""  # an empty repository cell clears the organisation as well
            elif target == "labels":
                planned.labels = label_names(context, text, options.create_labels)
            elif target.startswith("field:"):
                chosen = context.by_id[target.removeprefix("field:")]
                planned.values[chosen["id"]] = customfields.parse_value(chosen, text)
            elif (found := plain_cell(context, target, text)) is not None:
                planned.plain[found[0]] = found[1]
        except PlatformError as error:
            planned.fail(column, _reason(error))
            if target.startswith("field:") and _reason(error) in ARCHIVED:
                planned.archived[target.removeprefix("field:")] = (text, planned.errors[-1])
    try:
        planned.meta = tickets.checked_meta(sealed)
    except PlatformError as error:
        reason = _reason(error)
        planned.fail("repo" if reason.startswith("github") else reason.removesuffix("_invalid"), reason)
    return planned


# --- the plan ---


def label_ids(context: Known, names: Sequence[str]) -> list[str | None]:
    """The IDs of label names (None for one still to be created)."""
    found: list[str | None] = []
    for name in names:
        try:
            found.append(labels.resolve(context.labels, name))
        except PlatformError:
            found.append(None)
    return found


def reparse(context: Known, planned: Planned, stored: customfields.Stored) -> None:
    """The cells refused for an archived field or option, parsed again with the value the task holds: the same value
    stays (a file imported again after an archive is `unchanged`), only a new one keeps its refusal."""
    for field_id, (text, error) in planned.archived.items():
        try:
            value = customfields.parse_value(context.by_id[field_id], text, stored.values.get(field_id))
        except PlatformError:
            continue
        planned.values[field_id] = value
        planned.errors = [item for item in planned.errors if item is not error]


def compare(context: Known, planned: Planned, held: tuple[dict[str, Any], customfields.Stored]) -> None:
    """The changes of a row against the task it updates (`planned.changes`; `unchanged` without any)."""
    row, stored = held
    task = str(row["task_id"])
    current = context.meta.get(task, {})
    planned.meta_changes = [name for name, value in planned.meta.items() if current.get(name, "") != value]
    shown = {
        "status": tickets.status_of(row),
        "urgency": row.get("urgency") or "normal",
        "assignee_id": row.get("assignee_id"),
    }
    planned.plain_changes = [name for name, value in planned.plain.items() if shown[name] != value]
    custom = [context.by_id[key]["name"] for key, value in planned.values.items() if stored.values.get(key) != value]
    if planned.labels is not None:
        ids = label_ids(context, planned.labels)
        if None in ids or set(ids) != set(stored.labels):
            custom.append("labels")
    planned.custom = bool(custom)
    # the report names them together; the writes use the separate lists (a field may be named like a column)
    planned.changes = [*planned.meta_changes, *planned.plain_changes, *custom]
    if stored.locked and (planned.values or planned.labels is not None):
        planned.fail("fields", "fields_locked")
    if task in context.meta_locked and planned.meta_changes:
        planned.fail("meta", "meta_locked")
    planned.action = "update" if planned.changes else "unchanged"


def holders(context: Known, field_id: str, text: str) -> list[tuple[str, dict[str, Any], customfields.Stored]]:
    """The tasks of the topic whose unique field `field_id` holds `text` (folded), among those whose values this user
    opens (`plan` marks the rows a task with locked values leaves unchecked)."""
    return [
        (wg, row, stored)
        for wg, row, stored in context.tasks
        if isinstance(stored.values.get(field_id), str) and folded(stored.values[field_id]) == text
    ]


def unique_texts(context: Known, item: Planned, unique: Sequence[Mapping[str, Any]], unchecked: bool) -> dict[str, str]:
    """Field ID -> the folded text of each unique field the row sets; with `unchecked` (a task of the topic whose values
    cannot be opened) each of them is the row's error `unique_unchecked`."""
    texts = {
        chosen["id"]: folded(item.values[chosen["id"]])
        for chosen in unique
        if isinstance(item.values.get(chosen["id"]), str)
    }
    for field_id in texts if unchecked else ():
        item.fail(context.by_id[field_id]["name"], "unique_unchecked")
    return texts


Held = tuple[str, dict[str, Any], customfields.Stored]


def orphans(context: Known, item: Planned, key: str) -> list[Held]:
    """The tasks a run stopped at before their key was written (`write`): imported tasks of the topic in this
    workgroup without a value of the key field whose title is the row's. One whose values this user cannot open is
    found as well: the row is then refused (`fields_locked`, `compare`), never a second task of that title."""
    title = item.meta.get("title")
    return [
        (wg, row, stored)
        for wg, row, stored in context.tasks
        if title
        and wg == context.wg
        and key not in stored.values
        and context.meta.get(str(row.get("task_id")), {}).get("title") == title
        and context.imported(str(row.get("task_id")))
    ]


def keyed(
    context: Known, item: Planned, key: str | None, texts: Mapping[str, str], claimed: frozenset[str] = frozenset()
) -> Held | None:
    """The task the row's key finds (`key_ambiguous` when several hold it); without one, an orphan of a stopped run
    with the row's title, which the row then completes - one an earlier row of the file claimed (`claimed`, two rows
    of one title) is not offered again, so each row ends with a task of its own."""
    if key is None or key not in texts:
        return None
    left = [held for held in orphans(context, item, key) if str(held[1].get("task_id")) not in claimed]
    found = holders(context, key, texts[key]) or left
    if len(found) > 1:
        item.fail(context.by_id[key]["name"], "key_ambiguous")
    return found[0] if len(found) == 1 else None


def plan(
    context: Known, rows: Sequence[Mapping[str, str]], mapped: Mapping[str, str], options: Options, key: str | None
) -> list[Planned]:
    """Every row checked and compared (module docstring). While a task of the topic has values this user cannot open,
    it may hold any unique text: every row with a unique text gets `unique_unchecked` on those columns (the report stays
    complete; `--apply` is refused like for any row error)."""
    planned = [parse_row(context, number, cells, mapped, options) for number, cells in enumerate(rows, start=1)]
    unique = [item for item in context.fields if item.get("unique")]
    unchecked = any(stored.locked for _wg, _row, stored in context.tasks)
    seen: set[tuple[str, str]] = set()
    claimed: set[str] = set()  # the tasks earlier rows update: each is claimed once
    for item in planned:
        texts = unique_texts(context, item, unique, unchecked)
        for field_id, text in list(texts.items()):
            if (field_id, text) in seen:
                item.fail(context.by_id[field_id]["name"], "unique_duplicate")
                del texts[field_id]
            seen.add((field_id, text))
        if key is not None and key in item.values and item.values[key] is None:
            item.fail(context.by_id[key]["name"], "key_empty")  # it would create a new task on every run
        held = keyed(context, item, key, texts, frozenset(claimed))
        for field_id, text in texts.items():
            others = [
                row for _wg, row, _stored in holders(context, field_id, text) if held is None or row is not held[1]
            ]
            if field_id != key and others:
                item.fail(context.by_id[field_id]["name"], "unique_taken")
        if held is not None and held[0] != context.wg:
            item.fail(context.by_id[str(key)]["name"], "key_other_workgroup")
        elif held is not None:
            item.task_id = str(held[1]["task_id"])
            claimed.add(item.task_id)
            reparse(context, item, held[2])
            compare(context, item, (held[1], held[2]))
        elif "title" not in item.meta and not item.errors:
            item.fail("title", "title_missing")
        if item.errors:
            item.action = "error"
    return planned


# --- writing ---


def _label_map(context: Known, planned: Sequence[Planned]) -> dict[str, str]:
    """Folded label name -> ID, creating the labels the rows name that the organization lacks."""
    known = {folded(label["name"]): ref for ref, label in context.labels.items()}
    missing = dict.fromkeys(name for item in planned for name in item.labels or [] if folded(name) not in known)
    names = {folded(name): name for name in missing}
    return {**known, **labels.created(context.account, context.org, names.values())}


RETRIES = 3
"""How often a write of the import is repeated after a `429` or a `5xx` of the hub."""


def retry_wait(error: PlatformError, backoff: Backoff) -> float | None:
    """The seconds to wait before repeating a refused write (None: not to be repeated), by the client's shared rules:
    the hub's `retry_after` (at most the backoff's cap); a `429` without one waits one refill of the hub's bucket
    (`community.RETRY_FALLBACK_S`), a `5xx` the capped exponential backoff with jitter (`agent_runner.sync.backoff`)."""
    status = error.fields.get("status")
    if not isinstance(status, int) or not (status == 429 or status >= 500):
        return None
    after = error.fields.get("retry_after")
    if isinstance(after, int) and after >= 0:
        return float(min(after, backoff.cap))
    return float(RETRY_FALLBACK_S) if status == 429 else backoff.next()


class Retrying:
    """The account of the import's writes: a call refused with `429` or `5xx` is repeated up to `RETRIES` times
    (`retry_wait`; each write is idempotent: a task, an event and the fields carry their own IDs or the full set). The
    signed client's own wait for the rate is off within (`Account.rate_refusals`): these repetitions are the only ones,
    so a write waits at most `RETRIES` times as said above."""

    def __init__(
        self, account: Account, sleep: Callable[[float], None] = time.sleep, backoff: Backoff | None = None
    ) -> None:
        self._account, self._sleep = account, sleep
        self._backoff = Backoff() if backoff is None else backoff

    def __getattr__(self, name: str) -> Any:
        return getattr(self._account, name)

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        attempt = 0
        while True:
            try:
                with self._account.rate_refusals():
                    answer = self._account.call(method, path, body)
            except PlatformError as error:
                wait = retry_wait(error, self._backoff)
                attempt += 1
                if wait is None or attempt > RETRIES:
                    raise
                self._sleep(wait)
            else:
                self._backoff.reset()
                return answer


def _create(context: Known, item: Planned, names: Mapping[str, str]) -> str:
    account, org, wg = context.account, context.org, context.wg
    task = uuid7()
    plain: dict[str, Any] = {"topic_id": context.topic}
    if "urgency" in item.plain:
        plain["urgency"] = item.plain["urgency"]
    if item.plain.get("assignee_id") is not None:
        plain["assignee_id"] = item.plain["assignee_id"]
    meta = {name: value for name, value in item.meta.items() if value != ""}
    item.task_id = task  # drawn: a run that stops from here on names it
    try:
        tickets.capture_request(account, (org, wg, task), meta, plain, True)
    except PlatformError as error:
        # a repetition the hub refused may follow an attempt that created the task: `attempted_task_id`
        error.fields["attempted_task_id"] = task
        raise
    # created: a run that stops after this point names it (`orphan_task_id`)
    # the key first: a run that fails after this point finds the task again and updates it instead of a duplicate
    values = {key: value for key, value in item.values.items() if value is not None}
    found = [names[folded(name)] for name in item.labels or []]
    if values or found:
        customfields.write(account, (org, wg, task), values, list(dict.fromkeys(found)))
    if item.plain.get("status", "todo") != "todo":
        set_status(account, task, item.plain["status"])
    return task


def set_status(account: Account, task: str, status: str) -> None:
    """`PUT /v1/tasks/{task}/fields` with the status of an imported row (`completed` closes the task)."""
    tickets.answered_task(account.call("PUT", f"/v1/tasks/{segment(task)}/fields", {"status": status}), task)


def _update(context: Known, item: Planned, names: Mapping[str, str]) -> None:
    account, org, wg, task = context.account, context.org, context.wg, str(item.task_id)
    changed = {name: item.meta[name] for name in item.meta_changes}
    if changed:
        # the task's own newest `task.meta`, read again: a locked one is refused, never merged over an older one
        merged = tickets.merged_meta(tickets.editable_meta(account, org, wg, task), changed)
        post_event(account, seal(account, org, (WG, wg), "task.meta", merged, wg=wg, task=task))
    if item.custom:
        # read again right before the write: a value another writer set meanwhile is kept, only the file's columns
        # change; values that cannot be opened (any more) are never overwritten
        with account.fresh_reads():  # past the command's read cache: the hub's newest values
            fresh = customfields.task_values(account, org, wg, [task])[task]
        if fresh.locked:
            raise invalid("fields_locked")
        values = customfields.applied(fresh.values, item.values)
        found = fresh.labels if item.labels is None else [names[folded(name)] for name in item.labels]
        customfields.write(account, (org, wg, task), values, list(dict.fromkeys(found)))
    # the plain fields last, as `_create`: a status `completed` closes the task, after which its values stay unwritten
    plain = {name: item.plain[name] for name in item.plain_changes}
    if plain:
        tickets.answered_task(account.call("PUT", f"/v1/tasks/{segment(task)}/fields", plain), task)


def write(context: Known, planned: Sequence[Planned], names: Mapping[str, str]) -> None:
    """Writes the rows in order. A write that still fails after its repetitions stops the run with the hub's refusal and
    what is known then: the row (`stopped_at_row`), the rows written (`rows_done`) and, for a new task created before
    its values could be written, its ID (`orphan_task_id`; the next run finds it by its title and completes it)."""
    done: list[int] = []
    for item in planned:
        try:
            if item.action == "create":
                _create(context, item, names)
            elif item.action == "update":
                _update(context, item, names)
        except PlatformError as error:
            # created (its capture answered), not only attempted (`attempted_task_id` of `_create`)
            created = item.action == "create" and "attempted_task_id" not in error.fields
            orphan = item.task_id if created else None
            stopped = PlatformError(error.code, **error.fields, stopped_at_row=item.row, rows_done=done)
            if orphan is not None:
                stopped.fields["orphan_task_id"] = orphan
            stopped.detail = error.detail
            raise stopped from None
        done.append(item.row)


def report(item: Planned, key: str | None) -> dict[str, Any]:
    value = item.values.get(key) if key is not None else None
    return {
        "row": item.row,
        "action": item.action,
        "task_id": item.task_id,
        "key": value,
        "title": item.meta.get("title"),
        "changes": item.changes,
        "errors": item.errors,
        "warnings": item.warnings,
    }


def task_import(account: Account, wg: str, topic: str, path: str, options: Options) -> dict[str, Any]:
    """`task import` (module docstring)."""
    org = find_org(account, uuid_argument(wg))
    uuid_argument(topic)
    if topic not in tickets.topics(account, org):
        raise PlatformError("not_found", reason="topic_unknown")
    columns, rows = read_table(path)
    if options.repo_owner is not None and tickets.GITHUB_ORG_RE.fullmatch(options.repo_owner) is None:
        raise invalid("github_org_invalid")
    if options.title_max is not None and options.title_max < 1:
        raise invalid("title_max_invalid")
    context = Known(account, org, wg, topic)
    mapped = mapped_columns(columns, context.fields, options)
    key = key_field(context.fields, options.key, mapped)
    planned = plan(context, rows, mapped, options, key)
    counts = {action: sum(1 for item in planned if item.action == action) for action in ACTIONS}
    if options.apply and counts["error"]:
        failed = [
            {"row": item.row, "reasons": list(dict.fromkeys(str(error["reason"]) for error in item.errors))}
            for item in planned
            if item.action == "error"
        ]
        raise PlatformError("invalid_argument", reason="rows_invalid", counts=counts, rows=failed)
    applied = options.apply
    if applied:
        context.account = cast(Account, Retrying(account))
        write(context, planned, _label_map(context, planned))
    key_name = context.by_id[key]["name"] if key is not None else None
    return {
        "org_id": org,
        "wg_id": wg,
        "topic_id": topic,
        "key": key_name,
        "dry_run": not options.apply,
        "applied": applied,
        "counts": counts,
        # each row with the link of its task (`weblinks`; null for a row that names no task yet)
        "rows": [
            weblinks.beside(report(item, key), {weblinks.FIELD: weblinks.task_url(account, org, item.task_id)})
            for item in planned
        ],
    }


# --- command ---


def _import(account: Account, args: Any, context: Context) -> dict[str, Any]:
    options = Options(
        apply=args.apply,
        key=args.key,
        repo_owner=args.repo_owner,
        create_labels=args.create_labels,
        ignore=tuple(args.ignore_column or ()),
        mapping=tuple(args.map or ()),
        title_max=args.title_max,
    )
    return task_import(account, args.wg, args.topic, args.file, options)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "import",
        Account.reading(_import),
        "capture tasks in bulk from a CSV or JSON file (dry run by default; idempotent on a unique field)",
        writes=True,
        example="agent-platform task import --wg <wg_id> --topic <topic_id> --file tasks.csv",
        words=(
            "importieren massenimport tabelle csv json markdown übernehmen migration liste import bulk table"
            " migrate spreadsheet list"
        ),
        then="agent-platform task view save --org <org_id> --name … --topic <topic_id> --columns …",
        trim="first",
    )
    sub.add_argument("--wg", required=True, help="the workgroup ID")
    sub.add_argument("--topic", required=True, help="the topic ID (`topic list`); its fields are columns")
    sub.add_argument("--file", required=True, help="a .csv file with a header row, or a .json list of objects")
    sub.add_argument("--apply", action="store_true", help="write (default: only check and report)")
    sub.add_argument("--key", help="the unique text field that finds an existing task (default the topic's only one)")
    sub.add_argument("--repo-owner", help="the owner of a repo column that names only the repository")
    sub.add_argument("--create-labels", action="store_true", help="create the labels the file names that are missing")
    sub.add_argument("--ignore-column", action="append", metavar="NAME", help="a column to leave out, repeatable")
    sub.add_argument(
        "--title-max", type=int, metavar="N", help="warn of a title longer than N characters (title_long, no error)"
    )
    sub.add_argument(
        "--map",
        action="append",
        metavar="COLUMN=TARGET",
        help="read a column as title, description, status, urgency, assignee, repo, labels or a custom field (its"
        " name), repeatable",
    )
