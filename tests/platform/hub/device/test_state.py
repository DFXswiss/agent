"""U-HUB-device-api (state): `GET /v1/device/state` - base fields, the section registry and the device's view
(03-api.md section 6.1, ADR-027 section 4)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.automerge import mergerules
from agent_hub.config import SubagentLimits
from agent_hub.contexts import device_state as contexts_state
from agent_hub.db import kept
from agent_hub.device import state
from agent_hub.device.access import device_view
from agent_hub.device.state import Section, StateRequest
from agent_hub.earlystop import rule as early_stop_rule
from agent_hub.movedtarget import rule as moved_rule
from agent_hub.registry import DEVICE_STATE_SECTIONS, RegistryError, discover
from agent_hub.sessions import question_rule, review2, run_files, run_lifetime, test_rule, work_cap
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import PlatformLog, World, insert_platform_entries, new_id

EMPTY_SECTIONS: dict[str, Any] = {
    "sessions": [],
    "pending_prompts": [],
    "delivered_prompt_event_ids": {},
    "requests": [],
    "pings": [],
    "credentials_changed": [],
    "quota_poll_owners": [],
    "platform_budget": None,
    "billing": {"api": 5, "active": False, "orgs": {}},  # 5: the ticks of a combined runtime item (ADR-062 section 3)
    "github_defaults": [],
    "github_enablement": [],
    # KOR-50, 3: session_wait cause (HOT-52), 4: cause model_retry (FIX-02), 5: record_version of a refusal (ADR-818
    # section 6 amendment 2026-12-14); dfx_keys only for the issuer, dfx_key_held
    # 6: the schedule of the continuations after a refusal of the model provider (ADR-4686)
    "model_fallback": {
        "api": 6,
        "retry": {
            "waits": [
                {"after_s": 10, "spread_s": 60},
                {"after_s": 180, "spread_s": 180},
                {"after_s": 600, "spread_s": 600},
                {"after_s": 900, "spread_s": 900},
            ],
            "attempts": {"rate_limit": 515, "overloaded": 67, "server_error": 67, "authentication_failed": 515},
            "within_s": {
                "rate_limit": 691200,
                "overloaded": 86400,
                "server_error": 86400,
                "authentication_failed": 691200,
            },
            "worked_s": 900,
            "pace": {"answer_s": 60, "refused_s": 300},
        },
        # child_login: the schedule of a subagent's turn a refused login ended (contracts/changes/CHILD-LOGIN-RETRY.md)
        "child_login": {"backoff_s": [10, 180, 600]},
    },
    # only for org devices
    "prompt_queue": {"via_agent": [], "withdrawn": []},
    "failover_seconds": 300,  # ADR-087
    "failovers": [],
    "limits": {
        # ADR-983: the hub takes `label_ci` in a registration (2); ADR-1145: and `review_once` (3); ADR-1259:
        # `dispatch_pull` (4); ADR-695 addendum of 2026-12-14: it names the release branches and takes
        # `merge_release` (5); ADR-538 section 4b point 1: the hand-over of a registration (6); ADR-1145 as amended
        # 2026-12-19: the model of a Review 2 in `review_once` (7); ADR-1905: `merge_target` in a registration of
        # `github.merge`, answered with the hub's own merge request (8); WP-29b of ADR-1932: `ready_target` in a
        # registration of `github.update_pull_request`, decided and written by the hub (9); the
        # `task_todo` of `task.complete` (10); PR-2279: `pull_page` in a registration of a pull request write (11);
        # pull request records: `review_record` in a registration of `review.verdict` (12); `local_ci_record` in a
        # registration of a local CI report, `notice_record` in a registration of `github.update_issue` and
        # `github.update_pull_request`, and the visual review records `visual_record` and `visual_comment` (13); the
        # auto-merge class a review confirms in `review_record` (14); the notes about a pull request (15); the query
        # `follows` of the core reviews (16); what a read of
        # the GitHub mirror is registered for (17); the query `base` of the core reviews (18); `person` of the label
        # facts (19); ADR-3800: `rerun_target` in a registration of `github.rerun` (20); `read` in
        # `review_record` (21); `texts` in the `task_todo` of `task.todo_list` (22); ADR-4487: `review_pull` in a
        # registration of `subagent.request` (23); ADR-4717: `git_mirror` in a registration of the operations that read
        # whole commits (24); ADR-4759: `test_vm` of an executing test (25)
        "api": 25,
        "subagent_max_depth": 5,
        "subagent_max_running": 0,  # no number running at once (ADR-075 addendum 2)
        "subagent_max_total": 0,
        "subagent_max_runtime_seconds": 0,
        "subagent_max_task_live": 20,  # no 0: the sessions of a task while a first child waits (#2046)
        "subagent_max_device_waiting": 100,  # no 0: the waiting first children of a device (#2046)
        "release_bases": ["staging", "main"],
        "release_heads": ["develop", "staging", "main"],
        "pull_page_link": True,  # PR-2279: the switch of the tests' hub (every feature on)
        "finding_classes": True,  # ADR-2294: the switch of the tests' hub (every feature on)
        # pull-request-records.md: the other switches of the session rules, `records_decide` also the device's reads
        # of the review records (every feature on)
        "pull_records": True,
        "task_todos": True,
        "records_decide": True,
        "local_ci_record": True,  # pull request records: the flags of the kind (`agent_hub.records.kinds`)
        "local_ci_decides": True,
        "release_record": True,  # the release record of a `github.comment`: `pull_records` of the tests' hub
        "pull_records_all_repositories": True,  # the records outside the core repositories (every feature on)
        # the hub merges by itself (every feature on): the switch and the pairs whose Review 2 follows the merge
        "hub_self_merge": True,
        "review2_after": [],  # only to a device of the core organization, by its setting
        # the hub's own light checks, Ready and merge outside the core repositories (every feature on)
        "pull_records_outside_hub": True,
        "git_mirror": False,  # ADR-4717: the tests' hub names no Git mirror
    },
    "orchestrators": [],  # KOR-57 (ADR-082 section 6)
    "remote_children": [],  # ADR-631 section 7
    # KOR-69 (ADR-090 sections 3 and 4), KOR-75 (ADR-103), HOT-39 (ADR-081 section 8); ADR-1907: the switch
    # `admin_private_accesses` (on in the tests' feature file)
    "subscriptions": {
        "api": 11,
        "shared": [],
        "duplicates": [],
        "outcomes": True,
        "addresses": True,
        "admin_private": True,
        "usage_unknown": True,
        "usage_parts": True,
        "run_usage_records": True,
        "primary_renewal": True,  # the renewal of a person's own first-program login
        "renewal_claims": True,  # the hub gives the claims of the renewals (`agent_hub.credentials.claims`)
        "read_copies": True,  # the hub takes the record a device measured (`quota.read_copy`)
    },
    "vm_switch": [],  # KOR-70 (ADR-093 section 5)
    "vm_switch_at": {},  # HOT-24 (ADR-093 addendum)
    "vm_upgrade_version": 2,
    "agent_profiles": {"api": 1, "sessions": {}, "workgroups": {}},  # KOR-51
    "task_modes": {"api": 1, "tasks": {}},  # KOR-75
    # ADR-940 (turns: P3; the notices moved to `GET /v1/device/notices`, ADR-1316 P4)
    "monitor": {"api": 1, "runs": [], "wakes": [], "turns": []},
    "restore_reports": True,  # agent_hub.contexts.start_failures
    "mac_bookings": [],  # ADR-1106: the switch `mac_booking` (`src/agent_hub/features.json`)
    # ADR-111 addendum "a refused checkpoint stores nothing": the object limits; `size` of a chunk is accepted
    # ADR-072 addendum 2026-12-12: api 2, the restore outcome from git; what a checkpoint leaves out (no pictures)
    # ADR-4681 section 8: api 3, the report of a session at rest; api 4, the terminals it covers
    "contexts": {
        "api": 4,
        "max_object_bytes": 32 * 1024 * 1024,
        "log_max_object_bytes": 8 * 1024**3,
        "exclude": dict(contexts_state.EXCLUDE),
    },
    # ADR-538 step P1: without a central executor no function is central; step P2 (api 2) adds `renewals`; step P4
    # adds `minted` (#1321) and `api` 3 (the operation protocol, ADR-538 section 4b); `platform_head`, `checks` and
    # `redeliveries` are absent, the hub names them to a central executor only, and `transfers` to a device that
    # announced `central.handover` only; api 4 (#4294) adds the generation of a renewal
    "central": {
        "api": 4,
        "functions": [],
        "executor": False,
        "certificates": [],
        "operations": [],
        "routed": [],
        "renewals": [],
        "minted": [],
    },
    "capacity_move": {"api": 1},  # ADR-631: to a runner of `capacity.move` (the tests' devices, ADR-1284 decision 6)
    "queue_move": {"api": 1},  # ADR-953 decision 4: always
    # CI-RETRY: the hub's retry schedule of the CI controller's checks, always (`agent_hub.capacity.ci_retry`)
    "ci_retry": {
        "api": 1,
        "attempts": 3,
        "backoff_s": [60, 300],
        "reasons": [
            "workvm_unavailable",
            "upstream_error",
            "device_short",
            "volume_failed",
            "timeout",
            "vm_lost",
            "transfer_failed",
            "start_failed",
            "runner_restarted",
        ],
        "uncounted": ["runner_restarted"],
    },
}
EMPTY_SECTIONS["subscriptions"]["family_elected"] = True  # the elected device reads both programs (ADR-1027)


PLATFORM_DECISIONS: dict[str, Any] = {
    "idle": {
        "session_s": 1800,
        "vm_s": 1800,
        "workvm_s": 600,
        "workvm_keep_stopped_s": 86_400,
        "browser_s": 600,
        "mac_s": 3600,
        "mac_lost_s": 300,
    },
    "queue": {"workvm_s": 900, "mac_s": 3600},
    "pool": {"session": 1, "workvm": 1},
    "workvm": {"max_size": 8, "max_size_by_person": False},
    "context": {"interval_s": 600, "workspace_mib": 4096, "transcript_mib": 4096, "wait_s": 180},
    "log_max_mib": 256,
    "browser": {"live_max_kbps": 3000, "search_url": ""},
    "guest_operator_root": True,
    "default_models": {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-5"},
    "model_guest_changes": {
        "claude-opus-5-6": "CLI-355-default-models",
        "claude-sonnet-5-6": "CLI-355-default-models",
    },
    "vm_held_warn_s": 86_400,
}
"""The decisions of a platform device without a class (ADR-820, migration 20261221211500_device_decision), with the
first program's default models of the test catalog and the guest changes its models need (`agent_hub.models.decisions`,
decisions/CLI-355.md decision 9 and its amendment of 2026-12-23)."""


def test_the_limits_section_carries_the_subagent_settings(fleet: Fleet) -> None:
    """ADR-088 section 2: the one source of the runner's subagent limits."""
    device, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    settings = SubagentLimits(max_depth=0, max_total=100, max_runtime_seconds=3600)
    app_state.hub = replace(original, config=replace(original.config, subagent_limits=settings))
    try:
        answer = fleet.client(device).get("/v1/device/state").json()
    finally:
        app_state.hub = original
    assert answer["limits"] == {
        "api": 25,
        "subagent_max_depth": 0,
        "subagent_max_running": 0,
        "subagent_max_total": 100,
        "subagent_max_runtime_seconds": 3600,
        "subagent_max_task_live": 20,  # the default of `SubagentLimits` (#2046)
        "subagent_max_device_waiting": 100,  # the default of `SubagentLimits` (#2046)
        "release_bases": ["staging", "main"],
        "release_heads": ["develop", "staging", "main"],
        "pull_page_link": True,  # PR-2279: the switch of the tests' hub (every feature on)
        "finding_classes": True,  # ADR-2294: the switch of the tests' hub (every feature on)
        "pull_records": True,
        "task_todos": True,
        "records_decide": True,
        "local_ci_record": True,
        "local_ci_decides": True,
        "release_record": True,  # the release record of a `github.comment`: `pull_records` of the tests' hub
        "pull_records_all_repositories": True,
        "hub_self_merge": True,
        "review2_after": [],  # only to a device of the core organization, by its setting
        "pull_records_outside_hub": True,
        "git_mirror": False,  # ADR-4717: the tests' hub names no Git mirror
    }


@pytest.mark.parametrize(
    ("off", "flags"),
    [
        ({features.PULL_RECORDS_LOCAL_CI}, (False, False)),
        ({features.PULL_RECORDS}, (False, False)),
        ({features.RECORDS_DECIDE}, (True, False)),
        (set(), (True, True)),
    ],
    ids=["kind-off", "no-pull-records", "records-in-addition", "records-decide"],
)
def test_the_limits_name_the_flags_of_the_local_ci_record_as_the_hub_runs_it(
    fleet: Fleet, off: set[str], flags: tuple[bool, bool]
) -> None:
    """pull request records: `local_ci_record` is true exactly while `pull_records` and `pull_records_local_ci` are
    on, `local_ci_decides` while `records_decide` is on as well, from the config alone."""
    device, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    switches = original.config.features
    changed = features.Switches(switches.environment, switches.on - off)
    app_state.hub = replace(original, config=replace(original.config, features=changed))
    try:
        limits = fleet.client(device).get("/v1/device/state").json()["limits"]
    finally:
        app_state.hub = original
    assert (limits["local_ci_record"], limits["local_ci_decides"]) == flags


@pytest.mark.parametrize(
    "switch",
    [
        features.PULL_RECORDS,
        features.TASK_TODOS,
        features.FINDING_CLASSES,
        features.RECORDS_DECIDE,
        features.PULL_PAGE_LINK,
    ],
)
def test_the_limits_name_each_switch_of_the_session_rules_on_its_own(fleet: Fleet, switch: str) -> None:
    """pull-request-records.md: each switch the session rules are stated by is false while it alone is off, and the
    others stay as the hub runs them."""
    device, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    switches = original.config.features
    off = features.Switches(switches.environment, switches.on - {switch})
    app_state.hub = replace(original, config=replace(original.config, features=off))
    try:
        limits = fleet.client(device).get("/v1/device/state").json()["limits"]
    finally:
        app_state.hub = original
    named = (
        features.PULL_RECORDS,
        features.TASK_TODOS,
        features.FINDING_CLASSES,
        features.RECORDS_DECIDE,
        features.PULL_PAGE_LINK,
    )
    assert {name: limits[name] for name in named} == {name: name != switch for name in named}


def test_the_limits_name_the_switch_finding_classes_as_the_hub_runs_it(fleet: Fleet) -> None:
    """ADR-2294: `limits.finding_classes` is the hub's switch, false while it is off, from the config alone."""
    device, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    switches = original.config.features
    off = features.Switches(switches.environment, switches.on - {features.FINDING_CLASSES})
    app_state.hub = replace(original, config=replace(original.config, features=off))
    try:
        answer = fleet.client(device).get("/v1/device/state").json()
    finally:
        app_state.hub = original
    assert answer["limits"]["finding_classes"] is False
    assert fleet.client(device).get("/v1/device/state").json()["limits"]["finding_classes"] is True


def test_the_limits_name_the_pairs_whose_review_2_follows_by_the_core_organizations_setting(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub merges by itself (`agent_hub.automerge.selfmerge`): `limits.hub_self_merge` is the hub's switch and
    `limits.review2_after` names, only while it is on and only to a device of the core organization, the listed
    coordinated repositories and bases whose rule names Review 1 for every pull request
    (`agent_hub.automerge.mergerules.for_all`), as the setting is at the read; a rule for admins is asked per pull
    request. The rules are read in the pipeline of the areas' reads, only where they are named."""
    scene = org_device_scene(world)
    ahead: list[kept.Read] = []
    foresee = kept.foresee

    def noted(connection: Any, lists: Any, reads: Any = ()) -> None:
        ahead.extend(reads)
        foresee(connection, lists, reads)

    monkeypatch.setattr(kept, "foresee", noted)
    outsider, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    for name, coordinated in (("one", True), ("two", True), ("three", True), ("overview", False)):
        fleet.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, coordinated)"
            " VALUES (%s, %s, %s, now(), 'ok', 60, %s)",
            new_id(),
            scene.org,
            f"example-org/{name}",
            coordinated,
        )
    rules = (("one", "review1", "all"), ("two", "review1", "admins"), ("three", "both", "all"))
    for name, merge_after, pulls in (*rules, ("overview", "review1", "all"), ("unlisted", "review1", "all")):
        fleet.execute(
            "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
            " VALUES (%s, %s, 'develop', %s, %s, now())",
            scene.org,
            f"example-org/{name}",
            merge_after,
            pulls,
        )

    def limits(device: Any, *, on: bool = True, core: str | None = str(scene.org)) -> tuple[Any, Any]:
        switches = original.config.features
        lifted = features.Switches(switches.environment, switches.on - {features.HUB_SELF_MERGE})
        config = replace(original.config, core_repos_org=core, features=switches if on else lifted)
        app_state.hub = replace(original, config=config)
        try:
            found = fleet.client(device).get("/v1/device/state").json()["limits"]
        finally:
            app_state.hub = original
        return found["hub_self_merge"], found["review2_after"]

    one = {"repo": "example-org/one", "base": "develop"}
    assert limits(scene.device) == (True, [one])
    rules_read = mergerules.for_all_read(str(scene.org))
    assert ahead.count(rules_read) == 1
    assert limits(scene.device, on=False) == (False, [])
    assert limits(scene.device, core=None) == (True, [])
    assert limits(outsider) == (True, [])
    assert ahead.count(rules_read) == 1
    # a change of the setting is in the next answer
    fleet.execute("UPDATE hub.core_merge_rule SET merge_after = 'review1' WHERE repo = 'example-org/three'")
    assert limits(scene.device) == (True, [one, {"repo": "example-org/three", "base": "develop"}])


def test_the_limits_name_the_switch_of_the_hub_s_own_work_outside_the_core_as_the_hub_runs_it(fleet: Fleet) -> None:
    """`limits.pull_records_outside_hub` is the hub's switch, false while it alone is off, from the config alone; the
    session rules state the hub's own Ready and merge outside the core repositories by it."""
    device, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    switches = original.config.features
    off = features.Switches(switches.environment, switches.on - {features.PULL_RECORDS_OUTSIDE_HUB})
    app_state.hub = replace(original, config=replace(original.config, features=off))
    try:
        limits = fleet.client(device).get("/v1/device/state").json()["limits"]
    finally:
        app_state.hub = original
    assert limits["pull_records_outside_hub"] is False
    assert limits["pull_records_all_repositories"] is True
    assert fleet.client(device).get("/v1/device/state").json()["limits"]["pull_records_outside_hub"] is True


def test_the_contexts_section_carries_the_object_limits(fleet: Fleet) -> None:
    """ADR-111 addendum "a refused checkpoint stores nothing": the hub's limits of one checkpoint and one log, and the
    sign that a chunk may declare the object's `size`."""
    device, _ = fleet.platform_device()
    app_state = fleet.hub.app.state
    original = app_state.hub
    config = replace(original.config, context_max_object_bytes=1000, log_max_object_bytes=2000)
    app_state.hub = replace(original, config=config)
    try:
        answer = fleet.client(device).get("/v1/device/state").json()
    finally:
        app_state.hub = original
    assert answer["contexts"] == {
        "api": 4,
        "max_object_bytes": 1000,
        "log_max_object_bytes": 2000,
        "exclude": {
            "screenshot_dirs": [".browser/screenshots", ".workvm/screenshots"],
            "download_dir": ".browser/downloads",
            "picture_suffixes": list(contexts_state.EXCLUDE["picture_suffixes"]),
            "screenshot_tools": ["browser_screenshot", "workvm_browse"],
            "image_placeholder": "[image not stored: the hub stores no pictures]",
        },
    }
    assert ".png" in answer["contexts"]["exclude"]["picture_suffixes"]


def test_unassigned_platform_device(fleet: Fleet) -> None:
    device, _ = fleet.platform_device()
    answer = fleet.client(device).get("/v1/device/state").json()
    assert answer == {
        "state": "active",
        "last_origin_seq": 0,
        "orgs": [],
        "assigned": [],
        "rotation_pending": [],
        **EMPTY_SECTIONS,
        # the class of the device, also without sessions: none for a device just enrolled, which has reported no
        # hardware name yet (ADR-1085 D15, fail closed)
        "vm_class": None,
        "default_cpus": None,  # KONZEPT E-84 point 2: no class, no size
        "session_vm_order": {},  # ADR-1872: no session, no order of its VMs
        # ADR-1594: the hub's rule of the tests that run in a test VM, whatever the device's class
        "test_rule": test_rule.rule(fleet.hub.config.features),
        # ADR-2194: what only a person can do, the reasons of a question, whatever the device's class
        "question_rule": question_rule.rule(fleet.hub.config.features),
        # ADR-1824: the warm reserve VMs follow the hub's switch `warm_vm_pool`
        "warm_pool": fleet.hub.config.features.enabled(features.WARM_VM_POOL),
        # ML-06: a platform device may link its work VMs' guests while `guest_hub_link` is on (the test hub's state)
        "guest_links": True,
        # ADR-1836: the cores of an ordinary work VM, and that this hub takes a work VM's purpose
        "work_max_cpus": work_cap.work_max_cpus(fleet.hub.config.features),
        "work_cap_scopes": work_cap.work_cap_scopes(fleet.hub.config.features),
        "report_vm_purpose": True,
        # ML-18: this hub takes the scope of a work start and names it in a placement's order
        "work_start_scope": True,
        "report_vm_assignment": True,
        "report_job_disk": True,
        "transition_resets": True,
        "starts_ahead": True,
        "start_steps_ahead": True,
        # ADR-5798: this hub takes the earlier compaction of a subagent in its registration
        "child_compaction": True,
        "run_vm_lifetime": run_lifetime.policy(fleet.hub.config.features),
        "test_run_files": run_files.policy(fleet.hub.config.features),
        # ADR-1882: the hub's Review 2 model of each base with a preferred one, whatever the acceptance says
        "review2_models": review2.models(),
        # ADR-1882 amendment of 2026-12-23: no session, no task whose Review 2 fell back
        "review2_fallbacks": {},
        # ADR-1882 second amendment of 2026-12-23: no session, no task that cannot start the preferred model
        "review2_task_models": {},
        # ADR-1316 P9b: the version of the hub's moved-target text rule (`agent_hub.movedtarget.rule.RULE`)
        "moved_target_rule_version": moved_rule.VERSION,
        # #2194 (ADR-2194): the version of the hub's early-stop text rule, only while the switch `work_through` is on
        **(
            {"early_stop_rule_version": early_stop_rule.VERSION}
            if fleet.hub.config.features.enabled(features.WORK_THROUGH)
            else {}
        ),
        # ADR-820 (WP-00): the seeded platform defaults; no `vm_size` for a device without a class
        "decisions": PLATFORM_DECISIONS,
        "hub_time": "2026-11-21T12:00:00.123Z",
    }
    fleet.execute("INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 41)", device.id)
    assert fleet.client(device).get("/v1/device/state").json()["last_origin_seq"] == 41


def test_assigned_org_device(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    head = fleet.rows("SELECT log_head_seq, log_head_hash FROM hub.org WHERE id = %s", scene.org)[0]
    answer = fleet.client(scene.device).get("/v1/device/state").json()
    assert answer["orgs"] == [{"org_id": scene.org, "log_head": {"seq": head[0], "hash": head[1]}}]
    assert answer["assigned"] == [{"org_id": scene.org, "wg_id": scene.wg}]
    assert answer["rotation_pending"] == []
    pending = [
        {"scope": "org", "scope_id": scene.org},
        {"scope": "wg", "scope_id": scene.wg},
        {"scope": "wg", "scope_id": scene.draft.default_wg},
    ]
    fleet.execute("UPDATE hub.org SET rotation_pending = %s WHERE id = %s", Jsonb(pending), scene.org)
    answer = fleet.client(scene.device).get("/v1/device/state").json()
    assert answer["rotation_pending"] == sorted([scene.org, scene.wg])


def test_device_of_an_org_without_assignment_reads_no_org_scope(world: World, fleet: Fleet) -> None:
    draft = world.public_org()
    device = fleet.org_device(draft, {})
    answer = fleet.client(device).get("/v1/device/state").json()
    assert answer["orgs"][0]["org_id"] == draft.id
    assert answer["assigned"] == []
    with fleet.hub.pool.connection() as connection:
        view = device_view(connection, device.id, fleet.hub.config.platform_root_key)
    assert view.orgs[0].scopes() == []
    assert view.scope(draft.id) is None
    assert view.org(draft.default_wg) is None


def test_decertified_certification_excludes_the_org(world: World, fleet: Fleet) -> None:
    """A platform device whose org keys come from an ended certification no longer reads that org."""
    draft = world.private_org()
    device = world.device("platform")
    log = PlatformLog()
    seq = log.certify(device)
    insert_platform_entries(world.hub.pool, log.entries, world.hub.clock())
    draft.add("device_assign", draft.founder, device=device.id, wg=draft.default_wg, platform_seq=seq)
    draft.append(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [device]))
    with fleet.hub.pool.connection() as connection:
        view = device_view(connection, device.id, fleet.hub.config.platform_root_key)
    assert view.assigned() == [(draft.id, draft.default_wg)]
    log.add("device_decertify", device=device.id)
    insert_platform_entries(world.hub.pool, log.entries[-1:], world.hub.clock(), first=len(log.entries) - 1)
    with fleet.hub.pool.connection() as connection:
        view = device_view(connection, device.id, fleet.hub.config.platform_root_key)
    assert view.orgs == ()


def test_sections_fill_their_fields(fleet: Fleet) -> None:
    device, _ = fleet.platform_device()
    seen: list[StateRequest] = []

    def tasks(request: StateRequest) -> dict[str, Any]:
        seen.append(request)
        return {"sessions": [], "delivered_prompt_event_ids": {str(request.device_id): []}}

    def budget(request: StateRequest) -> dict[str, Any]:
        return {"platform_budget": {"usd_per_org_day": 5, "spent_today_by_org": {}}}

    state.configure(
        [
            ("tasks", Section(("sessions", "delivered_prompt_event_ids"), tasks)),
            ("usage", Section(("platform_budget",), budget)),
        ]
    )
    answer = fleet.client(device).get("/v1/device/state").json()
    assert answer["delivered_prompt_event_ids"] == {device.id: []}
    assert answer["platform_budget"] == {"usd_per_org_day": 5, "spent_today_by_org": {}}
    assert answer["pings"] == []
    assert str(seen[0].device_id) == device.id
    assert seen[0].now == fleet.hub.clock()
    assert seen[0].view.orgs == ()


def test_section_with_other_fields_fails_the_request(fleet: Fleet) -> None:
    device, _ = fleet.platform_device()
    state.configure([("tasks", Section(("sessions",), lambda request: {"pings": []}))])
    response = fleet.client(device).get("/v1/device/state")
    assert (response.status_code, response.json()) == (503, {"error": "unavailable"})


def test_section_registry_rules() -> None:
    def provide(request: StateRequest) -> dict[str, Any]:
        return {}

    for found, message in (
        ([("a", object())], "must be a Section"),
        ([("a", Section((), provide))], "must be a Section"),
        ([("a", Section(("title",), provide))], "no section field"),
        ([("a", Section(("pings",), provide)), ("b", Section(("pings",), provide))], "provided by a and b"),
    ):
        with pytest.raises(RegistryError, match=message):
            state.collect(found)
    state._state.clear()
    assert state.sections() == state.collect(discover(DEVICE_STATE_SECTIONS))
