"""What an auto-merge that is `merging` waits for (ADR-1660 section 4): the live merge request the hub keeps for the
pull request, `GET /v1/workgroups/{wg}/merge-requests?repo=&number=&state=live&limit=1`, with its reason and, while it
waits behind another pull request that changes one of its files, which one (`waits_behind`).

`pr show` asks it for each link whose `auto_merge` is `merging` and for no other. The tool shows what the hub answered
and computes nothing (KONZEPT E-58); a read that fails is named as not read and never fails the command."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.hub import segment

BEHIND_KEYS = frozenset({"number", "since", "waits_since", "turn_by"})
"""The keys of `merge_request.waits_behind` (contracts/api/objects.json)."""
MERGING = "merging"
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")


def is_behind(value: object) -> bool:
    """`waits_behind` of a merge request in the contract's form: the pull request ahead and since when it is, then since
    when this one waits and until when at most. A key a later hub adds is no error."""
    if not isinstance(value, dict) or not set(value) >= BEHIND_KEYS:
        return False
    number = value["number"]
    times = (value[key] for key in ("since", "waits_since", "turn_by"))
    return (
        isinstance(number, int)
        and not isinstance(number, bool)
        and number >= 1
        and all(isinstance(at, str) and _TIME.fullmatch(at) is not None for at in times)
    )


def _minute(at: str) -> str:
    return f"{at[:10]} {at[11:16]} UTC"


def line(request: dict[str, Any] | None) -> str | None:
    """The words behind `Auto-merge: merging`: the reason of the hub's waiting merge request, with the pull request it
    waits behind; None without a reason."""
    if request is None or request["reason"] is None:
        return None
    behind = request["waits_behind"]
    if behind is None:
        return str(request["reason"])
    return (
        f"{request['reason']}: waits behind #{behind['number']}, which goes first since {_minute(behind['since'])};"
        f" waits since {_minute(behind['waits_since'])}, its turn comes by {_minute(behind['turn_by'])} at the latest"
    )


def read(account: Account, wg: str, repo: str, number: int) -> dict[str, Any] | None:
    """The live merge request of the pull request as `{id, state, reason, waits_behind}`, None when there is none or it
    could not be read (module docstring)."""
    query = urlencode({"repo": repo, "number": number, "state": "live", "limit": 1})
    try:
        answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/merge-requests?{query}")
    except PlatformError as error:
        refusals.not_read("merge_request", error, wg_id=wg)
        return None
    rows = answer.get("requests")
    found = rows[0] if isinstance(rows, list) and rows else None
    if not isinstance(found, dict) or not isinstance(found.get("id"), str):
        return None
    reason, behind = found.get("reason"), found.get("waits_behind")
    ahead = behind if isinstance(behind, dict) and is_behind(behind) else None
    return {
        "id": found["id"],
        "state": found.get("state"),
        "reason": reason if isinstance(reason, str) and _CODE.fullmatch(reason) else None,
        "waits_behind": None if ahead is None else {key: ahead[key] for key in sorted(BEHIND_KEYS)},
    }


def with_request(account: Account, link: dict[str, Any]) -> dict[str, Any]:
    """An opened link of `pr show` with `merge_request` and, where it names a reason, the longer `auto_merge_line`; any
    other link as it is, without a read."""
    merge = link.get("auto_merge")
    if merge is None or merge["state"] != MERGING or not isinstance(link.get("number"), int):
        return link
    found = read(account, str(link["wg_id"]), str(link["repo"]), link["number"])
    words = line(found)
    shown = link["auto_merge_line"] if words is None else f"{link['auto_merge_line']} - {words}"
    return {**link, "merge_request": found, "auto_merge_line": shown}
