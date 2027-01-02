"""Passkeys, recovery code, connected agents, platform invitations and the security page (11-agent-access.md sections
4, 5.3 and 8.4; twins of `web/src/core/account/passkeys.ts`, `account/recover.ts`, `agents/list.ts`,
`platform/invites.ts` and `web/src/ui/screens/security/build.ts`).

- `passkey list`: the passkeys of `GET /v1/me` and whether a recovery code exists (the recovery slot is not the unset
  slot of a registration without code, which only the identity can recognize: an agent with its own identity says
  `null`, unknown).
- `passkey remove --id`: `DELETE /v1/passkeys/{id}` (the hub refuses the last one with `last_passkey`).
- `passkey add`: a passkey needs the user's authenticator, so the tool opens the settings page in the user's browser.
- `release keys`: the user's approval keys of the one-step release (ADR-1821, `GET /v1/me/approval-passkeys`), the
  passkeys they sign in with and the dedicated ones, each with its kind and with the fingerprint and allowed-signers
  line the web client computes (`web/src/core/release/approvalKeys.ts`).
- `recovery new`: draws a recovery code, seals the identity for the recovery slot with its `KEK_rec` and replaces
  the slot (`PUT /v1/me/bundles/recovery {bundle_ct, new_recovery_id}`; the agent's signed request is the proof the
  web client gets from a passkey assertion). The code is printed once (`secret_fields`). That needs the user's identity,
  which an agent with its own identity does not hold: its code opens a standby agent of its own instead
  (`agent_platform.standby`, ADR-5003 section 8), at once and without a browser, and a new code of the user's own is
  ordered beside it.
- `agents list`: `GET /v1/me/agents`, each label opened with the identity (an unknown agent when it does not open;
  always for an agent with its own identity, which holds no key the label is sealed to): every orchestrator of the
  user (any number, ADR-432) with name, kind (`local` or `platform`), place (computer or session), last use and state;
  `agents revoke --id` ends exactly one (`revoke.py`). `agents list --org` lists one person's main agents instead
  (`mainagents`, KOR-52).
- `confirmations list|decline` (ADR-1750 gap G1, feature `step_confirmation`): the open confirmations of steps of the
  person (`GET /v1/me/step-confirmations`) and the decline of one; the person confirms one in the web client with a
  passkey assertion. The few steps an agent proves itself need no command: `agent_platform.hub` does it (the twin of
  `web/src/core/account/stepConfirmations.ts`).
- `platform invite|list|revoke`: platform user invitations of users with the platform role `inviter`, or of every
  user while the switch `open_platform_invites` is on (both read from the verified platform log, never from the hub's
  word; ADR-079): the code is drawn here, only `invite_id`, `pk_inv` and the validity in hours go to the hub, which
  sets the expiry and answers it; the link is printed once. Without the role the hub lists and revokes only the user's
  own invitations.
- `platform settings` (ADR-079): the switches, the organizations granted the operator's subscriptions and the caller's
  platform roles of the verified platform log.
- `platform fleet`: every device and VM of the platform as `GET /v1/platform/fleet` sends it to a platform admin (role
  `operator` or `inviter`; the hub refuses everybody else); IDs and operational values, no names, and per device its
  `pause` (`agent-platform device pause`, `devicepause.py`) (the twin of `web/src/core/platform/fleet.ts`); a retired
  device (`agent-platform device retire`, `deviceretire.py`, ADR-1006) is not in it. It carries the time the hub built
  the answer for (`built_at`) and whether it is `outdated`; while it is outdated, or not stored yet (`503 unavailable`
  with `Retry-After`), the tool reads again after a second, at most five times.
- `platform fleet-series --range [--device]`: the platform's load and work per step of a range, or one runner device's
  CPU, memory and disk use and load figure, as `GET /v1/platform/fleet/series` and
  `GET /v1/platform/fleet/{device}/series` send them to a platform admin (ADR-3035).
- `platform alerts`: every alert rule of the platform with its state, as `GET /v1/platform/alerts` sends them to a
  platform admin (ADR-4754); a state whose evaluation no longer counts (`stale`) is `unknown`.
- `platform operations [--order] [--search]`: the state of every item the hub knows, as `GET /v1/platform/operations`
  sends it to a platform admin (ADR-4753): the number of items per colour, and per item its kind, name, state, colour
  and the time it was measured at; an item whose measurement is too old comes grey from the hub. With `--search` only
  the items that fit the text, which the hub chooses among all it holds (`POST /v1/platform/operations/search`).
- `security`: what the security page shows: the hash of the delivered `build-manifest.json`, its version and commit,
  whether its root key fingerprint is the pinned platform root key's, and the pinned hub key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from typing import Any

import httpx

from agent_platform import mainagents, ownpasskey, refusals, standby
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_platform.hub import ANON_TIMEOUT_S, TIME, no_answer, segment
from agent_platform.pairing import open_browser
from agent_platform.revoke import agents_revoke
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.bundle import RECOVERY_SLOT, seal_bundle
from agent_runner.crypto.encoding import P, b64u_decode, is_b64u, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.kdf import hkdf, kek_from_recovery_code
from agent_runner.crypto.keys import Identity, ed25519_seed
from agent_runner.crypto.log.entries import PLATFORM_POLICIES, PLATFORM_ROLES
from agent_runner.crypto.recovery import format_recovery_code, generate_recovery_code, recovery_id

NONCE_BYTES = 12
RECOVERY_UNSET = b"recovery-unset\x00"
INVITER = "inviter"
OPEN_INVITES = "open_platform_invites"
INVITE_HOURS = 72
INVITE_HOURS_MAX = 720
MANIFEST_PATH = "/build-manifest.json"
MANIFEST_MAX = 64 * 1024
PASSKEY_FIELDS = ("credential_id", "created_at", "last_used_at", "prf_seen")
AGENT_FIELDS = (
    "agent_id",
    "state",
    "created_at",
    "confirmed_at",
    "claimed_at",
    "last_used_at",
    "revoked_at",
    "own_identity",
    "held_identity",
    "gen",
    "revoked_reason",
    "session_id",
)
LOCAL, PLATFORM = "local", "platform"
INVITE_FIELDS = ("invite_id", "kind", "state", "created_by", "created_at", "expires_at", "registered", "used_at")


# --- passkeys and recovery ---


def unset_slot(identity: Identity, user_id: str, bundle_ct: str) -> bool:
    """The recovery slot is the unset one (no code was ever shown): its nonce is derived from the identity."""
    nonce = hkdf(ed25519_seed(identity.sig), P + RECOVERY_UNSET + user_id.encode())[:NONCE_BYTES]
    return b64u_decode(bundle_ct)[:NONCE_BYTES] == nonce


def recovery_code_exists(account: Account) -> bool | None:
    """Whether a recovery code was set; None (unknown) without the user's identity."""
    try:
        answer = account.call("GET", "/v1/me/bundles/recovery")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return False
        raise
    bundle = answer.get("bundle_ct")
    if not isinstance(bundle, str) or not is_b64u(bundle):
        raise unverified("response_invalid")
    return None if account.identity is None else not unset_slot(account.identity, account.user_id, bundle)


def passkey_list(account: Account) -> dict[str, Any]:
    items = account.me().get("passkeys")
    if not isinstance(items, list):
        raise unverified("response_invalid")
    passkeys = [
        {key: item.get(key) for key in PASSKEY_FIELDS}
        for item in items
        if isinstance(item, dict) and isinstance(item.get("credential_id"), str)
    ]
    return {"passkeys": passkeys, "recovery_code": recovery_code_exists(account)}


RELEASE_KEYS_REQUIRED = 1
"""The approval keys a release needs: one (ADR-1821)."""
APPROVAL_KEYS_MAX = 100
"""The most keys of one page of the hub, both kinds together (`agent_hub.auth.approval_passkeys.PAGE_MAX`)."""
RELEASE_KEYS_FIELDS = {"rp_id", "approval_passkeys"}
PAGE_FIELDS = {"sign_in_passkeys", "sign_in_unusable", "next_after"}
TOTAL_FIELDS = PAGE_FIELDS | {"total"}
"""The page of a hub before pull request #3190, whose `total` this tool does not use."""
SIGN_IN, DEDICATED = "sign_in", "dedicated"
SK_ECDSA = b"sk-ecdsa-sha2-nistp256@openssh.com"
NS_PRD = "dfx-deploy-prd"


def _ssh_string(raw: bytes) -> bytes:
    return len(raw).to_bytes(4, "big") + raw


def _approval_key(item: object, rp_id: str) -> dict[str, Any]:
    """One approval key of `GET /v1/me/approval-passkeys` with its fingerprint and allowed-signers line, as the web
    client computes them (`web/src/core/deploy/sshsig.ts`, `agent_hub.deploy.sshsig`); a malformed key is refused."""
    if not isinstance(item, dict) or set(item) != {"credential_id", "public_key", "created_at"}:
        raise unverified("response_invalid")
    credential, public, created = item["credential_id"], item["public_key"], item["created_at"]
    if not (isinstance(credential, str) and is_b64u(credential) and 0 < len(b64u_decode(credential)) <= 1023):
        raise unverified("response_invalid")
    if not (isinstance(public, str) and is_b64u(public)):
        raise unverified("response_invalid")
    try:
        parse_time(created)  # the strict header time, as the web client's `parseTime`
    except CryptoError:
        raise unverified("response_invalid") from None
    point = b64u_decode(public)
    if len(point) != 65 or point[0] != 0x04:
        raise unverified("response_invalid")
    blob = _ssh_string(SK_ECDSA) + _ssh_string(b"nistp256") + _ssh_string(point) + _ssh_string(rp_id.encode("ascii"))
    encoded = base64.b64encode(blob).decode("ascii")
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    line = f'<principal> namespaces="{NS_PRD}" {SK_ECDSA.decode("ascii")} {encoded}'
    return {"credential_id": credential, "created_at": created, "fingerprint": fingerprint, "line": line}


def _keys_page(body: object) -> tuple[list[dict[str, Any]], int, str | None]:
    """One checked page of `GET /v1/me/approval-passkeys`: its keys with their kind, how many sign-in passkeys the page
    left out because they cannot approve and the cursor of the next page (None at the end)."""
    known = (RELEASE_KEYS_FIELDS, RELEASE_KEYS_FIELDS | PAGE_FIELDS, RELEASE_KEYS_FIELDS | TOTAL_FIELDS)
    if not isinstance(body, dict) or set(body) not in known:
        raise unverified("response_invalid")
    rp_id, unusable, following = body["rp_id"], body.get("sign_in_unusable", 0), body.get("next_after")
    if not (isinstance(rp_id, str) and 0 < len(rp_id) <= 253 and rp_id.isascii() and rp_id.isprintable()):
        raise unverified("response_invalid")
    if " " in rp_id or type(unusable) is not int or unusable < 0:
        raise unverified("response_invalid")
    if following is not None and not (isinstance(following, str) and following and is_b64u(following)):
        raise unverified("response_invalid")
    keys: list[dict[str, Any]] = []
    for kind, items in ((SIGN_IN, body.get("sign_in_passkeys", [])), (DEDICATED, body["approval_passkeys"])):
        if not isinstance(items, list) or len(keys) + len(items) > APPROVAL_KEYS_MAX:
            raise unverified("response_invalid")
        keys += [{"kind": kind, **_approval_key(item, rp_id)} for item in items]
    return keys, unusable, following


def release_keys(account: Account) -> dict[str, Any]:
    """`release keys`: the user's approval keys of the one-step release (ADR-1821), each with its `kind` (`sign_in`: a
    passkey the person signs in with, most recently used first; `dedicated`: an approval passkey made for approvals),
    its public fingerprint and its allowed-signers line for the operators, how many distinct keys count towards the
    number a release needs, and how many sign-in passkeys cannot approve (`sign_in_unusable`). Every page of the hub is
    read, so no active key is missing. A sign-in passkey needs no further step of the person; no key counts before an
    operator adds its line on the target by hand. An older hub sends no sign-in passkeys and no pages, and the dedicated
    keys are then all."""
    path = "/v1/me/approval-passkeys"
    keys, unusable, following = _keys_page(account.call("GET", path))
    passed: set[str] = set()
    while following is not None:
        if following in passed:  # a hub that never ends its list
            raise unverified("response_invalid")
        passed.add(following)
        more, left_out, following = _keys_page(account.call("GET", f"{path}?after={following}"))
        keys += more
        unusable += left_out
    if len({key["credential_id"] for key in keys}) != len(keys):  # one credential is never of both kinds
        raise unverified("response_invalid")
    registered = min(len({key["fingerprint"] for key in keys}), RELEASE_KEYS_REQUIRED)
    return {
        "keys": keys,
        "registered": registered,
        "required": RELEASE_KEYS_REQUIRED,
        "sign_in_unusable": unusable,
    }


def passkey_remove(account: Account, credential_id: str) -> dict[str, Any]:
    if not is_b64u(credential_id) or not credential_id:
        raise PlatformError("invalid_argument")
    account.call("DELETE", f"/v1/passkeys/{credential_id}")
    return {"removed": credential_id}


def passkey_add(account: Account, environ: Any) -> dict[str, Any]:
    url = f"{account.origin}/settings#settings-passkeys"
    open_browser(environ, url, f"agent-platform: open {url} and choose 'Add passkey'")
    return {"opened": url, "added": False}  # an act of the person, offered: nothing exists before they did it


def _order_code(account: Account) -> dict[str, Any]:
    """The order of a new code for the user's own identity (`POST /v1/me/recovery/begin`, ADR-5003 section 8): the hub
    tells the user, whose own web client draws it, so nobody else ever knows it. The code in force stays valid until
    then, and nothing waits for it."""
    account.call("POST", "/v1/me/recovery/begin", {})
    return {"ordered": True, "page": f"{account.origin}/settings#settings-passkeys"}


def _own_code(account: Account) -> dict[str, Any]:
    """The code of an agent with an identity of its own (`agent_platform.standby`): it works at once, without the user.
    Beside it the user's own code is ordered where they have one; a refused order takes nothing from the code made."""
    try:
        account.confirming_chain()
    except PlatformError as error:
        if error.fields.get("reason") != "access_unproven":
            raise
        # connected before certificates named full access: it connects no agent, so it can only order the user's code
        return {**_order_code(account), "created": False}
    passkeys = account.me().get("passkeys")  # read first: nothing may fail unnamed once the code exists
    made = standby.draw(account)
    if not passkeys:
        return made  # an account without a passkey: there is no web client to draw another one
    try:
        return {**made, **_order_code(account)}
    except PlatformError as error:
        refusals.refuse("order", error)
        return {**made, "ordered": False}


def recovery_new(account: Account) -> dict[str, Any]:
    """A new recovery code: the one of a standby agent of this agent, or that of the account's identity where the agent
    holds it, which is the agent of an account without a passkey (`agent_platform.alone`)."""
    if account.identity is None:
        return _own_code(account)
    raw = generate_recovery_code()
    code = format_recovery_code(raw)
    body = {
        "bundle_ct": seal_bundle(kek_from_recovery_code(raw), account.user_id, RECOVERY_SLOT, account.identity),
        "new_recovery_id": recovery_id(raw),
    }
    try:
        account.call("PUT", "/v1/me/bundles/recovery", body)
    except PlatformError as error:
        if error.fields.get("hub_error") != "forbidden":
            raise
        if error.fields.get("reason") == "human_only":  # the account has a passkey: its code is your user's alone
            refusals.settled(error)
            return {**_order_code(account), "created": False}
        stored = account.call("GET", "/v1/me/bundles/recovery")
        if stored.get("bundle_ct") != body["bundle_ct"]:
            raise
        refusals.settled(error)  # the hub holds exactly this bundle: a lost answer, and the repetition was refused
    return {"recovery_code": code, "secret_fields": ["recovery_code"]}


# --- agents ---


def agents_list(account: Account) -> dict[str, Any]:
    """Every agent (orchestrator) of the user, local and on the platform (ADR-432: any number at once), newest first:
    its name, `kind` (`platform` for the orchestrator of a platform session, else `local`), `place` (the session ID,
    or the computer of its label), `last_used_at` and `state`; `agents revoke --id` ends exactly one."""
    agents = []
    for row in rows_of(account.call("GET", "/v1/me/agents"), "agents"):
        agent, sealed = row.get("agent_id"), row.get("label_ct")
        if not isinstance(agent, str) or not isinstance(sealed, str):
            continue
        label: dict[str, str] | None = None
        if account.identity is not None:
            try:
                label = agent_crypto.open_label(account.identity.kem, agent, account.user_id, sealed)
            except (CryptoError, ValueError):
                label = None
        session = row.get("session_id")
        hosted = isinstance(session, str)
        agents.append(
            {
                **{key: row.get(key) for key in AGENT_FIELDS},
                "label": label,
                "name": None if label is None else label.get("name"),
                "kind": PLATFORM if hosted else LOCAL,
                "place": session if hosted else (None if label is None else label.get("host")),
                "this": agent == account.agent_id,
            }
        )
    return {"agents": agents}


# --- platform invitations ---


def _inviter(account: Account) -> None:
    """The role `inviter`, or anybody while the switch `open_platform_invites` is on (ADR-079), as the verified
    platform log says."""
    platform = account.platform()
    if not (platform.has_role(account.user_id, INVITER) or platform.policy(OPEN_INVITES)):
        raise PlatformError("not_inviter")


def platform_settings(account: Account) -> dict[str, Any]:
    """The switches, the organizations granted the operator's subscriptions and the caller's platform roles of the
    verified platform log (ADR-079); `may_invite` as `platform invite` decides."""
    platform = account.platform()
    roles = [role for role in PLATFORM_ROLES if platform.has_role(account.user_id, role)]
    return {
        "policies": {name: platform.policy(name) for name in PLATFORM_POLICIES},
        "operator_subscriptions": sorted(org for org, granted in platform.operator_subscriptions.items() if granted),
        "roles": roles,
        "may_invite": INVITER in roles or platform.policy(OPEN_INVITES),
    }


def platform_invite(account: Account, hours: int) -> dict[str, Any]:
    if not 1 <= hours <= INVITE_HOURS_MAX:
        raise PlatformError("invalid_argument")
    _inviter(account)
    code = invite_format.generate_code()
    secrets = invite_format.invite_secrets(code)
    # the hub sets the expiry by its own clock (03-api.md section 4.2)
    body = {"invite_id": secrets.invite_id, "pk_inv": secrets.pk_inv, "kind": "user", "hours": hours}
    expires = account.call("POST", "/v1/platform/invites", body).get("expires_at")
    if not isinstance(expires, str):
        raise unverified("response_invalid")
    link = f"{account.origin}/invite#{invite_format.format_code(code)}"
    return {
        "invite_id": secrets.invite_id,
        "expires_at": expires,
        "invite_link": link,
        "secret_fields": ["invite_link"],
    }


def platform_list(account: Account) -> dict[str, Any]:
    _inviter(account)
    rows = rows_of(account.call("GET", "/v1/platform/invites"), "invites")
    return {"invites": [{key: row.get(key) for key in (*INVITE_FIELDS, "revoked_at")} for row in rows]}


def platform_revoke(account: Account, invite_id: str) -> dict[str, Any]:
    _inviter(account)
    if not is_b64u(invite_id) or not invite_id:
        raise PlatformError("invalid_argument")
    account.call("POST", f"/v1/platform/invites/{segment(invite_id)}/revoke", {})
    return {"revoked": invite_id}


FLEET_LISTS = ("devices", "vms", "orgs")
FLEET_REREADS = 5
"""How often `platform fleet` reads again at most while the hub's answer is `outdated` or not stored yet."""
FLEET_PAUSE_S = 1.0
"""The wait before each such read: the hub builds the answer at once when it is read, which takes about a second at
most (`agent_hub.platform.fleet_store`), and its `503 unavailable` names `Retry-After: 1`."""


def _not_stored_yet(error: PlatformError) -> bool:
    """Whether `error` is the hub's `503 unavailable` with a `Retry-After`: no answer stored yet, the read asked for
    the first build."""
    fields = error.fields
    return fields.get("hub_error") == "unavailable" and fields.get("status") == 503 and "retry_after" in fields


def _fleet_answer(account: Account) -> dict[str, Any]:
    """The hub's answer of `GET /v1/platform/fleet`, read again after `FLEET_PAUSE_S` while it is `outdated` or not
    stored yet, at most `FLEET_REREADS` times: then the last answer with its `outdated`, or the last refusal."""
    reads = 0
    while True:
        try:
            answer = account.call("GET", "/v1/platform/fleet")
        except PlatformError as error:
            if reads >= FLEET_REREADS or not _not_stored_yet(error):
                raise
        else:
            if reads >= FLEET_REREADS or answer.get("outdated") is not True:
                return answer
        reads += 1
        time.sleep(FLEET_PAUSE_S)


def platform_fleet(account: Account) -> dict[str, Any]:
    """Every device and VM of the platform for a platform admin (`GET /v1/platform/fleet`, 06-web.md section 7.6): the
    hub answers holders of the platform role `operator` or `inviter` and refuses everybody else (`forbidden`).
    IDs and operational values only, no name: the lists as the hub sends them (each VM with its `group` and
    `memory_share`, each device with its `group_counts`, `cpu_share` and capacity figures, every sample with its
    shares), the hub's `summary` of the whole platform, and its cut flags; the time the hub built the answer for
    (`built_at`) and whether it is `outdated`, as the hub sends them (a hub that sends neither: left out). While the
    answer is `outdated` or not stored yet the tool reads again (`_fleet_answer`)."""
    answer = _fleet_answer(account)
    found: dict[str, Any] = {name: rows_of(answer, name) for name in FLEET_LISTS}
    summary = answer.get("summary")
    if not isinstance(summary, dict):
        raise unverified("response_invalid")
    found["summary"] = summary
    for flag in ("devices_truncated", "vms_truncated", "orgs_truncated"):
        if answer.get(flag) is True:
            found[flag] = True
    if "built_at" in answer:
        built_at = answer["built_at"]
        if not isinstance(built_at, str) or not TIME.fullmatch(built_at):
            raise unverified("response_invalid")
        found["built_at"] = built_at
    if "outdated" in answer:
        if not isinstance(answer["outdated"], bool):
            raise unverified("response_invalid")
        found["outdated"] = answer["outdated"]
    return found


FLEET_RANGES = ("1h", "5h", "24h", "7d", "30d", "90d")
"""The ranges of the fleet's charts (`agent_hub.monitoring.capacity.RANGES`)."""


def platform_fleet_series(account: Account, range_id: str, device: str | None = None) -> dict[str, Any]:
    """The platform's load and work per step of a range (`GET /v1/platform/fleet/series`), or with `device` one runner
    device's CPU, memory and disk use and load figure (`GET /v1/platform/fleet/{device}/series`), as the hub stores
    them (ADR-3035); the hub answers platform admins only (`forbidden`)."""
    if range_id not in FLEET_RANGES:
        raise PlatformError("invalid_argument")
    path = "/v1/platform/fleet/series"
    if device is not None:
        try:
            device = str(uuid.UUID(device))
        except ValueError as error:
            raise PlatformError("invalid_argument") from error
        path = f"/v1/platform/fleet/{segment(device)}/series"
    answer = account.call("GET", f"{path}?range={range_id}")
    if not isinstance(answer.get("points"), list):
        raise unverified("response_invalid")
    return answer


OPERATIONS_ORDERS = ("state", "kind")
"""The orders of the items (`agent_hub.ops.store.ORDERS`): the worst first, or by kind."""


SEARCH_MAX = 128
CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
RULE = re.compile(r"[a-z][a-z0-9-]{0,127}")
"""What the hub takes as the code of a kind or a state, and as that of an alert rule (`agent_hub.ops.routes`)."""


def _operations_found(account: Account, order: str, text: str) -> dict[str, Any]:
    """The search of the hub (`POST /v1/platform/operations/search`): among all its items, so also one beyond those it
    lists, with the text in the body. This command prints the codes of the kinds, the states and the alert rules, so a
    text that is such a code finds the items of that code too. The hub has a word of its own for the `ok` of the alert
    rules, for the page calls it something else (`agent_hub.ops.store.QUIET`); here it is an `ok` like the others."""
    if not text.strip() or len(text) > SEARCH_MAX or not text.isprintable():
        raise PlatformError("invalid_argument")
    codes = [text] if CODE.fullmatch(text) else []
    rules = [text] if RULE.fullmatch(text) else []
    states = [*codes, "quiet"] if text == "ok" else codes
    body = {"q": text, "order": order, "kinds": codes, "states": states, "rules": rules}
    return account.call("POST", "/v1/platform/operations/search", body)


def platform_operations(account: Account, order: str, search: str | None = None) -> dict[str, Any]:
    """The state of every item the hub knows (`GET /v1/platform/operations`, 08-monitoring.md section 8), or with
    `search` of those that fit it: the hub answers platform admins only (`forbidden`). The items as they came, with the
    hub's clock (`as_of`), its numbers per colour over all items (`summary`, null while it holds none that are current)
    and `truncated` where it has more."""
    if search is None:
        answer = account.call("GET", f"/v1/platform/operations?order={order}")
    else:
        answer = _operations_found(account, order, search)
    summary, as_of = answer.get("summary"), answer.get("as_of")
    if not isinstance(as_of, str) or not TIME.fullmatch(as_of) or not isinstance(summary, dict | None):
        raise unverified("response_invalid")
    found: dict[str, Any] = {"as_of": as_of, "summary": summary, "items": rows_of(answer, "items")}
    if answer.get("truncated") is True:
        found["truncated"] = True
    return found


def platform_alerts(account: Account) -> dict[str, Any]:
    """Every alert rule of the platform with the state the hub evaluated last (`GET /v1/platform/alerts`, ADR-4754), the
    most urgent first, as the hub sends them; the hub answers platform admins only (`forbidden`). A row counts until its
    `stale_at`: from then on `stale` is true and its `state` is `unknown`, as the page shows it, with the last one the
    hub evaluated as `last_state`."""
    rows = rows_of(account.call("GET", "/v1/platform/alerts"), "alerts")
    now = time.time()
    return {"alerts": [_alert(row, stale=_ended(row.get("stale_at"), now)) for row in rows]}


def _alert(row: dict[str, Any], *, stale: bool) -> dict[str, Any]:
    if not stale:
        return {**row, "stale": False}
    return {**row, "state": "unknown", "last_state": row.get("state"), "stale": True}


def _ended(stale_at: object, now: float) -> bool:
    if not isinstance(stale_at, str):
        raise unverified("response_invalid")
    try:
        return parse_time(stale_at).timestamp() < now
    except CryptoError:
        raise unverified("response_invalid") from None


# --- security page ---


def security(account: Account) -> dict[str, Any]:
    root = account.platform_root
    pinned = hashlib.sha256(b64u_decode(root, 32)).hexdigest() if root else None
    try:
        with httpx.Client(timeout=ANON_TIMEOUT_S, follow_redirects=False, trust_env=False) as client:
            response = client.get(account.origin + MANIFEST_PATH, headers={"Cache-Control": "no-store"})
    except httpx.HTTPError as error:
        raise no_answer(type(error).__name__) from None
    raw = response.content[:MANIFEST_MAX]
    build = _manifest(raw) if response.status_code == 200 else None
    return {
        "hub": account.origin,
        "hub_key": account.state.get("hub_key"),
        "root_key_fingerprint": pinned,
        "build": build,
        "build_matches_root_key": build is not None and build["root_key_fingerprint"] == pinned,
    }


def _manifest(raw: bytes) -> dict[str, Any] | None:
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(manifest, dict):
        return None
    fields = {key: manifest.get(key) for key in ("version", "commit", "root_key_fingerprint")}
    if not all(isinstance(value, str) and value for value in fields.values()):
        return None
    return {"hash": hashlib.sha256(raw).hexdigest(), **fields}


# --- commands ---


def _passkey_list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return passkey_list(account)


def _passkey_remove(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return passkey_remove(account, args.id)


def _passkey_add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return passkey_add(account, context.environ)


def _passkey_add_own(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return ownpasskey.add(account)


def _release_keys(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_keys(account)


def _recovery_new(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return recovery_new(account)


def _agents_list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.org is not None:
        return mainagents.agents_list_command(account, args)
    if args.owner is not None or args.before is not None:
        raise PlatformError("invalid_argument")
    return agents_list(account)


def _agents_revoke(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return agents_revoke(account, args.id, args.all)


def _platform_invite(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_invite(account, args.expires_hours)


def _platform_list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_list(account)


def _platform_revoke(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_revoke(account, args.id)


def _platform_settings(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_settings(account)


def _platform_fleet(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_fleet(account)


def _platform_fleet_series(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_fleet_series(account, args.range, args.device)


def _platform_operations(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_operations(account, args.order, args.search)


def _platform_alerts(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return platform_alerts(account)


def _security(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return security(account)


# --- step confirmations (ADR-1750 gap G1) ---

CONFIRMATION_FIELDS = (
    "confirmation_id",
    "agent_id",
    "method",
    "route",
    "target",
    "created_at",
    "expires_at",
    "fields",
)


def confirmations_list(account: Account) -> dict[str, Any]:
    """`GET /v1/me/step-confirmations`: the open confirmations of steps of the person, newest first (the person
    confirms each in the web client with the passkey; no agent confirms one)."""
    answer = account.call("GET", "/v1/me/step-confirmations")
    rows = [
        {key: row.get(key) for key in CONFIRMATION_FIELDS}
        for row in rows_of(answer, "confirmations")
        if isinstance(row.get("confirmation_id"), str)
    ]
    return {"confirmations": rows, "cut": answer.get("cut") is True}


def confirmations_decline(account: Account, confirmation_id: str) -> dict[str, Any]:
    """`POST /v1/me/step-confirmations/{id}/decline`: the open confirmation is declined; the hub then refuses its
    request until it expires."""
    answer = account.call("POST", f"/v1/me/step-confirmations/{segment(confirmation_id)}/decline", {})
    return {"declined": confirmation_id, "outcome": answer.get("outcome")}


def _confirmations_list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return confirmations_list(account)


def _confirmations_decline(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return confirmations_decline(account, args.id)


def register(tree: Tree) -> None:
    group = tree.group("passkey", "the user's passkeys")
    tree.command(
        group,
        "list",
        _passkey_list,
        "passkeys and whether a recovery code exists",
        example="agent-platform passkey list",
        words="anmeldeschlüssel sicherheitsschlüssel wiederherstellung security key",
        trim="first",
    )
    sub = tree.command(
        group,
        "remove",
        _passkey_remove,
        "remove a passkey (not the last one)",
        example="agent-platform passkey remove --id=<credential_id>",
        words="passkey entfernen anmeldeschlüssel löschen delete security key",
    )
    sub.add_argument("--id", required=True, help="credential_id of `passkey list`")
    tree.command(
        group,
        "add",
        _passkey_add,
        "open the settings page to add a passkey in the browser",
        example="agent-platform passkey add",
        words="passkey hinzufügen anmeldeschlüssel neu register new security key",
        then="agent-platform passkey list",
    )
    tree.command(
        group,
        "add-own",
        _passkey_add_own,
        "a passkey of your own: it signs you in as the agent you are, never as your user, and ends with you",
        example="agent-platform passkey add-own",
        words="eigener passkey agent anmeldeschlüssel browser anmeldung own sign in virtual authenticator",
        then="agent-platform agents list",
    )
    group = tree.group("release", "the one-step production release of DFXswiss/agent (ADR-1821)")
    tree.command(
        group,
        "keys",
        _release_keys,
        "the keys you approve a release with - your sign-in passkeys and any dedicated approval keys - with kind,"
        " fingerprint and allowed-signers line (a key counts once an operator allowlisted it)",
        example="agent-platform release keys",
        words="freigabeschlüssel anmeldeschlüssel release approval keys passkey fingerprint allowlist produktion",
    )
    group = tree.group("recovery", "the recovery code")
    tree.command(
        group,
        "new",
        _recovery_new,
        "a new recovery code, made at once without your user (printed once); your user's own code stays valid and a new"
        " one is ordered for them",
        example="agent-platform recovery new",
        words="notfallcode wiederherstellungscode wiederherstellung backup emergency",
    )
    group = tree.group("agents", "your connected AI agents and the main agents of tasks")
    sub = tree.command(
        group,
        "list",
        _agents_list,
        "without --org: all your orchestrators (local and on the platform) with name, kind, place, last use and"
        " state; with --org: the main agents of tasks of one person (KOR-52)",
        example="agent-platform agents list --org <org_id> [--owner <user_id>]",
        words=(
            "agenten verbundene ki assistenten hauptagenten einer person connected ai assistants main agents of a"
            " person owner"
        ),
        trim="first",
    )
    sub.add_argument("--org", help="the open main agents of one person in this org (ADR-095)")
    sub.add_argument("--owner", help="with --org: the person's user ID, or me (the default)")
    sub.add_argument("--before", help="with --org: next_before of the previous page")
    sub = tree.command(
        group,
        "revoke",
        _agents_revoke,
        "disconnect exactly one agent (--id from `agents list`), or all; the others stay connected",
        example="agent-platform agents revoke --id <agent_id>",
        words="abkoppeln agenten trennen abmelden ki disconnect logout ai",
    )
    sub.add_argument("--id")
    sub.add_argument("--all", action="store_true")
    group = tree.group("confirmations", "the person's confirmations of steps of the person (ADR-1750)")
    tree.command(
        group,
        "list",
        _confirmations_list,
        "the open confirmations of steps of the person that your user confirms in the web with the passkey",
        example="agent-platform confirmations list",
        words="bestätigungen bestätigen offene schritte person passkey freigabe confirm step approval pending",
        trim="first",
    )
    sub = tree.command(
        group,
        "decline",
        _confirmations_decline,
        "decline an open confirmation (only the person confirms one, in the web)",
        example="agent-platform confirmations decline --id <confirmation_id>",
        words="bestätigung ablehnen schritt zurückweisen decline reject step",
    )
    sub.add_argument("--id", required=True, help="confirmation_id of `confirmations list`")
    group = tree.group("platform", "platform invitations and the platform's switches")
    sub = tree.command(
        group,
        "invite",
        _platform_invite,
        "a platform invitation (prints invite_link once)",
        example="agent-platform platform invite [--expires-hours 72]",
        words="neukunden einladen plattformeinladung registrierung signup new user",
        then="agent-platform platform list",
    )
    sub.add_argument("--expires-hours", type=int, default=INVITE_HOURS)
    tree.command(
        group,
        "list",
        _platform_list,
        "platform invitations, newest first",
        example="agent-platform platform list",
        words="plattformeinladungen anzeigen offene einladungen invitations open",
        trim="first",
    )
    sub = tree.command(
        group,
        "revoke",
        _platform_revoke,
        "revoke an open platform invitation",
        example="agent-platform platform revoke --id=<invite_id>",
        words="plattformeinladung widerrufen zurückziehen cancel invitation withdraw",
    )
    sub.add_argument("--id", required=True)
    tree.command(
        group,
        "settings",
        _platform_settings,
        "the platform's switches, the organizations using the shared pool of DFX and your platform roles",
        example="agent-platform platform settings",
        words="plattform schalter freigaben einstellungen rollen gemeinsamer pool abos switches policies roles pool",
        trim="first",
    )
    tree.command(
        group,
        "fleet",
        _platform_fleet,
        "every device and VM of the platform (platform admins: role operator or inviter); IDs and values, no names",
        example="agent-platform platform fleet",
        words="geräte vms übersicht plattform admin auslastung speicher arbeitsspeicher devices fleet dashboard",
        trim="first",
    )
    sub = tree.command(
        group,
        "fleet-series",
        _platform_fleet_series,
        "the platform's load and work per step of a range, or one device's (platform admins)",
        example="agent-platform platform fleet-series --range 24h [--device <id>]",
        words="auslastung verlauf diagramm plattform last gerät zeitreihe load chart history series",
    )
    sub.add_argument("--range", required=True, choices=FLEET_RANGES)
    sub.add_argument("--device")
    sub = tree.command(
        group,
        "operations",
        _platform_operations,
        "the state of every item in operation: devices, hub, database, data volume, backup, log access, operations"
        " sources, firing alerts (platform admins)",
        example="agent-platform platform operations [--order kind] [--search <text>]",
        words="betrieb betriebsübersicht zustand störung ampel operations dashboard status health backup",
        trim="first",
    )
    sub.add_argument("--order", choices=OPERATIONS_ORDERS, default="state", help="the worst first, or by kind")
    sub.add_argument(
        "--search", help="only the items whose name, number, device, alert label, kind, state or alert rule fits"
    )
    tree.command(
        group,
        "alerts",
        _platform_alerts,
        "every alert rule of the platform with its state, the most urgent first (platform admins)",
        example="agent-platform platform alerts",
        words="alarme alarmregeln störungen warnungen überwachung plattform zustand alerts firing monitoring health",
        trim="first",
    )
    tree.command(
        tree.commands,
        "security",
        _security,
        "build hash, root key fingerprint and hub key",
        example="agent-platform security",
        words="echtheit prüfen sicherheit prüfsumme fingerabdruck manifest fingerprint integrity verify",
    )
