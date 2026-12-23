"""Issue types, the hierarchy of tasks and the keys of a topic in the agent tool (ADR-906 section 2; work package
WM-03): `type list`, `type save`, `type archive`, `type unarchive`, `topic types`, `topic key`, `topic keys-start`,
`task hierarchy`, `task children` and `task key`.

Every command belongs to work management and asks the hub's switch first (`agent_platform.work`). The hub holds IDs,
codes and numbers; the name of an own type (`type.profile`) and the key prefix of a topic (`topic.key`) are sealed by
this tool, which checks their form, and opened by it for the answers.

- **`type list`** answers the built-in types, the own types of the organization with their names (`names_locked`: the
  newest name cannot be opened here) and the closed lists of icon codes and colour names; **`type save`** creates an
  own type (`--level`, `--icon`, `--color`, `--name`) or changes the icon, colour or name of `--type`; **`type
  archive`** and **`type unarchive`** (admins).
- **`topic types`** answers the types a topic offers; with `--offer` it writes the full list: comma-separated built-in
  codes and own types (by ID or name), a leading `-` hides one (admins). The answer names the list's `version`;
  `--expected-version` names the one you read, and a write over a newer one is the hub's `version_conflict` (409,
  `detail.expected` the stored version) and writes nothing; without it the tool reads the version right before the
  write.
- **`topic key`** answers the topic's prefix, its former prefixes and whether its keys were started; with `--set` it
  seals a new prefix: an upper-case letter and up to nine upper-case letters or digits, held by no other topic of the
  organization as its prefix or a former one; the old prefix becomes a former one, so old keys keep resolving.
- **`topic keys-start`** starts the keys of a topic (admins). With `--adopt <field>` it adopts an existing number
  list (ADR-455 section 2): it reads the field's values of the topic's tasks in the workgroups the caller reads and
  parses `<prefix>-<number>`; without `--apply` it answers what it would do (`dry_run`), always with the notice that
  tasks of workgroups the caller does not read are not among them and are numbered after the adopted ones. A value
  that does not parse, or a number two tasks hold, ends the command with `adopt_invalid` naming the tasks.
- **`task hierarchy`** writes a task's type (`--type`: a built-in code or an own type by ID or name), parent
  (`--parent`, an ID or a key; `none` for a root) and an epic's colour (`--color`, `none` to clear).
- **`task children`** lists the children of a task (the task list with the query `parent`) with the hub's progress.
- **`task key`** resolves a key to its task (also by a key the task had before it left the topic).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

from agent_platform import taskkeys, weblinks, work
from agent_platform.account import Account, unverified
from agent_platform.agentnames import handle
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.queryplan import UUID_RE, folded
from agent_platform.reader import scope_events
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG

TYPE_KIND = "type.profile"
LEVELS = ("epic", "standard", "subtask")
BUILT_IN = ("epic", "story", "task", "bug", "subtask")
NAME_RE = re.compile("[^\r\n]{1,60}")
NONE = "none"
PAGE = 100
ADOPT_RE = re.compile(r"\s*([A-Z][A-Z0-9]{0,9})-0*([1-9][0-9]{0,15})\s*")
VERSION_MAX = 2**31 - 1
"""The highest version of a topic's list (`agent_hub.workitems.routes.VERSION_MAX`)."""


def invalid(reason: str, **fields: Any) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason, **fields)


def _bad() -> PlatformError:
    return unverified("response_invalid")


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _bad()
    return value


def _path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


def _call(account: Account, method: str, path: str, body: Any = None) -> dict[str, Any]:
    return _object(account.call(method, path) if body is None else account.call(method, path, body))


# --- own types and their names ---


def _type_names(account: Account, org: str) -> dict[str, str | None]:
    """Type ID -> the name of its newest `type.profile`; None: that event cannot be opened here (locked)."""
    ring = account.keys(org)
    found: dict[str, str | None] = {}
    for item in scope_events(account, org, {"kinds": TYPE_KIND}):
        opened = open_item(account, org, (ORG, org), item, ring=ring)
        if opened is None:
            continue
        body = opened.get("body")
        if opened.get("locked") is True:
            found[str(opened["ref"])] = None
        elif isinstance(body, dict) and set(body) == {"name"} and _is_name(body["name"]):
            found[str(opened["ref"])] = body["name"]
    return found


def _is_name(value: object) -> bool:
    return isinstance(value, str) and NAME_RE.fullmatch(value) is not None


def type_names(account: Account, org: str) -> dict[str, str]:
    """Own type ID -> name, for the query field `own_type` (ADR-906 section 6)."""
    return {ref: name for ref, name in _type_names(account, org).items() if name is not None}


def task_keys(account: Account, org: str, keys: Sequence[str]) -> dict[str, str]:
    """Task ID -> the key text a query writes for it, for every key of `keys` the hub resolves for the caller (the
    names table `tasks` of `agent_platform.queryplan`); a key that names nothing is left out."""
    found: dict[str, str] = {}
    for key in keys:
        if not taskkeys.is_key(key):
            continue
        try:
            found[taskkeys.resolve(account, key, org)] = key
        except PlatformError as error:
            if error.code != "not_found":
                raise
    return found


def _named_type(row: Mapping[str, Any], names: Mapping[str, str | None]) -> dict[str, Any]:
    ref = str(row.get("type_id"))
    return {**row, "name": names.get(ref), "names_locked": ref in names and names[ref] is None}


def type_list(account: Account, org: str, archived: bool = False) -> dict[str, Any]:
    """`type list` (module docstring)."""
    answer = _call(account, "GET", _path(org, "issue-types") + ("?archived=true" if archived else ""))
    rows = answer.get("types")
    if not isinstance(rows, list):
        raise _bad()
    names = _type_names(account, org) if rows else {}
    return {
        "org_id": org,
        "built_in": answer.get("built_in"),
        "types": [_named_type(_object(row), names) for row in rows],
        "icons": answer.get("icons"),
        "colors": answer.get("colors"),
    }


def _own_type(account: Account, org: str, ref: str) -> str:
    """An own type named by its ID or its name (case-insensitive, among the live ones), else `type_unknown`."""
    if UUID_RE.fullmatch(ref):
        return ref
    named = [ref_id for ref_id, name in type_names(account, org).items() if folded(name) == folded(ref)]
    if len(named) != 1:
        raise invalid("type_unknown" if not named else "type_ambiguous")
    return named[0]


def type_save(
    account: Account,
    org: str,
    *,
    type_id: str | None,
    level: str | None,
    icon: str | None,
    color: str | None,
    name: str | None,
) -> dict[str, Any]:
    """`type save` (module docstring): the hub's row first, then the name."""
    text = None if name is None else name.strip()
    if text is not None and NAME_RE.fullmatch(text) is None:
        raise invalid("name_invalid")
    ref = uuid7() if type_id is None else uuid_argument(type_id)
    row: dict[str, Any] | None = None
    if type_id is None and (level is None or icon is None or text is None):
        raise invalid("type_needs_level_icon_name")
    if level is not None or icon is not None or color is not None:
        current = {} if type_id is None else _stored_type(account, org, ref)
        body = {
            "level": level or current.get("level"),
            "icon": icon or current.get("icon"),
            "color": (None if color == NONE else color) if color is not None else current.get("color"),
        }
        answer = _call(account, "PUT", _path(org, "issue-types", segment(ref)), body)
        row = _object(answer.get("type"))
    if text is not None:
        post_event(account, seal(account, org, (ORG, org), TYPE_KIND, {"name": text}, ref=ref))
    shown = row if row is not None else _stored_type(account, org, ref)
    return {"org_id": org, "type": _named_type(shown, {ref: text} if text is not None else _type_names(account, org))}


def _stored_type(account: Account, org: str, ref: str) -> dict[str, Any]:
    answer = _call(account, "GET", _path(org, "issue-types") + "?archived=true")
    for row in answer.get("types") or []:
        if isinstance(row, dict) and row.get("type_id") == ref:
            return row
    raise PlatformError("not_found")


def type_archive(account: Account, org: str, type_id: str, archived: bool = True) -> dict[str, Any]:
    verb = "archive" if archived else "unarchive"
    answer = _call(account, "POST", _path(org, "issue-types", segment(uuid_argument(type_id)), verb), {})
    return {"org_id": org, "type": _named_type(_object(answer.get("type")), _type_names(account, org))}


# --- the types a topic offers ---


def _offer_entries(account: Account, org: str, text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for part in (item.strip() for item in text.split(",")):
        if not part:
            raise invalid("offer_invalid")
        hidden = part.startswith("-")
        ref = part[1:].strip() if hidden else part
        if ref in BUILT_IN:
            entries.append({"issue_type": ref, "hidden": hidden})
        else:
            entries.append({"issue_type": "custom", "type_id": _own_type(account, org, ref), "hidden": hidden})
    return entries


def _list_version(answer: Mapping[str, Any]) -> int:
    found = _object(answer.get("topic")).get("version")
    if not isinstance(found, int) or isinstance(found, bool) or not 0 <= found <= VERSION_MAX:
        raise unverified("response_invalid")
    return found


def topic_types(
    account: Account, org: str, topic: str, offer: str | None = None, expected_version: int | None = None
) -> dict[str, Any]:
    """`topic types` (module docstring)."""
    path = _path(org, "topics", segment(uuid_argument(topic)), "types")
    if offer is None:
        if expected_version is not None:
            raise invalid("expected_version_needs_offer")
        answer = _call(account, "GET", path)
    else:
        if expected_version is not None and not 0 <= expected_version <= VERSION_MAX:
            raise invalid("expected_version")
        entries = _offer_entries(account, org, offer)
        if expected_version is None:
            expected_version = _list_version(_call(account, "GET", path))
        answer = _call(account, "PUT", path, {"types": entries, "expected_version": expected_version})
    found = _object(answer.get("topic"))
    names = _type_names(account, org)
    found["types"] = [
        {**entry, "name": names.get(str(entry.get("type_id")))} if entry.get("type_id") else entry
        for entry in found.get("types") or []
    ]
    return {"org_id": org, "topic": found}


# --- the keys of a topic ---


def topic_key(account: Account, org: str, topic: str, prefix: str | None = None) -> dict[str, Any]:
    """`topic key` (module docstring)."""
    topic = uuid_argument(topic)
    bodies = taskkeys.topic_keys(account, org)
    if prefix is not None:
        if taskkeys.PREFIX_RE.fullmatch(prefix) is None:
            raise invalid("key_invalid")
        holders = [held for held in taskkeys.owners(bodies).get(prefix, []) if held != topic]
        if holders:
            raise invalid("key_taken", topics=holders)
        if topic in bodies and bodies[topic] is None:
            raise invalid("key_locked")
        before = bodies.get(topic)
        former: list[str] = [] if before is None else [str(item) for item in before["former_keys"]]
        if before is not None and before["key"] != prefix:
            former = [str(before["key"]), *[item for item in former if item not in (prefix, before["key"])]]
        former = [item for item in former if item != prefix][: taskkeys.FORMER_MAX]
        body = {"key": prefix, "former_keys": former}
        post_event(account, seal(account, org, (ORG, org), taskkeys.KIND, body, ref=topic))
        bodies[topic] = body
    work_answer = _call(account, "GET", _path(org, "topics", segment(topic), "work"))
    held = bodies.get(topic)
    return {
        "org_id": org,
        "topic_id": topic,
        "key": None if held is None else held["key"],
        "former_keys": [] if held is None else held["former_keys"],
        "key_locked": topic in bodies and held is None,
        "keys": _object(work_answer.get("topic")).get("keys"),
    }


def _topic_tasks(account: Account, wg: str, topic: str) -> list[str]:
    """The IDs of the topic's tasks in one workgroup, every page."""
    query = json.dumps({"where": {"field": "topic", "op": "=", "value": topic}}, separators=(",", ":"))
    found: list[str] = []
    before: str | None = None
    while True:
        params = {"query": query, "limit": str(PAGE), **({"before": before} if before else {})}
        answer = _call(account, "GET", f"/v1/workgroups/{segment(wg)}/tasks?{urlencode(params)}")
        found += [str(row["task_id"]) for row in answer.get("tasks") or [] if isinstance(row, dict)]
        before = answer.get("next_before")
        if not isinstance(before, str):
            return found


def adopted_items(account: Account, org: str, topic: str, field: str) -> dict[str, Any]:
    """The items an adoption of `field` names (module docstring), with the prefix the values share."""
    from agent_platform import customfields  # noqa: PLC0415 - only an adoption reads the values of a field

    definition = customfields.find_field(customfields.definitions(account, org, topic).get(topic, []), field)
    items: list[dict[str, Any]] = []
    unparsed: list[str] = []
    prefixes: set[str] = set()
    for wg in account.names(org).workgroups:
        tasks = _topic_tasks(account, wg, topic)
        for task, stored in customfields.task_values(account, org, wg, tasks).items():
            value = None if stored.locked else stored.values.get(definition["id"])
            if value is None:
                continue
            match = ADOPT_RE.fullmatch(value) if isinstance(value, str) else None
            if match is None:
                unparsed.append(task)
                continue
            prefixes.add(match.group(1))
            items.append({"task_id": task, "number": int(match.group(2))})
    numbers = [item["number"] for item in items]
    twice = sorted({item["task_id"] for item in items if numbers.count(item["number"]) > 1})
    if unparsed or twice:
        raise invalid("adopt_invalid", unparsed=sorted(unparsed), number_twice=twice)
    return {"items": items, "prefixes": sorted(prefixes)}


UNREAD_NOTICE = (
    "Tasks of workgroups you do not read are not among the adopted items; the start numbers them after the adopted"
    " ones. Adopt a number list as a person who reads every workgroup that uses the topic."
)


def topic_keys_start(
    account: Account, org: str, topic: str, adopt: str | None = None, apply: bool = False
) -> dict[str, Any]:
    """`topic keys-start` (module docstring)."""
    topic = uuid_argument(topic)
    found = {"items": [], "prefixes": []} if adopt is None else adopted_items(account, org, topic, adopt)
    plan = {"org_id": org, "topic_id": topic, "adopt": found["items"], "prefixes": found["prefixes"]}
    if adopt is not None:
        plan["notice"] = UNREAD_NOTICE
    if adopt is not None and not apply:
        return {**plan, "dry_run": True}
    answer = _call(account, "POST", _path(org, "topics", segment(topic), "keys", "start"), {"items": found["items"]})
    return {**plan, "dry_run": False, "keys": answer.get("keys")}


# --- tasks ---


def _task_row(account: Account, task: str) -> dict[str, Any]:
    answer = _call(account, "GET", f"/v1/tasks/{segment(uuid_argument(task))}")
    return answer


def _named(keys: taskkeys.Keys, org: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """How every task object of these commands names its task: the ID with its link (`weblinks`), the number with its
    handle `#<number>` (`agent_platform.agentnames.handle`) and the key beside it (`taskkeys.Keys.of`)."""
    number = row.get("number")
    return {
        "task_id": row.get("task_id"),
        **weblinks.linked(keys.account, org, row),
        "number": number if handle(number) is not None else None,
        "handle": handle(number),
        **keys.of(org, row),
    }


def task_hierarchy(
    account: Account, task: str, *, kind: str | None, parent: str | None, color: str | None
) -> dict[str, Any]:
    """`task hierarchy` (module docstring)."""
    body: dict[str, Any] = {}
    row = _object(_task_row(account, task).get("task"))
    org = str(row.get("org_id"))
    if kind is not None:
        if kind in BUILT_IN:
            body["issue_type"] = kind
        else:
            body.update({"issue_type": "custom", "type_id": _own_type(account, org, kind)})
    if parent is not None:
        body["parent_id"] = None if parent == NONE else uuid_argument(parent)
    if color is not None:
        body["color"] = None if color == NONE else color
    if not body:
        raise invalid("nothing_to_change")
    answer = _call(account, "PUT", f"/v1/tasks/{segment(uuid_argument(task))}/fields", body)
    found = _object(answer.get("task"))
    return {"task": {**found, **_named(taskkeys.Keys(account), org, found)}}


def task_children(account: Account, task: str) -> dict[str, Any]:
    """`task children` (module docstring)."""
    answer = _task_row(account, task)
    row = _object(answer.get("task"))
    wg, org = str(row.get("wg_id")), str(row.get("org_id"))
    query = json.dumps({"where": {"field": "parent", "op": "=", "value": row["task_id"]}}, separators=(",", ":"))
    children: list[dict[str, Any]] = []
    before: str | None = None
    keys = taskkeys.Keys(account)
    while True:
        params = {"query": query, "limit": str(PAGE), **({"before": before} if before else {})}
        page = _call(account, "GET", f"/v1/workgroups/{segment(wg)}/tasks?{urlencode(params)}")
        for child in page.get("tasks") or []:
            if isinstance(child, dict):
                children.append(
                    {**_named(keys, org, child), "issue_type": child.get("issue_type"), "status": child.get("status")}
                )
        before = page.get("next_before")
        if not isinstance(before, str):
            break
    reader = answer.get("reader")
    progress = reader.get("children") if isinstance(reader, dict) else None
    return {"task": _named(keys, org, row), "children": children, "progress": progress}


def task_key(account: Account, key: str, org: str | None = None) -> dict[str, Any]:
    """`task key` (module docstring): the task with its handle and its current key (`key`; a former key it is named
    by answers the current one) and the key as it was asked (`asked`)."""
    task = taskkeys.resolve(account, key, org)
    row = _object(_task_row(account, task).get("task"))
    named = _named(taskkeys.Keys(account), str(row.get("org_id")), row)
    return {"asked": key, "task": {**named, "wg_id": row.get("wg_id"), "org_id": row.get("org_id")}}


# --- the commands ---


def _archive(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return type_archive(account, args.org, args.type, True)


def _unarchive(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return type_archive(account, args.org, args.type, False)


def _command(tree: Tree, group: Any, name: str, run: Any, text: str, **options: Any) -> Any:
    return tree.command(group, name, Account.reading(work.command(run)), text, **options)


def register(tree: Tree) -> None:
    types = tree.group("type", "issue types of an organization (work management)")
    sub = _command(
        tree,
        types,
        "list",
        lambda account, args, _context: type_list(account, args.org, args.archived),
        "the built-in and own issue types of an organization",
        example="agent-platform type list --org <org_id>",
        words="typen vorgangstypen issue types epic story bug liste list",
        then="agent-platform type save --org <org_id> --level standard --icon feature --name Feature",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--archived", action="store_true", help="the archived own types as well")
    sub = _command(
        tree,
        types,
        "save",
        lambda account, args, _context: type_save(
            account, args.org, type_id=args.type, level=args.level, icon=args.icon, color=args.color, name=args.name
        ),
        "create an own issue type, or change its icon, colour or name (admins)",
        writes=True,
        example="agent-platform type save --org <org_id> --level standard --icon feature --name Feature",
        words="typ anlegen ändern create change own issue type",
        then="agent-platform topic types --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--type", help="the own type to change; without it a new one is created")
    sub.add_argument("--level", choices=LEVELS, help="set once, when the type is created")
    sub.add_argument("--icon", help="one of the icon codes `type list` answers")
    sub.add_argument("--color", help="a label colour, or none")
    sub.add_argument("--name", help="1-60 characters")
    for name, archived, text in (
        ("archive", True, "archive an own type; it stays on the tasks that hold it (admins)"),
        ("unarchive", False, "take the archive of an own type back (admins)"),
    ):
        sub = _command(
            tree,
            types,
            name,
            _archive if archived else _unarchive,
            text,
            writes=True,
            example=f"agent-platform type {name} --org <org_id> --type <type_id>",
            words=f"typ {name} archivieren issue type",
            then="agent-platform type list --org <org_id> --archived",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--type", required=True)
    topics = tree.group("topic", "topics of an organization")
    sub = _command(
        tree,
        topics,
        "types",
        lambda account, args, _context: topic_types(
            account, args.org, args.topic, args.offer, args.expected_version
        ),
        "the issue types a topic offers; --offer writes the list (admins)",
        writes=True,
        example="agent-platform topic types --org <org_id> --topic <topic_id> --offer story,bug,-task",
        words="thema typen angebot topic types offer hide",
        then="agent-platform task hierarchy --task <task_id> --type story",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--offer", help="comma-separated codes and own types; a leading - hides one")
    sub.add_argument(
        "--expected-version",
        type=int,
        help="with --offer: the version of the list you read (topic types); a newer one refuses the write"
        " (version_conflict); without it the version read right before the write",
    )
    sub = _command(
        tree,
        topics,
        "key",
        lambda account, args, _context: topic_key(account, args.org, args.topic, args.set),
        "the key prefix of a topic; --set seals a new one (admins)",
        writes=True,
        example="agent-platform topic key --org <org_id> --topic <topic_id> --set SEC",
        words="schlüssel präfix key prefix topic",
        then="agent-platform topic keys-start --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--set", help="the prefix: an upper-case letter, then up to 9 upper-case letters or digits")
    sub = _command(
        tree,
        topics,
        "keys-start",
        lambda account, args, _context: topic_keys_start(account, args.org, args.topic, args.adopt, args.apply),
        "start the keys of a topic, adopting an existing number list (admins)",
        writes=True,
        example="agent-platform topic keys-start --org <org_id> --topic <topic_id>",
        words="schlüssel starten nummern übernehmen keys start adopt numbers",
        then="agent-platform topic key --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--adopt", help="a unique text field of the topic whose values are <prefix>-<number>")
    sub.add_argument("--apply", action="store_true", help="start the keys; without it an adoption is a dry run")
    tasks = tree.group("task", "tasks")
    sub = _command(
        tree,
        tasks,
        "hierarchy",
        lambda account, args, _context: task_hierarchy(
            account, args.task, kind=args.type, parent=args.parent, color=args.color
        ),
        "a task's type, parent and an epic's colour",
        writes=True,
        example="agent-platform task hierarchy --task SEC-12 --type subtask --parent SEC-3",
        words="typ eltern hierarchie epic unteraufgabe type parent hierarchy subtask",
        then="agent-platform task children --task SEC-3",
    )
    sub.add_argument("--task", required=True, help="the task's ID or key")
    sub.add_argument("--type", help="a built-in type or an own type by ID or name")
    sub.add_argument("--parent", help="the parent's ID or key, or none")
    sub.add_argument("--color", help="an epic's colour, or none")
    sub = _command(
        tree,
        tasks,
        "children",
        lambda account, args, _context: task_children(account, args.task),
        "the children of a task with their progress",
        example="agent-platform task children --task SEC-3",
        words="kinder unteraufgaben fortschritt children progress subtasks",
        then="agent-platform task hierarchy --task <task_id> --parent SEC-3",
    )
    sub.add_argument("--task", required=True, help="the task's ID or key")
    sub = _command(
        tree,
        tasks,
        "key",
        lambda account, args, _context: task_key(account, args.key, args.org),
        "the task a key names",
        example="agent-platform task key --key SEC-12",
        words="schlüssel auflösen key resolve",
        then="agent-platform task show --task SEC-12",
    )
    sub.add_argument("--key", required=True)
    sub.add_argument("--org", help="look in this organization only")
