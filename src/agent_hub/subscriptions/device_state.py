"""The section `subscriptions` of `GET /v1/device/state` (03-api.md section 6.1, ADR-090; ADR-027 section 4
`<area>/device_state.py:SECTION`): `{api: 11, shared, duplicates, outcomes, addresses, usage_unknown,
primary_renewal}`. `api` tells the runner that this hub accepts `quota.subscription_id` and the subscription endpoints
of section 6.1 (1), `usage.subscription_id` (2, ADR-103),
`quota.account_ref` (3, HOT-39) and `quota.need` (4, 05-runner.md section 10.6a), so a runner sends them only to such a
hub, that every row of `shared` carries `orgs` (5, ADR-788), and that this hub decides the model access of every session
(6, ADR-818 section 5: `sessions[].access`, `child_access` of a registration answer; it accepts the outbox items
`access_observation` and `access_refused` and `child_model` of a registration), and that it accepts the renewal of the
second agent program's subscription login without a request (7, the owner decision of 2026-12-14: `PUT
/v1/device/credentials/{owner}/openai_subscription` with `renewal: true`, `agent_hub.credentials.renewal`), so a runner
renews such a login only towards such a hub, and that it accepts `quota.family` (8, the readings of that login's quota),
and that it lists an organization's subscriptions of the second agent program by their ID, takes the renewal of a
further one by its ID and keeps what each needs (9, ADR-1882 as amended on 2026-12-24: `kind` of `GET
/v1/device/subscriptions`, `agent_hub.subscriptions.need`), so a runner asks for them only at such a hub, and that it
takes the reading of such a login for the record it names (10, `quota.family` with `quota.subscription_id`), and that
it takes the account of such a reading (11, `quota.family` with `quota.account_ref`)
- the five only while the feature `multi_agent` is on, else the hub announces 6 (`api_of`);
`shared` lists the further subscriptions this device may be asked to use, by the one rule of the list
(`store.shared_for`, `shared.released_in`: their mirrored use names an organization the device is assigned in that their
owner is an active member of or that owns them itself, or - on a platform device - the operator's pool while their
owner holds the platform role `operator` and the verified platform log grants it to such an organization; and the
device holds the owner's `CK`),
each with `orgs`, the organizations whose sessions may use it. The runner uses one only for a session of an
organization `orgs` names and the sealed `use` of the record allows (a device that announced `model.program_personal`
gets the releases of both programs, each row with its `kind`; every other device those of the first one, as before), and
- a device that announced `subscriptions.own` also gets the records persons whose `CK` it holds use for their own
sessions (`shared.own_used`): `orgs` then names the owner, beside the organizations the record is released for -, and
- a runner that obeys the access orders - only the one the session's order names (ADR-818 section 5).
`family_elected: true` tells the runner that this hub takes the reading of the second program's quota from the device it
elects for the owner, whatever device that is, as the first program's (`agent_hub.usage.polling`, ADR-1027 section 2).
Without the field - an older hub, which refuses such a reading from every device but a central executor - a runner
reads that quota only as a central executor (`agent_runner.quota.program_quota.here`).
`duplicates` lists the owners whose `CK` the device holds and whose own subscription (the primary record) is an account
that already is a subscription of one of their organizations (`accounts.duplicate_owners`, ADR-081 section 8): the
hub's walk skips that own subscription when it decides a session's access (`agent_hub.models.access.walk`,
`duplicate`; ADR-818 section 2), so their sessions use the organization's subscription and no order names the
duplicate. Only a runner from before ADR-818, which still chooses itself, reads the list and skips it in its own
selection.
`outcomes: true` tells the runner that this hub takes a failed measurement with its cause (`quota.failure`,
`agent_hub.subscriptions.outcomes`) and the addresses of the records it measures (`GET
/v1/device/subscription-addresses`); a field of its own and no level of `api`, because it holds for both programs, also
while `multi_agent` is off.
`usage_unknown: true` tells the runner that this hub takes `subscription_unknown` of a `usage` item (ADR-103 section 1),
on every hub since the field, whatever the switches.
`usage_parts: true` tells it that this hub takes the requests a `usage` item adds up (`parts`), likewise.
`run_usage_records: true` tells it that this hub takes the subscription record that served a placed test run
(`run_usage.subscription_id`), likewise.
`primary_renewal: true` tells the runner that this hub takes the renewal of a person's own first-program login without a
request (`PUT /v1/device/credentials/{owner}/claude_subscription` with `renewal: true`), on every hub since the field,
whatever the switches - so it is no level of `api`, which stays 6 while `multi_agent` is off.
`read_copies: true` tells the runner that this hub takes the record a device measured (`quota.read_copy`,
`agent_hub.subscriptions.outcomes.of_former`), on every hub since the field, whatever the switches.
`login_ends_lead_s` tells the runner that this hub takes the need `login_ending` and how long before the end a login
names it wants to hear of it (`LOGIN_ENDS_LEAD_S`), on every hub since the field, whatever the switches.
`admin_private: true` is named only while the switch `admin_private_accesses` is on (ADR-1907): then the runner and the
central relay admit an order of a session of an admin's private organization on a subscription released for an
organization its owner is an active admin of, through their own verified logs (`agent_runner.model.hosted.admin_orgs`);
while the switch is off the section is the former one, and without the field (also from an older hub) they check as
before. A device's rows need nothing else: the hub orders such an access only on a device assigned to a workgroup of
that organization (`agent_hub.subscriptions.shared.ASSIGNED`), so its rows name it already; a device that is only a
member there gets no such order."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.credentials.eligibility import eligible_users
from agent_hub.db.kept import Read
from agent_hub.device import row as device_row
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL
from agent_hub.device.state import Section, StateRequest
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, Switches
from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions.accounts import duplicate_owners, duplicates_read
from agent_hub.subscriptions.shared import KINDS, released_read, walk_kinds
from agent_hub.subscriptions.store import own_read, shared_for

API = 11
"""11: the hub takes the account of a reading of the second program's quota (`quota.family` with `quota.account_ref`,
`agent_hub.subscriptions.accounts`), so a runner names it only towards such a hub
(`agent_runner.quota.program_quota.ACCOUNT_API`). 10: the hub takes a reading of the second program's quota for exactly
the record it names (`quota.family` with `quota.subscription_id`), so a runner reads every such record of an owner only
towards such a hub (`agent_runner.quota.program_quota.RECORDS_API`). 9: the hub serves an organization's subscriptions
of the second program to its devices by record ID - the list with `kind`, each record, its renewal and its need of a
login - and keeps the need of a person's record by its ID alike (`agent_hub.subscriptions.routes`, ADR-1882) -, so a
runner lists, renews and reports them by ID only towards such a hub
(`agent_runner.credentials.program_records.API`)."""
FIRST_PROGRAM_API = 6
"""`api` while the feature `multi_agent` is off (`api_of`): the renewal of the second program's login (7), the
readings of its quota (8, 10, 11) and an organization's records by ID (9) belong to it (condition 3 of the owner
decision of 2026-12-14), so such a hub announces the level before them and a runner neither renews such a login nor
reads its quota towards it; everything of 1 to 6 stays."""
LOGIN_ENDS_LEAD_S = 5 * 86_400
"""How long before the end of a login its need `login_ending` is reported (ADR-092 section 2): five days, so a weekend
with a holiday at either side still leaves a working day to log it in again."""


def api_of(switches: Switches) -> int:
    """The `api` a hub with `switches` announces (`API`, `FIRST_PROGRAM_API`)."""
    return API if switches.enabled(MULTI_AGENT) else FIRST_PROGRAM_API


def _asked(request: StateRequest) -> tuple[list[str], PlatformState | None, tuple[str, ...]]:
    """What the releases are read for: the organizations the device serves, the verified platform state for a platform
    device alone (the operator's pool reaches no other), and the programs whose releases its runner reads: both once it
    announced `model.program_personal` and while the feature `multi_agent` is on."""
    orgs = sorted({org for org, _wg in request.view.assigned()})
    row = device_row.of(request.connection, request.device_id)  # kept for the request (`agent_hub.device.row`)
    both = row is not None and PROGRAM_PERSONAL in row.features and request.config.features.enabled(MULTI_AGENT)
    kinds = KINDS if both else walk_kinds()
    if row is None or row.kind != "platform":
        return orgs, None, kinds
    return orgs, platform_state(request.connection, request.config.platform_root_key), kinds


def _takes_own(request: StateRequest) -> bool:
    """The device announced `subscriptions.own`: it is told the records persons use for their own sessions."""
    row = device_row.of(request.connection, request.device_id)  # kept for the request, as in `_asked`
    return row is not None and OWN_RECORDS in row.features


def _lists(request: StateRequest) -> tuple[Read, ...]:
    """The reads of this area that have no rows for most devices (`Section.lists`): the same two for every device, so
    that the statement that counts them is one per device kind (`agent_hub.device.rehearsal`). A device that does not
    take the records of the own sessions asks for them of no program."""
    kinds = _asked(request)[2] if _takes_own(request) else ()
    return duplicates_read(), own_read(request.device_id, kinds)


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field of this area."""
    orgs, platform, kinds = _asked(request)
    # the users of the device in the request's one read of them, not one read per duplicate of the whole hub (ADR-1191)
    found = duplicate_owners(request.connection)
    eligible = eligible_users(request.connection, request.device_id) if found else set()
    duplicates = [str(owner) for owner in found if owner in eligible]
    section: dict[str, Any] = {
        "api": api_of(request.config.features),
        "family_elected": True,
        "shared": shared_for(
            request.connection,
            request.device_id,
            orgs,
            platform,
            kinds=kinds,
            jit_off=True,
            own=_takes_own(request),
        ),
        "duplicates": duplicates,
        "outcomes": True,
        "addresses": True,
        "usage_unknown": True,
        "usage_parts": True,
        "run_usage_records": True,
        "primary_renewal": True,
        "renewal_claims": True,
        "read_copies": True,
        "login_ends_lead_s": LOGIN_ENDS_LEAD_S,
    }
    if request.config.features.enabled(ADMIN_PRIVATE_ACCESSES):
        # named only while the switch is on: while it is off the section is the former one (ADR-1907)
        section["admin_private"] = True
    return {"subscriptions": section}


SECTION = Section(
    ("subscriptions",),
    provide,
    lists=_lists,
    ahead=lambda request: (released_read(*_asked(request)),),
)
