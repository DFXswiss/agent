"""The unique name of an organization in its addresses (ADR-2813; twin of the web client's setting of the organization).

An organization can have one name that is unique on the platform; its links then carry the name instead of the ID
(`<origin>/o/<unique name>/…`, `weblinks.org_url`). Unlike the display name of `org rename`, which is sealed and which
the hub cannot read, the unique name is part of addresses, so the platform reads it and so does everybody who gets such
a link. An address with the ID or with a former name leads to the organization for ever, so a former name stays with
the organization that had it.

- `org unique-name --org` (`shown`): the organization's entry of `GET /v1/me`, the only place that resolves names:
  `unique_name` (null: none), `former_names` and `address`, the address its pages start with. A hub from before the
  names sends neither field, which reads as no name.
- `--set NAME` and `--clear` (`change`; admins): `PUT /v1/orgs/{org}/unique-name {unique_name}`. The hub decides
  everything: it stores capitals in lower case and refuses a name out of form (`invalid_argument`
  `unique_name_invalid`), one that belongs or belonged to another organization (`hub_refused` `name_taken`), a name
  beyond the 20 different ones an organization may have over time (`names_limit`) and a caller who is no admin
  (`not_admin`). The entry is read first: an organization the user is not in is `not_found`, and a hub from before the
  names is `hub_outdated` with nothing sent. The links of the same command take the new name from the hub's answer.

Every failure names the organization (`errors.for_org`), so the commands of its `next` do too.
"""

from __future__ import annotations

from typing import Any

from agent_platform import weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError, for_org
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import name_fields, own_entry

FIELD = "unique_name"
CONFLICTS = ("name_taken", "names_limit")
"""`detail.reason` of the hub's `409 conflict`, each shown as the `reason` of the refusal."""


def _entry(account: Account, org: str) -> dict[str, Any]:
    """The organization's entry of `GET /v1/me` (`not_found` when the user is not in it)."""
    entry = own_entry(account, org)
    if entry is None:
        raise PlatformError("not_found")
    return entry


def _answer(account: Account, org: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {"org_id": org, **name_fields(entry), "address": weblinks.org_url(account, org)}


def shown(account: Account, org: str) -> dict[str, Any]:
    """`org unique-name --org` (module docstring)."""
    return _answer(account, org, _entry(account, org))


def _refused(error: PlatformError) -> PlatformError:
    """The refusal of `PUT /v1/orgs/{org}/unique-name` as the tool shows it (module docstring)."""
    code, reason, pointers = error.fields.get("hub_error"), error.detail.get("reason"), error.detail.get("pointers")
    if code == "forbidden":
        return PlatformError("not_admin", **error.fields)
    if code == "conflict" and reason in CONFLICTS:
        return PlatformError("hub_refused", **{**error.fields, "reason": reason})
    if code == "params_invalid" and isinstance(pointers, list) and f"/{FIELD}" in pointers:
        return PlatformError("invalid_argument", **{**error.fields, "reason": "unique_name_invalid"})
    return error


def change(account: Account, org: str, name: str | None) -> dict[str, Any]:
    """`org unique-name --set NAME` or `--clear` (`name` None), the state after it as the hub answers it."""
    if FIELD not in _entry(account, org):
        raise PlatformError("hub_refused", reason="hub_outdated")
    try:
        answer = account.call("PUT", f"/v1/orgs/{segment(org)}/unique-name", {FIELD: name})
    except PlatformError as error:
        raise _refused(error) from None
    stored = answer.get(FIELD, "")
    if answer.get("org_id") != org or not (stored is None or (isinstance(stored, str) and stored)):
        raise unverified("response_invalid")
    account.learn_unique_name(org, stored)
    return _answer(account, org, answer)


def _org_unique_name(account: Account, args: Any, context: Context) -> dict[str, Any]:
    org = uuid_argument(args.org)
    with for_org(org):
        if args.set is not None or args.clear:
            return change(account, org, args.set)
        return shown(account, org)


def register(tree: Tree) -> None:
    sub = tree.command(
        tree.group("org", "organizations"),
        "unique-name",
        _org_unique_name,
        "the organization's unique name in its links (/o/<name> instead of its ID); --set and --clear change it"
        " (admins). It is part of addresses and readable by the platform, unlike the encrypted display name",
        writes=True,
        example="agent-platform org unique-name --org <org_id> --set acme",
        words="eindeutiger kurzname adresse url organisation slug vanity short address unique organization",
        then="agent-platform org unique-name --org <org_id>",
    )
    sub.add_argument("--org", required=True, help="the organization's ID")
    choice = sub.add_mutually_exclusive_group()
    choice.add_argument(
        "--set",
        metavar="NAME",
        help="the new name: 2 to 40 letters a-z, digits and hyphens, no hyphen at either end (capitals are stored in"
        " lower case); links with the ID and with former names keep working",
    )
    choice.add_argument("--clear", action="store_true", help="remove the name: links carry the ID again")
