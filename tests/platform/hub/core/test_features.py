"""U-HUB-features (ADR-906 section 11, work package WM-01): the forms of the feature file, the switch of every
environment, the environment of a hub by its public URL, the hub configuration that reads the file at its start,
`features` of `GET /v1/config` and the app that is built without the routes of a switched-off feature, so that their
paths are `404 not_found` like any path no route serves, whatever the method and the query."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, WebSocket
from psycopg_pool import ConnectionPool
from starlette.websockets import WebSocketDisconnect

from agent_hub import features
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.errors import HubError
from agent_hub.features import FeaturesInvalid, Switches
from agent_hub.http.pipeline import POLICY_VIOLATION, check_query
from agent_hub.http.routing import HubRouter, make_spec, off_parameters, served_routes
from tests.platform import feature_switches
from tests.platform.contracts.harness import CONTRACTS, load_json
from tests.platform.hub.conftest import SWITCHED_OFF, FixedClock, HubHarness, hub_environ, start_hub
from tests.platform.hub.conftest import switched_off as hub_switched_off

HOSTS = load_json(CONTRACTS / "vectors" / "environment" / "hosts.json")["cases"]
FILE: dict[str, Any] = feature_switches.test_file_data()
"""A feature file of the tests (every feature on in `dev` and `local`, off in `stg` and `prd`), never the shipped one:
the tests of this file check the mechanism, and switching a feature on or off changes no test (CONTRIBUTING.md)."""
ALL = frozenset(
    {
        "work_management",
        "device_retirement",
        "repo_overview",
        "workspace_usage",
        "cost_monitoring",
        "ai_value",
        "multi_agent",
        "task_handling",
        "direct_messages",
        "milestones",
        "mac_booking",
        "referral",
        "start_net_free",
        "task_glance",
        "vm_classes",
        "device_capacity_charts",
        "pulls_stale_by_person",
        "auto_fix_conflicts",
        "coordinator_base_merge",
        "start_device_capacity",
        "urgency_quota_pause",
        "coordinator_review_carry",
        "coordinator_review1_scope",
        "coordinator_check_triage",
        "coordinator_light_on_push",
        "open_pull_guard",
        "pull_page_link",
        "pull_supervision",
        "tests_in_run_vm",
        "work_vm_one_core",
        "work_vm_one_core_all",
        "merge_requests",
        "merge_executor",
        "hub_pr_orchestration",
        "hub_pr_merge_handoff",
        "hub_pr_live",
        "merge_criteria_hub",
        "step_confirmation",
        "run_vm_lifetime",
        "test_run_files",
        "warm_vm_pool",
        "org_subscriptions",
        "fleet_device_hardware",
        "head_read_installation",
        "admin_private_accesses",
        "pulls_one_page",
        "e93_agent_db_authority",
        "pull_decision_read",
        "pulls_age_filter",
        "github_delivery_ledger",
        "placement_free_figure",
        "child_anywhere",
        "coordinator_default",
        "vm_launcher",
        "placed_test_runs",
        "ci_check_anywhere",
        "work_vm_anywhere",
        "github_hook_kinds",
        "github_write_echo",
        "github_delivery_redelivery",
        "github_mirror",
        "pr_outcomes_compare",
        "hub_pull_facts",
        "rounds_from_hub",
        "pull_records",
        "pull_records_local_ci",
        "task_todos",
        "finding_classes",
        "records_decide",
        "pull_records_closing",
        "pull_records_notice",
        "pull_records_release",
        "pull_records_visual_review",
        "pull_records_all_repositories",
        "pull_records_outside_hub",
        "work_through",
        "github_mirror_checks_model",
        "ci_start_action",
        "github_owner_map",
        "guest_hub_link",
        "release_canary",
        "hub_self_merge",
        "pr_outcomes_book",
        "central_images",
        "hub_leads_pulls",
        "org_kas",
        "org_program_subscriptions",
    }
)
"""The features `FILE` switches on in `dev` and for a hub outside the three environments: every known one."""
PUBLISHED_ON = dict.fromkeys(ALL, True)
PUBLISHED_OFF = dict.fromkeys(PUBLISHED_ON, False)


def changed(path: tuple[str, ...], value: object = None, *, drop: bool = False) -> dict[str, Any]:
    """`FILE` with the value at `path` replaced (or dropped)."""
    data = copy.deepcopy(FILE)
    holder: dict[str, Any] = data
    for key in path[:-1]:
        holder = holder[key]
    if drop:
        del holder[path[-1]]
    else:
        holder[path[-1]] = value
    return data


# ------------------------------------------------------------------------------------------------- the feature file


def test_the_shipped_file_is_in_form_with_one_line_per_switch() -> None:
    """The one test that reads the shipped file, and only for its form (CONTRIBUTING.md, "Switching a feature on or off
    is a one-line change"): it loads (every known feature, every environment, a boolean each, no unknown key), and it
    is written in the canonical form of two-space JSON, so every switch of every environment is a line of its own and
    switching it is a change of exactly that line. Which value a switch has is never a test's business."""
    text = features.PATH.read_text(encoding="utf-8")
    found = features.load()
    assert set(found.switches) == set(features.FEATURES)
    assert text == json.dumps(json.loads(text), indent=2) + "\n"
    lines = text.splitlines()
    # flipping any one switch is a change of exactly one line, and the flipped file still loads
    for name in features.FEATURES:
        for environment in features.ENVIRONMENTS:
            data = json.loads(text)
            switch = data["features"][name]["environments"]
            switch[environment] = not switch[environment]
            flipped = json.dumps(data, indent=2) + "\n"
            assert sum(a != b for a, b in zip(lines, flipped.splitlines(), strict=True)) == 1, (name, environment)
            assert features.parse(data).switches[name][environment] is switch[environment]


def test_the_features_the_hub_knows() -> None:  # noqa: PLR0915 - one name and one kind check per known feature
    """ADR-1006 C1, ADR-1027, ADR-1049, ADR-1050 and ADR-1148: the known features in their order; device retirement,
    direct messages and the pause by urgency name no sealed event kind."""
    assert features.DEVICE_RETIREMENT == "device_retirement"
    assert features.MULTI_AGENT in features.FEATURES
    assert features.FEATURES == (
        "work_management",
        "device_retirement",
        "repo_overview",
        "workspace_usage",
        "cost_monitoring",
        "ai_value",
        "multi_agent",
        "task_handling",
        "direct_messages",
        "milestones",
        "mac_booking",
        "referral",
        "start_net_free",
        "task_glance",
        "vm_classes",
        "device_capacity_charts",
        "pulls_stale_by_person",
        "auto_fix_conflicts",
        "coordinator_base_merge",
        "start_device_capacity",
        "urgency_quota_pause",
        "coordinator_review_carry",
        "coordinator_review1_scope",
        "coordinator_check_triage",
        "coordinator_light_on_push",
        "open_pull_guard",
        "pull_page_link",
        "pull_supervision",
        "tests_in_run_vm",
        "work_vm_one_core",
        "work_vm_one_core_all",
        "merge_requests",
        "merge_executor",
        "hub_pr_orchestration",
        "hub_pr_merge_handoff",
        "hub_pr_live",
        "merge_criteria_hub",
        "step_confirmation",
        "run_vm_lifetime",
        "test_run_files",
        "warm_vm_pool",
        "org_subscriptions",
        "fleet_device_hardware",
        "head_read_installation",
        "admin_private_accesses",
        "pulls_one_page",
        "e93_agent_db_authority",
        "pull_decision_read",
        "pulls_age_filter",
        "github_delivery_ledger",
        "placement_free_figure",
        "child_anywhere",
        "coordinator_default",
        "vm_launcher",
        "placed_test_runs",
        "ci_check_anywhere",
        "work_vm_anywhere",
        "github_hook_kinds",
        "github_write_echo",
        "github_delivery_redelivery",
        "github_mirror",
        "pr_outcomes_compare",
        "hub_pull_facts",
        "rounds_from_hub",
        "pull_records",
        "pull_records_local_ci",
        "task_todos",
        "finding_classes",
        "records_decide",
        "pull_records_closing",
        "pull_records_notice",
        "pull_records_release",
        "pull_records_visual_review",
        "pull_records_all_repositories",
        "pull_records_outside_hub",
        "work_through",
        "github_mirror_checks_model",
        "ci_start_action",
        "github_owner_map",
        "guest_hub_link",
        "release_canary",
        "hub_self_merge",
        "pr_outcomes_book",
        "central_images",
        "hub_leads_pulls",
        "org_kas",
        "org_program_subscriptions",
    )
    assert features.HUB_SELF_MERGE == "hub_self_merge"
    assert features.HUB_SELF_MERGE not in features.KIND_FEATURES.values()
    assert features.HUB_LEADS_PULLS == "hub_leads_pulls"
    assert features.HUB_LEADS_PULLS not in features.KIND_FEATURES.values()
    assert features.RELEASE_CANARY == "release_canary"
    assert features.RELEASE_CANARY not in features.KIND_FEATURES.values()
    assert features.GITHUB_OWNER_MAP == "github_owner_map"
    assert features.GITHUB_OWNER_MAP not in features.KIND_FEATURES.values()
    assert features.DEVICE_RETIREMENT not in features.KIND_FEATURES.values()
    assert features.HUB_PULL_FACTS == "hub_pull_facts"
    assert features.HUB_PULL_FACTS not in features.KIND_FEATURES.values()
    assert features.WORK_THROUGH == "work_through"
    assert features.WORK_THROUGH not in features.KIND_FEATURES.values()
    assert features.GUEST_HUB_LINK == "guest_hub_link"
    assert features.GUEST_HUB_LINK not in features.KIND_FEATURES.values()
    assert features.ORG_KAS == "org_kas"
    assert features.ORG_KAS not in features.KIND_FEATURES.values()
    assert features.ORG_PROGRAM_SUBSCRIPTIONS == "org_program_subscriptions"
    assert features.ORG_PROGRAM_SUBSCRIPTIONS not in features.KIND_FEATURES.values()
    assert features.PR_OUTCOMES_COMPARE == "pr_outcomes_compare"
    assert features.PR_OUTCOMES_COMPARE not in features.KIND_FEATURES.values()
    assert features.PR_OUTCOMES_BOOK == "pr_outcomes_book"
    assert features.PR_OUTCOMES_BOOK not in features.KIND_FEATURES.values()
    assert features.ROUNDS_FROM_HUB == "rounds_from_hub"
    assert features.ROUNDS_FROM_HUB not in features.KIND_FEATURES.values()
    assert features.CENTRAL_IMAGES == "central_images"
    assert features.CENTRAL_IMAGES not in features.KIND_FEATURES.values()
    assert features.WORK_VM_ANYWHERE == "work_vm_anywhere"
    assert features.WORK_VM_ANYWHERE not in features.KIND_FEATURES.values()
    assert features.PULLS_STALE_BY_PERSON == "pulls_stale_by_person"
    assert features.PULLS_STALE_BY_PERSON not in features.KIND_FEATURES.values()
    assert features.VM_CLASSES == "vm_classes"
    assert features.VM_CLASSES not in features.KIND_FEATURES.values()
    assert features.DEVICE_CAPACITY_CHARTS == "device_capacity_charts"
    assert features.DEVICE_CAPACITY_CHARTS not in features.KIND_FEATURES.values()
    assert features.START_DEVICE_CAPACITY == "start_device_capacity"
    assert features.START_DEVICE_CAPACITY not in features.KIND_FEATURES.values()
    assert features.DIRECT_MESSAGES == "direct_messages"
    assert features.DIRECT_MESSAGES not in features.KIND_FEATURES.values()
    assert features.URGENCY_QUOTA_PAUSE == "urgency_quota_pause"
    assert features.URGENCY_QUOTA_PAUSE not in features.KIND_FEATURES.values()
    assert features.COORDINATOR_BASE_MERGE == "coordinator_base_merge"
    assert features.COORDINATOR_BASE_MERGE not in features.KIND_FEATURES.values()
    assert features.COORDINATOR_REVIEW_CARRY == "coordinator_review_carry"
    assert features.COORDINATOR_REVIEW_CARRY not in features.KIND_FEATURES.values()
    assert features.COORDINATOR_REVIEW1_SCOPE == "coordinator_review1_scope"
    assert features.COORDINATOR_REVIEW1_SCOPE not in features.KIND_FEATURES.values()
    assert features.COORDINATOR_CHECK_TRIAGE == "coordinator_check_triage"
    assert features.COORDINATOR_CHECK_TRIAGE not in features.KIND_FEATURES.values()
    assert features.COORDINATOR_LIGHT_ON_PUSH == "coordinator_light_on_push"
    assert features.COORDINATOR_LIGHT_ON_PUSH not in features.KIND_FEATURES.values()
    assert features.OPEN_PULL_GUARD == "open_pull_guard"
    assert features.OPEN_PULL_GUARD not in features.KIND_FEATURES.values()
    assert features.PULL_SUPERVISION == "pull_supervision"
    assert features.PULL_SUPERVISION not in features.KIND_FEATURES.values()
    assert features.PULL_PAGE_LINK == "pull_page_link"
    assert features.PULL_PAGE_LINK not in features.KIND_FEATURES.values()
    assert features.TESTS_IN_RUN_VM == "tests_in_run_vm"
    assert features.TESTS_IN_RUN_VM not in features.KIND_FEATURES.values()
    assert features.WORK_VM_ONE_CORE == "work_vm_one_core"
    assert features.WORK_VM_ONE_CORE not in features.KIND_FEATURES.values()
    assert features.WORK_VM_ONE_CORE_ALL == "work_vm_one_core_all"
    assert features.WORK_VM_ONE_CORE_ALL not in features.KIND_FEATURES.values()
    assert features.RUN_VM_LIFETIME == "run_vm_lifetime"
    assert features.RUN_VM_LIFETIME not in features.KIND_FEATURES.values()
    assert features.TEST_RUN_FILES == "test_run_files"
    assert features.TEST_RUN_FILES not in features.KIND_FEATURES.values()
    assert (features.MERGE_REQUESTS, features.MERGE_EXECUTOR) == ("merge_requests", "merge_executor")
    assert features.MERGE_EXECUTOR not in features.KIND_FEATURES.values()
    assert features.HUB_PR_ORCHESTRATION == "hub_pr_orchestration"
    assert features.HUB_PR_ORCHESTRATION not in features.KIND_FEATURES.values()
    assert features.HUB_PR_MERGE_HANDOFF == "hub_pr_merge_handoff"
    assert features.HUB_PR_MERGE_HANDOFF not in features.KIND_FEATURES.values()
    assert features.HUB_PR_LIVE == "hub_pr_live"
    assert features.HUB_PR_LIVE not in features.KIND_FEATURES.values()
    assert features.MERGE_CRITERIA_HUB == "merge_criteria_hub"
    assert features.MERGE_CRITERIA_HUB not in features.KIND_FEATURES.values()
    assert features.E93_AGENT_DB_AUTHORITY == "e93_agent_db_authority"
    assert features.E93_AGENT_DB_AUTHORITY not in features.KIND_FEATURES.values()
    assert features.PULL_DECISION_READ == "pull_decision_read"
    assert features.PULL_DECISION_READ not in features.KIND_FEATURES.values()
    assert features.GITHUB_DELIVERY_LEDGER == "github_delivery_ledger"
    assert features.GITHUB_DELIVERY_LEDGER not in features.KIND_FEATURES.values()
    assert features.GITHUB_HOOK_KINDS == "github_hook_kinds"
    assert features.GITHUB_HOOK_KINDS not in features.KIND_FEATURES.values()
    assert features.GITHUB_WRITE_ECHO == "github_write_echo"
    assert features.GITHUB_WRITE_ECHO not in features.KIND_FEATURES.values()
    assert features.GITHUB_DELIVERY_REDELIVERY == "github_delivery_redelivery"
    assert features.GITHUB_DELIVERY_REDELIVERY not in features.KIND_FEATURES.values()
    assert (features.STEP_CONFIRMATION, features.STEP_CONFIRMATION in features.KIND_FEATURES.values()) == (
        "step_confirmation",
        False,
    )
    assert features.WARM_VM_POOL == "warm_vm_pool"
    assert features.WARM_VM_POOL not in features.KIND_FEATURES.values()
    assert features.ORG_SUBSCRIPTIONS == "org_subscriptions"
    assert features.ORG_SUBSCRIPTIONS not in features.KIND_FEATURES.values()
    assert features.COORDINATOR_DEFAULT == "coordinator_default"
    assert features.COORDINATOR_DEFAULT not in features.KIND_FEATURES.values()
    assert features.VM_LAUNCHER == "vm_launcher"
    assert features.VM_LAUNCHER not in features.KIND_FEATURES.values()
    assert features.PLACED_TEST_RUNS == "placed_test_runs"
    assert features.PLACED_TEST_RUNS not in features.KIND_FEATURES.values()


def test_the_admin_private_accesses_feature_names_no_sealed_event_kind() -> None:
    """ADR-1907: an admin's private organization uses the accesses of the organizations its owner is an admin of
    behind a switch of its own; it names no sealed event kind and no route."""
    assert features.ADMIN_PRIVATE_ACCESSES == "admin_private_accesses"
    assert features.ADMIN_PRIVATE_ACCESSES in features.FEATURES
    assert features.ADMIN_PRIVATE_ACCESSES not in features.KIND_FEATURES.values()


def test_the_fleet_hardware_is_a_feature_without_a_kind() -> None:
    """contracts/changes/FLEET-HARDWARE.md: the real RAM and disk of the fleet table is a switch of its own; it names no
    sealed event kind and the hub only publishes it."""
    assert features.FLEET_DEVICE_HARDWARE == "fleet_device_hardware"
    assert features.FLEET_DEVICE_HARDWARE in features.FEATURES
    assert features.FLEET_DEVICE_HARDWARE not in features.KIND_FEATURES.values()


def test_the_age_filter_feature_names_no_sealed_event_kind() -> None:
    """ADR-1516 section 11: the age filter of the one page "Pull Requests" is a feature of its own; it names no sealed
    event kind."""
    assert features.PULLS_AGE_FILTER == "pulls_age_filter"
    assert features.PULLS_AGE_FILTER in features.FEATURES
    assert features.PULLS_AGE_FILTER not in features.KIND_FEATURES.values()


def test_a_ci_check_anywhere_is_a_feature_without_an_event_kind() -> None:
    """ML-20: the placement of a CI check on another device with room is a switch of its own; it names no sealed event
    kind."""
    assert features.CI_CHECK_ANYWHERE == "ci_check_anywhere"
    assert features.CI_CHECK_ANYWHERE in features.FEATURES
    assert features.CI_CHECK_ANYWHERE not in features.KIND_FEATURES.values()


def test_the_github_mirror_feature_names_no_sealed_event_kind() -> None:
    """ADR-2032 package S3: the mirror of GitHub's pull request facts is a feature of its own; it names no sealed event
    kind and no route."""
    assert features.GITHUB_MIRROR == "github_mirror"
    assert features.GITHUB_MIRROR in features.FEATURES
    assert features.GITHUB_MIRROR not in features.KIND_FEATURES.values()


def test_the_checks_model_of_the_mirror_is_a_feature_of_its_own() -> None:
    """ADR-2032 package S4: the mirror's check runs, statuses and workflow runs are a feature of their own beside
    `github_mirror`; it names no sealed event kind and no route."""
    assert features.GITHUB_MIRROR_CHECKS_MODEL == "github_mirror_checks_model"
    assert features.GITHUB_MIRROR_CHECKS_MODEL in features.FEATURES
    assert features.GITHUB_MIRROR_CHECKS_MODEL not in features.KIND_FEATURES.values()


def test_the_pull_record_features_name_only_the_sealed_kind_of_a_to_do() -> None:
    """docs/platform/pull-request-records.md: the switches of the records exist - the four of the first steps, the
    start of the kinds `closing` and `notice` (#2350), of the kind `release` (#2351) and of the kind `visual_review`
    (#2353) -, each a feature of its own, and a hub built without the file has them off like every feature. The one
    sealed event kind among them is `task.todo`, the text of a person's to-do, behind `task_todos` ("How the to-do list
    is built"; #2291); every other switch of the records names none."""
    found = (
        features.PULL_RECORDS,
        features.TASK_TODOS,
        features.FINDING_CLASSES,
        features.RECORDS_DECIDE,
        features.PULL_RECORDS_CLOSING,
        features.PULL_RECORDS_NOTICE,
        features.PULL_RECORDS_RELEASE,
        features.PULL_RECORDS_VISUAL_REVIEW,
    )
    assert found == (
        "pull_records",
        "task_todos",
        "finding_classes",
        "records_decide",
        "pull_records_closing",
        "pull_records_notice",
        "pull_records_release",
        "pull_records_visual_review",
    )
    assert set(found) <= set(features.FEATURES)
    kinds = {kind: name for kind, name in features.KIND_FEATURES.items() if name in found}
    assert kinds == {"task.todo": features.TASK_TODOS}
    assert not any(features.OFF.enabled(name) for name in found)


def test_the_head_read_installation_is_a_feature_without_an_event_kind() -> None:
    """ADR-1778 section 9: the head read installation is a known feature and names no sealed event kind."""
    assert features.HEAD_READ_INSTALLATION == "head_read_installation"
    assert features.HEAD_READ_INSTALLATION not in features.KIND_FEATURES.values()


def test_the_one_page_feature_names_no_sealed_event_kind() -> None:
    """ADR-1516 section 9: the one page "Pull Requests" is a feature of its own; it names no sealed event kind."""
    assert features.PULLS_ONE_PAGE == "pulls_one_page"
    assert features.PULLS_ONE_PAGE not in features.KIND_FEATURES.values()


def test_auto_fix_conflicts_is_a_feature_with_its_sealed_event_kind() -> None:
    """ADR-1088 section 1: auto-fix of conflicts is a feature of the hub, and its sealed event kind
    `pr.fix_instruction` is off wherever the feature is off; which environments switch it on is no test's business."""
    assert features.AUTO_FIX_CONFLICTS == "auto_fix_conflicts"
    assert features.KIND_FEATURES["pr.fix_instruction"] == features.AUTO_FIX_CONFLICTS
    assert features.Switches("prd").off_kinds() >= {"pr.fix_instruction"}


def test_the_referral_feature_names_no_sealed_event_kind() -> None:
    """ADR-1104 section 7: the referral credit is a feature of its own; it names no sealed event kind."""
    assert features.REFERRAL == "referral"
    assert features.REFERRAL in features.FEATURES
    assert features.REFERRAL not in features.KIND_FEATURES.values()


def test_the_start_net_free_feature_is_only_published() -> None:
    """START-NET-FREE: the start page's switch names no sealed event kind, and a hub publishes it on and off by the
    file like every other feature (`GET /v1/config` reads `published`)."""
    assert features.START_NET_FREE == "start_net_free"
    assert features.START_NET_FREE in features.FEATURES
    assert features.START_NET_FREE not in features.KIND_FEATURES.values()
    alone = features.parse(changed(("features", "start_net_free", "environments", "prd"), True)).of("prd")
    assert alone == Switches("prd", frozenset({"start_net_free"}))
    assert alone.enabled(features.START_NET_FREE)
    assert alone.published() == {**PUBLISHED_OFF, "start_net_free": True}
    assert alone.off_kinds() == frozenset(features.KIND_FEATURES)
    without = features.parse(changed(("features", "start_net_free", "environments", "dev"), False)).of("dev")
    assert not without.enabled(features.START_NET_FREE)
    assert without.published() == {**PUBLISHED_ON, "start_net_free": False}
    assert without.off_kinds() == frozenset()


def test_switches_of_an_environment() -> None:
    found = features.parse(FILE)
    on, off = found.of("dev"), found.of("prd")
    assert (on.environment, on.on) == ("dev", ALL)
    assert (off.environment, off.on) == ("prd", frozenset())
    assert on.published() == PUBLISHED_ON
    assert off.published() == PUBLISHED_OFF
    assert not on.enabled("unknown")
    assert features.OFF.published() == PUBLISHED_OFF
    one = features.parse(changed(("features", "device_retirement", "environments", "dev"), False)).of("dev")
    assert one.published() == {**PUBLISHED_ON, "device_retirement": False}
    with pytest.raises(FeaturesInvalid, match="'qa' is no environment"):
        found.of("qa")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "features file must be an object"),
        (changed(("more",), 1), "features file has unknown keys: more"),
        (changed(("schema",), drop=True), "features file misses keys: schema"),
        (changed(("schema",), "features/v2"), "schema must be features/v1"),
        (changed(("features",), []), "features must be an object"),
        (
            changed(("features",), {}),
            "features misses keys: admin_private_accesses, ai_value, auto_fix_conflicts, central_images,"
            " child_anywhere,"
            " ci_check_anywhere, ci_start_action, coordinator_base_merge, coordinator_check_triage,"
            " coordinator_default, coordinator_light_on_push, coordinator_review1_scope, coordinator_review_carry,"
            " cost_monitoring,"
            " device_capacity_charts, device_retirement, direct_messages, e93_agent_db_authority,"
            " finding_classes,"
            " fleet_device_hardware, github_delivery_ledger, github_delivery_redelivery, github_hook_kinds,"
            " github_mirror, github_mirror_checks_model, github_owner_map, github_write_echo,"
            " guest_hub_link, head_read_installation, hub_leads_pulls, hub_pr_live,"
            " hub_pr_merge_handoff,"
            " hub_pr_orchestration, hub_pull_facts, hub_self_merge, mac_booking,"
            " merge_criteria_hub, merge_executor, merge_requests, milestones, multi_agent, open_pull_guard,"
            " org_kas,"
            " org_program_subscriptions,"
            " org_subscriptions, placed_test_runs, placement_free_figure, pr_outcomes_book, pr_outcomes_compare,"
            " pull_decision_read, pull_page_link, pull_records, pull_records_all_repositories, pull_records_closing,"
            " pull_records_local_ci, pull_records_notice, pull_records_outside_hub, pull_records_release,"
            " pull_records_visual_review,"
            " pull_supervision,"
            " pulls_age_filter, pulls_one_page, pulls_stale_by_person, records_decide, referral,"
            " release_canary, repo_overview,"
            " rounds_from_hub, run_vm_lifetime,"
            " start_device_capacity, start_net_free, step_confirmation, task_glance, task_handling, task_todos,"
            " test_run_files, tests_in_run_vm,"
            " urgency_quota_pause, vm_classes, vm_launcher, warm_vm_pool, work_management, work_through,"
            " work_vm_anywhere, work_vm_one_core,"
            " work_vm_one_core_all, workspace_usage",
        ),
        (changed(("features", "warm_vm_pool"), drop=True), "features misses keys: warm_vm_pool"),
        (changed(("features", "fleet_device_hardware"), drop=True), "features misses keys: fleet_device_hardware"),
        (changed(("features", "ai_value"), drop=True), "features misses keys: ai_value"),
        (changed(("features", "start_device_capacity"), drop=True), "features misses keys: start_device_capacity"),
        (changed(("features", "device_capacity_charts"), drop=True), "features misses keys: device_capacity_charts"),
        (changed(("features", "pulls_stale_by_person"), drop=True), "features misses keys: pulls_stale_by_person"),
        (changed(("features", "direct_messages"), drop=True), "features misses keys: direct_messages"),
        (changed(("features", "start_net_free"), drop=True), "features misses keys: start_net_free"),
        (
            changed(("features", "start_net_free", "environments", "stg"), "on"),
            "features.start_net_free.environments.stg must be true or false",
        ),
        (changed(("features", "vm_classes"), drop=True), "features misses keys: vm_classes"),
        (changed(("features", "mac_booking"), drop=True), "features misses keys: mac_booking"),
        (changed(("features", "referral"), drop=True), "features misses keys: referral"),
        (changed(("features", "urgency_quota_pause"), drop=True), "features misses keys: urgency_quota_pause"),
        (
            changed(("features", "coordinator_review_carry"), drop=True),
            "features misses keys: coordinator_review_carry",
        ),
        (
            changed(("features", "coordinator_review1_scope"), drop=True),
            "features misses keys: coordinator_review1_scope",
        ),
        (changed(("features", "auto_fix_conflicts"), drop=True), "features misses keys: auto_fix_conflicts"),
        (
            changed(("features", "coordinator_base_merge"), drop=True),
            "features misses keys: coordinator_base_merge",
        ),
        (
            changed(("features", "coordinator_check_triage"), drop=True),
            "features misses keys: coordinator_check_triage",
        ),
        (
            changed(("features", "coordinator_light_on_push"), drop=True),
            "features misses keys: coordinator_light_on_push",
        ),
        (changed(("features", "milestones"), drop=True), "features misses keys: milestones"),
        (changed(("features", "device_retirement"), drop=True), "features misses keys: device_retirement"),
        (changed(("features", "repo_overview"), drop=True), "features misses keys: repo_overview"),
        (changed(("features", "workspace_usage"), drop=True), "features misses keys: workspace_usage"),
        (changed(("features", "cost_monitoring"), drop=True), "features misses keys: cost_monitoring"),
        (changed(("features", "multi_agent"), drop=True), "features misses keys: multi_agent"),
        (changed(("features", "task_handling"), drop=True), "features misses keys: task_handling"),
        (changed(("features", "other"), {}), "features has unknown keys: other"),
        (changed(("features", "work_management"), True), "features.work_management must be an object"),
        (changed(("features", "work_management", "orgs"), []), "features.work_management has unknown keys: orgs"),
        (
            changed(("features", "work_management", "environments"), [True]),
            "features.work_management.environments must be an object",
        ),
        (
            changed(("features", "work_management", "environments", "local"), drop=True),
            "features.work_management.environments misses keys: local",
        ),
        (
            changed(("features", "work_management", "environments", "qa"), True),
            "features.work_management.environments has unknown keys: qa",
        ),
        (
            changed(("features", "work_management", "environments", "stg"), 0),
            "features.work_management.environments.stg must be true or false",
        ),
        (
            changed(("features", "work_management", "environments", "dev"), "true"),
            "features.work_management.environments.dev must be true or false",
        ),
    ],
)
def test_a_file_out_of_form_is_refused(data: object, message: str) -> None:
    with pytest.raises(FeaturesInvalid) as error:
        features.parse(data)
    assert str(error.value) == message


def test_load_reads_the_file_and_refuses_what_it_cannot_read(tmp_path: Path) -> None:
    path = tmp_path / "features.json"
    with pytest.raises(FeaturesInvalid, match="features file unreadable: FileNotFoundError"):
        features.load(path)
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(FeaturesInvalid, match="features file unreadable: UnicodeDecodeError"):
        features.load(path)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(FeaturesInvalid, match="features file is no JSON"):
        features.load(path)
    path.write_text(json.dumps(changed(("features", "work_management", "environments", "prd"), True)), "utf-8")
    assert features.load(path).of("prd").enabled("work_management")
    assert not features.load(path).of("prd").enabled("workspace_usage")
    assert not features.load(path).of("prd").enabled("cost_monitoring")
    assert features.switches("https://agent.example.org", path) == Switches("prd", frozenset({"work_management"}))
    assert not features.load(path).of("prd").enabled("multi_agent")
    path.write_text(json.dumps(changed(("features", "repo_overview", "environments", "stg"), True)), "utf-8")
    assert features.switches("https://stg-agent.example.org", path) == Switches("stg", frozenset({"repo_overview"}))
    path.write_text(json.dumps(changed(("features", "work_management", "environments", "prd"), True)), "utf-8")
    assert features.switches("https://dev-agent.example.org", path) == Switches("dev", ALL)
    assert features.switches("https://stg-agent.example.org", path) == Switches("stg")


# ------------------------------------------------------------------------------------------------- the environment


@pytest.mark.parametrize("case", HOSTS, ids=[case["name"] for case in HOSTS])
def test_the_environment_of_a_hub_comes_from_its_public_host(case: dict[str, Any]) -> None:
    """`contracts/vectors/environment/hosts.json`: outside the three environments (null there) the hub is `local`."""
    assert features.environment_of(case["url"]) == (case["environment"] or "local")


def test_the_vectors_name_every_environment() -> None:
    assert {case["environment"] for case in HOSTS} == {"dev", "stg", "prd", None}
    assert len({case["name"] for case in HOSTS}) == len(HOSTS)


# ------------------------------------------------------------------------------------------------- the configuration


def test_the_configuration_reads_the_switches_of_its_environment(tmp_path: Path) -> None:
    path = tmp_path / "features.json"
    path.write_text(json.dumps(FILE), "utf-8")
    assert load_config(hub_environ(), features_path=path).features == Switches("local", ALL)
    for url, expected in (
        ("https://dev-agent.example.org", Switches("dev", ALL)),
        ("https://stg-agent.example.org", Switches("stg")),
        ("https://agent.example.org", Switches("prd")),
    ):
        assert load_config(hub_environ(AGENT_HUB_PUBLIC_URL=url), features_path=path).features == expected
    # the file is the switch: another file, another answer for the same host
    path.write_text(json.dumps(changed(("features", "work_management", "environments", "local"), False)), "utf-8")
    assert load_config(hub_environ(), features_path=path).features == Switches(
        "local",
        frozenset(
            {
                "device_retirement",
                "repo_overview",
                "workspace_usage",
                "cost_monitoring",
                "ai_value",
                "multi_agent",
                "task_handling",
                "direct_messages",
                "milestones",
                "mac_booking",
                "referral",
                "start_net_free",
                "task_glance",
                "vm_classes",
                "device_capacity_charts",
                "pulls_stale_by_person",
                "auto_fix_conflicts",
                "coordinator_base_merge",
                "start_device_capacity",
                "urgency_quota_pause",
                "coordinator_review_carry",
                "coordinator_review1_scope",
                "coordinator_check_triage",
                "coordinator_light_on_push",
                "open_pull_guard",
                "pull_page_link",
                "pull_supervision",
                "tests_in_run_vm",
                "work_vm_one_core",
                "work_vm_one_core_all",
                "merge_requests",
                "merge_executor",
                "hub_pr_orchestration",
                "hub_pr_merge_handoff",
                "hub_pr_live",
                "merge_criteria_hub",
                "step_confirmation",
                "run_vm_lifetime",
                "test_run_files",
                "warm_vm_pool",
                "org_subscriptions",
                "fleet_device_hardware",
                "head_read_installation",
                "admin_private_accesses",
                "pulls_one_page",
                "e93_agent_db_authority",
                "pull_decision_read",
                "pulls_age_filter",
                "github_delivery_ledger",
                "placement_free_figure",
                "child_anywhere",
                "coordinator_default",
                "vm_launcher",
                "placed_test_runs",
                "ci_check_anywhere",
                "work_vm_anywhere",
                "github_hook_kinds",
                "github_write_echo",
                "github_delivery_redelivery",
                "github_mirror",
                "pr_outcomes_compare",
                "hub_pull_facts",
                "rounds_from_hub",
                "pull_records",
                "pull_records_local_ci",
                "task_todos",
                "finding_classes",
                "records_decide",
                "pull_records_closing",
                "pull_records_notice",
                "pull_records_release",
                "pull_records_visual_review",
                "pull_records_all_repositories",
                "pull_records_outside_hub",
                "work_through",
                "github_mirror_checks_model",
                "ci_start_action",
                "github_owner_map",
                "guest_hub_link",
                "release_canary",
                "hub_self_merge",
                "pr_outcomes_book",
                "central_images",
                "hub_leads_pulls",
                "org_kas",
                "org_program_subscriptions",
            }
        ),
    )


def test_a_test_hub_reads_the_test_file_instead_of_the_shipped_one(test_feature_file: Path, tmp_path: Path) -> None:
    """`tests/platform/feature_switches.py`: a configuration that would read the shipped file reads the file of the
    test session, so the shipped value of a switch reaches no test; a file a test names itself stays its own."""
    assert json.loads(test_feature_file.read_text(encoding="utf-8")) == FILE
    assert load_config(hub_environ()).features == Switches("local", ALL)
    assert load_config(hub_environ(AGENT_HUB_PUBLIC_URL="https://stg-agent.example.org")).features == Switches("stg")
    assert features.switches("https://agent.example.org") == Switches("prd")
    own = tmp_path / "features.json"
    own.write_text(json.dumps(changed(("features", "milestones", "environments", "prd"), True)), "utf-8")
    assert features.switches("https://agent.example.org", own) == Switches("prd", frozenset({"milestones"}))
    assert feature_switches.all_off("https://dev-agent.example.org") == Switches("stg")


def test_a_feature_file_out_of_form_stops_the_start(tmp_path: Path) -> None:
    path = tmp_path / "features.json"
    path.write_text(json.dumps(changed(("schema",), "x")), encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load_config(hub_environ(), features_path=path)
    assert str(error.value) == "features.json: schema must be features/v1"
    with pytest.raises(ConfigError, match=r"missing\.json: features file unreadable: FileNotFoundError"):
        load_config(hub_environ(), features_path=tmp_path / "missing.json")


def test_a_configuration_built_without_the_file_has_every_feature_off(hub_config: HubConfig) -> None:
    fields = {name: getattr(hub_config, name) for name in ("public", "database", "signing_key", "hub_key_id")}
    built = HubConfig(
        **fields,
        platform_root_key=hub_config.platform_root_key,
        bind_host=hub_config.bind_host,
        bind_port=hub_config.bind_port,
        static_dir=hub_config.static_dir,
        device_online_seconds=hub_config.device_online_seconds,
        platform_budget_usd_per_org_day=None,
        model_catalog=hub_config.model_catalog,
    )
    assert built.features is features.OFF
    assert not built.features.enabled(features.WORK_MANAGEMENT)
    assert not built.features.enabled(features.TASK_HANDLING)


# ------------------------------------------------------------------------------------------------- GET /v1/config


def test_config_publishes_the_switches(hub: HubHarness) -> None:
    """A client reads the switch from the hub and holds none of its own (ADR-906 section 11)."""
    assert hub.anon.get("/v1/config").json()["features"] == PUBLISHED_ON


@hub_switched_off
def test_config_publishes_a_switched_off_feature(hub: HubHarness) -> None:
    assert hub.config.features is SWITCHED_OFF
    assert hub.anon.get("/v1/config").json()["features"] == PUBLISHED_OFF


# ------------------------------------------------------------------------------------ the routes of a feature

router = HubRouter()
CALLS: list[str] = []


@router.get("/v1/test/work", auth="anon", right="anon", feature=features.WORK_MANAGEMENT)
async def work() -> dict[str, Any]:
    CALLS.append("get")
    return {"work": True}


@router.put("/v1/test/work/{item}", auth="browser", right="user", feature=features.WORK_MANAGEMENT)
async def put_work(item: str, body: dict[str, Any]) -> dict[str, Any]:
    CALLS.append("put")
    return {"item": item, **body}


@router.get("/v1/test/over/{item}", auth="anon", right="anon", feature=features.WORK_MANAGEMENT)
async def over_item(item: str) -> dict[str, Any]:
    """A route of the feature whose pattern also matches the path of the plain route registered after it."""
    CALLS.append("over")
    return {"item": item}


@router.get("/v1/test/over/fixed", auth="anon", right="anon")
async def over_fixed() -> dict[str, Any]:
    return {"fixed": True}


@router.get("/v1/test/plain", auth="anon", right="anon")
async def plain() -> dict[str, Any]:
    return {"plain": True}


@router.hub_websocket("/v1/test/work-ws", auth="anon", right="anon", feature=features.WORK_MANAGEMENT)
async def work_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    await websocket.send_json({"work": True})
    await websocket.close()


@pytest.fixture
def routed(hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock) -> Iterator[HubHarness]:
    CALLS.clear()
    yield from start_hub(hub_config, hub_pool, clock, routers=[("test", router)])


def test_a_route_of_a_feature_that_is_on_answers(routed: HubHarness) -> None:
    assert routed.anon.get("/v1/test/work").json() == {"work": True}
    assert routed.base.head("/v1/test/work").status_code == 200
    put = routed.browser().put("/v1/test/work/one", json={"n": 1})
    assert (put.status_code, put.json()) == (200, {"item": "one", "n": 1})
    with routed.base.websocket_connect("/v1/test/work-ws") as socket:
        assert socket.receive_json() == {"work": True}
    assert CALLS == ["get", "get", "put"]
    # the first route that matches answers: the feature's pattern comes before the plain route of the same path
    assert routed.anon.get("/v1/test/over/fixed").json() == {"item": "fixed"}
    assert routed.anon.get("/v1/test/over/other").json() == {"item": "other"}
    assert CALLS == ["get", "get", "put", "over", "over"]


@hub_switched_off
def test_a_route_of_a_switched_off_feature_is_not_found(routed: HubHarness) -> None:
    """Off, the hub has no such route for anybody: the answer of an unknown route, also to a signed request (whose
    answer is signed), to a write (nothing ran, no write is recorded) and to a socket; other routes answer."""
    # every request gets `404 not_found`, exactly the answer of the same request to a path no route ever had,
    # whatever its method and its query parameters, unsigned and signed
    browser = routed.browser()
    for client in (routed.anon, browser):
        for method, path, never, options in (
            ("GET", "/v1/test/work", "/v1/test/nothing", {}),
            ("GET", "/v1/test/work", "/v1/test/nothing", {"params": {"limit": "1"}}),
            ("GET", "/v1/test/work", "/v1/test/nothing", {"params": {"where": "x", "before": "y"}}),
            ("PUT", "/v1/test/work/one", "/v1/test/nothing/one", {"json": {"n": 1}}),
            ("PUT", "/v1/test/work/one", "/v1/test/nothing/one", {"json": {"n": 1}, "params": {"limit": "1"}}),
        ):
            response = client.request(method, path, **options)
            unknown = client.request(method, never, **options)
            assert (response.status_code, response.json()) == (404, {"error": "not_found"}), (method, options)
            assert (unknown.status_code, unknown.json()) == (404, {"error": "not_found"}), (method, options)
    assert routed.base.head("/v1/test/work").status_code == 404
    assert routed.base.head("/v1/test/work", params={"limit": "1"}).status_code == 404
    with pytest.raises(WebSocketDisconnect) as refused, routed.base.websocket_connect("/v1/test/work-ws?limit=1"):
        pass
    assert refused.value.code == POLICY_VIOLATION
    signed = browser.put("/v1/test/work/one", json={"n": 1})
    assert (signed.status_code, signed.json(), signed.extensions["hub_signature"]) == (
        404,
        {"error": "not_found"},
        True,
    )
    assert browser.get("/v1/test/work").extensions["hub_signature"] is True
    with pytest.raises(WebSocketDisconnect) as closed, routed.base.websocket_connect("/v1/test/work-ws"):
        pass
    assert closed.value.code == POLICY_VIOLATION
    assert CALLS == []
    assert routed.anon.get("/v1/test/plain").json() == {"plain": True}
    # off is "the route does not exist": a later route that matches the same path answers it, and a path only the
    # feature's pattern matched is not found
    assert routed.anon.get("/v1/test/over/fixed").json() == {"fixed": True}
    other = routed.anon.get("/v1/test/over/other")
    assert (other.status_code, other.json()) == (404, {"error": "not_found"})
    assert CALLS == []
    with routed.pool.connection() as connection:
        written = connection.execute("SELECT count(*) FROM hub.audit WHERE action LIKE 'request.%'").fetchone()
    assert written == (0,)


def test_only_a_route_that_serves_the_path_checks_its_query(routed: HubHarness) -> None:
    """03-api.md section 1: a query parameter a route does not declare is `400 request_invalid`; an API path that no
    API route serves is `404 not_found` whatever its query (only the catch-all of the web build matches it), and a
    path outside the API is the page's business."""
    browser = routed.browser()
    for client in (routed.anon, browser):
        served = client.get("/v1/test/plain", params={"limit": "1"})
        assert (served.status_code, served.json()) == (400, {"error": "request_invalid"})
        assert client.get("/v1/test/work", params={"limit": "1"}).status_code == 400  # on: the route is served
        for path in ("/v1/test/nothing", "/v1/nothing/at/all", "/v1/"):
            unknown = client.get(path, params={"limit": "1"})
            assert (unknown.status_code, unknown.json()) == (404, {"error": "not_found"}), path
    assert browser.get("/v1/test/nothing", params={"limit": "1"}).extensions["hub_signature"] is True
    # outside the API no parameter is checked: the same answer with and without one
    assert routed.anon.get("/nowhere", params={"x": "1"}).status_code == routed.anon.get("/nowhere").status_code
    with pytest.raises(WebSocketDisconnect) as refused, routed.base.websocket_connect("/v1/test/nothing?limit=1"):
        pass
    assert refused.value.code == POLICY_VIOLATION


def test_a_declaration_names_a_known_feature() -> None:
    spec = make_spec(
        "GET", "/v1/x", auth="anon", right="anon", read_resource=None, max_body=0, streaming=False, feature=None
    )
    assert spec.feature is None
    named = make_spec(
        "GET",
        "/v1/x",
        auth="anon",
        right="anon",
        read_resource=None,
        max_body=0,
        streaming=False,
        feature="work_management",
    )
    assert named.feature == "work_management"
    with pytest.raises(ValueError, match=r"GET /v1/x: feature must name a feature of agent_hub\.features"):
        make_spec(
            "GET", "/v1/x", auth="anon", right="anon", read_resource=None, max_body=0, streaming=False, feature="x"
        )
    with pytest.raises(ValueError, match="feature must name a feature"):
        HubRouter().hub_websocket("/v1/y", auth="anon", right="anon", feature="x")


def test_a_route_declares_the_query_parameters_of_a_feature() -> None:
    """`query_features` of a declaration: parameter name -> feature. While the feature is off the name is none of
    the route's (`off_parameters`), and `check_query` refuses it like any name the route does not have - by default
    for every feature (fail closed)."""

    def spec(found: Any) -> Any:
        return make_spec(
            "GET",
            "/v1/x",
            auth="anon",
            right="anon",
            read_resource=None,
            max_body=0,
            streaming=False,
            query_features=found,
        )

    assert dict(spec(None).query_features) == {}
    assert dict(spec({"q": "work_management"}).query_features) == {"q": "work_management"}
    for bad in ({"q": "x"}, {"": "work_management"}, {7: "work_management"}):
        with pytest.raises(ValueError, match="query_features must map parameter names to features"):
            spec(bad)
    gated = HubRouter()

    async def none() -> dict[str, Any]:
        return {}

    async def some(q: str | None = None, limit: str | None = None) -> dict[str, Any]:
        return {"q": q, "limit": limit}

    declared = {"q": features.WORK_MANAGEMENT}
    with pytest.raises(ValueError, match="query_features names a parameter the route does not have"):
        gated.get("/v1/test/none", auth="anon", right="anon", query_features=declared)(none)
    gated.get("/v1/test/some", auth="anon", right="anon", query_features=declared)(some)
    route = gated.routes[-1]
    on, off = Switches("dev", frozenset({"work_management"})), Switches("prd")
    assert (off_parameters(route, on), off_parameters(route, off)) == (frozenset(), frozenset({"q"}))
    undeclared = APIRouter()
    undeclared.add_api_route("/v1/test/undeclared", some)
    assert off_parameters(undeclared.routes[-1], off) == frozenset()

    def scope(query: bytes) -> dict[str, Any]:
        return {"type": "http", "path": "/v1/test/some", "query_string": query}

    check_query(route, scope(b"q=1&limit=2"), on)
    check_query(route, scope(b"limit=2"), off)
    check_query(route, scope(b"limit=2"))
    for switches in ((off,), ()):
        for query in (b"q=1", b"limit=2&q=", b"nope=1"):
            with pytest.raises(HubError) as refused:
                check_query(route, scope(query), *switches)
            assert (refused.value.code, refused.value.detail) == ("request_invalid", None)


def test_served_routes_leaves_out_the_routes_of_a_feature_that_is_off() -> None:
    """The app is built from the served routes: on, every route in its order; off, all but the routes of the feature
    (in their order); a route without a declaration is never left out here (`collect_routes` refuses it before)."""
    on, off = Switches("dev", frozenset({"work_management"})), Switches("prd")
    undeclared = APIRouter()
    undeclared.add_api_route("/v1/test/undeclared", plain)
    routes = [*router.routes, *undeclared.routes]
    paths = [str(getattr(route, "path", "")) for route in routes]
    assert paths == [
        "/v1/test/work",
        "/v1/test/work/{item}",
        "/v1/test/over/{item}",
        "/v1/test/over/fixed",
        "/v1/test/plain",
        "/v1/test/work-ws",
        "/v1/test/undeclared",
    ]
    assert served_routes(routes, on) == routes
    assert [str(getattr(route, "path", "")) for route in served_routes(routes, off)] == [
        "/v1/test/over/fixed",
        "/v1/test/plain",
        "/v1/test/undeclared",
    ]
    assert served_routes([], off) == []


@hub_switched_off
def test_a_switched_off_route_is_no_route_of_the_app(routed: HubHarness) -> None:
    served = {str(getattr(route, "path", "")) for route in routed.app.router.routes}
    assert "/v1/test/plain" in served
    assert not {"/v1/test/work", "/v1/test/work/{item}", "/v1/test/over/{item}", "/v1/test/work-ws"} & served
