"""`pr name --wg <wg>`: name the pull requests of a workgroup's open links to the hub (ADR-1316 D-2).

A link is an opaque tag (04-crypto.md section 4.11a); the hub learns which pull request it is only from a key holder.
A device names it with its involvement rows (`agent_hub.pulls.linked`); a link stored before, or one whose task was
wiped so that no device can name it any more, is named by a member with write access: this command opens every link of
the workgroup that is open or whose state the hub does not know (`pulls.GOING`; a link without a name is an unknown one,
contracts/changes/PULLS-LINK-STATES.md) with the user's own key of its epoch (`pulls.wg_links`, which verifies the
sealed body against its tag) and posts the repository and number of each opened link to the hub
(`POST /v1/workgroups/{wg}/pr-links/pulls`, at most `BATCH` per request). The hub then reads whether the pull request
ended with its own installation and settles the link by its own state; it deletes nothing, and a link it cannot read
stays unknown (`agent_hub.pulls.linked`). Both lists show one link per pull request (the one that counts for it,
contracts/changes/PR-LINK-SAME.md); the hub gives a named link's name to the other links of a closed task it holds
marked same with it (`linked.spread`), so one run ends a pull request linked under several key epochs as well.

A link the user holds no key of (`locked`), one without a sealed body (`unavailable`) and one that does not verify
(`unverified`) is not named and counted. The answer adds up the hub's counts per request: `named` (stored now),
`unchanged` (named so already), `kept` (a device named it otherwise; the hub keeps that), `no_link` (the link is gone).
Running it again names nothing new (`unchanged`).
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform import pulls
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org

BATCH = 50
"""The most links one request names (the hub's `linked.NAMES_MAX`)."""
COUNTS = ("named", "unchanged", "kept", "no_link")


def _counts(answer: dict[str, Any]) -> dict[str, int]:
    """The hub's counts of one request (`Account.call` answers an object); `response_invalid` for counts of another
    form."""
    found: dict[str, int] = {}
    for key in COUNTS:
        value = answer.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise unverified("response_invalid")
        found[key] = value
    return found


def pr_name(account: Account, wg: str) -> dict[str, Any]:
    """Name the pull requests of the workgroup's open links to the hub (module docstring)."""
    wg = uuid_argument(wg)
    org = find_org(account, wg)
    items, dropped = pulls.wg_links(account, org, wg, None, lists=pulls.GOING)
    named = [item for item in items if item["details"] == "available"]
    totals = dict.fromkeys(COUNTS, 0)
    for start in range(0, len(named), BATCH):
        body = {
            "items": [
                {"epoch": item["epoch"], "tag": item["tag"], "repo": item["repo"], "number": item["number"]}
                for item in named[start : start + BATCH]
            ]
        }
        answer = _counts(account.call("POST", f"/v1/workgroups/{segment(wg)}/pr-links/pulls", body))
        for key in COUNTS:
            totals[key] += answer[key]
    return {
        "wg_id": wg,
        "open_links": len(items) + dropped,
        "sent": len(named),
        **totals,
        "locked": sum(1 for item in items if item["details"] == "locked"),
        "unavailable": sum(1 for item in items if item["details"] == "unavailable"),
        "unverified": dropped,
    }


def _name(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_name(account, args.wg)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "name",
        _name,
        "name the pull requests of a workgroup's open links to the hub, so it settles the links whose pull request"
        " ended by its own read (for links stored before, also of wiped tasks; deletes nothing)",
        writes=True,
        example="agent-platform pr name --wg <wg_id>",
        words="benennen offene links pullrequest erledigt gemergt geschlossen zählen alt gelöscht name settle stale"
        " merged closed open count wiped",
        then="agent-platform pr list --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True, help="the workgroup whose open links to name")
