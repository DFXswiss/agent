"""The hub part of a query (ADR-906 section 6; work package WM-10): a tree of IDs, codes, numbers and dates as one
more filter of the task list and of the task counters, the order of the list by hub fields and the count of a result
per value of a hub field.

The hub never sees the text of a query: names are sealed, so the client parses the text, resolves every name to its
ID through the sealed profiles and sends the hub the part the hub can evaluate (ADR-046: the hub evaluates only what
it holds in clear). That part is the query parameter `query` of `GET /v1/workgroups/{wg}/tasks`,
`GET /v1/orgs/{org}/tasks`, `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts`, the JSON text of a
`query_tree` (`contracts/api/objects.json`):

    {"where": <node>, "order": [{"field": <name>, "dir": "asc" | "desc"}, …]}

    <node> = {"and": [<node>, …]} | {"or": [<node>, …]} | {"not": <node>}
           | {"field": <name>, "op": "=" | "!=" | "<" | "<=" | ">" | ">=", "value": <value>}
           | {"field": <name>, "op": "in" | "not_in", "values": [<value>, …]}
           | {"field": <name>, "op": "in" | "not_in", "list": {"fn": <list function>, "args": [<argument>, …]}}
           | {"field": <name>, "op": "empty" | "not_empty"}

A value is what the field's kind takes (`QueryField.kind`): an ID in canonical form (`id`, `user`), a task - its ID
or `{"number": n}`, the number of the handle `#n` in the organization of the row - (`task`), a code of the field's
closed list (`code`), an integer (`number`), for a time (`time`) a calendar day `YYYY-MM-DD`, an instant in the
API's time form, `{"duration": "-7d"}` (now moved by the duration) or a function of the reader's day, and for a day
(`day`, a calendar day the task holds without a time zone) the same values but an instant: a calendar day is compared
as it is, now moved by a duration and a function of the reader's day by their day in the request's time zone - an end
(`endOfDay`, `endOfWeek`, `QueryFunction.ends`), the first instant after its day or week, by the last day of that day
or week, and as the first instant after it for `<` and `>=` (`_day_sql`), so `due <= endOfWeek()` and
`due < endOfWeek()` are "due by Sunday" and `due >= endOfDay()` "due after today", as for a time. A function is
`{"fn": <name>, "args": [...]}` and answers one value; a list function answers a list and stands only after `in` and
`not_in` (`QueryFunction`).

**Two-valued.** A comparison with a field that has no value is false - also `!=` and `not_in` -, so both evaluators of
a query, the hub here and the client over its rows, agree without a third truth value; `not` is the plain negation of
its node, and `empty` asks for the missing value itself.

**Days** (invariant 15 of ADR-906 section 12). A time compared with a calendar day is compared with that day of the
reader: `=` is "on that day", `<` before its first instant, `<=` up to its last, `>` after its last, `>=` from its
first. The day, like every function of the reader's day, is taken in the time zone the request names (`tz`,
`agent_hub.tasks.days`), UTC without one.

**Milliseconds.** A time of the API has millisecond resolution (03-api.md section 1), and the rows the hub answers
carry their times in it, while the table holds microseconds. So that the hub over its table and a client over the
rows select and order alike, an instant - one a request names, now, now moved by a duration, a function of the day -
is its millisecond: the range `[i, i + 1 ms)` of stored instants, compared like a day (`=` inside it, `<` before it,
`<=` up to its end, `>` after it, `>=` from its start). An order by a time orders by the stored time cut to
milliseconds; within one millisecond the task ID decides, as in every order.

**Fields and functions are extension points** (ADR-027 section 4): an area registers the fields of its columns as
`agent_hub/<area>/query_fields.py:FIELDS` and its functions as `FUNCTIONS` in the same file. The field's entry is its
description: its kind, its expression over `hub.task t`, whether it can be empty, whether the list is ordered by it
and a result counted per value of it, and `row`, the place of its value in the task row the hub answers - None when
the rows do not carry it. A client can evaluate a predicate over a hub field only where the rows carry the value; a
query that cannot be split into a hub part and a client part and holds a predicate over a field without `row` is
refused by the clients (`not_evaluable`, `contracts/query/fields.json`). `described` is the registry in the form of
that contract file; a test keeps both equal.

**Bounds** (ADR-086): the parameter is at most `MAX_TEXT` characters, a tree at most `MAX_DEPTH` nodes deep with at
most `MAX_LEAVES` clauses, a list at most `MAX_VALUES` values, an order at most `MAX_ORDER` fields, a function at most
`MAX_ARGS` arguments; a grouped count answers at most `GROUPS_MAX` values and says whether those are all.

**Cost.** The statement of a tree costs its clauses plus its sub-selects, never their product with the tasks: a
list function's sub-select names no task of the row, so the database runs it once per request (`ROW_RE`); a value
derived from other rows of a task is joined once per task, whatever the number of clauses that read it
(`QueryField.derived`); the tasks a clause names are compared as two arrays. A statement that still takes longer
than `STATEMENT_TIMEOUT_MS` is stopped and refused (`bounded`).

Every refusal of a tree is `400 request_invalid` with the pointer of its place (`/query/where/and/1/value`).
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from functools import cached_property, partial
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.adapt import Dumper
from psycopg.pq import Format

from agent_hub.attention.store import with_attention
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.tasks import EPOCH
from agent_hub.errors import HubError
from agent_hub.registry import ExtensionPoint, RegistryError, merge_mappings
from agent_hub.sessions import rows
from agent_hub.tasks import days

Connection = psycopg.Connection[Any]
QUERY_FIELDS = ExtensionPoint("query_fields", "FIELDS")
QUERY_FUNCTIONS = ExtensionPoint("query_fields", "FUNCTIONS")
ID, USER, TASK, CODE, NUMBER, TIME, DURATION = "id", "user", "task", "code", "number", "time", "duration"
DAY = "day"
"""A calendar day without a time zone (ADR-906 section 5, WM-09: the start and the due date of a task)."""
FIELD_KINDS = (ID, USER, TASK, CODE, NUMBER, TIME, DAY)
ARGUMENT_KINDS = (DURATION, TASK, CODE, USER)
"""What an argument of a function is: a duration, a task (its ID or the number of its handle), a code of the
function's closed list, or a person - a user ID, or a function that answers a person and is given no arguments
(`currentUser`), written like every function of a tree: `{fn}` or `{fn, args: []}`."""
MAX_TEXT = 8192
MAX_DEPTH = 8
MAX_LEAVES = 50
MAX_VALUES = 100
MAX_ORDER = 3
MAX_ARGS = 4
GROUPS_MAX = 200
"""The values one grouped count answers at most (`groups.complete` says whether those are all)."""
NUMBER_MAX = 2**53 - 1
STATEMENT_TIMEOUT_MS = 10_000
"""The time one statement of a request with a query may take (`bounded`). Measured on PostgreSQL 16 over a workgroup
of 40,000 tasks, the worst tree the bounds allow takes below one second (`tests/platform/hub/tasks/
test_query_cost.py`); ten seconds leave room for a workgroup ten times as large and stop what no bound foresaw."""
EQ, NE, LT, LE, GT, GE = "=", "!=", "<", "<=", ">", ">="
IN, NOT_IN, EMPTY, NOT_EMPTY = "in", "not_in", "empty", "not_empty"
COMPARE = (EQ, NE, LT, LE, GT, GE)
ORDERED = (LT, LE, GT, GE)
ASC, DESC = "asc", "desc"
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
FUNCTION_RE = re.compile(r"[a-z][A-Za-z0-9]{0,31}")
ALIAS_RE = re.compile(r"[a-z][a-z0-9_]{1,15}")
"""The alias of a derived source (`QueryField.derived`): never `t`, the task itself."""
CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
"""A code of a field: it is written into the statement of an order by rank."""
DAY_RE = days.DAY_RE
ROW_RE = re.compile(r"(?<![A-Za-z0-9_.])t\.")
"""A reference to the task of the row (`t.`) in the sub-select of a list function (`QueryFunction.members`)."""


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


@dataclass(frozen=True)
class Reader:
    """Who asks and for which day: the caller, the time of the request, the time zone it names and the workgroups
    the caller reads among those a function may look into (asked only by a function that names a task)."""

    user: UUID
    now: datetime
    zone: tzinfo = UTC
    readable: Callable[[], list[UUID]] = list
    lists: Lists | None = None
    """The lists of tasks read already (`lists_of`); without them each clause reads its own."""


_Asked = tuple[str, "QueryFunction", tuple[Any, ...]]
"""A call of a list function: its name, the function and the arguments it is asked with (`_given`)."""


class Lists:
    """The members of a query's lists of tasks (`task in linkedTasks(...)`), read before the statement that compares its
    tasks with them (`lists_of`): a clause then holds the members themselves (`_among`), which the database looks up by
    hash. A sub-select in the place of each clause is planned and run again wherever the clause stands (ADR-1191: the
    pairs of fifteen `linkedTasks` with another clause took the database more time to plan than to run)."""

    TASK = "t.id"

    def __init__(self, calls: list[_Asked], members: dict[int, bytes]) -> None:
        self._calls = calls
        self._members = [Members(members.get(number, b"")) for number in range(len(calls))]

    def of(self, call: _Asked) -> Members:
        """The members of the list of a call."""
        return self._members[self._calls.index(call)]


_LENGTH = (16).to_bytes(4, "big")
"""The length of a UUID, which stands before each element of a `uuid[]` in the binary form of the database."""


@dataclass(frozen=True)
class Members:
    """Task IDs as the elements of a binary `uuid[]`, `_LENGTH` between them: they go from the database back to it as
    they are. Forty-nine lists of a thousand tasks each took the hub longer to read and write as IDs than the
    statement took."""

    elements: bytes

    @staticmethod
    def of(tasks: Iterable[UUID]) -> Members:
        return Members(_LENGTH.join(task.bytes for task in tasks))

    @property
    def count(self) -> int:
        """How many elements, one that stands in it twice counted twice."""
        return (len(self.elements) + 4) // 20

    @cached_property
    def ids(self) -> frozenset[bytes]:
        """The IDs, each in its 16 bytes."""
        return frozenset(self.elements[start : start + 16] for start in range(0, len(self.elements), 20))


class _MembersDumper(Dumper):
    """`Members` as a parameter: the header of an array of one dimension, then the elements."""

    format = Format.BINARY
    oid = 2951  # uuid[]

    def dump(self, obj: Members) -> bytes:
        if not obj.elements:
            return struct.pack("!3i", 0, 0, 2950)
        return struct.pack("!5i", 1, 0, 2950, obj.count, 1) + _LENGTH + obj.elements


psycopg.adapters.register_dumper(Members, _MembersDumper)


@dataclass(frozen=True)
class TaskRef:
    """A task a query names: its ID, or the number of its handle in the organization of the row."""

    id: UUID | None = None
    number: int | None = None


@dataclass(frozen=True)
class QueryField:
    """One field of the query language that the hub evaluates (module docstring)."""

    kind: str
    """`id`, `user`, `task`, `code`, `number`, `time` or `day`."""
    sql: str
    """The expression of its value over `hub.task t` (and over the alias of `derived`)."""
    codes: tuple[str, ...] = ()
    """The closed list of a `code` field, in its order."""
    ranked: bool = False
    """The codes are ordered (low before urgent): `<`, `<=`, `>` and `>=` compare, and an order sorts, by position."""
    nullable: bool = False
    """A task may have no value (`IS EMPTY` can be true; an order puts such tasks last)."""
    row: str | None = None
    """The place of the value in the task row the hub answers (a dotted path of `task_row`); None: the rows do not
    carry it, so no client can evaluate a predicate over it."""
    group: bool = False
    """A result is counted per value of it (`group` of the counters)."""
    order: bool = False
    """The list is ordered by it (`order` of the tree)."""
    derived: tuple[str, str] | None = None
    """For a value the task row does not hold: `(alias, sub-select)`. The sub-select reads other rows of the task
    `t` and answers at most one row; `sql` names its columns under the alias. It is joined once per task, however
    many clauses of a tree read it (`condition`), so a tree costs its clauses plus its sub-selects, never their
    product. The sub-select is a constant text without parameters. Such a field orders and groups nothing."""
    aliases: tuple[str, ...] = ()
    """Further names the clients read the field by; the tree names it by its key."""


@dataclass(frozen=True)
class QueryFunction:
    """One function of the query language that the hub resolves (module docstring)."""

    result: str
    """The kind of its value, or of the members of its list."""
    args: tuple[str, ...] = ()
    """The kinds of its arguments (`ARGUMENT_KINDS`): `duration`, `task`, `code` (one of `codes`) or `user`. The
    function is asked with a `(amount, unit)`, a `TaskRef`, the code or the user's ID."""
    optional: int = 0
    """How many of the last arguments may be left out."""
    codes: tuple[str, ...] = ()
    reader: bool = False
    """It resolves against the reader (the current user, the reader's day): no rule may use it (ADR-906 section 8)."""
    value: Callable[[Reader, tuple[Any, ...]], Any] | None = None
    """A function of one value: the value for the reader and the parsed arguments."""
    ends: bool = False
    """Its time is the end of a day or week, the first instant after it (exclusive): a field of days takes the last
    day of that day or week (`day_of`)."""
    members: Callable[[Reader, tuple[Any, ...]], tuple[str, list[Any]]] | None = None
    """A list function: a sub-select (with its parameters) of the values of its list, one column. It must not refer
    to the task `t` of the row: a sub-select that does is run again for every task, one that does not is run once
    per request (`ROW_RE`, asked of every sub-select before it is used). It may answer NULL among its values: the
    writer of the statement leaves a NULL out of the list (`_leaf_sql`), because `NOT IN` over a list that holds one
    is true for no row."""
    batch: Callable[..., tuple[str, list[Any]]] | None = None
    """Optional for a list function: one sub-select (with its parameters) of the values of several of its calls at
    once - the union of what `members` answers for each argument tuple -, under the same rules. A group that merges
    calls of the function into one membership test (`_merged_lists`) then plans one sub-select, not one per call
    (ADR-1191: forty-nine calls of `linkedTasks` took the database 8 ms to plan as a union). It is asked with the
    reader and the calls and, for `Lists`, with a number for each of them as well: every member then stands behind the
    number of its call, in two columns."""

    @property
    def is_list(self) -> bool:
        return self.members is not None


_lock = threading.Lock()
_state: dict[str, dict[str, Any]] = {}


def _check_field(name: object, entry: object) -> None:
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or not isinstance(entry, QueryField):
        raise RegistryError("query_fields.py FIELDS must map field names to QueryField entries")
    if entry.kind not in FIELD_KINDS or not isinstance(entry.sql, str) or not entry.sql:
        raise RegistryError(f"query_fields.py FIELDS: {name} needs a kind and its expression")
    coded = entry.kind == CODE
    if coded != bool(entry.codes) or not all(CODE_RE.fullmatch(code) for code in entry.codes):
        raise RegistryError(f"query_fields.py FIELDS: {name} needs codes exactly as a code field")
    if entry.ranked and not coded:
        raise RegistryError(f"query_fields.py FIELDS: {name} is ranked but no code field")
    source = entry.derived
    if source is not None and not (
        isinstance(source, tuple)
        and len(source) == 2
        and all(isinstance(part, str) for part in source)
        and ALIAS_RE.fullmatch(source[0])
        and "%" not in source[1]
    ):
        raise RegistryError(f"query_fields.py FIELDS: {name} has a derived source out of form")
    if entry.order and (source is not None or not (entry.kind in (NUMBER, TIME, DAY) or entry.ranked)):
        raise RegistryError(f"query_fields.py FIELDS: {name} cannot order the list")
    if entry.group and (source is not None or entry.kind not in (ID, USER, CODE)):
        raise RegistryError(f"query_fields.py FIELDS: {name} cannot group a count")
    if not all(isinstance(alias, str) and NAME_RE.fullmatch(alias) for alias in entry.aliases):
        raise RegistryError(f"query_fields.py FIELDS: {name} has an alias out of form")


def _check_function(name: object, entry: object) -> None:
    if not isinstance(name, str) or FUNCTION_RE.fullmatch(name) is None or not isinstance(entry, QueryFunction):
        raise RegistryError("query_fields.py FUNCTIONS must map function names to QueryFunction entries")
    if entry.result not in FIELD_KINDS or (entry.value is None) == (entry.members is None):
        raise RegistryError(f"query_fields.py FUNCTIONS: {name} needs a result and either value or members")
    if entry.batch is not None and entry.members is None:
        raise RegistryError(f"query_fields.py FUNCTIONS: {name} has a batch but no members")
    if not set(entry.args) <= set(ARGUMENT_KINDS) or not 0 <= entry.optional <= len(entry.args) <= MAX_ARGS:
        raise RegistryError(f"query_fields.py FUNCTIONS: {name} has arguments out of form")
    if (CODE in entry.args) != bool(entry.codes):
        raise RegistryError(f"query_fields.py FUNCTIONS: {name} needs codes exactly with a code argument")


def configure(
    found: Mapping[str, QueryField] | None = None, functions: Mapping[str, QueryFunction] | None = None
) -> dict[str, QueryField]:
    """Set the fields and functions (None discovers `<area>/query_fields.py`, areas in sorted order) and return the
    fields. A name is one name of the language: no two fields share a name or an alias, and no two functions a name
    whatever its case (the clients read keywords, field and function names without case)."""
    known = dict(merge_mappings(QUERY_FIELDS) if found is None else found)
    calls = dict(merge_mappings(QUERY_FUNCTIONS) if functions is None else functions)
    for name, entry in known.items():
        _check_field(name, entry)
    for name, function in calls.items():
        _check_function(name, function)
    names = [*known, *(alias for entry in known.values() for alias in entry.aliases)]
    folded = [name.lower() for name in calls]
    if len(set(names)) != len(names) or len(set(folded)) != len(folded):
        raise RegistryError("query_fields.py: a field name, an alias or a function name is defined twice")
    sources = {entry.derived for entry in known.values() if entry.derived is not None}
    if len({alias for alias, _select in sources}) != len(sources):
        raise RegistryError("query_fields.py: the alias of a derived source names two sub-selects")
    with _lock:
        _state["fields"] = known
        _state["functions"] = calls
    return known


def registered() -> dict[str, QueryField]:
    """The registered fields by name. The app discovers them when it is built (`agent_hub.app.create_app`), so no
    request imports a module on the event loop; code that runs without an app discovers them on first use."""
    found = _state.get("fields")
    return cast(dict[str, QueryField], found) if found is not None else configure()


def functions() -> dict[str, QueryFunction]:
    """The registered functions by name (discovered with the fields)."""
    registered()
    return cast(dict[str, QueryFunction], _state["functions"])


def operators(entry: QueryField) -> list[str]:
    """The operators a field takes: every field equality and the question for an empty value; a number, a time, a day
    and a ranked code also the four comparisons; every field but a time and a day also lists (a day of a time is a
    range, not a value, and a day field takes the values of a time - the custom field of type date of a client
    neither)."""
    found = [EQ, NE]
    if entry.kind in (NUMBER, TIME, DAY) or entry.ranked:
        found += ORDERED
    if entry.kind not in (TIME, DAY):
        found += [IN, NOT_IN]
    return [*found, EMPTY, NOT_EMPTY]


def described() -> dict[str, Any]:
    """The registry in the form of the hub part of `contracts/query/fields.json` (module docstring)."""
    return {
        "fields": [
            {
                "name": name,
                "aliases": list(entry.aliases),
                "kind": entry.kind,
                "codes": list(entry.codes),
                "ranked": entry.ranked,
                "nullable": entry.nullable,
                "row": entry.row,
                "group": entry.group,
                "order": entry.order,
                "operators": operators(entry),
            }
            for name, entry in registered().items()
        ],
        "functions": [
            {
                "name": name,
                "list": entry.is_list,
                "result": entry.result,
                "args": list(entry.args),
                "optional": entry.optional,
                "codes": list(entry.codes),
                "reader": entry.reader,
            }
            for name, entry in functions().items()
        ],
    }


# --- the parsed tree ---


@dataclass(frozen=True)
class Day:
    """A calendar day of the reader."""

    day: date


@dataclass(frozen=True)
class Moment:
    """Now, moved by a duration."""

    duration: tuple[int, str]


@dataclass(frozen=True)
class Call:
    """A function with its parsed arguments."""

    name: str
    function: QueryFunction
    args: tuple[Any, ...]


@dataclass(frozen=True)
class Leaf:
    """One clause: a field, an operator and its operands (a list function instead of them after `in`)."""

    name: str
    field: QueryField
    op: str
    operands: tuple[Any, ...] = ()
    call: Call | None = None


@dataclass(frozen=True)
class Group:
    """`and` or `or` of its children."""

    op: str
    children: tuple[Any, ...]


@dataclass(frozen=True)
class Not:
    child: Any


@dataclass(frozen=True)
class Query:
    """A parsed `query_tree`: its condition (None: every task) and its order (empty: the order of the request)."""

    where: Leaf | Group | Not | None = None
    order: tuple[tuple[str, bool], ...] = ()
    """`(field, descending)` per order field."""

    @property
    def reads_reader(self) -> bool:
        """Whether a function of the tree resolves against the reader (ADR-906 section 8: none in a rule)."""
        return any(call.function.reader for call in _calls(self.where))


def _calls(node: Leaf | Group | Not | None) -> list[Call]:
    if node is None:
        return []
    if isinstance(node, Not):
        return _calls(node.child)
    if isinstance(node, Group):
        return [call for child in node.children for call in _calls(child)]
    found = [operand for operand in node.operands if isinstance(operand, Call)]
    outer = found if node.call is None else [node.call, *found]
    return [call for top in outer for call in _nested(top)]


def _nested(call: Call) -> list[Call]:
    """A function and the functions among its arguments (a person given as `currentUser`)."""
    return [call, *(inner for arg in call.args if isinstance(arg, Call) for inner in _nested(arg))]


@dataclass
class _Budget:
    """The clauses of one tree, counted against `MAX_LEAVES`."""

    leaves: int = 0


def _keys(node: object, pointer: str, *allowed: frozenset[str]) -> dict[str, Any]:
    """`node` as an object with exactly one of the key sets (`request_invalid` at the pointer otherwise)."""
    if not isinstance(node, dict) or frozenset(node) not in allowed:
        raise _invalid(pointer)
    return node


def _uuid(raw: object, pointer: str) -> UUID:
    try:
        found = UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        found = None
    if found is None or str(found) != raw:
        raise _invalid(pointer)
    return found


def _integer(raw: object, pointer: str, minimum: int = -NUMBER_MAX) -> int:
    if type(raw) is not int or not minimum <= raw <= NUMBER_MAX:
        raise _invalid(pointer)
    return raw


def _task(raw: object, pointer: str) -> TaskRef:
    if isinstance(raw, dict):
        return TaskRef(number=_integer(_keys(raw, pointer, frozenset({"number"}))["number"], f"{pointer}/number", 1))
    return TaskRef(id=_uuid(raw, pointer))


def _duration(raw: object, pointer: str) -> tuple[int, str]:
    found = days.parse_duration(raw) if isinstance(raw, str) else None
    if found is None:
        raise _invalid(pointer)
    return found


def _call(raw: dict[str, Any], pointer: str, *, as_list: bool, kind: str) -> Call:
    """A function of the tree: known, of the wanted form (one value or a list) and kind, its arguments in form."""
    entry = _keys(raw, pointer, frozenset({"fn", "args"}), frozenset({"fn"}))
    name, given = entry["fn"], entry.get("args", [])
    function = functions().get(name) if isinstance(name, str) else None
    if function is None or function.is_list != as_list or function.result != kind:
        raise _invalid(f"{pointer}/fn")
    if not isinstance(given, list) or not len(function.args) - function.optional <= len(given) <= len(function.args):
        raise _invalid(f"{pointer}/args")
    parsed: list[Any] = []
    for index, (item, wanted) in enumerate(zip(given, function.args, strict=False)):
        place = f"{pointer}/args/{index}"
        if wanted == DURATION:
            parsed.append(_duration(_keys(item, place, frozenset({"duration"}))["duration"], f"{place}/duration"))
        elif wanted == TASK:
            parsed.append(_task(item, place))
        elif wanted == USER:
            # a person: an ID, or a function that answers a person and is given no arguments (resolved for the
            # reader) - written like every function of a tree, `{fn}` or `{fn, args: []}`. No arguments, so a
            # function never nests deeper than this one step.
            if isinstance(item, dict):
                written = _keys(item, place, frozenset({"fn", "args"}), frozenset({"fn"}))
                if written.get("args", []) != []:
                    raise _invalid(f"{place}/args")
                parsed.append(_call(written, place, as_list=False, kind=USER))
            else:
                parsed.append(_uuid(item, place))
        elif isinstance(item, str) and item in function.codes:
            parsed.append(item)
        else:
            raise _invalid(place)
    return Call(name, function, tuple(parsed))


def _time(raw: object, pointer: str) -> Any:
    """A time value: a day, an instant, now moved by a duration, or a function of the reader's day."""
    if isinstance(raw, dict):
        if "fn" in raw:
            return _call(raw, pointer, as_list=False, kind=TIME)
        return Moment(_duration(_keys(raw, pointer, frozenset({"duration"}))["duration"], f"{pointer}/duration"))
    if isinstance(raw, str) and DAY_RE.fullmatch(raw):
        day = days.parse_day(raw)
        if day is None:
            raise _invalid(pointer)
        return Day(day)
    instant = days.parse_instant(raw) if isinstance(raw, str) else None
    if instant is None:
        # no text of the time form, no instant of the calendar, or one outside the years of a query's days
        raise _invalid(pointer)
    return instant


def _day(raw: object, pointer: str) -> Any:
    """A value of a day field: a time value that is no instant - a day field holds days (the client's custom field of
    type date takes no instant either)."""
    found = _time(raw, pointer)
    if isinstance(found, datetime):
        raise _invalid(pointer)
    return found


def _value(raw: object, entry: QueryField, pointer: str) -> Any:
    """One value of a clause for the field's kind (module docstring)."""
    if entry.kind in (TIME, DAY):
        return _time(raw, pointer) if entry.kind == TIME else _day(raw, pointer)
    if entry.kind == TASK:
        return _task(raw, pointer)
    if entry.kind == NUMBER:
        return _integer(raw, pointer)
    if entry.kind == CODE:
        if not isinstance(raw, str) or raw not in entry.codes:
            raise _invalid(pointer)
        return raw
    if entry.kind == USER and isinstance(raw, dict):
        return _call(raw, pointer, as_list=False, kind=USER)
    return _uuid(raw, pointer)


_COMPARE_KEYS = frozenset({"field", "op", "value"})
_LIST_KEYS = frozenset({"field", "op", "values"})
_CALL_KEYS = frozenset({"field", "op", "list"})
_EMPTY_KEYS = frozenset({"field", "op"})


def _leaf(node: dict[str, Any], pointer: str, budget: _Budget) -> Leaf:
    budget.leaves += 1
    if budget.leaves > MAX_LEAVES:
        raise _invalid(pointer)
    name = node["field"]
    entry = registered().get(name) if isinstance(name, str) else None
    if entry is None:
        raise _invalid(f"{pointer}/field")
    op = node["op"]
    if not isinstance(op, str) or op not in operators(entry):
        raise _invalid(f"{pointer}/op")
    keys = frozenset(node)
    if op in COMPARE and keys == _COMPARE_KEYS:
        return Leaf(name, entry, op, (_value(node["value"], entry, f"{pointer}/value"),))
    if op in (IN, NOT_IN) and keys == _LIST_KEYS:
        given = node["values"]
        if not isinstance(given, list) or not 1 <= len(given) <= MAX_VALUES:
            raise _invalid(f"{pointer}/values")
        return Leaf(
            name, entry, op, tuple(_value(item, entry, f"{pointer}/values/{index}") for index, item in enumerate(given))
        )
    if op in (IN, NOT_IN) and keys == _CALL_KEYS and isinstance(node["list"], dict):
        return Leaf(name, entry, op, call=_call(node["list"], f"{pointer}/list", as_list=True, kind=entry.kind))
    if op in (EMPTY, NOT_EMPTY) and keys == _EMPTY_KEYS:
        return Leaf(name, entry, op)
    raise _invalid(pointer)


def _node(node: object, pointer: str, depth: int, budget: _Budget) -> Leaf | Group | Not:
    if depth > MAX_DEPTH or not isinstance(node, dict):
        raise _invalid(pointer)
    for op in ("and", "or"):
        if frozenset(node) == {op}:
            children = node[op]
            if not isinstance(children, list) or not 1 <= len(children) <= MAX_LEAVES:
                raise _invalid(f"{pointer}/{op}")
            return Group(
                op,
                tuple(
                    _node(child, f"{pointer}/{op}/{index}", depth + 1, budget) for index, child in enumerate(children)
                ),
            )
    if frozenset(node) == {"not"}:
        return Not(_node(node["not"], f"{pointer}/not", depth + 1, budget))
    return _leaf(_keys(node, pointer, _COMPARE_KEYS, _LIST_KEYS, _CALL_KEYS, _EMPTY_KEYS), pointer, budget)


def _order(given: object, pointer: str) -> tuple[tuple[str, bool], ...]:
    if not isinstance(given, list) or not 1 <= len(given) <= MAX_ORDER:
        raise _invalid(pointer)
    found: list[tuple[str, bool]] = []
    for index, item in enumerate(given):
        place = f"{pointer}/{index}"
        entry = _keys(item, place, frozenset({"field", "dir"}))
        name = entry["field"]
        known = registered().get(name) if isinstance(name, str) else None
        if known is None or not known.order or name in [earlier for earlier, _desc in found]:
            raise _invalid(f"{place}/field")
        if entry["dir"] not in (ASC, DESC):
            raise _invalid(f"{place}/dir")
        found.append((name, entry["dir"] == DESC))
    return tuple(found)


def parse(text: str, pointer: str = "/query") -> Query:
    """The `query_tree` of the parameter's text (module docstring); every refusal names its place."""
    if len(text) > MAX_TEXT:
        raise _invalid(pointer)
    try:
        tree = json.loads(text)
    except (ValueError, RecursionError):
        raise _invalid(pointer) from None
    if not isinstance(tree, dict) or not set(tree) <= {"where", "order"}:
        raise _invalid(pointer)
    where = _node(tree["where"], f"{pointer}/where", 1, _Budget()) if "where" in tree else None
    return Query(where, _order(tree["order"], f"{pointer}/order") if "order" in tree else ())


@contextmanager
def bounded(connection: Connection, asked: bool) -> Iterator[None]:
    """The statements inside the block, each stopped by the database after `STATEMENT_TIMEOUT_MS` when the request
    names `query`, `tz` or `group` (`asked`): the bounds of a tree bound its text, not the work of its statement
    over the tasks of a workgroup, and the rate limit counts requests. A stopped one is `413 quota_exceeded` with
    `detail.quota` of the scope `query` (limit and used in milliseconds) - never a failure, and the connection goes
    back to the pool as after any refusal: the setting is local to the transaction, which the refusal rolls back.
    The bound is the database's bound of one statement: each statement of the block has its own time, so a request
    of several can take a multiple of it, and a statement that waits for a lock is stopped like one that works.

    The statements of the block run without JIT compilation (`jit` off, local to the transaction as well), those of a
    request without a query too: a tree with per-task sub-selects or a filter by the attention record passes
    `jit_above_cost`, and compiling its expressions took longer than the statement itself (ADR-1191: on the WM-10 scene
    of 40,001 tasks forty-nine `linkedTasks` beside `situation` took 200-550 ms and inside a nested group 1.3-3.8 s,
    without JIT 46-60 ms; at 100,000 tasks `state=failed` with `situation=merge` up to 401 ms, without JIT 34 ms), as
    `agent_hub.monitoring.capacity._no_jit` found for its reads."""
    if not asked:
        connection.execute("SELECT pg_catalog.set_config('jit', 'off', true)")
        yield
        return
    connection.execute(
        "SELECT pg_catalog.set_config('statement_timeout', %s, true), pg_catalog.set_config('jit', 'off', true)",
        (f"{STATEMENT_TIMEOUT_MS}ms",),
    )
    try:
        yield
    except psycopg.errors.QueryCanceled:
        quota = {"scope": "query", "limit": STATEMENT_TIMEOUT_MS, "used": STATEMENT_TIMEOUT_MS}
        raise HubError("quota_exceeded", detail={"quota": quota}) from None


# --- the condition over `hub.task t` ---


MILLISECOND = timedelta(milliseconds=1)


def _instant(operand: Any, reader: Reader) -> datetime:
    """The instant of an operand that is no day, in the resolution of the API (module docstring): its millisecond."""
    if isinstance(operand, Moment):
        found = days.shifted(reader.now, reader.zone, operand.duration)
    else:
        found = cast(datetime, _plain(operand, reader))
    return found.replace(microsecond=found.microsecond // 1000 * 1000)


def _time_sql(column: str, op: str, operand: Any, reader: Reader) -> tuple[str, list[Any]]:
    """A time against a day of the reader or against an instant: both are a range of stored instants - the day, or
    the millisecond of the instant (module docstring)."""
    if isinstance(operand, Day):
        first = days.day_start(operand.day, reader.zone)
        after = days.day_start(operand.day + timedelta(days=1), reader.zone)
    else:
        first = _instant(operand, reader)
        after = first + MILLISECOND
    if op == EQ:
        return f"{column} >= %s AND {column} < %s", [first, after]
    if op == NE:
        return f"{column} < %s OR {column} >= %s", [first, after]
    bound, sign = {LT: (first, "<"), LE: (after, "<"), GT: (after, ">="), GE: (first, ">=")}[op]
    return f"{column} {sign} %s", [bound]


def day_of(operand: Any, reader: Reader) -> date:
    """The calendar day an operand of a day field names for the reader: a day as it is, now moved by a duration and a
    function of the reader's day by the day of their instant in the request's time zone; an end
    (`QueryFunction.ends`) by the last day before its instant, the last day of the day or week it ends."""
    if isinstance(operand, Day):
        return operand.day
    found = _instant(operand, reader)
    if isinstance(operand, Call) and operand.function.ends:
        found -= MILLISECOND
    return found.astimezone(reader.zone).date()


_SIGNS = {EQ: "=", NE: "<>", LT: "<", LE: "<=", GT: ">", GE: ">="}


def _day_sql(column: str, op: str, operand: Any, reader: Reader) -> tuple[str, list[Any]]:
    """A day the task holds against the day an operand names (`day_of`): a plain comparison of two days. An end
    (`QueryFunction.ends`) is the first instant after its last day, so the days before it are those up to the last
    day (`<` is `<=`) and the days from it those after the last day (`>=` is `>`), as for a time."""
    if op in (LT, GE) and isinstance(operand, Call) and operand.function.ends:
        op = LE if op == LT else GT
    return f"{column} {_SIGNS[op]} %s", [day_of(operand, reader)]


def accepted_codes(entry: QueryField, op: str, named: Sequence[str]) -> list[str]:
    """The codes of the field a clause accepts: the named ones, the others, or those on one side of the named one."""
    if op in (EQ, IN):
        return [code for code in entry.codes if code in named]
    if op in (NE, NOT_IN):
        return [code for code in entry.codes if code not in named]
    at = entry.codes.index(named[0])
    keep: Callable[[int], bool] = {
        LT: lambda index: index < at,
        LE: lambda index: index <= at,
        GT: lambda index: index > at,
        GE: lambda index: index >= at,
    }[op]
    return [code for index, code in enumerate(entry.codes) if keep(index)]


def _any_code(entry: QueryField, codes: Sequence[str]) -> tuple[str, list[Any]]:
    """The tasks whose code is one of `codes`."""
    return f"{entry.sql} = ANY(%s::text[])", [list(codes)]


def _task_sql(refs: Sequence[TaskRef]) -> tuple[str, list[Any]]:
    """The tasks named by ID or by the number of a handle: one comparison with the IDs and one with the numbers,
    however many are named."""
    ids = [ref.id for ref in refs if ref.id is not None]
    numbers = [ref.number for ref in refs if ref.number is not None]
    parts = [*(["t.id = ANY(%s::uuid[])"] if ids else []), *(["t.number = ANY(%s::bigint[])"] if numbers else [])]
    return " OR ".join(parts), [*([ids] if ids else []), *([numbers] if numbers else [])]


def _plain(operand: Any, reader: Reader) -> Any:
    """The value of an operand that is no day and no duration: what a function answers the reader, else itself."""
    if isinstance(operand, Call):
        return cast(Callable[[Reader, tuple[Any, ...]], Any], operand.function.value)(reader, _given(operand, reader))
    return operand


def _given(call: Call, reader: Reader) -> tuple[Any, ...]:
    """The arguments a function is asked with: a function among them (a person given as `currentUser`) is resolved
    for the reader first, so a registered function only ever sees durations, tasks, codes and user IDs."""
    return tuple(_plain(arg, reader) for arg in call.args)


_CASTS = {ID: "uuid", USER: "uuid", NUMBER: "bigint"}


def _missing_sql(entry: QueryField, op: str) -> tuple[str, list[Any]]:
    """The tasks without a value of the field (`empty`) or with one (`not_empty`)."""
    return f"{entry.sql} IS {'' if op == EMPTY else 'NOT '}NULL", []


def _plain_sql(leaf: Leaf, reader: Reader) -> tuple[str, list[Any]]:
    """A clause over an ID, a person or a number."""
    entry = leaf.field
    values = [_plain(operand, reader) for operand in leaf.operands]
    if leaf.op in (IN, NOT_IN):
        sign = "= ANY" if leaf.op == IN else "<> ALL"
        return f"{entry.sql} {sign}(%s::{_CASTS[entry.kind]}[])", [values]
    return f"{entry.sql} {'<>' if leaf.op == NE else leaf.op} %s", values


def _members(leaf: Leaf, reader: Reader) -> tuple[str, list[Any]]:
    """The select of the members of a leaf's list function, without NULL: a NULL among the members is no member
    (`x NOT IN (…, NULL)` would be true for no row)."""
    call = cast(Call, leaf.call)
    members = cast(Callable[[Reader, tuple[Any, ...]], tuple[str, list[Any]]], call.function.members)
    return _listed(call.name, *members(reader, _given(call, reader)))


def _listed(name: str, sql: str, params: list[Any], *, numbered: bool = False) -> tuple[str, list[Any]]:
    """The select of a list function's sub-select, without NULL; refused when it refers to the task of the row.
    `numbered`: with the number of the call before each member (`QueryFunction.batch`)."""
    if ROW_RE.search(sql) is not None:
        raise RegistryError(f"query_fields.py FUNCTIONS: the list of {name} refers to the task of the row")
    columns = "n, member" if numbered else "member"
    return f"SELECT {columns} FROM ({sql}) AS listed({columns}) WHERE member IS NOT NULL", params


def _selects(leaves: list[Leaf], reader: Reader) -> list[tuple[str, list[Any]]]:
    """The selects of the members of `leaves`, each once: the calls of a function with a batch (`QueryFunction.batch`)
    as one select of all their distinct arguments, the others one select per call."""
    found: list[tuple[str, list[Any]]] = []
    batched: dict[str, tuple[QueryFunction, list[tuple[Any, ...]]]] = {}
    for leaf in leaves:
        call = cast(Call, leaf.call)
        if call.function.batch is None:
            found.append(_members(leaf, reader))
            continue
        given = _given(call, reader)
        calls = batched.setdefault(call.name, (call.function, []))[1]
        if given not in calls:
            calls.append(given)
    for name, (function, calls) in batched.items():
        batch = cast(Callable[[Reader, list[tuple[Any, ...]]], tuple[str, list[Any]]], function.batch)
        found.append(_listed(name, *batch(reader, calls)))
    unique: list[tuple[str, list[Any]]] = []
    for select in found:
        if select not in unique:
            unique.append(select)
    return unique


def _asked(leaf: Leaf, reader: Reader) -> _Asked:
    call = cast(Call, leaf.call)
    return call.name, call.function, _given(call, reader)


def lists_of(connection: Connection, query: Query | None, reader: Reader) -> Lists:
    """The lists of tasks of a query's `where`, each distinct call read once, all in one statement; no statement
    without one. The caller reads the tasks in the same snapshot."""
    calls: list[_Asked] = []
    for leaf in _leaves(query.where) if query is not None and query.where is not None else ():
        if leaf.call is not None and leaf.field.sql == Lists.TASK and _asked(leaf, reader) not in calls:
            calls.append(_asked(leaf, reader))
    found: list[tuple[str, list[Any]]] = []
    batched: dict[str, tuple[QueryFunction, list[tuple[Any, ...]], list[int]]] = {}
    for number, (name, function, given) in enumerate(calls):
        if function.batch is None:
            select = cast(Callable[[Reader, tuple[Any, ...]], tuple[str, list[Any]]], function.members)
            sql, params = _listed(name, *select(reader, given))
            found.append((f"SELECT %s::int, member FROM ({sql}) AS one", [number, *params]))
            continue
        _function, together, numbers = batched.setdefault(name, (function, [], []))
        together.append(given)
        numbers.append(number)
    for name, (function, together, numbers) in batched.items():
        batch = cast(Callable[..., tuple[str, list[Any]]], function.batch)
        found.append(_listed(name, *batch(reader, together, numbers), numbered=True))
    if not found:
        return Lists([], {})
    every = " UNION ALL ".join(f"({sql})" for sql, _params in found)
    rows = connection.execute(
        f"SELECT n, string_agg(uuid_send(member), %s::bytea) FROM ({every}) AS asked(n, member) GROUP BY n",
        [_LENGTH, *(value for _sql_text, params in found for value in params)],
        prepare=False,
        binary=True,
    )
    return Lists(calls, dict(rows.fetchall()))


def _among(column: str, leaves: list[Leaf], reader: Reader, *, inside: bool) -> tuple[str, list[Any]]:
    """Whether the value of `column` is a member of one of the lists of `leaves` (`inside`) or of none of them; not
    two-valued by itself for a missing value. Where the lists of tasks are read already (`Reader.lists`), their
    members stand in the clause."""
    if reader.lists is not None and column == Lists.TASK and len(leaves) == 1:
        return _member_sql((inside, reader.lists.of(_asked(leaves[0], reader))))
    unique = [_members(leaves[0], reader)] if len(leaves) == 1 else _selects(leaves, reader)
    listed = unique[0][0] if len(leaves) == 1 else " UNION ALL ".join(f"({sql})" for sql, _params in unique)
    values = [value for _sql_text, params in unique for value in params]
    return f"{column} {'IN' if inside else 'NOT IN'} ({listed})", values


_Membership = tuple[bool, Members]
"""A condition over the task's ID alone: it is one of the members (True) or none of them (False)."""


def _member_sql(membership: _Membership) -> tuple[str, list[Any]]:
    inside, members = membership
    return f"{Lists.TASK} {'= ANY' if inside else '<> ALL'}(%s::uuid[])", [members]


def _membership(node: Leaf | Group | Not, reader: Reader) -> _Membership | None:
    """What `node` asks of the task's ID when it holds nothing but lists read already (`Reader.lists`), as one
    membership; None for every other node. The hub decides `x IN (A) AND x IN (B)` by the members both have, so the
    database gets those instead of both lists (ADR-1191: twenty-four pairs of two lists of 1,000 tasks each took up to
    139 ms, most of it to send and hash 96,000 IDs)."""
    if isinstance(node, Leaf):
        if reader.lists is None or node.call is None or node.field.sql != Lists.TASK:
            return None
        return node.op == IN, reader.lists.of(_asked(node, reader))
    if isinstance(node, Not):
        found = _membership(node.child, reader)
        return None if found is None else (not found[0], found[1])
    parts: list[_Membership] = []
    for child in node.children:
        part = _membership(child, reader)
        if part is None:
            return None
        parts.append(part)
    return _together(node.op, parts)


def _together(op: str, parts: list[_Membership]) -> _Membership:
    """The memberships of `parts`, joined by `op`, as one. Under `or`: in A or in B is in their union, in none of A or
    in none of B is in none of the members both have, and in A or in none of B is in none of B without A. `and` is the
    `or` of the opposites, negated. Lists that are only put together keep their bytes, no ID of them is read."""
    if op == "and":
        inside, members = _together("or", [(not one, listed) for one, listed in parts])
        return not inside, members
    listed_in = [members for inside, members in parts if inside]
    listed_out = [members for inside, members in parts if not inside]
    if not listed_out:
        return True, union(listed_in)
    if not listed_in and len(listed_out) == 1:
        return False, listed_out[0]
    left = frozenset.intersection(*(members.ids for members in listed_out))
    return False, Members(_LENGTH.join(sorted(left.difference(*(members.ids for members in listed_in)))))


def union(lists: list[Members]) -> Members:
    """The members of any of `lists`; one of several lists may stand in it more than once."""
    found = [elements for elements in dict.fromkeys(members.elements for members in lists) if elements]
    return Members(_LENGTH.join(found))


def _merged_lists(node: Group, reader: Reader) -> tuple[list[tuple[str, list[Any]]], list[Leaf | Group | Not]]:
    """The list functions of a group that one membership test can check together - `in` under `or`, `not in` under
    `and`, of the same field: `x IN (A) OR x IN (B)` is `x IN (A UNION ALL B)` and `x NOT IN (A) AND x NOT IN (B)` is
    `x NOT IN (A UNION ALL B)` (no member is NULL, `_members`). Each merged test is one hashed sub-select of the
    statement instead of one per clause (ADR-1191: fifty `linkedTasks` of distinct tasks over 40,000 tasks took up
    to 193 ms as fifty tests); the calls of a function with a batch are one select of the union (`_selects`). The
    other children as they are. The lists of tasks read already (`Reader.lists`) are one membership, whatever joins
    them (`_membership`)."""
    wanted = IN if node.op == "or" else NOT_IN
    merged: dict[str, list[Leaf]] = {}
    rest: list[Leaf | Group | Not] = []
    known: list[_Membership] = []
    for child in node.children:
        membership = _membership(child, reader)
        if membership is not None:
            known.append(membership)
        elif isinstance(child, Leaf) and child.call is not None and child.op == wanted:
            merged.setdefault(child.field.sql, []).append(child)
        else:
            rest.append(child)
    parts: list[tuple[str, list[Any]]] = []
    if known:
        test, values = _member_sql(_together(node.op, known))
        parts.append((f"COALESCE(({test}), FALSE)", values))
    for column, leaves in merged.items():
        if len(leaves) == 1:
            rest.append(leaves[0])
            continue
        test, values = _among(column, leaves, reader, inside=wanted == IN)
        parts.append((f"COALESCE(({test}), FALSE)", values))
    return parts, rest


def _lists_of(child: Leaf | Group | Not, op: str) -> list[Leaf]:
    """The list functions of one field that decide alone whether `child`, an `and` inside an `or` (`op`), can be true:
    a clause `in` of its own, or a nested group of nothing but such clauses; none without. For an `or` inside an `and`
    the same with `not in`, which decide alone that it is true."""
    wanted, inner = (IN, "and") if op == "or" else (NOT_IN, "or")
    if not isinstance(child, Group) or child.op != inner or len(child.children) < 2:
        return []
    for part in child.children:
        found = part.children if isinstance(part, Group) and part.op == op else (part,)
        lists = [leaf for leaf in found if isinstance(leaf, Leaf) and leaf.call is not None and leaf.op == wanted]
        if len(lists) == len(found) and len({leaf.field.sql for leaf in lists}) == 1:
            return lists
    return []


def _deciding(child: Leaf | Group | Not, op: str, reader: Reader) -> Members | None:
    """As `_lists_of`, for the lists of tasks read already: the members the task has to be one of for `child`, an `and`
    inside an `or` (`op`), to be true; for an `or` inside an `and` those it has to be one of for `child` to be false."""
    if not isinstance(child, Group) or child.op != ("and" if op == "or" else "or"):
        return None
    known = [found for part in child.children if (found := _membership(part, reader)) is not None]
    if not known:
        return None
    inside, members = _together(child.op, known)
    return members if inside == (op == "or") else None


def _guarded_lists(
    op: str, children: list[Leaf | Group | Not], reader: Reader
) -> tuple[list[tuple[str, list[Any]]], list[Leaf | Group | Not]]:
    """The pairs of a list function and other clauses in a group (`op`), behind one membership test of all their
    lists: `(x IN (A) AND a) OR (x IN (B) AND b)` is `x IN (A UNION ALL B) AND (...)`, and `(x NOT IN (A) OR a) AND
    (x NOT IN (B) OR b)` is `x NOT IN (A UNION ALL B) OR (...)`. A task in none of the lists is then decided by one
    test instead of one per pair (ADR-1191: twenty-four pairs over 40,000 tasks took up to 101 ms). The other children
    as they are."""
    pairs: dict[str, list[tuple[Leaf | Group | Not, list[Leaf]]]] = {}
    known: list[tuple[Leaf | Group | Not, Members]] = []
    rest: list[Leaf | Group | Not] = []
    for child in children:
        members = _deciding(child, op, reader)
        lists = _lists_of(child, op) if members is None else []
        if members is not None:
            known.append((child, members))
        elif lists and (reader.lists is None or lists[0].field.sql != Lists.TASK):
            pairs.setdefault(lists[0].field.sql, []).append((child, lists))
        else:
            rest.append(child)
    guards: list[tuple[list[Leaf | Group | Not], Callable[[], tuple[str, list[Any]]]]] = []
    if known:
        every_member = [members for _child, members in known]
        guards.append(([child for child, _members_of in known], lambda: _member_sql((op == "or", union(every_member)))))
    for column, found in pairs.items():
        leaves = [leaf for _child, lists in found for leaf in lists]
        guards.append(([child for child, _lists in found], partial(_among, column, leaves, reader, inside=op == "or")))
    parts: list[tuple[str, list[Any]]] = []
    for guarded, membership in guards:
        checks: list[tuple[str, list[Any]]] = []
        for child in guarded:
            check = _sql(child, reader)
            if check not in checks:
                checks.append(check)
        if len(checks) == 1:
            parts += checks
            continue
        test, values = membership()
        every = f" {op.upper()} ".join(sql for sql, _params in checks)
        values = [*values, *(value for _sql_text, params in checks for value in params)]
        parts.append((f"(COALESCE(({test}), FALSE) {'AND' if op == 'or' else 'OR'} ({every}))", values))
    return parts, rest


def _leaf_sql(leaf: Leaf, reader: Reader) -> tuple[str, list[Any]]:
    entry = leaf.field
    if leaf.op in (EMPTY, NOT_EMPTY):
        return _missing_sql(entry, leaf.op)
    if leaf.call is not None:
        return _among(entry.sql, [leaf], reader, inside=leaf.op == IN)
    if entry.kind == CODE:
        return _any_code(entry, accepted_codes(entry, leaf.op, cast(Sequence[str], leaf.operands)))
    if entry.kind == TASK:
        sql, params = _task_sql(cast(Sequence[TaskRef], leaf.operands))
        return (f"NOT ({sql})" if leaf.op in (NE, NOT_IN) else sql), params
    if entry.kind in (TIME, DAY):
        compared = _time_sql if entry.kind == TIME else _day_sql
        return compared(entry.sql, leaf.op, leaf.operands[0], reader)
    return _plain_sql(leaf, reader)


def _sql(node: Leaf | Group | Not, reader: Reader) -> tuple[str, list[Any]]:
    if isinstance(node, Leaf):
        sql, params = _leaf_sql(node, reader)
        # two-valued (module docstring): a clause over a missing value is false, never unknown
        return f"COALESCE(({sql}), FALSE)", params
    if isinstance(node, Not):
        sql, params = _sql(node.child, reader)
        return f"NOT {sql}", params
    # `and` and `or` are idempotent: a clause the group already holds (the same SQL with the same values) is checked
    # once, so a tree of copies costs the database one clause per task, not one per copy (ADR-1191: the counters of a
    # tree of fifty copies over a large workgroup took up to 1 s)
    merged, rest = _merged_lists(node, reader)
    guarded, rest = _guarded_lists(node.op, rest, reader)
    parts: list[tuple[str, list[Any]]] = []
    for part in [*(_sql(child, reader) for child in rest), *merged, *guarded]:
        if part not in parts:
            parts.append(part)
    if len(parts) == 1:
        return parts[0]
    if reader.lists is not None:
        # the database checks the parts of a group in their order and stops at the first that decides: a comparison of
        # another column of the task before a look into the members of a list
        parts.sort(key=lambda part: Lists.TASK in part[0])
    joined = f" {node.op.upper()} ".join(sql for sql, _params in parts)
    return f"({joined})", [value for _sql_text, params in parts for value in params]


def _leaves(node: Leaf | Group | Not) -> list[Leaf]:
    if isinstance(node, Leaf):
        return [node]
    if isinstance(node, Not):
        return _leaves(node.child)
    return [leaf for child in node.children for leaf in _leaves(child)]


def condition(query: Query | None, reader: Reader) -> tuple[list[str], list[Any]]:
    """The conditions over `hub.task t` (with their parameters) of a query's `where` for the reader; none without.

    The clauses of a tree that read a derived value (`QueryField.derived`) are evaluated inside a sub-select per task
    that joins each derived source once: the clauses then compare columns, so fifty clauses over the situation of a
    task read its attention record once, not fifty times. The other clauses stay outside it (`_hoisted`)."""
    if query is None or query.where is None:
        return [], []
    sql, params = _hoisted(query.where, reader)
    return [sql], params


def _hoisted(node: Leaf | Group | Not, reader: Reader, joined: frozenset[str] = frozenset()) -> tuple[str, list[Any]]:
    """The condition of `node` with every clause that reads no derived value outside the sub-select per task, at
    every level of the tree: a list function among them (`linkedTasks`) is then one hashed sub-select of the
    statement, not one inside the sub-select per task (ADR-1191: an `or` of `linkedTasks` and `situation` over
    40,000 tasks took 265 ms that way, each alone 10-51 ms - also under `not` or in a nested group).

    Per group the children that read no derived value are one group, written by `_sql`, so its list functions are
    merged (`_merged_lists`) and its copies checked once; the children that read only derived values are one
    sub-select that joins each source once; a child that reads both is split again the same way. `not` keeps its
    child's split. Every part is two-valued (`_sql`), so the parts combine with the group's operator as its children
    did. A clause over a source the statement joins itself (`joined`, the aliases of `joined_condition`) counts as
    plain."""
    if not _reads_derived(node, joined):
        return _sql(node, reader)
    if isinstance(node, Leaf) or not _reads_plain(node, joined):
        return _with_sources(node, reader, joined)
    if isinstance(node, Not):
        sql, params = _hoisted(node.child, reader, joined)
        return f"NOT {sql}", params
    plain = [child for child in node.children if not _reads_derived(child, joined)]
    derived = [child for child in node.children if not _reads_plain(child, joined)]
    mixed = [child for child in node.children if _reads_derived(child, joined) and _reads_plain(child, joined)]
    found = [
        *([_sql(Group(node.op, tuple(plain)), reader)] if plain else []),
        *([_with_sources(Group(node.op, tuple(derived)), reader, joined)] if derived else []),
        *(_hoisted(child, reader, joined) for child in mixed),
    ]
    parts: list[tuple[str, list[Any]]] = []
    for part in found:
        if part not in parts:
            parts.append(part)
    if len(parts) == 1:
        return parts[0]
    combined = f" {node.op.upper()} ".join(sql for sql, _params in parts)
    return f"({combined})", [value for _sql_text, params in parts for value in params]


def _sources(node: Leaf | Group | Not, joined: frozenset[str] = frozenset()) -> dict[str, str]:
    """The derived sources of the clauses of `node`, each once, but those the statement joins itself (`joined`)."""
    found = {leaf.field.derived for leaf in _leaves(node) if leaf.field.derived is not None}
    return dict(sorted(source for source in found if source[0] not in joined))


def _reads_derived(node: Leaf | Group | Not, joined: frozenset[str] = frozenset()) -> bool:
    return bool(_sources(node, joined))


def _reads_plain(node: Leaf | Group | Not, joined: frozenset[str] = frozenset()) -> bool:
    return any(leaf.field.derived is None or leaf.field.derived[0] in joined for leaf in _leaves(node))


def _with_sources(
    node: Leaf | Group | Not, reader: Reader, joined: frozenset[str] = frozenset()
) -> tuple[str, list[Any]]:
    """The condition of `node` inside one sub-select per task that joins each derived source of its clauses once
    (those the statement joins itself it reads from the statement)."""
    sql, params = _sql(node, reader)
    joins = " ".join(
        f"LEFT JOIN LATERAL ({select}) {alias} ON TRUE" for alias, select in _sources(node, joined).items()
    )
    return f"(SELECT {sql} FROM (SELECT 1) one {joins})", params


def joined_condition(
    query: Query | None, reader: Reader, provided: Mapping[str, str]
) -> tuple[list[str], list[Any], list[str]]:
    """The condition of a query's `where` as `condition` answers it, for a statement that holds some derived sources
    in its own joins: `provided` maps the alias of such a source to a select over the statement's columns. Its clauses
    compare the statement's columns like a plain clause, and the joins (`CROSS JOIN LATERAL (...) alias`, without
    parameters, one per provided source the tree reads) follow the statement's own joins; every other derived source is
    read by a sub-select per task as `condition` does. The counters join the attention record of each task anyway, so
    `situation` and `overview` cost them no sub-select per task (ADR-1191: on the WM-10 scene of 40,001 tasks fifty
    `situation` clauses took 26 ms with the sub-select and 10.5 ms from the statement's own join). None without a
    `where`."""
    if query is None or query.where is None:
        return [], [], []
    joined = frozenset(provided)
    # flat, so that the lists of nested groups and under `not` are checked together as well
    sql, params = _hoisted(_flat(query.where) if joined else query.where, reader, joined)
    used = {leaf.field.derived[0] for leaf in _leaves(query.where) if leaf.field.derived is not None} & joined
    return [sql], params, [f"CROSS JOIN LATERAL ({provided[alias]}) {alias}" for alias in sorted(used)]


_Way = tuple[tuple[Leaf | Group | Not, ...], tuple[Leaf | Group | Not, ...]]
"""One way to match a tree: what it asks of the provided sources and what it asks of the rest, each all of its parts."""
MAX_WAYS = 8
"""The most ways two parts of an `and` are combined to: every way is one more check of each task."""


@dataclass(frozen=True)
class Required:
    """What a query's `where` requires of a task (`required_of`): a task that matches the tree does so in one of its
    ways, each of which asks something of the provided sources, of the rest of the task, or of both. Every condition
    has its parameters; those over the provided sources read their columns alone."""

    records: tuple[str, list[Any]]
    """What the ways that ask something of the provided sources ask of them, any of these."""
    beside: tuple[str, list[Any]] | None
    """The ways that ask nothing of the provided sources; None without one."""
    named: Members | None
    """The tasks `beside` names when it asks for nothing but to be one of them; None else."""
    alone: tuple[str, list[Any]] | None
    """The ways that ask nothing but the provided sources; None without one."""
    rest: tuple[str, list[Any]] | None
    """What the ways ask of the rest, any of these, without those of `alone`; None when nothing is asked."""


def _widest(ways: list[_Way]) -> list[_Way]:
    """`ways` without those that ask all another one asks, and more: whoever matches in such a way matches in both."""
    asked = [(frozenset(records), frozenset(rest)) for records, rest in ways]
    found: dict[tuple[frozenset[Any], frozenset[Any]], _Way] = {}
    for (records, rest), way in zip(asked, ways, strict=True):
        if not any(r <= records and o <= rest and (r, o) != (records, rest) for r, o in asked):
            found.setdefault((records, rest), way)
    return list(found.values())


def _flat(node: Leaf | Group | Not, holds: bool = True) -> Leaf | Group | Not:
    """The tree that is true where `node` is true (`holds`) or false, with `not` at single clauses only, no group of one
    child and no group inside one of the same operator: the list functions `_merged_lists` can check together then stand
    in one group. Every node is two-valued, so a `not` turns `and` into `or`. A list under `not` becomes the opposite
    list where the field always has a value; without a value both are false."""
    if isinstance(node, Not):
        return _flat(node.child, not holds)
    if isinstance(node, Leaf):
        if holds:
            return node
        if node.call is not None and not node.field.nullable:
            return replace(node, op=NOT_IN if node.op == IN else IN)
        return Not(node)
    op = node.op if holds else ("or" if node.op == "and" else "and")
    children: list[Leaf | Group | Not] = []
    for child in node.children:
        found = _flat(child, holds)
        children += found.children if isinstance(found, Group) and found.op == op else (found,)
    return children[0] if len(children) == 1 else Group(op, tuple(children))


def _asks(node: Leaf | Group | Not, provided: frozenset[str]) -> set[bool]:
    """Whether the clauses of `node` read the provided sources: True, False or both."""
    return {leaf.field.derived is not None and leaf.field.derived[0] in provided for leaf in _leaves(node)}


def _parts(node: Leaf | Group | Not, provided: frozenset[str]) -> list[list[_Way]]:
    """What must all be so for `node`, a tree of `_flat`, to be true, each as its ways (`_ways`). The alternatives that
    ask the provided sources alone are one way, and so are those that ask the rest alone: as one group each, their list
    functions stay one membership test also where the way is combined with another part."""
    asks = _asks(node, provided)
    if len(asks) == 1:
        return [[((node,), ()) if asks == {True} else ((), (node,))]]
    group = cast(Group, node)  # a clause asks one of the two
    if group.op == "and":
        return [part for child in group.children for part in _parts(child, provided)]
    alike = [[child for child in group.children if _asks(child, provided) == {kind}] for kind in (True, False)]
    mixed = [child for child in group.children if len(_asks(child, provided)) == 2]
    alternatives = [*(Group("or", tuple(found)) for found in alike if found), *mixed]
    return [_widest([way for child in alternatives for way in _ways(child, provided)])]


def _ways(node: Leaf | Group | Not, provided: frozenset[str]) -> list[_Way]:
    """The ways in which `node`, a tree of `_flat`, is true: its `_parts` combined, the ones of few ways first, up to
    `MAX_WAYS` ways. A part beyond is left out: the ways then ask less than the tree, never more."""
    found: list[_Way] = [((), ())]
    for part in sorted(_parts(node, provided), key=len):
        if min(len(found), len(part)) == 1 or len(found) * len(part) <= MAX_WAYS:
            found = _widest([((*records, *more), (*rest, *others)) for records, rest in found for more, others in part])
    return found


def _listed_only(node: Leaf | Group | Not, reader: Reader) -> Leaf | Group | Not:
    """What `node`, a tree of `_flat`, asks at least: two or more pairs of a list function and other clauses joined
    with `or` (`_lists_of`) ask that the task is in one of the lists. That is one membership test, where the pairs are
    a sub-select each, which the database plans once more in every statement that holds them. Of lists read already
    (`Reader.lists`) every one of a pair is asked for: together they are one membership still (`_membership`)."""
    if not isinstance(node, Group):
        return node
    children = [_listed_only(child, reader) for child in node.children]
    if node.op == "or":
        lists = [_lists_of(child, node.op) for child in children]
        columns = [found[0].field.sql for found in lists if found]
        children = [
            _lists_asked(child, found, reader) if found and columns.count(found[0].field.sql) > 1 else child
            for child, found in zip(children, lists, strict=True)
        ]
    return _flat(Group(node.op, tuple(children)))


def _lists_asked(child: Leaf | Group | Not, lists: list[Leaf], reader: Reader) -> Group:
    """What `child`, an `and` whose `lists` decide alone (`_lists_of`), asks of the lists a task is in."""
    if isinstance(child, Group) and _deciding(child, "or", reader) is not None:
        return Group("and", tuple(part for part in child.children if _membership(part, reader) is not None))
    return Group("or", tuple(lists))


def required_of(query: Query | None, reader: Reader, provided: Mapping[str, str]) -> Required | None:
    """What a query's `where` requires of the `provided` sources (`joined_condition`) and of the rest of a task, so that
    a statement can leave out most tasks before it reads those sources of each. None when it asks nothing of them."""
    if query is None or query.where is None:
        return None
    joined = frozenset(provided)
    ways = _ways(_flat(query.where), joined)

    def node_of(asked: list[tuple[Leaf | Group | Not, ...]], least: bool) -> Leaf | Group | Not:
        found = _flat(Group("or", tuple(Group("and", parts) for parts in asked)))
        return _listed_only(found, reader) if least else found

    def any_of(asked: list[tuple[Leaf | Group | Not, ...]], least: bool = False) -> tuple[str, list[Any]] | None:
        return _hoisted(node_of(asked, least), reader, joined) if asked else None

    records = any_of([records for records, _rest in ways if records])
    if records is None or ((), ()) in ways:  # a way of parts that were all left out asks nothing
        return None
    others = [rest for records, rest in ways if not records]
    # with its lists read already the whole of a way costs no sub-select, and leaves out more tasks than its lists alone
    least = reader.lists is None
    membership = _membership(node_of(others, True), reader) if others else None
    return Required(
        records,
        beside=any_of(others, least=least),
        named=membership[1] if membership is not None and membership[0] else None,
        alone=any_of([records for records, rest in ways if not rest]),
        rest=any_of([rest for _records, rest in ways if rest], least=least),
    )


# --- the order of the list by hub fields ---


def _rank_sql(entry: QueryField) -> str:
    cases = " ".join(f"WHEN '{code}' THEN {index}" for index, code in enumerate(entry.codes))
    return f"(CASE {entry.sql} {cases} END)"


def _order_keys(order: Sequence[tuple[str, bool]]) -> list[tuple[str, bool, str]]:
    """`(expression, descending, form)` per key of the order: a field that can be empty first orders the tasks with
    a value before those without, in either direction; the task ID, descending, ends every order."""
    keys: list[tuple[str, bool, str]] = []
    for name, descending in order:
        entry = registered()[name]
        if entry.nullable:
            keys.append((f"({entry.sql} IS NULL)", False, "flag"))
        if entry.kind == TIME:
            # in the resolution of the API: within one millisecond the task ID orders, as a client orders its rows
            keys.append((f"date_trunc('milliseconds', {entry.sql})", descending, "time"))
        elif entry.kind == DAY:
            keys.append((entry.sql, descending, "day"))
        else:
            keys.append((_rank_sql(entry) if entry.kind == CODE else entry.sql, descending, "number"))
    return keys


def _signature(order: Sequence[tuple[str, bool]]) -> str:
    """The mark of an order in its cursors: short, so that a cursor fits the cursor form of the API (`q_before`)."""
    text = ",".join(f"{name}:{DESC if descending else ASC}" for name, descending in order)
    return hashlib.sha256(text.encode()).hexdigest()[:8]


CURSOR_KEYS = frozenset({"id", "k", "o"})
CURSOR_MAX = 256
"""The bound of a cursor's text (`contracts/common.json#/$defs/q_before`): the cursor of the longest order - three
keys, each with its flag - is shorter, and a text of this length cannot nest deeper than the JSON reader goes."""


def _cursor_value(value: Any) -> Any:
    """A key value in a cursor: a time as microseconds since the epoch, a day as its ordinal, the rest as it is."""
    if isinstance(value, datetime):
        return (value - EPOCH) // timedelta(microseconds=1)
    if isinstance(value, date):
        return value.toordinal()
    return value


def _encode_cursor(order: Sequence[tuple[str, bool]], values: Sequence[Any], task: UUID) -> str:
    found = [_cursor_value(value) for value in values]
    return b64u_encode(canonical({"id": str(task), "k": found, "o": _signature(order)}))


def _cursor_parts(data: object, forms: Sequence[str]) -> tuple[list[Any], UUID]:
    """The key values and the ID of a decoded cursor whose shape is checked before anything of it is used: an object
    of exactly the keys `id`, `k` and `o`; `id` a text that is an ID, `o` a text, `k` a list of
    one value per key of the order, each of the JSON type its key has - a flag is a boolean, a number or a time an
    integer or null. Anything else is a `ValueError`."""
    if type(data) is not dict or set(data) != CURSOR_KEYS:
        raise ValueError("not the object of a cursor")
    task, given, mark = data["id"], data["k"], data["o"]
    if type(task) is not str or type(mark) is not str or type(given) is not list or len(given) != len(forms):
        raise ValueError("not the parts of a cursor of this order")
    values: list[Any] = []
    for value, form in zip(given, forms, strict=True):
        if form == "flag":
            if type(value) is not bool:
                raise ValueError("not a flag")
            values.append(value)
        elif value is None:
            values.append(None)
        elif type(value) is not int:
            raise ValueError("not a number")
        elif form == "time":
            # a time out of the range of the calendar is an `OverflowError`
            values.append(EPOCH + timedelta(microseconds=value))
        elif form == "day":
            # an ordinal outside the calendar is a `ValueError` (below 1) or an `OverflowError`
            values.append(date.fromordinal(value))
        else:
            values.append(value)
    # a text that is no ID is a `ValueError`; an ID in another writing does not survive the comparison of the caller
    return values, UUID(task)


def _decode_cursor(text: str, order: Sequence[tuple[str, bool]], forms: Sequence[str]) -> tuple[list[Any], UUID]:
    """The key values and the ID of a cursor of this order; anything else is `400 request_invalid` at `/before`:
    a text over the bound of a cursor or outside base64url, bytes that are no JSON, a value of another shape
    (`_cursor_parts`), and a text that is not the hub's own writing of its values with the mark of this order - a
    cursor of another order, or the same values written another way. A cursor is not signed: a text in the hub's
    writing with the mark of the order is taken whoever wrote it, and all it does is name the position the list is
    paged from - the rows are still those the request selects and the caller may read."""
    try:
        if len(text) > CURSOR_MAX:
            raise ValueError("longer than a cursor")
        values, task = _cursor_parts(json.loads(b64u_decode(text)), forms)
        # written again with the mark of this order: a cursor of another order, or one in another writing, differs
        if _encode_cursor(order, values, task) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, OverflowError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return values, task


def _after(keys: Sequence[tuple[str, bool, str]], values: Sequence[Any], task: UUID) -> tuple[str, list[Any]]:
    """The rows after a cursor in the order of `keys`, then the ID descending: per key the rows equal in every earlier
    key and beyond the cursor in this one."""
    steps = [*((sql, descending, value) for (sql, descending, _form), value in zip(keys, values, strict=True))]
    steps.append(("t.id", True, task))
    parts: list[str] = []
    params: list[Any] = []
    for index, (sql, descending, value) in enumerate(steps):
        same = [f"{earlier} IS NOT DISTINCT FROM %s" for earlier, _desc, _value in steps[:index]]
        parts.append("(" + " AND ".join([*same, f"{sql} {'<' if descending else '>'} %s"]) + ")")
        params += [*(earlier for _sql, _desc, earlier in steps[:index]), value]
    return "(" + " OR ".join(parts) + ")", params


def ordered_page(
    connection: Connection,
    clauses: list[str],
    params: list[Any],
    order: Sequence[tuple[str, bool]],
    *,
    before: str | None,
    limit: int,
) -> dict[str, Any]:
    """One page of the task list in the order of a query (`ORDER BY`): each field ascending or descending, a task
    without a value after those with one, then the task ID descending; the cursor names the order it belongs to."""
    keys = _order_keys(order)
    if before is not None:
        values, task = _decode_cursor(before, order, [form for _sql, _desc, form in keys])
        sql, more = _after(keys, values, task)
        clauses, params = [*clauses, sql], [*params, *more]
    ordering = ", ".join(f"{sql} {'DESC' if descending else 'ASC'}" for sql, descending, _form in keys)
    picked = ", ".join(sql for sql, _desc, _form in keys)
    found = connection.execute(
        f"SELECT {rows.TASK_COLUMNS}, {picked} FROM hub.task t WHERE {' AND '.join(clauses)}"
        f" ORDER BY {ordering}, t.id DESC LIMIT %s",
        [*params, limit + 1],
    ).fetchall()
    width = len(keys)
    page = found[:limit]
    last = page[-1] if len(found) > limit else None
    return {
        "tasks": with_attention(connection, [rows.task_row_json(row[:-width]) for row in page]),
        "next_before": None if last is None else _encode_cursor(order, last[-width:], last[0]),
    }


# --- the count of a result per value of a hub field ---


def group_field(name: str, pointer: str = "/group") -> str:
    """The name of a field a result is counted by (`400 request_invalid` with the pointer otherwise)."""
    entry = registered().get(name)
    if entry is None or not entry.group:
        raise _invalid(pointer)
    return name


def group_sql(name: str) -> str:
    """The expression over `hub.task t` of the value a result is counted by, as a text (an ID or a code)."""
    return f"({registered()[name].sql})::text"


def groups(name: str, found: Sequence[tuple[str | None, int]]) -> dict[str, Any]:
    """`groups` of the counters from the counted values in their order - the largest count first, then the value, a
    task without a value under null -: at most `GROUPS_MAX` values, `complete` false when there are more."""
    return {
        "field": name,
        "values": [{"value": value, "count": count} for value, count in found[:GROUPS_MAX]],
        "complete": len(found) <= GROUPS_MAX,
    }
