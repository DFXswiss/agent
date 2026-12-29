"""U-HUB-dfx-app (ADR-1778 section 9): the organization's explicit authorization of one more installation of its
record's App for the central builds' head read (`PUT /v1/github-identities/{id}/head-read-installation`,
`dfx_app.binding.HEAD_READ_BOUND`), and its use decided from the current rows (`centralbuilds.jobs.head_allowed`).

On the real database, synthetic data only: the admin's authorization and its audit row, the organization's own
chosen installation untouched by it, a repeat that records nothing, withdrawal, the record's removal, another App on
the record, another organization, a private organization, a personal record, two records with different
authorizations (ambiguous), every refusal of the route (a member, a stranger, one value without the other, the
record's own installation or account again, a record without an App), the route absent while its switch is off, and
the head read allowed only by the current setting and authorization - also while the projected list lags them.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.centralbuilds import jobs as builds
from agent_hub.centralbuilds import store as build_store
from agent_hub.centralbuilds.jobs import head_allowed
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import GITHUB_APP, GITHUB_ENABLEMENT, GITHUB_IDENTITIES
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.binding import Binding, head_read_bound, org_bound
from agent_hub.dfx_app.identity import load
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppProvider
from agent_hub.features import CENTRAL_BUILDS, HEAD_READ_INSTALLATION, Switches
from agent_hub.scheduler import settings as scheduler_settings
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.dfx_app.support import INSTALLATION, PRD
from tests.platform.hub.dfx_app.test_head_read import RECIPE_HEAD, Accounts
from tests.platform.hub.github.support import Studio

APP_ID: int = load().app_id
SLUG: str = load().slug
APP: dict[str, Any] = {"app_id": APP_ID, "slug": SLUG}
CHOICE: dict[str, Any] = {"installation_id": 4242, "account_id": 1001}
SECOND: dict[str, Any] = {"installation_id": 7373, "account_id": 3003}
NONE: dict[str, Any] = {"installation_id": None, "account_id": None}
RECIPE = "recipe-org/image-recipe"


def _put(studio: Studio, record: dict[str, Any], expected: int, app: dict[str, Any] | None) -> None:
    body: dict[str, Any] = {
        "owner_id": record["header"]["owner"],
        "record": record,
        "expected_version": expected,
        "key": studio.key(record["header"]["epoch"]),
    }
    if app is not None:
        body["app"] = app
    response = studio.scene.admin.browser.put(f"/v1/github-identities/{record['header']['id']}", json=body)
    assert response.status_code == 200, response.text


def _company_with_app(studio: Studio) -> str:
    studio.announce(features=(GITHUB_IDENTITIES, GITHUB_ENABLEMENT, GITHUB_APP))
    record = studio.company()
    _put(studio, record, 0, APP)
    return str(record["header"]["id"])


def _authorize(studio: Studio, record_id: str, body: dict[str, Any], *, caller: Any = None) -> Any:
    found = caller or studio.scene.admin
    return found.browser.put(f"/v1/github-identities/{record_id}/head-read-installation", json=body)


def _raw_app(studio: Studio, owner: str, head: tuple[int, int] | None, *, owner_kind: str = "org") -> str:
    record = studio.raw_identity(owner, owner_kind=owner_kind)
    studio.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, head_read_installation_id,"
        " head_read_account_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        record,
        APP_ID,
        SLUG,
        studio.scene.admin.id,
        studio.hub.clock(),
        None if head is None else head[0],
        None if head is None else head[1],
    )
    return record


def _org_of(studio: Studio, user: str) -> str:
    [(org_id,)] = studio.rows("SELECT org_id FROM hub.org_member WHERE principal_id = %s AND removed_seq IS NULL", user)
    return str(org_id)


def test_the_admin_authorizes_the_head_read_installation_beside_the_chosen_one(studio: Studio) -> None:
    bound, chosen = head_read_bound(studio.hub.pool), org_bound(studio.hub.pool)
    record_id = _company_with_app(studio)
    assert bound(studio.org, APP_ID) is None
    chosen_response = studio.scene.admin.browser.put(f"/v1/github-identities/{record_id}/installation", json=CHOICE)
    assert chosen_response.status_code == 200, chosen_response.text
    response = _authorize(studio, record_id, SECOND)
    assert (response.status_code, response.json()) == (200, {"app_id": APP_ID, **SECOND})
    assert bound(studio.org, APP_ID) == Binding(7373, 3003)
    # the organization's own chosen installation is untouched by it
    assert chosen(studio.org, APP_ID) == Binding(4242, 1001)
    [(_kind, _actor, _device, target_kind, target_id, detail)] = studio.audit("github.head_read_installation")
    assert (target_kind, target_id, detail) == ("credential", record_id, {"app_id": APP_ID, **SECOND})
    assert len(studio.audit("github.installation")) == 1
    # an identical repeat changes nothing and records nothing
    assert _authorize(studio, record_id, SECOND).json() == {"app_id": APP_ID, **SECOND}
    assert len(studio.audit("github.head_read_installation")) == 1
    # another App and another organization never ride on it
    assert bound(studio.org, APP_ID + 1) is None
    assert bound(_org_of(studio, studio.scene.stranger.id), APP_ID) is None
    # withdrawal, then the record's removal
    assert _authorize(studio, record_id, NONE).json() == {"app_id": APP_ID, **NONE}
    assert bound(studio.org, APP_ID) is None
    assert chosen(studio.org, APP_ID) == Binding(4242, 1001)
    assert _authorize(studio, record_id, SECOND).status_code == 200
    assert studio.scene.admin.browser.delete(f"/v1/github-identities/{record_id}").status_code == 200
    assert bound(studio.org, APP_ID) is None


def test_another_app_on_the_record_drops_the_authorization(studio: Studio) -> None:
    bound = head_read_bound(studio.hub.pool)
    record_id = _company_with_app(studio)
    assert _authorize(studio, record_id, SECOND).status_code == 200
    _put(studio, studio.company(record_id=record_id, version=2), 1, APP)  # the same App keeps it
    assert bound(studio.org, APP_ID) == Binding(7373, 3003)
    _put(studio, studio.company(record_id=record_id, version=3), 2, {"app_id": APP_ID + 1, "slug": "other-app"})
    _put(studio, studio.company(record_id=record_id, version=4), 3, APP)
    assert bound(studio.org, APP_ID) is None


def test_two_records_with_different_authorizations_are_ambiguous_and_a_private_org_has_none(studio: Studio) -> None:
    bound = head_read_bound(studio.hub.pool)
    for _ in range(5):
        _raw_app(studio, studio.org, (7373, 3003))
        _raw_app(studio, studio.org, None)
    assert bound(studio.org, APP_ID) == Binding(7373, 3003)
    _raw_app(studio, studio.org, (8484, 4004))
    assert bound(studio.org, APP_ID) == Binding(ambiguous=True)
    other = _org_of(studio, studio.scene.stranger.id)
    _raw_app(studio, other, (9595, 5005))
    assert bound(other, APP_ID) == Binding(9595, 5005)  # each organization only its own
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", other)
    assert bound(other, APP_ID) is None
    # a personal record is no organization's decision, even with a person's ID as the owner
    _raw_app(studio, studio.scene.writer.id, (1212, 6006), owner_kind="user")
    assert bound(studio.scene.writer.id, APP_ID) is None


def test_only_the_admin_authorizes_and_never_the_records_own_installation(studio: Studio) -> None:
    record_id = _company_with_app(studio)
    chosen = studio.scene.admin.browser.put(f"/v1/github-identities/{record_id}/installation", json=CHOICE)
    assert chosen.status_code == 200, chosen.text
    for caller, status, error in (
        (studio.scene.writer, 403, "forbidden"),
        (studio.scene.stranger, 404, "not_found"),
    ):
        refused = _authorize(studio, record_id, SECOND, caller=caller)
        assert (refused.status_code, refused.json()["error"]) == (status, error)
    for body in (
        {"installation_id": 7373, "account_id": None},
        {"installation_id": 4242, "account_id": 3003},  # the record's own installation
        {"installation_id": 7373, "account_id": 1001},  # the record's own account
    ):
        refused = _authorize(studio, record_id, body)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), body
    plain = studio.company()
    _put(studio, plain, 0, None)
    refused = _authorize(studio, str(plain["header"]["id"]), SECOND)
    assert (refused.status_code, refused.json()["error"]) == (403, "identity_forbidden")
    own = studio.created(studio.scene.admin)["header"]["id"]
    refused = _authorize(studio, own, SECOND)
    assert (refused.status_code, refused.json()["error"]) == (403, "identity_forbidden")
    assert studio.audit("github.head_read_installation") == []
    assert head_read_bound(studio.hub.pool)(studio.org, APP_ID) is None


@switched_off
def test_the_route_does_not_exist_while_its_switch_is_off(studio: Studio) -> None:
    record_id = _company_with_app(studio)
    refused = _authorize(studio, record_id, SECOND)
    assert (refused.status_code, refused.json()["error"]) == (404, "not_found")
    assert studio.audit("github.head_read_installation") == []


def test_a_private_organization_authorizes_nothing_through_the_route(studio: Studio) -> None:
    record_id = _company_with_app(studio)
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", studio.org)
    refused = _authorize(studio, record_id, SECOND)
    assert (refused.status_code, refused.json()["error"]) == (403, "identity_forbidden")
    studio.execute("UPDATE hub.org SET private = false WHERE id = %s", studio.org)
    assert studio.audit("github.head_read_installation") == []
    assert head_read_bound(studio.hub.pool)(studio.org, APP_ID) is None


@pytest.fixture
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _pass(context: Any, rule: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """One pass of `centralbuilds.jobs.run` over the one rule `rule` of the scene's organization: the reads of the
    pass are real (the scope's list, the authorization and the setting at use, the double's GitHub); the rules in force,
    the rule's task and the decision after the reads are the test's (they are tested with the central builds)."""
    seen: dict[str, Any] = {}

    def decide(_connection: Any, _root: bytes, heads: Any, _now: Any, _online: int, *, ordering: bool) -> Any:
        assert ordering  # the switch `central_builds` is on
        seen.update(heads)
        return SimpleNamespace(told=set(), rows=0)

    monkeypatch.setattr(build_store, "to_read", lambda _connection: [rule])
    monkeypatch.setattr(build_store, "decide", decide)
    monkeypatch.setattr(builds, "task_orgs", lambda _connection, rules: {item.id: context.org for item in rules})
    monkeypatch.setattr(scheduler_settings, "bind", lambda _config: None)
    builds.run(context)
    return seen[rule.id]


def test_a_pass_reads_the_recipe_only_while_the_current_setting_and_authorization_hold(
    studio: Studio, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`centralbuilds.jobs.run` with the switch on, a verified provider and real rows: the recipe of the second
    account is read through its installation; after the repository leaves the setting (the projected list unchanged:
    its sync lags) and after the authorization is withdrawn (the provider's verification still in memory), the next
    pass reads `not_found`; with the switch off as well."""
    record_id = _company_with_app(studio)
    chosen = studio.scene.admin.browser.put(f"/v1/github-identities/{record_id}/installation", json=CHOICE)
    assert chosen.status_code == 200, chosen.text
    assert _authorize(studio, record_id, SECOND).status_code == 200
    _setting(studio, ["DFXswiss/agent", RECIPE])
    studio.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated) VALUES (%s, %s, %s, %s, false)",
        uuid7(),
        studio.org,
        RECIPE,
        studio.hub.clock(),
    )
    accounts = Accounts()
    made = DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=studio.org,
        origin=PRD,
        binding=org_bound(studio.hub.pool),
        head_read=head_read_bound(studio.hub.pool),
        transport=httpx.MockTransport(accounts.handler),
        clock=lambda: accounts.primary.clock[0],
    )
    made.verify()
    assert made.verify_head_read() is not None
    on = Switches("local", frozenset({CENTRAL_BUILDS, HEAD_READ_INSTALLATION}))
    config = SimpleNamespace(
        platform_root_key=b"\x01" * 32,
        features=on,
        dfx_app=object(),
        core_repos_org=studio.org,
        device_online_seconds=60,
        github_app=None,
        github_api_url=None,
    )
    context = SimpleNamespace(config=config, pool=studio.hub.pool, clock=studio.hub.clock, org=studio.org)
    rule = SimpleNamespace(id="rule-1", field=lambda name: {"repo": RECIPE, "branch": "main"}[name])
    shared.configure(made)
    github_access.reset()
    builds._state["heads"] = None
    try:
        assert _pass(context, rule, monkeypatch).head == RECIPE_HEAD
        _setting(studio, ["DFXswiss/agent"])  # taken off the setting; `hub.core_repo` still lists it
        assert _pass(context, rule, monkeypatch).code == "not_found"
        _setting(studio, ["DFXswiss/agent", RECIPE])
        assert _pass(context, rule, monkeypatch).head == RECIPE_HEAD
        assert _authorize(studio, record_id, NONE).status_code == 200  # withdrawn; the provider still verified
        assert made.head_read_installation() == (7373, 3003)
        assert _pass(context, rule, monkeypatch).code == "not_found"
        assert _authorize(studio, record_id, SECOND).status_code == 200
        assert _pass(context, rule, monkeypatch).head == RECIPE_HEAD
        config.features = Switches("local", frozenset({CENTRAL_BUILDS}))  # its switch off: no client of it at all
        assert _pass(context, rule, monkeypatch).code == "not_found"
    finally:
        heads = builds._state["heads"]
        if heads is not None:
            heads.loop.close()
        builds._state["heads"] = None
        github_access.reset()
        shared.configure(None)


def _allowed(studio: Studio, verified: tuple[int, int] | None) -> frozenset[str]:
    with studio.hub.pool.connection() as connection:
        return head_allowed(connection, studio.org, APP_ID, verified)


def _setting(studio: Studio, repos: list[str]) -> None:
    studio.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos",
        studio.org,
        repos,
        studio.scene.admin.id,
        studio.hub.clock(),
    )


_WAIT_ROW = (
    "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail) VALUES (now(), 'user', %s, 'ok', %s)"
)
OVERVIEW_TEMPLATE = "/v1/orgs/{org}/pull-overview"
HEAD_READ_TEMPLATE = "/v1/github-identities/{id}/head-read-installation"
INSTALLATION_TEMPLATE = "/v1/github-identities/{id}/installation"


@pytest.mark.parametrize(
    ("action", "detail", "admitted"),
    [
        ("request.write", {"method": "PUT", "route": OVERVIEW_TEMPLATE}, True),
        ("request.refused", {"method": "PUT", "route": HEAD_READ_TEMPLATE}, True),
        ("request.write", {"method": "PUT", "route": HEAD_READ_TEMPLATE}, True),
        ("github.head_read_installation", {"app_id": 1, "installation_id": None, "account_id": None}, True),
        ("request.write", {"route": HEAD_READ_TEMPLATE}, False),  # no method
        ("request.write", {"method": "PUT"}, False),  # no route
        ("request.refused", {"method": None, "route": HEAD_READ_TEMPLATE}, False),  # JSON null
        ("request.write", {"method": "PUT", "route": None}, False),
        ("request.write", {}, False),
        ("request.write", {"method": "POST", "route": HEAD_READ_TEMPLATE}, False),
        ("request.write", {"method": "PUT", "route": INSTALLATION_TEMPLATE}, True),
        ("request.write", {"method": "PUT", "route": "/v1/github-identities/{id}"}, False),
        ("request.write", {"method": "POST", "route": INSTALLATION_TEMPLATE}, False),
        ("github.installation", {"app_id": 1, "installation_id": None, "account_id": None}, True),
        ("github.enablement", {"workgroups": 1, "added": 1, "removed": 0}, False),
    ],
)
def test_the_wait_table_admits_exactly_the_named_routes(
    studio: Studio, action: str, detail: dict[str, Any], admitted: bool
) -> None:
    """Migrations `20261221113000_audit_wait_head_read` and `20261227044500_audit_wait_installation`: the check of
    `hub.audit_read_wait` admits a write log row only for exactly the method and route template of the overview's save
    or of the two installation routes, never one whose `method` or `route` is missing or JSON null (a CHECK would accept
    UNKNOWN; the clause is required to be TRUE), and the routes' own actions beside `org.pull_overview`; synthetic rows,
    rolled back."""
    import psycopg  # noqa: PLC0415
    from psycopg.types.json import Jsonb  # noqa: PLC0415

    with studio.hub.pool.connection() as connection:
        try:
            with connection.transaction():
                connection.execute(_WAIT_ROW, (action, Jsonb(detail)))
                raise _RolledBack
        except _RolledBack:
            found = True
        except psycopg.errors.CheckViolation:
            found = False
    assert found is admitted


class _RolledBack(Exception):
    """Leaves the transaction of an admitted row without keeping it."""


def test_the_head_read_follows_the_current_setting_and_authorization_not_the_projection(studio: Studio) -> None:
    """The projected list (`hub.core_repo`) may lag the setting while its sync job has not run (ADR-1191 V51): the
    head read is decided from the setting and the authorization as they are now, so a repository taken off the setting
    and a withdrawn authorization read nothing from the next pass on, whatever the projection still lists."""
    verified = (7373, 3003)
    record_id = _company_with_app(studio)
    # no setting and no authorization: nothing, whatever the projection lists (it is not read here at all)
    assert _allowed(studio, verified) == frozenset()
    _setting(studio, ["DFXswiss/agent", "Recipe-Org/Image-Recipe"])
    assert _allowed(studio, verified) == frozenset()  # the setting without the authorization
    assert _authorize(studio, record_id, SECOND).status_code == 200
    assert _allowed(studio, verified) == {"dfxswiss/agent", RECIPE}
    assert _allowed(studio, (7373, 9999)) == frozenset()  # the verified installation is not the authorized one
    assert _allowed(studio, None) == frozenset()  # nothing verified
    # the repository taken off the setting: at once, before any sync of the projection
    _setting(studio, ["DFXswiss/agent"])
    assert _allowed(studio, verified) == {"dfxswiss/agent"}
    _setting(studio, ["DFXswiss/agent", RECIPE])
    # the authorization withdrawn: at once, before the next verification of the installation
    assert _authorize(studio, record_id, NONE).status_code == 200
    assert _allowed(studio, verified) == frozenset()
