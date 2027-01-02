"""Which device serves which purpose of a device request (03-api.md section 4.1; rule E-58: computed once, here, and
shown by the web client and the agent tool alike).

`can` - every row of `GET /v1/me/devices` names the purposes its device can serve by the features it announced on its
last live-channel connection (`agent_hub.device.features`):

- `github_sign_in`: it runs a GitHub sign-in (`github.device_flow` or `github.operator`), or it is an older runner that
  announces no GitHub ways at all (no `github.ways`; KOR-65);
- `github_oauth_app`: it runs the OAuth App's sign-in (`github.oauth_app`, KOR-65);
- `subscription_login`: it runs the login of a subscription (`subscriptions`) and stores it with the sealed address of
  its account (`subscriptions.addresses`, ADR-1892 section 6e; every purpose of a subscription login needs it, because
  the hub refuses the write of an older runner, which sends none), unless it announced that its login program is
  missing (`login.cli_missing`: every login there would end at once with `login_cli_failed`; it serves none of the
  three subscription purposes then). This and the five login purposes below need a device that **hosts logins** as
  well (`HOSTS_LOGINS_SQL`, owner decision of 2027-01-02, ADR-538 section 2): a login runs in an ordinary work VM of a
  runner device, so a device that reports no work VMs and a central executor serve none of them;
- `subscription_parallel`: it runs those logins side by side (`subscriptions` and `subscriptions.parallel`, KOR-73);
- `subscription_screen`: it shows such a login on a screen (`subscriptions`, `subscriptions.parallel` and `vnc`,
  ADR-106);
- `program_login`: it runs the second agent program's subscription login (`login.program`: its runner handles
  `program.login` and the program's login command is there, `agent_hub.device.features.PROGRAM_LOGIN`; and
  `subscriptions.addresses`) - announced by the runner itself, so an older runner without that login is never chosen
  for it;
- `program_parallel`: that login takes every option of the first program's (the same and `login.program_options`, the
  owner's order of 2026-12-27) - the second program's twin of `subscription_parallel`: the automatic login, the
  record's own mailbox and its check, the registration;
- `program_screen`: it shows such a login on a screen (and `vnc`) - the twin of `subscription_screen`;
- `release_review`: it submits the GitHub approval of a release through the platform's GitHub App
  (`github.release_review`, ADR-1821 section 7) - every runner of the release announces it, but only a central executor
  is chosen for it (`choose`, below);
- `person_act`: it carries out an act of a person on GitHub through the person's own account (`github.person_act`,
  ADR-3726), a central executor only as well.

`purpose` - with the query `purpose` (and the optional `org`, `wg` and `task`) the hub chooses the device:

- the purposes `request` and `credential_check` (`credential.check`, `mailbox.check`) are served by every device,
  every other purpose by the devices that `can` serve it (no device reads the state of a pull request: the hub keeps
  it, ADR-1137, ADR-1316);
- `org` keeps only the rows of that organization (a company account's connection, KOR-47); for a subscription purpose
  (`ORG_KEY_PURPOSES`: the three of the first program's subscription and the three of the second's, the login of the
  organization's subscription of the second program, ADR-1882 amendment of 2026-12-21) of an active admin of `org`
  while the switch `org_subscriptions` is on, the rows of that organization are the devices that hold its credential
  key now (ADR-1892: the devices a login of its subscription goes to, also for an admin admitted without consent or
  without own workgroup access; for the second program the same devices, ADR-1882 amendment of 2026-12-23), with `can`,
  presence and the runner-version rule as for every row;
- `task` (a task the caller reads, `404 not_found` otherwise) names the device of its current main session;
- the order: the task's device first, then the devices that serve the purpose, then online ones, then those assigned
  to `wg`, then by device ID (ascending); the rows of one device stay together;
- `preferred`: the first device that serves the purpose and is online, or null;
- `in_wg` on every row while `wg` is given: the device is assigned to `wg` for the caller (in any of its rows);
- `central` (rule E-62, ADR-538 section 4, step P1): for a purpose that needs a credential (every one but `request` and
  the logins of a subscription, `CENTRAL_PURPOSES`), a central executor that takes device requests
  (`agent_hub.central.store`, feature `central.requests`) and serves the purpose - online and able to (`can`;
  `credential_check` needs no feature) - becomes `preferred` and comes first in place of a platform device, also when no
  device was preferred. A device of an organization that would be preferred keeps its place (the recorded exception of
  ADR-538 section 6 until D-538-1). Without such an executor nothing changes. A login of a subscription goes to a
  runner device, whose work VMs it runs in: an executor takes none in a device's place.
- `model_access` (ADR-1027, rule E-62): the check of the model-access records that never go through a runner device
  (`model.check`) and the subscription login of the family `google` - only the rows of central executors that take
  device requests, online first; `preferred` the first online one, else null (the hub refuses such a request to any
  other device, `agent_hub.requests.store.require_central`, and refuses a `model.login` at all until the owner
  decides). The second agent program's subscription login (the request kind `program.login`) takes the `program_*` ones,
  chosen like the first program's `claude.login` (the owner decision of 2026-12-14): a runner device that serves it
  (online and `can` - it announced `login.program`).
- `release_review` (ADR-1821 section 7, rule E-62) and `person_act` (ADR-3726): like `model_access` only the rows
  of central executors that take device requests, of these only those that `can` serve it; `preferred` the first online
  one, else null. No runner device - of the platform or of an organization - gives the GitHub approval of a release.

The clients keep only their own check of the device keys against the verified logs (zero trust): a preferred device
whose keys the verified logs do not confirm is not used.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.device.features import CENTRAL_HOST, PROGRAM_OPTIONS, SUBSCRIPTION_ADDRESSES, central_host_sql
from agent_hub.device.features import PERSON_ACT as PERSON_ACT_FEATURE
from agent_hub.device.features import PROGRAM_LOGIN as PROGRAM_LOGIN_FEATURE
from agent_hub.device.features import RELEASE_REVIEW as RELEASE_REVIEW_FEATURE
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.scheduler import diskroom
from agent_hub.sessions import rows

Connection = psycopg.Connection[Any]
GITHUB_SIGN_IN = "github_sign_in"
GITHUB_OAUTH_APP = "github_oauth_app"
SUBSCRIPTION_LOGIN = "subscription_login"
SUBSCRIPTION_PARALLEL = "subscription_parallel"
SUBSCRIPTION_SCREEN = "subscription_screen"
PROGRAM_LOGIN = "program_login"
"""The second agent program's subscription login (`program.login`): devices that announced `login.program`."""
PROGRAM_PARALLEL = "program_parallel"
PROGRAM_SCREEN = "program_screen"
"""The same with every option of the first program's login, and on a screen (module docstring)."""
RELEASE_REVIEW = "release_review"
"""The GitHub approval of a release through the platform's GitHub App (`github.release_review`, ADR-1821 section 7):
served by central executors only (`choose`)."""
PERSON_ACT = "person_act"
"""An act of a person on GitHub through their own account (`github.person_act`, ADR-3726): served by central executors
only (`choose`)."""
REQUEST = "request"
CREDENTIAL_CHECK = "credential_check"
MODEL_ACCESS = "model_access"
"""The check and the third program's subscription login of the model-access records only the central executor opens
(`model.check`, `model.login`; ADR-1027): served by central executors only (`choose`)."""
CAPABILITIES = (
    GITHUB_SIGN_IN,
    GITHUB_OAUTH_APP,
    SUBSCRIPTION_LOGIN,
    SUBSCRIPTION_PARALLEL,
    SUBSCRIPTION_SCREEN,
    PROGRAM_LOGIN,
    PROGRAM_PARALLEL,
    PROGRAM_SCREEN,
    RELEASE_REVIEW,
    PERSON_ACT,
)
PURPOSES = frozenset({REQUEST, CREDENTIAL_CHECK, MODEL_ACCESS, *CAPABILITIES})
ORG_KEY_PURPOSES = frozenset(
    {
        SUBSCRIPTION_LOGIN,
        SUBSCRIPTION_PARALLEL,
        SUBSCRIPTION_SCREEN,
        PROGRAM_LOGIN,
        PROGRAM_PARALLEL,
        PROGRAM_SCREEN,
    }
)
"""The purposes of a login or mailbox check of an organization's subscription (ADR-1892), the second program's login
of the organization's record included (`program_login`, `program_parallel`, `program_screen`, ADR-1882 amendment of
2026-12-21 and 2026-12-23): with `org` an active admin of that organization gets its devices that hold its credential
key (`agent_hub.credentials.eligibility.HOLDERS`), for every one of these purposes alike, not the devices of the
admin's own `CK`."""
CENTRAL_PURPOSES = frozenset({CREDENTIAL_CHECK, *CAPABILITIES}) - {RELEASE_REVIEW, PERSON_ACT} - ORG_KEY_PURPOSES
"""The purposes whose requests need a credential (ADR-538 section 4): a central executor may take them (`choose`). The
logins of a subscription are none of them: they run in a work VM of a runner device (owner decision of 2027-01-02)."""
CENTRAL_ONLY_PURPOSES = frozenset({MODEL_ACCESS, RELEASE_REVIEW, PERSON_ACT})
"""The purposes no runner device serves: only a central executor is chosen (`_central_only`)."""
WAYS = "github.ways"
SIGN_IN = frozenset({"github.device_flow", "github.operator"})
OAUTH_APP = "github.oauth_app"
SUBSCRIPTIONS = "subscriptions"
PARALLEL = "subscriptions.parallel"
SCREEN = "vnc"
LOGIN_CLI_MISSING = "login.cli_missing"

READS: dict[str, tuple[str, ...]] = {
    GITHUB_SIGN_IN: (WAYS, *sorted(SIGN_IN)),
    GITHUB_OAUTH_APP: (OAUTH_APP,),
    SUBSCRIPTION_LOGIN: (SUBSCRIPTIONS, LOGIN_CLI_MISSING, SUBSCRIPTION_ADDRESSES),
    SUBSCRIPTION_PARALLEL: (SUBSCRIPTIONS, LOGIN_CLI_MISSING, SUBSCRIPTION_ADDRESSES, PARALLEL),
    SUBSCRIPTION_SCREEN: (SUBSCRIPTIONS, LOGIN_CLI_MISSING, SUBSCRIPTION_ADDRESSES, PARALLEL, SCREEN),
    PROGRAM_LOGIN: (PROGRAM_LOGIN_FEATURE, SUBSCRIPTION_ADDRESSES),
    PROGRAM_PARALLEL: (PROGRAM_LOGIN_FEATURE, SUBSCRIPTION_ADDRESSES, PROGRAM_OPTIONS),
    PROGRAM_SCREEN: (PROGRAM_LOGIN_FEATURE, SUBSCRIPTION_ADDRESSES, PROGRAM_OPTIONS, SCREEN),
    RELEASE_REVIEW: (RELEASE_REVIEW_FEATURE,),
    PERSON_ACT: (PERSON_ACT_FEATURE,),
}
"""The features `can` reads for each purpose: with these alone it names that purpose as with all of a device's."""
_CENTRAL_SQL = central_host_sql("{device}", f"'{CENTRAL_HOST}'")
HOSTS_LOGINS_SQL = f"({{device}}.capacity ? '{diskroom.BASE}' AND NOT {_CENTRAL_SQL})"
"""Whether the device row `device` (an alias of `hub.device` or of its columns `id`, `features` and `capacity`) hosts
logins: its newest heartbeat names the clone base of its work VMs, which a runner of every release reports only where
its work VMs exist (`agent_runner.workvm.capacity.figures`), and it is no central executor (`central_host_sql`: by its
announcement or by a certificate, whatever its system). The features tell neither: every runner announces `vnc` and the
logins, also one without work VMs, whose login would open no native screen. The figure may be 0 (the base is not asked
yet), so its presence counts; where it is missing for a moment after a restart the device serves no login until its next
heartbeat."""


def can(features: list[str] | tuple[str, ...], *, hosts_logins: bool) -> list[str]:
    """The purposes a device with these announced features can serve, in the order of `CAPABILITIES`; `hosts_logins` is
    its `HOSTS_LOGINS_SQL`."""
    announced = set(features)
    # a login is stored only with the address of its account (ADR-1892 section 6e), which an older runner does not send,
    # and it runs in a work VM
    stores = SUBSCRIPTION_ADDRESSES in announced and hosts_logins
    logins = SUBSCRIPTIONS in announced and LOGIN_CLI_MISSING not in announced and stores
    program = PROGRAM_LOGIN_FEATURE in announced and stores
    served = {
        GITHUB_SIGN_IN: WAYS not in announced or bool(announced & SIGN_IN),
        GITHUB_OAUTH_APP: OAUTH_APP in announced,
        SUBSCRIPTION_LOGIN: logins,
        SUBSCRIPTION_PARALLEL: logins and PARALLEL in announced,
        SUBSCRIPTION_SCREEN: logins and PARALLEL in announced and SCREEN in announced,
        PROGRAM_LOGIN: program,
        PROGRAM_PARALLEL: program and PROGRAM_OPTIONS in announced,
        PROGRAM_SCREEN: program and PROGRAM_OPTIONS in announced and SCREEN in announced,
        RELEASE_REVIEW: RELEASE_REVIEW_FEATURE in announced,
        PERSON_ACT: PERSON_ACT_FEATURE in announced,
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


def _takes(item: dict[str, Any], purpose: str) -> bool:
    """A central executor's row serves the purpose (module docstring, `central`): for `credential_check` online, for
    every other purpose online and able to (`can`)."""
    return bool(item["online"]) and (purpose == CREDENTIAL_CHECK or purpose in item["can"])


def _central(
    ordered: list[dict[str, Any]], purpose: str, preferred: str | None, central: frozenset[str]
) -> tuple[list[dict[str, Any]], str | None]:
    """A central executor takes the purpose in place of a platform device, never of a preferred device of an
    organization (module docstring, `central`)."""
    if purpose not in CENTRAL_PURPOSES or not central:
        return ordered, preferred
    kinds = {item["device_id"]: item["kind"] for item in ordered}
    if preferred is not None and kinds[preferred] != "platform":
        return ordered, preferred
    taker = next(
        (item["device_id"] for item in ordered if item["device_id"] in central and _takes(item, purpose)),
        None,
    )
    if taker is None:
        return ordered, preferred
    return [item for item in ordered if item["device_id"] == taker] + [
        item for item in ordered if item["device_id"] != taker
    ], taker


def _central_only(
    kept: list[dict[str, Any]], purpose: str, central: frozenset[str]
) -> tuple[list[dict[str, Any]], str | None]:
    """`CENTRAL_ONLY_PURPOSES` (ADR-1027, ADR-1821 section 7): only the central executors that take device requests -
    for `release_review` and `person_act` those that can serve it -, online ones first, then by device ID;
    `preferred` the first online one or null - never a runner device, also when none is there."""
    rows = sorted(
        (item for item in kept if item["device_id"] in central and (purpose == MODEL_ACCESS or purpose in item["can"])),
        key=lambda item: (not item["online"], item["device_id"]),
    )
    return rows, next((item["device_id"] for item in rows if item["online"]), None)


POSITION = (int, int, int, int, int, str, int)
"""The types of the values of `position`, for the cursor of a page."""


def position(
    item: dict[str, Any], purpose: str, *, front: str | None, first: str | None
) -> tuple[int, int, int, int, int, str, int]:
    """The place of a row of `choose` in its order, ascending: `front` the device `choose` put first when it is the
    preferred one, `first` as `choose` takes it. Rows of one device come by the organization's ID descending."""
    device = item["device_id"]
    org = -UUID(item["org_id"]).int
    if purpose in CENTRAL_ONLY_PURPOSES:
        return 0, 0, 0, int(not item["online"]), 0, device, org
    return (
        int(device != front),
        int(device != first),
        int(not serves(purpose, item["can"])),
        int(not item["online"]),
        int(not item.get("in_wg", False)),
        device,
        org,
    )


def serves(purpose: str, capable: list[str]) -> bool:
    """A device with the purposes `capable` (`can`) serves the purpose; every device serves the two unnamed ones."""
    return purpose in (REQUEST, CREDENTIAL_CHECK) or purpose in capable


def choose(
    items: list[dict[str, Any]],
    purpose: str,
    *,
    org: str | None,
    wg: str | None,
    first: str | None,
    central: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], str | None]:
    """The rows of `GET /v1/me/devices` for `purpose` in the hub's order and the preferred device (module docstring);
    `items` carry `can` and `kind`, `central` names the central executors that take device requests."""
    kept = [item for item in items if org is None or item["org_id"] == org]
    in_wg = {item["device_id"] for item in kept if wg is not None and wg in item["wg_ids"]}
    if wg is not None:
        kept = [{**item, "in_wg": item["device_id"] in in_wg} for item in kept]
    if purpose in CENTRAL_ONLY_PURPOSES:
        return _central_only(kept, purpose, central)

    def key(item: dict[str, Any]) -> tuple[bool, bool, bool, bool, str]:
        device = item["device_id"]
        return (device != first, not serves(purpose, item["can"]), not item["online"], device not in in_wg, device)

    ordered = sorted(kept, key=key)
    preferred = next((item["device_id"] for item in ordered if serves(purpose, item["can"]) and item["online"]), None)
    return _central(ordered, purpose, preferred, central)
