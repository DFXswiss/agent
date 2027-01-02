"""Named formats of `contracts/common.json` (03-api.md section 1, 04-crypto.md sections 1 and 3)."""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import pytest
from jsonschema import ValidationError

from tests.platform.contracts.harness import ID_BASE, Contracts, StrictValidator

MAX_SAFE = 2**53 - 1


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def check(contracts: Contracts, name: str, value: Any) -> bool:
    validator = StrictValidator({"$ref": f"{ID_BASE}common.json#/$defs/{name}"}, registry=contracts.registry)
    try:
        validator.validate(value)
    except ValidationError:
        return False
    return True


CASES: list[tuple[str, object, bool]] = [
    # UUIDv7, lower-case text with dashes
    # the path parameters of a core pull request (ADR-1137 section 7)
    ("github_owner", "DFXswiss", True),
    ("github_owner", "a" * 39, True),
    ("github_owner", "-dfx", False),
    ("github_owner", "a" * 40, False),
    ("github_repo_name", "wallet-api", True),
    ("github_repo_name", ".github", True),
    ("github_repo_name", "a b", False),
    ("github_repo_name", "", False),
    ("pull_number", "1139", True),
    ("pull_number", "0", False),
    ("pull_number", "01", False),
    ("pull_number", "12345678901", False),
    # a head commit in a path (pull request records)
    ("git_sha", "a" * 40, True),
    ("git_sha", "0" * 64, True),
    ("git_sha", "A" * 40, False),
    ("git_sha", "a" * 39, False),
    ("git_sha", "a" * 41, False),
    ("uuid", "01936f0e-8a2b-7c3d-9e4f-0a1b2c3d4e5f", True),
    ("uuid", "01936f0e-8a2b-7c3d-af4f-0a1b2c3d4e5f", True),
    ("uuid", "01936f0e-8a2b-4c3d-9e4f-0a1b2c3d4e5f", False),
    ("uuid", "01936f0e-8a2b-7c3d-ce4f-0a1b2c3d4e5f", False),
    ("uuid", "01936F0E-8A2B-7C3D-9E4F-0A1B2C3D4E5F", False),
    ("uuid", "01936f0e8a2b7c3d9e4f0a1b2c3d4e5f", False),
    ("uuid", "", False),
    ("uuid_or_empty", "", True),
    ("uuid_or_empty", "01936f0e-8a2b-7c3d-9e4f-0a1b2c3d4e5f", True),
    ("uuid_or_empty", " ", False),
    # path parameter text of a context chunk index (KOR-33)
    ("q_index", "0", True),
    ("q_index", "999999", True),
    ("q_index", "1000000", False),
    ("q_index", "01", False),
    ("q_index", "-1", False),
    ("q_index", "", False),
    # times: UTC with milliseconds
    ("time", "2026-11-21T12:00:00.000Z", True),
    ("time", "2026-12-31T23:59:59.999Z", True),
    ("time", "2026-11-21T12:00:00Z", False),
    ("time", "2026-11-21T12:00:00.000000Z", False),
    ("time", "2026-11-21T12:00:00.000+00:00", False),
    ("time", "2026-11-21 12:00:00.000Z", False),
    ("time", "2026-13-01T00:00:00.000Z", False),
    ("time", "2026-11-21T24:00:00.000Z", False),
    ("time", "2026-11-21T12:00:00.000z", False),
    # canonical b64u without padding
    ("b64u", "", True),
    ("b64u", b64u(b"\xff"), True),
    ("b64u", b64u(b"\xff\xfe"), True),
    ("b64u", b64u(b"\xff\xfe\xfd"), True),
    ("b64u", b64u(bytes(range(256))), True),
    ("b64u", "_w", True),
    ("b64u", "_x", False),
    ("b64u", "AAB", False),
    ("b64u", "AAE", True),
    ("b64u", "A", False),
    ("b64u", "AA==", False),
    ("b64u", "AA+/", False),
    ("b64u", "AA A", False),
    ("b64u_12", b64u(bytes(12)), True),
    ("b64u_12", b64u(bytes(11)), False),
    ("b64u_16", b64u(bytes(16)), True),
    ("b64u_16", b64u(b"\xff" * 16), True),
    ("b64u_16", b64u(bytes(15)), False),
    ("b64u_16", b64u(bytes(17)), False),
    ("b64u_16", b64u(bytes(16))[:-1] + "B", False),
    ("b64u_32", b64u(b"\xff" * 32), True),
    ("b64u_32", b64u(bytes(32))[:-1] + "B", False),
    ("b64u_32", b64u(bytes(33)), False),
    # the target of a milestone (ADR-1049 section 3)
    ("milestone_day", "2026-12-31", True),
    ("milestone_day", "1900-01-01", True),
    ("milestone_day", "2999-12-31", True),
    ("milestone_day", "1899-12-31", False),
    ("milestone_day", "3000-01-01", False),
    ("milestone_day", "2026-13-01", False),
    ("milestone_day", "2026-12-31T00:00", False),
    ("milestone_time", "00:00", True),
    ("milestone_time", "23:59", True),
    ("milestone_time", "24:00", False),
    ("milestone_time", "9:30", False),
    ("milestone_time", "09:30:00", False),
    ("milestone_zone", "UTC", True),
    ("milestone_zone", "Europe/Zurich", True),
    ("milestone_zone", "America/Argentina/Buenos_Aires", True),
    ("milestone_zone", "Etc/GMT+5", True),
    ("milestone_zone", "localtime", False),
    ("milestone_zone", "EST", False),
    ("milestone_zone", "Europe/../etc", False),
    ("b64u_64", b64u(b"\xab" * 64), True),
    ("b64u_64", b64u(bytes(63)), False),
    ("b64u_65", b64u(b"\x04" + bytes(64)), True),
    ("b64u_65", b64u(bytes(64)), False),
    ("b64u_80", b64u(b"\x99" * 80), True),
    ("b64u_80", b64u(bytes(79)), False),
    ("invite_id", b64u(bytes(16)), True),
    ("invite_id", b64u(bytes(16)) + "=", False),
    ("recovery_id", b64u(b"\x01" * 16), True),
    ("credential_id", b64u(bytes(1)), True),
    ("credential_id", b64u(bytes(1023)), True),
    ("credential_id", b64u(bytes(1024)), False),
    ("credential_id", "", False),
    ("sha256_hex", "ab" * 32, True),
    ("sha256_hex", "AB" * 32, False),
    ("sha256_hex", "ab" * 31, False),
    # key IDs (03-api.md section 1)
    ("session_key_id", "session." + "0123456789abcdef" * 2, True),
    ("session_key_id", "session." + "0123456789ABCDEF" * 2, False),
    ("session_key_id", "device." + "0" * 32, False),
    ("device_key_id", "device." + "0" * 32, True),
    ("device_key_id", "device." + "0" * 31, False),
    ("hub_key_id", "hub-1", True),
    ("hub_key_id", "a" * 64, True),
    ("hub_key_id", "a" * 65, False),
    ("hub_key_id", "Hub_1", False),
    ("bundle_slot", "recovery", True),
    ("bundle_slot", "passkey:" + b64u(bytes(32)), True),
    ("bundle_slot", "passkey:", False),
    ("bundle_slot", "passkey:AB", False),
    ("bundle_slot", "passkey:AQ", True),
    ("bundle_slot", "passkey:AAAAA", False),
    ("bundle_slot", "passkey:" + b64u(bytes(1023)), True),
    ("bundle_slot", "passkey:" + b64u(bytes(1024)), False),
    ("bundle_slot", "other", False),
    ("vm_id", "vm-0a1b2c3d", True),
    ("vm_id", "vm-0A1B2C3D", False),
    # the sizes of the class tables (13-work-vm.md section 2, ADR-1085): M6 1, 2, 4, 8, 12 and M5 1, 2, 4, 8, 16
    # cores, no size name, no other value
    *(("vm_cpus", cpus, True) for cpus in (1, 2, 4, 8, 12, 16)),
    *(("vm_cpus", cpus, False) for cpus in (3, 5, 6, 7, 9, 10, 11, 13, 14, 15)),  # in no class table
    ("vm_cpus", 0, False),
    ("vm_cpus", 17, False),
    ("vm_cpus", "standard", False),
    ("vm_cpus", 4.5, False),
    ("vm_cpus", None, False),
    ("vm_class", "M6", True),
    ("vm_class", "M5", True),
    ("vm_class", "M3", True),  # the form of a class name only: which classes exist the catalogue says (ADR-1085 D16)
    ("vm_class", "m6", False),
    ("vm_class", "Mac mini M6", False),
    ("vm_class", "", False),
    ("vm_class", "6M", False),
    ("vm_class", "M" + "1" * 16, False),
    ("workvm_id", "wvm-0a1b2c3d", True),
    ("workvm_id", "vm-0a1b2c3d", False),
    ("error_code", "not_found", True),
    ("error_code", "Not_found", False),
    ("error_code", "", False),
    ("model_id", "deepseek/deepseek-v4.1-flash-1017", True),
    ("model_id", "claude-sonnet-4-5", True),
    ("model_id", "a b", False),
    ("version_text", "2.1.330", True),
    ("version_text", "", False),
    # integers
    ("seq", 0, True),
    ("seq", MAX_SAFE, True),
    ("seq", MAX_SAFE + 1, False),
    ("seq", -1, False),
    ("seq", True, False),
    ("seq", 1.0, False),
    ("positive", 0, False),
    ("positive", 1, True),
    # ADR-906 section 2: the number of a key, 1 to the one highest key number of every writer
    ("task_key_number", 1, True),
    ("task_key_number", 999999999, True),
    ("task_key_number", 0, False),
    ("task_key_number", 1000000000, False),
    ("task_key_number", 9007199254740991, False),
    # ADR-906 section 3: the WIP limit of a column and a board in a path (its ID or default-<topic ID>); the rank of a
    # task is hub-internal and has no contract
    ("board_wip", 1, True),
    ("board_wip", 9999, True),
    ("board_wip", 0, False),
    ("board_wip", 10000, False),
    ("board_ref", "01936f0e-8a2b-7c3d-9e4f-0a1b2c3d4e5f", True),
    ("board_ref", "default-01936f0e-8a2b-7c3d-9e4f-0a1b2c3d4e5f", True),
    ("board_ref", "default-", False),
    ("board_ref", "default-todo", False),
    # ADR-906 section 9: an estimate in seconds (the one bound of every writer) and the length of a work log
    # ADR-906 section 5: a start or due date (the years 1900 to 2999) and the reader's time zone
    ("work_day", "2026-12-24", True),
    ("work_day", "1900-01-01", True),
    ("work_day", "2999-12-31", True),
    ("work_day", "1899-12-31", False),
    ("work_day", "3000-01-01", False),
    ("work_day", "2026-13-01", False),
    ("work_day", "2026-12-24T00:00:00.000Z", False),
    ("work_day", 20261224, False),
    ("reader_tz", "UTC", True),
    ("reader_tz", "Europe/Zurich", True),
    ("reader_tz", "America/Argentina/Buenos_Aires", True),
    ("reader_tz", "Etc/GMT+2", True),
    ("reader_tz", "CET", False),
    ("reader_tz", "localtime", False),
    ("reader_tz", "Europe/", False),
    ("estimate_seconds", 0, True),
    ("estimate_seconds", 999999999, True),
    ("estimate_seconds", -1, False),
    ("estimate_seconds", 1000000000, False),
    ("estimate_seconds", 3600.5, False),
    ("work_seconds", 60, True),
    ("work_seconds", 604800, True),
    ("work_seconds", 59, False),
    ("work_seconds", 604801, False),
    ("work_seconds", 0, False),
    # ADR-906 section 4: story points (the one bound of every writer, whole numbers) and a UTC day of a sprint
    ("story_points", 0, True),
    ("story_points", 999, True),
    ("story_points", -1, False),
    ("story_points", 1000, False),
    ("story_points", 2.5, False),
    ("story_points", "3", False),
    ("sprint_day", "2026-12-14", True),
    ("sprint_day", "1900-01-01", True),
    ("sprint_day", "2999-12-31", True),
    ("sprint_day", "1899-12-31", False),
    ("sprint_day", "3000-01-01", False),
    ("sprint_day", "2026-13-01", False),
    ("sprint_day", "14.12.2026", False),
    # ADR-2813: the unique name of an organization: 2 to 40 characters, never the form of a UUID (of any version)
    ("org_unique_name", "dfx", True),
    ("org_unique_name", "a1", True),
    ("org_unique_name", "7-eleven", True),
    ("org_unique_name", "a--b", True),
    ("org_unique_name", "a" * 40, True),
    ("org_unique_name", "0123456789abcdef0123456789abcdef", True),
    ("org_unique_name", "01234567-89ab-cdef-0123-456789abcdef0", True),
    ("org_unique_name", "g1234567-89ab-cdef-0123-456789abcdef", True),
    ("org_unique_name", "01234567-89ab-cdef-0123-456789abcdef", False),
    ("org_unique_name", "01936f0e-8a2b-7c3d-9e4f-0a1b2c3d4e5f", False),
    ("org_unique_name", "00000000-0000-0000-0000-000000000000", False),
    ("org_unique_name", "", False),
    ("org_unique_name", "a", False),
    ("org_unique_name", "a" * 41, False),
    ("org_unique_name", "-dfx", False),
    ("org_unique_name", "dfx-", False),
    ("org_unique_name", "DFX", False),
    ("org_unique_name", "d_x", False),
    ("org_unique_name", "zürich", False),
    ("org_unique_name", "dfx\n", False),
    ("org_unique_name", 5, False),
    ("org_unique_name", None, False),
    # ADR-706: a counter of a Telegram bot (refused updates, blocked messages), the bound of its tables
    ("telegram_counter", 0, True),
    ("telegram_counter", 2147483647, True),
    ("telegram_counter", -1, False),
    ("telegram_counter", 2147483648, False),
    ("telegram_counter", 1.5, False),
    ("epoch", 1, True),
    ("epoch", 0, False),
    ("agent_profile_name", "review", True),
    ("agent_profile_name", "a-b_9", True),
    ("agent_profile_name", "Review", False),
    # ADR-098 section 1 (KOR-75)
    ("mode_name", "merge_lane", True),
    ("mode_name", "a38", True),
    ("mode_name", "A38", False),
    ("mode_name", "merge-lane", False),
    ("agent_profile_name", "9x", False),
    ("agent_gen", 1, True),
    ("agent_gen", 0, False),
    ("agent_gen", 2147483648, False),
    # query texts
    ("q_seq", "0", True),
    ("q_seq", "17", True),
    ("q_seq", "017", False),
    ("q_seq", "-1", False),
    ("q_seq", "", False),
    ("q_limit_log", "1000", True),
    ("q_limit_log", "1", True),
    ("q_limit_log", "0", False),
    ("q_limit_log", "1001", False),
    ("q_limit_list", "200", True),
    ("q_limit_list", "99", True),
    ("q_limit_list", "201", False),
    ("q_limit_attention", "1", True),
    ("q_limit_attention", "100", True),
    ("q_limit_attention", "0", False),
    ("q_limit_attention", "101", False),
    ("q_limit_attention", "050", False),
    ("attention_reason", "question", True),
    ("attention_reason", "model_access_missing", True),
    ("attention_reason", "Question", False),
    ("attention_reason", "", False),
    ("attention_reason", "a" * 65, False),
    ("q_before", "MDE5MzAwMDM", True),
    ("q_before", "a/b", False),
    ("q_epoch", "1", True),
    ("q_epoch", "0", False),
    ("next_before", None, True),
    ("next_after", None, True),
    ("next_after", 3, True),
    ("count", 0, True),
    ("count", -1, False),
    # an exact sum of counts has no maximum (contracts/changes/CACHE-LIFETIME.md)
    ("total", 0, True),
    ("total", 2**53, True),
    ("total", 2**63, True),
    ("total", 10**30, True),
    ("total", -1, False),
    ("total", 1.5, False),
    ("total", "1", False),
    # a figure of a device's load: whole percent of the whole device (ADR-819, contracts/changes/E-71.md)
    ("load_pct", 0, True),
    ("load_pct", 100, True),
    ("load_pct", 101, False),
    ("load_pct", -1, False),
    ("load_pct", 62.5, False),
    ("load_pct", "63", False),
    ("label_text", "macOS 27.2", True),
    ("label_text", "", False),
    ("label_text", "caf\u00e9", False),
    ("device_name_hint", "Mac Studio M5 Ultra", True),
    ("device_name_hint", "B\u00fcro " + "x" * 95, True),
    ("device_name_hint", "", False),
    ("device_name_hint", "x" * 101, False),
    # the host name of a platform device (ADR-3033): one label of 1-100 code points, no white space, dot or control
    ("device_host_name", "runner-07", True),
    ("device_host_name", "b\u00fcro-07", True),
    ("device_host_name", "x" * 100, True),
    ("device_host_name", "", False),
    ("device_host_name", "x" * 101, False),
    ("device_host_name", "runner-07.example.org", False),
    ("device_host_name", "runner 07", False),
    ("device_host_name", "runner\u00a007", False),
    ("device_host_name", "runner\u000707", False),
    # the reason of a device closed for new sessions (ADR-075 addendum 11): one line, not only spaces, 1-200
    ("placement_pause_reason", "Hardware maintenance", True),
    ("placement_pause_reason", "ä" * 200, True),
    ("placement_pause_reason", " maintenance ", True),
    ("placement_pause_reason", "maintenance\tFriday", False),
    ("placement_pause_reason", "", False),
    ("placement_pause_reason", "   ", False),
    ("placement_pause_reason", "x" * 201, False),
    ("placement_pause_reason", "a\nb", False),
    ("placement_pause_reason", "a\x7f", False),
    ("placement_pause_reason", 5, False),
    ("operation_type", "github.create_pull_request", True),
    ("operation_type", "task.set_title", True),
    ("operation_type", "github", False),
    ("operation_type", "GitHub.comment", False),
    ("bundle_ct", b64u(bytes(133)), True),
    ("bundle_ct", b64u(bytes(27)), False),
    ("bundle_ct", b64u(bytes(1025)), False),
    ("package_ct", b64u(bytes(400)), True),
    ("package_ct", b64u(bytes(64 * 1024 + 1)), False),
    ("community_wrap_text", b64u(bytes(80)), True),
    ("community_wrap_text", b64u(bytes(97)), False),
    ("community_wrap_text", "", False),
    # a wrap of a direct message's key: exactly enc 32 B, key 32 B, tag 16 B (ADR-1050 C2)
    ("direct_message_wrap", b64u(bytes(80)), True),
    ("direct_message_wrap", b64u(bytes(79)), False),
    ("direct_message_wrap", b64u(bytes(81)), False),
    ("empty", {}, True),
    ("empty", {"a": 1}, False),
    # the rules text of a level, no line opens a level heading (ADR-478 sections 2, 3 and 5)
    ("rules_text", "", True),
    ("rules_text", " \n\t", True),
    ("rules_text", "# Rules\n\n- Answer in German.\r\n# Level\n## Level 2\n # Level 3\n#Level 4", True),
    ("rules_text", "# Leve\n# Levels\n# L\n#\n# ", True),
    ("rules_text", "x" * 20000, True),
    ("rules_text", "x" * 20001, False),
    ("rules_text", "# Level 1", False),
    ("rules_text", "Intro\n# Level 2 - Rules of the organization", False),
    ("rules_text", "Intro\r# Level 3", False),
    ("rules_text", "Intro\r\n# Level ", False),
    ("rules_text", "a\x00b", False),
    ("rules_text", 5, False),
    ("rules_text_set", "Answer in German.", True),
    ("rules_text_set", "\n \r\n\t# Mine", True),
    ("rules_text_set", "  # Level 2 is quoted", True),
    ("rules_text_set", "\t\n#", True),
    ("rules_text_set", "", False),
    ("rules_text_set", " \n\t\r", False),
    ("rules_text_set", "\n# Level 4", False),
    ("rules_text_set", "Rules\n# Level 4 mine", False),
    ("rules_text_set", "x\x00", False),
    ("rules_text_set", "x" * 20001, False),
]


@pytest.mark.parametrize(("name", "value", "valid"), CASES)
def test_format(contracts: Contracts, name: str, value: object, valid: bool) -> None:
    assert check(contracts, name, value) is valid


@pytest.mark.parametrize(
    ("code", "reason", "valid"),
    [
        ("not_found", "repo", True),
        ("not_found", "pull", True),
        ("conflict", "head", True),
        ("conflict", "todo_state", True),
        ("conflict", "todo_exists", True),
        ("quota_exceeded", "open_todos_limit", True),
        ("conflict", "todo_unknown", False),
        ("size_exceeded", "first_program_full", True),
        ("size_exceeded", "second_program_full", True),
        ("size_exceeded", "rotation_in_parts", True),
        ("size_exceeded", "rotation_too_large", True),
        ("size_exceeded", "third_program_full", False),
    ],
)
def test_the_refusals_of_the_todo_and_subscription_routes(
    contracts: Contracts, code: str, reason: str, valid: bool
) -> None:
    """The reasons the routes of a task's to-dos (`contracts/changes/TASK-TODOS.md`) and the limit of further
    subscriptions per agent program (`contracts/changes/org-program-subscriptions-limits.md`) refuse with are reasons
    of the error contract; another one is not."""
    assert check(contracts, "error", {"error": code, "detail": {"reason": reason}}) is valid


@pytest.mark.parametrize(
    ("code", "detail", "valid"),
    [
        *(("forbidden", {"reason": reason}, True) for reason in ("org_admin", "wg_write")),
        *(
            ("conflict", {"reason": reason}, True)
            for reason in (
                "not_permitted",
                "branch_unknown",
                "no_open_pull",
                "several_pulls",
                "fork_head",
                "head_unknown",
                "review1_missing",
                "run_unknown",
                "run_held",
                "nothing_failed",
                "inputs_unknown",
                "start_outside",
                "not_the_head",
                "runs_unknown",
                "idempotency_mismatch",
            )
        ),
        ("conflict", {"reason": "run_active", "run_id": 5}, True),
        ("conflict", {"reason": "run_active", "request": "0193002d-0000-7000-8000-000000000042"}, True),
        ("conflict", {"reason": "run_active", "run_id": 0}, False),
        ("conflict", {"reason": "run_active", "request": "5"}, False),
        ("conflict", {"reason": "workflow_unknown"}, False),
    ],
)
def test_the_refusals_of_a_workflow_request(
    contracts: Contracts, code: str, detail: dict[str, object], valid: bool
) -> None:
    """The reasons `POST /v1/orgs/{org}/workflow-run-requests` refuses with (`contracts/changes/WORKFLOW-RUNS.md`), and
    the run or request `run_active` names, are of the error contract; others are not."""
    assert check(contracts, "error", {"error": code, "detail": detail}) is valid


def test_every_named_format_is_exercised(contracts: Contracts) -> None:
    tested = {name for name, _, _ in CASES}
    simple = {
        name
        for name, schema in contracts.schemas["common.json"]["$defs"].items()
        if schema.get("type") in ("string", "integer") and "enum" not in schema and "const" not in schema
    }
    assert simple <= tested, sorted(simple - tested)


def test_size_limits(contracts: Contracts) -> None:
    """Event ciphertext ≤ 256 KiB decoded (04-crypto.md E8), 1 MiB request bodies hold at most that."""
    defs = contracts.schemas["common.json"]["$defs"]
    (other,) = defs["event"]["anyOf"]  # E-46: no terminal event with a limit of its own
    assert other["properties"]["ct"]["maxLength"] == len(b64u(bytes(256 * 1024)))
    assert other["properties"]["ct"]["minLength"] == len(b64u(bytes(16)))
    assert "event_header_terminal" not in defs
    assert "session.terminal" not in defs["event_header_other"]["properties"]["kind"]["enum"]
    for name in ("event_header_other", "event_header_prompt"):
        assert defs[name]["required"] == defs["event_header"]["required"]
    assert defs["prf_input"]["const"] == b64u(hashlib.sha256(b"agent.dfx.swiss/prf/v1").digest())
    assert defs["event_header"]["required"] == [
        "v",
        "alg",
        "id",
        "org",
        "scope",
        "scope_id",
        "epoch",
        "wg",
        "task",
        "session",
        "author",
        "kind",
        "ref",
        "ts",
        "lh",
        "salt",
        "nonce",
    ]
    assert defs["credential_header"]["required"] == [
        "v",
        "alg",
        "id",
        "owner",
        "kind",
        "version",
        "epoch",
        "author",
        "ts",
        "salt",
        "nonce",
    ]
    assert set(defs["device_request_header"]["required"]) == {
        "v",
        "id",
        "user",
        "device",
        "kind",
        "follows",
        "ts",
        "enc_alg",
    }
    assert set(defs["device_response_header"]["required"]) == {
        "v",
        "id",
        "user",
        "device",
        "kind",
        "in_reply_to",
        "seq",
        "final",
        "ts",
        "enc_alg",
    }
