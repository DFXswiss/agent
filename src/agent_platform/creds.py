"""Credential records and the device flows around them (06-web.md sections 8.1 and 8.2, 03-api.md sections 4.8 and
4.10; twins of `web/src/core/credentials/records.ts`, `credentials/login.ts` and `github/connection.ts`).

- `credentials list`: `GET /v1/me/credentials`, every record opened and checked like the web (owner the user, kind
  as listed, author the user, the actor or a device the verified logs entitle to the user's `CK`, signature, `CK` of
  the record's epoch, body exactly as `contracts/credentials/<kind>.json` allows); only the non-secret summary is
  printed, never a token, key or password. A record that fails is `unverifiable` with its code; one an agent of the
  user wrote last that its successor replaced (`author_not_writer`, `resign.Resigner.hint`) names as `next` the
  rotation of `CK`, which re-signs it (ADR-082 sections 9.5 and 9.14).
- `credentials set-mailbox`: the mailbox of the login automation; the password comes from stdin; the name, purpose
  and release of the stored primary mailbox stay (ADR-099).
- `credentials set-dfx-debug`: the debug sign-in of the DFX API (ADR-110): the signature from stdin (never on the
  command line), `--address`, `--api-url`, `--release <wg>` (repeatable; without it the stored release stays).
  `credentials release-dfx-debug --wg <wg>... | --none` changes only the release; it does the job of `mailbox release`
  for the one `dfx_debug` record of the user, which has no `--id` and no hub release mirror (ADR-110 section 2). The
  list shows the API URL and the released workgroups, never the address or the signature.
- `credentials release-github --wg <wg>... | --none` (KONZEPT E-72, ADR-636): the same job for the own GitHub
  connection (the primary `github` record, `use.wgs`): only in these workgroups do the agents of the user's tasks act
  with it. Both commands are `release_record` for their kind: the record is opened (also when the device that made a
  connection wrote it), changed and sealed again as the user, pinned to the version read; `github status` and the list
  show the released workgroups.
- `credentials set-cloudflare-pages`: the Cloudflare API token for Pages deployments (ADR-524): the token from stdin
  (never on the command line), `--account`, `--project <name>` and `--release <wg>` (both repeatable; without them
  the stored list and release stay). The list shows the projects and the released workgroups, never the token or the
  account.
- `credentials set-kas`, `show-kas`, `reveal-kas`, `move-kas`, `delete-kas`: the organization's KAS login
  (`agent_platform.orgkas`, ADR-418 as amended on 2026-12-23); on a hub with `org_kas` or `org_subscriptions` off
  `set-kas` stores the user's own record as before (`set_kas`).
- `credentials delete --kind`: `DELETE /v1/me/credentials/{kind}` (`404` counts as done).
- `credentials check --kind`: the device request `credential.check` (API key, the subscription of either program) or
  `mailbox.check`. The second program's subscription goes to a device of `PROGRAM_PARALLEL` only, whose runner knows
  the kind (without one `no_device` with `device_outdated`), and only on a hub with `multi_agent` on, as its login.
- `github status|connect|disconnect`: the GitHub connection (the `github` record, written by the device that made the
  connection): its login, scopes, source (`device_flow` or `token`; records without it came from the device flow),
  creation time and whether the token is one the platform minted (`revocable`: made by a device flow), never
  the token. `connect` sends `github.connect` and opens the verification page in the user's browser with the user
  code; `connect --token -` (ADR-065) reads an existing token (a GitHub CLI login, `gh auth token`, or a personal
  access token) from stdin (never from the command line), trims it like the web's field and sends it only inside the
  request sealed with HPKE to the device, which checks it at GitHub and stores it (`done` with login, scopes and
  source, or a failure such as `token_refused`, `scope_missing`, `sso_required`). `disconnect` deletes the record; a
  revocable token is revoked at GitHub by the devices, any other stays valid there (`revoke_at` names the page).
- `github connect --from-gh` (KOR-65, rule E-29): the same as `--token -` with the token of this computer's GitHub CLI
  login (`gh auth token --hostname github.com`, `AGENT_PLATFORM_GH` names another `gh`); it reaches every repository
  the account can reach. No login is `github_login_missing`. `github connect --app oauth_app|github_app` asks for that
  device flow (default: the device's preferred one, the OAuth App when set up).
- GitHub identities (ADR-078, `agent_platform.identities`): `connect --identity` reconnects into that own record,
  `--signing-key` asks the device for an own signing key (`signing` in the answer), `--org` connects a company account
  of an organization the user is an admin of: the request goes to a device of that organization and names it in
  plaintext as well; the device's final answer carries the credential body, which the tool seals for the
  organization's devices and stores (`identities.store_company`; with `--identity` into that company record), then
  prints only `{status, identity_id, owner, org_id, version, login, source, signing?}`. Only the operator's account
  (`source` `operator`) is stored this way: a person's token - also the GitHub CLI login of `--from-gh --org` or a
  token of `--token - --org` - is no company account (ADR-681) and is refused (`github_app_refused`, `token_company`)
  without storing anything; a device refuses such a request for an organization that is not the operator's before
  any call to GitHub (`flow_unavailable`, reported as the same refusal). A continued company flow (`--request`) needs
  `--org` (and `--identity`) again; the body is never printed.
- `github connect --org --app-id --private-key [--client-id] [--installation ...] [--identity]` (ADR-681): a GitHub App
  of a GitHub organization as the company account, read from GitHub with the App's JWT and stored by this tool without
  a device (`agent_platform.githubapp`); `--private-key`, `--client-id` and `--installation` only go with `--app-id`.
- `--release-wg <wg>` (ADR-636) stores the own connection released to that workgroup as well (`release_wg`): the
  waiting card's next step names it, so a held operation goes on with the new connection.
- `claude login` and `program login` log the owner's primary record of the first and of the second agent program in;
  every other subscription of either program, and every option, is `subscriptions add | login`
  (`agent_platform.subscriptions`), whose `login --request` also follows the two.
- `claude login`: the relay of the web (`claude.login {mode}`): the device answers the authorization link (opened in the
  user's browser), the code the user receives goes back as a follow-up request (stdin), the device stores the
  subscription record itself, with the name, note, use and mailbox the record holds. The device is one that runs the
  login with the options (the purpose `subscription_parallel`; `devicereq.serving_device`) and keeps those fields
  (`devicereq.OWN_WORDS`; an older runner drops them, `device_outdated`): a device whose login program is missing is
  never chosen, and without another one the answer is `no_device` with `login_cli_missing`. `--mode automatic` signs in
  through the record's own mailbox, else the user's, with `--email` or that mailbox's address, and a check for humans
  waits for a person.
- `program login [--org <org>]`: the second agent program's subscription login (`program.login {kind:
  "openai_subscription"}`, the owner decision of 2026-12-14), to a device that runs it with the options (the purpose
  `program_parallel`, as the web chooses it; without one `no_device`, with the reasons of `claude login`): the
  device answers the address (opened in the user's browser) and, where the program shows one, the code to confirm there,
  and stores the `openai_subscription` record under `CK` itself; nothing goes back from the tool. A device without the
  options would store the login without the record's mailbox. `--mode automatic` signs in with `--email` or the
  mailbox's address. With `--org` (an admin of it, ADR-1882 as amended on 2026-12-21) the organization's subscription: a
  central executor that reads the organization's credential key (KONZEPT E-95) stores it under that key. Only on a hub
  with `multi_agent` on (`features.multi_agent` of `GET /v1/config`), else `hub_refused` with `multi_agent_off` before
  anything is sent.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any, cast

from agent_platform import githubapp, identities, orgkas, refusals, signinpage
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.credentials import (
    CHOOSE_USE,
    KINDS,
    MAX_RELEASES,
    PRINTABLE_RE,
    SOURCES,
    author_key,
    is_email,
    put_record,
    revocable,
    serves_own,
    valid_body,
    valid_cloudflare_pages,
    valid_dfx_debug,
    valid_kas,
    valid_mailbox,
)
from agent_platform.devicereq import (
    GITHUB_OAUTH_APP,
    GITHUB_SIGN_IN,
    LOGIN_KINDS,
    OWN_WORDS,
    PROGRAM_LOGIN,
    PROGRAM_PARALLEL,
    REQUEST,
    SUBSCRIPTION_PARALLEL,
    choose_device,
    finish,
    org_serving_device,
    resume,
    serving_device,
    submit,
    wait,
)
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.resign import Resigner
from agent_platform.subaddresses import OwnAddresses
from agent_platform.subscriptions import readable
from agent_runner.crypto.credential import open_credential, verify_credential
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS

CHECK_KINDS = ("anthropic_api_key", *(entry.kind for entry in SUBSCRIPTIONS), "mailbox")
GITHUB_SETTINGS_URL = "https://github.com/settings/applications"
DEFAULT_WAIT_S = 60
GH_HOST = "github.com"
GH_TIMEOUT_S = 30


PASTED_TOKEN = "pasted_token"
"""The `origin` of a login whose record does not say where it comes from: its owner pasted the token (as the web's
`LoginOrigin`)."""


def subscription_summary(addresses: OwnAddresses, header: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """What `credentials list` and `status` show of an opened subscription of any registered kind: the address of its
    account (`OwnAddresses.shown`), where its login comes from (`PASTED_TOKEN` for a token that does not say it, null
    for a login without one that does not) and the expiry of its token, null without one."""
    pasted = PASTED_TOKEN if "token" in body and "relogin" not in body else None
    named = addresses.shown(header, body)
    return {**named, "origin": body.get("kind", pasted), "expires_at": body.get("expires_at")}


def summary(kind: str, body: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911 - one return per kind
    """What of a checked body may be shown: never a token, key or password. A subscription's is
    `subscription_summary`."""
    if kind == "github":
        return {
            "login": body["login"],
            "scopes": body["scopes"],
            "source": body.get("source", SOURCES[0]),
            "created_at": body["created_at"],
            # minted by a device flow (the GitHub App's `ghu_` or the OAuth App's `gho_`, KOR-65): revoked on disconnect
            "revocable": revocable(body),
            # the workgroups whose task sessions may act with it (ADR-636)
            "wgs": list(body.get("use", {"wgs": []})["wgs"]),
        }
    if kind == "mailbox":
        return {"email": body["email"], "host": body["imap_host"]}
    if kind == "dfx_debug":
        return {"api_url": body["api_url"], "wgs": list(body.get("use", {"wgs": []})["wgs"])}
    if kind in ("orchestrator_repositories", "orchestrator_instructions"):
        # the entries themselves: `agent-platform mission show`
        return {"entries": len(body[kind.removeprefix("orchestrator_")])}
    if kind in ("personal_rules", "orchestrator_mission", "orchestrator_state"):
        # the text itself: `agent-platform rules show` (ADR-344) and `agent-platform mission show`
        return {"characters": len(body["text"])}
    if kind == "kas":
        return {"login": body["login"]}
    if kind == "cloudflare_pages":
        # never the token, and not the account either (ADR-524 section 2)
        return {"projects": list(body["projects"]), "wgs": list(body.get("use", {"wgs": []})["wgs"])}
    return {}


class Unverifiable(Exception):
    """A record that does not open, with its code (a crypto code or `params_invalid`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _author_key(account: Account, author: object) -> bytes:
    """The reader's rule of ADR-082 section 9.5, as the web client's `authorKey`: the user, the actor, any other active
    agent of the user that no verified log revokes (ADR-432) or an entitled device; a record of a replaced agent is
    re-signed by the rotation of `CK` (`credkey`). The rule is `credentials.author_key`."""
    found = author_key(account, author)
    if found is None:
        raise Unverifiable("author_not_writer")
    return found


def open_record(account: Account, kind: str, record: object, addresses: OwnAddresses | None = None) -> dict[str, Any]:
    """The summary of a record (module docstring); `Unverifiable` with the code when it does not open. A command that
    opens several passes its one `addresses`."""
    version, header, body = opened_body(account, kind, record)
    if kind in BY_KIND:
        shown = subscription_summary(addresses or OwnAddresses(account), header, body)
    else:
        shown = summary(kind, body)
    return {"version": version, "author": header["author"], **shown}


def opened_body(account: Account, kind: str, record: object) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """`(version, header, body)` of a record of the user, written by the user, the actor or an entitled device
    (`_author_key`); `Unverifiable` with the code when it does not open. A subscription's body is checked against the
    contract of its signed kind (`subscriptions.readable`): a device's login as well as a pasted token."""
    header = record.get("header") if isinstance(record, dict) else None
    if not isinstance(header, dict) or header.get("owner") != account.user_id or header.get("kind") != kind:
        raise Unverifiable("header_invalid")
    key = _author_key(account, header.get("author"))
    try:
        checked = verify_credential(record, key)
        ck = account.cred_keys().get(int(str(checked["epoch"])))
        if ck is None:
            raise Unverifiable("epoch_stale")
        body = parse_json(open_credential(ck, record, key))
    except CryptoError as error:
        raise Unverifiable(error.code) from None
    if not isinstance(body, dict) or not (readable(kind, body) if kind in BY_KIND else valid_body(kind, body)):
        raise Unverifiable("params_invalid")
    return int(str(checked["version"])), header, body


def fetch_record(account: Account, kind: str) -> object:
    try:
        answer = account.call("GET", f"/v1/me/credentials/{kind}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise
    return answer.get("record")


def credentials_list(account: Account) -> dict[str, Any]:
    entries = []
    resigner = Resigner(account)  # reads the logs only for a record a former author wrote
    addresses = OwnAddresses(account)  # reads the list only for a subscription that names no address
    for item in rows_of(account.call("GET", "/v1/me/credentials"), "credentials"):
        kind = item.get("kind")
        if kind not in KINDS:
            continue
        record = fetch_record(account, str(kind))
        if record is None:
            continue
        listed = {key: item.get(key) for key in ("kind", "version", "epoch", "updated_at")}
        try:
            entries.append({**listed, "status": "verified", **open_record(account, str(kind), record, addresses)})
        except Unverifiable as error:
            # the rotation of `CK` as `next` only when a replaced agent of the user wrote it (ADR-082 section 9.14)
            hint = resigner.hint(record) if error.code == "author_not_writer" else {}
            entries.append({**listed, "status": "unverifiable", "code": error.code, **hint})
    entries.sort(key=lambda entry: KINDS.index(entry["kind"]))
    # an own KAS login from before is moved to the organization (ADR-418 as amended on 2026-12-23, `orgkas`)
    orgkas.mark_own(account, entries)
    return {"credentials": entries}


def credentials_delete(account: Account, kind: str) -> dict[str, Any]:
    """`credentials delete`; nothing was deleted when the hub holds no such record (`not_found`)."""
    try:
        account.call("DELETE", f"/v1/me/credentials/{kind}")
    except PlatformError as error:
        if error.fields.get("hub_error") != "not_found":
            raise
        raise PlatformError("not_found", reason="credential", kind=kind) from None
    return {"kind": kind, "deleted": True}


KEPT_MAILBOX_FIELDS = ("name", "purpose", "use")


def keep_release(body: Mapping[str, Any], _record: object, current: Mapping[str, Any] | None) -> None:
    """Keep the name, purpose and release of the stored primary mailbox (ADR-099 section 2) in a new version; a stored
    mailbox with the provider's own sign-in (ADR-904 stage S2c, never primary by the hub's rule) is never replaced by a
    password (`invalid_argument` `provider_sign_in`)."""
    if current is not None and "oauth" in current:
        raise PlatformError("invalid_argument", reason="provider_sign_in")
    for key in KEPT_MAILBOX_FIELDS:
        if current is not None and key in current:
            cast(dict[str, Any], body).setdefault(key, current[key])


def set_mailbox(account: Account, args: Any, password: str) -> dict[str, Any]:
    body = {
        "imap_host": args.imap_host.strip(),
        "imap_port": args.imap_port,
        "imap_user": args.imap_user.strip(),
        "imap_password": password.removesuffix("\n"),
        "email": args.email.strip(),
    }
    if not valid_mailbox(body):
        raise PlatformError("invalid_argument")
    return {**put_record(account, "mailbox", body, keep_release), "kind": "mailbox"}


def set_kas(account: Account, args: Any, password: str) -> dict[str, Any]:
    """`credentials set-kas` on a hub with `org_kas` or `org_subscriptions` off: the user's own login of the KAS
    account at the mail provider that holds the subscriptions' mailboxes (`subscriptions mailbox --from-kas`). The
    password comes from standard input only, like the password of `set-mailbox`; it is never printed. With both
    switches on the login is the organization's (`orgkas.store`)."""
    body = {"login": args.login.strip(), "password": password.removesuffix("\n")}
    if not valid_kas(body):
        body.clear()
        raise PlatformError("invalid_argument", reason="kas")
    result = put_record(account, "kas", body)
    login = body["login"]
    body.clear()
    return {**result, "kind": "kas", "login": login}


DFX_DEBUG = "dfx_debug"


def _releases(values: list[str] | None) -> list[str]:
    wgs = sorted({uuid_argument(wg) for wg in values or []})
    if len(wgs) > MAX_RELEASES:
        raise PlatformError("invalid_argument", reason="wg")
    return wgs


def keep_dfx_release(body: Mapping[str, Any], _record: object, current: Mapping[str, Any] | None) -> None:
    """Keep the release of the stored debug sign-in in a new version written without `--release` (ADR-110 section 3)."""
    if current is not None and "use" in current:
        cast(dict[str, Any], body).setdefault("use", current["use"])


def set_dfx_debug(account: Account, args: Any, text: str) -> dict[str, Any]:
    """`credentials set-dfx-debug`: the debug sign-in of the DFX API (ADR-110 section 2). The signature (the secret)
    comes from standard input only, never from the command line, like the password of `set-mailbox`; the wallet
    address and the API URL are options. `--release` replaces the release, without it the stored release stays."""
    wgs = _releases(args.release)
    body: dict[str, Any] = {
        "address": args.address.strip(),
        "signature": text.strip(),
        "api_url": args.api_url.strip().rstrip("/"),
    }
    if wgs:
        body["use"] = {"wgs": wgs}
    if not valid_dfx_debug(body):
        raise PlatformError("invalid_argument", reason="dfx_debug")
    result = put_record(account, DFX_DEBUG, body, None if wgs else keep_dfx_release)
    released = list(body.get("use", {"wgs": []})["wgs"])
    body.clear()
    return {**result, "kind": DFX_DEBUG, "api_url": args.api_url.strip().rstrip("/"), "wgs": released}


GITHUB = "github"


def _not_releasable(kind: str, code: str) -> PlatformError:
    """The refusal of a release whose record is missing (`missing`) or does not open (its code), as each command
    answered before it shared `release_record`: the debug sign-in `invalid_argument` `dfx_debug_missing`, the GitHub
    connection `not_found` `github_missing` (the next step connects it) or `github_<its code>`."""
    if kind == DFX_DEBUG:
        return PlatformError("invalid_argument", reason="dfx_debug_missing")
    return PlatformError("not_found", reason="github_missing" if code == "missing" else f"github_{code}")


def release_record(account: Account, kind: str, args: Any) -> dict[str, Any]:
    """The one job of `credentials release-dfx-debug` and `credentials release-github`: release the user's record of
    `kind` - the debug sign-in (ADR-110 section 2) or the own GitHub connection, its primary record (KONZEPT E-72,
    ADR-636) - to exactly these workgroups (`--none`: to none), so the agents of the user's tasks there may use it.
    The record - also one the device that made a GitHub connection wrote - is opened, its release (`use.wgs`) changed
    and sealed again as the user; the secret is not asked for again. A missing record or one that does not open is
    refused (`_not_releasable`); a version written meanwhile (by a device or another tool) is never overwritten with
    the older body (`hub_refused`, `<kind>_changed`: run the command again)."""
    wgs = _releases(args.wg)
    if args.none == bool(wgs):
        raise PlatformError("invalid_argument", reason="wg")
    record = fetch_record(account, kind)
    try:
        if record is None:
            raise Unverifiable("missing")
        version, _header, body = opened_body(account, kind, record)
    except Unverifiable as error:
        raise _not_releasable(kind, error.code) from None

    def unchanged(_body: Mapping[str, Any], stored: object, _current: Mapping[str, Any] | None) -> None:
        header = stored.get("header") if isinstance(stored, dict) else None
        if not isinstance(header, dict) or header.get("version") != version:
            raise PlatformError("hub_refused", reason=f"{kind}_changed")

    body.pop("use", None)
    if wgs:
        body["use"] = {"wgs": wgs}
    try:
        result = put_record(account, kind, body, unchanged)
    finally:
        body.clear()
    return {**result, "kind": kind, "wgs": wgs}


def release_dfx_debug(account: Account, args: Any) -> dict[str, Any]:
    """`credentials release-dfx-debug` (`release_record` for the debug sign-in)."""
    return release_record(account, DFX_DEBUG, args)


def release_github(account: Account, args: Any) -> dict[str, Any]:
    """`credentials release-github` (`release_record` for the own GitHub connection)."""
    return release_record(account, GITHUB, args)


def github_release(account: Account) -> tuple[str | None, list[str]]:
    """The record ID of the user's primary `github` record and the workgroups it is released to (`use.wgs`); no ID and
    no release when there is none or it does not open (nothing of it can be read, carried or taken off)."""
    record = fetch_record(account, GITHUB)
    if record is None:
        return None, []
    try:
        _version, header, body = opened_body(account, GITHUB, record)
    except Unverifiable:
        return None, []
    try:
        use = body.get("use")
        wgs = use.get("wgs") if isinstance(use, dict) else None
        return str(header.get("id")), [str(wg) for wg in wgs] if isinstance(wgs, list) else []
    finally:
        body.clear()


def move_github_release(account: Account, identity: str, promote: Callable[[], object]) -> None:
    """`promote` makes the own record `identity` the primary one, and the release of the own connection follows the
    mark (KONZEPT E-72 point 1B, ADR-636): it is taken off the record that stops being primary first and given to the
    new primary record afterwards, so a demoted record never keeps a release it no longer shows - made primary again,
    it would release every own account once more without a new release. A refused `promote` gives the release back
    to the record that stays primary; a failure after it leaves less released, never more. A primary record this tool
    cannot open has no release to move and keeps its `use` (the limit ADR-636 states under Rollout)."""
    current, wgs = github_release(account)
    if not wgs or current == identity:
        promote()
        return
    release_record(account, GITHUB, SimpleNamespace(wg=[], none=True))
    try:
        promote()
    except BaseException:
        try:
            release_record(account, GITHUB, SimpleNamespace(wg=wgs, none=False))
        except PlatformError as error:
            # the mark did not move and the release could not be given back: the answer names it, as below
            raise PlatformError("hub_refused", reason="github_release_not_given_back", wgs=wgs) from error
        raise
    try:
        release_record(account, GITHUB, SimpleNamespace(wg=wgs, none=False))
    except PlatformError as error:
        # the mark moved and the release did not: running `github primary` again would only promote, so the
        # answer names the release to give again (`errors`, `github_release_not_moved`)
        raise PlatformError("hub_refused", reason="github_release_not_moved", wgs=wgs) from error


CLOUDFLARE_PAGES = "cloudflare_pages"


def _keep_pages(wgs: list[str]) -> Any:
    """The guard of `set_cloudflare_pages`: a new version keeps the stored project list when no `--project` names one
    and the stored release when no `--release` does; without any list it is refused before anything is written."""

    def keep(body: Mapping[str, Any], _record: object, current: Mapping[str, Any] | None) -> None:
        new = cast(dict[str, Any], body)
        if current is not None:
            if "projects" in current:
                new.setdefault("projects", current["projects"])
            if not wgs and "use" in current:
                new.setdefault("use", current["use"])
        if "projects" not in new:
            raise PlatformError("invalid_argument", reason="cloudflare_pages_projects")
        if not valid_cloudflare_pages(new):
            raise PlatformError("invalid_argument", reason="cloudflare_pages")

    return keep


def set_cloudflare_pages(account: Account, args: Any, text: str) -> dict[str, Any]:
    """`credentials set-cloudflare-pages` (ADR-524 section 2): the API token of a Cloudflare account for Pages
    deployments. The token comes from standard input only, never from the command line; `--account` is the account ID,
    `--project` (repeatable) the list of projects the platform may deploy to, `--release` (repeatable) the workgroups.
    Without `--project` the stored list stays, without `--release` the stored release. The answer names the projects
    and workgroups, never the token or the account."""
    wgs = _releases(args.release)
    projects = sorted(set(args.project or []))
    body: dict[str, Any] = {"api_token": text.strip(), "account_id": args.account.strip()}
    if projects:
        body["projects"] = projects
    if wgs:
        body["use"] = {"wgs": wgs}
    try:
        if not valid_cloudflare_pages({**body, "projects": projects or ["x"]}):
            raise PlatformError("invalid_argument", reason="cloudflare_pages")
        result = put_record(account, CLOUDFLARE_PAGES, body, _keep_pages(wgs))
        shown = {"projects": list(body["projects"]), "wgs": list(body.get("use", {"wgs": []})["wgs"])}
    finally:
        body.clear()
    return {**result, "kind": CLOUDFLARE_PAGES, **shown}


# --- device flows ---


def credentials_check(account: Account, args: Any, environ: Any) -> dict[str, Any]:
    from agent_platform import subscriptions  # noqa: PLC0415 - it builds on modules that import this one

    if args.request is not None:
        prepared = resume(account, args.request, ("credential.check", "mailbox.check"))
    elif args.kind is None:
        raise PlatformError("invalid_argument")
    elif args.kind in BY_KIND and subscriptions.login_form(args.kind).switched:
        if not multi_agent_on(account):
            raise PlatformError("hub_refused", reason="multi_agent_off")
        chosen, keys, _can = serving_device(
            account, args.device, subscriptions.login_form(args.kind).purposes[1], assign=True
        )
        prepared = submit(account, (chosen, keys), "credential.check", {"kind": args.kind})
    else:
        device = choose_device(account, args.device)
        if args.kind == "mailbox":
            prepared = submit(account, device, "mailbox.check", {})
        else:
            prepared = submit(account, device, "credential.check", {"kind": args.kind})
    return finish(prepared, wait(account, prepared, args.wait, frozenset({"done", "failed"})))


def github_status(account: Account) -> dict[str, Any]:
    listed = rows_of(account.call("GET", "/v1/me/credentials"), "credentials")
    record = fetch_record(account, "github") if any(item.get("kind") == "github" for item in listed) else None
    if record is None:
        return {"status": "disconnected"}
    try:
        return {"status": "connected", **open_record(account, "github", record)}
    except Unverifiable as error:
        # the rotation of `CK` as `next` only when a replaced agent of the user wrote it (ADR-082 section 9.14)
        hint = Resigner(account).hint(record) if error.code == "author_not_writer" else {}
        return {"status": "unverifiable", "code": error.code, **hint}


def token_input(text: str) -> str:
    """The token without surrounding white space (a copied line ends in a newline), as the web's `tokenInput`."""
    token = text.strip()
    if not PRINTABLE_RE.fullmatch(token):
        raise PlatformError("invalid_argument", reason="token_missing")
    return token


def gh_token(environ: Mapping[str, str]) -> str:
    """The token of this computer's GitHub CLI login (`gh auth token`), never printed or logged."""
    program = environ.get("AGENT_PLATFORM_GH", "") or shutil.which("gh", path=environ.get("PATH"))
    if not program or not os.access(program, os.X_OK):
        raise PlatformError("github_login_missing", reason="gh_missing")
    try:
        done = subprocess.run(
            [program, "auth", "token", "--hostname", GH_HOST],
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_S,
            env=dict(environ),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise PlatformError("github_login_missing", reason="gh_failed") from None
    token = done.stdout.strip()
    if done.returncode != 0 or not PRINTABLE_RE.fullmatch(token):
        raise PlatformError("github_login_missing", reason="gh_not_logged_in")
    return token


def _connected(account: Account, args: Any, prepared: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """The result of a step; a company account's final answer is stored (never printed), any other `body` refused."""
    if args.org is not None:
        identities.company_failure(found)
    result = finish(prepared, found)
    if found["step"] != "done":
        return result
    if args.org is not None:
        return {
            "request_id": prepared["id"],
            "device_id": prepared["device"],
            **identities.connected_company(account, args, found),
        }
    if "body" in found:
        raise PlatformError("invalid_argument", reason="org_missing", request_id=prepared["id"])
    return result


def github_connect(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.app_id is not None:  # a GitHub App as company account (ADR-681), no device flow
        return githubapp.connect_app(account, args, context.environ)
    if args.private_key is not None or args.client_id is not None or args.installation:
        raise PlatformError("invalid_argument", reason="app_options")
    ways = [args.token is not None, args.from_gh, args.app is not None]
    if (args.token is not None and args.token != "-") or sum(ways) > 1 or (any(ways) and args.request is not None):
        raise PlatformError("invalid_argument")
    asked = signinpage.ask(args)
    options = identities.connect_body(args)
    if args.request is not None:
        prepared = resume(account, args.request, ("github.connect",))
        found = wait(account, prepared, args.wait, frozenset({"done", "failed"}))
        return _github_page(asked, context, prepared, _connected(account, args, prepared, found), opens=False)
    # the hub prefers a device that runs the way asked for (`can`), as the web's choice does (KOR-65)
    purpose = REQUEST if args.token is not None or args.from_gh else GITHUB_SIGN_IN
    if args.app == "oauth_app":
        purpose = GITHUB_OAUTH_APP
    if args.org is not None:
        target = identities.org_device(account, args.org, args.device, purpose)
    else:
        target = choose_device(account, args.device, purpose)
    if args.token is not None or args.from_gh:
        token = gh_token(context.environ) if args.from_gh else token_input(context.read_stdin())
        prepared = submit(account, target, "github.connect", {"token": token, **options}, org=args.org)
        return _connected(account, args, prepared, wait(account, prepared, args.wait, frozenset({"done", "failed"})))
    body = options if args.app is None else {"app": args.app, **options}
    prepared = submit(account, target, "github.connect", body, org=args.org)
    found = wait(account, prepared, args.wait, frozenset({"device_code", "done", "failed"}))
    return _github_page(asked, context, prepared, _connected(account, args, prepared, found), opens=True)


def _github_page(
    asked: signinpage.Ask, context: Context, prepared: dict[str, Any], result: dict[str, Any], *, opens: bool
) -> dict[str, Any]:
    """The answer of a step of GitHub's device page in the caller's form (`agent_platform.signinpage`)."""
    command = f"agent-platform github connect --request {prepared['id']}"
    return signinpage.shown(
        asked,
        context.environ,
        result,
        what=lambda code: f"enter the code {code} at",
        then=f"then `{command} --wait 120` answers how the connection ended",
        again=f"{command} --wait 0",
        opens=opens,
    )


def github_disconnect(account: Account) -> dict[str, Any]:
    """Like the web's section: whether the devices revoke the token at GitHub follows from the connection as it was
    read before; a token the platform did not mint stays valid at GitHub (`revoke_at`)."""
    revocable = github_status(account).get("revocable") is True
    credentials_delete(account, "github")
    if revocable:
        return {"status": "disconnected", "revoked_at_github": True}
    return {"status": "disconnected", "revoked_at_github": False, "revoke_at": GITHUB_SETTINGS_URL}


def _login_page(
    asked: signinpage.Ask, context: Context, prepared: dict[str, Any], result: dict[str, Any], *, opens: bool
) -> dict[str, Any]:
    """The answer of a step of a login of either program in the caller's form (`agent_platform.signinpage`)."""
    second = prepared["kind"] == PROGRAM_LOGIN
    command = f"agent-platform {'program' if second else 'claude'} login --request {prepared['id']}"
    then = (
        f"then `{command} --wait 120` answers how the login ended"
        if second
        else f"then `{command} --code` with the code the page shows on stdin"
    )
    return signinpage.shown(
        asked,
        context.environ,
        result,
        what=lambda code: confirm_text({"user_code": code}) if second else "authorize the Claude login at",
        then=then,
        again=f"{command} --wait 0",
        opens=opens,
    )


def claude_login(account: Account, args: Any, context: Context) -> dict[str, Any]:
    asked = signinpage.ask(args)
    if args.request is not None:
        prepared = resume(account, args.request, ("claude.login",))
        org = prepared.get("org")
        if args.code:
            code = context.read_stdin().strip()
            if not 1 <= len(code) <= 512 or not all("!" <= char <= "~" for char in code):
                raise PlatformError("invalid_argument")
            # the code of an organization's login names the organization as its root did (ADR-1892, `resume`)
            answer = {"code": code} if org is None else {"code": code, "owner": org}
            target = (prepared["device"], prepared["keys"])
            prepared = submit(account, target, "claude.login", answer, prepared["id"], org=org)
        found = wait(account, prepared, args.wait, frozenset({"verify", "done", "failed"}))
        return _login_page(asked, context, prepared, _login_step(account, prepared, found, org), opens=False)
    if args.code:
        raise PlatformError("invalid_argument")
    body: dict[str, Any] = {"mode": args.mode}
    if args.mode == "automatic":
        # as `program login`: a check for humans waits for a person instead of ending the login
        body["extended"] = True
    if args.email is not None:
        if not is_email(args.email):
            raise PlatformError("invalid_argument", reason="email")
        body["email"] = args.email
    elif args.mode == "manual":
        # nothing names the account of the token this login makes, and none is stored without its address
        # (ADR-1892 section 6e); the automatic login signs in with an address it knows
        raise PlatformError("invalid_argument", reason="email_required")
    # only a device whose login program is there and whose runner keeps the stored record's name, note, use and mailbox:
    # an older one takes the options too (`SUBSCRIPTION_PARALLEL`), but stores the login without them
    device, keys, _can = serving_device(account, args.device, SUBSCRIPTION_PARALLEL, assign=True, feature=OWN_WORDS)
    prepared = submit(account, (device, keys), "claude.login", body)
    found = wait(account, prepared, args.wait, frozenset({"authorize", "verify", "done", "failed"}))
    return _login_page(asked, context, prepared, _login_step(account, prepared, found, None), opens=True)


PROGRAM_KIND = "openai_subscription"
MULTI_AGENT = "multi_agent"


def multi_agent_on(account: Account) -> bool:
    """Whether the hub has the feature `multi_agent` on: `features.multi_agent` of its signed `GET /v1/config` is
    true. Anything else is off; a failure of the request stays what it is (an unreachable hub is not a switched-off
    one)."""
    features = account.call("GET", "/v1/config").get("features")
    return isinstance(features, dict) and features.get(MULTI_AGENT) is True


def program_login(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`program login`: the second agent program's subscription login on a device (`program.login {kind:
    "openai_subscription"}`, the owner decision of 2026-12-14), like `claude login` but only to a device that runs
    it with the options (`PROGRAM_PARALLEL`, `run_program_login`): the device runs the program's device-code login
    and answers `authorize` with the address (opened in the user's browser) and, where the program
    shows one, the code to confirm there; it stores the owner's `openai_subscription` record under `CK` itself and
    answers `done`. No code goes back from here. Only on a hub with `multi_agent` on (else `hub_refused`
    `multi_agent_off`, nothing is sent).

    `--org <org>` (an admin of it; ADR-1882 as amended on 2026-12-21, ADR-1892): the organization's subscription of the
    second program - the request names the organization (`owner` in the sealed body, `org_id` in plaintext) and goes to
    a device that reads the organization's credential key (`org_serving_device`; the hub lists every such device, as
    for `claude login` of the organization, ADR-1882 amendment of 2026-12-23), which stores the login as the
    organization's `openai_subscription` record under that key. Every session of the organization pinned to the
    program's family then runs on it before its owner's own record; its renewal and the
    reading of its quota are the elected key holder's."""
    org = getattr(args, "org", None)
    org = None if org is None else uuid_argument(org)
    asked = signinpage.ask(args)
    if args.request is None:
        return run_program_login(
            account,
            context,
            device=args.device,
            seconds=args.wait,
            org=org,
            mode=args.mode,
            email=args.email,
            asked=asked,
        )
    if not multi_agent_on(account):
        raise PlatformError("hub_refused", reason="multi_agent_off")
    prepared = resume(account, args.request, (PROGRAM_LOGIN,), org=org)
    found = wait(account, prepared, args.wait, frozenset({"verify", "done", "failed"}))
    step = _login_step(account, prepared, found, prepared["org"])
    return _login_page(asked, context, prepared, step, opens=False)


def _login_step(account: Account, prepared: dict[str, Any], found: dict[str, Any], org: str | None) -> dict[str, Any]:
    """`ended`; a check for humans is shown by the number of its picture and with the command that answers it, as
    `subscriptions login` shows it."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it builds on modules that import this one

    result = ended(account, prepared, subscriptions.step_shown(found), org)
    if found["step"] == "verify":
        result["next"] = subscriptions.next_step(prepared, found)
    if found["step"] == "done" and org is None:
        result.update(left_out(account, subscriptions.REQUESTED_KINDS[prepared["kind"]]))
    return result


def left_out(account: Account, kind: str) -> dict[str, Any]:
    """What the answer to a login a device stored without an ID adds, of either program: nothing, or that the use kept
    in the user's primary record of `kind` leaves the own sessions out (`_use_leaves_own`) and what the user does then.
    A token this tool stores is judged by the body it sealed instead (`credentials.Told`)."""
    return {"own_sessions": False, "next": CHOOSE_USE} if _use_leaves_own(account, kind) else {}


def _use_leaves_own(account: Account, kind: str) -> bool:
    """The user's primary record of `kind` does not serve the own sessions (`credentials.serves_own`). A device keeps
    the use at a login, and every runner gives the own sessions no login that leaves them out, so a login would look
    right and serve nobody. False as well when the record is gone or does not open here: the login is stored whatever
    this read says, and the answer names the read that failed (`not_read`)."""
    try:
        record = fetch_record(account, kind)
        body = {} if record is None else opened_body(account, kind, record)[2]
    except (PlatformError, Unverifiable) as error:
        failed = error if isinstance(error, PlatformError) else unverified(error.code)
        refusals.not_read("own_sessions", failed, kind=kind)
        return False
    left = not serves_own(kind, account.user_id, body)
    body.clear()
    return left


def ended(account: Account, prepared: dict[str, Any], found: dict[str, Any], org: str | None) -> dict[str, Any]:
    """The result of a step of a login of either program (`finish`). Once a login of an organization is `done`, the
    admin's client compares its account with those of the organization's other subscriptions of the program and refuses
    a second login of one account (ADR-1882 point 8, `orgsubs.refuse_same_account`); the hub names the record the login
    wrote (`subscription_id` of the request; an older hub names none, for the first program none at all, and the list
    alone marks such a record). The ones it could not compare are named in the result (`not_compared`), and so is why a
    stored address decided that the login stays (`address_fallback`)."""
    from agent_platform import orgsubs, subscriptions  # noqa: PLC0415 - they build on modules that import this one

    result = finish(prepared, found)
    if prepared["kind"] in LOGIN_KINDS and org is not None and found["step"] == "done":
        written = account.call("GET", f"/v1/device-requests/{segment(prepared['id'])}").get("subscription_id")
        if isinstance(written, str):
            kind = subscriptions.REQUESTED_KINDS[prepared["kind"]]
            result.update(orgsubs.refuse_same_account(account, org, written, kind))
    return result


def confirm_text(found: dict[str, Any]) -> str:
    """What the user does at the address of the second program's login."""
    code = found.get("user_code")
    return "sign in" if code is None else f"enter the code {code} at"


def run_program_login(
    account: Account,
    context: Context,
    *,
    device: str | None,
    seconds: int,
    org: str | None = None,
    mode: str = "manual",
    email: str | None = None,
    asked: signinpage.Ask = signinpage.Ask(),  # noqa: B008 - a frozen value
) -> dict[str, Any]:
    """Send the login of the owner's primary record of the second program and follow it for `seconds` (`program_login`);
    a login by the subscription's ID is `subscriptions login`. It goes only to a device that takes the options
    (`PROGRAM_PARALLEL`): the runner of another one stores the login without a mailbox the record holds, also one stored
    after anything this client could read. The manual one sends nothing but the kind and the owner; the automatic one
    names its `mode` and `extended`, so a check for humans waits for a person instead of ending it, and the address to
    sign in with (`email`, default: the mailbox's), as `claude login --mode automatic` does."""
    if email is not None and (mode != "automatic" or not is_email(email)):
        # the manual login names its account itself: an address would be ignored
        raise PlatformError("invalid_argument", reason="email")
    if not multi_agent_on(account):
        raise PlatformError("hub_refused", reason="multi_agent_off")
    body: dict[str, Any] = {"kind": PROGRAM_KIND}
    if mode == "automatic":
        body.update(mode=mode, extended=True)
        if email is not None:
            body["email"] = email
    if org is None:
        # as the web chooses it
        chosen, keys, _can = serving_device(account, device, PROGRAM_PARALLEL, assign=True)
    else:
        chosen, keys, _can = org_serving_device(account, org, device, PROGRAM_PARALLEL)
        body["owner"] = org
    prepared = submit(account, (chosen, keys), PROGRAM_LOGIN, body, org=org)
    found = wait(account, prepared, seconds, frozenset({"authorize", "verify", "done", "failed"}))
    return _login_page(asked, context, prepared, _login_step(account, prepared, found, org), opens=True)


# --- commands ---


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return credentials_list(account)


def _delete(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return credentials_delete(account, args.kind)


def _mailbox_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_mailbox(account, args, context.read_stdin())


def _kas_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return orgkas.store(account, args, context.read_stdin())


def _show_kas(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return orgkas.show(account, args)


def _reveal_kas(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return orgkas.reveal(account, args)


def _move_kas(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return orgkas.move(account, args)


def _delete_kas(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return orgkas.delete(account, args)


def _dfx_debug_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_dfx_debug(account, args, context.read_stdin())


def _dfx_release_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_dfx_debug(account, args)


def _github_release_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_github(account, args)


def _pages_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_cloudflare_pages(account, args, context.read_stdin())


def _check(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return credentials_check(account, args, context.environ)


def _github_status(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return github_status(account)


def _github_connect(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return github_connect(account, args, context)


def _github_disconnect(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return github_disconnect(account)


def _claude_login(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return claude_login(account, args, context)


def _program_login(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return program_login(account, args, context)


def _flow_options(sub: Any) -> None:
    sub.add_argument("--device", help="the execution device (default: an online one of the user)")
    sub.add_argument("--request", help="request_id of an earlier call: continue that flow")
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the device (0-600)")


def _sign_in_options(sub: Any) -> None:
    """The options of a flow that may answer the page of a sign-in (`agent_platform.signinpage`)."""
    _flow_options(sub)
    signinpage.options(sub)


def register(tree: Tree) -> None:
    group = tree.group("credentials", "credential records")
    tree.command(
        group,
        "list",
        _list,
        "the user's credentials (summaries only, never a secret)",
        example="agent-platform credentials list",
        words="zugangsdaten anmeldedaten gespeichert übersicht secrets stored logins",
        trim="first",
    )
    sub = tree.command(
        group,
        "set-mailbox",
        _mailbox_command,
        "store the login mailbox (password on stdin)",
        writes=True,
        example="printf '%s' \"$PASSWORD\" | agent-platform credentials set-mailbox --imap-host imap.example.com "
        "--imap-user me --email me@example.com",
        words="postfach email mail imap passwort hinterlegen mailbox password inbox",
    )
    sub.add_argument("--imap-host", required=True)
    sub.add_argument("--imap-port", type=int, default=993)
    sub.add_argument("--imap-user", required=True)
    sub.add_argument("--email", required=True)
    _register_kas(tree, group)
    sub = tree.command(
        group,
        "set-dfx-debug",
        _dfx_debug_command,
        "store the DFX API debug sign-in (signature on stdin); sessions of your tasks query "
        "the debug endpoint read-only (dfx.debug) only in the workgroups it is released to",
        writes=True,
        example="printf '%s' \"$SIGNATURE\" | agent-platform credentials set-dfx-debug --address <wallet address> "
        "--api-url https://api.example.com/v1 --release <wg_id>",
        words="dfx debug datenbank produktion prod zugang signatur wallet freigeben database production signature",
    )
    sub.add_argument("--address", required=True, help="the address of the wallet with the Debug role")
    sub.add_argument("--api-url", required=True, help="base URL of the DFX API including /v1 (https)")
    sub.add_argument(
        "--release", action="append", help="release it to this workgroup ID (repeatable; without: the stored release)"
    )
    sub = tree.command(
        group,
        "release-dfx-debug",
        _dfx_release_command,
        "release the stored DFX API debug sign-in to exactly these workgroups (--none: to none)",
        writes=True,
        example="agent-platform credentials release-dfx-debug --wg <wg_id>",
        words="dfx debug freigeben freigabe workgroup entziehen release revoke",
    )
    sub.add_argument("--wg", action="append", help="a workgroup ID (repeatable)")
    sub.add_argument("--none", action="store_true", help="release it to no workgroup")
    sub = tree.command(
        group,
        "release-github",
        _github_release_command,
        "release your own GitHub connection to exactly these workgroups (--none: to none): the agents of your tasks "
        "there act with it",
        writes=True,
        example="agent-platform credentials release-github --wg <wg_id>",
        words="github freigeben freigabe workgroup konto agent task entziehen release revoke account",
    )
    sub.add_argument("--wg", action="append", help="a workgroup ID (repeatable)")
    sub.add_argument("--none", action="store_true", help="release it to no workgroup")
    sub = tree.command(
        group,
        "set-cloudflare-pages",
        _pages_command,
        "store the Cloudflare Pages API token (on stdin) with its account and projects; sessions of your tasks "
        "deploy (cloudflare.pages_deploy) and roll back only those projects, only in the workgroups it is released to",
        writes=True,
        example="printf '%s' \"$CLOUDFLARE_API_TOKEN\" | agent-platform credentials set-cloudflare-pages --account "
        "<account id> --project <project> --release <wg_id>",
        words="cloudflare pages ausliefern deploy deployment token release app veröffentlichen rollback wrangler",
    )
    sub.add_argument("--account", required=True, help="the 32-digit ID of the Cloudflare account")
    sub.add_argument(
        "--project", action="append", help="a Pages project it may deploy to (repeatable; without: the stored list)"
    )
    sub.add_argument(
        "--release", action="append", help="release it to this workgroup ID (repeatable; without: the stored release)"
    )
    sub = tree.command(
        group,
        "delete",
        _delete,
        "delete a credential",
        writes=True,
        example="agent-platform credentials delete --kind mailbox",
        words="zugangsdaten löschen entfernen vergessen remove erase forget",
    )
    sub.add_argument("--kind", required=True, choices=list(KINDS))
    sub = tree.command(
        group,
        "check",
        _check,
        "let a device check a stored credential",
        example="agent-platform credentials check --kind claude_subscription",
        words="prüfen testen funktioniert gültig zugangsdaten verify test valid works",
        then="agent-platform credentials check --request <request_id>",
    )
    sub.add_argument("--kind", choices=list(CHECK_KINDS))
    _flow_options(sub)
    group = tree.group("github", "the GitHub connection")
    tree.command(
        group,
        "status",
        _github_status,
        "connected GitHub login, if any",
        example="agent-platform github status",
        words="verbunden githubkonto konto login connected account",
    )
    sub = tree.command(
        group,
        "connect",
        _github_connect,
        "connect GitHub: this computer's GitHub CLI login (--from-gh, no browser), a token or the device page",
        writes=True,
        example="agent-platform github connect --from-gh",
        words="verbinden anmelden repository zugriff token link login repo access gh cli fork organization",
        then="agent-platform github connect --request <request_id> --wait 120",
    )
    sub.add_argument("--token", help="- : store an existing GitHub token read from stdin (checked by the device)")
    sub.add_argument(
        "--from-gh", action="store_true", help="store the token of this computer's GitHub CLI login (`gh auth token`)"
    )
    sub.add_argument(
        "--app", choices=["oauth_app", "github_app"], help="the device flow to use (default: the device's preferred)"
    )
    sub.add_argument("--org", help="a company account of this organization (admins; stored for its devices only)")
    sub.add_argument("--identity", help="reconnect into this identity record (from `github accounts`)")
    sub.add_argument("--signing-key", action="store_true", help="also create and register an own SSH signing key")
    sub.add_argument(
        "--release-wg",
        help="store the connection released to this workgroup as well (the agents of your tasks there act with it)",
    )
    sub.add_argument(
        "--app-id", type=int, help="a GitHub App of a GitHub organization as the company account of --org (admins)"
    )
    sub.add_argument("--private-key", help="with --app-id: the App's private key file (.pem; never printed)")
    sub.add_argument("--client-id", help="with --app-id: the App's client ID (the JWT's issuer; default the App ID)")
    sub.add_argument(
        "--installation", type=int, action="append", help="with --app-id: an installation ID (repeatable; default all)"
    )
    _sign_in_options(sub)
    tree.command(
        group,
        "disconnect",
        _github_disconnect,
        "remove the GitHub connection",
        writes=True,
        example="agent-platform github disconnect",
        words="trennen abmelden entfernen unlink logout remove",
    )
    group = tree.group("claude", "the Claude subscription")
    sub = tree.command(
        group,
        "login",
        _claude_login,
        "log a device in to the Claude subscription (relay)",
        writes=True,
        example="agent-platform claude login --email me@example.com",
        words="einloggen anmelden gerät abo device subscription sign in",
        then="agent-platform claude login --request <request_id> --code",
    )
    sub.add_argument("--mode", choices=["manual", "automatic"], default="manual")
    sub.add_argument(
        "--email",
        help="the account's e-mail address; required to start a manual login, with --mode automatic the address to "
        "sign in with (default: the mailbox's)",
    )
    sub.add_argument("--code", action="store_true", help="send the authorization code from stdin (with --request)")
    _sign_in_options(sub)
    _register_program(tree)


def _register_kas(tree: Tree, group: Any) -> None:
    """The commands of the organization's KAS login (`agent_platform.orgkas`; ADR-418 as amended on 2026-12-23)."""
    org_help = "the organization (default: the only team organization you joined yourself)"
    sub = tree.command(
        group,
        "set-kas",
        _kas_command,
        "store the organization's login of the KAS account that holds the subscriptions' mailboxes (password on "
        "stdin; admins; on a hub without both org_kas and org_subscriptions on your own as before)",
        writes=True,
        example="printf '%s' \"$KAS_PASSWORD\" | agent-platform credentials set-kas --login w0000000",
        words="kas all-inkl technische verwaltung postfächer mailanbieter zugang mail provider hosting login"
        " organisation firma organization company",
        # the hint of before, which holds with the organization's KAS login on and off (`show-kas` is refused while
        # it is off: `org_kas` or `org_subscriptions` off)
        then="agent-platform subscriptions mailbox --from-kas --all-missing --dry-run",
    )
    sub.add_argument("--login", required=True, help="the KAS login of the account (not its password)")
    sub.add_argument("--org", help=org_help)
    sub = tree.command(
        group,
        "show-kas",
        _show_kas,
        "the organization's KAS login: login, version and last change, never the password (admins)",
        example="agent-platform credentials show-kas",
        words="kas all-inkl login anzeigen organisation zugang show organization mail provider",
        then="agent-platform credentials reveal-kas",
    )
    sub.add_argument("--org", help=org_help)
    sub = tree.command(
        group,
        "reveal-kas",
        _reveal_kas,
        "print the password of the organization's KAS login, for the person's own identity only (audited; admins; "
        "never in a session)",
        example="agent-platform credentials reveal-kas",
        words="kas passwort anzeigen web oberfläche einloggen all-inkl password reveal sign in panel",
    )
    sub.add_argument("--org", help=org_help)
    sub = tree.command(
        group,
        "move-kas",
        _move_kas,
        "move your own stored KAS login to the organization without typing the password again (admins)",
        writes=True,
        example="agent-platform credentials move-kas",
        words="kas umziehen verschieben organisation übertragen move transfer organization",
        then="agent-platform credentials show-kas",
    )
    sub.add_argument("--org", help=org_help)
    sub = tree.command(
        group,
        "delete-kas",
        _delete_kas,
        "remove the organization's KAS login (admins)",
        writes=True,
        example="agent-platform credentials delete-kas",
        words="kas löschen entfernen organisation delete remove organization",
    )
    sub.add_argument("--org", help=org_help)


def _register_program(tree: Tree) -> None:
    """The command of the second agent program's subscription login (`program login`)."""
    group = tree.group("program", "the login of a ChatGPT subscription")
    sub = tree.command(
        group,
        "login",
        _program_login,
        "log a device in to your ChatGPT subscription, or with --org to the organization's (the device stores it; needs"
        " multi_agent)",
        writes=True,
        example="agent-platform program login",
        words="codex chatgpt plan openai einloggen anmelden gerät abo device subscription sign in"
        " organisation firma organization company",
        then="agent-platform program login --request <request_id> --wait 120",
    )
    sub.add_argument(
        "--org", help="the subscription of this organization (admins; stored under its key for all of its sessions)"
    )
    sub.add_argument("--mode", choices=["manual", "automatic"], default="manual")
    sub.add_argument("--email", help="with --mode automatic: the address to sign in with (default: the mailbox's)")
    _sign_in_options(sub)
