"""Workflows, statuses and resolutions in the agent tool (ADR-906 section 1; work package WM-02): `workflow list`,
`workflow show`, `workflow save`, `workflow archive`, `workflow unarchive`, `resolution list`, `resolution save`,
`resolution archive`, `resolution unarchive`, `topic workflow`, `topic work`, `task transitions` and `task move`.

The hub holds the structure in IDs and codes and enforces it; every name is sealed for the organization
(`workflow.profile` `{name, statuses, transitions}` with the workflow ID as `ref`, `resolution.profile` `{name}` with
the resolution ID as `ref`; the newest verified event of a ref wins). The tool writes the structure to the hub and the
names to the event, opens the names for its answers and judges nothing: which moves a task may take and why one is
refused is the hub's answer. Names whose newest profile the reader cannot open are locked, never empty or older:
every answer that carries names says so (`names_locked`), and `workflow save --workflow` does not overwrite them
(`names_locked`); a profile that does not fit its contract is no profile.

The query language reads the names of statuses and resolutions through `status_names` and `resolution_names` (the
fields `workflow_status` and `resolution`, ADR-906 section 6; `agent_platform.tasksearch`).

- **`workflow save`** takes the whole workflow as a JSON file: `{name, statuses: [{name, category, default?, id?,
  archived?, move_to?}], transitions: [{from, to, name?, conditions?, id?, archived?}]}`. A status is named in `from`,
  `to` and `move_to` by its name or its ID (`from` null: from every status). Without `--workflow` the workflow is
  new: IDs are drawn here and exactly one status per category is the `default`. With it the stored workflow is read
  first: an entry without an `id` is the stored status of that name (the stored transition of those two ends), else a
  new one; the hub refuses a file that leaves a stored status or transition out (`archived: true` archives one). The
  structure goes to `PUT /v1/orgs/{org}/workflows/{workflow}` with the stored version, then the names are sealed.
- **`topic workflow`** gives a topic a workflow (`--workflow default`: the built-in default workflow); `--map
  <old>=<new>` names, by name or ID, which status of the new workflow takes over the tasks of a status of the old one.
- **`task move`** changes a task's status to a status of the workflow of its topic, by name or ID, with
  `PUT /v1/tasks/{task}/fields`; `--resolution` names a resolution for a completed status. The hub's refusal of a move
  is `hub_refused` with `reason` `transition_not_allowed` or `condition_failed`, the latter with `conditions`, the
  codes that fail. `task edit --status` keeps moving a task to the default status of a category.

Every command belongs to work management: it asks the hub's switch first (`agent_platform.work`) and ends with
`work_management_off` on a hub that does not serve it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from agent_platform import weblinks, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.hub import may_have_taken_effect, segment
from agent_platform.orgs import find_org
from agent_platform.queryplan import UUID_RE
from agent_platform.reader import scope_events
from agent_platform.sessions import task_row
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import ORG

WORKFLOW_KIND, RESOLUTION_KIND = "workflow.profile", "resolution.profile"
CATEGORIES = ("todo", "inProgress", "completed")
NAME_RE = re.compile("[^\r\n]{1,60}")
DEFAULT = "default"
NONE = "none"
FILE_MAX = 1024 * 1024
"""The largest workflow file read (a workflow of the hub's bounds is far below)."""
LIVE_WORKFLOWS = 50
"""The live workflows of an organization at most (`agent_hub.workflows.store.LIVE_WORKFLOWS`)."""
STATUS_KEYS = frozenset({"id", "name", "category", "default", "archived", "move_to"})
TRANSITION_KEYS = frozenset({"id", "name", "from", "to", "conditions", "archived"})
REFUSALS = {"transition": "transition_not_allowed", "condition": "condition_failed"}
"""`detail.reason` of the hub's `409 conflict` for a status change -> the reason this tool names."""


def invalid(reason: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason)


def checked_name(value: object, reason: str = "name_invalid") -> str:
    """A name of 1-60 characters on one line, without surrounding blanks (`invalid_argument` otherwise)."""
    text = value.strip() if isinstance(value, str) else ""
    if NAME_RE.fullmatch(text) is None:
        raise invalid(reason)
    return text


def _path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


# --- the answers of the hub, checked where they enter ---
#
# Every answer of the hub this module reads passes one of these checks before anything of it is used, so an answer
# of another shape - a hub of another version, a broken answer - ends a command with `response_invalid` and never
# with a failure of the tool. Each checks what the module reads, and the form of every ID and time it passes on.


def _bad() -> PlatformError:
    return unverified("response_invalid")


def _waiting(error: PlatformError) -> PlatformError:
    """The hub's `409 conflict` with `moving` - tasks still wait for the move of an earlier change - in this tool's
    words (`moves_pending`); any other refusal as it came."""
    if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == "moving":
        status = error.fields.get("status")
        return PlatformError("hub_refused", hub_error="conflict", status=status, reason="moves_pending")
    return error


def _call(account: Account, method: str, path: str, body: Any = None) -> dict[str, Any]:
    answer = account.call(method, path) if body is None else account.call(method, path, body)
    if not isinstance(answer, dict):
        raise _bad()
    return answer


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _bad()
    return value


def _ref(value: object, *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str) or UUID_RE.fullmatch(value) is None:
        raise _bad()


def _time_or_none(value: object) -> None:
    if value is not None and not isinstance(value, str):
        raise _bad()


def _items(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise _bad()
    return [_object(item) for item in value]


def _checked_workflow(value: object, workflow: str | None = None) -> dict[str, Any]:
    """A workflow or a summary of one: its ID (the one asked for), version, and - where the answer has them - its
    statuses and transitions."""
    found = _object(value)
    _ref(found.get("workflow_id"))
    if workflow is not None and found["workflow_id"] != workflow:
        raise _bad()
    if "version" in found and type(found["version"]) is not int:
        raise _bad()
    if "statuses" in found:
        for row in _items(found["statuses"]):
            _ref(row.get("status_id"))
            if row.get("category") not in CATEGORIES or type(row.get("category_default")) is not bool:
                raise _bad()
            _time_or_none(row.get("archived_at"))
    if "transitions" in found:
        for row in _items(found["transitions"]):
            _ref(row.get("transition_id"))
            _ref(row.get("from_status_id"), nullable=True)
            _ref(row.get("to_status_id"))
            codes = row.get("conditions")
            if not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
                raise _bad()
            _time_or_none(row.get("archived_at"))
    return found


def _checked_resolution(value: object, resolution: str | None = None) -> dict[str, Any]:
    found = _object(value)
    _ref(found.get("resolution_id"))
    if resolution is not None and found["resolution_id"] != resolution:
        raise _bad()
    if "position" in found and type(found["position"]) is not int:
        raise _bad()
    _time_or_none(found.get("archived_at"))
    return found


def _checked_topic(value: object, topic: str | None = None) -> dict[str, Any]:
    found = _object(value)
    _ref(found.get("topic_id"))
    if topic is not None and found["topic_id"] != topic:
        raise _bad()
    _ref(found.get("workflow_id"), nullable=True)
    return found


def _checked_moves(value: object, task: str) -> dict[str, Any]:
    """The answer of `GET /v1/tasks/{task}/transitions`."""
    found = _object(value)
    if found.get("task_id") != task:
        raise _bad()
    _ref(found.get("workflow_id"), nullable=True)
    _ref(found.get("status_id"), nullable=True)
    for row in _items(found.get("transitions")):
        _ref(row.get("transition_id"), nullable=True)
        _ref(row.get("to_status_id"), nullable=True)
    return found


def _checked_task(value: object, task: str) -> dict[str, Any]:
    """The task row of the answer of `PUT /v1/tasks/{task}/fields`."""
    found = _object(value)
    if found.get("task_id") != task:
        raise _bad()
    _ref(found.get("status_id"), nullable=True)
    _ref(found.get("resolution_id"), nullable=True)
    return found


# --- the sealed names ---


PROFILE_KEYS = {WORKFLOW_KIND: frozenset({"name", "statuses", "transitions"}), RESOLUTION_KIND: frozenset({"name"})}
PROFILE_BOUNDS = {"statuses": 100, "transitions": 400}
"""The keys of the two bodies and the most entries of their maps (`body_workflow_profile`, `body_resolution_profile`
of `contracts/events/objects.json`)."""
LOCKED: None = None
"""What `_newest` holds for a ref whose newest profile the reader cannot open: its names are locked."""


def _fits(kind: str, body: object) -> bool:
    """Whether an opened body fits the contract of its kind: a member wrote it, and the hub cannot check a sealed
    body, so one that does not fit is no profile."""
    if not isinstance(body, dict) or not set(body) <= PROFILE_KEYS[kind] or not _is_name(body.get("name")):
        return False
    if kind == RESOLUTION_KIND:
        return True
    if "statuses" not in body:
        return False
    for key, bound in PROFILE_BOUNDS.items():
        found = body.get(key, {})
        if not isinstance(found, dict) or len(found) > bound:
            return False
        if not all(UUID_RE.fullmatch(ref) and _is_name(name) for ref, name in found.items()):
            return False
    return True


def _is_name(value: object) -> bool:
    return isinstance(value, str) and NAME_RE.fullmatch(value) is not None


def _newest(account: Account, org: str, kind: str) -> dict[str, dict[str, Any] | None]:
    """Ref -> body of the newest event of `kind` in the organization's scope (scope order: the last wins), or
    `LOCKED` when that newest event is sealed under a key the reader does not hold: what it names is locked, never
    an older name. An event that does not verify and a body that does not fit the contract of its kind are no
    profile and are passed over (ADR-906 section 6, "What the reader cannot open is locked, never empty")."""
    ring = account.keys(org)
    found: dict[str, dict[str, Any] | None] = {}
    for item in scope_events(account, org, {"kinds": kind}):
        opened = open_item(account, org, (ORG, org), item, ring=ring)
        if opened is None:
            continue
        if opened.get("locked") is True:
            found[str(opened["ref"])] = LOCKED
        elif _fits(kind, opened.get("body")):
            found[str(opened["ref"])] = dict(opened["body"])
    return found


def _readable(names: Mapping[str, dict[str, Any] | None]) -> dict[str, str]:
    """Ref -> name of the profiles the reader opened."""
    return {ref: str(body["name"]) for ref, body in names.items() if body is not None}


def _names(body: Mapping[str, Any] | None, key: str) -> dict[str, str]:
    found = body.get(key) if body is not None else None
    return {ref: name for ref, name in found.items() if isinstance(name, str)} if isinstance(found, dict) else {}


def _named(workflow: Mapping[str, Any], names: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    """A workflow of the hub with the names of its newest profile (null where the profile names none) and
    `names_locked`: true when that profile cannot be opened here, so every name is unknown, not missing."""
    ref = str(workflow.get("workflow_id"))
    body = names.get(ref)
    statuses, transitions = _names(body, "statuses"), _names(body, "transitions")
    found = {
        **workflow,
        "name": body.get("name") if body is not None else None,
        "names_locked": ref in names and body is LOCKED,
    }
    if isinstance(workflow.get("statuses"), list):
        found["statuses"] = [{**row, "name": statuses.get(str(row.get("status_id")))} for row in workflow["statuses"]]
    if isinstance(workflow.get("transitions"), list):
        found["transitions"] = [
            {**row, "name": transitions.get(str(row.get("transition_id")))} for row in workflow["transitions"]
        ]
    return found


def _stored(account: Account, org: str, workflow: str) -> dict[str, Any]:
    answer = _call(account, "GET", _path(org, "workflows", segment(uuid_argument(workflow))))
    return _checked_workflow(answer.get("workflow"), workflow)


def _workflows(account: Account, org: str, query: str = "") -> list[dict[str, Any]]:
    """The summaries of `GET /v1/orgs/{org}/workflows`, each checked."""
    answer = _call(account, "GET", _path(org, "workflows") + query)
    return [_checked_workflow(row) for row in _items(answer.get("workflows"))]


# --- workflows ---


def workflow_list(account: Account, org: str, archived: bool = False) -> dict[str, Any]:
    """`workflow list`: the workflows of the organization as the hub lists them (newest first), with their names."""
    rows = _workflows(account, org, "?archived=true" if archived else "")
    names = _newest(account, org, WORKFLOW_KIND) if rows else {}
    return {"org_id": org, "workflows": [_named(row, names) for row in rows]}


def status_names(account: Account, org: str) -> dict[str, str]:
    """Status ID -> name of every status a query can name by its name (`workflow_status`, ADR-906 section 6): the
    stored statuses of the live workflows that are no default status of their category, with the names of the
    newest profiles. A task in a default status holds no own status (its one stored form), so the name of a default
    status names none: it is left out, and a query that names it is refused as naming nothing. A status whose name
    the reader cannot open, and a status of an archived workflow, is named by its ID. At most `LIVE_WORKFLOWS`
    workflows are read, one request each."""
    rows = _workflows(account, org)[:LIVE_WORKFLOWS]
    if not rows:
        return {}
    names = _newest(account, org, WORKFLOW_KIND)
    found: dict[str, str] = {}
    for row in rows:
        workflow = str(row["workflow_id"])
        stored = _stored(account, org, workflow)
        if "statuses" not in stored:
            raise _bad()
        named = _names(names.get(workflow), "statuses")
        for status in stored["statuses"]:
            if status["category_default"] is False and status["status_id"] in named:
                found[status["status_id"]] = named[status["status_id"]]
    return found


def resolution_names(account: Account, org: str) -> dict[str, str]:
    """Resolution ID -> name of every resolution of the organization whose name the reader opens (`resolution`,
    ADR-906 section 6); the built-in resolution has no ID and is asked as the empty resolution of a completed task."""
    return _readable(_newest(account, org, RESOLUTION_KIND))


def workflow_show(account: Account, org: str, workflow: str) -> dict[str, Any]:
    """`workflow show`: one workflow with every stored status and transition and their names."""
    found = _stored(account, org, workflow)
    return {"org_id": org, "workflow": _named(found, _newest(account, org, WORKFLOW_KIND))}


def read_spec(path: str) -> dict[str, Any]:
    """The workflow file of `workflow save`: a JSON object (`invalid_argument` with `file_unreadable` or
    `file_invalid` otherwise)."""
    try:
        file = Path(path)
        if file.stat().st_size > FILE_MAX:
            raise invalid("file_invalid")
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise PlatformError("invalid_argument", reason="file_unreadable", file=path) from None
    except json.JSONDecodeError:
        raise invalid("file_invalid") from None
    if not isinstance(data, dict):
        raise invalid("file_invalid")
    return data


def _entries(spec: Mapping[str, Any], key: str, keys: frozenset[str]) -> list[dict[str, Any]]:
    found = spec.get(key, [])
    if not isinstance(found, list) or not all(isinstance(row, dict) and set(row) <= keys for row in found):
        raise invalid("file_invalid")
    return found


def _flag(row: Mapping[str, Any], key: str) -> bool:
    if not isinstance(row.get(key, False), bool):
        raise invalid("file_invalid")
    return bool(row.get(key, False))


def _fold(name: str) -> str:
    return name.casefold()


def plan(
    spec: Mapping[str, Any], stored: Mapping[str, Any] | None, names: Mapping[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The request body of `PUT /v1/orgs/{org}/workflows/{workflow}` and the body of the `workflow.profile` for a
    workflow file (module docstring), against the stored workflow and its names when there is one."""
    if set(spec) - {"name", "statuses", "transitions"}:
        raise invalid("file_invalid")
    stored_statuses = {_fold(name): ref for ref, name in _names(names, "statuses").items() if stored is not None}
    by_name: dict[str, str] = {}
    statuses: list[dict[str, Any]] = []
    status_names: dict[str, str] = {}
    rows = _entries(spec, "statuses", STATUS_KEYS)
    for row in rows:
        name = checked_name(row.get("name"), "status_name_invalid")
        if _fold(name) in by_name:
            raise invalid("status_name_twice")
        ref = row.get("id") or stored_statuses.get(_fold(name)) or uuid7()
        if not is_uuid7(ref):
            raise invalid("file_invalid")
        by_name[_fold(name)] = ref
        status_names[ref] = name
        entry: dict[str, Any] = {"status_id": ref, "category": row.get("category")}
        if _flag(row, "default"):
            entry["category_default"] = True
        if _flag(row, "archived"):
            entry["archived"] = True
        statuses.append(entry)

    def status_of(value: object) -> str:
        if isinstance(value, str) and value in status_names:
            return value
        found = by_name.get(_fold(value)) if isinstance(value, str) else None
        if found is None:
            raise invalid("status_unknown")
        return found

    for row, entry in zip(rows, statuses, strict=True):
        if row.get("move_to") is not None:
            entry["move_to"] = status_of(row["move_to"])
    pairs = {
        (row.get("from_status_id"), row.get("to_status_id")): row.get("transition_id")
        for row in (stored or {}).get("transitions", [])
        if isinstance(row, dict) and row.get("archived_at") is None
    }
    transitions: list[dict[str, Any]] = []
    transition_names: dict[str, str] = {}
    for row in _entries(spec, "transitions", TRANSITION_KEYS):
        source = None if row.get("from") is None else status_of(row["from"])
        target = status_of(row.get("to"))
        ref = row.get("id") or pairs.get((source, target)) or uuid7()
        codes = row.get("conditions", [])
        if not is_uuid7(ref) or not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
            raise invalid("file_invalid")
        if row.get("name") is not None:
            transition_names[ref] = checked_name(row["name"], "transition_name_invalid")
        entry = {"transition_id": ref, "from_status_id": source, "to_status_id": target, "conditions": codes}
        if _flag(row, "archived"):
            entry["archived"] = True
        transitions.append(entry)
    version = 0 if stored is None else stored.get("version")
    body = {"expected_version": version, "statuses": statuses, "transitions": transitions}
    profile = {"name": checked_name(spec.get("name")), "statuses": status_names, "transitions": transition_names}
    return body, profile


def workflow_save(account: Account, org: str, path: str, workflow: str | None = None) -> dict[str, Any]:
    """`workflow save`: the workflow of the file, new or as the next version of `workflow` (module docstring). A
    failure after the structure was written names the workflow (`workflow_id`): `workflow save --workflow` with it
    writes the names again."""
    spec = read_spec(path)
    stored = names = None
    if workflow is not None:
        stored = _stored(account, org, workflow)
        newest = _newest(account, org, WORKFLOW_KIND)
        if workflow in newest and newest[workflow] is LOCKED:
            # the names of the stored statuses and transitions cannot be read here: a new profile would drop them
            raise invalid("names_locked")
        names = newest.get(workflow)
    body, profile = plan(spec, stored, names)
    ref = workflow or uuid7()
    event = seal(account, org, (ORG, org), WORKFLOW_KIND, profile, ref=ref)
    try:
        answer = _call(account, "PUT", _path(org, "workflows", segment(ref)), body)
    except PlatformError as error:
        if may_have_taken_effect(error):
            error.fields.setdefault("workflow_id", ref)
        raise _waiting(error) from None
    found = _checked_workflow(answer.get("workflow"), ref)
    try:
        post_event(account, event)
    except PlatformError as error:
        error.fields.setdefault("workflow_id", ref)
        raise
    return {"org_id": org, "workflow": _named(found, {ref: profile})}


def workflow_archive(account: Account, org: str, workflow: str, archived: bool = True) -> dict[str, Any]:
    """`workflow archive` and `workflow unarchive`. A workflow a topic still uses is not archived: the hub's
    `conflict` is `hub_refused` with `reason` `workflow_in_use`."""
    verb = "archive" if archived else "unarchive"
    try:
        answer = _call(account, "POST", _path(org, "workflows", segment(uuid_argument(workflow)), verb), {})
    except PlatformError as error:
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == "in_use":
            code, status = error.fields.get("hub_error"), error.fields.get("status")
            raise PlatformError("hub_refused", hub_error=code, status=status, reason="workflow_in_use") from None
        raise
    found = _checked_workflow(answer.get("workflow"), workflow)
    return {"org_id": org, "workflow": _named(found, _newest(account, org, WORKFLOW_KIND))}


# --- resolutions ---


def _resolution(row: Mapping[str, Any], names: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    """A resolution with the name of its newest profile and `names_locked` (`_named`)."""
    ref = str(row.get("resolution_id"))
    body = names.get(ref)
    return {
        **row,
        "name": body.get("name") if body is not None else None,
        "names_locked": ref in names and body is None,
    }


def _resolution_rows(account: Account, org: str, query: str = "") -> list[dict[str, Any]]:
    answer = _call(account, "GET", _path(org, "resolutions") + query)
    return [_checked_resolution(row) for row in _items(answer.get("resolutions"))]


def resolution_list(account: Account, org: str, archived: bool = False) -> dict[str, Any]:
    """`resolution list`: the resolutions of the organization as the hub lists them (by position), with their names.
    The built-in resolution, which a completed task has without one, has no row."""
    rows = _resolution_rows(account, org, "?archived=true" if archived else "")
    names = _newest(account, org, RESOLUTION_KIND) if rows else {}
    return {"org_id": org, "resolutions": [_resolution(row, names) for row in rows]}


def resolution_save(
    account: Account, org: str, name: str | None = None, resolution: str | None = None, position: int | None = None
) -> dict[str, Any]:
    """`resolution save`: a new resolution (`--name`, at the end of the list unless `--position` says otherwise), or
    a new name or position of `--resolution`."""
    text = None if name is None else checked_name(name)
    if (resolution is None and text is None) or (resolution is not None and text is None and position is None):
        raise PlatformError("invalid_argument")
    ref = uuid7() if resolution is None else uuid_argument(resolution)
    row: dict[str, Any] | None = None
    if position is None and resolution is None:
        position = len(_resolution_rows(account, org))
    event = None if text is None else seal(account, org, (ORG, org), RESOLUTION_KIND, {"name": text}, ref=ref)
    if position is not None:
        try:
            answer = _call(account, "PUT", _path(org, "resolutions", segment(ref)), {"position": position})
        except PlatformError as error:
            if may_have_taken_effect(error):
                error.fields.setdefault("resolution_id", ref)
            raise
        row = _checked_resolution(answer.get("resolution"), ref)
    if event is not None:
        try:
            post_event(account, event)
        except PlatformError as error:
            error.fields.setdefault("resolution_id", ref)
            raise
    shown = {"resolution_id": ref} if row is None else row
    names: dict[str, dict[str, Any] | None] = (
        {ref: {"name": text}} if text is not None else _newest(account, org, RESOLUTION_KIND)
    )
    return {"org_id": org, "resolution": _resolution(shown, names)}


def resolution_archive(account: Account, org: str, resolution: str, archived: bool = True) -> dict[str, Any]:
    """`resolution archive` and `resolution unarchive`: an archived resolution stays on the tasks that hold it."""
    verb = "archive" if archived else "unarchive"
    answer = _call(account, "POST", _path(org, "resolutions", segment(uuid_argument(resolution)), verb), {})
    found = _checked_resolution(answer.get("resolution"), resolution)
    return {"org_id": org, "resolution": _resolution(found, _newest(account, org, RESOLUTION_KIND))}


# --- the workflow of a topic ---


def _topic_row(answer: Mapping[str, Any], topic: str) -> dict[str, Any]:
    return _checked_topic(answer.get("topic"), topic)


def topic_work(account: Account, org: str, topic: str | None = None, workflow: str | None = None) -> dict[str, Any]:
    """`topic work`: what the hub holds about one topic, or the topics that use an own workflow (with `--workflow`
    those that use that one), page by page as the hub lists them, and the hub's number of them."""
    if topic is not None:
        answer = _call(account, "GET", _path(org, "topics", segment(uuid_argument(topic)), "work"))
        return {"org_id": org, "topic": _topic_row(answer, topic)}
    query = {} if workflow is None else {"workflow": uuid_argument(workflow)}
    rows: list[dict[str, Any]] = []
    total: Any = 0
    while True:
        answer = _call(account, "GET", _path(org, "topics", "work") + "?" + urlencode({**query, "limit": "200"}))
        page, total = [_checked_topic(row) for row in _items(answer.get("topics"))], answer.get("total")
        if type(total) is not int:
            raise _bad()
        rows += page
        if len(page) < 200 or not is_uuid7(page[-1].get("topic_id")):
            return {"org_id": org, "topics": rows, "total": total}
        query = {**query, "before": str(page[-1]["topic_id"])}


def _status_ref(value: str, names: Mapping[str, str], reason: str) -> str:
    """A status named by its ID or by its name in `names` (status ID -> name)."""
    if is_uuid7(value):
        return value
    found = [ref for ref, name in names.items() if _fold(name) == _fold(value.strip())]
    if len(found) != 1:
        raise invalid(reason)
    return found[0]


def topic_workflow(
    account: Account, org: str, topic: str, workflow: str, mapping: list[str] | None = None
) -> dict[str, Any]:
    """`topic workflow`: the topic uses `workflow` from now on (`default`: the built-in default workflow); each
    `--map <old>=<new>` names the status of the new workflow that takes over the tasks of a status of the old one. The
    hub moves the tasks; its answer names none."""
    target = None if workflow == DEFAULT else uuid_argument(workflow)
    path = _path(org, "topics", segment(uuid_argument(topic)))
    pairs = [item.partition("=") for item in mapping or []]
    if any(not old.strip() or not sep or not new.strip() for old, sep, new in pairs):
        raise invalid("status_map_invalid")
    resolved: dict[str, str] = {}
    if pairs:
        current = _topic_row(_call(account, "GET", f"{path}/work"), topic).get("workflow_id")
        names = _newest(account, org, WORKFLOW_KIND)
        old_names = _names(names.get(str(current)), "statuses")
        new_names = _names(names.get(str(target)), "statuses")
        for old, _sep, new in pairs:
            source = _status_ref(old.strip(), old_names, "status_map_invalid")
            resolved[source] = _status_ref(new.strip(), new_names, "status_map_invalid")
    try:
        answer = _call(account, "PUT", f"{path}/workflow", {"workflow_id": target, "mapping": resolved})
    except PlatformError as error:
        raise _waiting(error) from None
    return {"org_id": org, "topic": _topic_row(answer, topic)}


# --- the status of a task ---


def _task_place(account: Account, task: str) -> tuple[str, dict[str, Any], dict[str, str], bool]:
    """The task's organization, the hub's answer of its moves, the status names of the workflow of its topic and
    whether those names are locked for the reader (`_named`)."""
    row = task_row(account, uuid_argument(task))
    org = find_org(account, str(row["wg_id"]))
    moves = _checked_moves(_call(account, "GET", f"/v1/tasks/{segment(task)}/transitions"), task)
    workflow = moves.get("workflow_id")
    names = _newest(account, org, WORKFLOW_KIND) if workflow is not None else {}
    locked = str(workflow) in names and names[str(workflow)] is LOCKED
    return org, moves, _names(names.get(str(workflow)), "statuses"), locked


def task_transitions(account: Account, task: str) -> dict[str, Any]:
    """`task transitions`: the moves the task may take now, as the hub answers them, with the names of the target
    statuses (null under the built-in default workflow, whose statuses are the three categories, and where the names
    are locked: `names_locked`)."""
    org, moves, names, locked = _task_place(account, task)
    listed = [{**row, "name": names.get(str(row.get("to_status_id")))} for row in moves["transitions"]]
    shown = {"status_name": names.get(str(moves.get("status_id"))), "names_locked": locked}
    # the task's page (`agent_platform.weblinks`) after its `task_id`
    return weblinks.beside({**moves, **shown, "transitions": listed}, weblinks.linked(account, org, moves))


def refused_move(error: PlatformError) -> PlatformError:
    """The hub's refusal of a status change with the reason this tool names (`REFUSALS`) and, for a failed condition,
    the codes; any other refusal as it came."""
    reason = REFUSALS.get(str(error.detail.get("reason"))) if error.fields.get("hub_error") == "conflict" else None
    if reason is None:
        return error
    refused = PlatformError("hub_refused", hub_error="conflict", status=error.fields.get("status"), reason=reason)
    codes = error.detail.get("conditions")
    if isinstance(codes, list):
        refused.fields["conditions"] = [code for code in codes if isinstance(code, str)]
    return refused


def task_move(account: Account, task: str, to: str, resolution: str | None = None) -> dict[str, Any]:
    """`task move`: the task's status becomes `to`, a status of the workflow of its topic by name or ID;
    `--resolution` names a resolution by name or ID (`none`: the built-in one)."""
    org, _moves, names, locked = _task_place(account, task)
    body: dict[str, Any] = {"status_id": _status_ref(to, names, "status_unknown")}
    if resolution == NONE:
        body["resolution_id"] = None
    elif resolution is not None:
        found = _readable(_newest(account, org, RESOLUTION_KIND))
        body["resolution_id"] = _status_ref(resolution, found, "resolution_unknown")
    try:
        answer = _call(account, "PUT", f"/v1/tasks/{segment(task)}/fields", body)
    except PlatformError as error:
        raise refused_move(error) from None
    row = _checked_task(answer.get("task"), task)
    shown = {key: row.get(key) for key in ("task_id", "status", "status_id", "resolution_id", "status_at", "state")}
    shown = weblinks.beside(shown, weblinks.linked(account, org, row))  # resolved before the write
    return {**shown, "status_name": names.get(str(row.get("status_id"))), "names_locked": locked}


# --- commands ---


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return workflow_list(account, args.org, args.archived)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return workflow_show(account, args.org, args.workflow)


def _save(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return workflow_save(account, args.org, args.file, args.workflow)


def _archive(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return workflow_archive(account, args.org, args.workflow, True)


def _unarchive(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return workflow_archive(account, args.org, args.workflow, False)


def _resolutions(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return resolution_list(account, args.org, args.archived)


def _resolution_save(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return resolution_save(account, args.org, args.name, args.resolution, args.position)


def _resolution_archive(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return resolution_archive(account, args.org, args.resolution, True)


def _resolution_unarchive(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return resolution_archive(account, args.org, args.resolution, False)


def _topic_work(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return topic_work(account, args.org, args.topic, args.workflow)


def _topic_workflow(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return topic_workflow(account, args.org, args.topic, args.workflow, args.map)


def _transitions(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_transitions(account, args.task)


def _move(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_move(account, args.task, args.to, args.resolution)


def _command(tree: Tree, group: Any, name: str, run: work.Work, text: str, **options: Any) -> Any:
    return tree.command(group, name, Account.reading(work.command(run)), text, **options)


def register(tree: Tree) -> None:
    flows = tree.group("workflow", "workflows with their statuses and transitions (work management)")
    sub = _command(
        tree,
        flows,
        "list",
        _list,
        "the workflows of an organization",
        example="agent-platform workflow list --org <org_id>",
        words="workflows status übergänge liste arbeitsablauf workflow statuses transitions list",
        then="agent-platform workflow show --org <org_id> --workflow <workflow_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--archived", action="store_true", help="the archived workflows as well")
    sub = _command(
        tree,
        flows,
        "show",
        _show,
        "one workflow with its statuses, transitions and conditions",
        example="agent-platform workflow show --org <org_id> --workflow <workflow_id>",
        words="workflow zeigen status übergänge bedingungen show statuses transitions conditions",
        then="agent-platform workflow save --org <org_id> --workflow <workflow_id> --file workflow.json",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--workflow", required=True)
    sub = _command(
        tree,
        flows,
        "save",
        _save,
        "create a workflow from a JSON file, or write the next version of one (admins)",
        writes=True,
        example="agent-platform workflow save --org <org_id> --file workflow.json",
        words="workflow anlegen ändern status übergang bedingung archivieren create edit status transition condition",
        then="agent-platform topic workflow --org <org_id> --topic <topic_id> --workflow <workflow_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--file", required=True, help="{name, statuses: [{name, category, default?}], transitions: []}")
    sub.add_argument("--workflow", help="the workflow to change; without it a new one is created")
    for name, run, text in (
        ("archive", _archive, "archive a workflow no topic uses (admins)"),
        ("unarchive", _unarchive, "take the archive of a workflow back (admins)"),
    ):
        sub = _command(
            tree,
            flows,
            name,
            run,
            text,
            writes=True,
            example=f"agent-platform workflow {name} --org <org_id> --workflow <workflow_id>",
            words="workflow archivieren wiederherstellen archive restore unarchive",
            then="agent-platform workflow list --org <org_id> --archived",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--workflow", required=True)
    resolutions = tree.group("resolution", "the resolutions of an organization (work management)")
    sub = _command(
        tree,
        resolutions,
        "list",
        _resolutions,
        "the resolutions of an organization",
        example="agent-platform resolution list --org <org_id>",
        words="resolutions lösungen erledigt grund liste resolution list done reason",
        then="agent-platform resolution save --org <org_id> --name <name>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--archived", action="store_true", help="the archived resolutions as well")
    sub = _command(
        tree,
        resolutions,
        "save",
        _resolution_save,
        "create a resolution, or rename or move one (admins)",
        writes=True,
        example='agent-platform resolution save --org <org_id> --name "Won\'t do"',
        words="resolution anlegen umbenennen verschieben create rename move",
        then="agent-platform resolution list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--name", help="1-60 characters")
    sub.add_argument("--resolution", help="the resolution to change; without it a new one is created")
    sub.add_argument("--position", type=int, help="its place in the list, from 0")
    for name, run, text in (
        ("archive", _resolution_archive, "archive a resolution; it stays on the tasks that hold it (admins)"),
        ("unarchive", _resolution_unarchive, "take the archive of a resolution back (admins)"),
    ):
        sub = _command(
            tree,
            resolutions,
            name,
            run,
            text,
            writes=True,
            example=f"agent-platform resolution {name} --org <org_id> --resolution <resolution_id>",
            words="resolution archivieren wiederherstellen archive restore unarchive",
            then="agent-platform resolution list --org <org_id> --archived",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--resolution", required=True)
    topics = tree.group("topic", "topics of captured tasks")
    sub = _command(
        tree,
        topics,
        "work",
        _topic_work,
        "what the hub holds about a topic: the workflow it uses",
        example="agent-platform topic work --org <org_id> --topic <topic_id>",
        words="thema workflow konfiguration topic work configuration uses",
        then="agent-platform topic workflow --org <org_id> --topic <topic_id> --workflow <workflow_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", help="one topic; without it the topics that use an own workflow")
    sub.add_argument("--workflow", help="only the topics that use this workflow")
    sub = _command(
        tree,
        topics,
        "workflow",
        _topic_workflow,
        "give a topic a workflow; the hub moves its tasks to the statuses that take over (admins)",
        writes=True,
        example="agent-platform topic workflow --org <org_id> --topic <topic_id> --workflow <workflow_id>",
        words="thema workflow zuweisen wechseln status zuordnen topic assign change mapping",
        then="agent-platform topic work --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--workflow", required=True, help="a workflow ID, or `default` for the built-in workflow")
    sub.add_argument("--map", action="append", metavar="OLD=NEW", help="a status of the old workflow and its successor")
    tasks = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = _command(
        tree,
        tasks,
        "transitions",
        _transitions,
        "the moves a task may take now in the workflow of its topic, judged by the hub",
        example="agent-platform task transitions --task <task_id>",
        words="status übergänge möglich wechseln transitions moves allowed blocked conditions",
        then="agent-platform task move --task <task_id> --to <status>",
    )
    sub.add_argument("--task", required=True)
    sub = _command(
        tree,
        tasks,
        "move",
        _move,
        "move a task to a status of the workflow of its topic",
        writes=True,
        example='agent-platform task move --task <task_id> --to "In review"',
        words="status ändern verschieben übergang erledigt resolution move transition status change done",
        then="agent-platform task transitions --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--to", required=True, help="the status, by name or ID")
    sub.add_argument("--resolution", help="a resolution by name or ID, or `none` for the built-in one")
