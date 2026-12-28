"""Whether the hub leads the pull requests of a workgroup (owner order of 2026-12-28): a setting of the workgroup, off
by default. On, the hub leads every open pull request of the workgroup's tasks and switches the working mode
`coordinator` on by itself where nobody leads one; off, it switches no mode on by itself.

- `wg hub-leads --wg <wg>`: the setting as the hub keeps it (`GET /v1/workgroups/{wg}/hub-leads`, members of the
  workgroup).
- `wg hub-leads --wg <wg> --on|--off`: the same route's `PUT {"enabled": bool}`, which answers the same form. Only an
  admin of the organization sets it; the hub refuses everyone else and an archived workgroup with `forbidden`, an
  unknown workgroup with `not_found` and an agent that acts as a platform session with `mode_needs_instruction` (a
  session never sets it). The tool decides none of it.

The answer is `{wg_id, enabled, set_by, set_at}`: `set_by` and `set_at` are null together while nobody ever set it.
An answer of another form is `response_invalid`; an invalid workgroup ID is refused before any request.
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import TIME, segment
from agent_runner.crypto.ids import is_uuid7

KEYS = frozenset({"enabled", "set_by", "set_at"})


def _setting(answer: object) -> dict[str, Any]:
    """The workgroup's setting as the hub serves it (module docstring), else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != KEYS or not isinstance(answer["enabled"], bool):
        raise unverified("response_invalid")
    by, at = answer["set_by"], answer["set_at"]
    never = by is None and at is None
    if not never and not (is_uuid7(by) and isinstance(at, str) and TIME.fullmatch(at)):
        raise unverified("response_invalid")
    return {"enabled": answer["enabled"], "set_by": by, "set_at": at}


def wg_hub_leads(account: Account, wg: str, enabled: bool | None) -> dict[str, Any]:
    """The workgroup's setting: shown without a change (`enabled` None), else set (module docstring)."""
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument", reason="wg")
    target = f"/v1/workgroups/{segment(wg)}/hub-leads"
    answer = account.call("GET", target) if enabled is None else account.call("PUT", target, {"enabled": enabled})
    return {"wg_id": wg, **_setting(answer)}


def _wg(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    enabled = True if args.on else False if args.off else None
    return wg_hub_leads(account, args.wg, enabled)


def register(tree: Tree) -> None:
    group = tree.group("wg", "workgroups")
    sub = tree.command(
        group,
        "hub-leads",
        _wg,
        "whether the hub leads the workgroup's pull requests (the coordinator on the hub; off by default): shown;"
        " set with --on or --off by admins of the organization, never by a session",
        writes=True,
        example="agent-platform wg hub-leads --wg <wg_id>",
        words="hub führt leitet pull requests pullrequests koordinator arbeitsgruppe einstellung lead leads"
        " coordinator workgroup setting",
        then="agent-platform pr list --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True)
    switch = sub.add_mutually_exclusive_group()
    switch.add_argument("--on", action="store_true", help="the hub leads the workgroup's pull requests (admins)")
    switch.add_argument("--off", action="store_true", help="the hub no longer leads them (admins)")
