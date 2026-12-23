"""Subscriptions owned by an organization (ADR-1892): list them, move the own ones to the organization and back, and
rotate the organization's credential key.

Every active admin of an organization reads its credential key (KM-35 as amended) and so every one of its
subscriptions, the own mailbox included; the other `subscriptions` commands (`login`, `check --org`, `logout`,
`rename`, `note`, `use`, `mailbox`, `remove`) take an organization's subscription by its ID like an own one
(`agent_platform.subscriptions.owner_keys`).

- `subscriptions org --org <org>`: `GET /v1/orgs/{org}/subscriptions`, each row with its label and address opened
  with the organization's key, the organization's subscription of the second agent program (`program_subscriptions`,
  ADR-1882 as amended on 2026-12-21: kind, ID and version; its login is `agent-platform program login --org <org>`),
  `rotation_due`, and - only while the organization holds a KAS login (ADR-418 as amended on 2026-12-23) - that login
  apart (`kas`: ID and version only, also while the switch `org_kas` is off, when no command shows it); without one
  the answer is that of before.
- `subscriptions transfer --org <org> --domain <domain> [--dry-run]`: the caller's own further subscriptions whose
  address ends in `@<domain>` (ignoring case) move to the organization without a new login. The tool opens each with
  the caller's `CK`, records the job (`POST /v1/orgs/{org}/subscription-transfers`) and seals each record again under
  the organization's newest epoch with the same ID and the next version (`PUT .../items/{id}`), one short request per
  record; a record that does not open ends `failed` with its reason. `--job <id>` goes on with the pending items of an
  earlier job (after an interruption). The hub shows the job to every admin.
- `subscriptions transfer --org <org> --back --job <id>`: the rollback - the records the caller moved with that job go
  back under the caller's own `CK`, as a job of the direction `to_user`.
- `subscriptions org-rotate --org <org>`: a new epoch of the organization's credential key, wrapped for every reader
  of the verified log (assigned devices, active admins, their agents), with every record of the organization sealed
  again under it - its subscriptions, its subscription of the second program, its KAS login and its company GitHub
  records, all or nothing; only when the KAS login is among them does the answer count them by kind (`kinds`). Run it
  when `subscriptions org` says `rotation_due` (an admin was removed or demoted). In a session the hub sends no KAS
  login of the organization (the owner's order "never to a session", `agent_platform.orgkas`) and refuses a rotation
  of an organization that holds one (`403 forbidden` `human_only`): the command answers `not_in_session`, nothing
  changes, and the person rotates; without a KAS login it runs in a session as before.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from agent_platform import relay, subscriptions
from agent_platform.account import Account, unverified
from agent_platform.batch import make_wrap
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.identities import fetch_identity, list_identities
from agent_platform.reader import excluded
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import DEVICE
from agent_runner.crypto.log.wraps import CRED, WrapSlot, cred_readers, revoked_agents

KIND = subscriptions.KIND
KAS = "kas"
ORG = "org"
DOMAIN_MAX = 253


def _base(org: str) -> str:
    return f"/v1/orgs/{segment(org)}"


def _now() -> str:
    return format_time(datetime.now(UTC))


def _sealed(
    account: Account, record_id: str, owner: str, *, version: int, epoch: int, key: bytes, body: dict[str, Any]
) -> dict[str, Any]:
    fields = new_header(
        id=record_id, owner=owner, kind=KIND, version=version, epoch=epoch, author=account.actor, ts=_now()
    )
    return seal_credential(key, fields, body_json(body), account.signer.sig)


def _open(account: Account, record_id: str, org: str | None) -> tuple[int, dict[str, Any]]:
    """The version and body of a subscription the caller manages (its own, or with `org` the organization's)."""
    answer = subscriptions.fetch(account, record_id)
    if answer is None:
        raise subscriptions.Unverifiable("not_found")
    keys = account.cred_keys() if org is None else account.org_cred_keys(org)
    header, body = subscriptions.open_own(account, record_id, answer, keys, org=org)
    return int(str(header["version"])), body


def org_list(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions org` (module docstring)."""
    org = uuid_argument(args.org)
    answer = account.call("GET", f"{_base(org)}/subscriptions")
    rows = rows_of(answer, "subscriptions")
    keys = account.org_cred_keys(org)
    shown = []
    for row in rows:
        record_id = str(row.get("id"))
        entry: dict[str, Any] = {
            "id": record_id,
            "version": row.get("version"),
            "state": row.get("state"),
            "need": row.get("need"),
        }
        found = subscriptions.fetch(account, record_id)
        try:
            if found is None:
                raise subscriptions.Unverifiable("not_found")
            _header, body = subscriptions.open_own(account, record_id, found, keys, org=org)
            entry.update(name=body.get("name"), email=body.get("email"), own_mailbox="mailbox" in body)
            entry["status"] = "logged_in" if "token" in body else "not_logged_in"
            body.pop("mailbox", {}).clear()
            body.clear()
        except subscriptions.Unverifiable as error:
            entry["unverifiable"] = error.code
        shown.append(entry)
    # the organization's subscription of the second agent program (ADR-1882 as amended): its metadata, no secret; its
    # KAS login (ADR-418 as amended on 2026-12-23), listed among the same primary records, is no subscription: only
    # its ID and version; no command is named, since `credentials show-kas` is refused while the switch `org_kas` is
    # off, and a record stored while it was on stays listed for the rotation
    program: list[dict[str, Any]] = []
    kas: dict[str, Any] | None = None
    for item in rows_of(answer, "program_records") if "program_records" in answer else []:
        record = item.get("record")
        header = record.get("header") if isinstance(record, dict) else {}
        header = header if isinstance(header, dict) else {}
        if item.get("kind") == KAS:
            kas = {"id": header.get("id"), "version": header.get("version")}
            continue
        program.append(
            {"kind": item.get("kind"), "id": header.get("id"), "version": header.get("version"), "status": "logged_in"}
        )
    listed: dict[str, Any] = {
        "org_id": org,
        "subscriptions": shown,
        "program_subscriptions": program,
        "rotation_due": answer.get("rotation_due") is True,
    }
    if kas is not None:  # only while the organization holds a KAS login: without one the answer of before
        listed["kas"] = kas
    return listed


def _domain(value: str) -> str:
    domain = value.strip().lower().removeprefix("@")
    if not domain or len(domain) > DOMAIN_MAX or any(char.isspace() or char == "@" for char in domain):
        raise PlatformError("invalid_argument", reason="domain")
    return domain


def _matching(account: Account, domain: str) -> list[dict[str, Any]]:
    """The caller's own further subscriptions whose address ends in `@domain`, opened with its `CK` (label and
    address only are kept)."""
    found = []
    for meta in subscriptions.listed(account):
        if meta["primary"]:
            continue
        try:
            _version, body = _open(account, meta["id"], None)
        except subscriptions.Unverifiable as error:
            found.append({"id": meta["id"], "unverifiable": error.code})
            continue
        email = body.get("email")
        name = body.get("name")
        body.pop("mailbox", {}).clear()
        body.clear()
        if isinstance(email, str) and email.lower().endswith(f"@{domain}"):
            found.append({"id": meta["id"], "name": name, "email": email})
    return found


def ensure_key(account: Account, org: str) -> tuple[int, bytes]:
    """The organization's newest key the caller holds; the first epoch when the organization has none yet (an admin
    creates it, `POST /v1/orgs/{org}/credentials/rotate` with no record)."""
    if account.org_cred_keys(org):
        return account.org_cred_key(org)
    try:
        return _rotate(account, org, 1, [])
    except PlatformError as error:
        if error.fields.get("hub_error") == "version_conflict":
            # the organization has a key already, which has not reached the caller yet (catch-up of another holder)
            raise unverified("org_key_missing") from None
        raise


def _move(account: Account, org: str, job: str, record_id: str, target: str | None) -> dict[str, Any]:
    """Seal one record for its new owner (`target` None: the organization) and store it as the job's item."""
    url = f"{_base(org)}/subscription-transfers/{segment(job)}/items/{segment(record_id)}"
    try:
        version, body = _open(account, record_id, org if target is not None else None)
    except subscriptions.Unverifiable as error:
        account.call("PUT", url, {"failed": error.code})
        return {"id": record_id, "state": "failed", "reason": error.code}
    try:
        if target is None:
            epoch, key = account.org_cred_key(org)
            record = _sealed(account, record_id, org, version=version + 1, epoch=epoch, key=key, body=body)
        else:
            epoch, key = account.cred_key()
            record = _sealed(account, record_id, target, version=version + 1, epoch=epoch, key=key, body=body)
    finally:
        body.pop("mailbox", {}).clear()
        body.clear()
    answer = account.call("PUT", url, {"record": record, "expected_version": version})
    return {"id": record_id, "state": answer.get("state"), "version": answer.get("version")}


def _job(account: Account, org: str, job: str) -> dict[str, Any]:
    answer = account.call("GET", f"{_base(org)}/subscription-transfers/{segment(job)}")
    if not isinstance(answer.get("transfer"), dict) or not isinstance(answer.get("items"), list):
        raise unverified("response_invalid")
    return answer


def transfer(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions transfer` (module docstring)."""
    org = uuid_argument(args.org)
    if args.back:
        if args.job is None or args.domain is not None or args.dry_run:
            raise PlatformError("invalid_argument", reason="transfer")
        return _back(account, org, uuid_argument(args.job))
    if args.job is not None:
        return _resume(account, org, uuid_argument(args.job))
    if args.domain is None:
        raise PlatformError("invalid_argument", reason="domain")
    domain = _domain(args.domain)
    matching = _matching(account, domain)
    movable = [item for item in matching if "unverifiable" not in item]
    if args.dry_run or not movable:
        return {"org_id": org, "domain": domain, "dry_run": bool(args.dry_run), "subscriptions": matching}
    ensure_key(account, org)
    job = uuid7()
    body = {
        "id": job,
        "direction": "to_org",
        "filter": f"domain={domain}",
        "subscriptions": sorted(item["id"] for item in movable),
    }
    account.call("POST", f"{_base(org)}/subscription-transfers", body)
    return _resume(account, org, job)


def _resume(account: Account, org: str, job: str) -> dict[str, Any]:
    """Move every pending item of the job, one request each; the job's status afterwards."""
    view = _job(account, org, job)
    direction = view["transfer"].get("direction")
    target = None if direction == "to_org" else account.user_id
    moved = [
        _move(account, org, job, str(item["subscription_id"]), target)
        for item in view["items"]
        if isinstance(item, dict) and item.get("state") == "pending"
    ]
    final = _job(account, org, job)
    return {"org_id": org, "transfer": final["transfer"], "moved": moved, "items": final["items"]}


def _back(account: Account, org: str, job: str) -> dict[str, Any]:
    """The rollback of a job of the caller (module docstring): a new job of the direction `to_user`."""
    view = _job(account, org, job)
    if view["transfer"].get("direction") != "to_org" or view["transfer"].get("started_by") != account.user_id:
        raise PlatformError("invalid_argument", reason="transfer")
    done = sorted(
        str(item["subscription_id"])
        for item in view["items"]
        if isinstance(item, dict) and item.get("state") == "done" and item.get("from_owner") == account.user_id
    )
    if not done:
        return {"org_id": org, "subscriptions": []}
    back = uuid7()
    body = {"id": back, "direction": "to_user", "filter": f"back={job}", "subscriptions": done}
    account.call("POST", f"{_base(org)}/subscription-transfers", body)
    return _resume(account, org, back)


def _org_records(account: Account, org: str, keys: dict[int, bytes]) -> list[tuple[str, int, dict[str, Any]]]:
    """Every record of the organization opened with its key: its subscriptions, its primary records of
    `program_records` - its subscription of the second agent program (ADR-1882 as amended on 2026-12-21) and its KAS
    login (kind `kas`, ADR-418 as amended on 2026-12-23) - and its company GitHub records, as `(kind, version, body)`
    with the record ID in `body["__id"]`."""
    found: list[tuple[str, int, dict[str, Any]]] = []
    answer = account.call("GET", f"{_base(org)}/subscriptions")
    for row in rows_of(answer, "subscriptions"):
        record_id = str(row.get("id"))
        version, body = _open(account, record_id, org)
        found.append((KIND, version, {**body, "__id": record_id}))
    log = account.org_log(org)
    skip = excluded(account, log)
    readers = cred_readers([log.state], org, skip)
    # absent in the answer of a hub before ADR-1882 as amended: such a hub holds no record of the kind
    for item in rows_of(answer, "program_records") if "program_records" in answer else []:
        record = item.get("record")
        header = record.get("header") if isinstance(record, dict) else None
        if not isinstance(header, dict) or (header.get("owner"), header.get("kind")) != (org, item.get("kind")):
            raise subscriptions.Unverifiable("header_invalid")
        # the KAS login of an author that left is rotated by the remaining admins (`former_reader_key`)
        former = (org, skip) if item.get("kind") == KAS else None
        version, opened = opened_org_record(log, readers, keys, record, former=former)
        found.append((str(item["kind"]), version, {**opened, "__id": str(header.get("id"))}))
    identities, _defaults = list_identities(account)
    for meta in identities:
        if meta.owner_kind != ORG or meta.owner_id != org:
            continue
        identity = fetch_identity(account, meta.id)
        stored = None if identity is None else identity.get("record")
        version, opened = opened_org_record(log, readers, keys, stored)
        found.append(("github", version, {**opened, "__id": meta.id}))
    return found


def former_reader_key(log: Any, org: str, author: object, skip: frozenset[str] = frozenset()) -> str | None:
    """The signing key (b64u) `author` had in the newest state of the organization's verified log in which it was an
    admin of the organization or an agent of such an admin (`cred_readers` of that one state without its devices: no
    device ever writes the organization's `kas` record); None when it never was one in any state, or when it is an
    agent revoked by the log's current state (ADR-418 as amended on 2026-12-23, the rule of a former reader).

    A key of this path is valid only for a record under the newest epoch of the organization's key the caller holds
    (`opened_org_record`): every rotation seals every record again, signed by the rotating admin, so a legitimate record
    of an author who left lies under the newest epoch until the next rotation, and a record such an author signs under
    an older epoch after a rotation is refused."""
    if not isinstance(author, str) or author in revoked_agents([log.state]):
        return None
    for state in reversed(log.states):
        found = state.principals.get(author)
        if found is not None and found.kind != DEVICE and author in cred_readers([state], org, skip):
            return str(found.sig)
    return None


def opened_org_record(
    log: Any,
    readers: frozenset[str],
    keys: dict[int, bytes],
    record: Any,
    *,
    former: tuple[str, frozenset[str]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """The version and body of a record of the organization, after the check of its author: a reader of the
    organization's credential key in the verified log's current state (`author_not_writer` otherwise). With `former`
    (`(org, excluded devices)`, only for the organization's `kas` record, ADR-418 as amended on 2026-12-23) also a
    former admin or admin's agent by `former_reader_key`, checked with the key it had then and only for a record under
    the newest epoch the caller holds (`max(keys)`, else `author_not_writer`): so the remaining admins read and rotate
    the KAS login when its author left, and nothing a former admin signs under an older epoch opens. With `former` no
    device is an author at all, also not a current reader: no device writes the `kas` record (ADR-418 as amended)."""
    header = record.get("header") if isinstance(record, dict) else None
    author = header.get("author") if isinstance(header, dict) else None
    member = log.state.principals.get(author) if isinstance(author, str) else None
    if former is not None and member is not None and member.kind == DEVICE:
        raise subscriptions.Unverifiable("author_not_writer")
    sig = None if member is None or author not in readers else str(member.sig)
    newest_only = False
    if sig is None and former is not None:
        sig = former_reader_key(log, former[0], author, former[1])
        newest_only = True
    if sig is None:
        raise subscriptions.Unverifiable("author_not_writer")
    try:
        checked = verify_credential(record, b64u_decode(sig, 32))
        epoch = int(str(checked["epoch"]))
        if newest_only and (not keys or epoch != max(keys)):
            raise subscriptions.Unverifiable("author_not_writer")
        key = keys.get(epoch)
        if key is None:
            raise subscriptions.Unverifiable("epoch_stale")
        opened = parse_json(open_credential(key, record, b64u_decode(sig, 32)))
    except CryptoError as error:
        raise subscriptions.Unverifiable(error.code) from None
    if not isinstance(opened, dict):
        raise subscriptions.Unverifiable("params_invalid")
    return int(str(checked["version"])), opened


def _rotate(account: Account, org: str, epoch: int, opened: list[tuple[str, int, dict[str, Any]]]) -> tuple[int, bytes]:
    log = account.org_log(org)
    if not log.state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    readers = sorted(cred_readers([log.state], org, excluded(account, log)))
    key = secrets.token_bytes(32)
    kems = {reader: b64u_decode(log.state.principals[reader].kem, 32) for reader in readers}
    wraps = [make_wrap(account.signer, WrapSlot(CRED, org, epoch, reader), kems[reader], key) for reader in readers]
    records = []
    for kind, version, body in opened:
        record_id = body.pop("__id")
        fields = new_header(
            id=record_id, owner=org, kind=kind, version=version + 1, epoch=epoch, author=account.actor, ts=_now()
        )
        records.append(seal_credential(key, fields, body_json(body), account.signer.sig))
    account.call("POST", f"{_base(org)}/credentials/rotate", {"epoch": epoch, "wraps": wraps, "records": records})
    account.refresh_wraps()
    return epoch, key


def org_rotate(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions org-rotate` (module docstring)."""
    org = uuid_argument(args.org)
    keys = account.org_cred_keys(org)
    if not keys:
        raise unverified("org_key_missing")
    try:
        opened = _org_records(account, org, keys)
    except subscriptions.Unverifiable as error:
        raise unverified(error.code) from None
    kinds: dict[str, int] = {}
    for kind, _version, _body in opened:
        kinds[kind] = kinds.get(kind, 0) + 1
    try:
        epoch, _key = _rotate(account, org, max(keys) + 1, opened)
    except PlatformError as error:
        if relay.relay_path() is not None and error.detail.get("reason") == "human_only":
            # in a session the hub sends no KAS login of the organization and refuses a rotation without it (the
            # owner's order "never to a session", `relay.ORG_KAS_IN_SESSION`); nothing changed
            raise PlatformError("not_in_session") from None
        raise
    finally:
        for _kind, _version, body in opened:
            body.pop("mailbox", {}).clear()
            body.clear()
    found: dict[str, Any] = {"org_id": org, "epoch": epoch, "records": len(opened)}
    if KAS in kinds:
        # the KAS login sealed again (ADR-418 as amended): the records counted by kind, the KAS login as `kas`, never as
        # a subscription; without one the answer is the one of before
        found["kinds"] = dict(sorted(kinds.items()))
    return found


def register(tree: Tree, group: Any) -> None:
    """The commands of this module in the group `subscriptions`."""
    sub = tree.command(
        group,
        "org",
        org_list,
        "the subscriptions of an organization you are an admin of (every admin sees and manages them alike)",
        example="agent-platform subscriptions org --org <org_id>",
        words="organisation abos firma admin verwalten organization subscriptions company admin manage",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        group,
        "transfer",
        transfer,
        "move your own subscriptions of an address domain to an organization without a new login (or --back)",
        writes=True,
        example="agent-platform subscriptions transfer --org <org_id> --domain example.com --dry-run",
        words="übertragen umziehen organisation domain abos transfer move organization domain subscriptions",
        then="agent-platform subscriptions org --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--domain", help="the address domain, e.g. example.com (addresses ending in @<domain>)")
    sub.add_argument("--dry-run", action="store_true", help="only show which subscriptions would move")
    sub.add_argument("--job", help="go on with the pending items of this job (with --back: undo it)")
    sub.add_argument("--back", action="store_true", help="move the subscriptions of --job back to you")
    sub = tree.command(
        group,
        "org-rotate",
        org_rotate,
        "a new key for an organization's credentials after an admin left (when `subscriptions org` says rotation_due)",
        writes=True,
        example="agent-platform subscriptions org-rotate --org <org_id>",
        words="schlüssel rotieren organisation admin entfernt rotate key organization admin removed",
    )
    sub.add_argument("--org", required=True)
