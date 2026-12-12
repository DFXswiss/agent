"""Mailboxes of the user that sessions read through the platform (KOR-74, ADR-099; 03-api.md section 4.8,
11-agent-access.md section 8.4; rules E-31, E-04).

Every mailbox is a `mailbox` record of the user (`contracts/credentials/mailbox.json`), sealed under the user's `CK`;
the hub never sees host, user, password, address, name or purpose. The primary one is the mailbox of the automatic
login (`credentials set-mailbox` writes it too). Sessions never see a password: they read a mailbox released to their
workgroup with the operation `mail.find`.

- `mailbox list`: `GET /v1/me/mailboxes`, then every record (`GET /v1/mailboxes/{id}`), checked like every own record
  (owner, ID and kind of the header, author the user, the actor or a device the verified logs entitle to the user's
  `CK` - the reader's rule of ADR-082 section 9.5, as the web client's -, signature, the user's `CK` of the record's
  epoch, a body of the contract). Per mailbox: `name`, `email`, `purpose`, `primary`, the IMAP host, port and user and
  `wgs` (the sealed release; the hub's mirror is named `mirror` only when it differs), never the password. A record
  that does not open is `unverifiable` with its code (one a replaced agent of the user wrote last names the rotation
  of `CK` that re-signs it, `resign.REPAIR`, as `next`); one gone between the list and its read is left out.
- `resign_replaced` (after every rotation of `CK`, `credkey`; ADR-082 section 9.14): every further mailbox a replaced
  agent of the user wrote last is opened with the re-signer's rule (`agent_platform.resign`) and sealed again by the
  actor like `change`; one that verifies is not written, one that does not open that way stays as it is.
- `mailbox add`: a new record (UUIDv7, version 1, `expected_version` 0) with the password from stdin; the name is
  unique among the user's mailboxes.
- `mailbox change` and `mailbox release`: the record is opened, changed and sealed again under the user's newest `CK`
  (version + 1, author the actor), `PUT /v1/mailboxes/{id}`; one retry after `version_conflict`/`epoch_stale`.
  Every write sends the plaintext mirror `use {wgs}` of the release it sealed (`{wgs: []}` when none; the sealed body
  then has no `use`).
- `mailbox check`: the device request `mailbox.check` with the opened body (`{mailbox}`); the device tries the login.
  A mailbox with the provider's own sign-in is refused (`invalid_argument` `provider_sign_in`): the check signs in
  with a password; `mail.find` checks such a mailbox.
- `mailbox signin` (ADR-904 stage S2c): the owner signs in at the provider in the browser with the owner's own client
  (`mailsignin.authorize`); the refresh token, the client ID (and secret, from stdin) and the provider's addresses are
  sealed as `oauth` into a new mailbox, or into the mailbox `--id` in place of its password. `mailbox list` names the
  sign-in (`sign_in`: `password` or `provider`), never a token or secret.
- `mailbox delete`: `DELETE /v1/mailboxes/{id}` (`404` counts as done).

Writing to a mailbox (ADR-904 stage S2a; sessions use `mail.draft`, `mail.send` and `mail.label`):
- `mailbox add` and `mailbox change` take the SMTP server of `mail.send` (`--smtp-host`, `--smtp-port`, default
  `DEFAULT_SMTP_PORT`, implicit TLS with the IMAP user and password) and `--smtp-saves-sent` (the server keeps a copy
  of every sent mail itself); `change --no-smtp` removes the SMTP server.
- `mailbox write`: the owner's settings, `PUT /v1/mailboxes/{id}/write` - `--business` (the mailbox serves every task
  of a workgroup it is released to; without it it is personal: only the owner's own tasks in a workgroup of the
  owner's private organization where the owner alone writes, decision 13) and `--confirm` (every `mail.send` waits for
  the owner's confirmation, decision 8; optional, E-11); both are replaced.
- `mailbox confirmations`: the sends the hub holds for the user's confirmation (`GET /v1/me/mailbox-confirmations`),
  each with its message - recipients, subject and body - read from the operation's sealed parameters in the task's
  events and verified (`tasks.open_verified`, as the situation view opens a question); a message that does not open is
  shown without it (`message: null`).
- `mailbox confirm`: confirm (or with `--deny` decline) one held send, `PUT /v1/mailboxes/{id}/confirmations/
  {operation}`, read in `confirmations` first; the answer names the message it decided on again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from agent_platform import mailsignin
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.credentials import MAILBOX_NAME_RE, MAX_PURPOSE, MAX_RELEASES, valid_mailbox, valid_oauth
from agent_platform.devicereq import choose_device, device_keys, finish, submit, wait
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import scope_events
from agent_platform.resign import Resigner, left
from agent_platform.tasks import open_verified
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import body_json, format_time, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7

KIND = "mailbox"
CONCURRENT = frozenset({"version_conflict", "epoch_stale"})
DEFAULT_PORT = 993
DEFAULT_WAIT_S = 60
SHOWN = ("name", "email", "purpose", "imap_host", "imap_port", "imap_user", "smtp_host", "smtp_port", "smtp_saves_sent")
DEFAULT_SMTP_PORT = 465
SMTP_FIELDS = ("smtp_host", "smtp_port", "smtp_saves_sent")
MESSAGE_FIELDS = ("to", "cc", "bcc", "subject", "body")


class Unverifiable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- the hub's list and records ---


def _meta(item: object) -> dict[str, Any]:
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or not isinstance(item.get("primary"), bool)
        or not (item.get("use") is None or isinstance(item.get("use"), dict))
    ):
        raise unverified("response_invalid")
    return item


def listed(account: Account) -> list[dict[str, Any]]:
    """`GET /v1/me/mailboxes` (`response_invalid` when malformed)."""
    return [_meta(item) for item in rows_of(account.call("GET", "/v1/me/mailboxes"), "mailboxes")]


def fetch(account: Account, record_id: str) -> dict[str, Any] | None:
    """`GET /v1/mailboxes/{id}`; None when the record is gone."""
    try:
        return account.call("GET", f"/v1/mailboxes/{segment(record_id)}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise


def _author_key(account: Account, header: dict[str, Any], resigner: Resigner | None) -> bytes:
    """The key of the user, the actor, any other active agent of the user (ADR-432) or an entitled device; with
    `resigner` also of a replaced agent of the user within its history (`agent_platform.resign`); `author_not_writer`
    otherwise."""
    author = header.get("author")
    if isinstance(author, str) and author in (account.user_id, account.actor):
        return account.key_of(author)
    sibling = account.sibling_key(author)
    if sibling is not None:  # any other active agent of the user (ADR-432)
        return sibling
    found = device_keys(account, author) if isinstance(author, str) else None
    if found is not None:
        return found[1]
    key = None if resigner is None else resigner.key(author, header.get("ts"), header.get("epoch"))
    if key is None:
        raise Unverifiable("author_not_writer")
    return key


def open_own(
    account: Account,
    record_id: str,
    answer: dict[str, Any],
    keys: dict[int, bytes],
    resigner: Resigner | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The checked header and body of an own mailbox record (module docstring); `Unverifiable` otherwise. Only the
    re-seal after a rotation (`resign_replaced`) passes `resigner`."""
    record = answer.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    if (
        answer.get("owner_id") != account.user_id
        or not isinstance(header, dict)
        or (header.get("id"), header.get("owner"), header.get("kind")) != (record_id, account.user_id, KIND)
    ):
        raise Unverifiable("header_invalid")
    key = _author_key(account, header, resigner)
    try:
        checked = verify_credential(record, key)
        ck = keys.get(int(str(checked["epoch"])))
        if ck is None:
            raise Unverifiable("epoch_stale")
        body = parse_json(open_credential(ck, record, key))
    except CryptoError as error:
        raise Unverifiable(error.code) from None
    if not isinstance(body, dict) or not valid_mailbox(body):
        raise Unverifiable("params_invalid")
    return checked, body


def _wgs(body: dict[str, Any]) -> list[str]:
    return list(body.get("use", {"wgs": []})["wgs"])


Opened = tuple[dict[str, Any], dict[str, Any] | str, dict[str, str]]
"""`(meta, body, {})` of a mailbox that opens, `(meta, code, hint)` of one that does not (`resign.Resigner.hint`)."""


def _opened(account: Account) -> list[Opened]:
    """Every own mailbox still there, opened or with the code why not (`Opened`)."""
    found = listed(account)
    keys = account.cred_keys() if found else {}
    resigner = Resigner(account)  # reads the logs only for a record a former author wrote
    result: list[Opened] = []
    for meta in found:
        answer = fetch(account, meta["id"])
        if answer is None:
            continue
        try:
            result.append((meta, open_own(account, meta["id"], answer, keys)[1], {}))
        except Unverifiable as error:
            hint = resigner.hint(answer.get("record")) if error.code == "author_not_writer" else {}
            result.append((meta, error.code, hint))
    return result


def _entry(meta: dict[str, Any], body: dict[str, Any] | str, hint: dict[str, str]) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": meta["id"], "primary": meta["primary"]}
    if isinstance(body, str):
        # never read for a session while it does not verify (ADR-082 section 9.14); the rotation of `CK` as `next`
        # only when it re-signs this record (a replaced agent of the user wrote it)
        return {**entry, "status": "unverifiable", "code": body, **hint}
    wgs = _wgs(body)
    shown = {name: body.get(name) for name in SHOWN if name in body or name not in SMTP_FIELDS}
    sign_in = "provider" if "oauth" in body else "password"
    entry.update(shown, status="verified", wgs=wgs, sign_in=sign_in)
    if isinstance(meta.get("write"), dict):  # ADR-904 stage S2a: the writing settings, from a hub that sends them
        entry["write"] = meta["write"]
    mirror = (meta.get("use") or {}).get("wgs", [])
    if sorted(mirror) != sorted(wgs):
        entry["mirror"] = mirror
    return entry


def overview(account: Account) -> dict[str, Any]:
    """`mailbox list` (module docstring): the primary one first, then by name, the unverifiable ones last."""
    entries = [_entry(meta, body, hint) for meta, body, hint in _opened(account)]
    entries.sort(key=lambda item: (not item["primary"], "name" not in item, item.get("name") or "", item["id"]))
    return {"mailboxes": entries}


def _valid_name(name: str) -> None:
    if not MAILBOX_NAME_RE.fullmatch(name):
        raise PlatformError("invalid_argument", reason="name")


def _unique(account: Account, name: str, record_id: str) -> None:
    """`invalid_argument` for a name that already names another own mailbox (one that opens)."""
    for meta, body, _hint in _opened(account):
        if meta["id"] != record_id and isinstance(body, dict) and body.get("name") == name:
            raise PlatformError("invalid_argument", reason="name_taken")


def _purpose(value: str | None) -> str | None:
    if value is not None and not 0 < len(value) <= MAX_PURPOSE:
        raise PlatformError("invalid_argument", reason="purpose")
    return value


# --- writes ---


def _seal_put(account: Account, record_id: str, body: dict[str, Any], version: int) -> dict[str, Any] | None:
    """Seal `body` as version + 1 and store it at `version` with the mirror of its release; None after a concurrent
    write (module docstring)."""
    epoch, key = account.cred_key()
    fields = new_header(
        id=record_id,
        owner=account.user_id,
        kind=KIND,
        version=version + 1,
        epoch=epoch,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
    )
    record = seal_credential(key, fields, body_json(body), account.signer.sig)
    put: dict[str, Any] = {"record": record, "expected_version": version, "use": {"wgs": _wgs(body)}}
    if "oauth" in body:  # never the mailbox of the automatic login (ADR-904 stage S2c)
        put["login"] = False
    try:
        stored = account.call("PUT", f"/v1/mailboxes/{segment(record_id)}", put)
    except PlatformError as error:
        if error.fields.get("hub_error") in CONCURRENT:
            return None
        raise
    return {"mailbox_id": record_id, "version": stored.get("version")}


def create(account: Account, body: dict[str, Any]) -> dict[str, Any]:
    record_id = uuid7()
    for _attempt in range(2):
        stored = _seal_put(account, record_id, body, 0)
        if stored is not None:
            return stored
    raise PlatformError("hub_refused", hub_error="version_conflict")


def change(account: Account, record_id: str, edit: Any, resigner: Resigner | None = None) -> dict[str, Any]:
    """Open the own mailbox, apply `edit(body)` and seal it again (module docstring); its version. With `resigner`
    (only `resign_replaced`) a record of a replaced agent of the user opens as well."""
    for _attempt in range(2):
        answer = fetch(account, record_id)
        if answer is None:
            raise PlatformError("not_found")
        try:
            header, body = open_own(account, record_id, answer, account.cred_keys(), resigner)
        except Unverifiable as error:
            raise unverified(error.code) from None
        edit(body)
        if not valid_mailbox(body):
            raise PlatformError("invalid_argument", reason="mailbox")
        stored = _seal_put(account, record_id, body, int(str(header["version"])))
        body.clear()
        if stored is not None:
            return stored
    raise PlatformError("hub_refused", hub_error="version_conflict")


def _release(values: list[str] | None) -> list[str]:
    wgs = sorted({uuid_argument(wg) for wg in values or []})
    if len(wgs) > MAX_RELEASES:
        raise PlatformError("invalid_argument", reason="wg")
    return wgs


def add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    wgs = _release(args.wg)
    _valid_name(args.name)
    body: dict[str, Any] = {
        "imap_host": args.imap_host.strip(),
        "imap_port": args.imap_port,
        "imap_user": args.imap_user.strip(),
        "imap_password": context.read_stdin().removesuffix("\n"),
        "email": args.email.strip(),
        "name": args.name,
    }
    if _purpose(args.purpose) is not None:
        body["purpose"] = args.purpose
    if wgs:
        body["use"] = {"wgs": wgs}
    body.update(_smtp(args.smtp_host, args.smtp_port, args.smtp_saves_sent))
    if not valid_mailbox(body):
        raise PlatformError("invalid_argument", reason="mailbox")
    _unique(account, args.name, "")
    result = create(account, body)
    body.clear()
    return {**result, "name": args.name, "wgs": wgs}


def change_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    record_id = uuid_argument(args.id)
    _purpose(args.purpose)
    if args.name is not None:
        _valid_name(args.name)
        _unique(account, args.name, record_id)
    given = {
        "name": args.name,
        "email": None if args.email is None else args.email.strip(),
        "imap_host": None if args.imap_host is None else args.imap_host.strip(),
        "imap_port": args.imap_port,
        "imap_user": None if args.imap_user is None else args.imap_user.strip(),
        "purpose": args.purpose,
        "imap_password": context.read_stdin().removesuffix("\n") if args.password_stdin else None,
    }
    changes = {name: value for name, value in given.items() if value is not None}
    if args.no_smtp and (args.smtp_host is not None or args.smtp_port is not None or args.smtp_saves_sent is not None):
        raise PlatformError("invalid_argument", reason="smtp")
    saves = None if args.smtp_saves_sent is None else args.smtp_saves_sent == "yes"
    smtp = {"smtp_port": args.smtp_port, "smtp_saves_sent": saves}
    changes.update({name: value for name, value in smtp.items() if value is not None})
    if args.smtp_host is not None:
        changes["smtp_host"] = args.smtp_host.strip()
    if not changes and not args.no_smtp:
        raise PlatformError("invalid_argument", reason="nothing_to_change")

    def edit(body: dict[str, Any]) -> None:
        if args.no_smtp:
            for name in SMTP_FIELDS:
                body.pop(name, None)
        body.update(changes)
        if "smtp_host" in body:
            body.setdefault("smtp_port", DEFAULT_SMTP_PORT)
        elif any(name in body for name in SMTP_FIELDS):
            raise PlatformError("invalid_argument", reason="smtp")  # a port or the copy setting without a server

    result = change(account, record_id, edit)
    named = sorted("password" if name == "imap_password" else name for name in changes)
    return {**result, "changed": [*named, *(["smtp_removed"] if args.no_smtp else [])]}


def _smtp(host: str | None, port: int | None, saves_sent: bool) -> dict[str, Any]:
    """The SMTP fields of a new mailbox (module docstring): none without a host."""
    if host is None:
        if port is not None or saves_sent:
            raise PlatformError("invalid_argument", reason="smtp")
        return {}
    found: dict[str, Any] = {"smtp_host": host.strip(), "smtp_port": DEFAULT_SMTP_PORT if port is None else port}
    if saves_sent:
        found["smtp_saves_sent"] = True
    return found


# --- writing (ADR-904 stage S2a) ---


def write(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`mailbox write` (module docstring)."""
    record_id = uuid_argument(args.id)
    body = {"business": bool(args.business), "confirm": bool(args.confirm)}
    answer = account.call("PUT", f"/v1/mailboxes/{segment(record_id)}/write", body)
    return {"mailbox_id": record_id, "write": answer.get("write")}


def _message(account: Account, confirmation: dict[str, Any]) -> dict[str, Any] | None:
    """The recipients, subject and body of a held send, opened from its sealed parameters (module docstring)."""
    org, wg, task, ref = (str(confirmation[key]) for key in ("org_id", "wg_id", "task_id", "operation_id"))
    for item in scope_events(account, wg, {"kinds": "operation.params", "task": task, "ref": ref}):
        opened = open_verified(account, org, wg, item)
        body = None if opened is None or opened.get("task") != task else opened.get("body")
        if not isinstance(body, dict) or body.get("operation_id") != ref or body.get("type") != "mail.send":
            continue
        params = body.get("params")
        if isinstance(params, dict):
            return {name: params.get(name) for name in MESSAGE_FIELDS if name in params}
    return None


def _held(account: Account) -> list[dict[str, Any]]:
    answer = account.call("GET", "/v1/me/mailbox-confirmations")
    return [item for item in rows_of(answer, "confirmations") if isinstance(item, dict)]


def confirmations(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    """`mailbox confirmations` (module docstring)."""
    return {"confirmations": [{**item, "message": _message(account, item)} for item in _held(account)]}


def confirm(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`mailbox confirm` (module docstring): the message, then the decision."""
    operation = uuid_argument(args.operation)
    held = next((item for item in _held(account) if item.get("operation_id") == operation), None)
    if held is None:
        raise PlatformError("not_found")
    message = _message(account, held)
    path = f"/v1/mailboxes/{segment(str(held['mailbox_id']))}/confirmations/{segment(operation)}"
    answer = account.call("PUT", path, {"allow": not args.deny})
    return {"confirmation": answer.get("confirmation"), "message": message}


def release(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    wgs = _release(args.wg)
    if args.none == bool(wgs):
        raise PlatformError("invalid_argument", reason="wg")

    def edit(body: dict[str, Any]) -> None:
        body.pop("use", None)
        if wgs:
            body["use"] = {"wgs": list(wgs)}

    result = change(account, uuid_argument(args.id), edit)
    return {**result, "wgs": wgs}


def _own_body(account: Account, record_id: str) -> dict[str, Any]:
    """The opened body of an own mailbox, with the hub's `primary` mark added under the key `primary` (not a body
    field: the callers drop it)."""
    answer = fetch(account, record_id)
    if answer is None:
        raise PlatformError("not_found")
    try:
        body = open_own(account, record_id, answer, account.cred_keys())[1]
    except Unverifiable as error:
        raise unverified(error.code) from None
    return {**body, "primary": answer.get("primary") is True}


def check(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    record_id = uuid_argument(args.id)
    body = _own_body(account, record_id)
    body.pop("primary")
    if "oauth" in body:  # `mailbox.check` signs in with a password; `mail.find` checks the provider's sign-in
        body.clear()
        raise PlatformError("invalid_argument", reason="provider_sign_in")
    prepared = submit(account, choose_device(account, args.device), "mailbox.check", {"mailbox": body})
    body.clear()
    found = wait(account, prepared, args.wait, frozenset({"done", "failed"}))
    return {"mailbox_id": record_id, **finish(prepared, found)}


def _client(args: Any, context: Context, stored: dict[str, Any]) -> mailsignin.Client:
    """The owner's client and the provider's addresses (`mailsignin`): the options first, then `--provider` (or the
    provider the mailbox stored), then what the mailbox stored (`stored`, its `oauth`; empty for a new mailbox);
    `invalid_argument` `sign_in_options` when something is missing."""
    name = args.provider or stored.get("provider")
    provider = mailsignin.PROVIDERS.get(name) if isinstance(name, str) else None
    preset: dict[str, Any] = (
        {}
        if provider is None
        else {
            "authorize_url": provider.authorize_url,
            "token_url": provider.token_url,
            "scope": provider.scope,
        }
    )
    found = {
        name: getattr(args, name) or preset.get(name) or stored.get(name)
        for name in ("authorize_url", "token_url", "client_id", "scope")
    }
    secret = context.read_stdin().removesuffix("\n") if args.client_secret_stdin else stored.get("client_secret")
    oauth = {name: value for name, value in {**found, "client_secret": secret}.items() if value}
    if not valid_oauth({**oauth, "refresh_token": "-"}) or "authorize_url" not in oauth or "scope" not in oauth:
        raise PlatformError("invalid_argument", reason="sign_in_options")
    if provider is None:
        return mailsignin.Client(
            oauth["authorize_url"], oauth["token_url"], oauth["client_id"], oauth["scope"], oauth.get("client_secret")
        )
    return mailsignin.Client(
        oauth["authorize_url"],
        oauth["token_url"],
        oauth["client_id"],
        oauth["scope"],
        oauth.get("client_secret"),
        provider.extra,
        provider.redirect_host,
    )


def _oauth(client: mailsignin.Client, refresh_token: str, provider: str | None) -> dict[str, Any]:
    oauth = {
        "token_url": client.token_url,
        "authorize_url": client.authorize_url,
        "client_id": client.client_id,
        "scope": client.scope,
        "refresh_token": refresh_token,
    }
    if client.client_secret is not None:
        oauth["client_secret"] = client.client_secret
    if provider is not None:
        oauth["provider"] = provider
    return oauth


def signin(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`mailbox signin` (ADR-904 stage S2c): the owner signs in at the provider in the browser (`mailsignin`), and the
    refresh token is sealed into a new mailbox, or into the mailbox `--id` (which then signs in this way only: its
    password is removed)."""
    if args.id is not None:
        record_id = uuid_argument(args.id)
        stored = _own_body(account, record_id)
        if stored.pop("primary", False):
            # the mailbox of the automatic login signs in with a password (ADR-904 stage S2c)
            stored.clear()
            raise PlatformError("invalid_argument", reason="primary_mailbox")
        kept = dict(stored.get("oauth", {}))
        stored.clear()
        client = _client(args, context, kept)
        provider = args.provider or kept.get("provider")
        refresh = mailsignin.authorize(client, context.environ)

        def edit(body: dict[str, Any]) -> None:
            body.pop("imap_password", None)
            body["oauth"] = _oauth(client, refresh, provider)

        result = change(account, record_id, edit)
        return {**result, "sign_in": "provider"}
    if args.name is None or args.email is None:
        raise PlatformError("invalid_argument", reason="sign_in_options")
    wgs = _release(args.wg)
    _valid_name(args.name)
    _purpose(args.purpose)
    provider = mailsignin.PROVIDERS.get(args.provider) if args.provider else None
    host = args.imap_host or (provider.imap_host if provider is not None else None)
    if host is None:
        raise PlatformError("invalid_argument", reason="sign_in_options")
    _unique(account, args.name, "")
    client = _client(args, context, {})
    body: dict[str, Any] = {
        "imap_host": host.strip(),
        "imap_port": args.imap_port,
        "imap_user": (args.imap_user or args.email).strip(),
        "email": args.email.strip(),
        "name": args.name,
    }
    if args.purpose is not None:
        body["purpose"] = args.purpose
    if wgs:
        body["use"] = {"wgs": wgs}
    if not valid_mailbox({**body, "imap_password": "-"}):
        raise PlatformError("invalid_argument", reason="mailbox")
    body["oauth"] = _oauth(client, mailsignin.authorize(client, context.environ), args.provider)
    result = create(account, body)
    body.clear()
    return {**result, "name": args.name, "wgs": wgs, "sign_in": "provider"}


def _resign(account: Account, record_id: str, resigner: Resigner) -> bool:
    """Re-sign one further mailbox a replaced agent of the user wrote last (module docstring, `resign_replaced`): False
    when it verifies as it is (nothing written), `PlatformError` when it does not open that way."""
    answer = fetch(account, record_id)
    if answer is None:
        raise PlatformError("not_found")
    try:
        open_own(account, record_id, answer, account.cred_keys())
    except Unverifiable as error:
        if error.code != "author_not_writer":
            raise unverified(error.code) from None
    else:
        return False
    change(account, record_id, lambda _body: None, resigner)
    return True


def resign_replaced(account: Account, resigner: Resigner) -> int:
    """After a rotation of `CK` (`credkey`): every further mailbox whose newest version an agent of `resigner` wrote
    is sealed again by the actor (ADR-082 section 9.14); the count. A record that does not open that way or is gone is
    left as it is (`resign.left`); a refusal of the hub fails the step, which runs again - raised once every other
    record was tried."""
    done = 0
    failure: PlatformError | None = None
    for meta in listed(account):
        if meta["primary"]:
            continue  # re-signed by the rotation itself
        try:
            done += _resign(account, meta["id"], resigner)
        except PlatformError as error:
            if not left(error):
                failure = failure or error
    if failure is not None:
        raise failure
    return done


def delete(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    record_id = uuid_argument(args.id)
    try:
        account.call("DELETE", f"/v1/mailboxes/{segment(record_id)}")
    except PlatformError as error:
        if error.fields.get("hub_error") != "not_found":
            raise
    return {"mailbox_id": record_id, "status": "deleted"}


def _list(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    return overview(account)


def register(tree: Tree) -> None:
    group = tree.group("mailbox", "mailboxes that sessions read with mail.find (never the password)")
    tree.command(
        group,
        "list",
        _list,
        "every own mailbox: name, address, purpose, primary, released workgroups (never the password)",
        example="agent-platform mailbox list",
        words="postfächer auflisten übersicht mailboxes overview list inboxes",
    )
    sub = tree.command(
        group,
        "add",
        add,
        "add a mailbox (password on stdin); sessions read it only where it is released",
        writes=True,
        example="printf '%s' \"$PASSWORD\" | agent-platform mailbox add --name signup --email bot@example.com "
        "--imap-host imap.example.com --imap-user bot@example.com",
        words="postfach hinzufügen anlegen imap passwort add mailbox inbox new",
    )
    sub.add_argument("--name", required=True, help="unique among your mailboxes: [a-z0-9][a-z0-9._-]{0,63}")
    sub.add_argument("--email", required=True)
    sub.add_argument("--imap-host", required=True)
    sub.add_argument("--imap-port", type=int, default=DEFAULT_PORT)
    sub.add_argument("--imap-user", required=True)
    sub.add_argument("--purpose", help="what it is for (up to 500 characters)")
    sub.add_argument("--wg", action="append", help="release it to this workgroup ID (repeatable)")
    _smtp_arguments(sub)
    sub = tree.command(
        group,
        "change",
        change_command,
        "change a mailbox; what is not given stays (--password-stdin: a new password on stdin)",
        writes=True,
        example='agent-platform mailbox change --id <mailbox_id> --purpose "sign-up mails"',
        words="postfach ändern bearbeiten passwort umbenennen change edit mailbox rename password",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--name")
    sub.add_argument("--email")
    sub.add_argument("--imap-host")
    sub.add_argument("--imap-port", type=int)
    sub.add_argument("--imap-user")
    sub.add_argument("--purpose")
    sub.add_argument("--password-stdin", action="store_true", help="read a new password from stdin")
    _smtp_change_arguments(sub)
    sub = tree.command(
        group,
        "release",
        release,
        "which workgroups' sessions may read a mailbox with mail.find (--none: no one)",
        writes=True,
        example="agent-platform mailbox release --id <mailbox_id> --wg <wg_id>",
        words="postfach freigeben arbeitsgruppe sitzungen release share workgroup sessions mail.find",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--wg", action="append", help="a workgroup ID whose sessions may read it (repeatable)")
    sub.add_argument("--none", action="store_true", help="release it to no workgroup")
    sub = tree.command(
        group,
        "check",
        check,
        "let a device sign in to a mailbox (mailbox.check)",
        example="agent-platform mailbox check --id <mailbox_id>",
        words="postfach prüfen testen anmeldung check mailbox test login",
        then="agent-platform credentials check --request <request_id>",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--device", help="the execution device (default: an online one of the user)")
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the device (0-600)")
    sub = tree.command(
        group,
        "signin",
        signin,
        "sign in to a mailbox at its provider in the browser (no IMAP password), with your own client at the provider",
        writes=True,
        example="agent-platform mailbox signin --provider microsoft --client-id <your client id> --name work "
        "--email you@example.com --wg <wg_id>",
        words="postfach anmelden anbieter oauth microsoft google refresh token signin sign in provider mailbox",
    )
    sub.add_argument("--id", help="sign in again to this mailbox (its password, if any, is removed)")
    sub.add_argument("--provider", choices=sorted(mailsignin.PROVIDERS), help="the provider's public endpoints")
    sub.add_argument("--client-id", help="the ID of the client you registered at the provider")
    sub.add_argument("--client-secret-stdin", action="store_true", help="read your client's secret from stdin")
    sub.add_argument("--authorize-url", help="the provider's authorization address (without --provider)")
    sub.add_argument("--token-url", help="the provider's token address (without --provider)")
    sub.add_argument("--scope", help="the scopes for IMAP and offline access (without --provider)")
    sub.add_argument("--name", help="a new mailbox: unique among your mailboxes")
    sub.add_argument("--email", help="a new mailbox: its address")
    sub.add_argument("--imap-host", help="a new mailbox: the IMAP host (default: the provider's)")
    sub.add_argument("--imap-port", type=int, default=DEFAULT_PORT)
    sub.add_argument("--imap-user", help="a new mailbox: the IMAP user (default: the address)")
    sub.add_argument("--purpose", help="a new mailbox: what it is for (up to 500 characters)")
    sub.add_argument("--wg", action="append", help="a new mailbox: release it to this workgroup ID (repeatable)")
    sub = tree.command(
        group,
        "delete",
        delete,
        "delete a mailbox (sessions can no longer read it)",
        writes=True,
        example="agent-platform mailbox delete --id <mailbox_id>",
        words="postfach löschen entfernen delete remove mailbox",
    )
    sub.add_argument("--id", required=True)
    _register_writing(tree, group)


def _register_writing(tree: Tree, group: Any) -> None:
    """The commands of the writing mail operations (ADR-904 stage S2a)."""
    sub = tree.command(
        group,
        "write",
        write,
        "how sessions may write with a mailbox: business or personal, and a confirmation per sent mail (optional)",
        writes=True,
        example="agent-platform mailbox write --id <mailbox_id> --confirm",
        words="postfach schreiben senden geschäftlich persönlich bestätigen mailbox send business personal confirm",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--business", action="store_true", help="every task of a released workgroup may write with it")
    sub.add_argument("--confirm", action="store_true", help="every mail.send waits for your confirmation")
    tree.command(
        group,
        "confirmations",
        confirmations,
        "the mails sessions want to send that wait for your confirmation, with recipients, subject and body",
        example="agent-platform mailbox confirmations",
        words="postfach bestätigungen offene mails senden mailbox confirmations pending sends",
        then="agent-platform mailbox confirm --operation <operation_id>",
    )
    sub = tree.command(
        group,
        "confirm",
        confirm,
        "send a held mail (or --deny: do not send it)",
        writes=True,
        example="agent-platform mailbox confirm --operation <operation_id>",
        words="postfach mail senden bestätigen ablehnen mailbox confirm send deny",
    )
    sub.add_argument("--operation", required=True, help="the mail.send operation of mailbox confirmations")
    sub.add_argument("--deny", action="store_true", help="decline the mail: it is not sent")


def _smtp_arguments(sub: Any) -> None:
    """The SMTP options of mailbox add (ADR-904 stage S2a)."""
    sub.add_argument("--smtp-host", help="the SMTP server of mail.send (implicit TLS, the IMAP user and password)")
    sub.add_argument("--smtp-port", type=int, help=f"default {DEFAULT_SMTP_PORT} with --smtp-host")
    sub.add_argument("--smtp-saves-sent", action="store_true", help="the SMTP server keeps a copy of sent mail itself")


def _smtp_change_arguments(sub: Any) -> None:
    """The SMTP options of mailbox change (ADR-904 stage S2a)."""
    sub.add_argument("--smtp-host", help="the SMTP server of mail.send (implicit TLS, the IMAP user and password)")
    sub.add_argument("--smtp-port", type=int)
    sub.add_argument(
        "--smtp-saves-sent",
        choices=("yes", "no"),
        help="yes: the SMTP server keeps a copy of sent mail itself; no: mail.send stores it",
    )
    sub.add_argument("--no-smtp", action="store_true", help="remove the SMTP server (the mailbox sends nothing)")
