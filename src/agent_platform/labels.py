"""Labels of captured tasks in the agent tool (ADR-455 section 3; twin of the web client's labels): `label list`,
`label create` and `label edit`, and the names `task edit --label/--unlabel` and `task list|overview --label` take.

Labels belong to the organization: sealed org-scope `label.profile` events `{name, color?, archived?}` with the label
ID as `ref` (the newest verified one of a `ref` wins; every member creates and edits them). A name is 1-50 characters on
one line and unique in the organization (case-insensitive, archived ones included); `color` is one of `COLORS`. A label
is never removed, only archived: it stays on the tasks that carry it and is offered no more for new ones. A task
carries its labels in its `task.fields` (`agent_platform.customfields`, at most 20).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.customfields import folded, invalid, new_kind_events, posted
from agent_platform.eventio import open_item, seal, uuid_argument
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG

LABEL_KIND = "label.profile"
COLORS = ("gray", "red", "orange", "yellow", "green", "blue", "purple", "pink")
NAME_RE = re.compile("[^\r\n]{1,50}")

Label = dict[str, Any]


BODY_KEYS = frozenset(("name", "color", "archived"))
"""The keys of `body_label_profile` (`additionalProperties: false`)."""


def stored_label(body: Mapping[str, Any]) -> Label | None:
    """`{name, color, archived}` of an opened `label.profile` body, None when it does not fit the contract - also a key
    outside it or an `archived` that is no boolean: a writer would drop it silently (`unusable`)."""
    name, color, archived = body.get("name"), body.get("color"), body.get("archived", False)
    if not BODY_KEYS.issuperset(body) or not isinstance(archived, bool):
        return None
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None:
        return None
    if "color" in body and color not in COLORS:  # absent: no color; null is no color of the closed list
        return None
    return {"name": name, "color": color, "archived": archived}


def newest_labels(events: Iterable[Mapping[str, Any] | None]) -> dict[str, Label]:
    """Label ID -> its newest fitting `label.profile` from opened events in scope order."""
    found: dict[str, Label] = {}
    for opened in events:
        body = opened.get("body") if opened is not None else None
        label = stored_label(body) if isinstance(body, dict) else None
        if opened is not None and label is not None:
            found[str(opened["ref"])] = label
    return found


def _opened(account: Account, org: str) -> list[dict[str, Any] | None]:
    ring = account.keys(org)
    items = new_kind_events(account, org, {"kinds": LABEL_KIND})
    return [open_item(account, org, (ORG, org), item, ring=ring) for item in items]


def labels(account: Account, org: str) -> dict[str, Label]:
    """The labels of the organization by ID."""
    return newest_labels(_opened(account, org))


def unusable(events: Iterable[Mapping[str, Any] | None]) -> set[str]:
    """The labels whose newest verified `label.profile` is locked or does not fit: a change must not build on an
    older one (`label_locked`)."""
    latest: dict[str, bool] = {}
    for opened in events:
        if opened is not None:
            body = opened.get("body")
            latest[str(opened["ref"])] = isinstance(body, dict) and stored_label(body) is not None
    return {ref for ref, usable in latest.items() if not usable}


def find(found: Mapping[str, Label], ref: str) -> str | None:
    """The ID of the label named `ref` (its ID, or its name case-insensitive), None when there is none."""
    return next((key for key, label in found.items() if key == ref or folded(label["name"]) == folded(ref)), None)


def resolve(found: Mapping[str, Label], ref: str, *, offered: bool = False) -> str:
    """The ID of the label named `ref` (`find`); `label_unknown` otherwise, and `label_archived` for an archived one
    when it is to be `offered` for a new use."""
    label_id = find(found, ref)
    if label_id is None:
        raise invalid("label_unknown")
    if offered and found[label_id]["archived"]:
        raise invalid("label_archived")
    return label_id


def named(found: Mapping[str, Label], ids: Iterable[str]) -> list[dict[str, Any]]:
    """The labels `ids` as `{label_id, name, color, archived}` (an unknown ID with its name None)."""
    shown = []
    for label_id in ids:
        label = found.get(label_id, {"name": None, "color": None, "archived": False})
        shown.append({"label_id": label_id, **label})
    return shown


def _checked_name(found: Mapping[str, Label], name: str, label: str | None = None) -> str:
    text = name.strip()
    if NAME_RE.fullmatch(text) is None:
        raise invalid("label_invalid")
    if any(folded(other["name"]) == folded(text) for ref, other in found.items() if ref != label):
        raise invalid("label_taken")
    return text


def _post(account: Account, org: str, label: str, body: Label) -> dict[str, Any]:
    stored = {key: value for key, value in body.items() if value is not None and value is not False}
    posted(account, seal(account, org, (ORG, org), LABEL_KIND, stored, ref=label))
    return {"org_id": org, "label_id": label, **body}


def label_list(account: Account, org: str) -> dict[str, Any]:
    """`label list`: the organization's labels by name (archived ones marked)."""
    found = labels(account, uuid_argument(org))
    listed = sorted(named(found, found), key=lambda row: (folded(row["name"]), row["label_id"]))
    return {"org_id": org, "labels": listed}


def label_create(account: Account, org: str, name: str, color: str | None = None) -> dict[str, Any]:
    """`label create`: a new label of the organization. The names are read past the command's read cache right before
    the write (`Account.fresh_reads`), so a label another writer created meanwhile is `label_taken`."""
    with account.fresh_reads():
        found = labels(account, uuid_argument(org))
    return _post(account, org, uuid7(), {"name": _checked_name(found, name), "color": color, "archived": False})


def label_edit(
    account: Account,
    org: str,
    ref: str,
    *,
    name: str | None = None,
    color: str | None = None,
    archived: bool | None = None,
) -> dict[str, Any]:
    """`label edit`: a new name or color, archived or back (`color ''` removes the color)."""
    if name is None and color is None and archived is None:
        raise invalid("nothing_to_change")
    with account.fresh_reads():  # the newest labels right before the write, past the command's read cache
        opened = _opened(account, uuid_argument(org))
    found = newest_labels(opened)
    label = resolve(found, ref)
    if label in unusable(opened):
        raise invalid("label_locked")
    current = found[label]
    body: Label = {
        "name": current["name"] if name is None else _checked_name(found, name, label),
        "color": current["color"] if color is None else (color or None),
        "archived": current["archived"] if archived is None else archived,
    }
    if body["color"] is not None and body["color"] not in COLORS:
        raise invalid("color_invalid")
    return _post(account, org, label, body)


def created(account: Account, org: str, names: Iterable[str]) -> dict[str, str]:
    """Creates the labels `names` (none of them may exist yet); folded name -> new label ID."""
    made: dict[str, str] = {}
    for name in names:
        result = label_create(account, org, name)
        made[folded(name)] = str(result["label_id"])
    return made


# --- commands ---


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return label_list(account, args.org)


def _create(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return label_create(account, args.org, args.name, args.color)


def _edit(account: Account, args: Any, context: Context) -> dict[str, Any]:
    archived = True if args.archive else False if args.unarchive else None
    return label_edit(account, args.org, args.label, name=args.name, color=args.color, archived=archived)


def register(tree: Tree) -> None:
    group = tree.group("label", "labels of captured tasks (ADR-455)")
    sub = tree.command(
        group,
        "list",
        Account.reading(_list),
        "the labels of an organization (archived ones marked)",
        example="agent-platform label list --org <org_id>",
        words="labels etiketten schlagworte markierung liste tags list",
        then="agent-platform task edit --task <task_id> --label <name>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        group,
        "create",
        Account.reading(_create),
        "a new label of an organization",
        writes=True,
        example='agent-platform label create --org <org_id> --name "security" --color red',
        words="label anlegen etikett schlagwort neu create tag new",
        then="agent-platform task edit --task <task_id> --label security",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--name", required=True, help="one line, at most 50 characters, unique in the organization")
    sub.add_argument("--color", choices=COLORS)
    sub = tree.command(
        group,
        "edit",
        Account.reading(_edit),
        "rename a label, change its color, archive it or offer it again",
        writes=True,
        example="agent-platform label edit --org <org_id> --label security --color orange",
        words="label ändern umbenennen farbe archivieren edit rename color archive tag",
        then="agent-platform label list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--label", required=True, help="the label's ID or name")
    sub.add_argument("--name", help="a new name")
    sub.add_argument("--color", choices=[*COLORS, ""], help="a new color ('' removes it)")
    state = sub.add_mutually_exclusive_group()
    state.add_argument("--archive", action="store_true", help="archive it (it stays on its tasks)")
    state.add_argument("--unarchive", action="store_true", help="offer it again")
