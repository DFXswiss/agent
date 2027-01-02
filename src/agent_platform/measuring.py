"""The measuring runs of develop in the agent tool (ADR-2852; 03-api.md section 4.22).

- `measure start --org ORG [--repo <owner/name>|<alias>]`: an org admin starts a run of one repository or of every
  measured one; `joined` true names the run that was under way already.
- `measure list --org ORG [--before RUN] [--nights-before NIGHT] [--nights-sort newest|oldest] [--given-from PLACE]`:
  the newest runs with their state and the counts of their VMs and rows, and the repositories a run can be started for;
  `stands` of a run that makes no progress says since when (`since`), when the hub noticed (`at`) and why as of that
  time (`reason`), else it is null; `stands_failed` says since when the hub fails to write that and by which error
  (`since`, `reason`), else it is null; `lacks` names the repository whose source GitHub refused for good (`repo`,
  `alias`) and the code of that refusal (`reason`), for which the hub ended VMs of the run, else it is null;
  `next_before` is the `--before` of the next page. `nights` are the nights in
  which a measured repository got no run, the newest first or in the order of `--nights-sort`, each with its `reason`;
  `next_nights_before` is the `--nights-before` of their next page, which needs the same `--nights-sort` as the page
  before. `given_up` are the rows of develop that are too old soon or already (`due_at`) and that need a person: their
  `total` and ten a page, the first that is too old first. With the `reason` `to_merge` the new result waits in the open
  pull request `number`, to be merged by `due_at`. With `lists_refused` or `lists_not_read` no run can start, because
  the hub refused a list of the repository or could not read its lists. With `not_placed` the run is under way, but for
  an hour its VM was not there; the hub goes on trying, and `no_room` or `too_late` may name such a row once the hub
  gave its VM up. For the others the hub starts no further run after the `tries`, and `reason` is that of the last one.
  `next_given_from` is the `--given-from` of their next page.
  A run with neither `night` nor `started_by` renews rows before they are too old. `note` says that no run starts while
  the organization has measured repositories and no setting.
- `measure stop --org ORG RUN`: an org admin stops a run; the results it has stay.
- `measure setting --org ORG --task TASK [--free PERCENT]`: an org admin names the task the VMs belong to and are billed
  to, without which no run starts, and the share of each device's VM memory they leave free for other work.
  `[--device-vms N] [--device-cores N] [--total-vms N] [--total-cores N]`: the most VMs and cores that run at the same
  time, on one device and in all. `[--renew-hours N]`: how many hours before a row of develop is too old the hub renews
  it by itself. What is not named keeps its value, the free share as well; a first setting begins with 30 percent, the
  hub's own bounds and 24 hours.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.attention import _org as member_org
from agent_platform.commands import Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.repos import ALIAS_RE, REPO_RE
from agent_runner.crypto.ids import is_uuid7

NUMBERS = {
    "device_vms": (1, 4, "the most VMs on one device at the same time"),
    "device_cores": (1, 6, "the most cores of the VMs on one device at the same time"),
    "total_vms": (1, 32, "the most VMs on all devices together at the same time"),
    "total_cores": (16, 64, "the most cores of the VMs on all devices together at the same time"),
    "renew_hours": (4, 48, "how many hours before a row of develop is too old the hub renews it"),
}
"""The numbers of the setting beside the free share: the least and the largest value of each and what it says. A run may
need a VM of 16 cores, so fewer in all would leave its rows unmeasured."""
FREE_HELP = "percent of each device's VM memory left free, 0 to 90; kept as it is when not named, at first 30"
NO_SETTING = (
    "No measuring run of these repositories starts, neither at night nor by hand: an organization admin has to name the"
    " task its VMs belong to first (agent-platform measure setting --org <org_id> --task <task_id>)."
)


def _run(argument: str, value: str) -> str:
    if not is_uuid7(value):
        raise PlatformError("invalid_argument", argument=argument)
    return value


def _rows(answer: dict[str, Any], *names: str) -> dict[str, Any]:
    """The answer when each of `names` is a list of objects, as the contract has it."""
    for name in names:
        rows = answer.get(name)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise unverified("response_invalid")
    return answer


def start(account: Account, org: str, repo: str | None) -> dict[str, Any]:
    """`measure start` (module docstring)."""
    if repo is not None and not (REPO_RE.fullmatch(repo) or ALIAS_RE.fullmatch(repo)):
        raise PlatformError("invalid_argument", argument="repo", value=repo)
    org = member_org(account, org)
    answer = _rows(account.call("POST", f"/v1/orgs/{segment(org)}/measuring-runs", {"repo": repo}), "runs")
    return {"runs": answer["runs"]}


def runs(
    account: Account,
    org: str,
    before: str | None,
    nights_before: str | None,
    nights_sort: str | None,
    *,
    given_from: int | None,
) -> dict[str, Any]:
    """`measure list` (module docstring). A hub from before the nights or the renewal answers without them."""
    asked = {"before": before, "nights_before": nights_before}
    params = {name: _run(name, value) for name, value in asked.items() if value is not None}
    if nights_sort is not None:
        params["nights_sort"] = nights_sort
    if given_from is not None:
        if not 1 <= given_from <= 999_999:
            raise PlatformError("invalid_argument", argument="given-from", value=str(given_from))
        params["given_from"] = str(given_from)
    query = "?" + urlencode(params) if params else ""
    org = member_org(account, org)
    absent = {"nights": [], "given_up": {"total": 0, "rows": []}}
    answer = {**absent, **account.call("GET", f"/v1/orgs/{segment(org)}/measuring-runs{query}")}
    _rows(answer, "runs", "nights", "repositories")
    places = ("next_before", "next_nights_before", "next_given_from")
    shown = {name: answer.get(name) for name in ("runs", "nights", "given_up", "repositories", "setting", *places)}
    if answer["repositories"] and answer.get("setting") is None:
        shown["note"] = NO_SETTING
    return shown


def stop(account: Account, org: str, run: str) -> dict[str, Any]:
    """`measure stop` (module docstring)."""
    run = _run("run", run)
    org = member_org(account, org)
    answer = account.call("POST", f"/v1/orgs/{segment(org)}/measuring-runs/{segment(run)}/stop", {})
    return {"id": answer.get("id"), "stopped": answer.get("stopped")}


def setting(account: Account, org: str, task: str, free: int | None, numbers: dict[str, int | None]) -> dict[str, Any]:
    """`measure setting` (module docstring); `numbers` by the names of `NUMBERS`. One that is None is not named."""
    task = _run("task", task)
    if free is not None and not 0 <= free <= 90:
        raise PlatformError("invalid_argument", argument="free", value=str(free))
    named = {name: value for name, value in numbers.items() if value is not None}
    for name, value in named.items():
        least, most, _what = NUMBERS[name]
        if not least <= value <= most:
            raise PlatformError("invalid_argument", argument=name.replace("_", "-"), value=str(value))
    org = member_org(account, org)
    body = {"task_id": task, **({} if free is None else {"free_percent": free}), **named}
    answer = account.call("PUT", f"/v1/orgs/{segment(org)}/measuring-setting", body)
    return {name: answer.get(name) for name in ("task_id", "free_percent", *NUMBERS)}


def register(tree: Tree) -> None:
    group = tree.group("measure", "the measuring runs of develop: every test run and every endpoint of a repository")
    sub = tree.command(
        group,
        "start",
        lambda account, args, context: start(account, args.org, args.repo),
        "measure develop of one repository, or of all without --repo (org admins); joins a run under way",
        writes=True,
        example="agent-platform measure start --org <org_id> [--repo <owner/name>]",
        words="messlauf starten messen tests endpunkte nightly measuring run start develop",
        then="agent-platform measure list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--repo", help="only this repository, owner/name or alias")
    sub = tree.command(
        group,
        "list",
        lambda account, args, context: runs(
            account, args.org, args.before, args.nights_before, args.nights_sort, given_from=args.given_from
        ),
        "the measuring runs with state and counts, the nights without one, and the repositories that can be measured",
        example="agent-platform measure list --org <org_id>",
        words="messläufe messlauf stand stillstand ergebnis nacht ohne grund measuring runs progress standstill night",
        then="agent-platform measure stop --org <org_id> <run_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--before", help="the next_before of the page before")
    sub.add_argument(
        "--nights-before", help="the next_nights_before of the page before, with the same --nights-sort as that page"
    )
    sub.add_argument("--nights-sort", choices=("newest", "oldest"), help="which nights come first (default newest)")
    sub.add_argument("--given-from", type=int, help="the next_given_from of the page before, for the rows of given_up")
    sub = tree.command(
        group,
        "stop",
        lambda account, args, context: stop(account, args.org, args.run),
        "stop a measuring run (org admins); the results it has stay",
        writes=True,
        example="agent-platform measure stop --org <org_id> <run_id>",
        words="messlauf stoppen abbrechen anhalten measuring run stop cancel",
        then="agent-platform measure list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("run")
    sub = tree.command(
        group,
        "setting",
        lambda account, args, context: setting(
            account, args.org, args.task, args.free, {name: getattr(args, name) for name in NUMBERS}
        ),
        "the task the VMs of the measuring runs belong to, and how much of the devices they may use (org admins)",
        writes=True,
        example="agent-platform measure setting --org <org_id> --task <task_id> [--free 30]",
        words="messlauf einstellung aufgabe platz frei grenze kerne measuring run setting task free share bound cores",
        then="agent-platform measure start --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--task", required=True, help="a task of the organization that has a main session")
    sub.add_argument("--free", type=int, help=FREE_HELP)
    for name, (least, most, what) in NUMBERS.items():
        sub.add_argument(
            f"--{name.replace('_', '-')}",
            type=int,
            help=f"{what}, {least} to {most}; kept as it is when not named",
        )
