"""U-HUB-models (KONZEPT E-65, ADR-641 sections 4 and 6): `GET /v1/orgs/{org}/models`, the one list of the models a
person may choose for a task - every model of the catalog with, per access, whether it offers the model now and why
not (`not_offered`, `no_access`, `quota_used_up` with the earliest known release of a window that counts for the
model's family) - and the models the provider withholds; and the state of a subscription for a model family."""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.agents import combinations, programs, relay, retirement
from agent_hub.crypto.encoding import b64u_encode, format_time, parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import AGENT_CODEX
from agent_hub.models import access, choice, limits, lists, quotas
from tests.platform.hub.conftest import TEST_MODEL_CATALOG
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import window

CATALOG = json.loads(TEST_MODEL_CATALOG.read_text(encoding="utf-8"))
CLAUDE = CATALOG["access"]["subscription"]["allowed"]
PLATFORM = CATALOG["access"]["platform"]["allowed"]
FLASH_1214 = "deepseek/deepseek-v4.1-flash-1214"
"""The further model of DFX access added on 2026-12-31."""
KINDS = ["subscription", "operator", "api_key", "platform"]
RELAYED = [item.model_id for items in programs.FAMILY_MODELS.values() for item in items if item.retires is None]
"""The models of the relayed families (ADR-1027) in the order of their table, without the ended ones."""
ENDED = [item.model_id for items in programs.FAMILY_MODELS.values() for item in items if item.retires is not None]
LISTED = [model for model in CATALOG["models"] if model not in [*RELAYED, *ENDED]]
"""The catalog's own models; a family's model stands in the catalog only with its prices (CTR-02 decision 31a)."""


@pytest.fixture(autouse=True)
def day(monkeypatch: pytest.MonkeyPatch) -> None:
    """A day between the end days of the catalog: `ENDED` ended, no model of the first program did."""
    monkeypatch.setattr(retirement, "today", lambda: "2026-12-29")


def _models(keys: Keys, actor: Any = None) -> Json:
    response = stored_models(keys.hub, actor or keys.bill.scene.writer, keys.org)
    assert response.status_code == 200, response.text
    found = dict(response.json())
    # the time of the computation is that of the stored row; the list itself is compared as before ADR-5092
    assert found.pop("computed_at") == format_time(keys.hub.clock())
    return found


def _access(found: Json, model: str) -> dict[str, tuple[bool, str | None, str | None]]:
    [entry] = [item for item in found["models"] if item["model_id"] == model]
    assert [item["kind"] for item in entry["access"]] == KINDS
    return {item["kind"]: (item["available"], item["reason"], item["until"]) for item in entry["access"]}


def _summary(found: Json, model: str) -> tuple[str, str | None, bool]:
    [entry] = [item for item in found["models"] if item["model_id"] == model]
    return entry["state"], entry["until"], entry["selectable"]


def _unpinned(found: Json, model: str) -> tuple[str, str | None, bool] | None:
    """The hub's result of `model` for a task without a pinned combination, None where it names none."""
    [entry] = [item for item in found["models"] if item["model_id"] == model]
    walks = entry.get("unpinned")
    return None if walks is None else (walks["state"], walks["until"], walks["selectable"])


def _record(keys: Keys, owner: str, kind: str) -> None:
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, 'user', %s, true)",
        uuid7(),
        owner,
        kind,
        secrets.token_bytes(28),
        secrets.token_bytes(64),
        now,
        now,
    )


def _quota(keys: Keys, owner: str, name: str, used: float, resets: datetime) -> None:
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, %s, %s, %s, NULL, %s, %s)",
        owner,
        name,
        used,
        resets,
        keys.hub.clock(),
        keys.device.id,
    )


def test_the_state_of_a_subscription_for_a_model_family() -> None:
    now = parse_time("2026-12-04T12:00:00.000Z")
    soon, later = format_time(now + timedelta(hours=1)), format_time(now + timedelta(days=2))
    assert [
        quotas.model_family(model) for model in ("claude-fable-5-2", "claude-opus-4-8", "deepseek/deepseek-v4-pro")
    ] == [
        "fable",
        "opus",
        None,
    ]
    assert [
        quotas.week_family(name) for name in ("weekly:Opus", "weekly:claude-sonnet-5", "weekly:other", "seven_day")
    ] == [
        "opus",
        "sonnet",
        None,
        None,
    ]
    opus_full = [window("five_hour", 10, soon), window("seven_day", 30, later), window("weekly:opus", 100, later)]
    # the week of Opus counts for Opus only, besides the whole windows
    assert quotas.subscription_state(opus_full, now, family="opus") == parse_time(later)
    assert quotas.subscription_state(opus_full, now, family="sonnet") is None
    assert quotas.subscription_state(opus_full, now) is None
    # for a model a used-up window without a known reset blocks for an unknown time
    assert quotas.subscription_state([window("weekly:Sonnet", 100, None)], now, family="sonnet") == now
    # the Fable switch is the family `fable`
    fable_full = [window("weekly:Fable", 100, later)]
    assert quotas.subscription_state(fable_full, now, fable=True) == quotas.subscription_state(
        fable_full, now, family="fable"
    )


@pytest.mark.parametrize(
    ("model", "family", "week", "other"),
    [
        ("claude-opus-5-6", "opus", "weekly:Opus", "weekly:Sonnet"),
        ("claude-sonnet-5-6", "sonnet", "weekly:Sonnet", "weekly:Opus"),
    ],
)
def test_the_two_5_6_models_count_for_the_week_of_their_family(model: str, family: str, week: str, other: str) -> None:
    """The models of 2026-12-22 belong to the families of their names, as the 5.5 models do: with the family derived
    from the model's ID (`quotas.model_family`), a used-up week of that family holds the model until the week resets,
    and a used-up week of another family does not (`quotas.subscription_state`)."""
    now = parse_time("2026-12-04T12:00:00.000Z")
    later = format_time(now + timedelta(days=2))
    derived = quotas.model_family(model)
    assert derived == family
    assert quotas.subscription_state([window(week, 100, later)], now, family=derived) == parse_time(later)
    assert quotas.subscription_state([window(other, 100, later)], now, family=derived) is None


def test_the_list_without_any_access(keys: Keys) -> None:
    found = _models(keys)
    assert found["default"] == {"model_access": "auto", "model_id": None}
    # the catalog's models in its order, then those of the relayed families (feature `multi_agent`, ADR-1027)
    assert [item["model_id"] for item in found["models"]] == LISTED + RELAYED
    assert found["withheld"] == [
        *(
            {"model_id": model, "label": entry["label"], "reason": entry["reason"]}
            for model, entry in CATALOG["withheld"].items()
        ),
        *({"model_id": model, "label": CATALOG["models"][model]["label"], "reason": "retired"} for model in ENDED),
    ]
    opus = next(item for item in found["models"] if item["model_id"] == "claude-opus-4-5")
    assert (opus["label"], opus["retires"], opus["available"]) == ("Claude Opus 4.5", "2027-01-22", False)
    assert opus["price_per_mtok"] == CATALOG["models"]["claude-opus-4-5"]["price_per_mtok"]
    assert (opus["context_window"], opus["max_output"]) == (1000000, 128000)
    assert _access(found, "claude-opus-4-8") == {
        "subscription": (False, "no_access", None),
        "operator": (False, "no_access", None),
        "api_key": (False, "no_access", None),
        "platform": (False, "not_offered", None),
    }
    # the hub's result for a picker: an access would offer it, the person has none
    assert _summary(found, "claude-opus-4-8") == ("no_access", None, False)
    assert _access(found, PLATFORM[0]) == {
        "subscription": (False, "not_offered", None),
        "operator": (False, "not_offered", None),
        "api_key": (False, "not_offered", None),
        "platform": (False, "no_access", None),
    }
    assert keys.bill.scene.stranger.browser.get(f"/v1/orgs/{keys.org}/models").status_code == 404
    assert keys.bill.scene.writer.browser.get(f"/v1/orgs/{new_id()}/models").status_code == 404
    assert audit_rows(keys.bill.meter.desk, "read.org.models")


def test_every_model_names_its_family_and_the_relayed_families_models_follow(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1027 (feature `multi_agent` on, the test hub's state): every model names its `provider_family` - a catalog
    model `claude` when a Claude access may serve it, else `openrouter` -, and the models of the further programs'
    families come from their one table (`programs.FAMILY_MODELS`) with the family's context window and the caller's
    own records of the family as their accesses: for `openai` its API key and subscription under `CK` like the first
    program's (the owner decision of 2026-12-14), for the relayed `google` only its API key sealed to the central
    executor. On a day before the first of them ended."""
    monkeypatch.setattr(retirement, "today", lambda: "2026-06-01")
    found = _models(keys)
    families = {item["model_id"]: item["provider_family"] for item in found["models"]}
    assert families == {
        **{model: "claude" if model in CLAUDE else "openrouter" for model in LISTED},
        **{item.model_id: family for family, items in programs.FAMILY_MODELS.items() for item in items},
    }
    assert "openrouter" in families.values()  # the test catalog has a model of DFX access only
    windows = {item.model_id: item.context_window for items in programs.FAMILY_MODELS.values() for item in items}
    for family, items in programs.FAMILY_MODELS.items():
        for listed in items:
            model = listed.model_id
            [entry] = [item for item in found["models"] if item["model_id"] == model]
            # the catalog's name, end date, output limit and list prices, the same as for a model of the first program;
            # for a model it does not name (the third program's) the ID and null
            priced = CATALOG["models"].get(model)
            named = priced or {}
            assert (entry["label"], entry["context_window"]) == (named.get("label", model), windows[model])
            assert (entry["retires"], entry["max_output"]) == (named.get("retires"), named.get("max_output"))
            assert priced is None or (entry["label"] != model and entry["max_output"] is not None)
            assert (priced is not None) is (family == "openai")
            assert entry["price_per_mtok"] == (None if priced is None else priced["price_per_mtok"])
            assert priced is None or priced["context_window"] == windows[model]
            # an access whose provider does not run the model is not offered (`programs.FamilyModel.kinds`): a model of
            # the API key only has no subscription, neither the caller's own nor the operator's
            runs = family == "openai" and combinations.SUBSCRIPTION in listed.kinds
            subscription = "no_access" if runs else "not_offered"
            assert _access(found, model) == {
                "subscription": (False, subscription, None),
                "operator": (False, subscription, None),
                "api_key": (False, "no_access" if combinations.API_KEY in listed.kinds else "not_offered", None),
                "platform": (False, "not_offered", None),
            }
            assert _summary(found, model) == ("no_access", None, False)
    asked: list[tuple[str, str]] = []

    def usable(_connection: Any, owner: Any, combination: Any, _root_key: bytes) -> bool:
        asked.append((str(owner), combination.family))
        return str(combination.family) == "google"

    monkeypatch.setattr(relay, "has_record", usable)
    writer = str(keys.bill.scene.writer.id)
    _record(keys, writer, "openai_subscription")
    found = _models(keys)
    # the relayed family: the caller's own record of exactly its API key (`relay.has_record`), asked once; the second
    # program's family: its own records under `CK`, never the central store
    assert asked == [(writer, "google")]
    for family, items in programs.FAMILY_MODELS.items():
        for item in items:
            access = _access(found, item.model_id)
            if family == "google":
                assert _summary(found, item.model_id) == ("available", None, True)
                assert (access["api_key"], access["subscription"]) == ((True, None, None), (False, "not_offered", None))
            elif combinations.SUBSCRIPTION in item.kinds:
                assert _summary(found, item.model_id) == ("available", None, True)
                assert (access["api_key"], access["subscription"]) == ((False, "no_access", None), (True, None, None))
            else:
                # a model of the API key only: the caller's subscription does not offer it
                assert _summary(found, item.model_id) == ("no_access", None, False)
                assert (access["api_key"], access["subscription"]) == (
                    (False, "no_access", None),
                    (False, "not_offered", None),
                )


def test_a_member_without_an_own_record_may_choose_the_organizations_subscription_of_the_second_program(
    keys: Keys,
) -> None:
    """ADR-1882 as amended on 2026-12-21: the organization's subscription of the second program serves every session of
    the organization, so a member without an own record of the family sees its models selectable on the organization's
    pool (`choice._family_pool` with `access.org_record`); the API key stays the member's own. Another organization's
    record makes nothing selectable here."""
    from tests.platform.hub.models.test_access import org_credential  # noqa: PLC0415 - that module imports this one

    model = next(item.model_id for item in programs.FAMILY_MODELS["openai"])
    other = new_id()
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, '')",
        other,
        new_id(),
        keys.bill.scene.writer.id,
        now,
    )
    for owner in (other, keys.org):
        org_credential(keys, owner, "openai_subscription", primary=True)
        found = _models(keys)
        if owner == other:
            assert _summary(found, model) == ("no_access", None, False)
    assert _summary(found, model) == ("available", None, True)
    held = _access(found, model)
    assert held["operator"] == (True, None, None)
    assert (held["subscription"], held["api_key"]) == ((False, "no_access", None), (False, "no_access", None))


@pytest.mark.parametrize("kind", ["claude_subscription", "openai_subscription"])
def test_an_own_login_of_an_account_the_organization_holds_offers_nothing_of_its_own(keys: Keys, kind: str) -> None:
    """The rule of the walk in the picker, for either program (`opening.yields_in`): such a login is no own access.
    It offers nothing itself, and the organization's subscription of the account is offered without the setting to
    cross; one of another account keeps the organization's away, and so does one of its account while a device that runs
    sessions opens the own login but not the organization's (the scene's other device holds no key of it)."""
    from tests.platform.hub.models.test_access import _account, org_further  # noqa: PLC0415 - as above

    keys.execute("UPDATE hub.device SET features = features || %s::text[]", [AGENT_CODEX])
    second = kind == "openai_subscription"
    listed = [item.model_id for item in programs.FAMILY_MODELS["openai"] if combinations.SUBSCRIPTION in item.kinds]
    model = listed[0] if second else "claude-opus-4-8"
    writer, admin = str(keys.bill.scene.writer.id), keys.bill.scene.admin
    _record(keys, writer, kind)
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, kind)
    held = org_further(keys, admin, 20, kind, primary=second)
    offered = _access(_models(keys), model)
    own_stays = (True, None, None), (False, "dfx_setting", None)
    assert (offered["subscription"], offered["operator"]) == own_stays
    _account(keys, own, held)
    offered = _access(_models(keys), model)
    assert (offered["subscription"], offered["operator"]) == own_stays
    keys.execute(
        "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s AND unassigned_seq IS NULL",
        keys.issuer.id,
    )
    offered = _access(_models(keys), model)
    assert (offered["subscription"], offered["operator"]) == ((False, "no_access", None), (True, None, None))


def test_off_the_list_is_the_catalogs_without_families(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1027 section 8: while the feature `multi_agent` is off no model names a family and no model of a relayed
    family is listed - the answer is the one before ADR-1027. (The job asks the hub's switches for the feature by
    its name; a name no switch knows is off - the fixtures of this package build their hub without the `switches`
    fixture that `switched_off` replaces.)"""
    monkeypatch.setattr(lists, "MULTI_AGENT", "multi_agent_switched_off")
    found = _models(keys)
    assert [item["model_id"] for item in found["models"]] == LISTED
    assert all("provider_family" not in item for item in found["models"])


def test_own_accesses_and_the_week_of_a_model(keys: Keys) -> None:
    writer = keys.bill.scene.writer
    now = keys.hub.clock()
    soon, later = now + timedelta(hours=1), now + timedelta(days=2)
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'auto', 'claude-opus-5-5', 'en', now())",
        writer.id,
    )
    _record(keys, writer.id, "claude_subscription")
    _record(keys, writer.id, "anthropic_api_key")
    _quota(keys, writer.id, "five_hour", 20, soon)
    _quota(keys, writer.id, "seven_day", 40, later)
    _quota(keys, writer.id, "weekly:Fable", 100, later)
    _quota(keys, writer.id, "weekly:opus", 100, soon)
    found = _models(keys)
    assert found["default"] == {"model_access": "auto", "model_id": "claude-opus-5-5"}
    fable = _access(found, "claude-fable-5-2")
    assert fable["subscription"] == (False, "quota_used_up", format_time(later))
    assert fable["api_key"] == (True, None, None)
    assert _access(found, "claude-opus-4-8")["subscription"] == (False, "quota_used_up", format_time(soon))
    assert _access(found, "claude-sonnet-5-5")["subscription"] == (True, None, None)
    assert all(item["available"] for item in found["models"] if item["model_id"] in CLAUDE)
    assert not any(item["available"] for item in found["models"] if item["model_id"] in PLATFORM)
    # a used-up week of the model without a known reset: used up for an unknown time
    keys.execute("UPDATE hub.quota_snapshot SET resets_at = %s WHERE \"window\" = 'weekly:Fable'", now - timedelta(1))
    keys.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, false, %s, %s)",
        writer.id,
        now,
        keys.device.id,
        now,
    )
    limited = _access(_models(keys), "claude-sonnet-5-5")["subscription"]
    assert limited == (False, "quota_used_up", None)  # the latest limit without a release


def test_a_stale_row_of_another_device_does_not_count(keys: Keys) -> None:
    """The own subscription is judged over the reading "My subscriptions" shows - the newest measuring device's
    windows -, never over a stale row another device reported earlier."""
    writer = keys.bill.scene.writer
    now = keys.hub.clock()
    _record(keys, writer.id, "claude_subscription")
    _quota(keys, writer.id, "five_hour", 20, now + timedelta(hours=1))
    _quota(keys, writer.id, "seven_day", 40, now + timedelta(days=2))
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'weekly:Fable', 100, %s, NULL, %s, %s)",
        writer.id,
        now + timedelta(days=3),
        now - timedelta(hours=1),
        keys.issuer.id,
    )
    assert _access(_models(keys), "claude-fable-5-2")["subscription"] == (True, None, None)


def _further(keys: Keys, owner: str, *, orgs: list[str], pool: bool, windows: list[Json] | None, read: bool) -> str:
    """A further subscription of `owner`, signed by them, with its mirrored `use` and, with `read`, a reading
    (`windows` None: unreadable); its record ID."""
    from tests.platform.hub.models.test_access import _sealed  # noqa: PLC0415 - that module imports this one

    record, now = uuid7(), keys.hub.clock()
    header, ct, sig = _sealed(keys, record, owner)
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, %s, %s, %s, %s, 'user', %s, false)",
        record,
        owner,
        header,
        ct,
        sig,
        now,
        now,
    )
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, %s)",
        record,
        owner,
        pool,
        json.dumps(orgs),
        now,
    )
    if read:
        keys.execute(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            record,
            owner,
            None if windows is None else json.dumps(windows),
            windows is None,
            now,
            keys.device.id,
        )
    return record


def _held(keys: Keys, access_key: str, kind: str, until: datetime | None = None) -> None:
    """A limit the hub keeps for the access `access_key` since a second (`hub.access_limit`)."""
    _task, session = keys.bill.scene.start_session(None)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, org_id, session_id, created_at, at, until, device_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(),
        access_key,
        kind,
        keys.org,
        session,
        keys.hub.clock(),
        keys.hub.clock() - timedelta(seconds=1),
        until,
        keys.issuer.id,
    )


def test_subscriptions_shared_with_the_organization_count(keys: Keys) -> None:
    """ADR-090 section 3: the runner's pool also serves an organization with subscriptions shared with it (`use.orgs`),
    and with those shared with the operator's pool (`use.pool`) while the organization is granted the pool. The list
    counts them under `operator`, with their own readings."""
    writer, reader = keys.bill.scene.writer, keys.bill.scene.reader
    later = keys.hub.clock() + timedelta(days=2)
    # shared with the operator's pool only: nothing while the organization is not granted
    _further(keys, reader.id, orgs=[], pool=True, windows=[], read=True)
    assert _access(_models(keys), "claude-opus-4-8")["operator"] == (False, "no_access", None)
    # shared with the organization, its week of Fable used up: Opus is offered, Fable waits for the reset
    fable_full = [window("weekly:Fable", 100, format_time(later))]
    _further(keys, writer.id, orgs=[keys.org], pool=False, windows=fable_full, read=True)
    found = _models(keys)
    assert _access(found, "claude-opus-4-8")["operator"] == (True, None, None)
    assert _access(found, "claude-fable-5-2")["operator"] == (False, "quota_used_up", format_time(later))
    # another one shared with the organization, never read and one unreadable: both count as usable
    _further(keys, reader.id, orgs=[keys.org], pool=False, windows=None, read=False)
    assert _access(_models(keys), "claude-fable-5-2")["operator"] == (True, None, None)
    _further(keys, reader.id, orgs=[keys.org], pool=False, windows=None, read=True)
    assert _access(_models(keys), "claude-fable-5-2")["operator"] == (True, None, None)
    # granted: the shared subscriptions make up the pool
    _grant_operator_subscriptions(keys)
    assert _access(_models(keys), "claude-opus-4-8")["operator"] == (True, None, None)


def test_a_subscription_shared_with_the_operators_pool_counts_once_granted(keys: Keys) -> None:
    """ADR-788: the picker follows the one rule of the list and the placement - the pool flag counts only while the
    organization is granted the pool and the owner holds the platform role `operator`."""
    later = keys.hub.clock() + timedelta(days=2)
    used_up = [window("weekly:Fable", 100, format_time(later))]
    reader = keys.bill.scene.reader.id
    _further(keys, reader, orgs=[], pool=True, windows=used_up, read=True)
    assert _access(_models(keys), "claude-fable-5-2")["operator"] == (False, "no_access", None)
    # granted, but the owner is no operator: the list never shows it, so it is no entry of the pool here either
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=True)
    insert_platform_entries(keys.hub.pool, log.entries, keys.hub.clock())
    assert _access(_models(keys), "claude-fable-5-2")["operator"] == (False, "no_access", None)
    # a snapshot of token files an earlier hub kept offers nothing either (ADR-538, amended 2026-12-27)
    keys.bill.platform(keys.issuer)
    keys.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s, %s)",
        keys.issuer.id,
        keys.hub.clock(),
        json.dumps([_subscription("max-01", "usable")]),
        keys.hub.clock(),
    )
    assert _access(_models(keys), "claude-fable-5-2")["operator"] == (False, "no_access", None)
    # the owner holds the role: its used-up week of Fable counts
    log.add("role_grant", subject=reader, role="operator")
    insert_platform_entries(keys.hub.pool, log.entries[2:], keys.hub.clock(), first=2)
    assert _access(_models(keys), "claude-fable-5-2")["operator"] == (False, "quota_used_up", format_time(later))
    assert _access(_models(keys), "claude-opus-4-8")["operator"] == (True, None, None)


def test_the_dfx_subscriptions_and_dfx_access(keys: Keys) -> None:
    now = keys.hub.clock()
    soon, later = now + timedelta(hours=1), now + timedelta(days=2)
    operator = keys.bill.scene.reader.id
    keys.bill.platform(keys.issuer)

    def pooled(*windows: Json) -> str:
        return _further(keys, operator, orgs=[], pool=True, windows=list(windows), read=bool(windows))

    fable_full = pooled(window("weekly:Fable", 100, format_time(later)))
    limited, blocked = pooled(), pooled()
    _held(keys, limited, "exhausted", soon)
    _held(keys, blocked, "blocked")
    assert _access(_models(keys), "claude-opus-4-8")["operator"] == (False, "no_access", None)  # not granted
    _grant_operator_subscriptions(keys, operator)
    keys.online(keys.issuer)
    found = _models(keys)
    assert _access(found, "claude-opus-4-8")["operator"] == (True, None, None)
    assert _access(found, "claude-fable-5-2")["operator"] == (False, "quota_used_up", format_time(soon))
    assert _summary(found, "claude-fable-5-2") == ("quota_used_up", format_time(soon), True)
    assert _summary(found, "claude-opus-4-8") == ("available", None, True)
    assert _access(found, PLATFORM[0])["platform"] == (True, None, None)
    # (the relayed families' models need the caller's own record of the family, ADR-1027: not offered here)
    unavailable = [item["model_id"] for item in found["models"] if not item["available"] and item["model_id"] in LISTED]
    # the week of Fable used up on the first, the second used up, the third blocked: no Fable model is offered
    assert unavailable == [model for model in CATALOG["models"] if "fable" in model]
    # every one used up for an unknown time, or blocked: no time is named, or no access at all
    withdraw = "DELETE FROM hub.subscription_use WHERE credential_id = ANY(%s::uuid[])"
    keys.execute(withdraw, [fable_full, limited])
    unknown = pooled(window("seven_day", 100, None))
    assert _access(_models(keys), "claude-sonnet-5")["operator"] == (False, "quota_used_up", None)
    assert _summary(_models(keys), "claude-sonnet-5") == ("quota_used_up", None, True)
    keys.execute(withdraw, [unknown])
    assert _access(_models(keys), "claude-sonnet-5")["operator"] == (False, "no_access", None)


def test_a_deferred_subscription_is_used_up_until_its_deferral_ends() -> None:
    """`_operator`: a deferred one offers no choice for a new session, and a task on a model waits on it - until the
    release of a window it has used up for the model, else until its deferral ends -, as the hub's decision orders it
    (`access.pool`, ADR-818 section 3: a start whose candidates are all deferred waits)."""
    now = parse_time("2026-12-07T12:00:00.000Z")
    soon, later = format_time(now + timedelta(hours=1)), format_time(now + timedelta(days=2))
    ends = format_time(now + timedelta(seconds=120))

    def entry(state: str, *windows: Json, until: str | None = None) -> Json:
        return {"state": state, "windows": list(windows), "until": until}

    def operator(entries: list[Json], model: str) -> tuple[bool, str | None, str | None]:
        found = choice._operator(entries, model, now)
        assert found["kind"] == "operator"
        return found["available"], found["reason"], found["until"]

    # the windows of a deferred one count as those of a usable one: the later release of the used-up ones
    opus_full = entry("deferred", window("five_hour", 100, soon), window("weekly:Opus", 100, later))
    assert operator([opus_full], "claude-opus-4-8") == (False, "quota_used_up", later)
    assert operator([opus_full], "claude-sonnet-5") == (False, "quota_used_up", soon)
    assert operator([entry("deferred", window("weekly:Opus", 100, None))], "claude-opus-4-8") == (
        False,
        "quota_used_up",
        None,
    )
    # nothing of it is used up: the end of the deferral - without one the longest it lasts
    free = window("weekly:Opus", 40, later)
    assert operator([entry("deferred", free, until=ends)], "claude-opus-4-8") == (False, "quota_used_up", ends)
    assert operator([entry("deferred", free)], "claude-opus-4-8") == (
        False,
        "quota_used_up",
        format_time(now + limits.DEFER),
    )
    assert access.deferral(entry("deferred", until=ends), now) == parse_time(ends)
    # a usable one besides it offers the model; a blocked one offers nothing, and neither does an empty pool
    assert operator([opus_full, entry("usable")], "claude-opus-4-8") == (True, None, None)
    assert operator([entry("blocked")], "claude-opus-4-8") == (False, "no_access", None)
    assert operator([], "claude-opus-4-8") == (False, "no_access", None)


def test_the_result_for_a_picker() -> None:
    """`_summary`: available before used up, the earliest known release, no access before not offered (KONZEPT E-58:
    the hub names it, the clients compute none of it)."""
    early, late = "2026-12-07T10:00:00.000Z", "2026-12-08T10:00:00.000Z"

    def entry(available: bool, reason: str | None = None, until: str | None = None) -> Json:
        return {"kind": "x", "available": available, "reason": reason, "until": until}

    assert choice._summary([entry(False, "quota_used_up", early), entry(True)]) == ("available", None)
    used = [entry(False, "quota_used_up", late), entry(False, "quota_used_up", early), entry(False, "no_access")]
    assert choice._summary(used) == ("quota_used_up", early)
    assert choice._summary([entry(False, "quota_used_up"), entry(False, "not_offered")]) == ("quota_used_up", None)
    assert choice._summary([entry(False, "not_offered"), entry(False, "no_access")]) == ("no_access", None)
    assert choice._summary([entry(False, "no_access"), entry(False, "not_preferred")]) == ("not_preferred", None)
    assert choice._summary([entry(False, "not_offered")]) == ("not_offered", None)


def test_the_access_preference_decides_which_accesses_offer_a_model(keys: Keys) -> None:
    """A task walks only the accesses of its owner's preference (the runner's `selection.order` and `access.plan`): an
    access outside it that would offer the model is `not_preferred`, and a model only such an access offers is not
    selectable (its start would fail `model_access_unavailable`)."""
    writer = keys.bill.scene.writer
    later = keys.hub.clock() + timedelta(days=2)
    _record(keys, writer.id, "claude_subscription")
    _record(keys, writer.id, "anthropic_api_key")
    _quota(keys, writer.id, "weekly:Fable", 100, later)

    def prefer(access: str) -> Json:
        keys.execute(
            "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
            " VALUES (%s, %s, NULL, 'en', now())"
            " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access",
            writer.id,
            access,
        )
        return _models(keys)

    found = prefer("api_key")
    assert _access(found, "claude-opus-4-8")["subscription"] == (False, "not_preferred", None)
    assert _access(found, "claude-opus-4-8")["api_key"] == (True, None, None)
    assert _summary(found, "claude-opus-4-8") == ("available", None, True)
    found = prefer("subscription")
    # the own subscription serves Opus; the API key is outside the preference
    assert _access(found, "claude-opus-4-8")["api_key"] == (False, "not_preferred", None)
    assert _summary(found, "claude-opus-4-8") == ("available", None, True)
    # the week of Fable is used up on the own subscription: it waits, the API key does not help
    assert _summary(found, "claude-fable-5-2") == ("quota_used_up", format_time(later), True)
    found = prefer("platform")
    # only DFX access over OpenRouter, which no organization of this test has: the own accesses are barred
    assert _access(found, "claude-opus-4-8")["subscription"] == (False, "not_preferred", None)
    assert _summary(found, "claude-opus-4-8") == ("not_preferred", None, False)
    assert _summary(found, PLATFORM[0]) == ("no_access", None, False)


def test_an_own_access_bars_the_dfx_accesses_without_the_fallback_setting(keys: Keys) -> None:
    """The runner's crossing rules (ADR-081 section 1): while the caller has an own access the preference walks, the
    pool and DFX access serve a Claude model only with `fallback_own_to_dfx`. A model of DFX access only (family
    `openrouter`) keeps its result for a picker while the hub pins tasks (`multi_agent`): choosing it pins a new task
    to DFX access (`pinning.of_model`), so it stays selectable for a caller with an own access and without that
    setting. Its entry `platform` still names the setting, which a task without a pin walks."""
    writer = keys.bill.scene.writer
    keys.bill.platform(keys.issuer)
    operator = keys.bill.scene.reader.id
    _further(keys, operator, orgs=[], pool=True, windows=[], read=True)
    _grant_operator_subscriptions(keys, operator)
    keys.online(keys.issuer)
    found = _models(keys)
    # no own access: the pool and DFX access serve
    assert _summary(found, PLATFORM[0]) == ("available", None, True)
    assert _access(found, "claude-opus-4-8")["operator"] == (True, None, None)
    _record(keys, writer.id, "anthropic_api_key")
    found = _models(keys)
    for model in PLATFORM:  # every model of DFX access only, the further one of 2026-12-31 included
        assert _access(found, model)["platform"] == (False, "dfx_setting", None)
        assert _summary(found, model) == ("available", None, True)
        # a task without a pin walks the settings: the hub names its result apart
        assert _unpinned(found, model) == ("dfx_setting", None, False)
    assert FLASH_1214 in PLATFORM
    assert _unpinned(found, "claude-opus-4-8") is None  # only a model of DFX access alone has two results
    assert _access(found, "claude-opus-4-8")["operator"] == (False, "dfx_setting", None)
    assert _summary(found, "claude-opus-4-8") == ("available", None, True)  # the own API key serves it
    # a preference for the own accesses bars it no more than the crossing rules do
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'api_key', NULL, 'en', now())",
        writer.id,
    )
    found = _models(keys)
    assert _access(found, FLASH_1214)["platform"] == (False, "not_preferred", None)
    assert _summary(found, FLASH_1214) == ("available", None, True)
    assert _unpinned(found, FLASH_1214) == ("not_preferred", None, False)
    keys.execute("DELETE FROM hub.user_settings WHERE user_id = %s", writer.id)
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at, fallback_own_to_dfx)"
        " VALUES (%s, 'auto', NULL, 'en', now(), true)",
        writer.id,
    )
    found = _models(keys)
    assert _access(found, PLATFORM[0])["platform"] == (True, None, None)
    assert _summary(found, PLATFORM[0]) == ("available", None, True)
    assert _unpinned(found, PLATFORM[0]) == ("available", None, True)
    assert _access(found, "claude-opus-4-8")["operator"] == (True, None, None)


def test_off_a_model_of_dfx_access_only_is_judged_by_the_settings_as_before(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the feature `multi_agent` is off no task is pinned, so a task with a model of DFX access only walks its
    owner's preference and crossing rules: the list says `dfx_setting` and `not_preferred` for it as before ADR-1027."""
    monkeypatch.setattr(lists, "MULTI_AGENT", "multi_agent_switched_off")
    writer = keys.bill.scene.writer
    keys.bill.platform(keys.issuer)
    keys.online(keys.issuer)
    assert _summary(_models(keys), FLASH_1214) == ("available", None, True)
    _record(keys, writer.id, "anthropic_api_key")
    found = _models(keys)
    assert _access(found, FLASH_1214)["platform"] == (False, "dfx_setting", None)
    assert _summary(found, FLASH_1214) == ("dfx_setting", None, False)
    assert _unpinned(found, FLASH_1214) is None  # one result: nothing is pinned
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'api_key', NULL, 'en', now())",
        writer.id,
    )
    assert _summary(_models(keys), FLASH_1214) == ("not_preferred", None, False)


def test_a_refused_own_subscription_offers_the_free_pool_but_no_paid_dfx_access(keys: Keys) -> None:
    """ADR-818 amendment 2026-12-16, as the decision: the own subscription refused by its provider offers nothing, the
    organization's free subscriptions serve without the fallback setting - and the paid DFX access stays
    `dfx_setting` for a Claude model until the owner allows it. (No Claude model runs on DFX access in the test
    catalog, so the rule shows in `_crossing` itself, `test_the_crossing_rules_of_the_list`; a model of DFX access only
    is the person's explicit choice of that access for a new task and stays selectable, while its entry names the
    setting.)"""
    writer = keys.bill.scene.writer
    keys.bill.platform(keys.issuer)
    operator = keys.bill.scene.reader.id
    _further(keys, operator, orgs=[], pool=True, windows=[], read=True)
    _grant_operator_subscriptions(keys, operator)
    keys.online(keys.issuer)
    _record(keys, writer.id, "claude_subscription")
    _held(keys, limits.own_key(writer.id), "blocked")
    found = _models(keys)
    assert _access(found, "claude-opus-4-8")["subscription"] == (False, "no_access", None)
    assert _access(found, "claude-opus-4-8")["operator"] == (True, None, None)
    assert _access(found, PLATFORM[0])["platform"] == (False, "dfx_setting", None)
    assert _summary(found, PLATFORM[0]) == ("available", None, True)
    # with the opt-in of the owner the entry serves as well
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at, fallback_own_to_dfx)"
        " VALUES (%s, 'auto', NULL, 'en', now(), true)",
        writer.id,
    )
    assert _summary(_models(keys), PLATFORM[0]) == ("available", None, True)


def test_the_crossing_rules_of_the_list() -> None:
    """`_crossing`: an own access the preference walks bars the DFX accesses without `own_to_dfx`; a used-up pool bars
    `platform` without `operator_to_platform`; an access that offers nothing keeps its reason."""
    late = "2026-12-08T10:00:00.000Z"

    def entry(kind: str, available: bool, reason: str | None = None, until: str | None = None) -> Json:
        return {"kind": kind, "available": available, "reason": reason, "until": until}

    found = [
        entry("subscription", False, "quota_used_up", late),
        entry("operator", True),
        entry("api_key", False, "no_access"),
        entry("platform", False, "not_offered"),
    ]
    walked = choice.PREFERRED["auto"]
    own = {"subscription": True, "api_key": False, "own_to_dfx": False, "operator_to_platform": True}
    reasons = [item["reason"] for item in choice._crossing(found, walked, own)]
    assert reasons == ["quota_used_up", "dfx_setting", "no_access", "not_offered"]
    assert choice._crossing(found, walked, {**own, "own_to_dfx": True}) == found
    # the own subscription outside the preference does not count
    assert choice._crossing(found, choice.PREFERRED["platform"], own) == found
    pool = [
        entry("subscription", False, "no_access"),
        entry("operator", False, "quota_used_up", late),
        entry("api_key", False, "no_access"),
        entry("platform", True),
    ]
    none = {"subscription": False, "api_key": False, "own_to_dfx": False, "operator_to_platform": False}
    assert [item["reason"] for item in choice._crossing(pool, walked, none)][3] == "dfx_setting"
    assert choice._crossing(pool, walked, {**none, "operator_to_platform": True}) == pool
    assert choice._summary(choice._crossing(pool, walked, none)) == ("quota_used_up", late)
