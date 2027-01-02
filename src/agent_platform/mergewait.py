"""What an auto-merge that is `merging` waits for (ADR-1660 section 4): the live merge request the hub keeps for the
pull request, `GET /v1/workgroups/{wg}/merge-requests?repo=&number=&state=live&limit=1`, with its reason and the time
it was asked for (`created_at`), since when it waits.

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

MERGING = "merging"
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")


def line(request: dict[str, Any] | None) -> str | None:
    """The words behind `Auto-merge: merging`: the reason of the hub's waiting merge request and since when it waits;
    None without a reason."""
    if request is None or request["reason"] is None:
        return None
    since = request["created_at"]
    return str(request["reason"]) + ("" if since is None else f", waits since {since[:10]} {since[11:16]} UTC")


def read(account: Account, wg: str, repo: str, number: int) -> dict[str, Any] | None:
    """The live merge request of the pull request as `{id, state, reason, created_at}`, None when there is none or it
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
    return {
        "id": found["id"],
        "state": found.get("state"),
        "reason": _matching(_CODE, found.get("reason")),
        "created_at": _matching(_TIME, found.get("created_at")),
    }


def _matching(form: re.Pattern[str], value: object) -> str | None:
    return value if isinstance(value, str) and form.fullmatch(value) else None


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
