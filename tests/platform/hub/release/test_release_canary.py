"""U-HUB-release (ADR-1821 section 13): the canary of a production rollout is one ordinary task of a person whose
approval of exactly this release request counts. It waits without a device until the rollout names the device this
request closed and that runs exactly the merged commit; it starts only there, no other task does, and it passes only
with a new commit on the canary branch that GitHub reports as verified. Every other end has one reason and one sentence,
and every end closes the task and lifts its hold: the canary never moves to another device.

Red on the old state: `POST /v1/tasks` knows no `release_request` and `agent-hub release` no `canary`."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub import cli as hub_cli
from agent_hub.agents import combinations
from agent_hub.billing import credit
from agent_hub.deploy import sshsig
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL
from agent_hub.features import FEATURES, MULTI_AGENT, Switches
from agent_hub.github_budgets import hub_meter
from agent_hub.merging.github_writer import READ
from agent_hub.models import limits
from agent_hub.release import approvals, canary, cli, facts, gate, jobs, review, rollout, trust
from agent_hub.release.text import MAX_VALIDITY
from agent_hub.scheduler import load, reach
from agent_hub.sessions.taskstate import lock_task
from agent_hub.subscriptions import opening, verdict
from tests.platform.hub.agents.support import revoke_after_gate
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.merging.support import hosted_client, local_client, session_client
from tests.platform.hub.monitoring.test_release_rollout import issued
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.release.canary_support import BEFORE, COMMIT, MADE, Release, head
from tests.platform.hub.release.support import NUMBER, path, scene_release, sign_in_key
from tests.platform.hub.release.test_release_facts import RenewingTokens, Tokens, reader
from tests.platform.hub.scheduler.test_reach import (
    by_default,
    crossing,
    features,
    holds_key,
    limited,
    needs_login,
    own_record,
    program_record,
    released,
)
from tests.platform.hub.scheduler.test_reach_pool import granting, pooled
from tests.platform.hub.tasks.support import Desk, audit_rows

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

RUNNING = cli.EXIT_RUNNING
Shell = Callable[..., tuple[int, str]]


@pytest.fixture
def shell(
    checkpoints: Checkpoints,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Shell:
    """`agent-hub release <command>` on the hub's host: exit code and what it printed."""
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cli, "CLOCK", [checkpoints.outbox.hub.clock])

    def run(*arguments: str) -> tuple[int, str]:
        capsys.readouterr()
        code = hub_cli.main(["release", *arguments])
        return code, capsys.readouterr().out

    return run


def _events(release: Release) -> list[tuple[str, str | None]]:
    """The canary's audit rows: event and reason."""
    found = [row[3] for row in audit_rows(release.desk, approvals.AUDIT)]
    return [(item["event"], item["reason"]) for item in found if item["event"].startswith("canary_")]


def _void(release: Release) -> None:
    release.desk.execute(
        "UPDATE hub.release_request SET state = 'void', reason = 'stale_head', merge_request_id = NULL"
    )


def _refused(release: Release, actor: Any = None, **extra: Any) -> tuple[int, Any]:
    """`POST /v1/tasks` that must be refused: the status and the body; nothing is stored."""
    who = actor or release.desk.scene.writer
    client = getattr(who, "browser", who)
    author = who if hasattr(who, "browser") else None
    answer = error(client.post("/v1/tasks", json=release.body(author) | extra, extensions=NOT_CONTRACT))
    assert answer[0] != 200, answer
    assert release.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", release.task) == [(0,)]
    return answer


# --------------------------------------------------------------------------------------------------- creating the task


@pytest.mark.parametrize("keys", [1, 2], ids=["ordered", "open"])
def test_the_canary_waits_without_a_device_and_a_repetition_changes_nothing(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, keys: int
) -> None:
    """Its request is ordered by the one approval; at a threshold of two it is still open, which is enough as well."""
    monkeypatch.setattr(gate, "REQUIRED", keys)
    release = Release.approved(checkpoints)
    assert release.desk.rows("SELECT state FROM hub.release_request") == [("ordered" if keys == 1 else "open",)]
    body, client = release.body(), release.desk.scene.writer.browser
    status, made = error(client.post("/v1/tasks", json=body))
    assert status == 200, made
    release.session = made["session"]["session_id"]
    assert release.desk.session(release.session)["device_id"] is None
    assert release.desk.task(release.task)["state_reason"] == "device_offline"
    assert release.place() is None  # both devices are online and free
    status, again = error(client.post("/v1/tasks", json=body))
    assert (status, again["replayed"], again["session"]["session_id"]) == (200, True, release.session)
    other = {name: value for name, value in body.items() if name != "release_request"}
    status, refused = error(client.post("/v1/tasks", json=other))
    assert (status, refused["error"]) == (409, "id_conflict")
    assert release.desk.rows("SELECT count(*) FROM hub.release_canary") == [(1,)]
    assert _events(release) == [("canary_created", None)]
    [row] = [item for item in audit_rows(release.desk, approvals.AUDIT) if item[3]["event"] == "canary_created"]
    assert row[:2] == ("user", UUID(release.desk.scene.writer.id))


def test_only_a_person_whose_approval_counts_creates_the_one_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints)
    required = {"error": "forbidden", "detail": {"reason": "release_approval_required"}}
    assert _refused(release, release_request="0" * 64)[0] == 404
    assert _refused(release, release.desk.scene.admin) == (403, required)  # may write, but approved nothing
    assert _refused(release, session_client(checkpoints, release.desk.scene.writer.id))[0] == 403
    release.create()
    second = dataclasses.replace(release, task=new_id())
    assert _refused(second) == (409, {"error": "conflict", "detail": {"reason": "exists"}})


@pytest.mark.parametrize("client", [local_client, hosted_client])
def test_an_agent_revoked_after_its_admission_creates_no_canary(
    checkpoints: Checkpoints, client: Callable[[Checkpoints, str], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The creation asks the database in its own transaction whether the agent still has full access. Red on the state
    before: the canary followed the mark the resolver had read earlier."""
    release = Release.approved(checkpoints)
    agent = client(checkpoints, release.desk.scene.writer.id)
    revoked = revoke_after_gate(monkeypatch)
    status, body = _refused(release, agent)
    assert (status, body["error"], len(revoked)) == (401, "key_revoked", 1)


def test_an_approval_of_a_retired_passkey_creates_no_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints)
    release.desk.execute("UPDATE hub.approval_passkey SET retired_at = %s", release.hub.clock())
    assert _refused(release) == (403, {"error": "forbidden", "detail": {"reason": "release_approval_required"}})


def test_an_approval_with_the_sign_in_passkey_creates_the_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints, sign_in_key).create()
    assert release.desk.rows("SELECT count(*) FROM hub.release_canary") == [(1,)]
    assert release.desk.rows("SELECT count(*) FROM hub.approval_passkey") == [(0,)]


def test_an_approval_of_a_removed_sign_in_passkey_creates_no_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints, sign_in_key)
    # the approving one alone: the person's own session goes on with the passkey it was opened with
    release.desk.execute(
        "UPDATE hub.passkey SET removed_at = %s WHERE credential_id = (SELECT credential_id FROM hub.release_approval)",
        release.hub.clock(),
    )
    assert _refused(release) == (403, {"error": "forbidden", "detail": {"reason": "release_approval_required"}})


def test_a_void_request_takes_no_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints)
    _void(release)
    assert _refused(release) == (409, {"error": "conflict", "detail": {"reason": "request_void"}})


def test_the_canary_is_an_ordinary_task_with_its_prompt_and_no_chosen_device(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints)
    meta = release.body()["events"][:1]
    cases: tuple[tuple[dict[str, Any], str], ...] = (
        ({"events": meta}, "/release_request"),  # captured
        ({"events": meta, "start": True}, "/release_request"),
        ({"placement": {"device_id": release.device.id}}, "/placement"),
        ({"handling": "orchestrator"}, "/handling"),
        ({"release_request": None}, "/release_request"),
    )
    for extra, pointer in cases:
        status, body = _refused(release, **extra)
        assert (status, body["error"], body["detail"]["pointers"]) == (400, "request_invalid", [pointer]), extra


def test_without_an_order_no_canary_exists_and_none_starts(checkpoints: Checkpoints, shell: Shell) -> None:
    """No switch guards the canary: where nobody approved a release, the field finds no request, the command no canary
    and the job nothing to do; an ordinary task is held by nothing and starts."""
    desk, hub, task = checkpoints.outbox.desk, checkpoints.outbox.hub, new_id()
    desk.online(desk.scene.device)
    body = {"task_id": task, "wg_id": desk.wg, "events": desk.task_events(desk.scene.writer, task)}
    asked = desk.scene.writer.browser.post("/v1/tasks", json=body | {"release_request": "a" * 64})
    assert error(asked)[0] == 404
    none = (1, "No canary task was created for this release request.\n")
    assert shell("canary", desk.scene.device.id, COMMIT, "a" * 64) == none
    assert canary.settle(hub.pool, hub.clock) == 0
    assert desk.rows("SELECT count(*) FROM hub.release_canary") == [(0,)]
    _task, ordinary = desk.started()
    assert desk.session(ordinary)["device_id"] is not None


# ------------------------------------------------------------------------------------- what the page reads beforehand


def _says(checkpoints: Checkpoints) -> Any:
    """`canary` of the page's answer for the scene's writer."""
    query = {"repo": "DFXswiss/agent", "number": NUMBER}
    status, body = error(checkpoints.outbox.desk.scene.writer.browser.get(path(checkpoints), params=query))
    assert status == 200, body
    return body.get("canary")


def _setting(desk: Desk, value: str) -> None:
    """The writer's access setting."""
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at) VALUES (%s, %s, 'en', %s)"
        " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access",
        desk.scene.writer.id,
        value,
        desk.hub.clock(),
    )


def test_the_page_learns_before_the_click_whether_the_person_has_a_model_access(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a default of the workgroup the canary runs on the person's current access."""
    desk = checkpoints.outbox.desk
    scene_release(checkpoints)
    writer = desk.scene.writer.id
    empty: list[bool] = [False]
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: empty[0])
    # no setting and no record: a task is pinned to a subscription there is none of
    assert _says(checkpoints) == {"model_access": False, "created": []}
    desk.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at) VALUES (%s, %s, %s, %s)",
        new_id(),
        desk.org,
        desk.scene.device.id,
        desk.hub.clock(),
    )
    assert _says(checkpoints) == {"model_access": True, "created": []}  # DFX access, while there is credit
    empty[0] = True
    for value in ("auto", "platform", "subscription", "api_key"):
        _setting(desk, value)
        assert _says(checkpoints) == {"model_access": False, "created": []}, value
    own_record(desk, writer, "anthropic_api_key")
    assert _says(checkpoints) == {"model_access": True, "created": []}  # api_key
    _setting(desk, "subscription")
    assert _says(checkpoints) == {"model_access": False, "created": []}
    own_record(desk, writer, "claude_subscription")
    assert _says(checkpoints) == {"model_access": True, "created": []}


def _walk(program: str, family: str, kind: str) -> reach.Walk:
    found = combinations.find(program, family, kind)
    assert found is not None
    return reach.Walk(kind, found)


RECORDS = {
    (combinations.CLAUDE_CODE, "subscription"): "claude_subscription",
    (combinations.CLAUDE_CODE, "api_key"): "anthropic_api_key",
    (combinations.CODEX, "subscription"): "openai_subscription",
    (combinations.CODEX, "api_key"): "openai_api_key",
}
"""The kind of the record each agent program runs on, by access kind."""
BOTH = pytest.mark.parametrize(
    ("program", "family"),
    [(combinations.CLAUDE_CODE, combinations.CLAUDE), (combinations.CODEX, combinations.OPENAI)],
    ids=["first-program", "second-program"],
)
"""The workgroup's default is the first or the second agent program: both are judged by the same tests."""


@BOTH
@pytest.mark.parametrize(
    ("kind", "source"),
    [("subscription", "own"), ("subscription", "organization"), ("api_key", "own")],
    ids=["own-subscription", "organizations-subscription", "own-api-key"],
)
def test_the_page_judges_the_program_and_the_access_the_canary_runs_on(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, program: str, family: str, kind: str, source: str
) -> None:
    """The workgroup's default decides what the canary runs, so it decides whether an access is there: neither the
    person's setting for DFX access with credit nor a record of the other program is one."""
    release = Release.approved(checkpoints)
    desk, writer = release.desk, release.desk.scene.writer.id
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: False)
    _setting(desk, "platform")
    walk = _walk(program, family, kind)
    by_default(desk, walk)
    other = combinations.CODEX if program == combinations.CLAUDE_CODE else combinations.CLAUDE_CODE
    own_record(desk, writer, RECORDS[other, kind])
    assert _says(checkpoints)["model_access"] is False
    if source == "own":
        own_record(desk, writer, RECORDS[program, kind])
    elif walk.program is None:
        released(desk, desk.org)
    else:
        program_record(desk, desk.org, "org")
    assert _says(checkpoints)["model_access"] is True
    release.create()
    stored = "SELECT agent_program, provider_family, access_kind FROM hub.task_combination WHERE task_id = %s"
    assert desk.rows(stored, release.task) == [(program, family, kind)]


@BOTH
def test_an_own_subscription_that_needs_a_login_is_no_access_for_the_canary(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, program: str, family: str
) -> None:
    """The rule of the access walk: such a subscription serves no session, so the canary could not start on it; one of
    the organization serves instead, without a setting."""
    desk = checkpoints.outbox.desk
    scene_release(checkpoints)
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: True)
    walk = _walk(program, family, "subscription")
    by_default(desk, walk)
    own_record(desk, desk.scene.writer.id, RECORDS[program, "subscription"])
    assert _says(checkpoints)["model_access"] is True
    needs_login(desk, RECORDS[program, "subscription"])
    assert _says(checkpoints)["model_access"] is False
    if walk.program is None:
        released(desk, desk.org)
    else:
        program_record(desk, desk.org, "org")
    assert _says(checkpoints)["model_access"] is True


@BOTH
def test_the_operators_subscriptions_are_an_access_of_either_program(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, program: str, family: str
) -> None:
    """A subscription in the operator's pool is one while the platform log grants the organization the pool, its owner
    is an operator and a platform device is there; one of the second program also needs that its runner opens it. Red
    before the follow-up of #3401: the grant alone, with nothing in the pool, was one; before the one of #3378 the
    second program's pool was none."""
    desk = checkpoints.outbox.desk
    scene_release(checkpoints)
    walk = _walk(program, family, "subscription")
    by_default(desk, walk)
    operator = desk.scene.reader.id  # the devices of the workgroup open no credentials of an admin who only inherits it
    granted: list[Any] = [granting(desk.org, operator)]
    monkeypatch.setattr(canary, "platform_state", lambda *_arguments: granted[0])
    assert _says(checkpoints)["model_access"] is False  # granted, but the pool is empty
    pooled(desk, operator, walk)
    assert _says(checkpoints)["model_access"] is False  # the decision reads the pool on a platform device alone
    desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", desk.scene.device.id)
    assert _says(checkpoints)["model_access"] is (walk.program is None)  # no runner opens the second program's yet
    features(desk, PROGRAM_PERSONAL, desk.scene.device.id)
    assert _says(checkpoints)["model_access"] is True
    for state in (None, granting(new_id(), operator), granting(desk.org)):  # no platform log, no grant, no operator
        granted[0] = state
        assert _says(checkpoints)["model_access"] is False


@BOTH
def test_a_record_of_an_excluded_writer_is_no_access_where_only_platform_devices_run(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, program: str, family: str
) -> None:
    """A platform device judges a record by the verified platform state, which excludes a decertified writer; every
    other device judges it without. An organization with platform devices alone has no access by such a record, and one
    with another device has. Red before: the page promised an access no device could use."""
    desk = checkpoints.outbox.desk
    scene_release(checkpoints)
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: True)
    walk = _walk(program, family, "subscription")
    by_default(desk, walk)
    monkeypatch.setattr(canary, "platform_state", lambda *_arguments: granting(desk.org))
    devices = [desk.scene.device.id, desk.scene.other_device.id]
    if walk.program is None:
        released(desk, desk.org)
    else:
        holds_key(desk, desk.org, *devices)
        program_record(desk, desk.org, "org")
    excluded = [True]

    def verified(_connection: Any, records: Any, _walk: Any, platform: Any) -> list[Any]:
        return [] if excluded[0] and platform is not None else list(records)

    monkeypatch.setattr(reach, "_verified", verified)
    assert _says(checkpoints)["model_access"] is True  # the devices of the organization judge without the state
    alone = "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = ANY(%s::uuid[])"
    desk.execute(alone, devices[:1])
    assert _says(checkpoints)["model_access"] is True
    desk.execute(alone, devices)
    assert _says(checkpoints)["model_access"] is False
    excluded[0] = False
    assert _says(checkpoints)["model_access"] is True


@BOTH
def test_a_logged_out_subscription_of_the_organization_is_no_access_for_the_canary(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, program: str, family: str
) -> None:
    """The access decision of a pinned session leaves such a record out until a login is stored in it. Red before: the
    page promised an access the canary could not start on."""
    desk = checkpoints.outbox.desk
    scene_release(checkpoints)
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: True)
    walk = _walk(program, family, "subscription")
    by_default(desk, walk)
    record = released(desk, desk.org) if walk.program is None else program_record(desk, desk.org, "org")
    assert _says(checkpoints)["model_access"] is True
    desk.execute("UPDATE hub.credential SET ended_version = version WHERE id = %s", record)
    assert _says(checkpoints)["model_access"] is False
    desk.execute("UPDATE hub.credential SET version = version + 1, ended_version = NULL WHERE id = %s", record)
    assert _says(checkpoints)["model_access"] is True


def test_without_the_agent_programs_the_persons_setting_decides(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While `multi_agent` is off a new task is not pinned: the setting walks, `auto` to its end."""
    desk, writer = checkpoints.outbox.desk, checkpoints.outbox.desk.scene.writer.id
    by_default(desk, _walk(combinations.CODEX, combinations.OPENAI, "subscription"))
    empty: list[bool] = [False]
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: empty[0])
    config = dataclasses.replace(desk.hub.config, features=Switches("local", frozenset(FEATURES) - {MULTI_AGENT}))

    def there() -> bool:
        with desk.hub.pool.connection() as connection:
            now, org, wg = desk.hub.clock(), UUID(str(desk.org)), UUID(str(desk.wg))
            return canary.access(connection, config, UUID(writer), org=org, wg=wg, now=now)

    assert there()
    empty[0] = True
    own_record(desk, writer, "openai_subscription")
    assert not there()
    own_record(desk, writer, "claude_subscription")
    assert there()
    _setting(desk, "api_key")
    assert not there()


@BOTH
@pytest.mark.parametrize("own", ["login", "duplicate"])
def test_a_refused_own_subscription_bars_the_paid_access_until_the_person_may_cross(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, program: str, family: str, own: str
) -> None:
    """The rule of the access walk while the setting `auto` walks to its end: an own subscription that needs a login is
    no access, and DFX access takes its place only with the person's setting to cross. One whose account is a
    subscription of an organization of the person is none they have, so it bars nothing."""
    desk, writer = checkpoints.outbox.desk, checkpoints.outbox.desk.scene.writer.id
    kind = RECORDS[program, "subscription"]
    found = combinations.find(program, family, "subscription")
    walk = reach.Walk(reach.AUTO, None if program == combinations.CLAUDE_CODE else found)
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: False)
    monkeypatch.setattr(reach, "walked", lambda *_arguments: walk)
    config = dataclasses.replace(desk.hub.config, features=Switches("local", frozenset(FEATURES) - {MULTI_AGENT}))

    def there() -> bool:
        with desk.hub.pool.connection() as connection:
            now, org, wg = desk.hub.clock(), UUID(str(desk.org)), UUID(str(desk.wg))
            return canary.access(connection, config, UUID(writer), org=org, wg=wg, now=now)

    assert there()
    own_record(desk, writer, kind)
    needs_login(desk, kind)
    assert not there()
    if own == "duplicate":
        asked = None if program == combinations.CLAUDE_CODE else family
        monkeypatch.setattr(
            opening,
            "yields_in",
            lambda _connection, _owner, of, *_where, **_switch: opening.Yields(everywhere=of == asked),
        )
    else:
        crossing(desk)
    assert there()


@BOTH
def test_a_refused_record_of_the_own_sessions_bars_the_paid_access_as_the_marked_one(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, program: str, family: str
) -> None:
    """A record the person uses for the own sessions (ADR-1882) is an own access of the walk while a device of the
    organization takes it, without a marked record too: refused, it serves nobody and bars DFX access until the person
    may cross."""
    desk, writer = checkpoints.outbox.desk, checkpoints.outbox.desk.scene.writer.id
    walk = reach.Walk(reach.AUTO, _walk(program, family, "subscription").program)
    monkeypatch.setattr(credit, "exhausted", lambda *_arguments: False)
    monkeypatch.setattr(reach, "walked", lambda *_arguments: walk)
    monkeypatch.setattr(verdict, "of_records", _all_verified)  # the records here hold no signed contents
    config = dataclasses.replace(desk.hub.config, features=Switches("local", frozenset(FEATURES) - {MULTI_AGENT}))

    def there() -> bool:
        with desk.hub.pool.connection() as connection:
            now, org, wg = desk.hub.clock(), UUID(str(desk.org)), UUID(str(desk.wg))
            return canary.access(connection, config, UUID(writer), org=org, wg=wg, now=now)

    limited(desk, released(desk, writer, RECORDS[program, "subscription"]), limits.BLOCKED)
    assert there()
    features(desk, OWN_RECORDS, desk.scene.device.id)
    assert not there()
    crossing(desk)
    assert there()


def _all_verified(_connection: Any, records: Any, _platform: Any, **_kinds: Any) -> dict[UUID, str]:
    return {record: verdict.VERIFIED for record, _owner in records}


def test_the_page_learns_which_request_has_its_canary(checkpoints: Checkpoints) -> None:
    """So a page that was loaded again offers no second one; also after the canary ended."""
    release = Release.approved(checkpoints)
    browser = release.desk.scene.writer.browser

    def made() -> Any:
        status, body = error(browser.get(path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER}))
        assert status == 200, body
        return body["canary"]["created"]

    assert made() == []
    release.create()
    assert made() == [release.request]
    release.desk.execute("UPDATE hub.release_canary SET state = 'ended', reason = 'request_void'")
    assert made() == [release.request]


# ------------------------------------------------------------------------------------------- the command and the hold


def test_the_command_binds_only_the_merged_commit_on_the_device_this_request_closed(
    checkpoints: Checkpoints, shell: Shell
) -> None:
    release = Release.approved(checkpoints)
    call = ("canary", release.device.id, COMMIT, release.request)
    assert shell(*call) == (1, "No canary task was created for this release request.\n")
    release.create()
    assert shell(*call) == (1, "The merge of this release request did not make this commit.\n")
    release.merge()
    assert shell("canary", release.device.id, "d" * 40, release.request) == (
        1,
        "The merge of this release request did not make this commit.\n",
    )
    assert shell("canary", new_id(), COMMIT, release.request) == (1, "The hub knows no such runner device.\n")
    assert shell(*call) == (1, "This release request did not close the device.\n")
    release.close(commit="d" * 40)
    assert shell(*call) == (1, "The runner of the device does not run this release.\n")
    release.close()
    unread = (RUNNING, "The hub has no current read of the canary branch yet.\n")
    assert shell(*call) == unread
    assert _events(release) == [("canary_created", None)]  # a refused call changes nothing
    release.settle()
    release.hub.clock.advance(facts.MAX_AGE.total_seconds() + 1)
    assert shell(*call) == unread  # an old head is no base, and the command never reads GitHub itself
    release.settle()
    assert shell(*call) == (RUNNING, "The canary may start on the device now.\n")
    assert shell(*call) == (RUNNING, "The canary has not finished yet.\n")  # the same canary, bound once
    elsewhere = (1, "The canary of this release request runs on another device or commit.\n")
    assert shell("canary", release.desk.scene.other_device.id, COMMIT, release.request) == elsewhere
    assert _events(release) == [("canary_created", None), ("canary_bound", None)]


def test_the_command_counts_the_approvals_with_no_trust_in_memory(
    checkpoints: Checkpoints, shell: Shell, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command runs in a process of its own, where no job loaded the release trust: it reads the configuration of
    the hub's host itself, so the audit row of the binding names the approval that counts."""
    release = Release.approved(checkpoints).create()
    release.merge()
    release.close()
    call = ("canary", release.device.id, COMMIT, release.request)
    held = trust.current()
    assert held is not None
    [(point,)] = release.desk.rows("SELECT public_key FROM hub.approval_passkey")
    key = sshsig.sk_key_line(bytes(point), release.hub.config.public.rp_id)
    trust.install(None)
    assert shell(*call)[0] == RUNNING
    assert trust.problem() == "not_configured"
    release.settle()
    texts = {
        trust.ALLOWED_SIGNERS: f'ops namespaces="dfx-deploy-prd" {key}\n',
        trust.DEVICE_KEY: sshsig.ed25519_key_line(held.device_key) + "\n",
        trust.TARGET: f"{held.target}\n",
    }
    tmp_path.chmod(0o755)
    for name, text in texts.items():
        (tmp_path / name).write_text(text, encoding="ascii")
        (tmp_path / name).chmod(0o644)
    monkeypatch.setenv("AGENT_HUB_RELEASE_TRUST_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_HUB_RELEASE_TRUST_FIXTURE", "1")
    assert shell(*call) == (RUNNING, "The canary may start on the device now.\n")
    [bound] = [row[3] for row in audit_rows(release.desk, approvals.AUDIT) if row[3]["event"] == "canary_bound"]
    assert bound["count"] == 1


def test_a_device_a_person_or_another_request_closed_takes_no_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle()
    release.close()
    person = release.desk.scene.admin.id
    for by, request in ((person, None), (None, "ab" * 32)):  # a person took the pause over; another request holds it
        release.desk.execute(
            "UPDATE hub.device SET placement_paused_by = %s, placement_paused_release = %s WHERE id = %s",
            by,
            request,
            release.device.id,
        )
        found = release.bind()
        assert (found.done, found.running, found.text) == (
            False,
            False,
            "This release request did not close the device.",
        )


def test_a_device_of_an_organization_takes_no_canary(checkpoints: Checkpoints, shell: Shell) -> None:
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle()
    release.close()
    release.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s", release.desk.org, release.device.id
    )
    found = shell("canary", release.device.id, COMMIT, release.request)
    assert found == (cli.EXIT_NOT_DONE, rollout.FOREIGN.text + "\n")
    assert _events(release) == [("canary_created", None)]


def test_a_newer_request_that_takes_the_pause_over_keeps_a_bound_canary_from_starting(
    checkpoints: Checkpoints, shell: Shell
) -> None:
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle()
    release.close()
    assert release.bind().running
    newer = "ab" * 32
    issued(release.desk, newer, minutes=5)  # the hub holds both requests, so their order is proven
    assert shell("pause", release.device.id, "d" * 40, newer)[0] == 0
    assert release.place() is None
    assert shell("reopen", release.device.id, COMMIT, release.request)[0] == 0  # it stays closed for the newer one
    release.settle()
    assert release.stored() == ("ended", "rollout_stopped")


def test_the_canary_starts_only_on_the_closed_device_and_nothing_else_does(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).create()
    desk = release.desk
    desk.online(desk.scene.other_device)  # with room for every other task
    release.merge()
    release.settle()
    release.close()
    assert release.place() is None  # closed, but not named yet
    _task, ordinary = desk.started()
    assert desk.session(ordinary)["device_id"] == desk.scene.other_device.id
    assert release.bind().running
    # each condition of the hold is read again at the placement
    changes: tuple[tuple[Callable[[], None], Callable[[], None]], ...] = (
        (
            lambda: desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", "d" * 40, release.device.id),
            lambda: desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", COMMIT, release.device.id),
        ),
        (lambda: desk.offline(release.device), lambda: desk.online(release.device)),
    )
    for breaks, mends in changes:
        breaks()
        assert release.place() is None
        mends()
    assert release.place() == release.device.id
    _task, another = desk.started()
    assert desk.session(another)["device_id"] == desk.scene.other_device.id


def test_the_canary_stays_on_its_device_after_its_first_placement(checkpoints: Checkpoints) -> None:
    """The owner's decision of 2026-12-25 (rule E-78 point 6): only the named device counts for the next session of the
    task as well, and none does once that device is gone."""
    release = Release.approved(checkpoints).running()
    config, other = release.hub.config, release.desk.scene.other_device.id

    def devices() -> dict[str, bool]:
        now = release.hub.clock()
        with release.hub.pool.connection() as connection:
            found = load.candidates(connection, UUID(str(release.desk.wg)), now, config.device_online_seconds)
            held = load.held(connection, found, release.task, now, config.device_online_seconds)
        return {item.device_id: item.online for item in held}

    assert devices() == {release.device.id: True, other: False}
    release.desk.offline(release.device)
    assert devices() == {release.device.id: False, other: False}


def test_a_canary_whose_device_fails_fails_and_goes_nowhere_else(checkpoints: Checkpoints, shell: Shell) -> None:
    """The owner's decision of 2026-12-25: the rollout stops with the reason, and the task never runs elsewhere."""
    release = Release.approved(checkpoints).running()
    desk, other = release.desk, release.desk.scene.other_device
    desk.offline(release.device)
    desk.online(other)
    placed = "SELECT DISTINCT device_id::text FROM hub.session WHERE task_id = %s AND device_id IS NOT NULL"
    desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = 'device_failure' WHERE id = %s", release.session
    )
    release.place()
    assert desk.rows(placed, release.task) == [(release.device.id,)]
    release.settle()
    assert release.stored() == ("failed", "session_failed")
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", release.task) == [("closed",)]
    release.place()
    assert desk.rows(placed, release.task) == [(release.device.id,)]
    red = (cli.EXIT_NOT_DONE, canary.SENTENCES["session_failed"] + "\n")
    assert shell("canary", release.device.id, COMMIT, release.request) == red


# -------------------------------------------------------------------------------------------------------- the result


def test_a_verified_commit_made_on_the_device_passes(checkpoints: Checkpoints, shell: Shell) -> None:
    release = Release.approved(checkpoints).running()
    call = ("canary", release.device.id, COMMIT, release.request)
    release.settle(head(MADE))  # a new head without a recorded push proves nothing
    assert release.stored() == ("waiting", None)
    release.did("github.commit", "github.push")
    release.settle()  # GitHub still shows the old head
    assert release.stored() == ("waiting", None)
    assert shell(*call) == (RUNNING, "The canary has not finished yet.\n")
    release.settle(head(MADE))
    assert release.stored() == ("passed", None)
    done = (0, "The device made a commit that GitHub reports as verified.\n")
    assert shell(*call) == done
    assert shell("reopen", release.device.id, COMMIT, release.request)[0] == 0
    assert shell(*call) == done  # the rollout going on changes nothing about it
    assert release.desk.rows("SELECT head_sha, base_sha FROM hub.release_canary") == [(MADE, BEFORE)]
    assert _events(release) == [("canary_created", None), ("canary_bound", None), ("canary_passed", None)]
    assert release.settle() == 0


def test_an_unverified_commit_fails_with_one_sentence(checkpoints: Checkpoints, shell: Shell) -> None:
    release = Release.approved(checkpoints).running()
    release.did("github.commit", "github.push")
    release.settle(head(MADE, valid=False))
    assert release.stored() == ("failed", "unverified")
    assert shell("canary", release.device.id, COMMIT, release.request) == (1, canary.SENTENCES["unverified"] + "\n")
    assert _events(release)[-1] == ("canary_failed", "unverified")


def test_a_branch_that_did_not_exist_is_created_by_the_canary(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle(head(None))
    release.close()
    assert release.bind().running
    assert release.place() == release.device.id
    release.desk.walk(release.session, "prompt_delivering", "working")
    release.did("github.commit", "github.push")
    release.settle(head(MADE, COMMIT))
    assert release.stored() == ("passed", None)


def test_a_failed_read_leaves_the_canary_for_the_next_pass(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).running()
    release.did("github.commit", "github.push")
    release.settle({"message": "x"}, status=502)
    assert release.stored() == ("waiting", None)
    # the row names the failed read and keeps the head of the last good one, which is from before the push
    kept = "SELECT seen_sha, read_error, read_at < error_at FROM hub.release_canary"
    assert release.desk.rows(kept) == [(BEFORE, "http_502", True)]
    release.hub.clock.advance(canary.RUN_MAX.total_seconds())
    release.settle({"message": "x"}, status=502)
    assert release.stored() == ("failed", "unread")


def test_a_signature_github_has_not_checked_yet_waits_for_the_next_read(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).running()
    release.did("github.commit", "github.push")
    pending = head(MADE)
    pending["data"]["repository"]["ref"]["target"]["signature"] = {"isValid": False, "state": "GPGVERIFY_UNAVAILABLE"}
    release.settle(pending)
    assert release.stored() == ("waiting", None)
    release.settle(head(MADE))
    assert release.stored() == ("passed", None)
    row = "SELECT seen_sha, seen_parents, seen_signature, read_error FROM hub.release_canary"
    assert release.desk.rows(row) == [(MADE, [BEFORE], "VALID", None)]


def test_the_job_keeps_the_head_of_the_branch_in_the_database(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`release.facts` is the one reader (rule E-93): without a usable provider the row holds no head and the canary
    waits; with one the head is kept before the canary is judged. An unchanged head keeps no old row."""
    release = Release.approved(checkpoints).create()
    hub, provider = release.hub, list[Any]([None])
    made = facts.Reader
    github = httpx.MockTransport(lambda _request: httpx.Response(200, json=head(BEFORE)))
    monkeypatch.setattr(facts, "Reader", lambda tokens: made(tokens, transport=github))
    monkeypatch.setattr(jobs, "tokens_of", lambda _context: provider[0])
    context = SimpleNamespace(config=hub.config, pool=hub.pool, clock=hub.clock)
    row = "SELECT seen_sha, read_at FROM hub.release_canary"
    resting = Tokens(str(release.desk.org))
    monkeypatch.setattr(resting, "ready", lambda: False)
    for unusable in (None, resting):
        provider[0] = unusable
        jobs.collect(context)
        assert release.desk.rows(row) == [(None, None)]
    provider[0] = Tokens(str(release.desk.org))
    jobs.collect(context)
    assert release.desk.rows(row) == [(BEFORE, hub.clock())]
    history = "SELECT count(*) FROM hub.row_history WHERE table_name = 'release_canary'"
    before = release.desk.rows(history)
    hub.clock.advance(1)
    jobs.collect(context)
    assert release.desk.rows(row) == [(BEFORE, hub.clock())]
    assert release.desk.rows(history) == before
    assert release.stored() == ("waiting", None)


def test_a_moved_canary_fails(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).running()
    release.desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = 'vm_start_failed' WHERE id = %s", release.session
    )
    release.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, %s, 0, 'working', created_at + interval '1 second'"
        " FROM hub.session WHERE id = %s",
        new_id(),
        release.desk.scene.other_device.id,
        release.session,
    )
    release.settle()
    assert release.stored() == ("failed", "moved")


# ----------------------------------------------------------------------------------------------- the end without a run


def _refuse(release: Release) -> None:
    release.merge(relying=False)


def _wait(release: Release) -> None:
    release.hub.clock.advance(MAX_VALIDITY.total_seconds())


def _close(release: Release) -> None:
    release.desk.scene.writer.browser.post(f"/v1/tasks/{release.task}/close", json={})


@pytest.mark.parametrize(
    ("happens", "reason"),
    [
        (_void, "release_void"),
        (_refuse, "merge_refused"),
        (_wait, "expired"),
        (_close, "task_ended"),
    ],
)
def test_a_canary_that_never_had_a_device_ends_and_its_task_is_closed(
    checkpoints: Checkpoints, happens: Callable[[Release], None], reason: str
) -> None:
    release = Release.approved(checkpoints).create()
    happens(release)
    release.settle()
    assert release.stored() == ("ended", reason)
    assert release.desk.rows("SELECT state FROM hub.task WHERE id = %s", release.task) == [("closed",)]
    assert _events(release)[-1] == ("canary_ended", reason)


def test_a_merge_that_may_be_approved_again_keeps_the_canary_waiting(checkpoints: Checkpoints) -> None:
    """The merge was refused for want of the GitHub approval (section 7): the person approves the same request again,
    and its one canary (`exists`) is there for the new merge; no new approval ends it as `expired`."""
    release = Release.approved(checkpoints).create()
    refuse = "UPDATE hub.merge_request SET state = 'refused', reason = %s, ended_at = now()"
    for reason in sorted(review.RENEWABLE):
        release.desk.execute(refuse, reason)
        release.settle()
        assert release.stored() == ("waiting", None), reason
    assert not release.bind().running  # nothing was merged: no device is named
    release.hub.clock.advance(MAX_VALIDITY.total_seconds())
    release.settle()
    assert release.stored() == ("ended", "expired")


def test_opening_a_device_again_ends_a_canary_that_has_not_started(checkpoints: Checkpoints, shell: Shell) -> None:
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle()
    release.close()
    assert release.bind().running
    assert shell("reopen", release.device.id, COMMIT, release.request)[0] == 0
    stopped = (1, canary.SENTENCES["rollout_stopped"] + "\n")
    assert shell("canary", release.device.id, COMMIT, release.request) == stopped  # at once, before the job's pass
    assert release.place() is None
    release.settle()
    assert release.stored() == ("ended", "rollout_stopped")
    assert shell("canary", release.device.id, COMMIT, release.request) == stopped


def _reopens(release: Release, connection: Any) -> None:
    now = release.hub.clock()
    assert rollout.reopen(connection, UUID(release.device.id), COMMIT, release.request, now).done


def _stops(release: Release, connection: Any) -> None:
    canary.stop(connection, release.request, release.hub.clock())


def _judges(release: Release, connection: Any) -> None:
    assert lock_task(connection, release.task) is not None


def _reads(release: Release, connection: Any) -> None:
    assert canary._locked(connection, UUID(release.task)) is not None


@pytest.mark.parametrize(
    ("audits", "takes_the_row", "answer"),
    [
        (_reopens, _stops, canary.SENTENCES["rollout_stopped"]),
        (_judges, _reads, "The canary may start on the device now."),
    ],
    ids=["release reopen", "the pass of the job"],
)
def test_the_command_waits_for_the_audit_lock_holding_no_row(
    checkpoints: Checkpoints,
    audits: Callable[[Release, Any], None],
    takes_the_row: Callable[[Release, Any], None],
    answer: str,
) -> None:
    """The one lock order of the hub (`agent_hub.sessions.taskstate`): the audit lock, then the row. The other writer
    (`release reopen`, the job's pass) holds the audit lock; the command starts and waits; then that writer takes the
    canary's row. A command that held the row while it waited closed a cycle, and PostgreSQL ended one of the two
    (`deadlock detected`). The other writer goes on only once the command waits, so a regression fails on every run."""
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle()
    release.close()
    with ThreadPoolExecutor(max_workers=1) as worker:
        with release.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails, it never hangs
            audits(release, connection)
            binding = worker.submit(release.bind)
            until_waiting(release.hub.pool, what="the command")
            takes_the_row(release, connection)
        assert binding.result(timeout=30).text == answer


def test_a_bound_canary_its_device_never_took_ends(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).create()
    release.merge()
    release.settle()
    release.close()
    assert release.bind().running
    release.desk.offline(release.device)
    assert release.place() is None
    release.hub.clock.advance(canary.RUN_MAX.total_seconds())
    release.settle()
    assert release.stored() == ("ended", "not_placed")


def test_a_device_named_late_has_its_full_hour(checkpoints: Checkpoints) -> None:
    """The 24 hours are the wait for the rollout to name a device; once named, only the hour of the binding counts."""
    release = Release.approved(checkpoints).create()
    release.merge()
    release.hub.clock.advance(MAX_VALIDITY.total_seconds() - 60)
    release.desk.online(release.device)
    release.settle()
    release.close()
    assert release.bind().running
    release.hub.clock.advance(canary.RUN_MAX.total_seconds() - 1)  # past 24 hours since the creation
    release.settle()
    assert release.stored() == ("waiting", None)
    release.desk.online(release.device)
    assert release.place() == release.device.id


def test_the_end_without_a_placement_lifts_the_restriction_to_the_device(
    checkpoints: Checkpoints, shell: Shell
) -> None:
    """Rule E-78 point 6: the task is tied to the named device only until the canary ended. The
    step that ends the canary closes the task and lifts the hold; opened again, it is placed like every other task."""
    release = Release.approved(checkpoints).create()
    desk, other = release.desk, release.desk.scene.other_device
    release.merge()
    release.settle()
    release.close()
    assert release.bind().running
    desk.offline(release.device)
    desk.online(other)
    assert release.place() is None  # held: the other device is free and gets nothing
    release.hub.clock.advance(canary.RUN_MAX.total_seconds())
    release.settle()
    assert release.stored() == ("ended", "not_placed")
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", release.task) == [("closed",)]
    red = (cli.EXIT_NOT_DONE, canary.SENTENCES["not_placed"] + "\n")
    assert shell("canary", release.device.id, COMMIT, release.request) == red
    desk.online(other)
    status, body = error(desk.prompt(desk.scene.writer, release.task))
    assert status == 200, body
    release.place()
    placed = "SELECT DISTINCT device_id::text FROM hub.session WHERE task_id = %s AND device_id IS NOT NULL"
    assert desk.rows(placed, release.task) == [(other.id,)]
    assert release.stored() == ("ended", "not_placed")  # a run elsewhere is no proof for the named device


# --------------------------------------------------------------------------------------------------- the pure parts

NOW = datetime.fromisoformat("2026-11-21T12:00:00+00:00")
HERE, THERE = UUID(new_id()), UUID(new_id())
FOUND = canary.Canary(
    task=UUID(new_id()),
    release=UUID(new_id()),
    org=UUID(new_id()),
    wg=UUID(new_id()),
    state="waiting",
    reason=None,
    device=HERE,
    commit=COMMIT,
    bound_at=NOW,
    base=BEFORE,
    seen=BEFORE,
    parents=[],
    signature="VALID",
    read_at=NOW - timedelta(seconds=1),
    stopped_at=None,
    created_at=NOW,
    request="a" * 64,
    number=NUMBER,
    request_state="ordered",
    merge_state="merged",
    merge_sha=COMMIT,
    merge_reason=None,
)
WORKS = canary.Ran(HERE, "working", NOW, None, None, 0, False)
PUSHED = dataclasses.replace(WORKS, committed=NOW, pushed=NOW)
GOOD = facts.Head(MADE, "VALID", (BEFORE,))
OLD = facts.Head(BEFORE, "VALID", ())
PENDING = dataclasses.replace(GOOD, signature="OCSP_PENDING")


@pytest.mark.parametrize(
    ("ran", "seen", "after", "end"),
    [
        (WORKS, None, timedelta(0), None),
        (PUSHED, GOOD, timedelta(0), ("passed", None)),
        (PUSHED, None, canary.IDLE_GRACE, None),
        (PUSHED, None, canary.RUN_MAX, ("failed", "unread")),
        (PUSHED, OLD, timedelta(0), None),
        (PUSHED, OLD, canary.IDLE_GRACE, ("failed", "no_new_head")),
        (PUSHED, dataclasses.replace(GOOD, signature="UNSIGNED"), timedelta(0), ("failed", "unverified")),
        (PUSHED, PENDING, timedelta(0), None),
        (PUSHED, PENDING, canary.IDLE_GRACE, ("failed", "unverified")),
        (PUSHED, dataclasses.replace(GOOD, parents=(COMMIT,)), timedelta(0), ("failed", "wrong_parent")),
        (dataclasses.replace(PUSHED, device=THERE), GOOD, timedelta(0), ("failed", "moved")),
        (dataclasses.replace(WORKS, followed=True), None, timedelta(0), ("failed", "moved")),
        (dataclasses.replace(WORKS, state="failed"), None, timedelta(0), ("failed", "session_failed")),
        (dataclasses.replace(WORKS, state="stopped"), None, timedelta(0), ("failed", "session_ended")),
        (dataclasses.replace(WORKS, state="idle"), None, timedelta(0), None),
        (dataclasses.replace(WORKS, state="idle"), None, canary.IDLE_GRACE, ("failed", "no_commit")),
        (dataclasses.replace(WORKS, state="idle", open=1), None, canary.IDLE_GRACE, None),
        (WORKS, None, canary.RUN_MAX, ("failed", "too_slow")),
    ],
)
def test_the_judgement_of_a_canary_that_had_a_device(
    ran: canary.Ran, seen: facts.Head | None, after: timedelta, end: tuple[str, str | None] | None
) -> None:
    """`seen`: the head kept by a read at the moment of the judgement; None: only the one from before the push."""
    found = FOUND
    if seen is not None:
        found = dataclasses.replace(
            FOUND, seen=seen.sha, parents=list(seen.parents), signature=seen.signature, read_at=NOW + after
        )
    assert canary.judge(found, ran, NOW + after) == end


def test_a_push_that_left_no_branch_is_no_new_head() -> None:
    found = dataclasses.replace(FOUND, seen=None, parents=None, signature=None, read_at=NOW + canary.IDLE_GRACE)
    assert canary.judge(found, PUSHED, NOW + canary.IDLE_GRACE) == ("failed", "no_new_head")


def _signed(signature: Any) -> dict[str, Any]:
    """GitHub's answer for the canary's commit with this `signature`."""
    found = head(MADE)
    found["data"]["repository"]["ref"]["target"]["signature"] = signature
    return found


def test_the_head_of_the_canary_branch_is_read_strictly() -> None:
    assert facts.parse_head(head(MADE)) == GOOD
    assert facts.parse_head(head(None)) is None
    for signature, state in (
        (None, "UNSIGNED"),
        ({"isValid": False, "state": "OCSP_PENDING"}, "OCSP_PENDING"),
        ({"isValid": False, "state": "VALID"}, "INVALID"),  # GitHub contradicts itself: not valid
    ):
        assert facts.parse_head(_signed(signature)) == dataclasses.replace(GOOD, signature=state)
    malformed = head(MADE)
    del malformed["data"]["repository"]["ref"]["target"]["parents"]
    for body, code in (
        ({"errors": [{"type": "FORBIDDEN"}]}, "graphql_error"),
        ({"data": {"repository": None}}, "invalid_answer"),
        ({"data": {"repository": {}}}, "invalid_answer"),
        (malformed, "invalid_answer"),
        (head("short"), "invalid_answer"),
        (_signed({"isValid": True}), "invalid_answer"),
        (_signed({"isValid": True, "state": "valid"}), "invalid_answer"),
    ):
        with pytest.raises(facts.FactError, match=code):
            facts.parse_head(body)


def test_the_canary_branch_is_read_with_the_read_scope_and_a_401_asks_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hub_meter, "METER", hub_meter.Meter())
    seen: list[Any] = []
    tokens = Tokens("o")
    assert reader(tokens, head(MADE), seen=seen).read_head("o") == GOOD
    assert tokens.asked == [("dfxswiss/agent", dict(READ), "o")]
    assert seen[0]["variables"] == {"owner": "dfxswiss", "name": "agent", "branch": "refs/heads/release-canary"}
    answers = [httpx.Response(401, json={}), httpx.Response(200, json=head(MADE))]
    renewing = RenewingTokens("o")
    found = facts.Reader(renewing, transport=httpx.MockTransport(lambda _request: answers.pop(0)))
    assert found.read_head("o") == GOOD
    assert renewing.dropped == ["t0ken0"]


def test_every_reason_has_one_sentence() -> None:
    for sentence in canary.SENTENCES.values():
        assert sentence.endswith(".")
        assert sentence.count(". ") == 0
