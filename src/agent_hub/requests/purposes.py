"""Which device serves which purpose of a device request (03-api.md section 4.1; rule E-58: computed once, here, and
shown by the web client and the agent tool alike).

`can` - every row of `GET /v1/me/devices` names the purposes its device can serve by the features it announced on its
last live-channel connection (`agent_hub.device.features`):

- `github_sign_in`: it runs a GitHub sign-in (`github.device_flow` or `github.operator`), or it is an older runner that
  announces no GitHub ways at all (no `github.ways`; KOR-65);
- `github_oauth_app`: it runs the OAuth App's sign-in (`github.oauth_app`, KOR-65);
- `subscription_login`: it runs the login of a subscription (`subscriptions`), unless it announced that its login
  program is missing (`login.cli_missing`: every login there would end at once with `login_cli_failed`; it serves none
  of the three subscription purposes then);
- `subscription_parallel`: it runs those logins side by side (`subscriptions` and `subscriptions.parallel`, KOR-73);
- `subscription_screen`: it shows such a login on a screen (`subscriptions`, `subscriptions.parallel` and `vnc`,
  ADR-106).

`purpose` - with the query `purpose` (and the optional `org`, `wg` and `task`) the hub chooses the device:

- the purpose `request` is served by every device, `pull_status` (KOR-48) by the devices assigned to the workgroup
  `wg` (required) and the device of the task's main session, every other purpose by the devices that `can` serve it;
- `org` keeps only the rows of that organization (a company account's connection, KOR-47);
- `task` (a task the caller reads, `404 not_found` otherwise) names the device of its current main session;
- the order: the task's device first, then the devices that serve the purpose, then online ones, then those assigned
  to `wg`, then by device ID (ascending); the rows of one device stay together;
- `preferred`: the first device that serves the purpose and is online - for `pull_status` the first that serves it,
  online or not (a pull-status read waits for its device) - or null;
- `in_wg` on every row while `wg` is given: the device is assigned to `wg` for the caller (in any of its rows).

The clients keep only their own check of the device keys against the verified logs (zero trust): a preferred device
whose keys the verified logs do not confirm is not used.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import rows

Connection = psycopg.Connection[Any]
GITHUB_SIGN_IN = "github_sign_in"
GITHUB_OAUTH_APP = "github_oauth_app"
SUBSCRIPTION_LOGIN = "subscription_login"
SUBSCRIPTION_PARALLEL = "subscription_parallel"
SUBSCRIPTION_SCREEN = "subscription_screen"
REQUEST = "request"
PULL_STATUS = "pull_status"
CAPABILITIES = (GITHUB_SIGN_IN, GITHUB_OAUTH_APP, SUBSCRIPTION_LOGIN, SUBSCRIPTION_PARALLEL, SUBSCRIPTION_SCREEN)
PURPOSES = frozenset({REQUEST, PULL_STATUS, *CAPABILITIES})
WAYS = "github.ways"
SIGN_IN = frozenset({"github.device_flow", "github.operator"})
OAUTH_APP = "github.oauth_app"
SUBSCRIPTIONS = "subscriptions"
PARALLEL = "subscriptions.parallel"
SCREEN = "vnc"
LOGIN_CLI_MISSING = "login.cli_missing"


def can(features: list[str] | tuple[str, ...]) -> list[str]:
    """The purposes a device with these announced features can serve, in the order of `CAPABILITIES`."""
    announced = set(features)
    logins = SUBSCRIPTIONS in announced and LOGIN_CLI_MISSING not in announced
    served = {
        GITHUB_SIGN_IN: WAYS not in announced or bool(announced & SIGN_IN),
        GITHUB_OAUTH_APP: OAUTH_APP in announced,
        SUBSCRIPTION_LOGIN: logins,
        SUBSCRIPTION_PARALLEL: logins and PARALLEL in announced,
        SUBSCRIPTION_SCREEN: logins and PARALLEL in announced and SCREEN in announced,
    }
    return [purpose for purpose in CAPABILITIES if served[purpose]]


def task_device(connection: Connection, user: UUID, task: UUID) -> str | None:
    """The device of the current main session of a task the user reads (None without one); `404 not_found` for an
    unknown task or one the user may not read."""
    found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
    if found is None or not rights.can(connection, user, rights.TASK_READ, wg_id=found[0]):
        raise HubError("not_found")
    main = cast(dict[str, Any], rows.task_json(connection, task))["main_session_id"]
    row = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (main,)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def choose(
    items: list[dict[str, Any]], purpose: str, *, org: str | None, wg: str | None, first: str | None
) -> tuple[list[dict[str, Any]], str | None]:
    """The rows of `GET /v1/me/devices` for `purpose` in the hub's order and the preferred device (module docstring);
    `items` carry `can`."""
    kept = [item for item in items if org is None or item["org_id"] == org]
    in_wg = {item["device_id"] for item in kept if wg is not None and wg in item["wg_ids"]}

    def serves(device: str, capable: list[str]) -> bool:
        if purpose == REQUEST:
            return True
        if purpose == PULL_STATUS:
            return device == first or device in in_wg
        return purpose in capable

    def key(item: dict[str, Any]) -> tuple[bool, bool, bool, bool, str]:
        device = item["device_id"]
        return (device != first, not serves(device, item["can"]), not item["online"], device not in in_wg, device)

    ordered = sorted(kept, key=key)
    if wg is not None:
        ordered = [{**item, "in_wg": item["device_id"] in in_wg} for item in ordered]
    preferred = next(
        (
            item["device_id"]
            for item in ordered
            if serves(item["device_id"], item["can"]) and (purpose == PULL_STATUS or item["online"])
        ),
        None,
    )
    return ordered, preferred
