"""The organization's KAS login (ADR-418 and ADR-1892 as amended on 2026-12-23; at the hub `credentials.orgkas`).

The KAS login of the mail provider belongs to the organization, not to a person: an organization holds one `kas`
record sealed under its credential key, which every active admin reads (and the admins' agents, ADR-1892). While the
hub's switches `org_kas` and `org_subscriptions` are both on (`features` of `GET /v1/config`; a hub without a field
counts it as off, a malformed field is `response_invalid` before any owner is chosen, `org_kas_on`; "the switch" below
means both), the commands below address that record; while it is off, `credentials set-kas` stores the user's own
record exactly as before, and the other commands and `set-kas --org` answer `hub_refused` with `org_kas_off`. Whatever
the switch says, the subscription commands name an organization's record under an epoch above every one the caller holds
`org_key_missing`, and the `next` of `not_in_session` names the refusals of this module; with the switch off,
`set-kas` reads the switch after the login is found valid (an invalid one keeps its answer of before), so a failure of
that read is its answer - the changes of existing answers (`agent_platform.orgsubs`, module docstring).

The organization: `--org` names it (also a private organization, which the hub treats like any organization).
Without it the tool takes the caller's team organizations (never its private one): none is `invalid_argument`
`kas_org_missing`. Of them only those count that the caller joined by its own act (`trust.agreed`: not by `admit`,
ADR-060, and not waiting for the person's confirmation, ADR-082 section 9.1); none of these is `invalid_argument`
`kas_org_unconfirmed`, and only `--org` names such an organization. Exactly one is taken whatever the caller's role
there (the hub answers a member that is no admin `404`); among several the only one the caller is an admin of is taken,
and an admin of several of them or of none of them is `invalid_argument` `kas_org_ambiguous`. A log that cannot be read
is the command's failure. A malformed `--org` is `invalid_argument` before any request
(`named_org`), and every request of a command with `--org`, the switch and the profile included, is of that
organization (`scope`, `for_org`): its failure names `org_id`, so its `next` names `--org <org>`.

- `credentials set-kas --login <login> [--org <org>]`: the password from stdin only. The record is sealed under the
  organization's newest key epoch (an admin creates the first epoch when the organization has none yet,
  `orgsubs.ensure_key`) and stored with `PUT /v1/orgs/{org}/kas` (one retry after `409 version_conflict`).
- `credentials show-kas [--org]`: the login, version, author and time of the last change, never the password
  (`not_found` `org_kas_missing` without a record).
- `credentials reveal-kas [--org]`: the password, for the person's own identity and for the person's agent with full
  access (ADR-4749 D5) - never the agent of an ordinary session (the hub refuses it, `human_only`). The tool opens the
  record, asks the hub to record the reveal (`POST /v1/orgs/{org}/kas/reveal` with the ID and version of the record it
  opened; the hub's audit row `credential.reveal` holds no value) and prints the password only after that answered,
  only in this command's answer on standard output; an error never carries it. An agent with its own identity proves
  the reveal with its own key (`_recorded`, `agent_platform.ownproof`): the hub answers the statement, the tool signs
  it only when it names exactly the record it opened, and the hub records the reveal as the agent's act and tells the
  person.
- `credentials move-kas [--org]`: the caller's own `kas` record from before moves to the organization without the
  password being typed again: the tool opens it with the caller's `CK` and seals the same body under the
  organization's key (same ID, the next version), `POST /v1/orgs/{org}/kas/move`. The hub swaps the owner in one
  statement, so nothing is lost. While the organization holds a record already nothing changes (`hub_refused`
  `org_kas_exists`: compare the two with `show-kas` and `credentials list`, then remove the own one with
  `credentials delete --kind kas` or the organization's with `delete-kas` and move again); a version written meanwhile
  is read again once; without an own record the answer says so (`moved` false, and the organization's record when it
  has one), so a repeat after a lost answer is safe. A caller `GET /v1/me` names no admin of the organization is
  refused before the own record is read (`invalid_argument` `kas_not_admin`): an admin stores the organization's login,
  then the caller deletes the own one (after `credentials rotate --force` for a record a replaced agent wrote).
- `credentials delete-kas [--org]`: removes the organization's record the tool read, named by its ID and version
  (`DELETE /v1/orgs/{org}/kas?record_id=…&version=…`), so a login another admin stored meanwhile is never removed
  (`hub_refused` `version_conflict`, nothing deleted: read it with `show-kas` and delete again); while a takeover of
  `subscriptions mailbox --from-kas` holds the record it is refused (`hub_refused` `kas_takeover_running` with
  `until`, nothing deleted). A record that does not open here is removed by the ID and version its header names (its
  reservation cannot be read). `not_found` `org_kas_missing` without a record.
- While the switch is on and the caller still holds an own `kas` record, these name it and the step that ends it:
  `credentials list` marks its row `must_move: true` with `next`; the answers of `set-kas`, `show-kas` and
  `subscriptions mailbox --from-kas` (the dry run and a run without a failure) carry `own_kas: {version, next}`. One
  rule gives every such `next` (`own_step`): for an admin of the organization (by `GET /v1/me`) its move,
  `move-kas --org <org>`; for a caller who is no admin there an admin's `set-kas --org <org>` followed by
  `credentials delete --kind kas` (`store_next`), since only an admin moves a login; a record a replaced agent wrote
  names its repair `credentials rotate --force` first (`<repair>; then <step>`). The admin role comes from the profile
  the command read to resolve the organization (`resolve`); with `--org` it reads none, and `own_kas` reads none either:
  its hint follows an answer of the organization's route, which the hub gives an active admin only. The repair's check
  is ancillary: when it fails, no hint is named and the command answers as without it. While the switch is off none
  of them carries either.

Never in an ordinary session (the owner's order of 2026-12-23, as ADR-4749 D6 narrows it): the agent of an ordinary
session never reads, stores, reveals, moves or removes the organization's KAS login; the person's hosted orchestrator
does what its person does. The tool cannot tell the two apart and must not decide it (`agent_platform.relay`): in a
session it sends the request and the hub decides. The key cannot enforce this, because an admin's agent reads the
organization's key; the hub's routes do: they answer the agent of an ordinary session `403 forbidden` `human_only`
after the 404 rule and never send it the sealed record (`hub_refused` `human_only` here, and `not_in_session` for
`subscriptions org-rotate` of an organization that holds the login, `orgsubs.org_rotate`).

A `404 not_found` of the organization's routes means no record, or that the caller is no active admin of the
organization (the hub answers both alike), or a hub before the routes.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import Any

from agent_platform import orgsubs, ownproof, refusals, subscriptions, trust
from agent_platform.account import Account, unverified
from agent_platform.credentials import ReadFirst, read_record, valid_kas
from agent_platform.errors import PlatformError, for_org
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import excluded
from agent_platform.resign import Resigner
from agent_runner.crypto.credential import new_header, seal_credential
from agent_runner.crypto.encoding import body_json, format_time, parse_time
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.wraps import cred_readers

KIND = "kas"
FEATURE = "org_kas"
SUBSCRIPTIONS_FEATURE = "org_subscriptions"
"""The second switch the organization's KAS login needs (`org_kas_on`): its wraps give the admins the organization's
key, and the hub's routes of the login answer `404` while it is off."""
MOVE = "agent-platform credentials move-kas"
TAKEOVER = "takeover"
"""The optional field of the organization's record that reserves it for one run of `subscriptions mailbox --from-kas`
(`agent_platform.kas_mailbox`, `credentials.valid_takeover`)."""
RUNNING = "kas_takeover_running"
"""The refusal while another run's reservation lasts (`kas_mailbox.Reservation`, `delete`)."""
clock: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731 - replaced in tests
"""The time a reservation is compared with (`live`)."""


class RecordUnopened(PlatformError):
    """A refusal of the organization's record itself by `opened` - its header, its author, its epoch, its signature or
    its body - as `hub_refused` with the reason, as opposed to a failure of obtaining or verifying what opens it (the
    hub unreachable or refusing, an answer whose signature or shape does not verify, the log, the wraps), which says
    nothing about the record (`_held_by_run`)."""


def _unopened(reason: str) -> RecordUnopened:
    return RecordUnopened("hub_refused", reason=reason)


def live(body: dict[str, Any]) -> dict[str, Any] | None:
    """The reservation of a running takeover in a `kas` body while it lasts (`until` after now), else None."""
    held = body.get(TAKEOVER)
    if not isinstance(held, dict):
        return None
    return held if parse_time(str(held["until"])) > clock() else None


def move_next(org: str | None) -> str:
    """The command that moves the caller's own record to `org`; `--org <org_id>` to fill in without one."""
    return f"{MOVE} --org {org if org is not None else '<org_id>'}"


NOT_ADMIN = "kas_not_admin"
"""The refusal of `move-kas` to a caller who is no active admin of the organization (`GET /v1/me`): only an admin moves
a login there, so the caller's way is an admin storing the organization's login and then deleting the own one."""


def store_next(org: str | None) -> str:
    """The way of a caller who is no admin of `org`: an admin stores the organization's login, then the caller deletes
    the own one (`--org <org_id>` to fill in without an organization)."""
    target = org if org is not None else "<org_id>"
    return (
        f"agent-platform credentials set-kas --login <login> --org {target} (run by an admin of the organization); "
        "then agent-platform credentials delete --kind kas"
    )


def _orgs(me: dict[str, Any]) -> list[dict[str, Any]]:
    """The organizations of one answer of `GET /v1/me` (`account.me()`)."""
    orgs = me.get("orgs")
    return [item for item in orgs if isinstance(item, dict)] if isinstance(orgs, list) else []


def _admin_orgs(me: dict[str, Any]) -> set[str]:
    """The organizations one answer of `GET /v1/me` names the caller an admin of."""
    return {str(item.get("org_id")) for item in _orgs(me) if item.get("role") == "admin"}


def _team_admin(me: dict[str, Any]) -> bool:
    """Whether the caller is an admin of one of its team organizations (`team_org` takes none of the private one)."""
    return any(item.get("private") is not True and item.get("role") == "admin" for item in _orgs(me))


def org_kas_on(account: Account) -> bool:
    """Whether the organization's KAS login is on at the hub: exactly while both switches `org_kas` and
    `org_subscriptions` are on (`features` of its signed `GET /v1/config`, one read), since the organization's routes
    answer `404` while `org_subscriptions` is off and the hub keeps the user's own path then (ADR-418 as amended).
    Each switch is off only as the contract allows it (`contracts/api/config.response.json`): `features` absent (a hub
    before the switches), the field absent (a hub before the feature) or `false`. A present `features` that is no
    object, or a present `org_kas` or `org_subscriptions` that is no boolean, is `unverified` `response_invalid`:
    unlike the other switches of the tool (`work.enabled`), these choose the owner - the organization or the user's
    own login - so a malformed answer must never select the user's own path."""
    answer = account.call("GET", "/v1/config")
    if "features" not in answer:
        return False
    features = answer["features"]
    if not isinstance(features, dict):
        raise unverified("response_invalid")
    values = [features.get(name, False) for name in (FEATURE, SUBSCRIPTIONS_FEATURE)]
    if any(not isinstance(value, bool) for value in values):
        raise unverified("response_invalid")
    return all(values)


def require_on(account: Account) -> None:
    if not org_kas_on(account):
        raise PlatformError("hub_refused", reason="org_kas_off")


def named_org(args: Any) -> str | None:
    """The organization `--org` names, checked before any request (`invalid_argument`), None without `--org`."""
    given = getattr(args, "org", None)
    return None if given is None else uuid_argument(given)


def scope(org: str | None) -> AbstractContextManager[None]:
    """The requests a command makes before it resolved its organization (the switch, the profile): with `--org` they
    are already of that organization (`for_org`), so their failures name it; without, nothing."""
    return nullcontext() if org is None else for_org(org)


def resolve_org(account: Account, given: str | None) -> str:
    """The organization of a command (module docstring)."""
    return resolve(account, given)[0]


def resolve(account: Account, given: str | None) -> tuple[str, dict[str, Any] | None]:
    """The organization of a command and the answer of `GET /v1/me` read to find it (None with `--org`, which reads
    none), so the hint of the own record (`own_hint`) reads it no second time."""
    if given is not None:
        return uuid_argument(given), None
    me = account.me()
    return team_org(account, me), me


def own_step(admin: bool, org: str | None, repair: object = None) -> str:
    """The step of the caller's own `kas` record (module docstring): its move for an admin of `org`, else an admin's
    `set-kas` and the delete of the own one; after `repair` when it names one."""
    own = move_next(org) if admin else store_next(org)
    return own if not repair else f"{repair}; then {own}"


def team_org(account: Account, me: dict[str, Any]) -> str:
    """The organization of a command without `--org`, from one answer of `GET /v1/me` and the verified logs of its
    organizations: among the team organizations the caller joined by its own act (`trust.agreed`) the only one, else the
    only one of them the caller is an admin of."""
    team = [item for item in _orgs(me) if item.get("private") is not True]
    if any(not isinstance(item.get("org_id"), str) for item in team):
        raise unverified("response_invalid")
    if not team:
        raise PlatformError("invalid_argument", reason="kas_org_missing")
    # every log of the user, the private organization's too: any of them may revoke the agent that joined another one
    own = trust.agreed(account, [item["org_id"] for item in _orgs(me) if isinstance(item.get("org_id"), str)])
    team = [item for item in team if item["org_id"] in own]
    if not team:
        raise PlatformError("invalid_argument", reason="kas_org_unconfirmed")
    if len(team) == 1:
        return str(team[0]["org_id"])
    admin = [item for item in team if item.get("role") == "admin"]
    if len(admin) != 1:  # an admin of several team organizations, or of none of them
        raise PlatformError("invalid_argument", reason="kas_org_ambiguous")
    return str(admin[0]["org_id"])


def _url(org: str, part: str = "") -> str:
    return f"/v1/orgs/{segment(org)}/kas{part}"


def _hub_reason(error: PlatformError) -> str | None:
    """The reason of a hub refusal's detail (`org_owned`, `human_only`, `exists`), else None."""
    found = error.detail.get("reason")
    return found if isinstance(found, str) else None


def fetch(account: Account, org: str) -> dict[str, Any] | None:
    """`GET /v1/orgs/{org}/kas`; None without a record (or for a caller who is no active admin)."""
    try:
        answer = account.call("GET", _url(org))
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise
    if not isinstance(answer.get("record"), dict):
        raise unverified("response_invalid")
    return answer


def opened(account: Account, org: str, record: object) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """`(version, header, body)` of the organization's record: its header names the organization and the kind, its
    author is a reader of the organization's key in the verified log's current state or was one in an earlier state
    (`orgsubs.opened_org_record` with `former`, `orgsubs.former_reader_key`: an admin who stored it and left), a key
    epoch the caller holds opens it and the body is a KAS login; `unverifiable` with the code otherwise. No epoch held,
    or a record under an epoch above every held one after the wraps are read once more, is `org_key_missing`
    (`orgsubs.with_keys`, the key limit of `agent_platform.orgsubs`). These refusals of the record are
    `RecordUnopened`; a failure of reading the log or the wraps propagates as it is."""
    header = record.get("header") if isinstance(record, dict) else None
    if not isinstance(header, dict) or (header.get("owner"), header.get("kind")) != (org, KIND):
        raise _unopened("header_invalid")
    log = account.org_log(org)
    skip = excluded(account, log)
    readers = cred_readers([log.state], org, skip)
    try:
        # an author that left the organization is accepted as a former reader (`orgsubs.former_reader_key`)
        version, body = orgsubs.with_keys(
            account, org, lambda keys: orgsubs.opened_org_record(log, readers, keys, record, former=(org, skip))
        )
    except subscriptions.Unverifiable as error:
        raise _unopened(error.code) from None
    if not valid_kas(body):
        body.clear()
        raise _unopened("params_invalid")
    return version, header, body


def own_kas(account: Account, org: str, me: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The caller's own `kas` record from before, as `{version, next}` with the step of `own_step` (None without an
    own record). The admin role is the one of `me`, the profile the command read to resolve the organization; with
    `--org` the command read none, and none is read for the hint: every answer that carries it follows an answer of the
    organization's route (`GET` or `PUT /v1/orgs/{org}/kas`), which the hub gives an active admin only. The record's
    read is the command's own (its failure is the command's answer, so `set-kas` never writes after it); the repair's
    check is ancillary: when it fails, None, no hint."""
    record, body = read_record(account, KIND)
    opened = body is not None
    if body is not None:
        body.clear()
    if record is None:
        return None
    header = record.get("header")
    version = header.get("version") if isinstance(header, dict) else None
    try:
        repair = None if opened else Resigner(account).hint(record).get("next")
    except PlatformError as error:
        refusals.not_read("own_kas", error)
        return None
    admin = org in _admin_orgs(me) if me is not None else True
    return {"version": version, "next": own_step(admin, org, repair)}


def own_hint(account: Account, org: str, me: dict[str, Any] | None = None) -> dict[str, Any]:
    """`{"own_kas": {version, next}}` while the caller holds an own `kas` record, else nothing (module docstring);
    called only on the organization's path of `org`, so only while the switch is on, with the profile the command read
    (`resolve`)."""
    found = own_kas(account, org, me)
    return {} if found is None else {"own_kas": found}


def current(account: Account, org: str) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
    """`(version, header, body)` of the organization's record as `opened` checks it, None without one."""
    found = fetch(account, org)
    return None if found is None else opened(account, org, found["record"])


def write_body(account: Account, org: str, header: dict[str, Any], version: int, body: dict[str, Any]) -> int:
    """`body` as the next version of the organization's record of `header` (the same record ID), sealed by the caller
    and stored with `PUT /v1/orgs/{org}/kas` and `expected_version` `version`: exactly one of two concurrent writers
    succeeds, the other gets `version_conflict`. The stored version."""
    epoch, record = _seal(account, org, str(header["id"]), version + 1, body)
    answer = _write(account, org, epoch, "", {"record": record, "expected_version": version})
    return int(str(answer.get("version", version + 1)))


def _seal(account: Account, org: str, record_id: str, version: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """`body` sealed as the organization's `kas` record of `version` under its newest key epoch, by the caller, with
    that epoch; a first epoch another admin made meanwhile is read again and used (`orgsubs.ensure_key` with
    `reread`)."""
    epoch, key = orgsubs.ensure_key(account, org, reread=True)
    fields = new_header(
        id=record_id,
        owner=org,
        kind=KIND,
        version=version,
        epoch=epoch,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
    )
    return epoch, seal_credential(key, fields, body_json(body), account.signer.sig)


def _write(account: Account, org: str, epoch: int, part: str, body: dict[str, Any]) -> dict[str, Any]:
    """A write of the organization's record sealed under `epoch`; the hub's `epoch_stale` is `org_key_missing` when the
    caller still holds no newer epoch after reading its wraps again (`orgsubs.key_behind`), and stays as it is when a
    newer one arrived (a rotation meanwhile)."""
    try:
        return account.call("POST" if part else "PUT", _url(org, part), body)
    except PlatformError as error:
        if error.fields.get("hub_error") == "epoch_stale" and orgsubs.key_behind(account, org, epoch):
            raise unverified(orgsubs.KEY_MISSING) from None
        raise


def _kept(account: Account, org: str, record: object) -> dict[str, Any]:
    """The reservation of a running takeover in the record a store replaces, while it lasts (`live`): the new login
    keeps it, so the run that holds it is not overtaken by a second one; nothing of a record that does not open here
    (`_held_by_run`: a refusal of the record itself). A failed read of the hub - the log, the wraps, the hub
    unreachable - is no such record: it fails the store, which sends nothing, as a delete does, so a live reservation is
    never dropped because of a passing failure."""
    held = _held_by_run(account, org, record)
    return {} if held is None else {TAKEOVER: dict(held)}


def _store(account: Account, org: str, body: dict[str, Any], first: ReadFirst) -> dict[str, Any]:
    found = fetch(account, org)
    first.hold(None if found is None else found["record"])
    header = None if found is None else found["record"].get("header")
    version = int(header["version"]) if isinstance(header, dict) else 0
    record_id = str(header["id"]) if isinstance(header, dict) else uuid7()
    stored = {**body, **({} if found is None else _kept(account, org, found["record"]))}
    try:
        epoch, record = _seal(account, org, record_id, version + 1, stored)
    finally:
        stored.clear()
    answer = _write(account, org, epoch, "", {"record": record, "expected_version": version})
    return {"stored": True, "version": answer.get("version")}


def _check_login(args: Any, password: str) -> None:
    """The login and the password of `store`, checked before the handler's first call to the hub, as the command did
    before the switch (`creds.set_kas`): an invalid one is `invalid_argument` `kas` without a switch or credential
    request; the account preparation of every writing command (`commands.with_account`, `upkeep.around`) runs before
    the handler as before. With `--org` it names that organization (`for_org`)."""
    probe = {"login": args.login.strip(), "password": password.removesuffix("\n")}
    invalid = not valid_kas(probe)
    probe.clear()
    if not invalid:
        return
    given = getattr(args, "org", None)
    if given is None:
        raise PlatformError("invalid_argument", reason="kas")
    with for_org(uuid_argument(given)):
        raise PlatformError("invalid_argument", reason="kas")


def store(account: Account, args: Any, password: str) -> dict[str, Any]:
    """`credentials set-kas` (module docstring); while the switch is off the user's own record as before. The login is
    checked first (`_check_login`), then the switch is read."""
    from agent_platform import creds  # noqa: PLC0415 - creds registers the commands of this module

    _check_login(args, password)
    named = named_org(args)
    with scope(named):
        if not org_kas_on(account):
            if named is not None:
                raise PlatformError("hub_refused", reason="org_kas_off")
            return creds.set_kas(account, args, password)
    org, me = resolve(account, named)
    with for_org(org):
        body = {"login": args.login.strip(), "password": password.removesuffix("\n")}  # checked by `_check_login`
        login = body["login"]
        try:
            # read before the write: a failure of this read never hides a store the hub committed, and a repeat of the
            # command never replaces a login another admin stored after it
            hint = own_hint(account, org, me)
            first = ReadFirst()  # the retry never replaces another login stored meanwhile
            try:
                try:
                    result = _store(account, org, body, first)
                except PlatformError as error:
                    if error.fields.get("hub_error") != "version_conflict":
                        raise
                    result = _store(account, org, body, first)
            except PlatformError as error:
                raise _refusal(error) from None
        finally:
            body.clear()
        return {**result, "kind": KIND, "org_id": org, "login": login, **hint}


def _refusal(error: PlatformError) -> PlatformError:
    """A hub refusal of the organization's routes with its own reason (module docstring), else the refusal itself."""
    reason = _hub_reason(error)
    if error.fields.get("hub_error") == "not_found":
        return PlatformError("not_found", reason="org_kas_missing")
    if reason == "exists":
        return PlatformError("hub_refused", hub_error="conflict", reason="org_kas_exists")
    if reason in ("org_owned", "human_only"):
        return PlatformError("hub_refused", hub_error="forbidden", reason=reason)
    return error


def show(account: Account, args: Any) -> dict[str, Any]:
    """`credentials show-kas` (module docstring): never the password."""
    named = named_org(args)
    with scope(named):
        require_on(account)
    org, me = resolve(account, named)
    with for_org(org):
        found = fetch(account, org)
        if found is None:
            raise PlatformError("not_found", reason="org_kas_missing")
        version, header, body = opened(account, org, found["record"])
        login, held = body["login"], live(body)
        body.clear()
        shown = {
            "login": login,
            "version": version,
            "author": header.get("author"),
            "updated_at": found.get("updated_at"),
        }
        if held is not None:  # a running takeover of `subscriptions mailbox --from-kas` (no secret)
            shown[TAKEOVER] = {"by": held["by"], "until": held["until"]}
        return {"org_id": org, "kas": shown, **own_hint(account, org, me)}


REVEAL = "kas_reveal"
"""The act an agent proves with its own key before its password is shown (the hub's `credentials.orgkas.REVEAL`)."""


def _recorded(account: Account, org: str, record_id: str, version: int) -> None:
    """The hub recorded that this client shows the password of the record `record_id` of `version` (`POST
    /v1/orgs/{org}/kas/reveal`). The person's own identity is answered `{}` at once. An agent with its own identity is
    answered the statement to sign (`proof`): the tool signs it with the agent's key only when it names exactly this
    act, this organization, this record and version, this agent and its person (`ownproof.signed`), and sends the
    request again with the proof; only that request records the reveal. Any other answer is `response_invalid`."""
    named = {"record_id": record_id, "version": version}
    answer = account.call("POST", _url(org, "/reveal"), named)
    if answer == {}:
        return
    if set(answer) != {"proof"}:
        raise unverified("response_invalid")
    proof = ownproof.signed(account, answer["proof"], act=REVEAL, target=f"{org}/{record_id}", content=named)
    if account.call("POST", _url(org, "/reveal"), {**named, "proof": proof}) != {}:
        raise unverified("response_invalid")


def reveal(account: Account, args: Any) -> dict[str, Any]:
    """`credentials reveal-kas` (module docstring): the password, after the hub recorded the reveal."""
    named = named_org(args)
    with scope(named):
        require_on(account)
    org = resolve_org(account, named)
    with for_org(org):
        found = fetch(account, org)
        if found is None:
            raise PlatformError("not_found", reason="org_kas_missing")
        version, header, body = opened(account, org, found["record"])
        try:
            # the record it opened by ID and version: one deleted and stored anew meanwhile is `version_conflict`
            _recorded(account, org, str(header["id"]), version)
        except PlatformError as error:
            body.clear()
            raise _refusal(error) from None
        login, password = body["login"], body["password"]
        body.clear()
        # the password exactly as stored: the JSON string of the answer keeps every space, tab and line break
        return {"org_id": org, "login": login, "version": version, "password": password}


def _named(record: object) -> tuple[str, int]:
    """The ID and version a fetched record's header names (the hub compares both with the stored record)."""
    header = record.get("header") if isinstance(record, dict) else None
    found = header if isinstance(header, dict) else {}
    record_id, version = found.get("id"), found.get("version")
    if not isinstance(record_id, str) or not isinstance(version, int) or isinstance(version, bool):
        raise unverified("header_invalid")
    return record_id, version


def _held_by_run(account: Account, org: str, record: object) -> dict[str, Any] | None:
    """The live reservation of a running takeover in `record` (`live`), None without one; a record that does not open
    here (`RecordUnopened`: a refusal of the record itself) shows none. A failure of the hub, of its answer's signature
    or shape, of the log or of the wraps propagates, so neither a store nor a delete is sent then."""
    try:
        _version, _header, body = opened(account, org, record)
    except RecordUnopened:
        return None
    held = live(body)
    body.clear()
    return held


def delete(account: Account, args: Any) -> dict[str, Any]:
    """`credentials delete-kas` (module docstring): the record the tool read, by its ID and version, never one stored
    meanwhile (`version_conflict`); refused while a takeover holds it (`kas_takeover_running` with `until`)."""
    named = named_org(args)
    with scope(named):
        require_on(account)
    org = resolve_org(account, named)
    with for_org(org):
        found = fetch(account, org)
        if found is None:
            raise PlatformError("not_found", reason="org_kas_missing")
        record_id, version = _named(found["record"])
        held = _held_by_run(account, org, found["record"])
        if held is not None:
            raise PlatformError("hub_refused", reason=RUNNING, until=held["until"])
        try:
            account.call("DELETE", _url(org, f"?record_id={record_id}&version={version}"))
        except PlatformError as error:
            raise _refusal(error) from None
        return {"org_id": org, "kind": KIND, "deleted": True, "version": version}


def _move_once(account: Account, org: str) -> dict[str, Any] | None:
    """One move of the caller's own record (module docstring); None without an own record."""
    record, body = read_record(account, KIND)
    if record is None:
        return None
    header = record.get("header")
    if body is None or not isinstance(header, dict) or not valid_kas(body):
        if body is not None:
            body.clear()
        # a record a replaced agent of the user wrote opens once `credentials rotate --force` signed it again: that
        # repair comes first, then the move (`kas_resign_first`); any other is `kas_unverifiable`
        raise unverified("kas_resign_first" if body is None and Resigner(account).hint(record) else "kas_unverifiable")
    version = int(str(header["version"]))
    try:
        epoch, sealed = _seal(account, org, str(header["id"]), version + 1, body)
        login = body["login"]
    finally:
        body.clear()
    answer = _write(account, org, epoch, "/move", {"record": sealed, "expected_version": version})
    return {"moved": True, "org_id": org, "version": answer.get("version"), "login": login}


def move(account: Account, args: Any) -> dict[str, Any]:
    """`credentials move-kas` (module docstring)."""
    named = named_org(args)
    with scope(named):
        require_on(account)
        me = account.me()  # one read for the organization and the admin role
    org = named if named is not None else team_org(account, me)
    with for_org(org):
        if org not in _admin_orgs(me):  # before the own record is read: no repair leads to a move then
            raise PlatformError("invalid_argument", reason=NOT_ADMIN)
        try:
            result = _move_once(account, org)
        except PlatformError as error:
            if error.fields.get("hub_error") != "version_conflict":
                raise _refusal(error) from None
            try:  # a version written meanwhile: read again once
                result = _move_once(account, org)
            except PlatformError as again:
                raise _refusal(again) from None
        if result is not None:
            return result
        found = fetch(account, org)
        header = None if found is None else found["record"].get("header")
        stored = {"version": header.get("version")} if isinstance(header, dict) else None
        refusals.not_done("move", PlatformError("not_found", reason="org_kas_missing"), org_id=org)
        return {"moved": False, "org_id": org, "reason": "no_own_kas", "kas": stored}


def mark_own(account: Account, entries: list[dict[str, Any]]) -> None:
    """`credentials list`: the user's own `kas` record names its step while the switch is on (`own_step`, module
    docstring), with `--org` of the organization `team_org` takes without one, else `--org <org_id>` to fill in; the
    admin role is the one of that organization, else of any team organization. The repair the row names already
    (`next`, `resign.Resigner.hint`) stays first. Both reads are ancillary (`GET /v1/config`, then one `GET /v1/me`):
    when either fails, the rows stay the ones of before; a log that cannot be read names no organization. It never
    raises."""
    rows = [entry for entry in entries if entry.get("kind") == KIND]
    if not rows:
        return
    try:
        if not org_kas_on(account):
            return
        me = account.me()
    except PlatformError as error:
        refusals.not_read("own_kas", error)
        return  # an ancillary read: the list stays the one of before when the switch or the profile cannot be read
    try:
        org: str | None = team_org(account, me)
    except PlatformError as error:
        refusals.not_read("own_kas", error)
        org = None
    admin = org in _admin_orgs(me) if org is not None else _team_admin(me)
    for entry in rows:
        entry.update(must_move=True, next=own_step(admin, org, entry.get("next")))
