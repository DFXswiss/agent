"""The signed-in user's own data (03-api.md section 4.1): `GET /v1/me`, the identity bundles and the settings.

- `GET /v1/me`: identity public keys, settings, the orgs of the membership projections (HUB-05; empty until then),
  each with its `unique_name` (null without one) and its `former_names`, the names links to it may carry in place of
  its ID (ADR-2813: the only read that resolves a name, `agent_hub.orgs.unique_name`),
  platform roles, the number of unread notifications, the active passkeys (newest first) and `cred_holders`: the
  current `cred` epoch of the user (newest `scope_epoch`, null before the first) and the devices holding a wrap of it
  (IDs only, the user's own self-wrap left out; KOR-04). Wraps of the `cred` scope stay when a device leaves an org, so
  the user's browser can tell from this list that a device it cannot see in any verified log still holds the `CK` and
  rotate it (AUD-01 A-07). `access_decisions`: how many model access decisions concerning the user's live sessions
  the hub makes right after the answers of the changes are still open, when the oldest one's change was made and how
  many failed and wait for their next try (`agent_hub.models.pending.open_count`, ADR-1191 section 4), with
  `children`, the subagents among them that wait for their first decision and the oldest one's time; for a user
  with a platform role also `platform`, the same of the decisions that concern no single person, and
  `all_children`, the waiting subagents of every person. With `passkeys=<n>`
  (1 to 200) at most the newest n passkeys and `passkeys_total`.
- `GET /v1/me/passkeys`: the active passkeys page by page (`agent_hub.me.passkeys`).
- `GET /v1/me/bundles/recovery`: the recovery slot (unlock without PRF, 04-crypto.md section 5.4).
- `PUT /v1/me/bundles/{slot}`: `passkey:<own active credential>` (marks the passkey `prf_seen`: the browser could
  derive `KEK_i` from its PRF output) or `recovery` together with `new_recovery_id` (a new recovery code replaces
  the old one) and either a fresh passkey `assertion` of a `POST /v1/me/recovery/begin` ceremony or, without one,
  once after each finished recovery, by a session signed in with the passkey that recovery added (else
  `403 forbidden`); `agent_hub.me.recovery_code` (KOR-01). Anything else is refused. An agent with full access stages
  the bundle of a passkey instead, which the person's own client then proves (`agent_hub.me.bundle_stage`, ADR-5003);
  the code of an account with a passkey it orders, never makes (`human_only`).
- `POST /v1/me/recovery/begin`: the ceremony for that assertion; of an agent the order of a new code.
- `PUT /v1/me/settings`: `model_access`, `model_id` (null or a model of `/v1/config.models` allowed for the chosen
  access kind; `auto` allows every listed model) and `locale` (02-data-model.md section 2.1); optionally `fallback`
  `{own_to_dfx, operator_to_platform}` (ADR-081 section 1, KOR-50), without it the stored fallback settings stay. The
  settings of `GET /v1/me` and the answer of the PUT always carry `fallback` (defaults false/true). A changed
  fallback sends `reconcile {}` to the devices running the user's live sessions after the commit. A changed access
  setting, fallback or model is decided for the user's live sessions right after the answer
  (`agent_hub.models.pending`; `GET /v1/me` counts it under `access_decisions` until it is made). The body optionally
  takes `theme` (ADR-906 section 10, work package WM-04: `system`, `light` or `dark`, the theme the person chose for
  the web client; `system` follows the device and is the value of a person who chose nothing), without it the stored
  theme stays, and the settings of `GET /v1/me`, the answer of the PUT and the audit row always carry `theme` - also
  while the feature `work_management` is off (owner decision of 2026-12-18: the theme is the one setting of work
  management that no switch holds back). `subagent_model_id` (ADR-1032) is the model
  of the person's subagents - the child sessions of `subagent.request` of the tasks the person owns that name no
  model themselves; null: like the main agent, the default. The body takes it optionally: a model sets it (checked
  exactly like `model_id` of the same request, else `400 params_invalid` at `/subagent_model_id`), `null` clears it,
  and without the field the stored value stays. The settings of `GET /v1/me` carry it only while one is set; the
  answer of the PUT and the audit row also whenever the request named the field (then `null` for a cleared one). So
  the answers and rows of a person who never set it are those of before. It changes no live session: the hub reads
  it when it creates a child (`agent_hub.operations.children`). While the feature `work_management` is on (ADR-906
  sections 9 and 11, work package WM-16a), the settings also carry `work_notifications`, the person's preference per
  notification kind of work management (a key per kind, true unless switched off), and the PUT takes it optionally:
  the named keys are set, the others stay; a key the hub does not know and an empty object are
  `400 request_invalid` at `/work_notifications` (`agent_hub.notifications.preferences`). A changed key is part of
  the audit row (`notify_<key>`). While the feature is off the field is no field of the body: it is refused exactly
  like a field the hub does not take (`Settings`), and `GET /v1/me` does not carry it.
The read log of the GETs is written by the pipeline (`read_resource`).
"""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any, Literal, cast

import psycopg
import psycopg.errors
from pydantic import field_validator, model_validator

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.agents import steps
from agent_hub.agents.notify import account_change
from agent_hub.agents.store import has_passkey
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.ceremonies import credential_reference
from agent_hub.auth.fields import B64u16Id, BundleCt, Empty, ModelId, Strict, decode
from agent_hub.auth.keys import Principal
from agent_hub.config import HubConfig
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import ordered, paging, views
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.me import bundle_stage, passkeys, recovery_code
from agent_hub.me.recovery_code import RecoveryAssertion
from agent_hub.models import pending
from agent_hub.notifications import preferences
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs import unique_name
from agent_hub.push.store import unread as unread_count
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import hint

router = HubRouter()

MAX_HOLDERS = 10_000
"""The contract's `maxItems` of `cred_holders.devices`."""

_PASSKEY_SLOT_RE = re.compile(r"passkey:([A-Za-z0-9_-]+)")


class BundlePut(Strict):
    bundle_ct: BundleCt
    new_recovery_id: B64u16Id | None = None
    assertion: RecoveryAssertion | None = None


DEFAULT_FALLBACK = (False, True)
"""`(own_to_dfx, operator_to_platform)` without stored settings (ADR-081 section 1)."""
DEFAULT_ACCESS = "auto"
"""`model_access` of a user without stored settings (the default of `hub.user_settings`)."""


class Fallback(Strict):
    own_to_dfx: bool
    operator_to_platform: bool


PREFERENCE_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
PREFERENCES_MAX = 64
"""The most preference keys one request names."""
UNTAKEN = " work_notifications"
"""The name `work_notifications` takes in a body while the feature is off: no field has it (`Settings`)."""


class Settings(Strict):
    model_access: Literal["auto", "subscription", "api_key", "platform"]
    model_id: ModelId | None
    locale: Literal["de", "en"]
    fallback: Fallback | None = None
    theme: Literal["system", "light", "dark"] | None = None
    subagent_model_id: ModelId | None = None
    """The model of the person's subagents (ADR-1032): a model sets it, `null` clears it ("like the main agent"),
    and a body without the field keeps the stored one (`model_fields_set` tells the last two apart)."""
    work_notifications: dict[str, Any] | None = None
    """The person's notification preferences per kind of work management (ADR-906 section 9): the named keys are
    set, the others stay (`agent_hub.notifications.preferences`)."""

    @field_validator("work_notifications")
    @classmethod
    def _preferences(cls, value: dict[str, Any] | None) -> dict[str, bool] | None:
        """At most `PREFERENCES_MAX` keys of the form of a preference key, each with a boolean; anything else is
        refused at `/work_notifications` itself - a key is request text and is never repeated in a pointer -, and so is
        an explicit `null` (a default is not validated, so only a given `null` reaches here)."""
        if (
            value is None
            or len(value) > PREFERENCES_MAX
            or not all(PREFERENCE_KEY.fullmatch(key) and isinstance(switch, bool) for key, switch in value.items())
        ):
            raise ValueError("work_notifications holds a key or a value out of form")
        return value

    @model_validator(mode="before")
    @classmethod
    def _switched_off(cls, data: Any) -> Any:
        """While the feature is off, `work_notifications` is no field of the body (ADR-906 section 11): it is renamed
        to a name no field has, so the check of the body refuses it exactly as it refuses a field the hub does not
        take - the same status, body and pointers, whatever else the body holds."""
        if isinstance(data, dict) and preferences.FIELD in data and not preferences.taken():
            return {(UNTAKEN if key == preferences.FIELD else key): value for key, value in data.items()}
        return data

    @model_validator(mode="after")
    def _optional_not_null(self) -> Settings:
        if "fallback" in self.model_fields_set and self.fallback is None:
            raise ValueError("fallback is an object when given")
        if "theme" in self.model_fields_set and self.theme is None:
            raise ValueError("theme is a code when given")
        return self


DEFAULT_THEME = "system"
"""`theme` of a user without stored settings (the default of `hub.user_settings.theme`): the web client follows the
device (ADR-906 section 10)."""


def _user(principal: Principal) -> uuid.UUID:
    return cast(uuid.UUID, principal.principal_id)


def settings_body(row: tuple[Any, ...]) -> dict[str, Any]:
    """The settings of a person from `(model_access, model_id, locale, fallback_own_to_dfx,
    fallback_operator_to_platform, theme, subagent_model_id)`; `theme` always, whether work management is on or off
    (owner decision of 2026-12-18, module docstring). `subagent_model_id` only while the person set a model for their
    subagents (ADR-1032): without the field they run like the main agent, and the answer of a person who never set it
    is the one of before."""
    body = {
        "model_access": row[0],
        "model_id": row[1],
        "locale": row[2],
        "fallback": {"own_to_dfx": row[3], "operator_to_platform": row[4]},
        "theme": row[5],
    }
    if row[6] is not None:
        body["subagent_model_id"] = row[6]
    return body


def load_me(context: HubContext, user_id: uuid.UUID, first: int | None = None) -> dict[str, Any]:
    """The body of `GET /v1/me`; `first`: at most so many passkeys, with their number (`passkeys=<n>`)."""
    with context.pool.connection() as connection, connection.transaction():
        # one snapshot: the org list and the CK holders must agree (KOR-04)
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        identity = connection.execute(
            "SELECT i.kem_pub, i.sig_pub, COALESCE(s.model_access, 'auto'), s.model_id, COALESCE(s.locale, 'en'),"
            " COALESCE(s.fallback_own_to_dfx, false), COALESCE(s.fallback_operator_to_platform, true),"
            " COALESCE(s.theme, %s), s.subagent_model_id"
            " FROM hub.user_identity i LEFT JOIN hub.user_settings s ON s.user_id = i.user_id WHERE i.user_id = %s",
            (DEFAULT_THEME, user_id),
        ).fetchone()
        if identity is None:
            raise HubError("not_found")
        orgs = connection.execute(
            "SELECT m.org_id, m.role, o.private, o.default_wg, o.log_head_seq, o.log_head_hash, c.unique_name, "
            + unique_name.FORMER
            + " FROM hub.org_member m JOIN hub.org o ON o.id = m.org_id"
            + unique_name.CURRENT
            + " WHERE m.principal_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL"
            " ORDER BY o.created_at DESC, o.id DESC",
            (user_id,),
        ).fetchall()
        roles = connection.execute(
            "SELECT role FROM hub.platform_role WHERE user_id = %s AND revoked_seq IS NULL ORDER BY role", (user_id,)
        ).fetchall()
        # account notifications (KOR-24) are not counted: a web client of before KOR-24 cannot list them
        unread = unread_count(connection, user_id)
        if first is None:
            rows = connection.execute(
                "SELECT credential_id, created_at, last_used_at, prf_seen FROM hub.passkey"
                " WHERE user_id = %s AND removed_at IS NULL ORDER BY created_at DESC, credential_id DESC",
                (user_id,),
            ).fetchall()
            listed: dict[str, Any] = {"passkeys": [passkeys.shown(row) for row in rows]}
        else:
            found = passkeys.page(connection, user_id, paging.Window(paged=True, limit=first))
            listed = {"passkeys": found["passkeys"], "passkeys_total": found["total"]}
        holders = cred_holders(connection, user_id)
        # the notification preferences of work management, read by name and only while the feature is on
        notified = preferences.answer(connection, user_id, context.config.features)
        # the decisions of the person's changes the hub makes right after their answers, still open (ADR-1191)
        decisions = pending.open_count(connection, user_id, platform=bool(roles))
    return {
        "user_id": str(user_id),
        "identity": {"kem_pub": b64url_encode(bytes(identity[0])), "sig_pub": b64url_encode(bytes(identity[1]))},
        "settings": settings_body(identity[2:]) | notified,
        "orgs": [
            {
                "org_id": str(org_id),
                "role": role,
                "private": private,
                "default_wg": str(default_wg),
                "log_head": {"seq": head_seq, "hash": head_hash},
                "unique_name": name,
                "former_names": former,
            }
            for org_id, role, private, default_wg, head_seq, head_hash, name, former in orgs
        ],
        "platform_roles": [role for (role,) in roles],
        "unread_notifications": unread,
        **listed,
        "cred_holders": holders,
        "access_decisions": decisions,
    }


def cred_holders(connection: psycopg.Connection[Any], user_id: uuid.UUID) -> dict[str, Any]:
    """The user's current `cred` epoch and the other recipients of its wraps, sorted (module docstring)."""
    row = connection.execute(
        "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", (user_id,)
    ).fetchone()
    epoch = cast(tuple[int | None], row)[0]
    devices = connection.execute(
        "SELECT recipient_id FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND epoch = %s"
        " AND recipient_id <> %s ORDER BY recipient_id::text LIMIT %s",
        (user_id, epoch, user_id, MAX_HOLDERS),
    ).fetchall()
    return {"epoch": epoch, "devices": [str(device) for (device,) in devices]}


def load_recovery_bundle(context: HubContext, user_id: uuid.UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        row = connection.execute(
            "SELECT ct FROM hub.identity_bundle WHERE user_id = %s AND slot = 'recovery'", (user_id,)
        ).fetchone()
    if row is None:
        raise HubError("not_found")
    return {"bundle_ct": b64url_encode(bytes(row[0]))}


def put_bundle(
    context: HubContext,
    user_id: uuid.UUID,
    slot: str,
    body: BundlePut,
    *,
    agent: Principal | None = None,
    session_key: str | None = None,
) -> dict[str, Any]:
    """Store one identity-bundle slot of the caller (`agent`: the request of an agent of the user, ADR-056, which
    stages the bundle of a passkey and replaces the recovery code only of an account without a passkey, ADR-5003;
    `session_key`: the key ID of the caller's browser session)."""
    now = context.clock()
    ct = decode(body.bundle_ct)
    passkey = _PASSKEY_SLOT_RE.fullmatch(slot)
    credential_id = None if passkey is None else b64url_decode(passkey.group(1))
    if slot == "recovery":
        if body.new_recovery_id is None:
            raise HubError("request_invalid", detail={"pointers": ["/new_recovery_id"]})
    elif credential_id is None or body.new_recovery_id is not None or body.assertion is not None:
        raise HubError("request_invalid")
    ceremony = None if body.assertion is None else recovery_code.take(context, user_id, body.assertion, now)
    notices: list[Notification] = []
    if agent is not None and credential_id is not None:
        with transaction(context.pool) as connection:
            notices = bundle_stage.propose(connection, agent, credential_id, slot, ct, now)
        publish_rows(notices, context.pool)
        return {}
    agent_id = None if agent is None else cast(uuid.UUID, agent.attributes["agent_id"])
    with transaction(context.pool) as connection:
        if credential_id is None and agent is not None and has_passkey(connection, user_id):
            # a code an agent made is known to it and would outlive its revocation: the person's client makes it
            raise HubError("forbidden", detail={"reason": "human_only"})
        if credential_id is None:
            proven_by = (
                None
                if ceremony is None
                else recovery_code.verify_assertion(
                    connection,
                    context,
                    user_id=user_id,
                    assertion=cast(RecoveryAssertion, body.assertion),
                    ceremony=ceremony,
                    now=now,
                )
            )
            recovery_code.rotate(
                connection,
                user_id,
                cast(str, body.new_recovery_id),
                proven_by,
                now,
                agent_id=agent_id,
                session_key=session_key,
            )
            notices = account_change(connection, user_id, "recovery_replaced", now)
            if agent is not None:
                steps.taken(connection, agent, bundle_stage.ACT, slot, now, told=True)
        else:
            owned = connection.execute(
                "UPDATE hub.passkey SET prf_seen = true WHERE credential_id = %s AND user_id = %s"
                " AND removed_at IS NULL RETURNING credential_id",
                (credential_id, user_id),
            ).fetchone()
            if owned is None:
                raise HubError("forbidden")
            bundle_stage.settle(connection, user_id, slot, ct, now)
        connection.execute(
            "INSERT INTO hub.identity_bundle (user_id, slot, ct, updated_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (user_id, slot) DO UPDATE SET ct = EXCLUDED.ct, updated_at = EXCLUDED.updated_at",
            (user_id, slot, ct, now),
        )
        if credential_id is not None:
            append_audit(
                connection,
                AuditRow(
                    at=now,
                    actor_kind="user",
                    actor_id=user_id,
                    action="auth.passkey_bundle",
                    result="ok",
                    target_kind="passkey",
                    target_id=credential_reference(credential_id),
                ),
            )
    publish_rows(notices, context.pool)
    return {}


MODEL_FIELDS = ("model_id", "subagent_model_id")
"""The two models of a person's settings: the main agent's and the subagents' (ADR-1032), checked by one rule."""


def check_model(config: HubConfig, settings: Settings, stored: tuple[Any, ...] | None) -> None:
    """`model_id` and `subagent_model_id` must each be allowed for the access kind; for `auto` any listed model, the
    rule of a task's model (`agent_hub.models.allowed.check`, ADR-641 section 1). The refusal names the field:
    `400 params_invalid` at `/model_id` or `/subagent_model_id`. `stored` is the access kind and the two models of
    the person's row (None without one): a request that repeats a stored model chooses none, so it is taken after the
    model's end day as well (`ModelCatalog.retired`, every session passes over it) and every other setting can still be
    saved. With another access kind only a retired one is: whether the new kind allows any other model is checked."""
    catalog = config.model_catalog
    kept_access, *kept = stored or (None, None, None)
    for name, before in zip(MODEL_FIELDS, kept, strict=True):
        model = getattr(settings, name)
        if model is None:
            continue
        access = settings.model_access
        if model == before and (access == kept_access or catalog.retired(model)):
            continue
        if not (catalog.offered(model) if access == "auto" else model in catalog.allowed[access]):
            raise HubError("params_invalid", detail={"pointers": [f"/{name}"]})


def put_settings(context: HubContext, user_id: uuid.UUID, settings: Settings) -> dict[str, Any]:
    switches = context.config.features
    if settings.work_notifications is not None:
        preferences.check(settings.work_notifications, switches)
    now = context.clock()
    fallback = settings.fallback
    own, operator = (None, None) if fallback is None else (fallback.own_to_dfx, fallback.operator_to_platform)
    theme = settings.theme
    # the subagents' model: a body that names it sets or clears it, a body without it keeps the stored one (ADR-1032)
    subagents = "subagent_model_id" in settings.model_fields_set
    effects = Effects()
    with transaction(context.pool) as connection:
        before = connection.execute(
            "SELECT fallback_own_to_dfx, fallback_operator_to_platform, model_access, model_id, subagent_model_id"
            " FROM hub.user_settings WHERE user_id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        check_model(context.config, settings, None if before is None else tuple(before[2:]))
        row = connection.execute(
            "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at, fallback_own_to_dfx,"
            " fallback_operator_to_platform, theme, subagent_model_id)"
            " VALUES (%s, %s, %s, %s, %s, COALESCE(%s, false), COALESCE(%s, true), COALESCE(%s, %s), %s)"
            " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access,"
            " model_id = EXCLUDED.model_id, locale = EXCLUDED.locale, updated_at = EXCLUDED.updated_at,"
            " fallback_own_to_dfx = COALESCE(%s, hub.user_settings.fallback_own_to_dfx),"
            " fallback_operator_to_platform = COALESCE(%s, hub.user_settings.fallback_operator_to_platform),"
            " theme = COALESCE(%s, hub.user_settings.theme),"
            " subagent_model_id = CASE WHEN %s THEN EXCLUDED.subagent_model_id"
            " ELSE hub.user_settings.subagent_model_id END"
            " RETURNING model_access, model_id, locale, fallback_own_to_dfx, fallback_operator_to_platform, theme,"
            " subagent_model_id",
            (
                user_id,
                settings.model_access,
                settings.model_id,
                settings.locale,
                now,
                own,
                operator,
                theme,
                DEFAULT_THEME,
                settings.subagent_model_id,
                own,
                operator,
                theme,
                subagents,
            ),
        ).fetchone()
        body = settings_body(cast(tuple[Any, ...], row))
        if subagents:
            # the answer echoes the field the request named, also `null` for a cleared one
            body["subagent_model_id"] = cast(tuple[Any, ...], row)[6]
        # the named notification preferences are set, the others stay; a changed one is part of the audit row
        notified = preferences.put(connection, user_id, settings.work_notifications, switches)
        body |= notified.answer
        after = (body["fallback"]["own_to_dfx"], body["fallback"]["operator_to_platform"])
        former = (*DEFAULT_FALLBACK, DEFAULT_ACCESS, None) if before is None else tuple(before[:4])
        if former != (*after, body["model_access"], body["model_id"]):
            # the hub decides the model access of the owner's live sessions again (ADR-818 section 6), right after the
            # answer: the request keeps the open decision with its time (`agent_hub.models.pending`, ADR-1191)
            pending.owner(connection, effects, user_id, now)
        devices = (
            []
            if former[:2] == after
            else [
                uuid.UUID(str(found[0]))
                for found in connection.execute(
                    "SELECT DISTINCT device_id FROM hub.session WHERE owner_id = %s AND device_id IS NOT NULL"
                    " AND state NOT IN ('stopped', 'failed') ORDER BY device_id",
                    (user_id,),
                ).fetchall()
            ]
        )
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user_id,
                action="settings.put",
                result="ok",
                detail={
                    "model_access": body["model_access"],
                    "model_id": body["model_id"],
                    "locale": body["locale"],
                    **body["fallback"],
                    "theme": body["theme"],
                    # the subagents' model while one is set, and whenever the request named the field (ADR-1032)
                    **({"subagent_model_id": body["subagent_model_id"]} if "subagent_model_id" in body else {}),
                    **notified.audit,
                },
            ),
        )
    for device in devices:  # the runners deliver the new fallback with the owner's sessions (KOR-50)
        hint(device, "reconcile")
    effects.flush()
    return body


@router.get("/v1/me", auth="browser", right="user", read_resource="me")
async def get_me(context: Context, principal: CurrentPrincipal, passkeys: str | None = None) -> dict[str, Any]:
    first = None if passkeys is None else ordered.size(passkeys, "/passkeys")
    return await asyncio.to_thread(load_me, context, _user(principal), first)


def _passkeys(context: HubContext, user_id: uuid.UUID, window: paging.Window, asked: views.View) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return passkeys.page(connection, user_id, window, asked)


@router.get("/v1/me/passkeys", auth="browser", right="user", read_resource="me.passkeys")
async def get_passkeys(
    context: Context,
    principal: CurrentPrincipal,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    asked = views.view(sort)
    window = paging.page(before, limit, asked.key(passkeys.digest))
    return await asyncio.to_thread(_passkeys, context, _user(principal), window, asked)


@router.get("/v1/me/bundles/recovery", auth="browser", right="user", read_resource="me.bundles.recovery")
async def get_recovery_bundle(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(load_recovery_bundle, context, _user(principal))


@router.put("/v1/me/bundles/{slot}", auth="browser", right="user")
async def put_bundle_slot(slot: str, body: BundlePut, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    agent = principal if principal.kind == "agent" else None
    session_key = principal.key_id if principal.kind == "session" else None
    return await asyncio.to_thread(
        put_bundle, context, _user(principal), slot, body, agent=agent, session_key=session_key
    )


@router.post("/v1/me/recovery/begin", auth="browser", right="user")
async def begin_recovery_rotation(_body: Empty, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(recovery_code.begin, context, principal)


@router.put("/v1/me/settings", auth="browser", right="user")
async def put_user_settings(body: Settings, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(put_settings, context, _user(principal), body)
