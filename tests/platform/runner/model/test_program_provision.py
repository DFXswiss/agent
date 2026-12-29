"""U-RUN-model: the direct path of the second agent program (owner decision of 2026-12-14, ADR-1027 and ADR-538 as
amended): the family `openai` is provisioned like the first program's own records (`model.provision`,
`model.access.own_body`, `model.ordered._program_own`). Every body is validated against
`contracts/guest/session-credential.request.json`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.config import PROGRAM_API_UPSTREAM, PROGRAM_SUBSCRIPTION_UPSTREAM
from agent_runner.credentials import cache
from agent_runner.model import access, ordered, orders, provision, selection, served
from agent_runner.model.selection import load_catalog
from agent_runner.sessions import records as session_records
from agent_runner.sessions.desired import Desired, Program
from agent_runner.vm import records as vm_records

from .kit import model_env

REPO = Path(__file__).resolve().parents[4]
SCHEMA = "guest/session-credential.request.json"
KEY = "test-not-a-real-program-key"
TOKEN = "test-not-a-real-access-token"
ACCOUNT = "test-account-1"
OWNER = "01930001-0000-7000-8000-0000000000aa"
MODELS = (("gpt-5.2-codex", 400_000),)


def schemas() -> SchemaSet:
    return SchemaSet(REPO / "contracts")


def program() -> Program:
    return Program(model_id="gpt-5.2-codex", models_allowed=MODELS, permitted_kinds=(), disabled_tools=())


def desired(agent_program: str | None = "codex-app-server", with_program: bool = True) -> Desired:
    return Desired(
        session_id="01930001-0000-7000-8000-0000000000s1",
        task_id="01930001-0000-7000-8000-0000000000t1",
        org_id="01930001-0000-7000-8000-0000000000o1",
        wg_id="01930001-0000-7000-8000-0000000000w1",
        state="requested",
        parent_session_id=None,
        depth=0,
        owner_id=OWNER,
        model_access_pref="auto",
        model_id_pref=None,
        agent_program=agent_program,
        program=program() if with_program else None,
        vm_cpus=None,
    )


def test_the_families_of_the_programs() -> None:
    assert provision.family_of(None) == provision.CLAUDE
    assert provision.family_of("claude-code") == provision.CLAUDE
    assert provision.family_of("codex-app-server") == provision.OPENAI
    assert provision.family_of("antigravity-cli") is None  # relay-only: no direct path
    assert provision.credential_kind(provision.OPENAI, "api_key") == "openai_api_key"
    assert provision.credential_kind(provision.OPENAI, "subscription") == "openai_subscription"
    assert provision.credential_kind(provision.CLAUDE, "subscription") == "claude_subscription"
    assert provision.family_of_kind("openai_subscription") == (provision.OPENAI, "subscription")
    assert provision.family_of_kind("anthropic_api_key") == (provision.CLAUDE, "api_key")
    assert provision.family_of_kind("github") is None
    assert frozenset({"api_key", "subscription"}) == provision.ACCESS_KINDS


def test_the_api_key_body_of_the_family_matches_the_contract() -> None:
    body = provision.owner_credential(
        kind="api_key",
        secret=KEY,
        upstream=PROGRAM_API_UPSTREAM + "/",
        catalog=load_catalog(None),
        family=provision.OPENAI,
        models=program().models(),
    )
    assert schemas().errors(SCHEMA, body) == []
    assert body["upstream_base_url"] == "https://api.openai.com"
    # the family's key is a Bearer token, never `x-api-key` (the first program's header)
    assert (body["auth_header"], body["auth_value"]) == ("authorization", "Bearer " + KEY)
    assert body["wire"] == "openai-responses"
    assert body["extra_headers"] == []
    assert body["models_allowed"] == [{"model_id": "gpt-5.2-codex", "context_window": 400_000}]


def test_the_subscription_body_of_the_family_carries_the_account() -> None:
    body = provision.owner_credential(
        kind="subscription",
        secret=TOKEN,
        upstream=PROGRAM_SUBSCRIPTION_UPSTREAM,
        catalog=load_catalog(None),
        family=provision.OPENAI,
        models=program().models(),
        account=ACCOUNT,
    )
    assert schemas().errors(SCHEMA, body) == []
    assert body["upstream_base_url"] == "https://chatgpt.com/backend-api/codex"
    assert (body["auth_header"], body["auth_value"]) == ("authorization", "Bearer " + TOKEN)
    assert body["extra_headers"] == [{"name": "chatgpt-account-id", "value": ACCOUNT}]
    assert body["wire"] == "openai-responses"


def test_the_first_programs_bodies_name_no_wire() -> None:
    catalog = load_catalog(None)
    for kind in ("api_key", "subscription"):
        body = provision.owner_credential(kind=kind, secret=KEY, upstream="https://x.example", catalog=catalog)
        assert "wire" not in body
    first = provision.owner_credential(kind="api_key", secret=KEY, upstream="https://x.example", catalog=catalog)
    assert first["auth_header"] == "x-api-key"
    with pytest.raises(ValueError, match="google"):
        provision.owner_credential(kind="api_key", secret=KEY, upstream="https://x", catalog=catalog, family="google")


@pytest.mark.parametrize("kind", ["api_key", "subscription"])
def test_a_withdrawn_body_of_the_family_names_its_wire_and_no_secret(kind: str) -> None:
    body = provision.withdrawn_credential(kind=kind, upstream="http://127.0.0.1:9/", family=provision.OPENAI)
    assert schemas().errors(SCHEMA, body) == []
    assert body["wire"] == "openai-responses"  # the guest takes it: the key leaves the gateway at once
    assert body["models_allowed"] == []
    assert KEY not in str(body)
    assert TOKEN not in str(body)
    assert "withdrawn" in body["auth_value"]


def test_the_secret_and_account_of_the_family_records() -> None:
    login = {"token": TOKEN, "refresh_token": "r", "account_id": ACCOUNT, "kind": "oauth_login"}
    assert provision.owner_secret("openai_subscription", login) == TOKEN
    assert provision.owner_account("openai_subscription", login) == ACCOUNT
    # a login without its account cannot be sent: no secret, the record counts as unusable
    assert provision.owner_secret("openai_subscription", {"token": TOKEN}) is None
    assert provision.owner_account("openai_subscription", {"account_id": "bad account"}) is None
    assert provision.owner_account("claude_subscription", login) is None
    assert provision.owner_secret("openai_api_key", {"key": KEY}) == KEY
    assert provision.owner_secret("openai_api_key", {"key": "two words"}) is None
    # a further subscription's fields concern the first program only
    assert provision.owner_secret("openai_subscription", {**login, "name": "x"}) == TOKEN


def test_the_upstreams_of_the_family_are_fixed_in_the_code() -> None:
    """The second program's upstreams are constants, no device setting (E-76): a configuration never changes them."""
    configured = SimpleNamespace(
        config=SimpleNamespace(
            model_upstream_openai="http://127.0.0.1:7/k",
            model_upstream_openai_subscription="http://127.0.0.1:7/s",
            model_upstream_anthropic="http://127.0.0.1:7/a",
        )
    )
    for context in (SimpleNamespace(config=None), configured):
        assert access.upstream_of(context, provision.OPENAI, "api_key") == PROGRAM_API_UPSTREAM
        assert access.upstream_of(context, provision.OPENAI, "subscription") == PROGRAM_SUBSCRIPTION_UPSTREAM
    assert PROGRAM_API_UPSTREAM == "https://api.openai.com"
    assert PROGRAM_SUBSCRIPTION_UPSTREAM == "https://chatgpt.com/backend-api/codex"
    assert access.upstream_of(configured, provision.CLAUDE, "api_key") == "http://127.0.0.1:7/a"


def test_the_direct_path_has_no_device_setting(tmp_path: Path) -> None:
    from agent_runner import config  # noqa: PLC0415
    from agent_runner.errors import RunnerError  # noqa: PLC0415

    assert config.PROGRAM_TOKEN_URL == "https://auth.openai.com/oauth/token"
    program = "/Library/Application Support/DFXAgentRunner/host/bin/codex"  # the pinned build of the installation
    assert config.PROGRAM_LOGIN_ARGV[0] == program
    assert config.PROGRAM_LOGIN_ARGV[1:] == ("-c", 'cli_auth_credentials_store="file"', "login", "--device-auth")
    base = {"AGENT_RUNNER_HOME": str(tmp_path)}
    found = config.load_config(base, platform="darwin", require=frozenset())
    assert not any("OPENAI" in name for name in config.environment(found))
    former = ("MODEL_UPSTREAM_OPENAI", "MODEL_UPSTREAM_OPENAI_SUBSCRIPTION", "OPENAI_LOGIN_ARGV", "OPENAI_TOKEN_URL")
    assert not set(former) & set(config.NAMES)
    for name in former:  # an unknown variable is refused, so no device points the direct path elsewhere
        changed = {**base, f"AGENT_RUNNER_{name}": "https://x.example"}
        with pytest.raises(RunnerError):
            config.load_config(changed, platform="darwin", require=frozenset())


def test_the_first_and_the_second_programs_access_kinds_are_permitted_alike() -> None:
    """ADR-775 section 3 as amended on 2026-12-23: the second program's own kinds are permitted like the first's; DFX
    access and every other or unknown family fail closed."""
    for family in (provision.CLAUDE, provision.OPENAI):
        assert access.logs_permitted("api_key", family)
        assert access.logs_permitted("subscription", family)
        assert access.logs_permitted("operator", family)
        assert not access.logs_permitted("platform", family)
    for other in (None, "google", "openrouter", "unknown"):
        assert not access.logs_permitted("api_key", other)
        assert not access.logs_permitted("subscription", other)


# --- `model.ordered`: the direct path of the second program -----------------------------------------------------


class Env:
    """The parts of the session environment `ordered.provide` reads on the direct path."""

    def __init__(self, opened: access.Opened | str) -> None:
        self.context: Any = None  # no daemon: `_resolved` keeps nothing (tested below on its own)
        self.catalog = load_catalog(None)
        self.device_kind = "org"
        self.desired: Any = None
        self.opened = opened
        self.asked: list[str] = []
        self.outside: list[str] = []


def order(kind: str | None = "api_key", source: str = orders.OWN) -> orders.Order:
    return orders.Order(seq=1, kind=kind, source=source, subscription_id="s", file="f")


@pytest.fixture
def provide(monkeypatch: pytest.MonkeyPatch) -> Any:
    def run(env: Env, wanted: Desired, given: orders.Order, *, start: bool = True) -> access.Resolved:
        async def opened(_env: Any, owner: str, kind: str) -> access.Opened | str:
            assert owner == OWNER
            env.asked.append(kind)
            return env.opened

        async def outside(_env: Any, found: Desired) -> None:
            env.outside.append(found.session_id)

        async def relayed(_env: Any, _desired: Any) -> bool:
            return False

        monkeypatch.setattr(access, "owner_opened", opened)
        monkeypatch.setattr(ordered, "outside", outside)
        monkeypatch.setattr(ordered, "_relayed", relayed)
        return asyncio.run(ordered.provide(env, wanted, given, start=start))

    return run


@pytest.mark.parametrize("kind", ["api_key", "subscription"])
@pytest.mark.parametrize("read", [False, True], ids=["no-logs", "logs-read"])
def test_a_family_outside_the_permitted_list_is_checked_on_the_direct_path(
    monkeypatch: pytest.MonkeyPatch, kind: str, *, read: bool
) -> None:
    """`ordered._program_own` with a closed list that does not name the session's family (here: without `openai`):
    a start makes the real check of production logs (`ordered.outside`, ADR-775 section 3) - with the hub's mark of a
    read the order is refused `logs_read` and nothing is opened; without it (and with no `outside_claims`) the start
    provisions the family's own record as before."""

    async def opened(_env: Any, _owner: str, credential: str) -> access.Opened | str:
        env.asked.append(credential)
        return env.opened

    async def relayed(_env: Any, _desired: Any) -> bool:
        return False

    monkeypatch.setattr(provision, "LOG_PROVIDERS", frozenset({provision.CLAUDE}))
    monkeypatch.setattr(provision, "LOG_PROGRAMS", frozenset({provision.FIRST_PROGRAM}))
    monkeypatch.setattr(access, "owner_opened", opened)
    monkeypatch.setattr(ordered, "_relayed", relayed)
    env = Env(access.Opened(TOKEN, 7, ACCOUNT))
    wanted = desired()
    entry = {"session_id": wanted.session_id, "task_id": wanted.task_id, "logs_read": True}
    env.desired = {"sessions": [entry] if read else []}
    if read:
        with pytest.raises(ordered.Refused) as refused:
            asyncio.run(ordered.provide(env, wanted, order(kind)))
        assert refused.value.reason == orders.LOGS_READ
        assert env.asked == []
    else:
        found = asyncio.run(ordered.provide(env, wanted, order(kind)))
        assert found.label == kind
        assert env.asked == [f"openai_{kind}"]
    # the permitted list makes no check at all: the same start provisions whatever the mark
    monkeypatch.undo()
    monkeypatch.setattr(access, "owner_opened", opened)
    monkeypatch.setattr(ordered, "_relayed", relayed)
    assert asyncio.run(ordered.provide(env, wanted, order(kind))).label == kind


@pytest.mark.parametrize(
    ("kind", "credential"), [("api_key", "openai_api_key"), ("subscription", "openai_subscription")]
)
def test_the_program_runs_on_the_owners_record_of_its_family(provide: Any, kind: str, credential: str) -> None:
    env = Env(access.Opened(TOKEN, 7, ACCOUNT))
    found = provide(env, desired(), order(kind))
    assert env.asked == [credential]  # the record of the program's family, never the first program's
    assert env.outside == []  # a permitted provider family: no check of production logs (ADR-775 section 3)
    assert found.stamp == access.Stamp(access=kind, owner_id=OWNER, version=7)
    assert found.label == kind
    assert found.key is None
    assert found.credential["wire"] == "openai-responses"
    assert found.credential["auth_value"] == "Bearer " + TOKEN
    assert found.credential["models_allowed"] == program().models()
    assert schemas().errors(SCHEMA, found.credential) == []
    # as for the first program (`test_access.test_an_order_without_daemon_context_or_strategy`): never in a repr
    assert "credential=<redacted>" in repr(found)
    for shown in (repr(found), repr(env.opened)):
        assert TOKEN not in shown
        assert ACCOUNT not in shown


@pytest.mark.parametrize(
    ("program", "kind", "checked"),
    [
        ("codex-app-server", "api_key", False),  # the second program's own key: a permitted family
        ("codex-app-server", "subscription", False),
        ("antigravity-cli", "api_key", True),  # a family outside the list (no direct path) fails closed
        (None, "api_key", False),  # the first program's own access is permitted
        (None, "subscription", False),
    ],
)
def test_a_start_in_the_relay_form_checks_production_logs_outside_the_permitted_families(
    monkeypatch: pytest.MonkeyPatch, program: str | None, kind: str, checked: bool
) -> None:
    """Parity with the direct path: the relay form of an own access of a family outside the permitted provider families
    makes the check of production logs at a start (ADR-775 section 3), as DFX access does; the own access of the first
    and of the second program does not (ADR-775 section 3)."""
    seen: list[str] = []

    async def outside(_env: Any, found: Desired) -> None:
        seen.append(found.session_id)

    monkeypatch.setattr(ordered, "outside", outside)
    env = Env(access.Opened(KEY, 1))
    choice = selection.Choice(access=kind, model_id="m")
    wanted = desired(program, with_program=program is not None)
    found = asyncio.run(ordered._relay(env, wanted, order(kind), choice, start=True))
    assert seen == ([wanted.session_id] if checked else [])
    assert found.stamp.grant == ""
    asyncio.run(ordered._relay(env, wanted, order(kind), choice, start=False))  # a renewal: no check
    assert len(seen) == (1 if checked else 0)


def test_the_relay_form_of_the_organizations_subscription_keeps_the_label_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #1979: in the relay form an order `shared` of a further family (the organization's subscription,
    ADR-1882 as amended) keeps the label `subscription` (`ordered.label_of`), never the first program's pool label
    `operator`, which the first program's order `shared` keeps."""

    async def outside(_env: Any, _found: Desired) -> None:
        return None

    monkeypatch.setattr(ordered, "outside", outside)
    env = Env(access.Opened(KEY, 1))
    choice = selection.Choice(access="subscription", model_id="m")
    given = orders.Order(seq=1, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    assert asyncio.run(ordered._relay(env, desired(), given, choice, start=False)).label == "subscription"
    first = desired(None, with_program=False)
    assert asyncio.run(ordered._relay(env, first, given, choice, start=False)).label == orders.OPERATOR


def test_a_renewal_makes_no_check_of_production_logs(provide: Any) -> None:
    env = Env(access.Opened(KEY, 3))
    provide(env, desired(), order("api_key"), start=False)
    assert env.outside == []


@pytest.mark.parametrize(("opened", "reason"), [(access.MISSING, orders.ABSENT), (access.UNUSABLE, orders.UNREADABLE)])
def test_a_record_that_does_not_open_refuses_the_order(provide: Any, opened: str, reason: str) -> None:
    with pytest.raises(ordered.Refused) as refused:
        provide(Env(opened), desired(), order("subscription"))
    assert refused.value.reason == reason


@pytest.mark.parametrize(
    "given",
    [
        order("platform"),
        order("subscription", source=orders.FILE),
        order("api_key", source=orders.SHARED),
        orders.Order(seq=1, kind="subscription", source=orders.SHARED, subscription_id=None),
    ],
)
def test_no_token_file_no_dfx_access_and_no_shared_order_without_its_record_exist_for_the_family(
    provide: Any, given: orders.Order
) -> None:
    env = Env(access.Opened(KEY, 1))
    env.context = SimpleNamespace()
    with pytest.raises(ordered.Refused) as refused:
        provide(env, desired(), given)
    assert refused.value.reason == orders.ORDER_INVALID
    assert env.asked == []


ORG_RECORD = "01930001-0000-7000-8000-0000000000b1"
"""The organization's record of the family an order `shared` names (ADR-1882 as amended on 2026-12-21)."""


@pytest.fixture
def org_cache(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The organization's primary record as this device's credential cache opens it (`cache.opened_copy`): its header
    and body, or the reason it does not open; `asked` the owners and kinds it was asked for. No record is kept by its ID
    here and the hub knows none (`program_records.opened`; `credentials/test_program_records.py` has those)."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    from agent_runner.credentials import program_records, subscriptions  # noqa: PLC0415

    login = {"token": TOKEN, "refresh_token": "r", "account_id": ACCOUNT, "kind": "oauth_login"}
    state: dict[str, Any] = {"header": {"id": ORG_RECORD, "version": 5}, "body": login, "fails": None, "asked": []}

    @asynccontextmanager
    async def opened_copy(_context: Any, owner: str, kind: str) -> Any:
        state["asked"].append((owner, kind))
        if state["fails"] is not None:
            raise cache.CredentialUnavailable(state["fails"])
        yield {"header": dict(state["header"])}, dict(state["body"])

    @asynccontextmanager
    async def store(_pool: Any) -> Any:
        yield None

    async def nothing(*_args: Any) -> None:
        return None

    monkeypatch.setattr(cache, "opened_copy", opened_copy)
    monkeypatch.setattr(cache, "superseded", nothing)
    monkeypatch.setattr(program_records, "session", store)
    monkeypatch.setattr(program_records, "_known_elsewhere", nothing)
    monkeypatch.setattr(subscriptions, "cached", nothing)
    monkeypatch.setattr(subscriptions, "fetch", nothing)
    return state


def test_the_direct_path_opens_the_organizations_subscription_with_its_key(
    provide: Any, org_cache: dict[str, Any]
) -> None:
    """ADR-1882 amendment of 2026-12-23: an order `shared` of the family is the organization's subscription, opened on
    this device with the organization's credential key (`cache.opened_copy` with the organization as the owner), as
    the organization's first-program subscriptions - no relay. Exactly the ordered record, never the owner's own; the
    stamp names the organization, so a move between the two records is a new provisioning."""
    env = Env(access.Opened(KEY, 1))
    env.context = SimpleNamespace(pool=None)
    given = orders.Order(seq=2, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    found = provide(env, desired(), given)
    assert org_cache["asked"] == [(desired().org_id, "openai_subscription")]
    assert env.asked == []  # the owner's own record is not opened
    assert env.outside == []  # a permitted provider family: no check of production logs (ADR-775 section 3)
    assert found.stamp == access.Stamp(access="subscription", owner_id=desired().org_id, version=5, record=ORG_RECORD)
    assert (found.label, found.key) == ("subscription", None)
    assert found.credential["wire"] == "openai-responses"
    assert found.credential["auth_value"] == "Bearer " + TOKEN
    assert found.credential["extra_headers"] == [{"name": "chatgpt-account-id", "value": ACCOUNT}]
    assert schemas().errors(SCHEMA, found.credential) == []
    assert TOKEN not in repr(found)


def test_the_organizations_subscription_is_absent_without_a_daemon_context(
    provide: Any, org_cache: dict[str, Any]
) -> None:
    """Without the daemon's context there is no credential cache to open the organization's record from: `absent`,
    nothing asked (`provide` refuses such an order before, `order_invalid`; `_program_org` keeps its own check)."""
    env = Env(access.Opened(KEY, 1))
    given = orders.Order(seq=2, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    with pytest.raises(ordered.Refused) as before:
        provide(env, desired(), given)
    assert before.value.reason == orders.ORDER_INVALID
    choice = selection.Choice(access="subscription", model_id="gpt-5.2-codex")
    with pytest.raises(ordered.Refused) as refused:
        asyncio.run(ordered._program_org(env, desired(), given, choice, provision.OPENAI))
    assert refused.value.reason == orders.ABSENT
    assert org_cache["asked"] == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"header": {"id": "01930001-0000-7000-8000-0000000000b2", "version": 5}}, orders.UNREADABLE),
        ({"fails": "missing"}, orders.ABSENT),
        ({"fails": "key_missing"}, orders.UNREADABLE),
        ({"body": {"token": TOKEN, "kind": "oauth_login"}}, orders.UNREADABLE),
    ],
)
def test_the_organizations_subscription_that_does_not_open_as_ordered_is_refused(
    provide: Any, org_cache: dict[str, Any], change: dict[str, Any], reason: str
) -> None:
    """Another record than the ordered one (a new login replaced it), none, one this device holds no key of, or a
    login without its account: refused with the reason, nothing provisioned, never the owner's own record instead."""
    org_cache.update(change)
    env = Env(access.Opened(KEY, 1))
    env.context = SimpleNamespace(pool=None)
    given = orders.Order(seq=2, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    with pytest.raises(ordered.Refused) as refused:
        provide(env, desired(), given)
    assert refused.value.reason == reason
    assert env.asked == []


def test_a_renewal_under_the_organizations_order_keeps_the_label_its_start_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #1979: a start on the organization's subscription stores the label `subscription` (`_program_own`),
    and the renewal under the same order (`gateways.taken`) keeps it - never the label of the first program's pool
    (`operator`); `outcome` names the same label. The first program's shared order keeps `operator`."""
    from agent_runner.model import gateways, operator  # noqa: PLC0415

    remembered: list[tuple[Any, ...]] = []

    async def remember(_env: Any, *args: Any, program: str | None = None) -> None:
        remembered.append(args)

    async def stored(_env: Any, _session: Any) -> tuple[str, None]:
        return ("none", None)

    async def unbind(_context: Any, _session_id: str) -> None:
        return None

    monkeypatch.setattr(access, "remember", remember)
    monkeypatch.setattr(access, "stored_access", stored)
    monkeypatch.setattr(operator, "unbind", unbind)
    given = orders.Order(seq=4, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    env = SimpleNamespace(context=SimpleNamespace(), log=lambda _text: None, wall=lambda: 5000.0, catalog=None)
    stamp = access.Stamp(access="subscription", owner_id=desired().org_id, version=2)
    found = access.Resolved(
        choice=selection.Choice(access="subscription", model_id="m"), credential={}, stamp=stamp, label="subscription"
    )
    asyncio.run(ordered._resolved(env, desired(), given, found))
    # the guest confirmed the delivery: the proposed stamp is installed (`sessions.start.Starter._provision`)
    kept = access.provisions(env.context)
    kept.stamps[desired().session_id] = kept.proposed.pop(desired().session_id)
    session = SimpleNamespace(id=desired().session_id, model_access="subscription", owner_id=desired().owner_id)
    asyncio.run(gateways.taken(env, session, stamp, (desired(), given), None))  # type: ignore[arg-type]
    assert [args[1] for args in remembered] == ["subscription", "subscription"]
    assert ordered.label_of(desired(), given) == "subscription"
    assert ordered.label_of(desired(None, with_program=False), given) == orders.OPERATOR


def test_a_relay_only_program_has_no_direct_path(provide: Any) -> None:
    env = Env(access.Opened(KEY, 1))
    with pytest.raises(ordered.Refused) as refused:
        provide(env, desired("antigravity-cli"), order("api_key"))
    assert refused.value.reason == orders.ORDER_INVALID
    assert env.asked == []


def test_a_further_programs_decision_for_the_first_program_is_refused(provide: Any) -> None:
    env = Env(access.Opened(KEY, 1))
    with pytest.raises(ordered.Refused) as refused:
        provide(env, desired(None, with_program=True), order("api_key"))
    assert refused.value.reason == orders.ORDER_INVALID


@pytest.mark.parametrize(("program", "kept"), [("codex-app-server", "codex-app-server"), (None, "claude-code")])
def test_a_provisioning_keeps_the_program_of_the_session(
    monkeypatch: pytest.MonkeyPatch, program: str | None, kept: str
) -> None:
    """The rule of production logs reads the program the session was provisioned for
    (`runner.session.agent_program`, `loki.reads.task_outside`): `_resolved` hands it to `access.remember`."""
    from agent_runner.model import operator  # noqa: PLC0415

    remembered: list[tuple[Any, ...]] = []

    async def remember(_env: Any, *args: Any, program: str | None = None) -> None:
        remembered.append((*args, program))

    async def unbind(_context: Any, _session_id: str) -> None:
        return None

    monkeypatch.setattr(access, "remember", remember)
    monkeypatch.setattr(operator, "unbind", unbind)
    env = SimpleNamespace(context=SimpleNamespace(), log=lambda _text: None, wall=lambda: 5000.0)
    found = access.Resolved(
        choice=selection.Choice(access="api_key", model_id="m"),
        credential={},
        stamp=access.Stamp(access="api_key", owner_id=OWNER, version=1),
        label="api_key",
    )
    asyncio.run(ordered._resolved(env, desired(program, with_program=False), order("api_key"), found))
    [args] = remembered
    assert (args[0], args[1], args[2], args[-1]) == (desired().session_id, "api_key", None, kept)


# --- `model.gateways`: renewal and withdrawal of a running session of the program ----------------------------------


async def noted(_env: Any, _session_id: str, *_held: str) -> None:
    """The records a session held (`served.note`, `runner.session.held_records`) of a world without a store."""


async def older_guest(_db: Any, _vm_id: str | None, _change: Any) -> bool:
    """A guest without any contract change (`guest_features.current_guest`) of a world without a store."""
    return False


async def unguessed(_env: Any, _session_id: str) -> bool:
    """`access.backfilled` of a world without a store: no holder here was guessed by the upgrade."""
    return False


@pytest.fixture
def cached(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The cache rows `owner_target` reads (`credentials.cache.cached`) and what it opens."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    from agent_runner.model import gateways  # noqa: PLC0415

    state: dict[str, Any] = {"rows": {}, "asked": []}

    @asynccontextmanager
    async def session(_db: Any) -> Any:
        yield None

    async def row(_conn: Any, owner: str, kind: str) -> tuple[int, dict[str, Any]] | None:
        state["asked"].append(kind)
        found: tuple[int, dict[str, Any]] | None = state["rows"].get(kind)
        return found

    async def opened(_env: Any, owner: str, kind: str) -> access.Opened | str:
        return access.Opened(TOKEN, state["rows"][kind][0], ACCOUNT)

    async def stored(_env: Any, _session: Any) -> str | None:
        return state.get("program")

    async def held(_env: Any, _session_id: str) -> str | None:
        # the holder the session's row keeps (`access.held`): by default the owner's own record
        found_holder: str | None = state.get("held", "owner:" + OWNER)
        return found_holder

    async def held_access(_env: Any, _session_id: str) -> str | None:
        # the access kind kept with that holder (`access.held_access`): the session's own, `subscription`
        found_kind: str | None = state.get("held_access", "subscription")
        return found_kind

    monkeypatch.setattr(gateways, "store_session", session)
    monkeypatch.setattr(gateways, "stored_program", stored)
    monkeypatch.setattr(cache, "cached", row)
    monkeypatch.setattr(access, "owner_opened", opened)
    monkeypatch.setattr(access, "held", held)
    monkeypatch.setattr(access, "held_access", held_access)
    monkeypatch.setattr(access, "backfilled", unguessed)
    return state


def test_a_running_session_of_the_program_is_renewed_from_its_familys_record(cached: dict[str, Any]) -> None:
    from agent_runner.model import gateways  # noqa: PLC0415

    env = SimpleNamespace(db=None, context=SimpleNamespace(config=None), catalog=load_catalog(None))
    session = SimpleNamespace(id="s1", model_access="subscription", owner_id=OWNER)
    cached["rows"]["openai_subscription"] = (4, {})
    found = asyncio.run(gateways.owner_target(env, session, desired()))  # type: ignore[arg-type]
    assert cached["asked"] == ["openai_subscription"]
    assert not isinstance(found, str)
    assert found is not None
    stamp, body = found
    assert stamp == access.Stamp(access="subscription", owner_id=OWNER, version=4)
    assert body is not None
    assert body["wire"] == "openai-responses"
    assert body["extra_headers"] == [{"name": "chatgpt-account-id", "value": ACCOUNT}]
    assert body["upstream_base_url"] == PROGRAM_SUBSCRIPTION_UPSTREAM
    # a deleted record of the family takes the access away (None: withdrawn), the first program's record is not read
    cached["rows"].clear()
    cached["asked"].clear()
    assert asyncio.run(gateways.owner_target(env, session, desired())) is None  # type: ignore[arg-type]
    assert cached["asked"] == ["openai_subscription"]


def test_a_renewal_under_the_organizations_order_opens_its_record_in_place(
    cached: dict[str, Any], org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 amendment of 2026-12-23: a running second-program session under an order `shared` is renewed on this
    device's direct path from the organization's record (`ordered._program_org`), like the organization's
    first-program subscriptions - no refusal, nothing reported; the owner's own record, which the order does not name,
    is never opened instead. A renewal of the same version keeps what the gateway holds, but another login of the record
    at that version (removed and stored again) is delivered."""
    from agent_runner.model import gateways  # noqa: PLC0415

    reported: list[tuple[int, str]] = []

    async def report(_env: Any, _session_id: str, given: orders.Order, reason: str) -> None:
        reported.append((given.seq, reason))

    async def family(_env: Any, _session: Any) -> str:
        return provision.OPENAI

    async def relayed(_env: Any, _desired: Any) -> bool:
        return False

    monkeypatch.setattr(ordered, "report", report)
    monkeypatch.setattr(ordered, "_relayed", relayed)
    monkeypatch.setattr(gateways, "family_of_session", family)
    cached["rows"]["openai_subscription"] = (9, {})  # the owner's own record is cached here
    env = SimpleNamespace(
        db=None,
        context=SimpleNamespace(config=None, pool=None),
        catalog=load_catalog(None),
        desired=None,
        device_kind="org",
    )
    session = SimpleNamespace(id="s1", model_access="subscription", owner_id=OWNER, depth=1, vm_id=None)
    given = orders.Order(seq=3, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    found = asyncio.run(gateways._ordered_entry(env, session, desired(), given))  # type: ignore[arg-type]
    assert found is not None
    assert not isinstance(found, str)
    stamp, body = found
    assert stamp == access.Stamp(access="subscription", owner_id=desired().org_id, version=5, record=ORG_RECORD)
    assert body is not None
    assert body["auth_value"] == "Bearer " + TOKEN
    assert reported == []
    assert cached["asked"] == []  # the owner's own record is not opened
    assert org_cache["asked"] == [(desired().org_id, "openai_subscription")]
    # the gateway holds that provisioning now: a renewal of the same version keeps it (no body)
    access.provisions(env.context).stamps[session.id] = stamp
    again = asyncio.run(gateways._ordered_entry(env, session, desired(), given))  # type: ignore[arg-type]
    assert again == (stamp, None)
    assert reported == []
    org_cache["body"]["token"] = TOKEN + "x"
    found = asyncio.run(gateways._ordered_entry(env, session, desired(), given))  # type: ignore[arg-type]
    assert found is not None
    assert not isinstance(found, str)
    other, body = found
    assert body is not None
    assert body["auth_value"] == "Bearer " + TOKEN + "x"
    assert (other == stamp, access.unchanged(stamp, other), access.unchanged(None, other)) == (True, False, False)
    assert TOKEN not in repr(other)
    access.provisions(env.context).stamps[session.id] = other
    again = asyncio.run(gateways._ordered_entry(env, session, desired(), given))  # type: ignore[arg-type]
    assert again == (other, None)


def _switch_env(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """A direct-path environment of a running second-program session (no relay) for the switches below. The session
    was never on the first program's pool: the store keeps no binding and no origin for it
    (`gateways._pool_evidence`, which a holder that is not known asks), so an order for another access has no binding
    to drop (`operator.unbind`, which asks the store without a pool as well)."""
    from agent_runner.model import gateways, operator  # noqa: PLC0415

    async def family(_env: Any, _session: Any) -> str:
        return provision.OPENAI

    async def relayed(_env: Any, _desired: Any) -> bool:
        return False

    async def no_binding(_context: Any, _session_id: str) -> str | None:
        return None

    async def no_origin(_context: Any, _session_id: str) -> bool:
        return False

    async def unbind(_context: Any, _session_id: str) -> None:
        return None

    monkeypatch.setattr(operator, "stored_binding", no_binding)
    monkeypatch.setattr(operator, "used_pool", no_origin)
    monkeypatch.setattr(operator, "unbind", unbind)
    monkeypatch.setattr(ordered, "_relayed", relayed)
    monkeypatch.setattr(gateways, "family_of_session", family)
    env = SimpleNamespace(
        db=None,
        context=SimpleNamespace(config=None, pool=None),
        catalog=load_catalog(None),
        desired=None,
        device_kind="org",
    )
    session = SimpleNamespace(id="s1", model_access="subscription", owner_id=OWNER, depth=1, vm_id=None)
    return env, session


def test_a_move_from_the_organizations_record_to_the_own_one_of_the_same_version_is_provisioned_anew(
    cached: dict[str, Any], org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2227: the gateway holds the organization's record (its stamp names the organization) and the next
    order names the owner's own record of the same version - the renewal of the own record (`owner_target`, which
    `ordered_target` leaves an own order to) compares the owner too and provisions the own record; it never keeps
    serving the organization's token under the owner's order. Held once, the own record of that version is kept."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env, session = _switch_env(monkeypatch)
    cached["rows"]["openai_subscription"] = (5, {})
    org_stamp = access.Stamp(access="subscription", owner_id=desired().org_id, version=5)
    access.provisions(env.context).stamps[session.id] = org_stamp
    own_order = orders.Order(seq=4, kind="subscription", source=orders.OWN)
    read = (desired(), own_order)
    found = asyncio.run(gateways.target(env, session, read))
    assert not isinstance(found, str)
    assert found is not None
    stamp, body = found
    assert stamp == access.Stamp(access="subscription", owner_id=OWNER, version=5)
    assert body is not None
    access.provisions(env.context).stamps[session.id] = stamp
    assert asyncio.run(gateways.target(env, session, read)) == (stamp, None)
    # a provisioning of the organization's pool (an operator entry) is never taken for the own record either
    pooled = access.Stamp(access="subscription", owner_id=OWNER, version=5, operator=("sub-x", object()))  # type: ignore[arg-type]
    access.provisions(env.context).stamps[session.id] = pooled
    renewed = asyncio.run(gateways.owner_target(env, session, desired()))
    assert not isinstance(renewed, str)
    assert renewed is not None
    assert renewed[1] is not None


def test_a_move_from_the_own_record_to_the_organizations_one_of_the_same_version_is_provisioned_anew(
    cached: dict[str, Any], org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reverse: the gateway holds the owner's own record of version 5 and the order names the organization's
    record of version 5 - `ordered_target` (`_ordered_entry`) provisions the organization's record, because its stamp
    names the organization."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env, session = _switch_env(monkeypatch)
    access.provisions(env.context).stamps[session.id] = access.Stamp(access="subscription", owner_id=OWNER, version=5)
    given = orders.Order(seq=5, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    found = asyncio.run(gateways.target(env, session, (desired(), given)))
    assert not isinstance(found, str)
    assert found is not None
    stamp, body = found
    assert stamp == access.Stamp(access="subscription", owner_id=desired().org_id, version=5, record=ORG_RECORD)
    assert body is not None
    assert body["auth_value"] == "Bearer " + TOKEN


def test_without_an_order_the_renewal_never_switches_from_the_organizations_record_to_the_own_one(
    cached: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway holds the organization's record and no order arrives (a hub that sends none, or a session the
    device state does not list): the renewal of the owner's own record (`owner_target`) never changes the installed
    owner, also with the own record cached and opening here - it keeps what it holds (ADR-818 section 7), and the own
    record is not even read. A change of owner is an order's, which refuses a record that does not open."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env, session = _switch_env(monkeypatch)
    cached["rows"]["openai_subscription"] = (6, {})
    org_stamp = access.Stamp(access="subscription", owner_id=desired().org_id, version=5)
    access.provisions(env.context).stamps[session.id] = org_stamp
    assert asyncio.run(gateways.target(env, session, (desired(), None))) == gateways.KEEP
    assert cached["asked"] == []
    # the own record of its owner is renewed as before
    access.provisions(env.context).stamps[session.id] = access.Stamp(access="subscription", owner_id=OWNER, version=5)
    renewed = asyncio.run(gateways.target(env, session, (desired(), None)))
    assert not isinstance(renewed, str)
    assert renewed is not None
    assert renewed[0] == access.Stamp(access="subscription", owner_id=OWNER, version=6)


@dataclass(frozen=True)
class _Live:
    """The fields of a live session `on_purge` and a delivery read (a stand-in for `sessions.records.LocalSession`)."""

    id: str
    owner_id: str
    model_access: str | None = "subscription"
    vm_id: str | None = None


@pytest.mark.parametrize("own_version", [5, 6])  # equal versions, and a newer own record
def test_a_failed_switch_from_the_organizations_record_to_the_own_one_keeps_nothing(
    cached: dict[str, Any], org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch, own_version: int
) -> None:
    """Review 2 of #2266 at 64ec091: the gateway holds the organization's record and the order names the owner's own
    record, which is cached here but does not open. A change of the installed owner goes through the ordered
    provisioning (`ordered.provide`), not the renewal of the same owner's record (`owner_target`, whose `KEEP` would
    leave the organization's token in place): `target` refuses the order (`REFUSED`, reported `unreadable`), and
    `refresh` withdraws the organization's credential - nothing of it is retained."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env, session = _switch_env(monkeypatch)
    reported: list[str] = []

    async def report(_env: Any, _session_id: str, _given: orders.Order, reason: str) -> None:
        reported.append(reason)

    async def unreadable(_env: Any, _owner: str, _kind: str) -> str:
        return access.UNUSABLE

    monkeypatch.setattr(ordered, "report", report)
    monkeypatch.setattr(access, "owner_opened", unreadable)
    cached["rows"]["openai_subscription"] = (own_version, {})
    org_stamp = access.Stamp(access="subscription", owner_id=desired().org_id, version=5)
    access.provisions(env.context).stamps[session.id] = org_stamp
    own_order = orders.Order(seq=4, kind="subscription", source=orders.OWN)
    assert asyncio.run(gateways.target(env, session, (desired(), own_order))) == gateways.REFUSED
    assert reported == [orders.UNREADABLE]
    # the renewal itself: the refused order withdraws the organization's credential at once
    withdrawn: list[tuple[str, str]] = []

    async def withdraw(_env: Any, found: Any, cause: str) -> None:
        withdrawn.append((found.id, cause))

    async def misbound(_env: Any, _session: Any) -> bool:
        return False

    monkeypatch.setattr(gateways, "_withdraw", withdraw)
    monkeypatch.setattr(gateways, "_ended_misbound", misbound)
    monkeypatch.setattr(gateways, "read_order", lambda _env, _session: (desired(), own_order))
    asyncio.run(gateways.refresh(env, session))
    assert withdrawn == [("s1", gateways.REFUSED)]
    assert "s1" in access.provisions(env.context).withdrawn


@pytest.mark.parametrize("kept", ["org", "unknown"])
def test_after_a_restart_the_kept_organizations_holder_decides_the_renewal_and_the_order(
    cached: dict[str, Any], org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch, kept: str
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 3: after a restart of the daemon (no stamp) the session's row keeps the
    organization's record of the family (`held_holder` `owner:<org>:<record>`), or no known holder. Without an order
    the renewal of the owner's own record never replaces it (`KEEP`, also with the own record cached and opening), and
    an own order whose record does not open is refused (`REFUSED`, the organization's credential withdrawn by
    `refresh`) - never `KEEP` for a holder that is not the session's owner (`gateways.Holding.owner`)."""
    from agent_runner.model import gateways, operator  # noqa: PLC0415

    env, session = _switch_env(monkeypatch)
    org = desired().org_id
    cached["held"] = f"owner:{org}:{ORG_RECORD}" if kept == "org" else None
    cached["rows"]["openai_subscription"] = (6, {})
    assert session.id not in access.provisions(env.context).stamps  # the restart
    assert asyncio.run(gateways.target(env, session, (desired(), None))) == gateways.KEEP
    assert cached["asked"] == []  # the own record is not even read
    reported: list[str] = []

    async def report(_env: Any, _session_id: str, _given: orders.Order, reason: str) -> None:
        reported.append(reason)

    async def unreadable(_env: Any, _owner: str, _kind: str) -> str:
        return access.UNUSABLE

    async def unbound(_context: Any, _session_id: str) -> None:
        return None

    monkeypatch.setattr(ordered, "report", report)
    monkeypatch.setattr(access, "owner_opened", unreadable)
    monkeypatch.setattr(operator, "bound", unbound)
    own_order = orders.Order(seq=4, kind="subscription", source=orders.OWN)
    assert asyncio.run(gateways.target(env, session, (desired(), own_order))) == gateways.REFUSED
    assert reported == [orders.UNREADABLE]
    # the session's own record kept: renewed from the own record as before
    cached["held"] = "owner:" + OWNER
    monkeypatch.setattr(access, "owner_opened", lambda *_args: _own_opened())
    renewed = asyncio.run(gateways.target(env, session, (desired(), None)))
    assert not isinstance(renewed, str)
    assert renewed is not None


async def _own_opened() -> access.Opened:
    return access.Opened(TOKEN, 6, ACCOUNT, "own-a")


@pytest.mark.parametrize(("kept", "withdrawn_by"), [("org", "org"), ("own", "owner"), ("unknown", "both")])
def test_after_a_restart_a_purge_is_decided_on_the_kept_holder(
    monkeypatch: pytest.MonkeyPatch, kept: str, withdrawn_by: str
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 3: without a stamp (a restart) a purge decides on the holder the
    session's row keeps (`gateways._holds`): a session on the organization's record is withdrawn by a purge of that
    record and keeps it when its owner's own login is purged, and the reverse for one on its own record; one whose
    holder is not known counts for its owner and its organization alike."""
    from agent_runner.model import gateways  # noqa: PLC0415

    org = desired().org_id
    session = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription", org_id=org)
    context, done = _purge_world(monkeypatch, None, sessions=[session])
    context.held["s1"] = {"org": f"owner:{org}:{ORG_RECORD}", "own": f"owner:{OWNER}:own-a", "unknown": None}[kept]
    asyncio.run(gateways.on_purge(context, OWNER, "openai_subscription"))
    assert done == ([("s1", "credential_deleted")] if withdrawn_by in ("owner", "both") else [])
    access.provisions(context).withdrawn.clear()
    done.clear()
    asyncio.run(gateways.on_purge(context, org, "openai_subscription"))
    assert done == ([("s1", "credential_deleted")] if withdrawn_by in ("org", "both") else [])


def test_a_resume_delivers_only_while_the_record_it_opened_is_cached(store_dsn: str) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 4 (`access.record_present`, read by the resume under the session's lock
    before it delivers, `prompts.resume.Resumer._record_present`), on the real cache rows of the runner's store: a
    provisioning of either family's own access names its record, and only while this device still caches exactly that
    record for its owner may it be delivered - a purge (`credentials.cache.purge`) deletes the cached row before its
    listener runs, so a record purged between its opening and the delivery is seen, also when the purge found the
    session without that stamp (Review 2 of #2349, finding 1, and of #2365: not another record of the kind cached after
    the purge, also at the same version); a provisioning that names no record is never delivered; the pool's
    entries, the relay and DFX access are decided by their own rules; without a stamp nothing is delivered. The whole
    resume over the real store: `test_orders.py`
    `test_a_resume_of_the_second_program_delivers_only_while_the_record_it_opened_is_cached` and
    `test_a_resume_onto_the_owners_own_first_program_access_delivers_only_while_its_record_is_cached`."""
    org = "01930001-0000-7000-8000-0000000000a1"  # the organization as the cache's `owner_id` (a uuid column)
    kind = "openai_subscription"
    stamp = access.Stamp(access="subscription", owner_id=org, version=5, record=ORG_RECORD)
    second = desired().agent_program

    async def body() -> None:
        async with model_env(store_dsn) as env:
            found_env = SimpleNamespace(context=env.context)

            async def present(found: access.Stamp | None, program: str | None = second) -> bool:
                return await access.record_present(found_env, found, program)

            async def cached_row(record_id: str) -> None:
                async with env.pool.connection() as conn:
                    await cache._store(conn, org, kind, 5, {"header": {"id": record_id, "version": 5}})

            await cached_row(ORG_RECORD)
            assert await present(stamp)
            await cached_row(OTHER_RECORD)
            assert not await present(stamp)  # another record moved in meanwhile
            await cached_row(ORG_RECORD)
            assert await cache.purge(env.context, org, kind)
            assert not await present(stamp)  # purged
            assert not await present(None)
            # the same for the first program's records
            first = access.Stamp(access="subscription", owner_id=org, version=5, record=OTHER_RECORD)
            assert not await present(first, None)

            async def first_row(record_id: str) -> None:
                async with env.pool.connection() as conn:
                    await cache._store(conn, org, "claude_subscription", 5, {"header": {"id": record_id, "version": 5}})

            await first_row(OTHER_RECORD)
            assert await present(first, None)
            assert not await present(replace(first, record=None), None)  # names no record: never delivered
            assert await cache.purge(env.context, org, "claude_subscription")
            assert not await present(first, None)  # purged
            await first_row(ORG_RECORD)
            assert not await present(first, None)  # another record cached after the purge, at the same version
            # the pool's entries, the relay and DFX access name no owner's record: their own rules decide
            assert await present(replace(first, operator=("a", (0, 0, 1, 0))), None)
            assert await present(replace(first, grant="g"), None)
            assert await present(access.Stamp(access="platform", owner_id=org), None)

    asyncio.run(body())


def test_an_attempt_leaves_no_proposal_of_its_session_on_any_exit() -> None:
    """Review 2 of #2349 at 24396739, finding 4 (`access.attempt`): the proposal of the attempt's session is gone after
    it ends normally and after it raises; another session's proposal stays. Without a daemon context nothing was
    proposed, and nothing is cleared."""
    context = SimpleNamespace()
    kept = access.provisions(context)
    stamp = access.Stamp(access="subscription", owner_id=OWNER)
    kept.proposed.update({"s1": stamp, "s2": stamp})
    with access.attempt(context, "s1"):
        assert kept.proposed["s1"] is stamp  # the attempt's own proposal lives while it runs
    assert sorted(kept.proposed) == ["s2"]
    kept.proposed["s1"] = stamp
    with pytest.raises(RuntimeError), access.attempt(context, "s1"):
        raise RuntimeError("the guest failed")
    assert sorted(kept.proposed) == ["s2"]
    with access.attempt(None, "s2"):
        pass
    assert sorted(kept.proposed) == ["s2"]


OTHER_RECORD = "01930001-0000-7000-8000-0000000000b2"
"""Another record of the organization's login of the family: the ordered one was moved back and this one moved in."""


def _guest(monkeypatch: pytest.MonkeyPatch, env: Any, outcomes: list[str]) -> list[dict[str, Any]]:
    """The session's running guest as `gateways.put` reaches it: each `PUT .../credential` takes the next of
    `outcomes` - `ok`, `refused` (the guest's refusal) or `unreachable` (no confirmation); the bodies it was given."""
    from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable  # noqa: PLC0415
    from agent_runner.subagents import guest_features  # noqa: PLC0415

    delivered: list[dict[str, Any]] = []

    class Guest:
        async def __aenter__(self) -> Guest:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def put_credential(self, _session_id: str, body: dict[str, Any]) -> dict[str, Any]:
            delivered.append(body)
            outcome = outcomes.pop(0)
            if outcome == "refused":
                raise GuestRefused("put_credential", 409, "credential_refused")
            if outcome == "unreachable":
                raise GuestUnreachable("put_credential")
            return {}

    async def client(_row: Any) -> Guest:
        return Guest()

    async def vm(_db: Any, _vm_id: str) -> Any:
        return SimpleNamespace(state="running")

    async def knows(_db: Any, _vm_id: str | None, _change: Any) -> bool:
        return True  # a guest that names the record of its credential (`model.served.marked`)

    monkeypatch.setattr(vm_records, "get", vm)  # the module `gateways` reads `vm_records.get` from at each call
    monkeypatch.setattr(guest_features, "current_guest", knows)
    env.client = client
    return delivered


def _renewal_env(monkeypatch: pytest.MonkeyPatch, given: orders.Order | None) -> tuple[Any, Any]:
    """`_switch_env` for a whole renewal (`gateways.refresh`): the session on a VM, renewed under `given`; the stored
    access the renewal's row follows (`taken`) is left out."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env, session = _switch_env(monkeypatch)
    env.log, env.wall, env.clock = (lambda _text: None), (lambda: 0.0), (lambda: 0.0)
    session.vm_id = "01930001-0000-7000-8000-0000000000v1"

    async def misbound(_env: Any, _session: Any) -> bool:
        return False

    async def taken(_env: Any, found: Any, *_args: Any) -> Any:
        return found

    async def keep_held(
        _env: Any, _session_id: str, holder: str | None, kind: str | None = None, **_confirmed: bool
    ) -> None:
        env.held, env.held_kind = holder, kind  # the session's row of a delivery (`access.keep_held`; no store here)

    async def held(_env: Any, _session_id: str) -> str | None:
        found_holder: str | None = getattr(env, "held", None)
        return found_holder

    async def held_access(_env: Any, _session_id: str) -> str | None:
        found_kind: str | None = getattr(env, "held_kind", None)
        return found_kind

    monkeypatch.setattr(access, "keep_held", keep_held)
    monkeypatch.setattr(access, "held", held)
    monkeypatch.setattr(access, "held_access", held_access)
    monkeypatch.setattr(access, "backfilled", unguessed)
    monkeypatch.setattr(served, "note", noted)
    monkeypatch.setattr(gateways, "_ended_misbound", misbound)
    monkeypatch.setattr(gateways, "read_order", lambda _env, _session: (desired(), given))
    monkeypatch.setattr(gateways, "taken", taken)
    return env, session


def test_another_record_of_the_organization_at_the_same_version_reaches_the_gateway(
    org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review of #2302, finding 1: the gateway holds the organization's record of version 2; that login was
    moved back and another one moved to the organization as version 2 before this device renewed, and the order
    names the new record. Its stamp names its record (`Stamp.record`), so it differs from the held one at the same
    owner and version: the renewal puts the new login to the guest, and the order's `seq` is noted for what the
    gateway really holds."""
    from agent_runner.model import gateways  # noqa: PLC0415

    given = orders.Order(seq=6, kind="subscription", source=orders.SHARED, subscription_id=OTHER_RECORD)
    env, session = _renewal_env(monkeypatch, given)
    delivered = _guest(monkeypatch, env, ["ok"])
    org_cache["header"] = {"id": OTHER_RECORD, "version": 2}
    org_cache["body"] = {**org_cache["body"], "token": "test-not-a-real-token-b"}
    held = access.Stamp(access="subscription", owner_id=desired().org_id, version=2, record=ORG_RECORD)
    access.provisions(env.context).stamps[session.id] = held
    asyncio.run(gateways.refresh(env, session))
    assert [body["auth_value"] for body in delivered] == ["Bearer test-not-a-real-token-b"]
    assert delivered[0]["subscription_id"] == OTHER_RECORD  # the usage of its requests counts for the new record
    assert access.provisions(env.context).stamps[session.id] == replace(held, record=OTHER_RECORD)
    assert orders.memory(env.context).held[session.id] == given.seq


def test_another_own_record_of_the_same_version_reaches_the_gateway(
    cached: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same on the owner's own path: the gateway holds the owner's own login `own-a` of version 5, and the cache
    another own record `own-b` of version 5 (a login moved away and another one moved back). The renewal without an
    order (`owner_target`) compares the record as well and provisions `own-b`."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env, session = _renewal_env(monkeypatch, None)
    delivered = _guest(monkeypatch, env, ["ok"])

    async def opened(_env: Any, owner: str, _kind: str) -> access.Opened:
        assert owner == OWNER
        return access.Opened("test-not-a-real-token-own-b", 5, ACCOUNT, "own-b")

    monkeypatch.setattr(access, "owner_opened", opened)
    cached["rows"]["openai_subscription"] = (5, {"header": {"id": "own-b", "version": 5}})
    held = access.Stamp(access="subscription", owner_id=OWNER, version=5, record="own-a")
    access.provisions(env.context).stamps[session.id] = held
    asyncio.run(gateways.refresh(env, session))
    assert [body["auth_value"] for body in delivered] == ["Bearer test-not-a-real-token-own-b"]
    assert access.provisions(env.context).stamps[session.id] == replace(held, record="own-b")
    # held now: the same record of the same version is kept, nothing put again
    asyncio.run(gateways.refresh(env, session))
    assert len(delivered) == 1


@pytest.mark.parametrize(
    ("kept", "same"),
    [
        (f"owner:{OWNER}:own-a", True),
        (f"owner:{OWNER}", True),  # the form without a record of a release before
        (f"owner:{OWNER}:own-b", False),
        ("owner:another", False),
        ("entry:sub-a", False),
        ("relay", False),
        (access.HELD_NONE, False),
        (None, False),
    ],
)
def test_the_holder_a_row_keeps_is_the_one_of_a_delivery(kept: str | None, same: bool) -> None:
    """`access.same_holder`; an owner alone is no other owner's record; a delivery without a record is only itself."""
    assert access.same_holder(kept, f"owner:{OWNER}:own-a") is same
    assert access.same_holder(kept, f"owner:{OWNER}") is (kept == f"owner:{OWNER}")
    assert access.same_holder(kept, "entry:sub-a") is (kept == "entry:sub-a")


def test_only_a_change_of_owner_or_record_changes_the_holder() -> None:
    """`gateways.changes_holder`: another owner, another known record, another entry of the organization's pool or a
    move between the pool and an owner's record (the first program's switch); never a new version of the same record
    or entry, a record that is not known on one side or the relay form. Without a stamp in this daemon it knows
    nothing: the holder of the session's last delivery decides then (`gateways._same_holder_kept`, `held_holder`),
    tested over the real path by the restart tests of `test_orders.py`
    (`test_after_a_restart_a_refused_delivery_of_another_holder_withdraws_the_access` and the ones after it)."""
    from agent_runner.model import gateways  # noqa: PLC0415

    own = access.Stamp(access="subscription", owner_id=OWNER, version=5, record="own-a")
    org = access.Stamp(access="subscription", owner_id=desired().org_id, version=5, record=ORG_RECORD)
    assert gateways.changes_holder(own, org)
    assert gateways.changes_holder(org, own)
    assert gateways.changes_holder(own, replace(own, record="own-b"))
    assert not gateways.changes_holder(own, replace(own, version=6))
    assert not gateways.changes_holder(replace(own, record=None), replace(own, version=6))
    assert not gateways.changes_holder(None, own)
    pooled = replace(own, record=None, operator=("sub-x", (0, 0, 1, 0)))
    assert gateways.changes_holder(own, pooled)  # the own subscription to an entry of the pool
    assert gateways.changes_holder(pooled, own)
    assert gateways.changes_holder(pooled, replace(pooled, operator=("sub-y", (0, 0, 1, 0))))
    assert not gateways.changes_holder(pooled, replace(pooled, operator=("sub-x", (0, 0, 2, 0))))  # renewed
    assert not gateways.changes_holder(replace(own, grant=""), org)


@pytest.mark.parametrize(
    ("stamp", "holder"),
    [
        (access.Stamp(access="subscription", owner_id=OWNER), "owner:" + OWNER),  # the record is not known
        (access.Stamp(access="api_key", owner_id=OWNER, record="key-a"), "owner:" + OWNER + ":key-a"),
        (access.Stamp(access="subscription", owner_id=OWNER, version=5, record="own-a"), "owner:" + OWNER + ":own-a"),
        (access.Stamp(access="subscription", owner_id=OWNER, operator=("sub-a", (0, 0, 1, 0))), "entry:sub-a"),
        (access.Stamp(access="subscription", owner_id=OWNER, grant="g"), "relay"),  # the relay form: no secret
    ],
)
def test_the_holder_a_session_keeps_names_no_secret(stamp: access.Stamp, holder: str) -> None:
    """`access.holder_of`, the holder `runner.session.held_holder` keeps for a delivery (`gateways._deliver`; the
    restart tests of `test_orders.py` run it over the real path): an entry of the pool by its name, the relay form,
    else the owner and the record - never a secret or a version, so a renewal of the same record or
    entry names the same holder."""
    assert access.holder_of(stamp) == holder
    assert access.holder_of(replace(stamp, version=9)) == holder
    assert access.HELD_NONE == ""


@pytest.mark.parametrize("first", ["refused", "unreachable"])
@pytest.mark.parametrize("withdrawal", ["ok", "unreachable"])
def test_an_undelivered_change_of_owner_never_leaves_the_former_credential_live(
    org_cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch, first: str, withdrawal: str
) -> None:
    """Second review of #2302, finding 3: the gateway holds the owner's own login and the order names the
    organization's record, which opens here; the guest refuses its credential, or its answer never comes. The former
    owner's credential is never left live: the access is withdrawn at once (`UNDELIVERED`) - the stamp gone, the
    session marked withdrawn, the withdrawn credential put. A guest that takes the withdrawal is paused as every
    withdrawal is (the next order is provisioned at its resume); one that does not confirm it either is never paused:
    the session fails and its guest is stopped."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    from agent_runner.model import gateways  # noqa: PLC0415

    given = orders.Order(seq=7, kind="subscription", source=orders.SHARED, subscription_id=ORG_RECORD)
    env, session = _renewal_env(monkeypatch, given)
    delivered = _guest(monkeypatch, env, [first, withdrawal])
    paused: list[str] = []
    failed: list[tuple[str, str]] = []
    stopped: list[str] = []

    @asynccontextmanager
    async def transaction() -> Any:
        yield None

    async def pause(_env: Any, found: Any) -> bool:
        paused.append(found.id)
        return True

    async def fail(_conn: Any, _outbox: Any, session_id: str, reason: str, *, at: Any) -> str:
        failed.append((session_id, reason))
        return "failed"

    async def stop(_env: Any, session_id: str) -> None:
        stopped.append(session_id)

    monkeypatch.setattr(gateways, "_paused", pause)
    monkeypatch.setattr(gateways, "fail", fail)
    monkeypatch.setattr(gateways, "stop_guest", stop)
    env.transaction, env.outbox, env.at = transaction, None, (lambda: 0.0)
    own = access.Stamp(access="subscription", owner_id=OWNER, version=5, record="own-a")
    access.provisions(env.context).stamps[session.id] = own
    asyncio.run(gateways.refresh(env, session))
    assert delivered[0]["auth_value"] == "Bearer " + TOKEN  # the organization's login, not taken
    assert "withdrawn" in delivered[1]["auth_value"]
    assert len(delivered) == 2
    assert session.id not in access.provisions(env.context).stamps
    assert session.id in access.provisions(env.context).withdrawn
    if withdrawal == "ok":
        assert (paused, failed, stopped) == ([session.id], [], [])
    else:
        assert (paused, failed, stopped) == ([], [(session.id, access.UNAVAILABLE)], [session.id])
    # withdrawn: a later renewal puts nothing
    asyncio.run(gateways.refresh(env, session))
    assert len(delivered) == 2


def _purge_world(
    monkeypatch: pytest.MonkeyPatch,
    stamp: access.Stamp | None,
    *,
    bound: object = None,
    sessions: list[Any] | None = None,
) -> tuple[Any, list[tuple[str, str]]]:
    """Live second-program sessions (`sessions`, by default `s1` of `OWNER` on `subscription`) of which `s1`'s gateway
    holds `stamp` (None: nothing provisioned in this daemon), bound to `bound` of the pool (None: unbound); the
    withdrawals `on_purge` makes, and the access each one names in `context.withdrawn_access`. The stored session row
    (`records.get`) is the session's snapshot. Only the guest's side of a withdrawal (`_withdraw`) is replaced: the
    lock, the holder, the access kind and the mark are the real ones."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    from agent_runner.model import gateways, operator  # noqa: PLC0415
    from agent_runner.subagents import guest_features  # noqa: PLC0415

    context = SimpleNamespace(withdrawn_access={})
    found = sessions or [_Live("s1", OWNER)]
    if stamp is not None:
        access.provisions(context).stamps["s1"] = stamp
    done: list[tuple[str, str]] = []

    @asynccontextmanager
    async def transaction() -> Any:
        yield None

    env = SimpleNamespace(context=context, db=None, wall=lambda: None, clock=lambda: 0.0, transaction=transaction)

    async def live(_env: Any, _busy: set[str]) -> list[Any]:
        return list(found)

    async def row(_conn: Any, session_id: str) -> Any:
        return next((item for item in found if item.id == session_id), None)

    async def family(_env: Any, _session: Any) -> str:
        return provision.OPENAI

    async def binding(_context: Any, _session_id: str) -> object:
        return bound

    async def withdraw(_env: Any, session: Any, cause: str) -> None:
        done.append((session.id, cause))
        context.withdrawn_access[session.id] = session.model_access

    # the holder of a session's last delivery (`access.keep_held`, `access.held`): this world has no store,
    # so the session's row is a dict of the context
    context.held, context.held_kind = {}, {}

    async def keep_held(
        _env: Any, session_id: str, holder: str | None, kind: str | None = None, **_confirmed: bool
    ) -> None:
        context.held[session_id], context.held_kind[session_id] = holder, kind

    async def held(_env: Any, session_id: str) -> str | None:
        found_holder: str | None = context.held.get(session_id)
        return found_holder

    async def held_access(_env: Any, session_id: str) -> str | None:
        found_kind: str | None = context.held_kind.get(session_id)
        return found_kind

    monkeypatch.setattr(access, "keep_held", keep_held)
    monkeypatch.setattr(access, "held", held)
    monkeypatch.setattr(access, "held_access", held_access)
    monkeypatch.setattr(access, "backfilled", unguessed)
    monkeypatch.setattr(served, "note", noted)
    monkeypatch.setattr(guest_features, "current_guest", older_guest)
    monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=env, tasks={}))
    monkeypatch.setattr(gateways, "live_sessions", live)
    monkeypatch.setattr(session_records, "get", row)
    monkeypatch.setattr(gateways, "family_of_session", family)
    monkeypatch.setattr(operator, "bound", binding)
    monkeypatch.setattr(gateways, "_withdraw", withdraw)

    # without a store every record but a purged one counts as cached (`context.gone`: records this device no longer
    # caches)
    context.gone = set()

    async def cached_record(_env: Any, _owner: str, _found: tuple[str, str], record: str) -> bool:
        return record not in context.gone

    monkeypatch.setattr(gateways, "_cached_record", cached_record)
    return context, done


def test_a_purge_withdraws_the_record_the_gateway_holds_not_the_sessions_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2227: a member's session on the organization's record keeps it when the member's own login is
    purged (also a transfer's notice), and a purge of the organization's record withdraws it (`gateways.holding`)."""
    from agent_runner.model import gateways  # noqa: PLC0415

    org = desired().org_id
    context, done = _purge_world(monkeypatch, access.Stamp(access="subscription", owner_id=org, version=5))
    asyncio.run(gateways.on_purge(context, OWNER, "openai_subscription"))
    assert done == []
    asyncio.run(gateways.on_purge(context, org, "openai_subscription"))
    assert done == [("s1", "credential_deleted")]


@pytest.mark.parametrize("restarted", [False, True])
def test_a_purge_of_one_record_leaves_the_sessions_of_another_alone(
    monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """ADR-1882 as amended on 2026-12-24: an organization holds several records of the second program. A purge names the
    record it deleted, so a session whose gateway holds another one of the organization keeps it - by its stamp, or
    after a restart of the daemon (`restarted`) by the holder its row keeps -, unless this device caches that one no
    more; a purge of the held record withdraws exactly the sessions that hold it."""
    from agent_runner.model import gateways  # noqa: PLC0415

    org = desired().org_id
    stamp = access.Stamp(access="subscription", owner_id=org, version=5, record="record-a")

    def world() -> tuple[Any, list[tuple[str, str]]]:
        context, done = _purge_world(monkeypatch, None if restarted else stamp)
        context.held["s1"], context.held_kind["s1"] = access.holder_of(stamp), "subscription"
        return context, done

    context, done = world()
    asyncio.run(gateways.on_purge(context, org, "openai_subscription", "record-b"))
    assert done == []
    asyncio.run(gateways.on_purge(context, org, "openai_subscription", "record-a"))
    assert done == [("s1", "credential_deleted")]
    context, done = world()
    context.gone.add("record-a")  # its own purge was missed: the session holds no cached record of the organization
    asyncio.run(gateways.on_purge(context, org, "openai_subscription", "record-b"))
    assert done == [("s1", "credential_deleted")]


@pytest.mark.parametrize(
    ("stamp", "withdrawn"),
    [
        (None, True),  # nothing provisioned in this daemon yet: the session's owner, the rule before
        (access.Stamp(access="subscription", owner_id=OWNER, version=2), True),  # the own record
        (access.Stamp(access="subscription", owner_id=OWNER, grant=""), True),  # the relay form: the owner's rule
        (access.Stamp(access="subscription", owner_id=OWNER, operator=("sub-x", None)), False),  # type: ignore[arg-type]
    ],
)
def test_a_purge_of_the_owners_record_by_the_provisioning_the_gateway_holds(
    monkeypatch: pytest.MonkeyPatch, stamp: access.Stamp | None, withdrawn: bool
) -> None:
    """`gateways.holding` for every other form: no stamp and the relay form take the session's owner, the own record its
    stamp's owner, and an entry of the organization's pool names nobody here (its binding has its own rule)."""
    from agent_runner.model import gateways  # noqa: PLC0415

    context, done = _purge_world(monkeypatch, stamp)
    asyncio.run(gateways.on_purge(context, OWNER, "openai_subscription"))
    assert done == ([("s1", "credential_deleted")] if withdrawn else [])
    assert ("s1" in access.provisions(context).withdrawn) is withdrawn
    session: Any = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription")
    bare: Any = SimpleNamespace(context=None)
    assert asyncio.run(gateways.holding(bare, session)).owner(session) == OWNER
    # a second purge of a withdrawn session withdraws nothing again
    asyncio.run(gateways.on_purge(context, OWNER, "openai_subscription"))
    assert done == ([("s1", "credential_deleted")] if withdrawn else [])


@pytest.mark.parametrize("stamp", [access.Stamp(access="subscription", owner_id=OWNER, version=2), None])
def test_a_purge_follows_the_installed_holder_not_a_binding_made_before_its_delivery(
    monkeypatch: pytest.MonkeyPatch, stamp: access.Stamp | None
) -> None:
    """Review 2 of #2334 at 0246740c, finding 2: an order binds the session to an entry of the pool before its delivery
    (`operator.bind` in `gateways._ordered_entry`, `access.on_entry`), so a binding proves no completed change. A
    session whose installed holder is the purged owner's record - the confirmed stamp, or without one the holder its row
    keeps, here not known - is withdrawn despite the binding; a purge of another access kind (`api_key`) leaves it."""
    from agent_runner.model import gateways  # noqa: PLC0415

    context, done = _purge_world(monkeypatch, stamp, bound="sub-x")
    asyncio.run(gateways.on_purge(context, OWNER, "openai_api_key"))
    assert done == []
    asyncio.run(gateways.on_purge(context, OWNER, "openai_subscription"))
    assert done == [("s1", "credential_deleted")]
    assert access.provisions(context).withdrawn == {"s1"}


KIND_SUB = "openai_subscription"


def _in_flight(
    monkeypatch: pytest.MonkeyPatch, before: access.Stamp, after: access.Stamp, *, inline: str | None = None
) -> tuple[Any, Any, list[tuple[str, str]], asyncio.Event, asyncio.Event]:
    """A renewal of `s1` (the real `gateways.refresh` and `_renew`) whose gateway holds `before` and whose order
    names `after`: `target` signals `started` and holds the installation in flight until `release` is set (`inline`:
    instead, a purge of that owner arrives inside the renewal itself, as from a fetch of `target`). The session's
    snapshot (the live list and its stored row) names the access of `before`, as before the renewal."""
    from agent_runner.model import gateways, orders, revocation  # noqa: PLC0415

    session = _Live("s1", OWNER, before.access)
    context, done = _purge_world(monkeypatch, before, sessions=[session])
    service = gateways.running_service(context)
    assert service is not None
    env = service.env
    started, release = asyncio.Event(), asyncio.Event()

    async def misbound(_env: Any, _session: Any) -> bool:
        return False

    async def target(_env: Any, _session: Any, _read: Any) -> tuple[access.Stamp, dict[str, Any]]:
        started.set()
        if inline is not None:
            await gateways.on_purge(context, inline, "openai_subscription")
        else:
            await release.wait()
        return after, {"auth_value": "Bearer " + TOKEN}

    async def put(_env: Any, _session: Any, _body: Any) -> bool:
        return True

    async def taken(*_args: Any) -> None:
        return None

    monkeypatch.setattr(gateways, "_ended_misbound", misbound)
    monkeypatch.setattr(gateways, "read_order", lambda _env, _session: (desired(), None))
    monkeypatch.setattr(gateways, "target", target)
    monkeypatch.setattr(gateways, "put", put)
    monkeypatch.setattr(gateways, "taken", taken)
    monkeypatch.setattr(gateways, "note_order", lambda *_args: None)
    monkeypatch.setattr(orders, "provisioned", lambda *_args: None)
    monkeypatch.setattr(revocation, "provisioned", lambda *_args: None)
    monkeypatch.setattr(gateways, "_line", lambda *_args: None)
    return env, session, done, started, release


@pytest.mark.parametrize(
    ("purged", "withdrawn"),
    [
        ("own", False),  # the record the renewal leaves: the organization's record it installs stays
        ("org", True),  # the record the renewal installs: withdrawn on the stamp the renewal stored
    ],
)
def test_a_purge_during_a_switch_from_the_own_record_to_the_organizations_waits_for_it(
    monkeypatch: pytest.MonkeyPatch, purged: str, withdrawn: bool
) -> None:
    """Review 2 of #2266: a renewal switches the gateway from the owner's own record to the organization's one and
    holds that installation in flight while a purge arrives. The purge decides the holder under the session's lock
    (`gateways.session_lock`), so it waits for the renewal: a purge of the own record (the move's notice) never
    withdraws the organization's credential just installed, and a purge of the organization's record is never skipped
    because the gateway still held the own one when the purge began."""
    from agent_runner.model import gateways  # noqa: PLC0415

    org = desired().org_id
    own = access.Stamp(access="subscription", owner_id=OWNER, version=5)
    incoming = access.Stamp(access="subscription", owner_id=org, version=5)
    env, session, done, started, release = _in_flight(monkeypatch, own, incoming)

    async def scene() -> None:
        renewal = asyncio.create_task(gateways.refresh(env, session))
        await started.wait()
        purge = asyncio.create_task(gateways.on_purge(env.context, OWNER if purged == "own" else org, KIND_SUB))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not purge.done()  # it waits for the session's lock the renewal holds
        assert done == []
        release.set()
        await asyncio.wait_for(asyncio.gather(renewal, purge), timeout=5)

    asyncio.run(scene())
    assert access.provisions(env.context).stamps["s1"] == incoming
    assert done == ([("s1", "credential_deleted")] if withdrawn else [])


def test_a_purge_during_a_switch_from_the_organizations_record_to_the_own_one_waits_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The way back: the renewal installs the owner's own record while the organization's record is purged (the
    move back's notice): the own credential just installed stays."""
    from agent_runner.model import gateways  # noqa: PLC0415

    org = desired().org_id
    outgoing = access.Stamp(access="subscription", owner_id=org, version=5)
    own = access.Stamp(access="subscription", owner_id=OWNER, version=6)
    env, session, done, started, release = _in_flight(monkeypatch, outgoing, own)

    async def scene() -> None:
        renewal = asyncio.create_task(gateways.refresh(env, session))
        await started.wait()
        purge = asyncio.create_task(gateways.on_purge(env.context, org, KIND_SUB))
        await asyncio.sleep(0)
        assert not purge.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(renewal, purge), timeout=5)

    asyncio.run(scene())
    assert access.provisions(env.context).stamps["s1"] == own
    assert done == []


def test_a_purge_inside_the_renewal_of_the_same_session_takes_no_second_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """A purge listener that runs inside the renewal of the same session (a fetch of `target` purged the record) never
    waits for the lock its own task holds (`session_lock` is held once per task): it decides on the stamp the gateway
    holds, withdraws it, and the renewal then installs nothing."""
    from agent_runner.model import gateways  # noqa: PLC0415

    own = access.Stamp(access="subscription", owner_id=OWNER, version=5)
    incoming = access.Stamp(access="subscription", owner_id=desired().org_id, version=5)
    env, session, done, _started, _release = _in_flight(monkeypatch, own, incoming, inline=OWNER)
    asyncio.run(asyncio.wait_for(gateways.refresh(env, session), timeout=5))
    assert done == [("s1", "credential_deleted")]
    assert access.provisions(env.context).stamps["s1"] == own  # `_withdraw` is replaced here; nothing was installed
    assert "s1" in access.provisions(env.context).withdrawn


def test_two_renewals_whose_purges_name_each_other_never_wait_for_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2266 at 9974eb5: the renewals of `s1` and `s2` run at the same time, each holds its session's lock,
    and each one's fetch purges a record of `OWNER` (the cache awaits its listeners inside the renewal). A listener
    inside one renewal takes no other session's lock: it decides its own session at once and leaves the other one to a
    task of its own (`Provisions.later`), which takes that session's lock once its renewal ended - so both callbacks in
    flight end, no purge is lost, and each session is withdrawn exactly once."""
    from agent_runner.model import gateways, orders, revocation  # noqa: PLC0415

    sessions = [_Live("s1", OWNER), _Live("s2", OWNER)]
    own = access.Stamp(access="subscription", owner_id=OWNER, version=5)
    incoming = access.Stamp(access="subscription", owner_id=desired().org_id, version=5)
    context, done = _purge_world(monkeypatch, own, sessions=sessions)
    access.provisions(context).stamps["s2"] = own
    service = gateways.running_service(context)
    assert service is not None
    started = {item.id: asyncio.Event() for item in sessions}
    later: list[int] = []

    async def target(_env: Any, session: Any, _read: Any) -> tuple[access.Stamp, dict[str, Any]]:
        started[session.id].set()
        for event in started.values():
            await event.wait()  # both renewals hold their locks now
        await gateways.on_purge(context, OWNER, KIND_SUB)
        later.append(len(access.provisions(context).later))
        return incoming, {"auth_value": "Bearer " + TOKEN}

    async def put(_env: Any, _session: Any, _body: Any) -> bool:
        return True

    async def misbound(_env: Any, _session: Any) -> bool:
        return False

    monkeypatch.setattr(gateways, "_ended_misbound", misbound)
    monkeypatch.setattr(gateways, "read_order", lambda _env, _session: (desired(), None))
    monkeypatch.setattr(gateways, "target", target)
    monkeypatch.setattr(gateways, "put", put)
    monkeypatch.setattr(orders, "provisioned", lambda *_args: None)
    monkeypatch.setattr(revocation, "provisioned", lambda *_args: None)
    monkeypatch.setattr(gateways, "_line", lambda *_args: None)

    async def scene() -> None:
        renewals = [asyncio.create_task(gateways.refresh(service.env, item)) for item in sessions]  # type: ignore[arg-type]
        await asyncio.wait_for(asyncio.gather(*renewals), timeout=5)
        await asyncio.wait_for(asyncio.gather(*access.provisions(context).later), timeout=5)

    asyncio.run(scene())
    assert later == [1, 2]  # each listener left the other session to a task of its own
    assert sorted(done) == [("s1", "credential_deleted"), ("s2", "credential_deleted")]
    assert access.provisions(context).later == set()
    assert access.provisions(context).stamps == {"s1": own, "s2": own}  # neither renewal installed after its purge


def test_a_purge_inside_a_refresh_of_the_pool_waits_for_no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh of the pool reads a deleted record, and a renewal that holds the lock of `s1` waits for that very
    refresh: the listener leaves `s1` to a task of its own, so both end, and `s1` is withdrawn after its renewal."""
    from agent_runner.model import gateways, operator  # noqa: PLC0415

    own = access.Stamp(access="subscription", owner_id=OWNER, version=5)
    context, done = _purge_world(monkeypatch, own, sessions=[_Live("s1", OWNER)])
    pool = operator.Pool()
    setattr(context, operator.ATTRIBUTE, pool)
    monkeypatch.setattr(gateways, "_line", lambda *_args: None)

    async def scene() -> None:
        renewing = asyncio.Event()

        async def renewal() -> None:
            async with gateways.session_lock(context, "s1"):
                renewing.set()
                async with pool.refreshing:
                    assert done == []

        async with pool.refreshing:
            waiting = asyncio.create_task(renewal())
            await renewing.wait()
            await gateways.on_purge(context, OWNER, KIND_SUB)
        await waiting
        await asyncio.gather(*access.provisions(context).later)

    asyncio.run(asyncio.wait_for(scene(), timeout=5))
    assert done == [("s1", "credential_deleted")]


def test_a_purge_left_to_a_task_that_fails_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A purge left to a task of its own (`gateways._later`) that fails is logged (`purge_failed`), leaves
    `Provisions.later` and stays in `Provisions.purges`; one that succeeds leaves `later` as well."""
    from agent_runner.model import gateways  # noqa: PLC0415

    context, _done = _purge_world(monkeypatch, None)
    service = gateways.running_service(context)
    assert service is not None
    lines: list[str] = []

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("store")

    monkeypatch.setattr(gateways, "_line", lambda _env, text: lines.append(text))
    monkeypatch.setattr(gateways, "_purge_one", broken)

    async def scene() -> None:
        gateways._later(context, service.env, _Live("s1", OWNER), OWNER, (provision.OPENAI, "subscription"))  # type: ignore[arg-type]
        await asyncio.gather(*access.provisions(context).later, return_exceptions=True)
        await asyncio.sleep(0)

    asyncio.run(scene())
    assert lines == ["purge_failed session_id=s1 error=RuntimeError retry=true"]
    assert access.provisions(context).later == set()
    # the purge stays as the session's obligation for the next renewal of all sessions (`gateways.retry_purges`)
    assert access.provisions(context).purges == {"s1": {(OWNER, provision.OPENAI, "subscription", None)}}
    access.provisions(context).purges.clear()

    # the task starts in a fresh context: it inherits none of the listener's held locks (`gateways._HELD`)
    seen: list[frozenset[str]] = []

    async def record(*_args: Any, **_kwargs: Any) -> None:
        seen.append(gateways._HELD.get())

    monkeypatch.setattr(gateways, "_purge_one", record)

    async def inside() -> None:
        async with gateways.session_lock(context, "s0"):
            gateways._later(context, service.env, _Live("s1", OWNER), OWNER, (provision.OPENAI, "subscription"))  # type: ignore[arg-type]
        await asyncio.gather(*access.provisions(context).later)

    asyncio.run(inside())
    assert seen == [frozenset()]


def test_a_purge_outside_a_renewal_waits_for_no_session_that_cannot_hold_the_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cache deleted the record before the listener runs: a session of another owner with no renewal in flight is
    not waited for (its lock is held elsewhere and stays held), and the owner's own session is decided at once."""
    from agent_runner.model import gateways  # noqa: PLC0415

    sessions = [_Live("s1", OWNER), _Live("s2", "other")]
    context, done = _purge_world(monkeypatch, access.Stamp(access="subscription", owner_id=OWNER), sessions=sessions)
    access.provisions(context).stamps["s2"] = access.Stamp(access="subscription", owner_id="other")

    async def scene() -> None:
        busy = access.provisions(context).lock("s3")  # another session's renewal elsewhere
        await busy.acquire()
        await asyncio.wait_for(gateways.on_purge(context, OWNER, KIND_SUB), timeout=5)
        busy.release()

    asyncio.run(scene())
    assert done == [("s1", "credential_deleted")]
    assert access.provisions(context).later == set()


@pytest.mark.parametrize(
    ("before", "after", "purged", "withdrawn"),
    [
        ("api_key", "subscription", "openai_subscription", "subscription"),  # the kind installed: withdrawn as such
        ("api_key", "subscription", "openai_api_key", None),  # the kind it left: the new one stays
        ("subscription", "api_key", "openai_api_key", "api_key"),
        ("subscription", "api_key", "openai_subscription", None),
    ],
)
def test_a_purge_during_a_switch_of_the_access_kind_follows_the_kind_installed(
    monkeypatch: pytest.MonkeyPatch, before: str, after: str, purged: str, withdrawn: str | None
) -> None:
    """Review 2 of #2266 at 9974eb5: a subagent's gateway switches between `api_key` and `subscription` in place
    (`_other_kind`, `taken`) while the live list and the stored row still name the kind it leaves. A purge during that
    installation is decided on the kind the renewal installed (`Stamp.access` under the session's lock): a purge of that
    kind withdraws it and names it, a purge of the kind it left changes nothing."""
    from agent_runner.model import gateways  # noqa: PLC0415

    old = access.Stamp(access=before, owner_id=OWNER, version=5)
    new = access.Stamp(access=after, owner_id=OWNER, version=1)
    env, session, done, started, release = _in_flight(monkeypatch, old, new)
    assert session.model_access == before

    async def scene() -> None:
        renewal = asyncio.create_task(gateways.refresh(env, session))
        await started.wait()
        purge = asyncio.create_task(gateways.on_purge(env.context, OWNER, purged))
        await asyncio.sleep(0)
        assert not purge.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(renewal, purge), timeout=5)

    asyncio.run(scene())
    assert access.provisions(env.context).stamps["s1"] == new
    assert done == ([("s1", "credential_deleted")] if withdrawn else [])
    assert env.context.withdrawn_access == ({"s1": withdrawn} if withdrawn else {})


def test_a_purge_without_a_stamp_reads_the_access_of_the_stored_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing provisioned in this daemon yet (no stamp): the access kind is the session's stored row's, and a session
    whose row is gone is withdrawn from nothing."""
    from agent_runner.model import gateways  # noqa: PLC0415

    sessions = [_Live("s1", OWNER, "api_key")]
    context, done = _purge_world(monkeypatch, None, sessions=sessions)
    asyncio.run(gateways.on_purge(context, OWNER, KIND_SUB))
    assert done == []
    asyncio.run(gateways.on_purge(context, OWNER, "openai_api_key"))
    assert (done, context.withdrawn_access) == ([("s1", "credential_deleted")], {"s1": "api_key"})

    async def gone(_conn: Any, _session_id: str) -> None:
        return None

    other, untouched = _purge_world(monkeypatch, None)
    monkeypatch.setattr(session_records, "get", gone)
    asyncio.run(gateways.on_purge(other, OWNER, KIND_SUB))
    assert untouched == []


def test_the_stored_program_wins_over_an_entry_the_hub_no_longer_lists(
    cached: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session of the second program the hub does not list any more (`desired_of` falls back to the local row, which
    names no program): the program this device provisioned it for decides its family - for the withdrawal (the body
    names the family's wire, so the guest takes it and the key leaves the gateway at once) and for the renewal, which
    keeps what the gateway holds rather than open the first program's record."""
    from agent_runner.model import gateways  # noqa: PLC0415

    env = SimpleNamespace(db=None, context=SimpleNamespace(config=None), catalog=load_catalog(None))
    session = SimpleNamespace(id="s1", model_access="api_key", owner_id=OWNER)
    unlisted = desired(None, with_program=False)
    monkeypatch.setattr(gateways, "desired_of", lambda _env, _session: unlisted)
    cached["program"] = "codex-app-server"
    assert asyncio.run(gateways.family_of_session(env, session)) == provision.OPENAI  # type: ignore[arg-type]
    cached["rows"]["openai_api_key"] = (2, {})
    assert asyncio.run(gateways.owner_target(env, session, unlisted)) == gateways.KEEP  # type: ignore[arg-type]
    assert "anthropic_api_key" not in cached["asked"]
    cached["program"] = None  # nothing stored: the entry decides, the first program's family for none
    assert asyncio.run(gateways.family_of_session(env, session)) == provision.CLAUDE  # type: ignore[arg-type]
    monkeypatch.setattr(gateways, "desired_of", lambda _env, _session: desired())
    assert asyncio.run(gateways.family_of_session(env, session)) == provision.OPENAI  # type: ignore[arg-type]


def test_a_record_of_the_family_that_does_not_open_now_keeps_the_gateways_credential(
    cached: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new version that does not open on this device right now (a key not held yet, a fetch failure) is no deleted
    credential: the gateway keeps what it holds (`KEEP`), as for the first program's records."""
    from agent_runner.model import gateways  # noqa: PLC0415

    async def unusable(_env: Any, _owner: str, _kind: str) -> str:
        return access.UNUSABLE

    monkeypatch.setattr(access, "owner_opened", unusable)
    env = SimpleNamespace(db=None, context=SimpleNamespace(config=None), catalog=load_catalog(None))
    session = SimpleNamespace(id="s1", model_access="subscription", owner_id=OWNER)
    cached["rows"]["openai_subscription"] = (5, {})
    assert asyncio.run(gateways.owner_target(env, session, desired())) == gateways.KEEP  # type: ignore[arg-type]


@pytest.mark.parametrize(("program", "withdrawn"), [("codex-app-server", True), ("claude-code", False)])
def test_a_deleted_record_is_withdrawn_only_from_the_sessions_of_its_family(
    monkeypatch: pytest.MonkeyPatch, program: str, withdrawn: bool
) -> None:
    """A deleted `openai_subscription` takes the access of the owner's second-program sessions on `subscription`, never
    of a first-program session on the same access kind (`gateways.on_purge`)."""
    from agent_runner.model import gateways  # noqa: PLC0415

    async def family(_env: Any, _session: Any) -> str:
        return provision.family_of(program) or provision.CLAUDE

    sessions = [_Live("s1", OWNER), _Live("s2", "other")]
    context, done = _purge_world(monkeypatch, None, sessions=sessions)
    monkeypatch.setattr(gateways, "family_of_session", family)
    asyncio.run(gateways.on_purge(context, OWNER, "openai_subscription"))
    assert done == ([("s1", "credential_deleted")] if withdrawn else [])
    asyncio.run(gateways.on_purge(context, OWNER, "github"))  # no model credential: nothing
    assert len(done) == (1 if withdrawn else 0)


def test_a_login_of_the_family_names_the_record_and_version_its_secret_opened_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #2311 at 1c9925ac: the ID, version and signature of a further family's own record are those of
    the very record the secret was opened from (`cache.opened_copy`), never a second read of the cache that a fetch may
    have moved meanwhile - the cached row is not read at all."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    @asynccontextmanager
    async def opened_copy(_context: Any, _owner: str, _kind: str) -> Any:
        login = {"token": TOKEN, "refresh_token": "r", "account_id": ACCOUNT, "kind": "oauth_login"}
        yield {"header": {"id": ORG_RECORD, "version": 3}, "sig": "signature"}, login

    async def row(_conn: Any, _owner: str, _kind: str) -> Any:
        raise AssertionError("the cached row was read again")

    monkeypatch.setattr(cache, "opened_copy", opened_copy)
    monkeypatch.setattr(cache, "cached", row)
    env = SimpleNamespace(context=SimpleNamespace(pool=None), log=lambda _text: None)
    found = asyncio.run(access.owner_opened(env, OWNER, "openai_subscription"))
    assert found == access.Opened(TOKEN, 3, ACCOUNT, ORG_RECORD, "signature")


def test_the_programs_own_access_has_no_access_key() -> None:
    env = SimpleNamespace(device_kind="org", device_id="d")
    assert ordered.key_of(env, desired(), order("subscription")) is None
    assert ordered.key_of(env, desired(None, with_program=False), order("subscription")) is not None
