"""U-HUB-automerge (ADR-695 section 10): the hub decides auto-merge of a linked pull request on the facts the watching
device reports, orders the merge, counts refusals and stops; the workgroup switch and the setting of a link are a
person's records (`agent_hub.automerge.store`, `agent_hub.automerge.routes`, the watch of `agent_hub.contexts.watch`).

Red on the old state: no record, no route, no field of the watch - a person merged every pull request."""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import metrics, store
from agent_hub.automerge.rules.policy import GATE_WORK_MINIMUM
from agent_hub.contexts import store as pr_links
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import device_view
from agent_hub.operations import readying
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.sessions.effects import Effects
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.automerge.support import device_attempt, hub_key, kept_facts, sha_of, translate
from tests.platform.hub.contexts.support import NO_AUTO_MERGE, NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import link as person_link
from tests.platform.hub.contexts.test_pr_watch import (
    NOTICE,
    answer,
    checkpoints_wg,
    item,
    links,
    report,
    watched,
)
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.seeding import storing
from tests.platform.hub.tasks.support import audit_rows

PINNED_PROTECTED_PATHS = (
    ".github/**",
    ".agent/ci.json",
    "src/agent_cli/a38_guard.py",
    "src/agent_cli/a38_review.py",
    "src/agent_cli/pr_guard_config.py",
    "src/agent_cli/pr_lifecycle.py",
    "src/agent_cli/readme_only.py",
    "src/agent_hub/automerge/**",
    "src/agent_hub/mergepolicy/**",
    "src/agent_hub/contexts/watch.py",
    "src/agent_hub/db/migrations/*_auto_merge*.sql",
    "src/agent_hub/operations/releases.py",
    "src/agent_hub/operations/register.py",
    "src/agent_runner/github/automerge*.py",
    "src/agent_runner/github/watch.py",
    "src/agent_runner/github/approval_policy.py",
    "src/agent_runner/github/approval-policy.json",
    "src/agent_runner/github/approval_gate.py",
    "src/agent_runner/github/merge.py",
    "src/agent_runner/github/merge_release.py",
    "src/agent_runner/github/review_rule.py",
    "src/agent_runner/crypto/prnotice.py",
    "src/agent_runner/reviews/criteria.py",
    "src/agent_runner/store/migrations/*_auto_merge*.sql",
    "src/agent_platform/automerge.py",
    "docs/platform/adr/695-auto-merge-per-task-and-pull-request.md",
    "docs/platform/adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md",
    "docs/platform/adr/1658-one-merge-assessment-of-the-hub-compared-in-shadow.md",
    "docs/platform/adr/1688-the-merge-executor-decides-with-the-merge-assessment.md",
    "docs/pull-request-lifecycle.md",
    "contracts/changes/ADR-695.md",
    "contracts/changes/ADR-1276.md",
    "contracts/changes/ADR-1658.md",
    "contracts/changes/ADR-1688.md",
    "contracts/changes/MERGE-RELEASE-BASE.md",
    "contracts/modes/auto_merge.json",
    "contracts/api/workgroup-*auto-merge*.json",
    "contracts/audit/*auto_merge*.json",
    "contracts/enums/auto-merge-reasons.json",
)
"""ADR-695 section 4: the built-in protected paths, pinned (the hub's matcher proves they cover the gate,
`tests/platform/hub/automerge/test_protected_gate.py`)."""


def test_the_built_in_protected_paths_are_pinned() -> None:
    assert store.PROTECTED_PATHS == PINNED_PROTECTED_PATHS
    assert len(store.PROTECTED_PATHS) <= 64  # the contract's `protected_paths`


HEAD = "H" * 42 + "A"
NEW_HEAD = "I" * 42 + "A"
FACTS = "F" * 42 + "Q"
OTHER_FACTS = "G" * 42 + "Q"
THIRD_FACTS = "E" * 42 + "Q"
PASSING: dict[str, Any] = {
    "head_key": HEAD,
    "facts_key": FACTS,
    "open": True,
    "draft": False,
    "fork": False,
    "draft_hold": "none",
    "base_listed": True,
    "base_release": False,
    "base_default": True,
    "base_excluded": False,
    "base_release_rule": False,
    "head_release": False,
    "guard": "success",
    "review2": "clean",
    "checks": "success",
    "migrations": "success",
    "mergeable": True,
    "changes_requested": False,
    "criteria": True,
    "protected": False,
    "rules_files": "none",
    "approvals": 0,
    "named_checks": "none",
    "head_at": "2026-11-21T10:00:00.000Z",
    "change_class": "tests",
    "review1": "clean",
    "guard_source": "status",
    "migration_files": False,
    "wording": True,
    "merge_methods": ["merge", "squash"],
    "light_missing": False,
    "red_checks": False,
}
"""Every condition holds, in a class (ADR-1276: only a head in a class merges, whatever wants the link)."""
READ: dict[str, Any] = {
    "ready_hold": {"state": "none", "holder": None, "else": "none", "ready": None},
    "review2_model_read": True,
}
"""What the hub's Ready rule reads besides: no person holds the draft, and the approval policy loaded."""
UNCLASSED: dict[str, Any] = {name: value for name, value in PASSING.items() if name != "change_class"}
"""The facts of a runner before the classes: no `change_class`, so in no class."""
FLAGS = {
    name: value
    for name, value in PASSING.items()
    if name not in ("head_key", "facts_key", "head_at", "merge_methods", "red_checks", "rules_files")
} | {"merge_method": "merge"}
"""What an audit row names of them (`store.FACT_FLAGS`, `store.FINISHED_FLAGS`): of the rules documents only the
reason `rules_mixed` or `rules_release` (ADR-4767), since a row holds at most 32 keys."""


def facts(**changes: Any) -> dict[str, Any]:
    return {**PASSING, **changes}


def reported(**changes: Any) -> dict[str, Any]:
    """The facts as a device's report names them by its contract: without `rules_files`, which the hub's build alone
    knows (ADR-4767). For a report sent as it is; `full` gives the facts to the hub's build instead."""
    return {name: value for name, value in facts(**changes).items() if name != "rules_files"}


def merge_item(found: dict[str, Any] | None = None, attempt: dict[str, Any] | None = None, **extra: Any) -> Any:
    """A clean report item with the facts (`found`; None: not read) and an attempt outcome."""
    return item("clean", auto_merge={"facts": found, "attempt": attempt}, **extra)


def outcome(attempt: dict[str, Any], result: str, code: str | None = None) -> dict[str, Any]:
    return {"id": attempt["id"], "outcome": result, "code": code}


def decided(checkpoints: Checkpoints, *items: Any) -> list[Any]:
    """The `auto_merge` of each answer item without `dispatch` and `tell`, which every answer names (`full` keeps
    them; the tests of the owner's rule of 2026-12-14 read them)."""
    return [plain(entry) for entry in full(checkpoints, *items)]


def full(checkpoints: Checkpoints, *items: Any) -> list[Any]:
    """The `auto_merge` of each answer item as the hub answers it. The facts an item names are the hub's own build of
    the link's core pull request (ADR-1316 P5, `support.kept_facts`); the device reports only the attempt's outcome."""
    sent = []
    for entry in items:
        merge = entry.get("auto_merge")
        if isinstance(merge, dict) and "facts" in merge:
            merge = dict(merge)
            kept_facts(checkpoints, entry["tag"], merge.pop("facts"))
        sent.append({**entry, "auto_merge": merge} if merge is not None else entry)
    status, body = report(checkpoints, *sent)
    assert status == 200, body
    for entry in body["items"]:
        clear_heads(entry.get("auto_merge"))
    return [entry.get("auto_merge") for entry in body["items"]]


def clear_heads(found: Any) -> Any:
    """Check the head in the clear the hub names beside each head key - the SHA of that head (`support.sha_of`) - and
    leave it out, so the tests compare the keys as before (ADR-1316 P5)."""
    if not isinstance(found, dict):
        return found
    for name in ("attempt", "dispatch", "ready", "tell"):
        sub = found.get(name)
        if isinstance(sub, dict):
            sub = translate(sub)  # the hub's own keys as the test's keys (`support.kept_facts`)
            key = sub.get("head_key")
            assert sub.pop("head_sha", None) in (None if key is None else sha_of(key), None), sub
            found[name] = sub
    return found


def plain(entry: Any) -> Any:
    if entry is None:
        return None
    assert {"dispatch", "ready", "tell"} <= set(entry), entry
    return {key: value for key, value in entry.items() if key not in ("dispatch", "ready", "tell")}


def company(
    checkpoints: Checkpoints, *, enabled: bool = True, owner_kind: str = "org", owner: str | None = None
) -> str:
    """A GitHub record of the organization (ADR-681), enabled for the workgroup."""
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    record = uuid7()
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary, owner_kind) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, now(), now(), false, %s)",
        record,
        owner or scene_.org,
        bytes(40),
        bytes(64),
        owner_kind,
    )
    if enabled:
        desk.execute(
            "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, now())",
            record,
            scene_.wg,
            scene_.admin.id,
        )
    return record


def release_path(checkpoints: Checkpoints, wg: str | None = None) -> str:
    return f"/v1/workgroups/{wg or checkpoints.scene.wg}/auto-merge"


def switch(
    checkpoints: Checkpoints, enabled: bool = True, identity: str | None = None, actor: Any = None, **options: Any
) -> tuple[int, Any]:
    who = actor or checkpoints.scene.admin
    body = {"enabled": enabled, "identity_id": identity}
    return error(who.browser.put(release_path(checkpoints), json=body, **options))


def setting(
    checkpoints: Checkpoints, value: str = "on", conditions: Any = None, *, actor: Any = None, path: str | None = None,
    **options: Any,
) -> tuple[int, Any]:  # fmt: skip
    who = actor or checkpoints.scene.writer
    body: dict[str, Any] = {"setting": value}
    if conditions is not None:
        body["conditions"] = conditions
    target = path or f"/v1/workgroups/{checkpoints.scene.wg}/pr-links/1/{TAG}/auto-merge"
    return error(who.browser.put(target, json=body, **options))


def mode(checkpoints: Checkpoints, task: str, on: bool = True) -> None:
    client = checkpoints.scene.writer.browser
    path = f"/v1/tasks/{task}/modes/{store.MODE}"
    response = client.put(path, json={}) if on else client.delete(path)
    assert response.status_code == 200, response.text


def shown(checkpoints: Checkpoints) -> dict[str, Any]:
    [row] = [entry for entry in links(checkpoints) if entry["tag"] == TAG]
    return dict(row["auto_merge"])


def assignment(checkpoints: Checkpoints) -> Any:
    [found] = [entry for entry in watched(checkpoints)["items"] if entry["tag"] == TAG]
    return clear_heads(found.get("auto_merge"))


def linked(checkpoints: Checkpoints) -> tuple[str, str]:
    """`scene` of the watch's tests - a task with a working session on the device and a device link of it - with the
    link stored by the function of its route, but as a test's own data (`storing`, F-PR2306)."""
    checkpoints_wg[0] = str(checkpoints.outbox.desk.wg)
    task, session = checkpoints.outbox.session()
    hub, device, effects = checkpoints.outbox.desk.hub, UUID(checkpoints.outbox.device.id), Effects()
    with storing(hub.pool) as connection:
        replayed = pr_links.link_pr(
            connection,
            device_view(connection, device, hub.config.platform_root_key),
            device,
            session_id=session,
            epoch=1,
            tag=TAG,
            sealed=sealed(task, f"device:{session}"),
            now=hub.clock(),
            effects=effects,
        )
    effects.flush()
    assert not replayed
    return task, session


def ready(checkpoints: Checkpoints) -> tuple[str, str, str]:
    """A watched link set `on` in a workgroup switched on with a merge account: `(task, session, identity)`. All three
    are stored with the functions of their routes (`linked`, `switch`, `setting`), but as a test's own data (`storing`,
    F-PR2306): nearly every test here starts with them, and only the tests of the routes request them."""
    task, session = linked(checkpoints)
    identity = company(checkpoints)
    hub, scene_ = checkpoints.outbox.desk.hub, checkpoints.scene
    wg, admin, writer = UUID(scene_.wg), UUID(scene_.admin.id), UUID(scene_.writer.id)
    with storing(hub.pool) as connection:
        store.set_release(connection, admin, wg, enabled=True, identity_id=UUID(identity), now=hub.clock())
    with storing(hub.pool) as connection:
        store.set_link(connection, writer, wg, 1, TAG, setting="on", conditions=None, now=hub.clock())
    return task, session, identity


def ordered(checkpoints: Checkpoints, facts_key: str = FACTS, head_key: str = HEAD) -> dict[str, Any]:
    """Report passing facts: the hub orders no device to merge (WP-29a, RG-04) and, without its merge executor in these
    tests, the link waits `executor_unavailable`; then the attempt a hub before WP-29a would have ordered a device to
    carry out on these facts (`support.device_attempt`), whose outcome the tests report."""
    [found] = decided(checkpoints, merge_item(facts(facts_key=facts_key, head_key=head_key)))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None), found
    attempt = device_attempt(checkpoints, TAG, facts_key=facts_key)
    assert attempt["head_key"] == head_key
    return attempt


def pending(identity: str | None, attempt: dict[str, Any] | None = None) -> dict[str, Any]:
    """The assignment of a candidate without an order (`attempt` None) or of a link whose outcome alone is pending
    (`attempt` that link's): no order, only the attempt's ID to report, the merge account only while the workgroup
    holds nothing (ADR-695 section 10 point 2)."""
    found: dict[str, Any] = {
        "identity_id": identity,
        "protected_paths": list(store.PROTECTED_PATHS),
        "release_bases": ["staging", "main"],
        "checks": [],
        "attempt": None,
        "finished": True,
    }
    if attempt is not None:
        found["pending_attempt"] = {"id": attempt["id"]}
    return found


HELD = ("waiting", "executor_unavailable", None)
"""The event of a report on which every condition holds: the hub orders no device to merge (WP-29a, RG-04) and,
without its merge executor in these tests, the link waits `executor_unavailable`."""


def events(checkpoints: Checkpoints) -> list[tuple[str, str | None, str | None]]:
    """`(event, reason, code)` of the `pr.auto_merge` audit rows, checked against their contract."""
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    return [(row[3]["event"], row[3]["reason"], row[3]["code"]) for row in rows]


# ---------------------------------------------------------------------------------------------- nothing by default


def test_every_link_is_a_candidate_by_default(checkpoints: Checkpoints) -> None:
    """Owner decision of 2026-12-14 ("wenn du es machen musst ist es ein bug"): no setting, no mode and no switch of a
    person is needed - only the merge account of ADR-695 D4. Red on the old state: without a row the workgroup switch
    was off, and a link nobody set was a candidate only for a head in a class of its repository."""
    desk = checkpoints.outbox.desk
    task, _session = linked(checkpoints)
    # nobody did anything: the switch is on without a row, the workgroup names no merge account - shown, never assigned
    status, body = error(checkpoints.scene.reader.browser.get(release_path(checkpoints)))
    assert (status, body) == (200, {"enabled": True, "identity_id": None, "set_by": None, "set_at": None})
    held = {**NO_AUTO_MERGE, "state": "waiting", "reason": "no_merge_account"}
    assert shown(checkpoints) == held
    assert "auto_merge" not in watched(checkpoints)["items"][0]
    # a device that still reports auto-merge for a link the workgroup holds changes nothing
    assert decided(checkpoints, merge_item(facts())) == [
        {"state": "waiting", "reason": "no_merge_account", "attempt": None}
    ]
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_state") == [(0,)]
    assert events(checkpoints) == []
    # with a merge account the link is a candidate: the assignment names the account, the protected paths, the release
    # branches and `finished`; `by_class` asks for the class of the head, which decides the merge (ADR-1276)
    identity = company(checkpoints)
    assert switch(checkpoints, identity=identity)[0] == 200
    # no report has reached the hub yet (ADR-1316 P5: never the silent `unread`)
    assert shown(checkpoints) == {**NO_AUTO_MERGE, "effective": True, "state": "waiting", "reason": "not_read_yet"}
    assert assignment(checkpoints) == {**pending(identity), "by_class": True}
    assert store.PROTECTED_PATHS == PINNED_PROTECTED_PATHS
    # the task's mode changes nothing but the class (it wanted the link before too)
    mode(checkpoints, task)
    assert assignment(checkpoints) == pending(identity)
    mode(checkpoints, task, on=False)
    # the workgroup switch is the emergency stop
    assert switch(checkpoints, enabled=False, identity=identity)[0] == 200
    assert shown(checkpoints) == {**held, "reason": "workgroup_off"}
    assert "auto_merge" not in watched(checkpoints)["items"][0]
    assert switch(checkpoints, identity=identity)[0] == 200
    # a person's `off` is the explicit opt-out; `inherit` takes the link back
    assert setting(checkpoints, "off")[0] == 200
    assert shown(checkpoints) == {**NO_AUTO_MERGE, "setting": "off"}
    assert "auto_merge" not in watched(checkpoints)["items"][0]
    assert setting(checkpoints, "inherit")[0] == 200
    assert shown(checkpoints)["effective"] is True


def test_a_merge_account_must_stay_a_company_record_enabled_for_the_workgroup(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    _task, _session, identity = ready(checkpoints)
    assert shown(checkpoints)["effective"] is True
    # the enablement for the workgroup removed (ADR-113): no merge account any more, nothing is assigned
    desk.execute("DELETE FROM hub.github_enablement WHERE identity_id = %s", identity)
    assert (shown(checkpoints)["effective"], shown(checkpoints)["reason"]) == (False, "no_merge_account")
    assert assignment(checkpoints) is None
    found = decided(checkpoints, merge_item(facts()))
    assert found == [{"state": "waiting", "reason": "no_merge_account", "attempt": None}]


# ---------------------------------------------------------------------------------------------- the person's records


def test_only_an_admin_of_the_organization_switches_the_workgroup(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    linked(checkpoints)
    identity = company(checkpoints)
    for actor in (scene_.writer, scene_.reader):
        assert switch(checkpoints, identity=identity, actor=actor)[0] == 403
    assert switch(checkpoints, identity=identity, actor=scene_.stranger)[0] in (403, 404)
    assert error(scene_.stranger.browser.get(release_path(checkpoints)))[0] in (403, 404)
    unknown = scene_.admin.browser.put(release_path(checkpoints, new_id()), json={"enabled": True, "identity_id": None})
    assert unknown.status_code == 404
    # the merge account must be a company record of the organization enabled for the workgroup
    invalid = (400, {"error": "request_invalid", "detail": {"pointers": ["/identity_id"]}})
    assert switch(checkpoints, identity=uuid7()) == invalid
    assert switch(checkpoints, identity=company(checkpoints, enabled=False)) == invalid
    assert switch(checkpoints, identity=company(checkpoints, owner_kind="user", owner=scene_.writer.id)) == invalid
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_release") == [(0,)]
    # switched on, the same again changes nothing, switched off the row stays (E-66)
    status, body = switch(checkpoints, identity=identity)
    assert status == 200
    assert (body["enabled"], body["identity_id"], body["set_by"]) == (True, identity, scene_.admin.id)
    assert error(scene_.reader.browser.get(release_path(checkpoints))) == (200, body)
    assert switch(checkpoints, identity=identity) == (200, body)
    status, off = switch(checkpoints, enabled=False, identity=identity)
    assert (status, off["enabled"], off["identity_id"]) == (200, False, identity)
    assert desk.rows("SELECT enabled, identity_id::text FROM hub.auto_merge_release") == [(False, identity)]
    rows = audit_rows(desk, store.AUDIT_RELEASE)
    assert [(row[0], str(row[1]), row[3]) for row in rows] == [
        ("user", scene_.admin.id, {"enabled": True, "identity_id": identity}),
        ("user", scene_.admin.id, {"enabled": False, "identity_id": identity}),
    ]
    kept = history(desk.hub.pool, "auto_merge_release")
    assert [(op, old["enabled"], kind) for op, _key, old, kind, _sel in kept] == [("update", True, "wg")]
    # an archived workgroup is not switched
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", scene_.wg)
    assert switch(checkpoints, identity=identity)[0] == 403


def test_the_shown_default_put_without_a_row_writes_and_audits_nothing(checkpoints: Checkpoints) -> None:
    """03-api.md: the same values again change nothing - also the default shown without a row (on, no account)."""
    desk = checkpoints.outbox.desk
    linked(checkpoints)
    default = {"enabled": True, "identity_id": None, "set_by": None, "set_at": None}
    assert switch(checkpoints, identity=None) == (200, default)
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_release") == [(0,)]
    assert audit_rows(desk, store.AUDIT_RELEASE) == []
    # off without a row differs from the default: written and audited
    status, off = switch(checkpoints, enabled=False)
    assert (status, off["enabled"], off["identity_id"]) == (200, False, None)
    assert len(audit_rows(desk, store.AUDIT_RELEASE)) == 1


def test_a_person_sets_the_link(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    task, _session = linked(checkpoints)
    conditions = {"github_approvals": 1, "checks": ["e2e", "lint"], "quiet_minutes": 30}
    status, body = setting(checkpoints, "on", conditions)
    assert (status, body) == (
        200,
        {**NO_AUTO_MERGE, "setting": "on", "conditions": conditions, "state": "waiting", "reason": "no_merge_account"},
    )
    assert shown(checkpoints) == body
    # the same setting again changes nothing; a partial condition object means none for the absent fields
    assert setting(checkpoints, "on", conditions) == (200, body)
    status, partial = setting(checkpoints, "on", {"quiet_minutes": 5})
    assert partial["conditions"] == {"github_approvals": 0, "checks": [], "quiet_minutes": 5}
    # without `conditions` the stored ones stay (the agent tool's `pr auto-merge on`); `{}` clears them (the web)
    assert setting(checkpoints, "inherit")[1]["conditions"] == partial["conditions"]
    assert setting(checkpoints, "inherit", {})[1]["conditions"] == NO_AUTO_MERGE["conditions"]
    assert setting(checkpoints, "inherit")[1]["conditions"] == NO_AUTO_MERGE["conditions"]
    rows = audit_rows(desk, store.AUDIT_SETTING)
    assert {(row[0], str(row[1]), row[2]) for row in rows} == {("user", scene_.writer.id, TAG)}
    assert [row[3] for row in rows] == [
        {"epoch": 1, "setting": "on", "github_approvals": 1, "checks": 2, "quiet_minutes": 30},
        {"epoch": 1, "setting": "on", "github_approvals": 0, "checks": 0, "quiet_minutes": 5},
        {"epoch": 1, "setting": "inherit", "github_approvals": 0, "checks": 0, "quiet_minutes": 5},
        {"epoch": 1, "setting": "inherit", "github_approvals": 0, "checks": 0, "quiet_minutes": 0},
    ]
    assert desk.rows("SELECT task_id::text FROM hub.audit WHERE action = %s", store.AUDIT_SETTING) == [(task,)] * 4
    assert [kept[0] for kept in history(desk.hub.pool, "pr_link_auto_merge")] == ["update"] * 3
    # a check name: 1-200 printable characters without a space at either end
    longest = "c" * 199 + "d"
    assert setting(checkpoints, "inherit", {"checks": ["unit tests", longest]})[1]["conditions"]["checks"] == [
        "unit tests",
        longest,
    ]
    assert setting(checkpoints, "inherit", {})[0] == 200
    # only a writer of the workgroup, only a link that exists, only valid conditions
    assert setting(checkpoints, actor=scene_.reader)[0] == 403
    assert setting(checkpoints, actor=scene_.stranger)[0] in (403, 404)
    base = f"/v1/workgroups/{scene_.wg}/pr-links"
    assert setting(checkpoints, path=f"{base}/1/{OTHER}/auto-merge") == (404, {"error": "not_found"})
    for epoch, tag in (("0", TAG), ("2147483648", TAG), ("x", TAG), ("1", "short")):
        found = setting(checkpoints, path=f"{base}/{epoch}/{tag}/auto-merge", extensions=NOT_CONTRACT)
        assert found == (404, {"error": "not_found"}), (epoch, tag)
    for wrong in (
        {"checks": ["e2e", "e2e"]},
        {"github_approvals": 11},
        {"quiet_minutes": -1},
        {"checks": ["\n"]},
        {"checks": [""]},
        {"checks": [" e2e"]},
        {"checks": ["e2e "]},
        {"checks": ["c" * 201]},
    ):
        assert setting(checkpoints, "on", wrong, extensions=NOT_CONTRACT)[0] == 400, wrong
    assert setting(checkpoints, "always", extensions=NOT_CONTRACT)[0] == 400
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 6


@pytest.mark.parametrize("level", ["read", None])
def test_an_admin_sets_the_link_without_write_access_until_the_workgroup_is_archived(
    checkpoints: Checkpoints, level: str | None
) -> None:
    """ADR-1660, amendment of 2026-12-29: two admins do not differ by the workgroups each was added to; a member who
    only reads is refused as before."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    linked(checkpoints)
    key = (scene_.wg, scene_.admin.id)
    if level is None:
        desk.execute(
            "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %s AND user_id = %s",
            *key,
        )
    else:
        desk.execute("UPDATE hub.wg_access SET access = %s WHERE wg_id = %s AND user_id = %s", level, *key)
    status, body = setting(checkpoints, "off", actor=scene_.admin)
    assert (status, body["setting"]) == (200, "off")
    assert shown(checkpoints)["setting"] == "off"
    assert [str(row[1]) for row in audit_rows(desk, store.AUDIT_SETTING)] == [scene_.admin.id]
    unknown = f"/v1/workgroups/{new_id()}/pr-links/1/{TAG}/auto-merge"
    assert setting(checkpoints, actor=scene_.admin, path=unknown) == (404, {"error": "not_found"})
    assert setting(checkpoints, actor=scene_.reader)[0] == 403
    desk.execute("UPDATE hub.wg SET is_default = false, archived_seq = created_seq + 1 WHERE id = %s", scene_.wg)
    assert setting(checkpoints, actor=scene_.admin) == (403, {"error": "forbidden"})


def test_the_rows_of_a_link_go_with_the_link(checkpoints: Checkpoints) -> None:
    """`pr unlink` removes a person's link; its auto-merge setting and state go with it (cascade, as its watch)."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    task, _session = checkpoints.outbox.session()
    body = {"epoch": 1, "tag": TAG, "sealed": sealed(task, f"user:{scene_.writer.id}"), "task_id": task}
    assert scene_.writer.browser.post(f"/v1/workgroups/{scene_.wg}/pr-links", json=body).status_code == 201
    assert setting(checkpoints, "on")[0] == 200
    desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, refusals, updated_at)"
        " VALUES (%s, 1, %s, 'stopped', 3, now())",
        scene_.wg,
        TAG,
    )
    removed = scene_.writer.browser.delete(f"/v1/workgroups/{scene_.wg}/pr-links/1/{TAG}")
    assert removed.status_code in (200, 204), removed.text
    assert desk.rows("SELECT count(*) FROM hub.pr_link_auto_merge") == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_state") == [(0,)]


# ---------------------------------------------------------------------------------------------- the decision


def test_a_merge_is_ordered_once_every_condition_holds(
    checkpoints: Checkpoints, caplog: pytest.LogCaptureFixture
) -> None:
    desk = checkpoints.outbox.desk
    ready(checkpoints)
    before = dict(metrics.COUNTS)
    # facts that could not be read never pass
    assert decided(checkpoints, merge_item(None)) == [{"state": "waiting", "reason": "not_read_yet", "attempt": None}]
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == [
        {"state": "waiting", "reason": "guard", "attempt": None}
    ]
    assert shown(checkpoints)["reason"] == "guard"
    with caplog.at_level(logging.INFO, logger="agent_hub.automerge"):
        attempt = ordered(checkpoints)
    # every condition holds, but the hub orders no device to merge (WP-29a, RG-04): without its executor it waits
    assert "metric agent_auto_merge_total result=waiting" in caplog.text
    assert "result=ordered" not in caplog.text
    assert metrics.COUNTS["ordered"] == before.get("ordered", 0)
    assert shown(checkpoints) == {
        **NO_AUTO_MERGE,
        "setting": "on",
        "effective": True,
        "state": "merging",
        "reason": None,
        "updated_at": shown(checkpoints)["updated_at"],
    }
    # an attempt a hub before WP-29a ordered (`ordered`): the assignment names only its ID, never an order, until the
    # device reports it; a report without its outcome orders nothing
    assert (assignment(checkpoints)["attempt"], assignment(checkpoints)["pending_attempt"]) == (
        None,
        {"id": attempt["id"]},
    )
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS))) == [
        {"state": "merging", "reason": None, "attempt": None}
    ]
    # merged: auto-merge of the link ends
    found = decided(checkpoints, item("merged", auto_merge={"facts": None, "attempt": outcome(attempt, "merged")}))
    assert found == [{"state": "merged", "reason": None, "attempt": None}]
    assert (shown(checkpoints)["state"], shown(checkpoints)["effective"]) == ("merged", False)
    # the task was told why it waited (`waiting`): no facts of a repository the hub does not keep, then the guard
    assert events(checkpoints) == [
        ("waiting", "not_read_yet", None),
        ("waiting", "guard", None),
        HELD,
        ("merged", None, None),
    ]
    rows = audit_rows(desk, store.AUDIT)
    plain = {"epoch": 1, "attempt": attempt["id"], "reason": None, "code": None}
    assert rows[0][3] == {**plain, "attempt": None, "event": "waiting", "reason": "not_read_yet"}
    assert rows[1][3] == {**plain, "attempt": None, "event": "waiting", "reason": "guard", **FLAGS, "guard": "pending"}
    # the facts it decided on, never a key
    assert rows[2][3] == {**plain, "attempt": None, "event": "waiting", "reason": "executor_unavailable", **FLAGS}
    assert rows[3][3] == {**plain, "event": "merged"}
    assert all(row[0] == "device" and row[2] == TAG for row in rows)
    assert metrics.COUNTS["merged"] == before.get("merged", 0) + 1
    # the hub's decision keeps its history (E-66): the values each change replaced
    kept = history(desk.hub.pool, "auto_merge_state")
    assert [(old.get("state"), old.get("reason")) for _op, _key, old, _kind, _sel in kept] == [
        (None, "not_read_yet"),
        (None, "guard"),  # only the reason changed
        ("waiting", "executor_unavailable"),  # the attempt of a hub before WP-29a (`ordered`)
        ("merging", None),
    ]


def test_a_link_set_on_merges_only_a_head_in_a_class(checkpoints: Checkpoints) -> None:
    """ADR-1276: the setting `on` is necessary, never sufficient. A head in no class waits `not_eligible` with its
    reason - shown on the link only while it waits so, audited on the task, audited again when the reason changes - and
    only a head in a class is ordered. The hub asks no device for the class of a link set `on` (rule E-88: the device
    reads it only for a link left `inherit`, as on develop), so such a head without a class is `not_asked`."""
    desk = checkpoints.outbox.desk
    ready(checkpoints)
    assert "by_class" not in assignment(checkpoints)  # no new read on the device for a link set `on`
    reports: list[tuple[dict[str, Any], str, str | None]] = [
        (facts(change_class="none"), "not_eligible", "no_class"),
        (facts(change_class="none", guard="pending"), "not_eligible", "no_class"),
        (UNCLASSED, "not_eligible", "not_asked"),
        (facts(change_class="markdown", review2="missing"), "review2", None),
    ]
    for found, reason, why in reports:
        assert decided(checkpoints, merge_item(found)) == [{"state": "waiting", "reason": reason, "attempt": None}]
        view = shown(checkpoints)
        assert (view["effective"], view["state"], view["reason"], view.get("class_reason")) == (
            True,
            "waiting",
            reason,
            why,
        )
        # a client before ADR-1276 reads a row without `not_eligible` as before: no new key there
        assert ("class_reason" in view) is (reason == "not_eligible")
    rows = audit_rows(desk, store.AUDIT)
    assert [(row[3]["reason"], row[3].get("class_reason"), row[3].get("change_class")) for row in rows] == [
        # `class_reason` stands for `change_class` in a row `not_eligible` (at most 32 keys of a detail)
        ("not_eligible", "no_class", None),
        ("not_eligible", "not_asked", None),
        ("review2", None, "markdown"),
    ]
    assert desk.rows("SELECT class_reason FROM hub.auto_merge_state") == [(None,)]
    # a class the contract does not know (the classes of P5, ADR-1316) is refused as the whole report is
    for change in ("feature_off", "bugfix"):
        status, _body = report(checkpoints, merge_item(reported(change_class=change)), extensions=NOT_CONTRACT)
        assert status == 400, change
    attempt = ordered(checkpoints, facts_key=THIRD_FACTS)
    assert desk.rows("SELECT state, class_reason FROM hub.auto_merge_state") == [("merging", None)]
    assert audit_rows(desk, store.AUDIT)[-1][3]["change_class"] == "tests"
    assert assignment(checkpoints)["pending_attempt"] == {"id": attempt["id"]}
    # the merge reported with facts of a runner before the classes: its row names no class and no reason
    merged = decided(checkpoints, merge_item(UNCLASSED, outcome(attempt, "merged")))
    assert merged == [{"state": "merged", "reason": None, "attempt": None}]
    last = audit_rows(desk, store.AUDIT)[-1][3]
    assert (last["event"], "change_class" in last, "class_reason" in last) == ("merged", False, False)


def test_a_merge_after_a_head_in_no_class_keeps_no_class_reason(checkpoints: Checkpoints) -> None:
    """ADR-1276: `class_reason` is set only while the row waits `not_eligible`. An attempt reported `outdated` while
    the next head is in no class (`not_eligible: no_class`), then the merge of that earlier attempt: the merged row
    keeps no class reason (Review 1 at edd7744)."""
    desk = checkpoints.outbox.desk
    by_default(checkpoints)
    attempt = ordered(checkpoints)
    newer = facts(change_class="none", head_key=NEW_HEAD, facts_key=OTHER_FACTS)
    [waiting] = decided(checkpoints, merge_item(newer, outcome(attempt, "outdated")))
    assert (waiting["state"], waiting["reason"]) == ("waiting", "not_eligible")
    assert desk.rows("SELECT class_reason FROM hub.auto_merge_state") == [("no_class",)]
    [merged] = decided(checkpoints, merge_item(None, outcome(attempt, "merged")))
    assert merged == {"state": "merged", "reason": None, "attempt": None}
    assert desk.rows("SELECT state, reason, class_reason FROM hub.auto_merge_state") == [("merged", None, None)]
    assert "class_reason" not in shown(checkpoints)


def test_off_on_the_pull_request_wins_over_the_mode_and_the_class(checkpoints: Checkpoints) -> None:
    """ADR-1276 section 1: a link set `off` is no candidate, whatever its task's mode or its class say."""
    task, _session = linked(checkpoints)
    identity = company(checkpoints)
    assert switch(checkpoints, identity=identity)[0] == 200
    mode(checkpoints, task)
    assert assignment(checkpoints) == pending(identity)
    assert setting(checkpoints, "off")[0] == 200
    assert "auto_merge" not in watched(checkpoints)["items"][0]
    assert decided(checkpoints, merge_item(facts(change_class="tests"))) == [
        {"state": "waiting", "reason": None, "attempt": None}
    ]
    assert shown(checkpoints) == {**NO_AUTO_MERGE, "setting": "off"}
    assert events(checkpoints) == []


@pytest.mark.parametrize(
    ("changes", "conditions", "reason"),
    [
        ({"base_release": True}, None, "release_base"),
        ({"base_default": True, "base_listed": False}, None, "release_base"),
        ({"base_listed": False, "base_default": False}, None, "base_not_allowed"),
        ({"protected": True}, None, "protected_path"),
        ({"fork": True}, None, "fork"),
        ({"open": False}, None, "closed"),
        ({"draft": True, "review2": "missing"}, None, "review2"),  # a finished draft is marked ready instead (Ready)
        ({"draft_hold": "unavailable"}, None, "draft_hold"),
        ({"checks": "failure"}, None, "checks"),
        ({"checks": "pending"}, None, "checks"),
        ({"review2": "missing"}, None, "review2"),
        ({"review2": "defects"}, None, "review2"),
        ({"migrations": "pending"}, None, "migrations"),
        ({"mergeable": False}, None, "not_mergeable"),
        ({"changes_requested": True}, None, "changes_requested"),
        ({"criteria": False}, None, "merge_criteria"),
        ({"approvals": 0}, {"github_approvals": 1}, "approvals"),
        ({"named_checks": "pending"}, {"checks": ["e2e"]}, "named_checks"),
        ({"head_at": "2026-11-21T11:59:00.000Z"}, {"quiet_minutes": 10}, "quiet_time"),
    ],
)
def test_every_missing_condition_holds_the_merge(
    checkpoints: Checkpoints, changes: dict[str, Any], conditions: Any, reason: str
) -> None:
    ready(checkpoints)
    if conditions is not None:
        assert setting(checkpoints, "on", conditions)[0] == 200
        assert assignment(checkpoints)["checks"] == conditions.get("checks", [])
    assert decided(checkpoints, merge_item(facts(**changes))) == [
        {"state": "waiting", "reason": reason, "attempt": None}
    ]
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", reason)
    assert assignment(checkpoints)["attempt"] is None
    assert events(checkpoints) == [("waiting", reason, None)]  # reported to the task, never merged


def test_the_1028_case_tells_the_task_and_merges_once_the_verdict_is_there(checkpoints: Checkpoints) -> None:
    """#1028: a ready pull request into `develop` of a repository whose guard is removed, light checks green, Review 2
    clean (ADR-1153: no opener's waiver counts any more), no conflict - but no check run `agent/approval`, because no
    approval gate judged it (`guard` `missing`). The hub waited with `guard` and told nobody; now the task's audit
    records why it waits, whenever the head or the first missing condition is new. Once the gate's verdict is on the
    same head, the merge is ordered on the next report."""
    desk = checkpoints.outbox.desk
    task, session, _identity = ready(checkpoints)
    case = {"guard": "missing", "review2": "clean", "base_default": True}
    for _report in range(3):  # the device reports every round: the reason is recorded once, not per round
        assert decided(checkpoints, merge_item(facts(**case))) == [
            {"state": "waiting", "reason": "guard", "attempt": None}
        ]
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", "guard")
    assert assignment(checkpoints)["attempt"] is None  # nothing is merged
    rows = audit_rows(desk, store.AUDIT)
    assert [(row[0], row[2]) for row in rows] == [("device", TAG)]
    assert rows[0][3] == {
        "epoch": 1,
        "event": "waiting",
        "attempt": None,
        "reason": "guard",
        "code": None,
        **FLAGS,
        **case,
    }
    assert desk.rows("SELECT task_id::text, session_id::text FROM hub.audit WHERE action = %s", store.AUDIT) == [
        (task, session)
    ]
    # the gate's verdict on the same head: every condition holds, the merge is ordered and carried out
    attempt = ordered(checkpoints, OTHER_FACTS)
    found = decided(checkpoints, item("merged", auto_merge={"facts": None, "attempt": outcome(attempt, "merged")}))
    assert found == [{"state": "merged", "reason": None, "attempt": None}]
    assert events(checkpoints) == [("waiting", "guard", None), HELD, ("merged", None, None)]


def test_the_task_is_told_again_for_a_new_head_or_another_condition(checkpoints: Checkpoints) -> None:
    """A `waiting` event for each new head or new first missing condition; reports that could not be read are told
    once (here `not_tied`, without facts), and the condition after them is told again."""
    ready(checkpoints)
    reports = [
        (facts(guard="missing"), "guard"),
        (facts(guard="missing"), "guard"),
        (facts(review2="missing"), "review2"),
        (facts(review2="missing", head_key=NEW_HEAD), "review2"),
        (None, "not_read_yet"),
        (facts(review2="missing", head_key=NEW_HEAD), "review2"),
    ]
    for found, reason in reports:
        assert decided(checkpoints, merge_item(found)) == [{"state": "waiting", "reason": reason, "attempt": None}]
    assert events(checkpoints) == [
        ("waiting", "guard", None),
        ("waiting", "review2", None),
        ("waiting", "review2", None),
        ("waiting", "not_read_yet", None),
        ("waiting", "review2", None),
    ]


def test_unread_facts_are_told_exactly_once(checkpoints: Checkpoints) -> None:
    """A candidate whose facts the device cannot read waits with the reason why (here `not_tied`: the hub cannot
    tie the link to a pull request): one `waiting` event without facts, not one per report without facts; told
    again only after the link waited for something else."""
    desk = checkpoints.outbox.desk
    ready(checkpoints)
    for _report in range(3):
        assert decided(checkpoints, merge_item(None)) == [
            {"state": "waiting", "reason": "not_read_yet", "attempt": None}
        ]
    assert events(checkpoints) == [("waiting", "not_read_yet", None)]
    [row] = audit_rows(desk, store.AUDIT)
    assert row[3] == {"epoch": 1, "event": "waiting", "attempt": None, "reason": "not_read_yet", "code": None}
    decided(checkpoints, merge_item(facts(checks="pending")))
    decided(checkpoints, merge_item(None))
    decided(checkpoints, merge_item(None))
    assert events(checkpoints) == [
        ("waiting", "not_read_yet", None),
        ("waiting", "checks", None),
        ("waiting", "not_read_yet", None),
    ]


def test_a_waiting_event_is_no_order_and_counted_as_waiting(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    before = dict(metrics.COUNTS)
    decided(checkpoints, merge_item(facts(checks="pending")))
    assert metrics.COUNTS["waiting"] == before.get("waiting", 0) + 1
    assert metrics.COUNTS["ordered"] == before.get("ordered", 0)


def test_refusals_count_per_head_and_stop_after_three(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    ready(checkpoints)
    first = ordered(checkpoints)
    refused = merge_item(facts(), outcome(first, "refused", "rights_denied"))
    assert decided(checkpoints, refused) == [{"state": "waiting", "reason": "refused", "attempt": None}]
    assert shown(checkpoints)["refusals"] == 1
    # never in a loop: the same facts are not ordered again
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": "refused", "attempt": None}]
    # a merge of an attempt the hub never ordered for the link changes nothing (the merge of an attempt it ordered is
    # always taken and audited, `test_production_defects.test_every_merge_writes_its_merged_audit_row`)
    assert decided(checkpoints, merge_item(facts(), {"id": uuid7(), "outcome": "merged", "code": None})) == [
        {"state": "waiting", "reason": "refused", "attempt": None}
    ]
    # new facts of the same head: ordered again, refused again
    second = ordered(checkpoints, OTHER_FACTS)
    found = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(second, "refused", "merge_outdated")))
    assert found == [{"state": "waiting", "reason": "refused", "attempt": None}]
    assert shown(checkpoints)["refusals"] == 2
    third = ordered(checkpoints, THIRD_FACTS)
    found = decided(checkpoints, merge_item(facts(facts_key=THIRD_FACTS), outcome(third, "refused", "upstream_error")))
    assert found == [{"state": "stopped", "reason": "stopped", "attempt": None}]
    assert shown(checkpoints) == {**shown(checkpoints), "effective": False, "state": "stopped", "reason": "stopped"}
    assert shown(checkpoints)["refusals"] == 3
    assert assignment(checkpoints) is None
    # the same head stays stopped, whatever facts come; only a new head is decided anew
    # (`test_hubdecide_again.test_a_new_head_starts_a_link_the_hub_stopped_again`)
    assert decided(checkpoints, merge_item(facts(facts_key=FACTS))) == [
        {"state": "stopped", "reason": "stopped", "attempt": None}
    ]
    assert events(checkpoints) == [
        HELD,
        ("refused", "refused", "rights_denied"),
        HELD,
        ("refused", "refused", "merge_outdated"),
        HELD,
        ("refused", "refused", "upstream_error"),
        ("stopped", "stopped", "upstream_error"),
    ]
    # a person's setting starts it afresh: no refusals, and the same facts may be ordered again
    status, body = setting(checkpoints, "on")
    assert status == 200
    assert (body["state"], body["reason"], body["refusals"], body["effective"]) == ("waiting", None, 0, True)
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 2
    fresh = ordered(checkpoints)
    # a new head resets the refusals of the old one
    assert decided(checkpoints, merge_item(facts(), outcome(fresh, "refused", "timeout")))[0]["reason"] == "refused"
    assert shown(checkpoints)["refusals"] == 1
    ordered(checkpoints, OTHER_FACTS, NEW_HEAD)
    assert shown(checkpoints)["refusals"] == 0


def test_a_person_setting_keeps_an_open_attempt_only_for_its_outcome(checkpoints: Checkpoints) -> None:
    """The answer of a person's `off` during an attempt shows the attempt `merging` until its outcome is taken; nothing
    orders it any more."""
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    status, body = setting(checkpoints, "off")
    assert (status, body["state"], body["reason"], body["effective"]) == (200, "merging", None, False)
    assert assignment(checkpoints) == pending(identity, attempt)
    assert checkpoints.outbox.desk.rows("SELECT state, restarted FROM hub.auto_merge_state") == [("merging", True)]


def test_a_refusal_stays_shown_until_new_facts_and_a_persons_setting_decides_afresh(checkpoints: Checkpoints) -> None:
    """After a refusal, a report in between that was unread or missed a condition does not leave its reason shown once
    the refused facts are reported again; a person's setting clears the refusal of the head (the hub decides afresh)."""
    desk = checkpoints.outbox.desk
    ready(checkpoints)
    first = ordered(checkpoints)
    refused = merge_item(facts(), outcome(first, "refused", "rights_denied"))
    assert decided(checkpoints, refused) == [{"state": "waiting", "reason": "refused", "attempt": None}]
    assert decided(checkpoints, merge_item(None)) == [{"state": "waiting", "reason": "not_read_yet", "attempt": None}]
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == [
        {"state": "waiting", "reason": "guard", "attempt": None}
    ]
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": "refused", "attempt": None}]
    assert (shown(checkpoints)["reason"], shown(checkpoints)["refusals"]) == ("refused", 1)
    # the same setting again: the person decided again, the refusal of the head is cleared and audited
    status, body = setting(checkpoints, "on")
    assert (status, body["state"], body["reason"], body["refusals"], body["effective"]) == (
        200,
        "waiting",
        None,
        0,
        True,
    )
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 2
    assert desk.rows("SELECT facts_key, refusals FROM hub.auto_merge_state") == [(None, 0)]
    again = ordered(checkpoints)  # the same facts are ordered again
    assert again["id"] != first["id"]
    # an outdated attempt clears the facts but keeps the refusals: a person's setting clears them too
    second = decided(checkpoints, merge_item(facts(), outcome(again, "refused", "timeout")))
    assert second == [{"state": "waiting", "reason": "refused", "attempt": None}]
    third = ordered(checkpoints, OTHER_FACTS)
    decided(checkpoints, merge_item(facts(guard="pending", facts_key=THIRD_FACTS), outcome(third, "outdated")))
    assert desk.rows("SELECT state, facts_key, refusals FROM hub.auto_merge_state") == [("waiting", None, 1)]
    assert setting(checkpoints, "on")[1]["refusals"] == 0
    # a plain waiting link: the same setting changes nothing
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 3
    assert setting(checkpoints, "on")[0] == 200
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 3


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (None, False),
        (store.State("waiting"), False),
        (store.State("waiting", "guard", HEAD), False),
        (store.State("waiting", "refused", HEAD, FACTS, refusals=1), True),
        (store.State("waiting", "unread", HEAD, FACTS, refusals=1), True),
        (store.State("waiting", "outdated", HEAD, None, refusals=2), True),
        (store.State("waiting", "refused", HEAD, FACTS, refusals=0), True),
        (store.State("merging", None, HEAD, FACTS, uuid.UUID(uuid7())), True),
        (store.State("stopped", "stopped", HEAD, FACTS, refusals=3), True),
        (store.State("merged", None, HEAD, FACTS), False),
    ],
)
def test_what_a_persons_setting_restarts(state: Any, expected: bool) -> None:
    assert store.restarts(state) is expected


def session_agent(checkpoints: Checkpoints, session: str) -> Any:
    """A client of an agent of the writer whose pairing belongs to `session` (a session, ADR-082 section 6)."""
    hub = checkpoints.outbox.hub
    agent = stored_agent(hub, uuid.UUID(checkpoints.scene.writer.id))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        checkpoints.outbox.device.id,
        secrets.token_bytes(64),
        agent.agent_id,
    )
    return agent.client(hub)


def hosted_agent(checkpoints: Checkpoints, session: str, client: Any) -> Any:
    """`client` (an agent paired to `session`, `session_agent`) made the user's hosted orchestrator: the session's task
    gets the built-in profile `orchestrator`, which the resolver marks (`agent_hub.agents.keys.resolve_agent`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET agent_profile = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        Jsonb(BUILTIN[ORCHESTRATOR].as_json()),
        session,
    )
    return client


def test_the_hosted_orchestrator_sets_a_link_for_its_user(checkpoints: Checkpoints) -> None:
    """ADR-1528: the user's hosted orchestrator sets a link's auto-merge on, with conditions, as its user does; an
    ordinary session's agent of the same user stays refused (`test_a_session_may_only_switch_a_link_off`)."""
    desk = checkpoints.outbox.desk
    _task, session, _identity = ready(checkpoints)
    agent = hosted_agent(checkpoints, session, session_agent(checkpoints, session))
    path = f"/v1/workgroups/{checkpoints.scene.wg}/pr-links/1/{TAG}/auto-merge"
    conditions = {"github_approvals": 1, "checks": ["e2e"], "quiet_minutes": 5}
    before = len(audit_rows(desk, store.AUDIT_SETTING))
    status, body = error(agent.put(path, json={"setting": "on", "conditions": conditions}))
    assert (status, body["setting"], body["conditions"]) == (200, "on", conditions)
    assert (shown(checkpoints)["setting"], shown(checkpoints)["conditions"]) == ("on", conditions)
    rows = audit_rows(desk, store.AUDIT_SETTING)
    assert (len(rows), rows[-1][3]["setting"]) == (before + 1, "on")


def test_a_session_may_only_switch_a_link_off(checkpoints: Checkpoints) -> None:
    """ADR-695 section 1: a person sets on, off or inherit with conditions; an agent of a session only `off`, without
    conditions, and it restarts nothing the hub ended."""
    desk = checkpoints.outbox.desk
    _task, session, _identity = ready(checkpoints)
    conditions = {"github_approvals": 1, "checks": ["e2e"], "quiet_minutes": 5}
    for value in ("inherit", "off", "on"):
        status, body = setting(checkpoints, value, conditions)
        assert (status, body["setting"], body["conditions"]) == (200, value, conditions)
    agent = session_agent(checkpoints, session)
    path = f"/v1/workgroups/{checkpoints.scene.wg}/pr-links/1/{TAG}/auto-merge"
    for refused in (
        {"setting": "on"},
        {"setting": "inherit"},
        {"setting": "on", "conditions": conditions},
        {"setting": "off", "conditions": {}},
        {"setting": "off", "conditions": {"quiet_minutes": 0}},
    ):
        assert error(agent.put(path, json=refused)) == (403, {"error": "mode_needs_instruction"}), refused
    assert (shown(checkpoints)["setting"], shown(checkpoints)["conditions"]) == ("on", conditions)
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 4
    # a stopped link: the session's `off` keeps the hub's record (only a person starts it afresh)
    desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at)"
        " VALUES (%s, 1, %s, 'stopped', 'stopped', 3, now())",
        checkpoints.scene.wg,
        TAG,
    )
    status, body = error(agent.put(path, json={"setting": "off"}))
    assert (status, body["setting"], body["conditions"], body["state"], body["effective"]) == (
        200,
        "off",
        conditions,
        None,
        False,
    )
    assert desk.rows("SELECT state, refusals FROM hub.auto_merge_state") == [("stopped", 3)]
    rows = audit_rows(desk, store.AUDIT_SETTING)
    assert (len(rows), rows[-1][3]["setting"]) == (5, "off")
    # off again changes nothing; a link that does not exist is not found for a session either
    assert error(agent.put(path, json={"setting": "off"}))[0] == 200
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == 5
    other = f"/v1/workgroups/{checkpoints.scene.wg}/pr-links/1/{OTHER}/auto-merge"
    assert error(agent.put(other, json={"setting": "on"})) == (404, {"error": "not_found"})
    # the person sets it again: started afresh
    status, body = setting(checkpoints, "on")
    assert (status, body["state"], body["refusals"], body["effective"]) == (200, "waiting", 0, True)


def test_a_link_nothing_wants_shows_no_old_state_and_a_merge_stays_shown(checkpoints: Checkpoints) -> None:
    _task, _session, identity = ready(checkpoints)
    first = ordered(checkpoints)
    decided(checkpoints, merge_item(facts(), outcome(first, "refused", "rights_denied")))
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", "refused")
    # a person's `off`: nothing wants it
    assert setting(checkpoints, "off")[0] == 200
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == (None, None)
    # `inherit` while the task's mode is off: wanted by default again (owner decision of 2026-12-14)
    assert setting(checkpoints, "inherit")[0] == 200
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", None)
    merged = ordered(checkpoints)
    found = decided(checkpoints, item("merged", auto_merge={"facts": None, "attempt": outcome(merged, "merged")}))
    assert found == [{"state": "merged", "reason": None, "attempt": None}]
    # merged stays shown also when nothing wants it any more
    assert setting(checkpoints, "off")[1]["state"] == "merged"
    assert shown(checkpoints)["state"] == "merged"
    # a report on a link nothing wants: no reason, the merge still shown
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merged", "reason": None, "attempt": None}]
    # also while the workgroup switch holds the link: the merge stays shown, no `workgroup_off`
    assert switch(checkpoints, enabled=False, identity=identity)[0] == 200
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("merged", None)


def test_a_closed_task_shows_no_old_state(checkpoints: Checkpoints) -> None:
    task, _session, _identity = ready(checkpoints)
    decided(checkpoints, merge_item(facts(guard="pending")))
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", "guard")
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == (None, None)


def test_a_pull_request_a_person_merged_shows_no_old_state(checkpoints: Checkpoints) -> None:
    """Still wanted, task open: a pull request merged without the hub's merge does not keep its old state."""
    ready(checkpoints)
    decided(checkpoints, merge_item(facts(checks="pending")))
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("waiting", "checks")
    assert report(checkpoints, item("merged"))[0] == 200
    found = shown(checkpoints)
    assert (found["state"], found["reason"], found["effective"], found["setting"]) == (None, None, False, "on")
    assert checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.auto_merge_state") == [("waiting", "checks")]


@pytest.mark.parametrize("ended", ["merged", "closed"])
def test_a_pull_request_with_an_outcome_shows_no_old_state(checkpoints: Checkpoints, ended: str) -> None:
    """The link's outcome (`pr_link.outcome`): a person merged or closed the pull request, the task stays open."""
    _task, _session, identity = ready(checkpoints)
    decided(checkpoints, merge_item(facts(checks="pending")))
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link SET outcome = %s, outcome_at = now(), outcome_seen_at = now()", ended)
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == (None, None)
    # also while the workgroup switch holds it: no `workgroup_off` for a pull request that ended
    assert switch(checkpoints, enabled=False, identity=identity)[0] == 200
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == (None, None)


def test_a_wait_for_the_hand_over_is_not_decided_again_on_the_same_build(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WP-29a, ADR-1191: a link that waits `executor_unavailable` is not decided anew while its state row, the build of
    its kept facts and its head stay and the hand-over stays off (`store._settled`, memory only); a new build of the
    facts, a person's conditions and new facts that break a condition are decided in full at once."""
    ready(checkpoints)
    built: list[Any] = []
    decide_facts = store._facts

    def counted(decision: Any, link: Any, found: Any, now: Any, unread: Any = None, **options: Any) -> None:
        built.append(found)
        decide_facts(decision, link, found, now, unread, **options)  # `records` since #2440

    monkeypatch.setattr(store, "_facts", counted)
    held = {"state": "waiting", "reason": "executor_unavailable", "attempt": None}
    assert decided(checkpoints, merge_item(facts())) == [held]
    assert len(built) == 1
    clock = checkpoints.outbox.hub.clock
    # the same build of the facts (the report names none of its own): the same wait, no decision of the facts
    status, body = report(checkpoints, item("clean", auto_merge={"facts": None, "attempt": None}))
    assert (status, body["items"][0]["auto_merge"]["reason"]) == (200, "executor_unavailable"), body
    assert len(built) == 1
    # a new build of the same head that breaks a condition: decided in full, the new reason shown at once
    clock.advance(1)
    assert decided(checkpoints, merge_item(facts(review2="defects"))) == [
        {"state": "waiting", "reason": "review2", "attempt": None}
    ]
    assert len(built) == 2
    # a new build that holds every condition again, then a person's conditions: each decided in full
    clock.advance(1)
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS))) == [held]
    assert setting(checkpoints, "on", {"github_approvals": 1})[0] == 200
    before = len(built)
    report(checkpoints, item("clean", auto_merge={"facts": None, "attempt": None}))
    assert len(built) == before + 1
    assert shown(checkpoints)["reason"] == "approvals"


def test_an_outdated_attempt_is_decided_again_on_the_same_report(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    first = ordered(checkpoints)
    # the head moved before the merge call: the same report decides on its new facts at once - since WP-29a with no
    # order to a device, so without the hub's executor the link waits
    [found] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(first, "outdated")))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)
    # outdated clears the ordered facts: the same facts are decided again
    again = device_attempt(checkpoints, TAG, facts_key=OTHER_FACTS)
    [same] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(again, "outdated")))
    assert (same["state"], same["reason"], same["attempt"]) == ("waiting", "executor_unavailable", None)
    # outdated on facts that no longer pass waits with the missing condition
    later = device_attempt(checkpoints, TAG, facts_key=OTHER_FACTS)
    late = decided(checkpoints, merge_item(facts(checks="pending"), outcome(later, "outdated")))
    assert late == [{"state": "waiting", "reason": "checks", "attempt": None}]
    assert [event[0] for event in events(checkpoints)] == ["waiting", "outdated"] * 3 + ["waiting"]


def test_an_outcome_is_kept_when_the_link_is_no_candidate_any_more(checkpoints: Checkpoints) -> None:
    """The workgroup switched off while an attempt was open: the device's outcome is still recorded, no new order."""
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    assert switch(checkpoints, enabled=False, identity=identity)[0] == 200
    found = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(attempt, "outdated")))
    assert found == [{"state": "waiting", "reason": "workgroup_off", "attempt": None}]
    assert [event[0] for event in events(checkpoints)] == ["waiting", "outdated"]
    assert shown(checkpoints)["reason"] == "workgroup_off"


def conflict_audits(checkpoints: Checkpoints) -> int:
    return len(audit_rows(checkpoints.outbox.desk, "pr.conflict"))


@pytest.mark.parametrize("ended", ["merged", "closed"])
def test_an_open_attempt_stays_assigned_after_the_outcome_route(checkpoints: Checkpoints, ended: str) -> None:
    """`POST /v1/device/pr-outcomes` came before the device's report of the hub's attempt: the link stays assigned -
    without the order, it is no candidate - and shows `merging` until the outcome is taken; then it leaves the
    assignment."""
    desk = checkpoints.outbox.desk
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    before = dict(metrics.COUNTS)
    desk.execute("UPDATE hub.pr_link SET outcome = %s, outcome_at = now(), outcome_seen_at = now()", ended)
    found = shown(checkpoints)
    assert (found["state"], found["reason"], found["effective"]) == ("merging", None, False)
    assert assignment(checkpoints) == pending(identity, attempt)
    # a report without the outcome changes nothing and orders nothing
    assert decided(checkpoints, merge_item(None)) == [{"state": "merging", "reason": None, "attempt": None}]
    taken = decided(checkpoints, item(ended, auto_merge={"facts": None, "attempt": outcome(attempt, "merged")}))
    assert taken == [{"state": "merged", "reason": None, "attempt": None}]
    assert events(checkpoints) == [HELD, ("merged", None, None)]
    assert metrics.COUNTS["merged"] == before.get("merged", 0) + 1
    assert shown(checkpoints)["state"] == "merged"
    assert watched(checkpoints)["items"] == []


def test_an_open_attempt_stays_assigned_after_a_merged_report(checkpoints: Checkpoints) -> None:
    """The watch reported the pull request merged before the device's outcome reached the hub."""
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    assert decided(checkpoints, item("merged", auto_merge={"facts": None, "attempt": None})) == [
        {"state": "merging", "reason": None, "attempt": None}
    ]
    assert shown(checkpoints)["state"] == "merging"
    assert assignment(checkpoints) == pending(identity, attempt)
    decided(checkpoints, item("merged", auto_merge={"facts": None, "attempt": outcome(attempt, "merged")}))
    assert [event[0] for event in events(checkpoints)] == ["waiting", "merged"]
    assert watched(checkpoints)["items"] == []


def test_an_ended_link_gets_no_new_order_after_its_attempt(checkpoints: Checkpoints) -> None:
    """An outcome refused or outdated of a link whose pull request ended: taken, nothing ordered again."""
    desk = checkpoints.outbox.desk
    ready(checkpoints)
    first = ordered(checkpoints)
    desk.execute("UPDATE hub.pr_link SET outcome = 'closed', outcome_at = now(), outcome_seen_at = now()")
    # outdated with new facts would order at once for a candidate (`test_an_outdated_attempt_...`)
    found = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(first, "outdated")))
    assert found == [{"state": "waiting", "reason": None, "attempt": None}]
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == (None, None)
    assert watched(checkpoints)["items"] == []
    # the same with a refusal, the pull request reported merged
    desk.execute("UPDATE hub.pr_link SET outcome = NULL, outcome_at = NULL, outcome_seen_at = NULL")
    second = ordered(checkpoints, THIRD_FACTS)
    assert report(checkpoints, item("merged"))[0] == 200
    found = decided(checkpoints, item("merged", auto_merge={"facts": facts(), "attempt": outcome(second, "refused")}))
    assert found == [{"state": "waiting", "reason": None, "attempt": None}]
    assert [event[0] for event in events(checkpoints)] == ["waiting", "outdated", "waiting", "refused"]
    assert watched(checkpoints)["items"] == []


def test_an_open_attempt_of_a_closed_task_is_reported_without_reopening_it(checkpoints: Checkpoints) -> None:
    """The task's completion (ADR-387) or a person closed the task before the device's report: the link stays assigned
    without the order, its report is found and its outcome taken - no merge state, no notice, no session, no
    `pr.conflict`."""
    desk = checkpoints.outbox.desk
    task, _session, identity = ready(checkpoints)
    # another link of the same task without an attempt: it leaves the assignment with the closing
    writer = checkpoints.scene.writer.id
    assert person_link(checkpoints, task, tag=OTHER, sealed=sealed(task, f"user:{writer}", tag=OTHER))[0] == 201
    attempt = ordered(checkpoints)
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    found = shown(checkpoints)
    assert (found["state"], found["reason"], found["effective"]) == ("merging", None, False)
    [entry] = watched(checkpoints)["items"]
    assert (entry["tag"], entry["auto_merge"]) == (TAG, pending(identity, attempt))
    sessions = desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task)
    conflicts = conflict_audits(checkpoints)
    watch_row = "SELECT state, conflict_key, checked_at, polled_at FROM hub.pr_link_watch WHERE tag = %s"
    kept = desk.rows(watch_row, TAG)
    refused = {"facts": reported(), "attempt": outcome(attempt, "refused", "rights_denied")}
    status, body = report(checkpoints, item(notice=NOTICE, auto_merge=refused))
    assert status == 200, body
    # a closed task is told nothing and gets no start of its checks
    closed_answer = {"state": "waiting", "reason": None, "attempt": None, "dispatch": None, "ready": None, "tell": None}
    assert body["items"] == [{**answer(), "auto_merge": closed_answer}]
    assert [event[0] for event in events(checkpoints)] == ["waiting", "refused"]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    # the conflict of the closed task's report is not stored: the merge state is the open task's last one; only the
    # assignment order (`polled_at`) moves on
    [(*stored, polled)] = desk.rows(watch_row, TAG)
    assert (stored, polled > kept[0][3]) == (list(kept[0][:3]), True)
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == sessions
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("closed",)]
    assert conflict_audits(checkpoints) == conflicts
    # taken: the link leaves the assignment, its report is no longer found and it shows no old state
    assert watched(checkpoints)["items"] == []
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer(found=False)]})
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == (None, None)


HOLDS = ("switch_off", "no_account", "enablement_removed")
"""What of the workgroup may hold a link after its attempt was ordered (`Link.blocker`)."""


def hold(checkpoints: Checkpoints, how: str, identity: str) -> None:
    desk = checkpoints.outbox.desk
    if how == "switch_off":
        assert switch(checkpoints, enabled=False, identity=identity)[0] == 200
    elif how == "no_account":
        assert switch(checkpoints, identity=None)[0] == 200
    else:  # the account lost its enablement for the workgroup (ADR-113): no valid merge account any more
        desk.execute("DELETE FROM hub.github_enablement WHERE identity_id = %s", identity)


def release(checkpoints: Checkpoints, how: str, identity: str) -> None:
    """Undo `hold`: the workgroup holds the link no more."""
    if how == "enablement_removed":
        scene_ = checkpoints.scene
        checkpoints.outbox.desk.execute(
            "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, now())",
            identity,
            scene_.wg,
            scene_.admin.id,
        )
    else:
        assert switch(checkpoints, identity=identity)[0] == 200


@pytest.mark.parametrize("how", HOLDS)
def test_a_pending_outcome_the_workgroup_holds_is_reported_but_never_ordered(
    checkpoints: Checkpoints, how: str
) -> None:
    """Switched off, without a merge account, or with an account that is no longer enabled for the workgroup: the link
    stays assigned with neither the order nor the account (nothing is read or carried out with an account that is not
    valid), shows `merging`, and the outcome the device stored is taken - `merged` audited and counted; held no more,
    the candidate gets its order back."""
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    hold(checkpoints, how, identity)
    assert assignment(checkpoints) == pending(None, attempt)
    found = shown(checkpoints)
    assert (found["state"], found["reason"], found["effective"]) == ("merging", None, False)
    # a report without the outcome changes nothing and orders nothing
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS))) == [
        {"state": "merging", "reason": None, "attempt": None}
    ]
    release(checkpoints, how, identity)
    assert assignment(checkpoints) == {**pending(identity, attempt)}
    hold(checkpoints, how, identity)
    assert assignment(checkpoints) == pending(None, attempt)
    before = dict(metrics.COUNTS)
    taken = decided(checkpoints, merge_item(None, outcome(attempt, "merged")))
    assert taken == [{"state": "merged", "reason": None, "attempt": None}]
    assert events(checkpoints) == [HELD, ("merged", None, None)]
    assert metrics.COUNTS["merged"] == before.get("merged", 0) + 1
    assert assignment(checkpoints) is None
    assert shown(checkpoints)["state"] == "merged"


@pytest.mark.parametrize("outcome_of", ["refused", "outdated"])
def test_a_pending_outcome_the_workgroup_holds_orders_nothing_new(checkpoints: Checkpoints, outcome_of: str) -> None:
    """A refusal or an outdated attempt of a held link is taken; the link waits for the workgroup, nothing is
    ordered on the same report's facts."""
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    hold(checkpoints, "enablement_removed", identity)
    taken = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(attempt, outcome_of)))
    assert taken == [{"state": "waiting", "reason": "no_merge_account", "attempt": None}]
    assert [event[0] for event in events(checkpoints)] == ["waiting", outcome_of]
    assert assignment(checkpoints) is None


WANTS_NO_MORE = ("session_off", "task_closed", "outcome_route")
"""After the order, what may leave a link whose outcome is pending no candidate (the workgroup holds nothing); the
task's mode switched off does not since the owner decision of 2026-12-14
(`test_the_mode_switched_off_keeps_the_order`)."""


def wanted_by_the_mode(checkpoints: Checkpoints) -> tuple[str, str, str]:
    """A watched link `inherit` whose task's mode is on, in a workgroup switched on with a merge account."""
    task, session = linked(checkpoints)
    identity = company(checkpoints)
    assert switch(checkpoints, identity=identity)[0] == 200
    mode(checkpoints, task)
    assert shown(checkpoints)["effective"] is True
    return task, session, identity


@pytest.mark.parametrize("how", WANTS_NO_MORE)
def test_a_pending_outcome_of_a_link_nothing_wants_is_reported_but_never_ordered(
    checkpoints: Checkpoints, how: str
) -> None:
    """Defect 1 of Review 2 on #956: after an ordered attempt, a session's `off`, the task closed or the outcome route
    (a person merged it): the link stays assigned only for the outcome - `attempt` null, so a device that has not
    begun it never merges - and the device's stored outcome is taken (`merged` audited and
    counted)."""
    desk = checkpoints.outbox.desk
    task, session, identity = wanted_by_the_mode(checkpoints)
    attempt = ordered(checkpoints)
    assert assignment(checkpoints) == {**pending(identity, attempt)}
    if how == "session_off":
        path = f"/v1/workgroups/{checkpoints.scene.wg}/pr-links/1/{TAG}/auto-merge"
        assert error(session_agent(checkpoints, session).put(path, json={"setting": "off"}))[0] == 200
    elif how == "task_closed":
        closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
        assert closed.status_code == 200, closed.text
    else:
        desk.execute("UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()")
    assert assignment(checkpoints) == pending(identity, attempt)
    found = shown(checkpoints)
    assert (found["state"], found["reason"], found["effective"]) == ("merging", None, False)
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS))) == [
        {"state": "merging", "reason": None, "attempt": None}
    ]
    before = dict(metrics.COUNTS)
    taken = decided(checkpoints, merge_item(None, outcome(attempt, "merged")))
    assert taken == [{"state": "merged", "reason": None, "attempt": None}]
    assert events(checkpoints) == [HELD, ("merged", None, None)]
    assert metrics.COUNTS["merged"] == before.get("merged", 0) + 1
    assert all("auto_merge" not in entry for entry in watched(checkpoints)["items"])


@pytest.mark.parametrize("how", ["task_closed", "enablement_removed"])
def test_a_pending_attempt_the_device_never_began_ends_outdated(checkpoints: Checkpoints, how: str) -> None:
    """The ordering answer was lost and the link stopped being a candidate: the assignment names the attempt for the
    report only (`pending_attempt`), the device that never began it reports it `outdated`, and the hub takes that - the
    link leaves `merging` and the assignment, and a candidate again gets a new attempt, never the old one."""
    desk = checkpoints.outbox.desk
    task, _session, identity = wanted_by_the_mode(checkpoints)
    attempt = ordered(checkpoints)
    if how == "task_closed":
        closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
        assert closed.status_code == 200, closed.text
    else:
        hold(checkpoints, how, identity)
    assert assignment(checkpoints)["pending_attempt"] == {"id": attempt["id"]}
    reason = "no_merge_account" if how == "enablement_removed" else None
    taken = decided(checkpoints, merge_item(None, outcome(attempt, "outdated")))
    assert taken == [{"state": "waiting", "reason": reason, "attempt": None}]
    assert [event[0] for event in events(checkpoints)] == ["waiting", "outdated"]
    assert all("auto_merge" not in entry for entry in watched(checkpoints)["items"])
    assert shown(checkpoints)["state"] == ("waiting" if reason else None)
    assert desk.rows("SELECT state, attempt FROM hub.auto_merge_state") == [("waiting", None)]
    if how == "task_closed":
        reopened = checkpoints.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
        assert reopened.status_code == 200, reopened.text
    else:
        release(checkpoints, how, identity)
    assert assignment(checkpoints) == pending(identity)  # a candidate again: no attempt until new facts
    again = ordered(checkpoints)
    assert again["id"] != attempt["id"]


def test_the_mode_switched_off_keeps_the_order(checkpoints: Checkpoints) -> None:
    """Owner decision of 2026-12-14: a link nobody set is wanted by default, so switching the task's mode off after an
    order keeps the order with the device (`attempt`, now with `by_class` for the audit) and the link shown `merging`.
    Red on the old state: the attempt was handed for the report only and never carried out."""
    task, _session, identity = wanted_by_the_mode(checkpoints)
    attempt = ordered(checkpoints)
    mode(checkpoints, task, on=False)
    assert assignment(checkpoints) == {**pending(identity, attempt), "by_class": True}
    found = shown(checkpoints)
    assert (found["state"], found["reason"], found["effective"]) == ("merging", None, True)
    taken = decided(checkpoints, merge_item(None, outcome(attempt, "merged")))
    assert taken == [{"state": "merged", "reason": None, "attempt": None}]


PERSONS_SETTINGS: dict[str, tuple[str, dict[str, Any] | None]] = {
    "off": ("off", None),
    "on_with_other_conditions": ("on", {"quiet_minutes": 1}),
}
"""A person's setting on a link whose outcome is pending (`restarts`): `off`, or `on` with other conditions (the link
stays a candidate)."""


def persons_setting(checkpoints: Checkpoints, how: str) -> None:
    value, conditions = PERSONS_SETTINGS[how]
    assert setting(checkpoints, value, conditions)[0] == 200


def setting_audits(checkpoints: Checkpoints) -> int:
    return len(audit_rows(checkpoints.outbox.desk, store.AUDIT_SETTING))


@pytest.mark.parametrize("how", list(PERSONS_SETTINGS))
def test_a_persons_setting_keeps_a_pending_attempt_for_the_report_only(checkpoints: Checkpoints, how: str) -> None:
    """Defect 1 of Review 2 on #968: a person's setting on a `merging` link keeps the attempt for the report only - it
    is never ordered again, also while the link is still a candidate - and its reported `merged` is taken with audit and
    metric (the device may have merged right after the ordering report)."""
    desk = checkpoints.outbox.desk
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    audited = setting_audits(checkpoints)
    persons_setting(checkpoints, how)
    assert setting_audits(checkpoints) == audited + 1
    assert assignment(checkpoints) == pending(identity, attempt)
    assert shown(checkpoints)["state"] == "merging"
    assert desk.rows("SELECT state, attempt, restarted FROM hub.auto_merge_state") == [
        ("merging", uuid.UUID(attempt["id"]), True)
    ]
    # the same setting again changes nothing: the attempt was restarted once
    persons_setting(checkpoints, how)
    assert setting_audits(checkpoints) == audited + 1
    # a report without the outcome changes nothing and orders nothing
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS))) == [
        {"state": "merging", "reason": None, "attempt": None}
    ]
    before = dict(metrics.COUNTS)
    taken = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(attempt, "merged")))
    assert taken == [{"state": "merged", "reason": None, "attempt": None}]
    assert events(checkpoints) == [HELD, ("merged", None, None)]
    assert metrics.COUNTS["merged"] == before.get("merged", 0) + 1
    assert assignment(checkpoints) is None
    assert shown(checkpoints)["state"] == "merged"
    assert desk.rows("SELECT state, attempt, restarted FROM hub.auto_merge_state") == [("merged", None, False)]


@pytest.mark.parametrize("result", ["refused", "outdated"])
@pytest.mark.parametrize("how", list(PERSONS_SETTINGS))
def test_after_a_persons_setting_a_refused_or_outdated_attempt_starts_the_link_afresh(
    checkpoints: Checkpoints, how: str, result: str
) -> None:
    """The restarted attempt was refused or outdated: the outcome is audited, then the person's setting applies afresh
    - no refusals, no facts of an attempt -, so a candidate is ordered a new attempt on the same report's facts (also
    the facts of the old attempt), and a link set `off` waits without a reason; nothing stops it."""
    desk = checkpoints.outbox.desk
    _task, _session, identity = ready(checkpoints)
    first = ordered(checkpoints)
    refusal = decided(checkpoints, merge_item(facts(), outcome(first, "refused", "rights_denied")))
    assert refusal == [{"state": "waiting", "reason": "refused", "attempt": None}]
    attempt = ordered(checkpoints, facts_key=OTHER_FACTS)
    assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(1,)]
    persons_setting(checkpoints, how)
    code = "rights_denied" if result == "refused" else None
    taken = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS), outcome(attempt, result, code)))
    expected = [HELD, ("refused", "refused", "rights_denied"), HELD]
    expected.append((result, result, code))
    if how == "off":
        assert taken == [{"state": "waiting", "reason": None, "attempt": None}]
        assert events(checkpoints) == expected
        assert assignment(checkpoints) is None
        assert desk.rows("SELECT state, reason, facts_key, attempt, refusals, restarted FROM hub.auto_merge_state") == [
            ("waiting", None, None, None, 0, False)
        ]
        return
    # decided afresh on the same report's facts: every condition holds, and the hub orders no device (WP-29a)
    assert taken == [{"state": "waiting", "reason": "executor_unavailable", "attempt": None}]
    assert events(checkpoints) == [*expected, HELD]
    assert assignment(checkpoints) == pending(identity)
    assert desk.rows("SELECT state, facts_key, attempt, refusals, restarted FROM hub.auto_merge_state") == [
        ("waiting", None, None, 0, False)
    ]


def test_a_restarted_attempt_takes_only_its_own_outcome(checkpoints: Checkpoints) -> None:
    """An outcome of another attempt changes nothing of a restarted one (it stays for the report)."""
    _task, _session, identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    persons_setting(checkpoints, "off")
    other = {"id": uuid7(), "outcome": "outdated", "code": None}
    assert decided(checkpoints, merge_item(None, other)) == [{"state": "merging", "reason": None, "attempt": None}]
    assert assignment(checkpoints) == pending(identity, attempt)
    assert [event[0] for event in events(checkpoints)] == ["waiting"]


def test_a_closed_tasks_report_renews_only_the_assignment_order(checkpoints: Checkpoints) -> None:
    """Defect 2 of Review 2 on #968: the report of a closed task's link whose outcome is pending - also one the device
    could not open (`checking`, no `auto_merge`) - renews `polled_at`, so the link moves to the end of the assignment
    like every reported one; its stored state, times and notice stay."""
    desk = checkpoints.outbox.desk
    task, _session, _identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    read = (
        "SELECT state, conflict_key, checked_at, conflict_since, told_key, polled_at FROM hub.pr_link_watch"
        " WHERE tag = %s"
    )
    [before] = desk.rows(read, TAG)
    status, body = report(checkpoints, item("checking"))
    assert (status, body["items"][0]["found"], "auto_merge" in body["items"][0]) == (200, True, False)
    [after] = desk.rows(read, TAG)
    assert after[:5] == before[:5]
    assert after[5] > before[5]
    status, body = report(checkpoints, item("clean"))
    assert (status, body["items"][0]["found"]) == (200, True)
    [later] = desk.rows(read, TAG)
    assert (later[:5], later[5] > after[5]) == (before[:5], True)
    assert assignment(checkpoints)["pending_attempt"] == {"id": attempt["id"]}


def test_a_closed_tasks_conflict_is_detected_once_the_task_is_reopened(checkpoints: Checkpoints) -> None:
    """Defect 3 of Review 2 on #956: a closed task's report keeps nothing of the conflict, so the reopened task's next
    report of the same conflict audits it `detected` and keeps its notice."""
    desk = checkpoints.outbox.desk
    task, _session, _identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    outdated = {"facts": None, "attempt": outcome(attempt, "outdated")}
    status, body = report(checkpoints, item(notice=NOTICE, auto_merge=outdated))
    assert (status, body["items"][0]["found"], "wake" in body["items"][0]) == (200, True, False)
    assert desk.rows("SELECT state, conflict_key FROM hub.pr_link_watch WHERE tag = %s", TAG) == [("clean", None)]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    assert conflict_audits(checkpoints) == 0
    reopened = checkpoints.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
    assert reopened.status_code == 200, reopened.text
    status, body = report(checkpoints, item(notice=NOTICE))
    assert (status, body["items"][0]["found"]) == (200, True), body
    assert desk.rows("SELECT state FROM hub.pr_link_watch WHERE tag = %s", TAG) == [("conflict",)]
    rows = audit_rows(desk, "pr.conflict")
    assert [row[3]["event"] for row in rows] == ["detected"]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(1,)]


def a_link(state: Any, **changes: Any) -> store.Link:
    """A link that is a candidate but for `changes`, with the hub's `state`."""
    fields: dict[str, Any] = {
        "wg_id": uuid.UUID(uuid7()),
        "epoch": 1,
        "tag": TAG,
        "task_id": uuid.UUID(uuid7()),
        "org_id": uuid.UUID(uuid7()),
        "task_open": True,
        "ended": False,
        "setting": store.ON,
        "conditions": store.conditions_of(None),
        "mode_on": False,
        "enabled": True,
        "identity_id": uuid.UUID(uuid7()),
        "account": True,
        "state": state,
    }
    return store.Link(**{**fields, **changes})


MERGING = store.State("merging", None, HEAD, FACTS, uuid.UUID(uuid7()))
RESTARTED = store.State("merging", None, HEAD, FACTS, MERGING.attempt, restarted=True)
CLASSED = store.State("merging", None, HEAD, FACTS, MERGING.attempt, classed=True)


@pytest.mark.parametrize(
    ("reason", "stopped", "expected"),
    [
        ("superseded", False, ("outdated", None)),  # it gave way to the merge a person asked for
        ("superseded", True, ("refused", "rights_denied")),  # a person had cancelled it before their own merge
        ("cancelled", False, ("refused", "rights_denied")),  # a person cancelled it
    ],
)
def test_only_a_request_that_gave_way_refuses_nothing(reason: str, stopped: bool, expected: tuple[Any, ...]) -> None:
    """ADR-1660 section 4: a cancelled request of the hub refuses its head only where a person cancelled that one."""
    nothing: Any = None  # no statement: the report read the request before
    known: Any = (MERGING.attempt, "cancelled", reason, stopped, False)
    found = store._executed(nothing, a_link(MERGING), MERGING, gone=False, known=known)
    assert found is not None
    assert (found.outcome, found.code) == expected


@pytest.mark.parametrize(
    ("state", "changes", "expected"),
    [
        (MERGING, {}, (True, True, True, ("merging", None))),
        (RESTARTED, {}, (True, False, True, ("merging", None))),
        (RESTARTED, {"setting": store.OFF}, (True, False, True, ("merging", None))),
        (MERGING, {"setting": store.OFF}, (True, False, True, ("merging", None))),
        # owner decision of 2026-12-14: a link nobody set carries out every attempt the hub ordered, whoever wanted it
        (MERGING, {"setting": store.INHERIT}, (True, True, True, ("merging", None))),
        (CLASSED, {"setting": store.INHERIT}, (True, True, True, ("merging", None))),
        (CLASSED, {"setting": store.INHERIT, "mode_on": True}, (True, True, True, ("merging", None))),
        (MERGING, {"task_open": False}, (True, False, True, ("merging", None))),
        (MERGING, {"ended": True}, (True, False, True, ("merging", None))),
        (MERGING, {"enabled": False}, (True, False, False, ("merging", None))),
        (MERGING, {"account": False}, (True, False, False, ("merging", None))),
        (MERGING, {"account": False, "identity_id": None}, (True, False, False, ("merging", None))),
        (store.State("waiting", "refused", HEAD, FACTS, refusals=1), {}, (False, False, True, ("waiting", "refused"))),
        (store.State("merged", None, HEAD, FACTS), {}, (False, False, None, ("merged", None))),
        (store.State("merged", None, HEAD, FACTS), {"setting": store.OFF}, (False, False, None, ("merged", None))),
        (None, {"setting": store.OFF}, (False, False, None, (None, None))),
        (None, {"account": False}, (False, False, None, ("waiting", "no_merge_account"))),
    ],
)
def test_what_a_pending_outcome_is_and_what_may_be_carried_out(
    state: Any, changes: dict[str, Any], expected: tuple[bool, bool, bool | None, Any]
) -> None:
    """`outcome_pending` keeps a link assigned whatever changed; no link gets an order to merge any more (WP-29a, RG-04:
    `attempt` is always null), a pending attempt is named by its ID only, and the merge account only while the
    workgroup holds nothing (`account` None: no assignment at all). `_order` is what a hub before WP-29a ordered."""
    pending_, _order, account, seen = expected
    link = a_link(state, **changes)
    assert link.outcome_pending is pending_
    assert not hasattr(link, "may_carry_out")
    assert (store.view(link)["state"], store.view(link)["reason"]) == seen
    found = store.assignment(link)
    if account is None:
        assert found is None
        return
    assert found is not None
    assert found["attempt"] is None
    assert found.get("pending_attempt") == ({"id": str(MERGING.attempt)} if pending_ else None)
    assert found["identity_id"] == (str(link.identity_id) if account else None)


def test_a_report_the_hub_does_not_take_carries_no_auto_merge(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    other = checkpoints.scene.other_device
    status, body = report(checkpoints, merge_item(reported()), device=other)
    assert (status, body) == (200, {"items": [answer(found=False)]})
    # the facts are checked like their contract: an unknown word or a missing fact is refused
    for wrong in (reported(guard="neutral"), {key: value for key, value in reported().items() if key != "head_at"}):
        status, _body = report(checkpoints, merge_item(wrong), extensions=NOT_CONTRACT)
        assert status == 400
    unknown = {"id": uuid7(), "outcome": "skipped", "code": None}
    assert report(checkpoints, merge_item(None, unknown), extensions=NOT_CONTRACT)[0] == 400
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.auto_merge_state") == [(0,)]


def test_a_conflict_and_auto_merge_in_one_report(checkpoints: Checkpoints) -> None:
    """The conflict watch keeps working next to auto-merge: one report audits both."""
    ready(checkpoints)
    [found] = full(checkpoints, item(auto_merge={"facts": facts(mergeable=False), "attempt": None}))
    assert plain(found) == {"state": "waiting", "reason": "not_mergeable", "attempt": None}
    assert [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, "pr.conflict")] == ["detected"]


def test_the_involvement_link_and_the_single_link_carry_auto_merge(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    expected = shown(checkpoints)
    wg = checkpoints.scene.wg
    status, body = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{wg}/pr-involvement/1/{TAG}"))
    assert (status, body["link"]["auto_merge"]) == (200, expected)
    status, body = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{wg}/pr-links/1/{TAG}"))
    assert (status, body["auto_merge"]) == (200, expected)


def test_a_closed_task_is_no_candidate(checkpoints: Checkpoints) -> None:
    task, _session, _identity = ready(checkpoints)
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    # nothing was decided before: no state, no reason, nothing assigned
    assert shown(checkpoints) == {**NO_AUTO_MERGE, "setting": "on"}
    assert watched(checkpoints)["items"] == []


def test_the_views_of_nothing(checkpoints: Checkpoints) -> None:
    """No link, no view; an empty list of links reads nothing."""
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        assert store.views(connection, checkpoints.scene.wg, []) == {}
        assert store.assignments(connection, []) == {}
    assert links(checkpoints) == []


def test_the_metric_counts_each_event() -> None:
    before = metrics.COUNTS["stopped"]
    metrics.count("stopped")
    assert metrics.COUNTS["stopped"] == before + 1
    assert set(metrics.RESULTS) == {
        "ordered",
        "merged",
        "refused",
        "outdated",
        "stopped",
        "waiting",
        "dispatched",
        "readied",
        "not_ready",  # a hub Ready that ended without the write (WP-29b)
    }


def test_a_state_row_names_its_attempt(checkpoints: Checkpoints) -> None:
    """The schema keeps the decision consistent: `merging` exactly with an attempt and its keys."""
    linked(checkpoints)
    desk = checkpoints.outbox.desk
    with pytest.raises(psycopg.errors.CheckViolation, match="auto_merge_state_attempt"):
        desk.execute(
            "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, refusals, updated_at)"
            " VALUES (%s, 1, %s, 'merging', 0, now())",
            checkpoints.scene.wg,
            TAG,
        )


@pytest.mark.parametrize("state", ["waiting", "merged", "stopped"])
def test_only_a_merging_state_row_is_restarted(checkpoints: Checkpoints, state: str) -> None:
    """Defect 2 of Review 2 on 5c16404: the CHECK `auto_merge_state_restarted` (hub migration
    `20261212055535_auto_merge_restarted`) refuses `restarted` on a row that is not `merging`; a `merging` one takes
    it."""
    linked(checkpoints)
    desk = checkpoints.outbox.desk
    insert = (
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, head_key, facts_key, attempt, refusals,"
        " updated_at, restarted) VALUES (%s, 1, %s, %s, %s, %s, %s, 0, now(), true)"
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="auto_merge_state_restarted"):
        desk.execute(insert, checkpoints.scene.wg, TAG, state, HEAD, FACTS, None)
    desk.execute(insert, checkpoints.scene.wg, TAG, "merging", HEAD, FACTS, uuid7())
    assert desk.rows("SELECT state, restarted FROM hub.auto_merge_state") == [("merging", True)]


# ---------------------------------------------------------------------------------------------- settled attempts

ATTEMPTS = "/v1/device/auto-merge-attempts"


def settled(checkpoints: Checkpoints, *ids: str, device: Any = None, **options: Any) -> Any:
    """The answer of `POST /v1/device/auto-merge-attempts` for `ids`: the attempts the hub no longer awaits."""
    status, body = error(checkpoints.client(device).post(ATTEMPTS, json={"ids": list(ids)}, **options))
    assert status == 200, body
    return body["settled"]


def test_the_hub_names_the_attempts_it_no_longer_awaits(checkpoints: Checkpoints) -> None:
    """Defect 1 of Review 2 on 5c16404: a device asks which of its unreported attempt rows the hub no longer awaits.
    An attempt a link is `merging` with - also one a person's setting restarted, or one of a closed task - is awaited
    and never named; once the hub took its outcome it is named (also when the answer of that report was lost), and so is
    an ID no link waits for. The answer is in the order asked, each ID once, and changes nothing."""
    desk = checkpoints.outbox.desk
    task, _session, _identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    unknown = uuid7()
    assert settled(checkpoints, unknown, attempt["id"], unknown) == [unknown]
    persons_setting(checkpoints, "off")
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert settled(checkpoints, attempt["id"]) == []
    kept = desk.rows("SELECT state, attempt, restarted FROM hub.auto_merge_state")
    assert kept == [("merging", uuid.UUID(attempt["id"]), True)]
    # the report that carried the outcome was taken; its answer may never have reached the device
    decided(checkpoints, item("checking", auto_merge={"facts": None, "attempt": outcome(attempt, "merged")}))
    assert settled(checkpoints, attempt["id"], unknown) == [attempt["id"], unknown]
    # a malformed question names nothing
    for wrong in ([], ["attempt"]):
        status, _body = error(checkpoints.client().post(ATTEMPTS, json={"ids": wrong}, extensions=NOT_CONTRACT))
        assert status == 400


def test_an_attempt_a_link_stopped_or_took_is_no_longer_awaited(checkpoints: Checkpoints) -> None:
    """The third refusal stops the link: its attempt is no longer awaited, nor is an `outdated` one of a link that is
    no candidate any more; the next attempt is awaited until its outcome is taken."""
    task, _session, _identity = wanted_by_the_mode(checkpoints)
    attempts = []
    for facts_key in (FACTS, OTHER_FACTS, THIRD_FACTS):
        attempt = ordered(checkpoints, facts_key)
        attempts.append(attempt["id"])
        assert settled(checkpoints, *attempts) == attempts[:-1]
        decided(checkpoints, merge_item(facts(facts_key=facts_key), outcome(attempt, "refused", "rights_denied")))
    assert shown(checkpoints)["state"] == "stopped"
    assert settled(checkpoints, *attempts) == attempts
    assert setting(checkpoints, "inherit")[0] == 200  # a person's setting starts the stopped link afresh
    attempt = ordered(checkpoints)
    mode(checkpoints, task, on=False)
    assert settled(checkpoints, attempt["id"]) == []
    decided(checkpoints, merge_item(None, outcome(attempt, "outdated")))
    assert settled(checkpoints, attempt["id"]) == [attempt["id"]]


def test_an_attempt_of_a_removed_link_is_no_longer_awaited(checkpoints: Checkpoints) -> None:
    """`pr unlink`: the link's rows go with it, so no link awaits its attempt any more."""
    scene_ = checkpoints.scene
    task, _session = checkpoints.outbox.session()
    checkpoints_wg[0] = str(checkpoints.outbox.desk.wg)
    body = {"epoch": 1, "tag": TAG, "sealed": sealed(task, f"user:{scene_.writer.id}"), "task_id": task}
    assert scene_.writer.browser.post(f"/v1/workgroups/{scene_.wg}/pr-links", json=body).status_code == 201
    identity = company(checkpoints)
    assert switch(checkpoints, identity=identity)[0] == 200
    assert setting(checkpoints)[0] == 200
    attempt = ordered(checkpoints)
    assert settled(checkpoints, attempt["id"]) == []
    removed = scene_.writer.browser.delete(f"/v1/workgroups/{scene_.wg}/pr-links/1/{TAG}")
    assert removed.status_code in (200, 204), removed.text
    assert settled(checkpoints, attempt["id"]) == [attempt["id"]]


def test_an_attempt_of_a_task_that_moved_to_another_device_is_settled_once_that_device_reported_it(
    checkpoints: Checkpoints,
) -> None:
    """The task's newest main session moved to another device while the attempt was pending: the first device's row is
    awaited until the device that watches the link now reported the attempt (`outdated`: it never began it), then it
    is no longer awaited."""
    desk, other = checkpoints.outbox.desk, checkpoints.scene.other_device
    _task, session, _identity = ready(checkpoints)
    attempt = ordered(checkpoints)
    desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", other.id, session)
    assert watched(checkpoints)["items"] == []  # no longer this device's link
    assert settled(checkpoints, attempt["id"]) == []
    status, body = report(checkpoints, merge_item(None, outcome(attempt, "outdated")), device=other)
    assert (status, body["items"][0]["found"]) == (200, True), body
    assert settled(checkpoints, attempt["id"]) == [attempt["id"]]
    assert settled(checkpoints, attempt["id"], device=other) == [attempt["id"]]


# ---------------------------------------------------------------------------------------------- merge by default
# Owner decision of 2026-12-14: the hub merges every finished pull request into develop by itself, without a setting or
# a mode (`agent_hub.automerge.store`, "Candidate", "Finished", "Told"); since ADR-1276 only a head in a class.

THIRD_HEAD = "J" * 42 + "A"


def by_default(checkpoints: Checkpoints) -> tuple[str, str, str]:
    """A watched link nobody set, its task's mode off, in a workgroup that names a merge account - nothing else."""
    task, session = linked(checkpoints)
    identity = company(checkpoints)
    assert switch(checkpoints, identity=identity)[0] == 200
    return task, session, identity


def state_rows(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return list(
        checkpoints.outbox.desk.rows("SELECT state, reason, classed, dispatched, method FROM hub.auto_merge_state")
    )


def test_a_finished_pull_request_is_merged_by_the_hub_without_any_opt_in(checkpoints: Checkpoints) -> None:
    """The case of #1181 and #1196: DFXswiss/agent - the gate's `agent/approval` absent (the hub checks both reviews
    itself), no `agent/migrations` on a head that changes no migration, a ruleset that allows only a squash. The hub
    orders a squash of exactly the reported head; the device's outcome `merged` ends it, and the task is told.
    Red on the old state: no candidate without a setting or mode, `guard` and `migrations` missing, and a merge call
    with the method `merge` that GitHub refused (405)."""
    desk = checkpoints.outbox.desk
    task, _session, identity = by_default(checkpoints)
    head = facts(
        guard="missing",
        guard_source="approval",
        migrations="missing",
        migration_files=False,
        merge_methods=["squash"],
        change_class="tests",  # ADR-1276: only a head in a class merges (tests only here)
    )
    # the same finished head in no class is not merged: it waits `not_eligible`, and a person merges it
    unclassed = {**head, "change_class": "none"}
    [held] = decided(checkpoints, merge_item(unclassed))
    assert (held["state"], held["reason"], held["attempt"]) == ("waiting", "not_eligible", None)
    assert shown(checkpoints)["class_reason"] == "no_class"
    # every condition holds: the hub orders no device (WP-29a, RG-04); without its executor here the link waits
    [answer_] = decided(checkpoints, merge_item(head))
    assert (answer_["state"], answer_["reason"], answer_["attempt"]) == ("waiting", "executor_unavailable", None)
    # the squash a hub before WP-29a ordered of exactly the reported head, which a device still holds
    attempt = device_attempt(checkpoints, TAG, facts_key=FACTS, method="squash")
    assert attempt["head_key"] == HEAD
    assert state_rows(checkpoints) == [("merging", None, True, None, "squash")]
    # the assignment names only its ID, never the order again
    assert assignment(checkpoints) == {**pending(identity, attempt), "by_class": True}
    after = {**head, "open": False, "mergeable": False}
    [merged] = full(checkpoints, item("merged", auto_merge={"facts": after, "attempt": outcome(attempt, "merged")}))
    assert merged == {
        "state": "merged",
        "reason": None,
        "attempt": None,
        "dispatch": None,
        "ready": None,
        "tell": {"event": "merged", "reason": None, "code": None, "head_key": HEAD},
    }
    assert (shown(checkpoints)["state"], shown(checkpoints)["effective"]) == ("merged", False)
    assert state_rows(checkpoints) == [("merged", None, True, None, None)]
    assert watched(checkpoints)["items"] == []
    rows = audit_rows(desk, store.AUDIT)
    # the order carries the facts it was decided on; the merge is an outcome, decided on no facts (ADR-1316 P5: the
    # device reports none, and the hub decides nothing new on a link its merge ended)
    assert [(row[3]["event"], row[3].get("merge_method"), row[3].get("review1")) for row in rows] == [
        ("waiting", "squash", "clean"),
        ("waiting", "squash", "clean"),
        ("merged", None, None),
    ]
    assert (rows[0][3]["reason"], rows[0][3]["class_reason"], "change_class" in rows[0][3]) == (
        "not_eligible",
        "no_class",
        False,
    )
    assert (rows[1][3]["reason"], rows[1][3]["change_class"]) == ("executor_unavailable", "tests")
    assert {row[0] for row in desk.rows("SELECT task_id::text FROM hub.audit WHERE action = %s", store.AUDIT)} == {task}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        # Review 2 of an older head is no Review 2 of this one: the device reports `missing`
        ({"review2": "missing"}, "review2"),
        ({"review2": "defects"}, "review2"),
        ({"review1": "defects"}, "review1"),
        ({"review1": "missing", "guard": "missing", "guard_source": "approval"}, "review1"),
        # a present verdict of the gate that is not green holds the merge
        ({"guard": "failure", "guard_source": "approval"}, "guard"),
        ({"checks": "failure"}, "checks"),
        ({"mergeable": False}, "not_mergeable"),
        ({"base_release": True, "base_listed": False}, "release_base"),
        ({"base_release_rule": True}, "release_base"),
        ({"head_release": True, "release_automation": True}, "release_base"),
        ({"head_release": True, "release_automation": False}, "release_base"),
        ({"fork": True}, "fork"),
        ({"protected": True}, "protected_path"),
        ({"migrations": "missing", "migration_files": True}, "migrations"),
        ({"wording": False, "criteria": False}, "pr_text"),
        ({"merge_methods": ["rebase"]}, "merge_method"),
        ({"merge_methods": []}, "merge_method"),
    ],
)
def test_a_pull_request_that_is_not_finished_is_not_merged(
    checkpoints: Checkpoints, changes: dict[str, Any], reason: str
) -> None:
    by_default(checkpoints)
    [found] = full(checkpoints, merge_item(facts(**changes)))
    assert (found["state"], found["reason"], found["attempt"], found["dispatch"]) == ("waiting", reason, None, None)
    assert shown(checkpoints)["reason"] == reason
    assert events(checkpoints) == [("waiting", reason, None)]
    assert assignment(checkpoints)["attempt"] is None


OLDER_DEVICE = Path(__file__).resolve().parents[4] / (
    "contracts/fixtures/api/device-pr-watch-post.request/valid/auto-merge-older-device.json"
)
"""The report of a device older than the owner's rule of 2026-12-14: none of its facts (`head_release`, `review1`)."""


def test_the_report_of_an_older_device_is_taken_and_held(checkpoints: Checkpoints) -> None:
    """Rollout: a device that does not know `finished` reports none of its facts, `head_release` among them. Its
    report is taken - a refusal of the whole report would end its whole pull-request watch - and the head is held
    (fail closed) until the device is updated: it reports no class either, so it waits `not_eligible` (ADR-1276), and
    with a class it would still be held as a release."""
    by_default(checkpoints)
    older = json.loads(OLDER_DEVICE.read_text(encoding="utf-8"))["items"][0]["auto_merge"]["facts"]
    assert "head_release" not in older
    assert "review1" not in older
    [found] = full(checkpoints, merge_item(older))
    assert (found["state"], found["reason"], found["attempt"], found["dispatch"]) == (
        "waiting",
        "not_eligible",
        None,
        None,
    )
    assert shown(checkpoints)["class_reason"] == "unread"
    [found] = full(checkpoints, merge_item({**older, "change_class": "tests", "head_key": NEW_HEAD}))
    assert (found["state"], found["reason"]) == ("waiting", "release_base")
    assert assignment(checkpoints)["attempt"] is None


RUNS = {"checks_running": True, "workflow_red": False}
"""A check of the head still runs, and no required workflow ended red."""


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"checks": "failure"}, "checks"),
        ({"guard": "failure", "guard_source": "approval"}, "guard"),
        ({"mergeable": False}, "not_mergeable"),
        ({"migrations": "failure"}, "migrations"),
        ({"changes_requested": True}, "changes_requested"),
        ({"wording": False, "criteria": False}, "pr_text"),
        ({"criteria": False}, "merge_criteria"),
        ({"protected": True}, "protected_path"),
        ({"merge_methods": ["rebase"]}, "merge_method"),
        # a check still runs, but what holds the head is no wait for it: one failed, nobody knows whether one did
        # (an older build), or the reason is not the gate's
        ({"checks": "failure", "red_checks": True, **RUNS}, "checks"),
        ({"checks": "failure", "red_checks": None, **RUNS}, "checks"),
        ({"guard": "failure", "guard_source": "approval", "red_checks": True, **RUNS}, "guard"),
        ({"guard": "failure", "guard_source": "status", **RUNS}, "guard"),
        ({"migrations": "failure", **RUNS}, "migrations"),
        ({"mergeable": False, **RUNS}, "not_mergeable"),
        # a required workflow ended red without a red check of its own, or an older build does not say
        ({"checks": "failure", **RUNS, "workflow_red": True}, "checks"),
        ({"checks": "failure", "checks_running": True}, "checks"),
        ({"guard": "failure", "guard_source": "approval", **RUNS, "workflow_red": True}, "guard"),
    ],
)
def test_a_finished_head_that_cannot_be_merged_is_told_once(
    checkpoints: Checkpoints, changes: dict[str, Any], reason: str
) -> None:
    """Both reviews clean, and a reason a person or the session must act on: the answer tells the task (once per head
    and reason, as the audit event), and the link shows the reason."""
    by_default(checkpoints)
    [first] = full(checkpoints, merge_item(facts(**changes)))
    # a red guard names its source from the hub's own facts, which the device words (ADR-1316 P5)
    source = {"guard_source": changes["guard_source"]} if reason == "guard" else {}
    assert first["tell"] == {"event": "waiting", "reason": reason, "code": None, "head_key": HEAD, **source}
    assert first["dispatch"] is None
    [again] = full(checkpoints, merge_item(facts(**changes)))
    assert again["tell"] is None
    assert shown(checkpoints)["reason"] == reason


@pytest.mark.parametrize(
    "changes",
    [
        {"checks": "pending"},  # a check still runs: waited for, not told
        {"guard": "pending", "guard_source": "approval"},
        {"migrations": "pending"},  # the migration check still runs: waited for
        {"migrations": "missing", "migration_files": True},
        {"review2": "missing", "checks": "failure"},  # not finished: the reviews are not clean
        {"review1": "missing", "mergeable": False},
        {"draft": True, "draft_hold": "held"},  # a person holds the draft: nothing is ordered or told
    ],
)
def test_what_is_not_told(checkpoints: Checkpoints, changes: dict[str, Any]) -> None:
    by_default(checkpoints)
    [found] = full(checkpoints, merge_item(facts(**changes)))
    assert found["tell"] is None


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        # (a) a pending check fails on the same head: the reason `checks` stays
        ({"checks": "pending"}, {"checks": "failure"}, "checks"),
        # (b) the gate red only for the missing light checks (not told), then a light check really fails
        (
            {"guard": "failure", "guard_source": "approval", "light_missing": True, "red_checks": False},
            {"guard": "failure", "guard_source": "approval", "light_missing": True, "red_checks": True},
            "guard",
        ),
        # (c) the gate red before both reviews were clean, then the reviews become clean
        (
            {"guard": "failure", "guard_source": "approval", "review2": "missing"},
            {"guard": "failure", "guard_source": "approval"},
            "guard",
        ),
    ],
)
def test_a_reason_that_becomes_one_to_tell_while_it_stays_is_told_once(
    checkpoints: Checkpoints, before: dict[str, Any], after: dict[str, Any], reason: str
) -> None:
    """Review 1 finding on 6148ec1: the tell came only with a new head or reason, so a reason that stayed while the
    facts made it one to tell was never told. What the task was told is kept apart (`told_key`): told once, then never
    again for the same head and reason."""
    desk = checkpoints.outbox.desk
    by_default(checkpoints)
    [first] = full(checkpoints, merge_item(facts(**before)))
    assert (first["reason"], first["tell"]) == (reason, None)
    assert desk.rows("SELECT told_key FROM hub.auto_merge_state") == [(None,)]
    [told] = full(checkpoints, merge_item(facts(**after, facts_key=OTHER_FACTS)))
    source = {"guard_source": after["guard_source"]} if reason == "guard" else {}  # the hub's facts name the source
    assert told["tell"] == {"event": "waiting", "reason": reason, "code": None, "head_key": HEAD, **source}
    assert desk.rows("SELECT told_key FROM hub.auto_merge_state") == [(f"{hub_key(HEAD)} {reason}",)]
    [again] = full(checkpoints, merge_item(facts(**after, facts_key=THIRD_FACTS)))
    assert again["tell"] is None
    # audited once per head and reason, as before: the tell does not add a second waiting event
    assert [event for event in events(checkpoints) if event[0] == "waiting"] == [("waiting", reason, None)]


@pytest.mark.parametrize(
    ("rules_files", "reason"), [(None, "files_unread"), ("mixed", "rules_mixed"), ("only", "rules_release")]
)
def test_a_reason_an_older_runner_has_no_text_for_is_told_once_its_runner_is_updated(
    checkpoints: Checkpoints, rules_files: str | None, reason: str
) -> None:
    """Review 1 of #4973: a runner before `hold.files` drops a waiting reason it has no text for, and the hub marked it
    told, so the task never learned why its pull request waits. Such a runner gets no notice of it and nothing is marked
    told; the updated runner's next report hands it over, once."""
    desk = checkpoints.outbox.desk
    by_default(checkpoints)
    held = merge_item(facts(rules_files=rules_files))
    desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    for _report in range(2):
        [older] = full(checkpoints, held)
        assert (older["reason"], older["tell"]) == (reason, None)
        assert desk.rows("SELECT told_key FROM hub.auto_merge_state") == [(None,)]
    desk.execute("UPDATE hub.device SET features = %s", ["hold.files", "ready.hub"])
    [updated] = full(checkpoints, held)
    assert updated["tell"] == {"event": "waiting", "reason": reason, "code": None, "head_key": HEAD}
    assert desk.rows("SELECT told_key FROM hub.auto_merge_state") == [(store.told_key_of(hub_key(HEAD), reason),)]
    assert full(checkpoints, held)[0]["tell"] is None
    assert [event for event in events(checkpoints) if event[0] == "waiting"] == [("waiting", reason, None)]


@pytest.mark.parametrize(("rules_files", "reason"), [("mixed", "rules_mixed"), ("only", "rules_release")])
def test_a_mark_an_earlier_hub_left_without_telling_is_recovered_once(
    checkpoints: Checkpoints, rules_files: str, reason: str
) -> None:
    """Red on the old state: a hub before `hold.files` marked the reason told although the runner dropped the notice,
    and that mark kept the updated runner's task from ever learning why its pull request waits."""
    desk = checkpoints.outbox.desk
    by_default(checkpoints)
    held = merge_item(facts(rules_files=rules_files))
    desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    full(checkpoints, held)
    desk.execute("UPDATE hub.auto_merge_state SET told_key = %s", f"{hub_key(HEAD)} {reason}")
    assert full(checkpoints, held)[0]["tell"] is None  # the older runner still has no text
    desk.execute("UPDATE hub.device SET features = %s", ["hold.files", "ready.hub"])
    assert full(checkpoints, held)[0]["tell"] == {
        "event": "waiting",
        "reason": reason,
        "code": None,
        "head_key": HEAD,
    }
    assert full(checkpoints, held)[0]["tell"] is None


def test_the_same_reason_is_told_again_only_for_a_new_head(checkpoints: Checkpoints) -> None:
    by_default(checkpoints)
    red = facts(checks="failure")
    assert full(checkpoints, merge_item(red))[0]["tell"]["head_key"] == HEAD
    assert full(checkpoints, merge_item({**red, "facts_key": OTHER_FACTS}))[0]["tell"] is None
    [newer] = full(checkpoints, merge_item({**red, "head_key": NEW_HEAD}))
    assert newer["tell"] == {"event": "waiting", "reason": "checks", "code": None, "head_key": NEW_HEAD}
    assert checkpoints.outbox.desk.rows("SELECT told_key FROM hub.auto_merge_state") == [
        (f"{hub_key(NEW_HEAD)} checks",)
    ]


def test_missing_light_checks_are_started_once_per_head_and_the_head_merges_once_green(
    checkpoints: Checkpoints,
) -> None:
    """A head with a clean Review 1 and no run of a required light workflow: the hub orders the device to start the CI
    gate of ADR-902 (`ci-after-review-1.yml`) once per head - also when the gate's verdict is red only for the missing
    checks -, never for a red check, and merges once they are green. A new head is started anew."""
    desk = checkpoints.outbox.desk
    by_default(checkpoints)
    waiting = facts(checks="pending", light_missing=True)
    [first] = full(checkpoints, merge_item(waiting))
    assert (first["state"], first["reason"]) == ("waiting", "checks")
    assert first["dispatch"] == {"head_key": HEAD, "workflow": "ci-after-review-1.yml"}
    assert state_rows(checkpoints) == [("waiting", "checks", True, hub_key(HEAD), None)]
    # the same head again: never a second order
    [again] = full(checkpoints, merge_item(waiting))
    assert again["dispatch"] is None
    # the light checks run, then pass: the merge is ordered
    assert decided(checkpoints, merge_item(facts(checks="pending", facts_key=OTHER_FACTS))) == [
        {"state": "waiting", "reason": "checks", "attempt": None}
    ]
    # every condition holds: handed to the hub's executor only (WP-29a), which these tests do not run
    [ordered_] = decided(checkpoints, merge_item(facts(facts_key=THIRD_FACTS)))
    assert (ordered_["state"], ordered_["reason"], ordered_["attempt"]) == ("waiting", "executor_unavailable", None)
    assert state_rows(checkpoints) == [("waiting", "executor_unavailable", True, hub_key(HEAD), None)]
    rows = audit_rows(desk, store.AUDIT)
    assert [(row[3]["event"], row[3]["reason"]) for row in rows] == [
        ("dispatched", "checks"),
        ("waiting", "checks"),
        ("waiting", "executor_unavailable"),
    ]


def test_a_finished_draft_is_marked_ready_once_then_its_checks_start_and_it_merges(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision of 2026-12-14 ("Ready", #1195): a draft whose only missing condition is that it is a draft - no
    person's hold, both reviews clean, no red check, its light checks not run and GitHub not reporting a draft mergeable
    - is marked ready once per head, and the task is told; the pull request no longer a draft gets its light checks
    started, and is merged once they pass. Since WP-29b of ADR-1932 the hub writes the Ready itself (its `ready` intent,
    `readying.ordered`, the writer's own tests) and orders no device: the answer's `ready` stays null."""
    desk = checkpoints.outbox.desk
    by_default(checkpoints)
    recorded: list[tuple[Any, ...]] = []

    def ordered(connection: Any, repo_id: Any, number: int, head_sha: str, *, head_key: str, now: Any) -> str:
        recorded.append((number, head_key))
        return readying.RECORDED

    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    monkeypatch.setattr(readying, "ordered", ordered)
    unchecked = {"checks": "none", "light_missing": True, "guard": "missing", "guard_source": "approval"}
    draft = facts(draft=True, mergeable=False, **unchecked, **READ)
    [first] = full(checkpoints, merge_item(draft))
    assert (first["state"], first["reason"], first["attempt"], first["dispatch"]) == ("waiting", "draft", None, None)
    assert first["ready"] is None
    assert len(recorded) == 1  # the hub's own intent of exactly the head, once
    assert first["tell"] == {"event": "readied", "reason": "draft", "code": None, "head_key": HEAD}
    # the same head again, still a draft (a lost answer): never a second order
    [again] = full(checkpoints, merge_item(draft))
    assert (again["ready"], again["tell"]) == (None, None)
    assert len(recorded) == 1
    # marked ready: the light checks of the head are started next, then it merges once they pass
    ready = {**draft, "draft": False, "facts_key": OTHER_FACTS}
    [started] = full(checkpoints, merge_item(ready))
    assert (started["ready"], started["dispatch"]) == (None, {"head_key": HEAD, "workflow": "ci-after-review-1.yml"})
    [ordered_] = decided(checkpoints, merge_item(facts(facts_key=THIRD_FACTS)))
    assert (ordered_["state"], ordered_["reason"]) == ("waiting", "executor_unavailable")  # no device order (WP-29a)
    rows = audit_rows(desk, store.AUDIT)
    assert [(row[3]["event"], row[3]["reason"]) for row in rows] == [
        ("readied", "draft"),
        ("waiting", "draft"),
        ("dispatched", "checks"),
        ("waiting", "checks"),
        ("waiting", "executor_unavailable"),
    ]
    assert desk.rows("SELECT readied FROM hub.auto_merge_state") == [(hub_key(HEAD),)]


@pytest.mark.parametrize(
    ("outcome", "features"),
    [
        ("not_now", []),  # no open draft at the head, or the hub's Ready rule refuses it (the guard, a hold)
        ("not_now", ["ready.hub"]),
        ("exhausted", []),  # the bound of hub Ready intents of the head is reached (`readying.MAX_ATTEMPTS`)
    ],
)
def test_a_ready_the_hub_cannot_record_is_forgotten_and_wanted_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, outcome: str, features: list[str]
) -> None:
    """WP-29b of ADR-1932: when the hub does not record its own Ready, no device of WP-29b is ordered, nothing is
    audited or told as `readied`, and the next report wants it again."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", features)
    asked: list[int] = []

    def ordered(connection: Any, repo_id: Any, number: int, head_sha: str, *, head_key: str, now: Any) -> str:
        asked.append(number)
        return outcome

    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    monkeypatch.setattr(readying, "ordered", ordered)
    unchecked = {"checks": "none", "light_missing": True, "guard": "missing", "guard_source": "approval"}
    draft = facts(draft=True, mergeable=False, **unchecked, **READ)
    [first] = full(checkpoints, merge_item(draft))
    assert (first["reason"], first["ready"]) == ("draft", None)
    assert first["tell"] is None or first["tell"]["event"] != "readied"
    assert ("readied", "draft", None) not in events(checkpoints)
    [again] = full(checkpoints, merge_item(draft))
    assert again["ready"] is None
    assert len(asked) == 2


def test_an_older_runner_keeps_its_ready_order_where_the_hub_cannot_write(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1939: where the hub cannot write for the organization, a runner that did not announce `ready.hub`
    (every release without the raise file `ADR-1939.json` of this change - it judges Ready with its own rule) gets the
    `ready` order it got before WP-29b, once per head, and the task is told `readied` as before."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", [])
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: readying.NO_WRITER)
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert first["ready"] == {"head_key": HEAD}
    assert first["tell"] == {"event": "readied", "reason": "draft", "code": None, "head_key": HEAD}
    [again] = full(checkpoints, merge_item(draft))
    assert (again["ready"], again["tell"]) == (None, None)  # once per head, as before


@pytest.mark.parametrize("version", [GATE_WORK_MINIMUM - 1, None])
def test_a_runner_below_gate_work_gets_no_ready_order(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, version: int | None
) -> None:
    """ADR-1932, amendment of 2026-12-22 point 3: where the hub cannot write for the organization, a watching runner
    below `policy.GATE_WORK_MINIMUM` (version 6, whose own Ready rule takes the base's `review2_model`) or of an unknown
    version gets no `ready` order (`automerge.store.orders_ready`). The head stays marked and `not_ready` with
    `ready_writer_unavailable` is audited once per head - a person marks it ready; the runner, which would word that
    tell as its own failed call, is told nothing -, and once the hub can write, the head without a hub Ready is wanted
    again (`readying.ORPHANED`) and the hub writes it itself."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s, runner_version = %s", [], version)
    outcome = [readying.NO_WRITER]
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: outcome[0])
    found: list[str | None] = [None]
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: found[0])
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert (first["ready"], first["tell"]) == (None, None)
    [again] = full(checkpoints, merge_item(draft))
    assert (again["ready"], again["tell"]) == (None, None)
    audited = [row for row in events_with_codes(checkpoints) if row[0] in ("readied", "not_ready")]
    assert audited == [("not_ready", "ready_writer_unavailable", None)]  # once per head, no `readied`
    outcome[0], found[0] = readying.RECORDED, readying.ORPHANED
    [written] = full(checkpoints, merge_item(draft))
    assert written["ready"] is None  # the hub's own Ready, never the device's
    assert ("readied", "draft", None) in events_with_codes(checkpoints)


@pytest.mark.parametrize("version", [GATE_WORK_MINIMUM, 11])
def test_a_runner_from_gate_work_keeps_its_ready_order(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    """A runner of version 7 to 16 without `ready.hub` takes the hub's Review 2 model in its own Ready rule, so where
    the hub cannot write it keeps the order it got before WP-29b (`orders_ready`)."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s, runner_version = %s", [], version)
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: readying.NO_WRITER)
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert first["ready"] == {"head_key": HEAD}


@pytest.mark.parametrize(
    ("changes", "holds"),
    [
        ({"review1": "defects"}, "review1"),  # Review 1 found defects
        ({"review2": "defects"}, "review2"),  # Review 2 found defects
        ({"review2": "missing"}, "review2"),
        ({"draft_hold": "held"}, "draft_hold"),  # a person holds the draft
        ({"draft_hold": "pending"}, "draft_hold"),
        ({"draft_hold": "unavailable"}, "ready_unread"),  # nobody knows whether a person holds it
        ({"checks": "failure", "red_checks": True}, "checks"),  # a red check
        ({"red_checks": ...}, "checks"),  # absent: a device that does not tell red checks from the verdicts on A38
        ({"protected": True}, "protected_path"),  # a protected path stays with a person
        ({"head_release": True, "release_automation": True}, "release_base"),  # a release
        ({"fork": True}, "fork"),
        ({"changes_requested": True}, "changes_requested"),
        ({"wording": False}, "pr_text"),
    ],
)
def test_a_draft_that_is_not_finished_is_never_marked_ready_and_names_what_holds_it(
    checkpoints: Checkpoints, changes: dict[str, Any], holds: str
) -> None:
    """Red before 2026-12-31 for the reason alone: every one of them showed `draft`."""
    by_default(checkpoints)
    draft = {key: value for key, value in facts(draft=True, **changes).items() if value is not ...}
    [found] = full(checkpoints, merge_item(draft))
    assert (found["reason"], found["ready"]) == (holds, None)
    assert shown(checkpoints)["reason"] == holds
    assert events(checkpoints) == [("waiting", holds, None)]


def test_the_light_checks_are_started_for_a_new_head_and_never_for_a_red_one(checkpoints: Checkpoints) -> None:
    by_default(checkpoints)
    red = facts(checks="failure", light_missing=True, red_checks=True)
    [found] = full(checkpoints, merge_item(red))
    assert found["dispatch"] is None
    # a red check is told although a light workflow has no run: the session has to act on it
    assert found["tell"] == {"event": "waiting", "reason": "checks", "code": None, "head_key": HEAD}
    # the gate's verdict red because a required check is missing, as the device reports it: the check run
    # `agent/approval` is among the head's checks, so `checks` is `failure` too, but no other check is red
    # (`red_checks` false); started all the same, and nobody is told that the head cannot be merged - the hub has the
    # light checks started (Review 1 finding 5 at b3b8a13: `checks` `failure` held the start)
    gated = facts(
        head_key=NEW_HEAD,
        guard="failure",
        guard_source="approval",
        checks="failure",
        light_missing=True,
        red_checks=False,
    )
    [found] = full(checkpoints, merge_item(gated))
    assert (found["reason"], found["dispatch"], found["tell"]) == (
        "guard",
        {"head_key": NEW_HEAD, "workflow": "ci-after-review-1.yml"},
        None,
    )
    # the same head while its light checks are still missing: no second start, and still no notice
    [found] = full(checkpoints, merge_item(gated))
    assert (found["dispatch"], found["tell"]) == (None, None)
    # before Review 1 of the head: nothing starts (ADR-902)
    early = facts(head_key=THIRD_HEAD, review1="missing", checks="none", light_missing=True)
    [found] = full(checkpoints, merge_item(early))
    assert found["dispatch"] is None


def test_refusals_are_told_and_a_stop_is_told(checkpoints: Checkpoints) -> None:
    """GitHub refuses the merge (a ruleset's 405, a conflict's 409): each refusal is told, the third one stops."""
    by_default(checkpoints)
    tells = []
    for facts_key in (FACTS, OTHER_FACTS, THIRD_FACTS):
        attempt = ordered(checkpoints, facts_key)
        [found] = full(
            checkpoints, merge_item(facts(facts_key=facts_key), outcome(attempt, "refused", "rights_denied"))
        )
        tells.append(found["tell"])
    assert tells[:2] == [{"event": "refused", "reason": "refused", "code": "rights_denied", "head_key": HEAD}] * 2
    assert tells[2] == {"event": "stopped", "reason": "stopped", "code": "rights_denied", "head_key": HEAD}
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("stopped", "stopped")


@pytest.mark.parametrize("reason", ["review1", "review2", "checks"])
def test_a_told_reason_with_a_digit_is_stored(checkpoints: Checkpoints, reason: str) -> None:
    """Review 2 of #1228 at 92738b7: `told_key` is the head key, a space and the reason told; the reasons `review1` and
    `review2` carry a digit, which the column's check takes (migration `20261214182732_auto_merge_finished`)."""
    ready(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at, told_key)"
        " VALUES (%s, 1, %s, 'waiting', %s, 0, now(), %s)",
        checkpoints.scene.wg,
        TAG,
        reason,
        f"{HEAD} {reason}",
    )
    assert desk.rows("SELECT told_key FROM hub.auto_merge_state") == [(f"{HEAD} {reason}",)]


def test_merge_calls_without_a_clear_answer_stop_after_three(checkpoints: Checkpoints) -> None:
    """Review 1 of #1228 at 4c26d80: GitHub keeps answering the merge call with 5xx and then reports no merge, so the
    device settles each attempt `outdated` with `upstream_error`. The hub orders the same facts again (nothing was
    refused), but counts each against the head like a refusal: the third stops the link and the task is told, instead
    of an order every round without end. A plain `outdated` counts nothing."""
    by_default(checkpoints)
    attempt = ordered(checkpoints)
    # a plain `outdated`: the same report's facts are decided again at once (since WP-29a for the hub's executor only,
    # which these tests do not run), and nothing counts against the head
    [found] = full(checkpoints, merge_item(facts(), outcome(attempt, "outdated", None)))
    assert (found["state"], found["reason"], shown(checkpoints)["refusals"]) == ("waiting", "executor_unavailable", 0)
    attempt = device_attempt(checkpoints, TAG, facts_key=FACTS)
    for count in (1, 2):
        [found] = full(checkpoints, merge_item(facts(), outcome(attempt, "outdated", "upstream_error")))
        # the same facts are decided again (GitHub refused nothing), but the attempt counts against the head
        assert (found["state"], shown(checkpoints)["refusals"]) == ("waiting", count)
        attempt = device_attempt(checkpoints, TAG, facts_key=FACTS)
    [found] = full(checkpoints, merge_item(facts(), outcome(attempt, "outdated", "upstream_error")))
    assert found["tell"] == {"event": "stopped", "reason": "stopped", "code": "upstream_error", "head_key": HEAD}
    assert (shown(checkpoints)["state"], shown(checkpoints)["reason"]) == ("stopped", "stopped")
    assert shown(checkpoints)["refusals"] == 3
    assert assignment(checkpoints) is None  # nothing is ordered any more
    assert events(checkpoints)[-2:] == [
        ("outdated", "outdated", "upstream_error"),
        ("stopped", "stopped", "upstream_error"),
    ]


def test_a_refusal_names_the_refused_head_when_the_report_reads_a_newer_one(checkpoints: Checkpoints) -> None:
    """The report that carries the refusal of an attempt may already read a newer head: the notice names the head of
    the refused attempt, never the newer one (which the hub decides on afresh)."""
    by_default(checkpoints)
    attempt = ordered(checkpoints, FACTS)
    newer = facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS)
    [found] = full(checkpoints, merge_item(newer, outcome(attempt, "refused", "merge_outdated")))
    assert found["tell"] == {"event": "refused", "reason": "refused", "code": "merge_outdated", "head_key": HEAD}
    # the newer head is decided on its own facts, for the hub's executor only (WP-29a)
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)


def test_an_attempt_ordered_by_an_older_hub_is_named_by_its_id_only(checkpoints: Checkpoints) -> None:
    """A `merging` row without a method (ordered before the owner decision of 2026-12-14): since WP-29a (RG-04) its
    assignment never orders it again; it names the attempt's ID for its outcome only."""
    _task, _session, identity = by_default(checkpoints)
    attempt = uuid7()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, head_key, facts_key, attempt, refusals,"
        " updated_at) VALUES (%s, 1, %s, 'merging', %s, %s, %s, 0, now())",
        checkpoints.scene.wg,
        TAG,
        HEAD,
        FACTS,
        attempt,
    )
    assert assignment(checkpoints) == {**pending(identity, {"id": str(attempt)}), "by_class": True}


def test_the_schema_keeps_only_a_known_method(checkpoints: Checkpoints) -> None:
    """The check names the methods only: the previous hub code moves a row out of `merging` without clearing `method`,
    which it does not know, so after a rollback a `waiting` row with a method must still be written."""
    linked(checkpoints)
    desk = checkpoints.outbox.desk
    insert = (
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, head_key, facts_key, attempt, refusals,"
        " updated_at, method, reason) VALUES (%s, 1, %s, %s, %s, %s, %s, 0, now(), %s, %s)"
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="auto_merge_state_method"):
        desk.execute(insert, checkpoints.scene.wg, TAG, "merging", HEAD, FACTS, uuid7(), "rebase", None)
    with pytest.raises(psycopg.errors.CheckViolation, match="auto_merge_state_reason_check"):
        desk.execute(insert, checkpoints.scene.wg, TAG, "waiting", HEAD, FACTS, None, None, "unknown")
    # a `waiting` row that kept the method of its attempt, as the previous hub code writes it after a rollback
    desk.execute(insert, checkpoints.scene.wg, TAG, "waiting", HEAD, FACTS, None, "squash", "merge_method")


def test_a_link_set_off_is_never_merged(checkpoints: Checkpoints) -> None:
    by_default(checkpoints)
    assert setting(checkpoints, "off")[0] == 200
    assert "auto_merge" not in watched(checkpoints)["items"][0]
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": None, "attempt": None}]
    assert events(checkpoints) == []
    assert shown(checkpoints) == {**NO_AUTO_MERGE, "setting": "off"}


def test_unread_facts_of_a_link_nobody_set_are_told_once(checkpoints: Checkpoints) -> None:
    by_default(checkpoints)
    for _round in range(2):
        assert decided(checkpoints, merge_item(None)) == [
            {"state": "waiting", "reason": "not_read_yet", "attempt": None}
        ]
    assert events(checkpoints) == [("waiting", "not_read_yet", None)]
    assert state_rows(checkpoints) == [("waiting", "not_read_yet", True, None, None)]


def test_a_class_decides_and_the_audit_names_it(checkpoints: Checkpoints) -> None:
    """ADR-1276 (it replaces "a class is only audited" of the decision of 2026-12-14): a head in no class waits
    `not_eligible` before every other condition, a head in a class is decided on the conditions; the audit names the
    class, or why the head is in none. The class is the one of the hub's own facts (ADR-1316 P5)."""
    by_default(checkpoints)
    for found, reason in (
        (facts(change_class="none", guard="pending"), "not_eligible"),
        (facts(change_class="markdown", head_key=NEW_HEAD, protected=True), "protected_path"),
    ):
        assert decided(checkpoints, merge_item(found)) == [{"state": "waiting", "reason": reason, "attempt": None}]
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    assert [(row[3]["reason"], row[3].get("change_class"), row[3].get("class_reason")) for row in rows] == [
        ("not_eligible", None, "no_class"),
        ("protected_path", "markdown", None),
    ]


@pytest.mark.parametrize("change", ["bugfix", "feature_off"])
def test_a_declared_bug_fix_and_a_switched_feature_are_merged(checkpoints: Checkpoints, change: str) -> None:
    """The owner's correction of 2026-12-16 (ADR-1276): "bug fixes und features hinter einem feature schalter soll er
    auch direkt mergen". A finished head the hub's facts put in `bugfix` or `feature_off` is decided like `tests`: every
    condition holds, so it goes to the hub's executor only (WP-29a; without it here, `executor_unavailable`), and the
    audit names its class. Red before: `not_eligible`."""
    by_default(checkpoints)
    [found] = full(checkpoints, merge_item(facts(change_class=change)))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)
    assert audit_rows(checkpoints.outbox.desk, store.AUDIT)[-1][3]["change_class"] == change


def test_a_switch_turned_on_for_production_and_a_protected_path_are_not_merged(checkpoints: Checkpoints) -> None:
    """A head whose declared `feature_off` turns a switch on for production is in no class and waits `not_eligible`
    with the reason (`switch_on`) on the link, in the state and in the audit; a declared bug fix that changes a
    protected path waits `protected_path`. A person merges both."""
    by_default(checkpoints)
    turned_on = facts(change_class="none", class_check="switch_on")
    assert decided(checkpoints, merge_item(turned_on)) == [
        {"state": "waiting", "reason": "not_eligible", "attempt": None}
    ]
    assert shown(checkpoints)["class_reason"] == "switch_on"
    protected = facts(change_class="bugfix", head_key=NEW_HEAD, protected=True)
    assert decided(checkpoints, merge_item(protected)) == [
        {"state": "waiting", "reason": "protected_path", "attempt": None}
    ]
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    assert [(row[3]["reason"], row[3].get("change_class"), row[3].get("class_reason")) for row in rows] == [
        ("not_eligible", None, "switch_on"),
        ("protected_path", "bugfix", None),
    ]


@pytest.mark.parametrize(("value", "change"), [("inherit", "markdown"), ("on", "tests")])
def test_no_answer_orders_a_device_and_the_audit_names_the_class(
    checkpoints: Checkpoints, value: str, change: str
) -> None:
    """WP-29a (RG-04): the answer of a report orders no device to merge, so it names no class for a device's merge
    comment either; a classed link and a link a setting or the mode wants are decided by the class of the hub's facts
    (ADR-1276), which the audit names."""
    by_default(checkpoints)
    if value != "inherit":
        assert setting(checkpoints, value)[0] == 200
    [found] = full(checkpoints, merge_item(facts(change_class=change)))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)
    assert audit_rows(checkpoints.outbox.desk, store.AUDIT)[-1][3]["change_class"] == change


def test_the_facts_of_the_owners_rule_are_checked_like_their_contract(checkpoints: Checkpoints) -> None:
    by_default(checkpoints)
    for wrong in (
        reported(review1="clear"),
        reported(guard_source="workflow"),
        reported(merge_methods=["squash", "squash"]),
        reported(merge_methods=["fast-forward"]),
        reported(light_missing="yes"),
        reported(red_checks="no"),
        reported(head_release="no"),
    ):
        status, _body = report(checkpoints, merge_item(wrong), extensions=NOT_CONTRACT)
        assert status == 400, wrong
    # a device that reports none of them (an older runner) is held: first as a release (`head_release` absent), and
    # with that fact alone by `review1`
    news = ("review1", "guard_source", "migration_files", "wording", "merge_methods", "light_missing", "red_checks")
    older = {key: value for key, value in facts().items() if key not in (*news, "head_release")}
    assert decided(checkpoints, merge_item(older)) == [{"state": "waiting", "reason": "release_base", "attempt": None}]
    only = {**older, "head_release": False, "head_key": NEW_HEAD}
    assert decided(checkpoints, merge_item(only)) == [{"state": "waiting", "reason": "review1", "attempt": None}]


@pytest.mark.parametrize(
    ("outcome", "code", "features"),
    [
        ("stale", "merge_outdated", ["ready.hub"]),
        ("expired", "upstream_error", ["ready.hub"]),
        ("stale", "merge_outdated", []),  # a runner before WP-29b: audited, told nothing (Review 1 of #1939)
    ],
)
def test_a_hub_ready_that_ended_without_the_write_is_told_and_wanted_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, outcome: str, code: str, features: list[str]
) -> None:
    """Review 2 of #1939: an accepted Ready is never lost silently. When the hub's own Ready of the head ended without
    the write (`readying.failed`), the task is told `not_ready` with its code (audited), the head is no longer marked
    readied, and the next report records a new attempt. A runner before WP-29b would word `not_ready` as its own failed
    call with the merge account, so it is told nothing of it; the event stays audited (Review 1 of #1939)."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", features)
    asked: list[str] = []

    def ordered(connection: Any, repo_id: Any, number: int, head_sha: str, *, head_key: str, now: Any) -> str:
        asked.append(head_key)
        return readying.RECORDED

    ended: list[str | None] = [None]
    monkeypatch.setattr(readying, "ordered", ordered)
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: ended[0])
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert first["tell"]["event"] == "readied"
    [waits] = full(checkpoints, merge_item(draft))  # written or still waiting: nothing more
    assert (waits["tell"], len(asked)) == (None, 1)
    ended[0] = outcome
    [told] = full(checkpoints, merge_item(draft))
    assert told["ready"] is None
    if features:
        assert told["tell"] == {"event": "not_ready", "reason": None, "code": code, "head_key": HEAD}
    else:
        assert told["tell"] is None
    assert ("not_ready", None, code) in [(row[0], row[1], row[2]) for row in events_with_codes(checkpoints)]
    ended[0] = None
    [again] = full(checkpoints, merge_item(draft))
    assert again["tell"]["event"] == "readied"
    assert len(asked) == 2  # a new attempt of the same head


@pytest.mark.parametrize("wanted", [True, False])
def test_a_hub_ready_that_never_left_the_hub_is_wanted_again_and_told_as_no_failure(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, wanted: bool
) -> None:
    """The to-do of #2801: such a Ready is no attempt, so a report asks for the next one at once, and its audited event
    names the code. Once the facts no longer want Ready, the task is told as for any other end."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    asked: list[str] = []

    def ordered(connection: Any, repo_id: Any, number: int, head_sha: str, *, head_key: str, now: Any) -> str:
        asked.append(head_key)
        return readying.RECORDED

    monkeypatch.setattr(readying, "ordered", ordered)
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(readying, "attempts", lambda *_args, **_kwargs: 0)
    draft = {"draft": True, "checks": "none", "light_missing": True, "guard": "missing", "guard_source": "approval"}
    full(checkpoints, merge_item(facts(**draft, mergeable=False)))
    assert len(asked) == 1
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: "refused:unsent_timeout")
    changed = {} if wanted else {"changes_requested": True}
    [again] = full(checkpoints, merge_item(facts(**draft, mergeable=False, **changed)))
    assert len(asked) == (2 if wanted else 1)
    assert again["tell"]["event"] == ("readied" if wanted else "not_ready")
    coded = [row[0] for row in events_with_codes(checkpoints) if row[2] == "upstream_error"]
    assert coded == ["readied" if wanted else "not_ready"]


def test_the_hubs_ready_of_one_head_is_bounded_and_its_end_told_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1939: a Ready whose outcome does not change (a pull request GitHub does not know, an expired one)
    is not asked for again without end. Each failure is told once; the one that reaches `readying.MAX_ATTEMPTS` of the
    head is told with the reason `stopped`, and afterwards nothing is recorded, written, audited or told for that
    head."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    recorded: list[str] = []

    def ordered(connection: Any, repo_id: Any, number: int, head_sha: str, *, head_key: str, now: Any) -> str:
        if len(recorded) >= readying.MAX_ATTEMPTS:
            return readying.EXHAUSTED
        recorded.append(head_key)
        return readying.RECORDED

    monkeypatch.setattr(readying, "ordered", ordered)
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: "refused:not_found")
    monkeypatch.setattr(readying, "attempts", lambda *_args, **_kwargs: len(recorded))
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    tells = [full(checkpoints, merge_item(draft))[0]["tell"] for _ in range(12)]
    told = [(tell["event"], tell["reason"]) for tell in tells if tell is not None]
    assert told == [
        ("readied", "draft"),
        ("not_ready", None),
        ("readied", "draft"),
        ("not_ready", None),
        ("readied", "draft"),
        ("not_ready", "stopped"),
    ]
    assert len(recorded) == readying.MAX_ATTEMPTS
    audited = [row for row in events_with_codes(checkpoints) if row[0] in ("readied", "not_ready")]
    assert audited[-1] == ("not_ready", "stopped", "upstream_error")
    assert len(audited) == 2 * readying.MAX_ATTEMPTS


def test_a_readied_head_the_hub_never_recorded_is_wanted_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1939: a head the state marks readied with no hub Ready at all (`readying.ORPHANED`: an older hub
    ordered a device of WP-29b, which ignores the order, or the hub had no writer then) is wanted again at once once
    the hub can write and the reporting device announced `ready.hub`; once recorded, the bound of the hub's Ready
    applies. A runner before WP-29b carried out the older hub's order itself and is left untouched (Review 2 of #1939,
    item 3)."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", [])
    recorded: list[str] = []

    def ordered(connection: Any, repo_id: Any, number: int, head_sha: str, *, head_key: str, now: Any) -> str:
        recorded.append(head_key)
        return readying.RECORDED

    monkeypatch.setattr(readying, "ordered", ordered)
    found: list[str | None] = [None]
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: found[0])
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    full(checkpoints, merge_item(draft))
    # the state as an older hub left it: the head readied, its order to the device, no hub Ready recorded
    head = recorded.pop()
    found[0] = readying.ORPHANED
    [older] = full(checkpoints, merge_item(draft))  # a runner before WP-29b: nothing wanted again for the head
    assert (older["tell"], older["ready"], recorded) == (None, None, [])
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    [again] = full(checkpoints, merge_item(draft))
    assert again["tell"] == {"event": "readied", "reason": "draft", "code": None, "head_key": HEAD}
    assert again["ready"] is None
    assert recorded == [head]
    found[0] = None
    [quiet] = full(checkpoints, merge_item(draft))
    assert (quiet["tell"], recorded) == (None, [head])


def test_a_device_of_wp29b_without_a_hub_writer_is_told_once_per_head(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1939: where the hub has no writer for the organization and the watching device announced
    `ready.hub` (it writes no Ready), the finished draft is not left a draft silently: the task is told once per head
    (`not_ready`, reason `ready_writer_unavailable`, audited) that a person marks it ready; the device gets no order.
    Once the hub can write, the head without a hub Ready is wanted again (`readying.ORPHANED`)."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    outcome = [readying.NO_WRITER]
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: outcome[0])
    found: list[str | None] = [None]
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: found[0])
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert first["ready"] is None
    assert first["tell"] == {"event": "not_ready", "reason": "ready_writer_unavailable", "code": None, "head_key": HEAD}
    assert ("not_ready", "ready_writer_unavailable", None) in events_with_codes(checkpoints)
    assert ("readied", "draft", None) not in events_with_codes(checkpoints)
    [again] = full(checkpoints, merge_item(draft))
    assert (again["ready"], again["tell"]) == (None, None)  # once per head
    outcome[0], found[0] = readying.RECORDED, readying.ORPHANED
    [written] = full(checkpoints, merge_item(draft))
    assert written["tell"]["event"] == "readied"


def test_a_persons_hold_on_a_finished_draft_is_told_once_per_head(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1939 (ADR-1905): auto-merge's Ready names no session's account, so every person's draft event holds
    (bots and apps, the merge account's App among them, hold nothing). Where a person's hold stands
    (`readying.HELD`), the task is told once per head (`not_ready` with the reason `draft_hold`, audited) that only a
    person's Ready ends it - never a silent stall -, nothing is recorded, and later reports tell nothing more."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: readying.HELD)
    found: list[str | None] = [None]
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: found[0])
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert first["ready"] is None
    assert first["tell"] == {"event": "not_ready", "reason": "draft_hold", "code": None, "head_key": HEAD}
    assert ("not_ready", "draft_hold", None) in events_with_codes(checkpoints)
    assert ("readied", "draft", None) not in events_with_codes(checkpoints)
    found[0] = readying.ORPHANED  # no hub Ready of the head: wanted again at each report, still held
    for _ in range(3):
        [again] = full(checkpoints, merge_item(draft))
        assert (again["ready"], again["tell"]) == (None, None)
    assert [row for row in events_with_codes(checkpoints) if row[0] == "not_ready"] == [
        ("not_ready", "draft_hold", None)
    ]


def test_a_ready_that_reached_a_newer_head_is_set_back_to_draft_and_told_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1939 and of 8340779 (ADR-1298): the hub readied a head, and the link's next reports show a newer
    head. Auto-merge asks whether the Ready reached the newer head (`readying.revert`); while the reader cannot tell
    (`OPEN`, the newer head still a draft in its row) the mark stays and the next report asks again; once the
    compensation is recorded (`REVERTED`, by the job from GitHub's answer or by the fallback) the task is told once
    (`not_ready` with `ready_reverted`, audited), and no later report asks again."""
    by_default(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", ["ready.hub"])
    monkeypatch.setattr(readying, "ordered", lambda *_args, **_kwargs: readying.RECORDED)
    monkeypatch.setattr(readying, "failed", lambda *_args, **_kwargs: None)
    asked: list[str] = []
    answers = [readying.OPEN, readying.REVERTED]

    def revert(
        connection: Any, repo_id: Any, number: int, head_sha: str, *, readied: str, now: Any, **_kwargs: Any
    ) -> str:
        assert readied != NEW_HEAD  # the head the link marks readied, never the newer one (Review 1 of 72ab7f8)
        asked.append(head_sha)
        return answers.pop(0)

    monkeypatch.setattr(readying, "revert", revert)
    draft = facts(
        draft=True, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [first] = full(checkpoints, merge_item(draft))
    assert first["tell"]["event"] == "readied"
    assert asked == []
    newer = facts(
        head_key=NEW_HEAD, checks="none", light_missing=True, guard="missing", guard_source="approval", mergeable=False
    )
    [open_] = full(checkpoints, merge_item(newer))
    assert open_["tell"] is None or open_["tell"]["event"] != "not_ready"
    assert len(asked) == 1
    [reverted] = full(checkpoints, merge_item(newer))
    assert reverted["tell"] == {"event": "not_ready", "reason": "ready_reverted", "code": None, "head_key": NEW_HEAD}
    assert ("not_ready", "ready_reverted", None) in events_with_codes(checkpoints)
    assert len(asked) == 2
    [later] = full(checkpoints, merge_item(newer))
    assert (later["tell"] is None or later["tell"]["event"] != "not_ready", len(asked)) == (True, 2)


def events_with_codes(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    return [(row[3]["event"], row[3]["reason"], row[3].get("code")) for row in rows]
