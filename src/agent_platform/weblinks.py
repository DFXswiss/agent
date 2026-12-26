"""The link of a task's page in the web client: the one place that builds it (11-agent-access.md section 8.4).

Every result of the tool that names one task carries `url` beside the `task_id` it links to (the list:
11-agent-access.md before section 8.4): the absolute address `<origin>/o/<unique name or org_id>/t/<task_id>`, with the
organization's unique name where one is set (ADR-2813, `Account.unique_name`) and its ID otherwise; both lead to the
page, also after the name changed. `org_url` builds the organization's part, `task_url` the task's link, `linked` for
a row that names its organization, `of_task` for a task known by its ID alone (one read of its row), `first` for a
command about one task (the link read before its write) and `beside` places it after `task_id`. The web client is served
by the hub itself (`agent_hub.static_routes`), so the origin is the hub's address the account signs in with
(`Account.origin`). An agent gives its user this link when it reports a task, never the bare ID (`guide.md`, "Tasks").
The page leads a browser that is signed out through the sign-in and back to the task (`web/src/ui/shell/guard.ts`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast
from urllib.parse import quote

from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org

FIELD = "url"
"""The name of the field beside `task_id` (the one name of every result)."""
REPORT = "(tell your user the task by its `url`, the link of its page, never by the bare ID)"
"""The part of the next step of every command that creates or starts a task (`then` of the command tree)."""


def org_url(account: Account, org: str) -> str:
    """`<origin>/o/<unique name or org_id>`, the address every page of the organization starts with."""
    return f"{account.origin.rstrip('/')}/o/{quote(account.unique_name(org) or org, safe='')}"


def task_url(account: Account, org: object, task: object) -> str | None:
    """`<origin>/o/<unique name or org_id>/t/<task>`, the page of the task in the web client; None when the
    organization or the task is not known as text (a row that names neither gets no link that leads nowhere)."""
    if not isinstance(org, str) or not org or not isinstance(task, str) or not task:
        return None
    return f"{org_url(account, org)}/t/{quote(task, safe='')}"


def linked(account: Account, org: object, row: Mapping[str, Any]) -> dict[str, Any]:
    """`{url}` of the task the object `row` names by its `task_id` (spread it beside that `task_id`)."""
    return {FIELD: task_url(account, org, row.get("task_id"))}


def of_task(account: Account, task: str) -> dict[str, Any]:
    """`{url}` of a task a command knows by its ID alone: the task's row from the hub (`GET /v1/tasks/{task}`, which
    must name the task and a workgroup, else `response_invalid`) and its organization, the one the row names, else the
    one of its workgroup (`orgs.find_org`). A command that writes calls it before its write, so a refused read writes
    nothing."""
    answer = account.call("GET", f"/v1/tasks/{segment(task)}")
    row = answer.get("task") if isinstance(answer, dict) else None
    wg = row.get("wg_id") if isinstance(row, dict) and row.get("task_id") == task else None
    if not isinstance(wg, str):
        raise unverified("response_invalid")
    return {FIELD: task_url(account, org_of(account, cast(dict[str, Any], row)), task)}


def org_of(account: Account, row: Mapping[str, Any]) -> str:
    """The organization of a task row: the one it names (`org_id`), else the one of its workgroup (`orgs.find_org`,
    the row's `wg_id` checked by its caller)."""
    org = row.get("org_id")
    return org if isinstance(org, str) else find_org(account, str(row["wg_id"]))


def first(
    account: Account,
    task: str,
    work: Callable[[], dict[str, Any]],
    refused: Callable[[PlatformError], PlatformError] | None = None,
) -> dict[str, Any]:
    """The answer of a command about one task with the task's link beside its `task_id`: the ID is checked and the link
    read (`of_task`) before `work` runs, so a refused read writes nothing; `refused` turns the refusal of that read into
    the command's own (for example its `not_found` reason)."""
    checked = uuid_argument(task)
    try:
        link = of_task(account, checked)
    except PlatformError as error:
        raise (error if refused is None else refused(error)) from None
    return beside(work(), link)


def beside(found: Mapping[str, Any], link: Mapping[str, Any]) -> dict[str, Any]:
    """`found` with `link` (`{url}`) right after its `task_id`, at the end when it has none."""
    shown: dict[str, Any] = {}
    for key, value in found.items():
        shown[key] = value
        if key == "task_id":
            shown.update(link)
    return shown if FIELD in shown else {**shown, **link}
