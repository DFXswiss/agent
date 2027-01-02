"""U-RUN-service / CLI: `agent-runner status [--json]` and `agent-runner doctor [--clear NAME]` (05-runner.md section
1.2) with injected tools: a scripted `limactl`, the injected cluster over a migrated test database, the
contract-checking fake hub with signed answers and a shell script as the login command (`login_cli`, KOR-20)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import plistlib
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest

from agent_cli.pg import PgError
from agent_runner import admission
from agent_runner import config as config_module
from agent_runner.cli import run_cli
from agent_runner.config import load_config
from agent_runner.crypto import central as central_crypto
from agent_runner.crypto.encoding import canonical
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.platform import verify_platform_log
from agent_runner.doctor import checks, storage
from agent_runner.doctor import cli as doctor_cli
from agent_runner.encoding import b64u_encode
from agent_runner.errors import RunnerError
from agent_runner.identity import Device, ensure_private_dir, load_identity, write_device, write_keys
from agent_runner.install.layout import Layout
from agent_runner.login.relay import login_env
from agent_runner.store import cluster as cluster_module
from agent_runner.store.cluster import device_tools, start_store, stop_store
from agent_runner.store.migrate import migrate
from agent_runner.sync import outbox
from agent_runner.vm import capacity as capacity_module
from agent_runner.vm import diskfit
from agent_runner.vm import golden as golden_module
from agent_runner.workvm.records import GRANTED_KEY
from tests.platform.runner import decided

from ..assignments.orgkit import cluster_tools
from ..conftest import ROOT_KEY, runner_env
from ..reconcile.rig import DEVICE as DEVICE_LABEL
from ..reconcile.rig import ROOT, device_keys, pid, platform_log
from ..sync.fakehub import FakeHub, utc_ms

WALL = 1_795_000_000.0
HOST = "127.0.0.1:9"
URL = f"http://{HOST}"
DEVICE_ID = pid("rdev")
PIN = golden_module.load_source().claude_version
"""The Claude Code pin of the golden build (`images/versions.json` of this checkout)."""
PROGRAM_PIN = str(golden_module.load_source().versions["codex"])
"""The second program's pin of the golden build (`images/versions.json` `codex`)."""
PROGRAM_ARGS = ("-c", 'cli_auth_credentials_store="file"', "login", "--device-auth")
ASKED_SERVER = cluster_module.admits_without_password
"""The real question to the running server (the fixture `case` answers it for the shared test server)."""


@dataclass
class Limactl:
    """Scripted `limactl`: version, `info` JSON."""

    version: tuple[int, str] = (0, "limactl version 2.3.1\n")
    info: tuple[int, str] = (0, json.dumps({"vmTypes": ["qemu", "vz"]}))
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        code, out = self.version if argv[0] == "--version" else self.info
        return subprocess.CompletedProcess(["limactl", *argv], code, out, "")


@dataclass
class Case:
    home: Path
    dsn: str
    env: dict[str, str]
    make_host: Callable[..., Any]
    hub: FakeHub
    limactl: Limactl
    stops: list[Path]
    bin: Path
    wall: float = WALL
    login_timeout: float = checks.LOGIN_VERSION_TIMEOUT_S
    err: str = ""
    disk: diskfit.Figures | None = field(default_factory=lambda: diskfit.Figures(102_400, 0, None, 0, 204_800))
    """The measured volumes: 100 GiB free of 200 GiB."""

    def cli(self, *argv: str, platform: str = "darwin") -> tuple[int, str, str]:
        captured = self.make_host(self.env, cluster=cluster_tools(self.dsn, self.stops), platform=platform)
        code = run_cli(list(argv), captured.host)
        self.err = captured.stderr.getvalue()
        return code, captured.stdout.getvalue(), self.err

    def enroll(self, kind: str = "platform") -> None:
        keys = device_keys()
        write_keys(self.home, keys)
        write_device(
            self.home,
            Device(
                device_id=DEVICE_ID,
                kind=kind,  # type: ignore[arg-type]
                hub_url=URL,
                hub_key=b64u_encode(self.hub.public),
                enrolled_at="2026-11-21T00:00:00.000Z",
            ),
        )

    def sql(self, statement: str, *params: object) -> None:
        with psycopg.connect(self.dsn) as conn:
            conn.execute(statement, params or None)

    def claude(self, body: str = f"echo '{PIN} (Claude Code)'", *, name: str = "claude", mode: int = 0o755) -> Path:
        """The login command found in `PATH`: a shell script with `body`."""
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(mode)
        return path

    @property
    def program_path(self) -> Path:
        """Where the installation puts the second program in this test (the patched fixed login command)."""
        return self.bin.parent / "host" / "bin" / "codex"

    def program(self, body: str = f"echo 'codex-cli {PROGRAM_PIN}'", *, mode: int = 0o755) -> Path:
        """The second program at the default's absolute path: a shell script with `body`."""
        path = self.program_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(mode)
        return path

    def golden(self, abi: int | None = 4) -> None:
        ensure_private_dir(self.home)
        self.sql(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at,"
            " state) VALUES ('g1', 'golden-g1', '2.1.330', '0.1.0', 'sha256:x', now(), 'ready')"
        )
        if abi is not None:
            records = self.home / "golden"
            records.mkdir(parents=True, exist_ok=True)
            (records / "g1.json").write_text(json.dumps({"build": {"landlock_abi": abi}}))


def lines(text: str, prefix: str) -> list[dict[str, str]]:
    found = []
    for line in text.splitlines():
        name, _, rest = line.partition(" ")
        if name == prefix:
            found.append(dict(part.split("=", 1) for part in rest.split(" ") if part))
    return found


def check_map(out: str) -> dict[str, list[tuple[str, str, str | None]]]:
    assert out, "no output"
    found: dict[str, list[tuple[str, str, str | None]]] = {}
    for item in lines(out, "runner.doctor.check"):
        found.setdefault(item["name"], []).append((item["result"], item["detail"], item.get("value")))
    return found


@pytest.fixture
def case(
    runner_home: Path, make_host: Callable[..., Any], store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Case:
    env_for = runner_env
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    env = env_for(
        runner_home, AGENT_RUNNER_HUB_URL=URL, AGENT_RUNNER_TEXTFILE_DIR=str(textfile), PATH=f"{tools}:/usr/bin:/bin"
    )
    keys = device_keys()
    hub = FakeHub(device_id=DEVICE_ID, device_public=keys.signing_key().public_key().public_bytes_raw(), host=HOST)
    hub.wall = lambda: WALL
    built = Case(runner_home, store_dsn, env, make_host, hub, Limactl(), [], tools)
    built.claude()
    # the installation's absolute path of the second program (`install.hosttools.ensure_program`) lies below `/`;
    # here the fixed command (no device setting) names the same place below the test's directory, and the program is a
    # script there
    monkeypatch.setattr(config_module, "PROGRAM_LOGIN_ARGV", (str(built.program_path), *PROGRAM_ARGS))
    built.program()
    # the shared test server admits every login; here it stands for a device's own cluster, which asks for the
    # password (the doctor with a real one: `test_the_store_check_asks_the_running_server`)
    monkeypatch.setattr(cluster_module, "admits_without_password", lambda _pg_dir, _dsn: False)
    monkeypatch.setattr(
        doctor_cli,
        "default_options",
        lambda: checks.DoctorOptions(
            transport=httpx.ASGITransport(app=hub),  # type: ignore[arg-type]
            wall=lambda: built.wall,
            limactl=built.limactl,
            login_timeout=built.login_timeout,
            login_extra=lambda: False,
            disk=lambda _home: built.disk,
        ),
    )
    return built


# --- doctor ---------------------------------------------------------------------------------------------------------


def test_a_healthy_device_only_warns_about_the_test_mode(case: Case) -> None:
    case.enroll()
    case.golden()
    code, out, err = case.cli("doctor")
    assert (code, err) == (0, "")
    found = check_map(out)
    assert list(found) == [
        "os", "lima", "vz", "postgresql", "store_connections", "golden", "guest_stand", "golden_disk",
        "stopped_vms", "disk_room", "landlock", "login_cli", "program_login_cli", "hardware_only", "hub", "clock",
        "textfile", "operator_subscriptions", "operator_github",
        "test_mode",
        "workvm_volume", "workvm_image", "workvm_boundary", "service_throttle", "open_files", "workvm_queue", "sync",
    ]  # fmt: skip
    assert found["os"] == [("ok", "supported", "darwin")]
    assert found["lima"] == [("ok", "version", "2.3.1")]
    assert found["vz"] == [("ok", "available", None)]
    assert found["postgresql"] == [("ok", "reachable", "auth=scram-sha-256")]
    assert found["store_connections"] == [("ok", "free", "busy=0/-,lock_waits=0")]
    assert found["golden"] == [("ok", "ready", "g1")]
    assert found["guest_stand"] == [("ok", "supported", "0")]
    assert found["golden_disk"] == [("ok", "measured", "0")]
    assert found["stopped_vms"] == [("ok", "none", None)]
    assert found["disk_room"] == [("ok", "room", "free_mib=102400,room_mib=81920,needed_mib=16384,build_mib=15360")]
    assert found["landlock"] == [("ok", "abi", "4")]
    assert found["login_cli"] == [("ok", "version", PIN)]
    assert found["program_login_cli"] == [("ok", "version", PROGRAM_PIN)]
    # the login programs are still on the device until the strip of ADR-538: only a warning
    assert found["hardware_only"] == [("warn", "credential_functions", "program:claude,program:codex")]
    assert found["hub"] == [("ok", "pinned_key", "active")]
    assert found["clock"] == [("ok", "skew_seconds", "0")]
    assert found["textfile"] == [("ok", "writable", None)]
    assert found["operator_subscriptions"] == [("ok", "off", None)]
    assert found["test_mode"] == [("warn", "test_mode_on", None)]
    assert found["operator_github"] == [("ok", "off", None)]
    assert found["workvm_volume"] == [("ok", "off", None)]
    assert found["workvm_image"] == [("ok", "off", None)]  # HOT-60; a device without work VM slots
    assert found["workvm_boundary"] == [("ok", "off", None)]
    assert found["service_throttle"] == [("ok", "no_service", None)]
    assert found["open_files"] == [("warn", "unknown", None)]  # no daemon start in this test
    assert found["workvm_queue"] == [("ok", "empty", "waiting=0,oldest_s=0")]
    assert found["sync"] == [("ok", "clear", None)]
    assert out.splitlines()[-1] == "runner.doctor result=warn"
    assert case.stops == [case.home / "pg"]


def test_doctor_fails_while_a_work_vm_request_waits_longer_than_a_minute(case: Case) -> None:
    """Owner, 2026-12-03 (the release's operational check): a work VM request that has waited longer than 60 s fails
    `workvm_queue`; a younger one is `moving`; the holds of refused sessions do not count. With `stuck` the doctor
    reports `granted_s`, the time since the queue's last grant (ADR-953: a fact; the release's preflight judges it; the
    age of a VM row says nothing - a resume creates none)."""
    case.enroll()
    case.golden()

    def numbers(out: str) -> tuple[str, str, dict[str, str]]:
        [(result, detail, value)] = check_map(out)["workvm_queue"]
        return result, detail, dict(part.split("=") for part in str(value).split(","))

    def queue(out: str) -> tuple[str, str, int, int]:
        result, detail, found = numbers(out)
        return result, detail, int(found["waiting"]), int(found["oldest_s"])

    with psycopg.connect(case.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.workvm_wait (ticket, kind, since, until) VALUES"
            " ('00000000000000a1', 'session', now() - interval '1 hour', now() + interval '1 minute'),"
            " ('00000000000000a2', 'work', now() - interval '10 seconds', NULL)"
        )
    code, out, _err = case.cli("doctor")
    result, detail, waiting, oldest = queue(out)
    assert (code, result, detail, waiting) == (0, "ok", "moving", 1)
    assert 10 <= oldest < 60
    with psycopg.connect(case.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.workvm_wait (ticket, kind, since) VALUES"
            " ('00000000000000a3', 'work', now() - interval '377 seconds')"
        )
    code, out, _err = case.cli("doctor")
    result, detail, waiting, oldest = queue(out)
    assert (code, result, detail, waiting) == (1, "fail", "stuck", 2)
    assert oldest >= 377
    assert numbers(out)[2]["granted_s"] == "none"  # the queue never granted a request
    assert out.splitlines()[-1] == "runner.doctor result=fail"

    def granted(seconds: int) -> None:
        """The daemon's record of its newest grant from the queue, `seconds` ago (`records.granted`)."""
        with psycopg.connect(case.dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO runner.sync_state (key, value) VALUES (%s, (EXTRACT(EPOCH FROM now())::bigint - %s)::text)"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (GRANTED_KEY, seconds),
            )

    with psycopg.connect(case.dsn, autocommit=True) as conn:
        # a VM created just now that no grant of the queue recorded, and a broken record: neither proves a grant
        conn.execute(
            "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, requested_by, org_id, wg_id, size,"
            " cpus, memory_mib, disk_gib, image, state, created_at, last_used_at) VALUES ('wvm-00000001', 'wq-1', 1,"
            " 'task', gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'standard', 4, 8192,"
            " 50, 'img', 'running', now(), now())"
        )
        conn.execute("INSERT INTO runner.sync_state (key, value) VALUES (%s, 'soon')", (GRANTED_KEY,))
    code, out, _err = case.cli("doctor")
    assert numbers(out)[2]["granted_s"] == "none"
    granted(120)  # a grant two minutes ago (a resume counts as one): reported, the verdict stays the device's alarm
    code, out, _err = case.cli("doctor")
    result, detail, found = numbers(out)
    assert (code, result, detail) == (1, "fail", "stuck")
    assert (int(found["waiting"]), 120 <= int(found["granted_s"]) < 180) == (2, True)


@pytest.mark.parametrize(
    ("waiting", "granted", "expected"),
    [
        ((0, 0), 5, ("ok", "empty", "waiting=0,oldest_s=0")),
        ((3, 60), 5, ("ok", "moving", "waiting=3,oldest_s=60")),
        ((3, 61), None, ("fail", "stuck", "waiting=3,oldest_s=61,granted_s=none")),
        ((8, 1798), 0, ("fail", "stuck", "waiting=8,oldest_s=1798,granted_s=0")),
        ((8, 1798), 4000, ("fail", "stuck", "waiting=8,oldest_s=1798,granted_s=4000")),
    ],
)
def test_the_queue_verdict_is_the_alarm_bound_and_the_grant_only_a_fact(
    waiting: tuple[int, int], granted: int | None, expected: tuple[str, str, str]
) -> None:
    """Review 2 of f55d826a (E-76): the doctor decides nothing new - `stuck` beyond the runner's alarm bound, whatever
    the time since the last grant, which it only reports with `stuck`."""
    found = checks.check_workvm_queue(
        checks.StoreFacts(reachable=True, workvm_waiting=waiting, workvm_granted_s=granted)
    )
    assert (found.result, found.detail, found.value) == expected


def test_the_work_vm_queue_check_without_the_store() -> None:
    found = checks.check_workvm_queue(checks.StoreFacts())
    assert (found.name, found.result, found.detail, found.value) == ("workvm_queue", "warn", "unknown", None)


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (None, ("warn", "unknown", None)),
        ("10240", ("warn", "unknown", None)),
        ("x 1", ("warn", "unknown", None)),
        ("256 4000", ("fail", "too_small", "limit=256,need=4000")),
        ("20480 4000", ("ok", "enough", "limit=20480,need=4000")),
    ],
)
def test_the_open_files_check(stored: str | None, expected: tuple[str, str, str | None]) -> None:
    """HOT-61: the soft limit the daemon set at its last start against its need (`files.STATE_KEY`)."""
    state = {} if stored is None else {"open_files": stored}
    found = checks.check_open_files(checks.StoreFacts(reachable=True, state=state))
    assert (found.name, found.result, found.detail, found.value) == ("open_files", *expected)


def test_doctor_warns_while_the_service_runs_throttled(case: Case) -> None:
    """HOT-61: a plist without `ProcessType=Interactive` leaves the runner under launchd's resource limits."""
    case.enroll()
    case.golden()
    plist = case.home / "swiss.dfx.agent-runner.plist"
    plist.write_bytes(plistlib.dumps({"Label": "swiss.dfx.agent-runner", "KeepAlive": True}))
    assert check_map(case.cli("doctor")[1])["service_throttle"] == [("warn", "throttled", "default")]
    plist.write_bytes(plistlib.dumps({"Label": "swiss.dfx.agent-runner", "ProcessType": "Background"}))
    assert check_map(case.cli("doctor")[1])["service_throttle"] == [("warn", "throttled", "Background")]
    plist.write_bytes(plistlib.dumps({"Label": "swiss.dfx.agent-runner", "ProcessType": "Interactive"}))
    assert check_map(case.cli("doctor")[1])["service_throttle"] == [("ok", "interactive", "Interactive")]


def test_doctor_shows_the_operator_subscriptions_and_the_operator_github_lines_together(
    case: Case, tmp_path: Path
) -> None:

    case.enroll()
    case.golden()
    github = tmp_path / "operator-github"
    github.mkdir(mode=0o700)
    (github / "github.token").write_text("github-double-token\n")
    (github / "github.token").chmod(0o600)
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(github / "github.token")
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = "01a1ee56-5e00-7359-8ec3-2c90dd7ae358"
    code, out, _err = case.cli("doctor")
    found = check_map(out)
    assert found["operator_subscriptions"] == [("ok", "off", None)]
    assert found["operator_github"] == [("ok", "usable", None)]
    assert list(found).index("operator_github") == list(found).index("operator_subscriptions") + 1
    assert "double-token" not in out
    assert code == 0  # an enrolled device with a golden (warn test_mode only)


def test_doctor_checks_the_operators_github_token_file_without_naming_it(case: Case, tmp_path: Path) -> None:
    token_file = tmp_path / "github.token"
    secret = "doctor-check-double-token-1"
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(token_file)
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = "01a1ee56-5e00-7359-8ec3-2c90dd7ae358"
    _code, out, _err = case.cli("doctor")
    assert check_map(out)["operator_github"] == [("warn", "missing", None)]
    token_file.write_text(secret + "\n")
    token_file.chmod(0o600)
    _code, out, _err = case.cli("doctor")
    assert check_map(out)["operator_github"] == [("ok", "usable", None)]
    assert secret not in out
    assert "01a1ee56" not in out
    org = "01a1ee56-5e00-7aaa-8ec3-2c90dd7ae999"
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_ORG"] = org  # KOR-47: the organization is named, the users never
    _code, out, _err = case.cli("doctor")
    assert check_map(out)["operator_github"] == [("ok", "usable", org)]
    assert "01a1ee56-5e00-7359-8ec3-2c90dd7ae358" not in out


def test_doctor_names_why_the_operators_github_is_refused_for_a_second_user(case: Case, tmp_path: Path) -> None:
    # the operator's GitHub is the operator's own connection: a second user is refused, and doctor says so
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(tmp_path / "github.token")
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = (
        "01a1ee56-5e00-7359-8ec3-2c90dd7ae358,01a1ee56-5e00-73da-a86c-5c56722cfde3"
    )
    code, out, err = case.cli("doctor")
    assert code != 0
    assert "code=config_invalid name=OPERATOR_GITHUB_USERS:one_user_only" in out + err
    assert "01a1ee56" not in out + err


def test_doctor_reports_every_failure(case: Case) -> None:
    case.enroll()
    case.golden(abi=3)
    case.limactl.version = (127, "")
    case.limactl.info = (0, json.dumps({"vmTypes": ["qemu"]}))
    case.wall = WALL + 10
    case.env["AGENT_RUNNER_TEXTFILE_DIR"] = str(case.home / "missing")
    (case.bin / "claude").unlink()
    for key, value in (
        ("sync_fatal", "origin_seq_conflict"),
        ("platform_stopped", "log_fork"),
        ("org_stopped_" + "a" * 32, "log_rollback"),
        ("device_revoked", "key_revoked"),
    ):
        case.sql("INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)", key, value)
    code, out, _ = case.cli("doctor", platform="linux")
    assert (code, out) == (
        1,
        "runner.doctor.check name=os result=fail detail=unsupported value=linux\nrunner.doctor result=fail\n",
    )
    code, out, _ = case.cli("--json", "doctor")
    assert code == 1
    document = json.loads(out)
    assert document["ok"] is False
    found: dict[str, list[tuple[str, str]]] = {}
    for fact in document["facts"]:
        if fact["fact"] == "runner.doctor.check":
            found.setdefault(fact["name"], []).append((fact["result"], fact["detail"]))
    assert found["os"] == [("ok", "supported")]
    assert found["lima"] == [("fail", "lima_missing")]
    assert found["vz"] == [("fail", "vz_unavailable")]
    assert found["landlock"] == [("fail", "abi")]
    assert found["login_cli"] == [("fail", "login_cli_missing")]
    assert found["clock"] == [("fail", "skew_seconds")]
    assert found["textfile"] == [("fail", "textfile_unwritable")]
    assert found["sync"] == [
        ("fail", "device_revoked"),
        ("fail", "sync_fatal"),
        ("fail", "platform_stopped"),
        ("fail", "org_stopped"),
    ]
    assert document["facts"][-1] == {"fact": "runner.doctor", "result": "fail"}


def test_hub_refusals_and_unverifiable_answers(case: Case) -> None:
    case.enroll()
    case.hub.device_state = {"error": "x"}
    case.hub.scripted.append((401, {"error": "key_revoked"}, {}))
    found = check_map(case.cli("doctor")[1])
    assert found["hub"] == [("fail", "key_revoked", None)]
    assert found["clock"] == [("warn", "no_hub_time", None)]
    case.hub.tamper.append("other_key")
    found = check_map(case.cli("doctor")[1])
    assert found["hub"][0][0] == "fail"
    assert found["hub"][0][1].startswith("response_")


def test_a_clock_outside_the_signature_window(case: Case) -> None:
    case.enroll()
    case.hub.tamper.append("stale_time")
    found = check_map(case.cli("doctor")[1])
    assert found["hub"] == [("fail", "response_time_skew", None)]
    assert found["clock"] == [("fail", "skew_seconds", ">120")]


def slow_state(case: Case, *, ahead: float, takes: float, way: float = 0) -> None:
    """The hub's clock is `ahead` seconds behind the device's (negative: before it); the request takes `way` seconds
    to reach the hub, which stamps `hub_time` when it arrives, and building and sending the desired state takes
    `takes` seconds of both clocks."""
    case.wall = WALL + ahead
    case.hub.wall = lambda: case.wall - ahead
    original = case.hub.active_state
    verify = case.hub.verify

    def arrive(method: str, target: str, headers: dict[str, str], body: bytes) -> str | None:
        case.wall += way
        return verify(method, target, headers, body)

    case.hub.verify = arrive  # type: ignore[method-assign]

    def slow() -> dict[str, Any]:
        state = original()
        case.wall += takes
        return state

    case.hub.active_state = slow  # type: ignore[method-assign]


def test_a_slow_state_answer_with_exact_clocks_is_no_skew(case: Case) -> None:
    """10.12.: on a saturated device the signed state answer arrived 11 s after the hub stamped `hub_time`; both clocks
    were exact, yet the doctor reported a skew of 11 s and stopped the release. The time of the round trip is no
    skew."""
    case.enroll()
    slow_state(case, ahead=0, takes=11)
    found = check_map(case.cli("doctor")[1])
    assert found["hub"] == [("ok", "pinned_key", "active")]
    assert found["clock"] == [("ok", "skew_seconds", "0")]


@pytest.mark.parametrize(("ahead", "value"), [(10, "10"), (-20, "-9"), (6, "6")])
def test_a_real_skew_still_fails_behind_a_slow_answer(case: Case, ahead: float, value: str) -> None:
    """A clock that is really off lies outside the round trip by its skew less at most the round trip: ahead by its
    whole skew, behind by the skew less the 11 s of the answer."""
    case.enroll()
    slow_state(case, ahead=ahead, takes=11)
    assert check_map(case.cli("doctor")[1])["clock"] == [("fail", "skew_seconds", value)]


@pytest.mark.parametrize(("ahead", "result", "value"), [(8, "ok", "4"), (9, "fail", "5")])
def test_a_clock_ahead_counts_less_the_requests_way_to_the_hub(
    case: Case, ahead: float, result: str, value: str
) -> None:
    """The limit of the round trip the other way: a device ahead whose request needs 4 s to reach the hub reads its
    skew less those 4 s (the time before the hub stamped `hub_time` cannot be told from skew)."""
    case.enroll()
    slow_state(case, ahead=ahead, takes=0, way=4)
    assert check_map(case.cli("doctor")[1])["clock"] == [(result, "skew_seconds", value)]


@pytest.mark.parametrize(
    ("sent", "received", "hub_time", "skew"),
    [
        (100.0, 111.0, 100.0, 0.0),  # stamped as the request left: the build and transfer are no skew
        (100.0, 111.0, 111.0, 0.0),
        (100.0, 111.0, 105.5, 0.0),
        (100.0, 111.0, 90.0, 10.0),  # the device is ahead
        (100.0, 111.0, 120.0, -9.0),  # the device is behind
        (100.0, 100.0, 104.0, -4.0),  # no round trip: the plain difference
    ],
)
def test_the_round_trip_skew(sent: float, received: float, hub_time: float, skew: float) -> None:
    assert checks.round_trip_skew(sent, received, hub_time) == skew


@pytest.mark.parametrize(
    ("answer", "hub", "clock"),
    [
        ({"state": "pending_certification", "hub_time": "2026-13-45T00:00:00.000Z"}, "pending_certification", "warn"),
        ({"state": "odd", "hub_time": 5}, "unknown", "warn"),
    ],
)
def test_odd_state_answers(case: Case, answer: dict[str, Any], hub: str, clock: str) -> None:
    case.enroll()
    case.hub.scripted.append((200, answer, {}))
    found = check_map(case.cli("doctor")[1])
    assert found["hub"] == [("ok", "pinned_key", hub)]
    assert found["clock"][0][0] == clock


def test_an_old_lima_and_unreadable_info(case: Case) -> None:
    case.limactl.version = (0, "limactl version 2.2.9\n")
    case.limactl.info = (0, "not json")
    found = check_map(case.cli("doctor")[1])
    assert found["lima"] == [("fail", "lima_version", None)]
    assert found["vz"] == [("fail", "vz_unavailable", None)]
    case.limactl.info = (1, "")
    assert check_map(case.cli("doctor")[1])["vz"] == [("fail", "vz_unavailable", None)]


def test_a_device_that_is_not_enrolled(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    config_body = {"platform_root_key": ROOT, "hub_key": {"id": "hub-test", "public_key": b64u_encode(case.hub.public)}}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(config_body).encode()))

    monkeypatch.setattr(
        doctor_cli,
        "default_options",
        lambda: checks.DoctorOptions(transport=httpx.MockTransport(handler), limactl=case.limactl),
    )
    found = check_map(case.cli("doctor")[1])
    assert found["hub"] == [("warn", "not_enrolled", None)]
    assert found["golden"] == [("fail", "no_golden", None)]
    assert found["landlock"] == [("fail", "no_golden", None)]

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(
        doctor_cli,
        "default_options",
        lambda: checks.DoctorOptions(transport=httpx.MockTransport(down), limactl=case.limactl),
    )
    assert check_map(case.cli("doctor")[1])["hub"] == [("fail", "hub_unreachable", None)]
    del case.env["AGENT_RUNNER_HUB_URL"]
    del case.env["AGENT_RUNNER_TEXTFILE_DIR"]
    found = check_map(case.cli("doctor")[1])
    assert found["hub"] == [("warn", "not_enrolled", None)]
    assert found["textfile"] == [("ok", "off", None)]


def test_store_states(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    exists = cluster_tools(case.dsn, case.stops)
    missing = type(exists)(ensure=exists.ensure, stop=exists.stop, create_database=exists.create_database,
                           exists=lambda path: False)  # fmt: skip
    captured = case.make_host(case.env, cluster=missing)
    assert run_cli(["doctor"], captured.host) == 1
    found = check_map(captured.stdout.getvalue())
    assert found["postgresql"] == [("warn", "store_missing", None)]

    def broken(path: Path) -> bool:
        raise OSError("probe")

    failing = type(exists)(ensure=exists.ensure, stop=exists.stop, create_database=exists.create_database,
                           exists=broken)  # fmt: skip
    captured = case.make_host(case.env, cluster=failing)
    run_cli(["doctor"], captured.host)
    assert check_map(captured.stdout.getvalue())["postgresql"] == [("fail", "store_unavailable", None)]
    assert checks.read_store("host=127.0.0.1 port=1 dbname=none connect_timeout=1") == checks.StoreFacts()


def test_the_store_check_asks_the_running_server(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """`postgresql` is the running server's answer to a login of the role without the password: ok for the device's
    own cluster, which asks for it; fail `store_auth` for a server that lets the role in (here the shared test server,
    like an older runner's `trust`) and for one that gives neither answer."""
    monkeypatch.setattr(cluster_module, "admits_without_password", ASKED_SERVER)
    pg_dir = case.home / "pg"
    try:
        ensure_private_dir(case.home)
        assert migrate(start_store(pg_dir)).status == "applied"
        captured = case.make_host(case.env, cluster=device_tools())
        run_cli(["doctor"], captured.host)
        assert check_map(captured.stdout.getvalue())["postgresql"] == [("ok", "reachable", "auth=scram-sha-256")]
    finally:
        stop_store(pg_dir)
    case.enroll()
    case.golden()
    code, out, _err = case.cli("doctor")
    assert check_map(out)["postgresql"] == [("fail", "store_auth", "auth=none")]
    assert (code, out.splitlines()[-1]) == (1, "runner.doctor result=fail")

    def unanswered(_pg_dir: Path, _dsn: str) -> bool:
        raise PgError("no answer")

    monkeypatch.setattr(cluster_module, "admits_without_password", unanswered)
    assert check_map(case.cli("doctor")[1])["postgresql"] == [("fail", "store_auth", "auth=unknown")]


def test_a_golden_without_a_build_record(case: Case) -> None:
    case.golden(abi=None)
    assert check_map(case.cli("doctor")[1])["landlock"] == [("warn", "record_missing", None)]
    (case.home / "golden").mkdir(exist_ok=True)
    (case.home / "golden" / "g1.json").write_text(json.dumps({"build": {"landlock_abi": True}}))
    assert check_map(case.cli("doctor")[1])["landlock"] == [("warn", "record_missing", None)]


def test_clearing_operator_markers(case: Case) -> None:
    marker = "org_stopped_" + "b" * 32
    case.sql("INSERT INTO runner.sync_state (key, value) VALUES (%s, 'log_fork')", marker)
    code, out, _ = case.cli("doctor", "--clear", marker)
    assert code == 0
    assert out == f"runner.doctor.cleared name={marker} removed=yes\n"
    assert case.cli("doctor", "--clear", "sync_fatal")[1] == "runner.doctor.cleared name=sync_fatal removed=no\n"
    code, _, err = case.cli("doctor", "--clear", "device_revoked")
    assert (code, err) == (1, "runner.error code=marker_invalid\n")
    exists = cluster_tools(case.dsn, case.stops)
    missing = type(exists)(ensure=exists.ensure, stop=exists.stop, create_database=exists.create_database,
                           exists=lambda path: False)  # fmt: skip
    captured = case.make_host(case.env, cluster=missing)
    assert run_cli(["doctor", "--clear", "sync_fatal"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=store_unavailable\n"
    with pytest.raises(RunnerError, match="store_unavailable"):
        checks.clear_marker("host=127.0.0.1 port=1 dbname=none connect_timeout=1", "sync_fatal")


def test_time_parsing() -> None:
    assert checks._ms_time("2026-11-21T12:00:00.250Z") == datetime(2026, 11, 21, 12, tzinfo=UTC).timestamp() + 0.25
    assert checks._ms_time("2026-02-30T00:00:00.000Z") is None
    assert checks._ms_time(None) is None


def test_real_default_options() -> None:
    made = doctor_cli.default_options()
    assert made.transport is None
    assert made.limactl is None
    assert made.login_timeout == checks.LOGIN_VERSION_TIMEOUT_S == 10.0


def test_the_default_limactl_runs_from_path(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_cli, "default_options", lambda: checks.DoctorOptions(transport=None))
    case.env["PATH"] = str(case.home)  # no limactl there
    found = check_map(case.cli("doctor")[1])
    assert found["lima"] == [("fail", "lima_missing", None)]


# --- login_cli (KOR-20) ---------------------------------------------------------------------------------------------


def login_cli(case: Case) -> tuple[int, list[tuple[str, str, str | None]]]:
    """Exit code and `login_cli` line of a device whose other checks pass (the test mode only warns)."""
    if not (case.home / "device.json").exists():
        case.enroll()
        case.golden()
    code, out, err = case.cli("doctor")
    assert err == ""
    return code, check_map(out)["login_cli"]


def test_another_claude_code_version_warns(case: Case) -> None:
    case.claude("echo '9.9.9 (Claude Code)'")
    assert login_cli(case) == (0, [("warn", "version_mismatch", "9.9.9")])
    case.claude(f"echo 'claude-code {PIN}-beta.1 (Claude Code)'")
    assert login_cli(case) == (0, [("warn", "version_mismatch", f"{PIN}-beta.1")])


def test_a_missing_login_command_fails(case: Case) -> None:
    (case.bin / "claude").unlink()
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])
    case.env["PATH"] = ""  # the runner's PATH is all the lookup uses
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])


def test_a_login_command_that_cannot_run_fails(case: Case) -> None:
    case.claude(mode=0o644)
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])
    script = case.claude()
    script.write_text("no interpreter line\n")  # executable, but exec(2) refuses it
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])
    case.claude(f"echo '{PIN} (Claude Code)'\nexit 3")  # starts, but fails (for example node not found)
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])


def test_the_lookup_uses_the_path_of_the_installed_daemon(case: Case) -> None:
    plist = case.home / "swiss.dfx.agent-runner.plist"  # under pytest `service` keeps the plist in the runner home
    case.env["PATH"] = "/usr/bin:/bin"  # the caller's PATH has no claude
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"PATH": f"{case.bin}:/usr/bin:/bin"}}))
    assert login_cli(case) == (0, [("ok", "version", PIN)])
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"PATH": "/usr/bin:/bin"}}))
    case.env["PATH"] = f"{case.bin}:/usr/bin:/bin"  # the daemon would not find it: the caller's PATH does not count
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])
    for broken in ({}, {"EnvironmentVariables": "x"}, {"EnvironmentVariables": {"PATH": 1}}):
        plist.write_bytes(plistlib.dumps(broken))  # no usable PATH in the plist: the caller's
        assert login_cli(case) == (0, [("ok", "version", PIN)])


def running_before_the_deadline(monkeypatch: pytest.MonkeyPatch, ready: Path) -> list[float]:
    """The deadline of the version check counts only once the command is running: ``communicate`` of the login
    command waits until it has written ``ready`` (a loaded machine may need seconds to start a shell), so the test
    checks the expiry, not how fast a process starts. The returned list holds the monotonic instant the wait ended."""
    released: list[float] = []

    class Started(subprocess.Popen[bytes]):
        def communicate(self, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
            if not released and isinstance(self.args, list) and self.args[0] == str(ready.parent / "claude"):
                limit = time.monotonic() + 60
                while not ready.exists() or not ready.read_text().strip():
                    assert time.monotonic() < limit, "the login command never started"
                    time.sleep(0.01)
                released.append(time.monotonic())
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Started)  # `checks` starts the command with `subprocess.Popen`
    return released


def test_a_version_that_does_not_come_in_time_warns_and_the_command_is_killed(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    pids = case.bin / "pids"
    # the child sleeps far longer than the bound below: only the killed group, not its own end, makes it disappear
    case.claude(f"sleep 600 &\necho $$ $! > {pids}.new\nmv {pids}.new {pids}\nwait")
    case.login_timeout = 0.3
    released = running_before_the_deadline(monkeypatch, pids)
    assert login_cli(case) == (0, [("warn", "version_unknown", None)])
    assert time.monotonic() - released[0] < 10
    found = [int(text) for text in pids.read_text().split()]
    deadline = time.monotonic() + 30
    for each in found:  # the command and its child: the whole process group is gone
        while True:
            try:
                os.kill(each, 0)
            except ProcessLookupError:
                break
            if time.monotonic() >= deadline:
                for rest in found:  # do not leave a ten-minute sleep behind
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(rest, signal.SIGKILL)
                pytest.fail(f"process {each} still runs")
            time.sleep(0.05)


def test_a_descendant_that_left_the_group_does_not_hold_the_check(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    pids = case.bin / "pids"
    # perl's setsid moves the child into a session of its own: killing the group misses it, and it keeps stdout open
    case.claude(f"perl -MPOSIX -e 'setsid(); print STDERR $$; sleep 30' 2> {pids} &\nsleep 30")
    case.login_timeout = 0.5
    released = running_before_the_deadline(monkeypatch, pids)
    try:
        assert login_cli(case) == (0, [("warn", "version_unknown", None)])
        assert time.monotonic() - released[0] < 10
    finally:
        os.kill(int(pids.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("body", ["echo 'no version here'", "true", f"echo 'v{PIN}x'"])
def test_an_unreadable_version_warns(case: Case, body: str) -> None:
    case.claude(body)
    assert login_cli(case) == (0, [("warn", "version_unknown", None)])


def test_the_version_check_runs_with_the_allow_list_environment_of_the_login(case: Case) -> None:
    seen = case.bin / "seen"
    script = case.claude(f"env > {seen}\npwd >> {seen}\necho '{PIN} (Claude Code)'")
    case.env["ANTHROPIC_API_KEY"] = "never-passed-on"
    case.env["CLAUDE_CONFIG_DIR"] = str(case.home / "profile")
    assert login_cli(case) == (0, [("ok", "version", PIN)])
    *variables, cwd = seen.read_text().splitlines()
    env = dict(line.split("=", 1) for line in variables)
    workdir = Path(env["HOME"]).parent
    assert Path(cwd).resolve() == workdir.resolve()  # started in the temporary directory
    assert {k: v for k, v in env.items() if k not in {"PWD", "SHLVL", "_", "OLDPWD"}} == login_env(workdir, str(script))
    assert env["CLAUDE_CONFIG_DIR"] == str(workdir / "config")
    assert env["PATH"].split(":")[0] == str(case.bin)
    assert not workdir.exists()  # removed after the check
    assert not (case.home / "profile").exists()


def test_a_different_login_command_is_only_checked_for_being_executable(case: Case) -> None:
    ran = case.bin / "ran"
    double = case.claude(f"touch {ran}", name="login-double")
    case.env["AGENT_RUNNER_LOGIN_ARGV"] = json.dumps([str(double), "--seed", "1"])
    assert login_cli(case) == (0, [("ok", "executable", None)])
    assert not ran.exists()
    case.env["AGENT_RUNNER_LOGIN_ARGV"] = json.dumps(["login-double"])  # looked up in PATH
    assert login_cli(case) == (0, [("ok", "executable", None)])
    case.env["AGENT_RUNNER_LOGIN_ARGV"] = json.dumps([str(case.bin)])  # a directory is no program
    assert login_cli(case) == (1, [("fail", "login_cli_missing", None)])
    assert not ran.exists()


def test_without_a_readable_pin_the_version_is_reported_with_a_warning(case: Case, tmp_path: Path) -> None:
    template = tmp_path / "elsewhere" / "images" / "golden.yaml"
    template.parent.mkdir(parents=True)
    template.write_text("images: []\n")
    case.env["AGENT_RUNNER_GOLDEN_TEMPLATE"] = str(template)
    assert login_cli(case) == (0, [("warn", "pin_missing", PIN)])


# --- program_login_cli (owner decision of 2026-12-14) ---------------------------------------------------------------


def program_login_cli(case: Case) -> tuple[int, list[tuple[str, str, str | None]]]:
    """Exit code and `program_login_cli` line of a device whose other checks pass (the test mode only warns)."""
    if not (case.home / "device.json").exists():
        case.enroll()
        case.golden()
    code, out, err = case.cli("doctor")
    assert err == ""
    return code, check_map(out)["program_login_cli"]


def test_the_installed_program_at_the_pin_passes_and_another_version_warns(case: Case) -> None:
    assert program_login_cli(case) == (0, [("ok", "version", PROGRAM_PIN)])
    case.program("echo 'codex-cli 9.9.9'")
    assert program_login_cli(case) == (0, [("warn", "version_mismatch", "9.9.9")])
    case.program("echo 'no version here'")
    assert program_login_cli(case) == (0, [("warn", "version_unknown", None)])


def legacy_path(case: Case) -> Path:
    """A device of the legacy path, not stripped yet: its login browser exists (`login.profile.BROWSERS_DIR`)."""
    ensure_private_dir(case.home)
    browser = case.home / "ms-playwright"
    browser.mkdir(exist_ok=True)
    return browser


def test_a_missing_program_fails_and_the_path_is_never_searched(case: Case) -> None:
    legacy_path(case)
    case.program_path.unlink()
    case.claude(f"echo 'codex-cli {PROGRAM_PIN}'", name="codex")  # one in the daemon's PATH does not count
    assert program_login_cli(case) == (1, [("fail", "program_login_cli_missing", None)])
    case.program(mode=0o644)
    assert program_login_cli(case) == (1, [("fail", "program_login_cli_missing", None)])
    case.program("exit 3")  # starts, but fails
    assert program_login_cli(case) == (1, [("fail", "program_login_cli_missing", None)])
    case.program().write_text("no interpreter line\n")  # executable, but exec(2) refuses it
    assert program_login_cli(case) == (1, [("fail", "program_login_cli_missing", None)])


def test_a_stripped_device_without_the_program_does_not_fail(case: Case) -> None:
    """Rule E-62, decision A of the ADR-1027 amendment: the second program's login takes the first program's paths
    only, and a release never brings a login program back to a stripped device (no login browser,
    `scripts/release/runner_update.py` `program_login` answers `absent`): its absence there is no failure. One that is
    there but broken still fails, as the release installs it again."""
    without_login_program(case)
    case.enroll()
    case.golden()
    _code, out, err = case.cli("doctor")
    assert err == ""
    found = check_map(out)
    assert found["program_login_cli"] == [("ok", "stripped", None)]
    assert found["login_cli"] == [("fail", "login_cli_missing", None)]  # the first program's: not judged here
    assert found["hardware_only"] == [("ok", "clean", None)]
    case.program(mode=0o644)  # there, not executable: a broken install
    assert program_login_cli(case) == (1, [("fail", "program_login_cli_missing", None)])
    case.program_path.unlink()
    case.program_path.symlink_to(case.program_path.parent / "gone")  # a dangling link is no absent program either
    assert program_login_cli(case)[1] == [("fail", "program_login_cli_missing", None)]
    case.program_path.unlink()
    browser = legacy_path(case)  # the legacy path: the release installs it, so its absence fails
    assert program_login_cli(case)[1] == [("fail", "program_login_cli_missing", None)]
    browser.rmdir()
    assert program_login_cli(case)[1] == [("ok", "stripped", None)]


def test_the_programs_version_check_runs_with_the_allow_list_environment(case: Case) -> None:
    seen = case.bin / "program-seen"
    script = case.program(f"env > {seen}\necho 'codex-cli {PROGRAM_PIN}'")
    case.env["OPENAI_API_KEY"] = "never-passed-on"
    assert program_login_cli(case) == (0, [("ok", "version", PROGRAM_PIN)])
    env = dict(line.split("=", 1) for line in seen.read_text().splitlines())
    workdir = Path(env["HOME"]).parent
    assert {k: v for k, v in env.items() if k not in {"PWD", "SHLVL", "_", "OLDPWD"}} == login_env(workdir, str(script))
    assert not workdir.exists()


def test_the_program_login_command_is_no_setting(case: Case) -> None:
    """The login command is fixed in the code (`config.PROGRAM_LOGIN_ARGV`, E-76): a variable of the former name is
    refused like every unknown one, so no device can point the check or the login elsewhere."""
    assert "OPENAI_LOGIN_ARGV" not in config_module.NAMES
    assert (str(case.program_path), *PROGRAM_ARGS) == config_module.PROGRAM_LOGIN_ARGV  # the fixture's patch
    case.env["AGENT_RUNNER_OPENAI_LOGIN_ARGV"] = json.dumps([str(case.program_path), "login"])
    code, _out, err = case.cli("doctor")
    assert code != 0
    assert "OPENAI_LOGIN_ARGV" in err


def test_without_a_readable_pin_the_programs_version_is_reported_with_a_warning(case: Case, tmp_path: Path) -> None:
    template = tmp_path / "elsewhere" / "images" / "golden.yaml"
    template.parent.mkdir(parents=True)
    template.write_text("images: []\n")
    case.env["AGENT_RUNNER_GOLDEN_TEMPLATE"] = str(template)
    assert program_login_cli(case) == (0, [("warn", "pin_missing", PROGRAM_PIN)])


def test_a_program_that_cannot_be_started_fails(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_program: str, _timeout: float) -> str | None:
        raise OSError("spawn")

    monkeypatch.setattr(checks, "login_cli_version", refuse)
    case.enroll()
    case.golden()
    code, out, _err = case.cli("doctor")
    assert check_map(out)["program_login_cli"] == [("fail", "program_login_cli_missing", None)]
    assert code == 1


@pytest.mark.parametrize("versions", [{}, {"codex": 1}])
def test_a_golden_source_without_a_text_pin_of_the_program_has_none(
    monkeypatch: pytest.MonkeyPatch, versions: dict[str, Any]
) -> None:
    monkeypatch.setattr(golden_module, "load_source", lambda _template: SimpleNamespace(versions=versions))
    assert checks.program_pin(None) is None
    monkeypatch.setattr(golden_module, "load_source", lambda _template: SimpleNamespace(versions={"codex": "0.1.0"}))
    assert checks.program_pin(None) == "0.1.0"


# --- hardware_only (rule E-62, ADR-538) -----------------------------------------------------------------------------


def hardware_only(case: Case) -> tuple[int, list[tuple[str, str, str | None]]]:
    """Exit code and `hardware_only` line of a device whose other checks pass (the test mode only warns)."""
    if not (case.home / "device.json").exists():
        case.enroll()
        case.golden()
    code, out, err = case.cli("doctor")
    assert err == ""
    return code, check_map(out)["hardware_only"]


def without_login_program(case: Case) -> None:
    """A stripped device: no login program in `PATH` and none at the second program's fixed login command (the
    `login_cli` line then fails; not judged here)."""
    (case.bin / "claude").unlink()
    case.program_path.unlink()


def test_every_credential_setting_is_named_without_its_value(case: Case, tmp_path: Path) -> None:
    """Each setting of ADR-538 section 6 is reported by name while it is set; the check only warns (until step P6)."""
    without_login_program(case)
    token = tmp_path / "github.token"
    token.write_text("hardware-only-double-token\n")
    token.chmod(0o600)
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(token)
    case.env["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = "01a1ee56-5e00-7359-8ec3-2c90dd7ae358"
    case.env["AGENT_RUNNER_LOGIN_AUTOMATION"] = "off"  # set at all is left over, also `off`
    _code, found = hardware_only(case)
    assert found == [
        (
            "warn",
            "credential_functions",
            "setting:OPERATOR_GITHUB_TOKEN_FILE,setting:OPERATOR_GITHUB_USERS,setting:LOGIN_AUTOMATION",
        )
    ]
    out = case.cli("doctor")[1]
    assert "double-token" not in out
    assert str(token) not in out
    assert "01a1ee56" not in out


def central_state(case: Case, *certificates: dict[str, Any]) -> None:
    """The signed device state names `certificates` in its section `central`."""
    case.hub.device_state = {
        **case.hub.active_state(),
        "central": {
            "api": 2,
            "functions": ["measurement"],
            "executor": True,
            "certificates": list(certificates),
            "operations": [],
            "routed": [],
        },
    }


def store_platform_log(case: Case, entries: list[dict[str, Any]]) -> None:
    """The device's verified copy of the platform log, as the daemon stores it (`OrgBook.extend_platform`)."""
    states = verify_platform_log(entries, ROOT).states
    with psycopg.connect(case.dsn) as conn:
        for entry, state in zip(entries, states, strict=True):
            conn.execute(
                "INSERT INTO runner.platform_log_entry (seq, entry_text, entry_hash) VALUES (%s, %s, %s)",
                (state.seq, canonical(entry).decode("ascii"), state.head),
            )


def test_only_a_central_executor_the_signed_state_names_is_no_runner_device(case: Case) -> None:
    """ADR-538 section 1, step P2 (rule E-62): `hardware_only` answers `central_executor` only when the signed device
    state verifies and a central certificate in it names this device, which the platform log of the store certifies
    with its own keys under the configured root key; else the normal listing. There is no setting of the role: the
    retired `CENTRAL_EXECUTOR` is no runner setting at all (ADR-820 section 3)."""
    leftover = [("warn", "credential_functions", "setting:CLAUDE_OAUTH_CLIENT_ID,program:claude,program:codex")]
    case.env["AGENT_RUNNER_CLAUDE_OAUTH_CLIENT_ID"] = "double-client"
    case.env["AGENT_RUNNER_PLATFORM_ROOT_KEY"] = ROOT
    case.enroll()
    case.golden()
    log = platform_log(DEVICE_LABEL)
    other = v.secrets("sdev")
    log.add("device_invite", invite_id=other.invite_id, pk_inv=other.pk_inv, expires=v.EXPIRES)
    log.certify("sdev")
    head = len(log.entries) - 1
    mine = central_crypto.make_certificate(v.identity("root").sig, device=DEVICE_ID, seq=head)
    # no certificate in the signed state, and no platform log in the store: a runner device
    central_state(case)
    assert hardware_only(case)[1] == leftover
    central_state(case, mine)
    assert hardware_only(case)[1] == leftover  # the store holds no verified platform log yet
    store_platform_log(case, log.entries)
    assert hardware_only(case)[1] == [("ok", "central_executor", None)]
    # a certificate of another device, one signed by another key, one from before the device's certification
    refused = [
        central_crypto.make_certificate(v.identity("root").sig, device=pid("sdev"), seq=head),
        central_crypto.make_certificate(v.identity("alice").sig, device=DEVICE_ID, seq=head),
        central_crypto.make_certificate(v.identity("root").sig, device=DEVICE_ID, seq=1),
    ]
    for item in refused:
        central_state(case, item)
        assert hardware_only(case)[1] == leftover
    # the hub's answer does not verify: no word of the hub at all
    central_state(case, mine)
    case.hub.tamper = ["other_key"]
    assert hardware_only(case)[1] == leftover
    # another root key than the one that signed the log and the certificate
    case.env["AGENT_RUNNER_PLATFORM_ROOT_KEY"] = ROOT_KEY
    assert hardware_only(case)[1] == leftover
    case.env["AGENT_RUNNER_PLATFORM_ROOT_KEY"] = ROOT
    # a stopped platform copy
    case.sql("INSERT INTO runner.sync_state (key, value) VALUES ('platform_stopped', 'log_fork')")
    assert hardware_only(case)[1] == leftover
    case.sql("DELETE FROM runner.sync_state WHERE key = 'platform_stopped'")
    assert hardware_only(case)[1] == [("ok", "central_executor", None)]
    # the retired setting of the role is refused like every unknown setting
    with pytest.raises(RunnerError, match="config_invalid"):
        load_config({"AGENT_RUNNER_CENTRAL_EXECUTOR": "on"}, platform="darwin", require=frozenset())


def test_central_named_needs_every_part_of_the_check(case: Case) -> None:
    """`checks.central_named` without an identity, a root key, an answer, an organization's device or a log that no
    longer verifies."""
    case.enroll()
    log = platform_log(DEVICE_LABEL)
    answer = {
        "central": {
            "certificates": [
                central_crypto.make_certificate(v.identity("root").sig, device=DEVICE_ID, seq=len(log.entries) - 1)
            ]
        }
    }
    identity = load_identity(case.home)
    facts = checks.StoreFacts(reachable=True, platform_entries=list(log.entries))
    read = checks.StateRead(answer=answer)
    assert checks.central_named(ROOT, identity, read, facts) is True
    assert checks.central_named(None, identity, read, facts) is False
    assert checks.central_named(ROOT, None, read, facts) is False
    assert checks.central_named(ROOT, identity, checks.StateRead(), facts) is False
    assert checks.central_named(ROOT, identity, read, checks.StoreFacts(reachable=True)) is False
    broken = checks.StoreFacts(reachable=True, platform_entries=list(log.entries[1:]))  # no root entry first
    assert checks.central_named(ROOT, identity, read, broken) is False
    assert identity is not None
    org = dataclasses.replace(identity, device=dataclasses.replace(identity.device, kind="org"))
    assert checks.central_named(ROOT, org, read, facts) is False


def test_settings_of_the_installed_daemon_count_as_well(case: Case) -> None:
    """The daemon's settings live in its plist: one set there is left on the device even when the caller has none."""
    without_login_program(case)
    case.enroll()
    case.golden()
    plist = case.home / "swiss.dfx.agent-runner.plist"  # under pytest `service` keeps the plist in the runner home
    plist.write_bytes(
        plistlib.dumps(
            {"EnvironmentVariables": {"AGENT_RUNNER_GITHUB_CLIENT_ID": "Iv1.double", "AGENT_RUNNER_VM_CPUS": 4}}
        )
    )
    assert hardware_only(case)[1] == [("warn", "credential_functions", "setting:GITHUB_CLIENT_ID")]
    for broken in ({}, {"EnvironmentVariables": "x"}):
        plist.write_bytes(plistlib.dumps(broken))
        assert hardware_only(case)[1] == [("ok", "clean", None)]


def test_an_empty_setting_of_the_plist_does_not_hide_the_callers(case: Case, tmp_path: Path) -> None:
    """A setting counts when either source sets it: the plist's empty value is no answer for the caller's one."""
    without_login_program(case)
    case.enroll()
    case.golden()
    plist = case.home / "swiss.dfx.agent-runner.plist"
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"AGENT_RUNNER_OPENROUTER_KEY_FILE": ""}}))
    assert hardware_only(case)[1] == [("ok", "clean", None)]  # empty in the plist and not set by the caller
    key = tmp_path / "openrouter.key"
    key.write_text("hardware-only-double-key\n")
    key.chmod(0o600)
    case.env["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(key)
    assert hardware_only(case)[1] == [("warn", "credential_functions", "setting:OPENROUTER_KEY_FILE")]
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"AGENT_RUNNER_OPENROUTER_KEY_FILE": "/plist.key"}}))
    assert hardware_only(case)[1] == [("warn", "credential_functions", "setting:OPENROUTER_KEY_FILE")]


def test_the_second_programs_login_program_is_left_over(case: Case) -> None:
    """The second program's login program counts like the first program's (ADR-538 section 1): at its fixed login
    command's place, which is in no `PATH`, and in the daemon's `PATH` (without the first program's the `login_cli`
    line fails; not judged here). Installed as the installation does (`install.hosttools`: the binary in a build
    folder `host/codex-<sha12>/`, linked as `host/bin/codex`), deleting only the link leaves it on the device."""
    (case.bin / "claude").unlink()
    build = program_build(case)
    assert hardware_only(case)[1] == [("warn", "credential_functions", "program:codex")]
    case.program_path.unlink()  # only the link: the build folder is left over
    assert hardware_only(case)[1] == [("warn", "credential_functions", "program:codex")]
    build.unlink()
    build.parent.rmdir()
    assert hardware_only(case)[1] == [("ok", "clean", None)]
    case.claude(f"echo 'codex-cli {PROGRAM_PIN}'", name="codex")
    assert hardware_only(case)[1] == [("warn", "credential_functions", "program:codex")]


def program_build(case: Case) -> Path:
    """The fixture's second program moved into a build folder `host/codex-<sha12>/codex` beside `host/bin/`, with
    `host/bin/codex` pointing at it, as `install.hosttools` installs it."""
    build = case.program_path.parent.parent / "codex-0123456789ab" / "codex"
    build.parent.mkdir()
    case.program_path.replace(build)
    case.program_path.symlink_to(build)
    return build


def test_a_left_over_build_folder_of_the_second_program_is_named(case: Case) -> None:
    """A stripped device whose link `host/bin/codex` is gone but whose build folder `host/codex-<sha12>/` is left
    still holds the login program (rule E-62): `hardware_only` names it, while `program_login_cli` - which only looks
    at the fixed login command - reads `stripped`. Another folder there is no copy of it, and a `host/` that cannot
    be read counts as holding one."""
    without_login_program(case)
    host = case.program_path.parent.parent
    (host / "claude-code-0123456789ab").mkdir()  # another program's build folder
    (host / "codex").mkdir()  # no `<program>-` prefix
    assert hardware_only(case)[1] == [("ok", "clean", None)]
    folder = host / "codex-0123456789ab"
    folder.mkdir()
    (folder / "codex").write_text("#!/bin/sh\n")
    assert hardware_only(case)[1] == [("warn", "credential_functions", "program:codex")]
    assert program_login_cli(case)[1] == [("ok", "stripped", None)]
    host.chmod(0o300)  # not listable
    try:
        assert hardware_only(case)[1] == [("warn", "credential_functions", "program:codex")]
    finally:
        host.chmod(0o755)
    assert checks._build_copies(folder / "codex", "codex") is False  # no directory: nothing in it
    assert checks._build_copies(host / "gone", "codex") is False


def test_the_strip_removes_the_link_and_every_build_folder() -> None:
    """The strip of runner-installation.md section 7 removes, as root, both parts of the second program's login program
    the release installed (the link `host/bin/codex` and every build folder `host/codex-*` beside it, the installation's
    own directory) in step 4, and step 5 checks that neither is left: `hardware_only` names either (above)."""
    runbook = Path(__file__).resolve().parents[4] / "docs/platform/runbooks/runner-installation.md"
    strip = runbook.read_text(encoding="utf-8").split("## 7. Strip an existing runner device", 1)[1]
    steps = strip.split("**Steps**", 1)[1]
    remove, check = steps.split("\n4. ", 1)[1].split("\n5. ", 1)
    check = check.split("\n6. ", 1)[0]
    host = f'"{Layout().host_tools}"'
    assert Path(config_module.PROGRAM_LOGIN_ARGV[0]).name == "codex"
    assert f'sudo rm -f "{Layout().program_login()}"' in remove
    assert f"sudo find {host} -maxdepth 1 -name 'codex-*' -exec rm -rf {{}} +" in remove
    assert f"sudo find {host} -maxdepth 2 \\( -name codex -o -name 'codex-*' \\)" in " ".join(check.split())


def test_a_login_program_on_the_daemons_path_is_left_over(case: Case) -> None:
    case.program_path.unlink()  # the first program's alone
    assert hardware_only(case) == (0, [("warn", "credential_functions", "program:claude")])
    plist = case.home / "swiss.dfx.agent-runner.plist"
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"PATH": "/usr/bin:/bin"}}))
    assert hardware_only(case)[1] == [("ok", "clean", None)]  # the daemon's PATH decides, not the caller's
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {"PATH": f"{case.bin}:/usr/bin"}}))
    case.env["PATH"] = "/usr/bin:/bin"
    assert hardware_only(case)[1] == [("warn", "credential_functions", "program:claude")]
    case.claude(mode=0o644)  # not executable: no program
    assert hardware_only(case)[1] == [("ok", "clean", None)]


def test_the_login_extra_and_its_browser_are_left_over(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    without_login_program(case)
    browser = case.home / "ms-playwright"
    ensure_private_dir(case.home)
    browser.mkdir()
    assert hardware_only(case)[1] == [("warn", "credential_functions", "browser:chromium")]
    browser.rmdir()
    monkeypatch.setattr(
        doctor_cli,
        "default_options",
        lambda: checks.DoctorOptions(
            transport=httpx.ASGITransport(app=case.hub),  # type: ignore[arg-type]
            wall=lambda: case.wall,
            limactl=case.limactl,
            login_extra=lambda: True,
        ),
    )
    assert hardware_only(case)[1] == [("warn", "credential_functions", "extra:login")]


def test_a_path_that_cannot_be_examined_counts_as_present(tmp_path: Path) -> None:
    assert checks._present(tmp_path / ("x" * 300))  # a name too long: OSError, not FileNotFoundError
    assert checks._present(tmp_path)
    assert not checks._present(tmp_path / "missing")


STORE_ROWS = {
    "github_minted": "INSERT INTO runner.github_minted (owner_id, token_sha256) VALUES (gen_random_uuid(), %s)",
    "operator_github_user": "INSERT INTO runner.operator_github_user (user_hmac) VALUES (%s)",
    "mailbox_seen": "INSERT INTO runner.mailbox_seen (id, owner_id, version) VALUES (gen_random_uuid(), %s, 1)",
    "operator_origin": "INSERT INTO runner.operator_origin (session_id) VALUES (%s)",
    "orchestrator_state": (
        "WITH o AS (INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
        " VALUES (gen_random_uuid(), gen_random_uuid(), 'registered', now()) RETURNING session_id, pairing_id)"
        " INSERT INTO runner.orchestrator_state (session_id, pairing_id, owner_id, epoch, ct, vm_id, saved_at)"
        " SELECT session_id, pairing_id, gen_random_uuid(), 1, '\\x00'::bytea, %s, now() FROM o"
    ),
}
"""A row of five credential tables (`checks.CREDENTIAL_TABLES`) of different columns; the state of an orchestrator
needs its orchestrator row, which is no credential table."""
UUID_VALUED = frozenset({"mailbox_seen", "operator_origin"})


@pytest.mark.parametrize("table", sorted(STORE_ROWS))
def test_credentials_in_the_store_are_left_over(case: Case, table: str) -> None:
    insert = STORE_ROWS[table]
    without_login_program(case)
    case.enroll()
    case.golden()
    case.sql(
        "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source)"
        " VALUES ('org', gen_random_uuid(), 1, '\\x00'::bytea, 'wrap')"
    )
    assert hardware_only(case)[1] == [("ok", "clean", None)]  # the keys of an organization carry no credential
    case.sql(
        "INSERT INTO runner.scope_key (scope, scope_id, epoch, key_ct, source)"
        " VALUES ('cred', gen_random_uuid(), 1, '\\x00'::bytea, 'wrap')"
    )
    assert hardware_only(case)[1] == [("warn", "credential_functions", "store:scope_key")]
    case.sql("DELETE FROM runner.scope_key")
    value = "01a1ee56-5e00-7359-8ec3-2c90dd7ae358" if table in UUID_VALUED else "a" * 64
    case.sql(insert, value)
    assert hardware_only(case)[1] == [("warn", "credential_functions", f"store:{table}")]
    with psycopg.connect(case.dsn) as conn:
        assert checks.held_credentials(conn) == [table]


@pytest.fixture
def no_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second program's fixed login command below the test's directory, where nothing is installed: the check also
    looks in its directory and for its build folders beside it (`check_hardware_only`), and the real installation
    (`Layout().program_login()`, below `/Library`) holds both login programs on a runner Mac."""
    login = tmp_path / "Library" / "Application Support" / "DFXAgentRunner" / "host" / "bin" / "codex"
    monkeypatch.setattr(config_module, "PROGRAM_LOGIN_ARGV", (str(login), *PROGRAM_ARGS))


@pytest.mark.usefixtures("no_installation")
def test_a_clean_device_and_the_order_of_the_items() -> None:
    facts = checks.StoreFacts(reachable=True, credentials=["subscription_cache", "scope_key"])
    found = checks.check_hardware_only(
        {"AGENT_RUNNER_OPENROUTER_KEY_FILE": "/k", "AGENT_RUNNER_ANTHROPIC_USAGE_URL": "", "OTHER": "x"},
        "",
        Path("/nonexistent-runner-home"),
        facts,
        lambda: False,
    )
    assert found == checks.Check(
        "hardware_only",
        "warn",
        "credential_functions",
        "setting:OPENROUTER_KEY_FILE,store:subscription_cache,store:scope_key",
    )
    home = Path("/nonexistent-runner-home")
    no_store = checks.StoreFacts(exists=False)
    clean = checks.check_hardware_only({}, "", home, no_store, lambda: False)
    assert clean == checks.Check("hardware_only", "ok", "clean")
    reachable = checks.StoreFacts(reachable=True)
    assert checks.check_hardware_only({}, "", home, reachable, lambda: False) == clean


@pytest.mark.usefixtures("no_installation")
def test_a_store_that_cannot_be_read_is_never_clean() -> None:
    """An existing store the check could not read is named, so `clean` always means the tables were looked at."""
    unread = checks.StoreFacts(exists=True, reachable=False)
    found = checks.check_hardware_only({}, "", Path("/nonexistent-runner-home"), unread, lambda: False)
    assert found == checks.Check("hardware_only", "warn", "credential_functions", "store:unknown")


def test_the_checked_settings_are_runner_settings() -> None:
    """Every name the check reports is a setting the runner knows (a typo would never be reported)."""
    from agent_runner.config import NAMES  # noqa: PLC0415

    assert set(checks.CREDENTIAL_SETTINGS) <= set(NAMES)
    assert "GUEST_OPERATOR_ROOT" not in checks.CREDENTIAL_SETTINGS  # concerns the VMs only (ADR-465 section 6)


# --- status ---------------------------------------------------------------------------------------------------------


def test_status_without_the_hubs_decisions_names_what_is_missing(case: Case) -> None:
    """ADR-820 (WP-00): before the first device state the status works, names the missing decision and keeps no pool;
    the capacity line names no number of VM places."""
    decided.install(None, base=None)
    exists = cluster_tools(case.dsn, case.stops)
    missing = type(exists)(ensure=exists.ensure, stop=exists.stop, create_database=exists.create_database,
                           exists=lambda path: False)  # fmt: skip
    captured = case.make_host(case.env, cluster=missing)
    assert run_cli(["status"], captured.host) == 0
    out = captured.stdout.getvalue()
    assert lines(out, "runner.status.decisions") == [{"missing": "decisions"}]
    assert lines(out, "runner.status.pool")[0]["size"] == "0"
    (capacity,) = lines(out, "runner.capacity")
    assert set(capacity) == {"budget_mib", "used_mib", "pool_ready", "capacity_low"}
    decided.install()
    captured = case.make_host(case.env, cluster=missing)
    assert run_cli(["status"], captured.host) == 0
    assert lines(captured.stdout.getvalue(), "runner.status.decisions") == []


def test_status_of_a_device_without_store_and_identity(case: Case) -> None:
    exists = cluster_tools(case.dsn, case.stops)
    missing = type(exists)(ensure=exists.ensure, stop=exists.stop, create_database=exists.create_database,
                           exists=lambda path: False)  # fmt: skip
    captured = case.make_host(case.env, cluster=missing)
    assert run_cli(["status"], captured.host) == 0
    out = captured.stdout.getvalue()
    assert lines(out, "runner.status.identity") == [{"enrolled": "no"}]
    assert lines(out, "runner.status.hub") == [
        {
            "last_connect": "never",
            "sync": "ok",
            "revoked": "no",
            "removed": "no",
            "stopped_orgs": "0",
            "platform_log": "ok",
        }
    ]
    assert lines(out, "runner.status.outbox") == [
        {
            "position": "unknown",
            "last_origin_seq": "0",
            "next_origin_seq": "1",
            "pushed_origin_seq": "0",
            "backlog": "0",
        }
    ]
    assert lines(out, "runner.status.keys") == [{"orgs": "0", "scope_keys": "0"}]
    assert lines(out, "runner.status.vm") == []
    assert len(lines(out, "runner.capacity")) == 1


def test_status_of_a_working_device(case: Case) -> None:
    case.enroll(kind="org")
    case.golden()
    now = datetime(2026, 11, 21, 12, tzinfo=UTC)
    case.sql(
        "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
        " memory_mib, created_at) VALUES ('vm-00000001', 'arp-00000001', 'g1', %s, %s, 'running', 'x', 4, 8192, %s),"
        " ('vm-00000002', 'arp-00000002', 'g1', NULL, NULL, 'pool', 'x', 4, 8192, %s),"
        " ('vm-00000003', 'arp-00000003', 'g1', %s, %s, 'deleted', 'x', 4, 8192, %s),"
        " ('vm-00000004', 'arp-00000004', 'g1', %s, %s, 'stopped', 'x', 4, 8192, %s),"
        " ('vm-00000005', 'arp-00000005', 'g1', %s, %s, 'running', 'x', 4, 8192, %s)",
        pid("wg"), pid("org"), now, now, pid("wg"), pid("org"), now, pid("wg"), pid("org"), now,
        pid("wg"), pid("org"), now,
    )  # fmt: skip
    # closed for new sessions (`vm cordon`), by a requested replacement, by both; a deleted VM's cordon counts no more
    for table, vm_id in (("vm_cordon", "vm-00000001"), ("vm_replace_request", "vm-00000001"),
                         ("vm_replace_request", "vm-00000004"), ("vm_cordon", "vm-00000003")):  # fmt: skip
        column = "cordoned_at" if table == "vm_cordon" else "requested_at"
        case.sql(f"INSERT INTO runner.{table} (vm_id, {column}) VALUES (%s, %s)", vm_id, now)
    case.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, depth, state, created_at) VALUES"
        " (%s, %s, %s, %s, 'vm-00000001', 0, 'working', %s), (%s, %s, %s, %s, NULL, 1, 'stopped', %s)",
        pid("s1"), pid("t"), pid("org"), pid("wg"), now, pid("s2"), pid("t"), pid("org"), pid("wg"), now,
    )  # fmt: skip
    case.sql(
        "INSERT INTO runner.outbox (origin_seq, item_kind, body_ct) VALUES (1, 'audit', '\\x00'),"
        " (2, 'audit', '\\x00'), (3, 'audit', '\\x00')"
    )
    for key, value in (
        ("pushed_origin_seq", "1"),
        ("hub_ws_last_connect", "2026-11-21T12:00:00Z"),
        ("warm_pool", "on"),
    ):
        case.sql("INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)", key, value)
    code, out, _ = case.cli("--json", "status")
    assert code == 0
    facts = json.loads(out)["facts"]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for fact in facts:
        by_name.setdefault(fact.pop("fact"), []).append(fact)
    assert by_name["runner.status.identity"] == [
        {"enrolled": True, "device_id": DEVICE_ID, "kind": "org", "hub_url": URL,
         "enrolled_at": "2026-11-21T00:00:00.000Z"},
    ]  # fmt: skip
    assert by_name["runner.status.hub"][0]["last_connect"] == "2026-11-21T12:00:00Z"
    assert by_name["runner.status.outbox"] == [
        {"position": "known", "last_origin_seq": 3, "next_origin_seq": 4, "pushed_origin_seq": 1, "backlog": 2}
    ]
    assert [(vm["vm_id"], vm["cordoned"]) for vm in by_name["runner.status.vm"]] == [
        ("vm-00000001", "cordon,replace"),
        ("vm-00000002", "no"),
        ("vm-00000004", "replace"),
        ("vm-00000005", "no"),
    ]
    assert by_name["runner.status.vm"][1]["wg_id"] == "none"
    assert by_name["runner.status.session"] == [
        {"session_id": pid("s1"), "state": "working", "wg_id": pid("wg"), "vm_id": "vm-00000001", "depth": 0}
    ]
    # the hub's switch `warm_vm_pool` as the daemon applied it last (ADR-1824): on, the fixed pool of 1
    assert by_name["runner.status.pool"] == [{"size": 1, "ready": 1, "warm": "on"}]
    assert "SECRET" not in out
    case.sql("UPDATE runner.sync_state SET value = 'off' WHERE key = 'warm_pool'")
    code, out, _ = case.cli("--json", "status")
    pool = [fact for fact in json.loads(out)["facts"] if fact["fact"] == "runner.status.pool"]
    assert (code, pool) == (0, [{"fact": "runner.status.pool", "size": 0, "ready": 1, "warm": "off"}])


def _outbox(dsn: str, step: Callable[[Any, bytes], Awaitable[int | bool]]) -> int | bool:
    async def body() -> int | bool:
        async with await psycopg.AsyncConnection.connect(dsn) as conn, conn.transaction():
            return await step(conn, b"k" * 32)

    return asyncio.run(body())


def test_status_after_a_store_wipe_shows_the_adopted_hub_position(case: Case) -> None:
    """KOR-10 (AUD-02 NA-07): a wiped store adopts the hub's `last_origin_seq` before it writes an item (DR-01). The
    outbox is empty then, and `last_origin_seq=0` next to `pushed_origin_seq=N` looked like a backlog or a gap; the
    numbering continues at the hub's position, so that is what the status shows - and the next item takes the shown
    `next_origin_seq`. Before the position is known nothing is final (`position=unknown`)."""
    case.enroll(kind="org")
    metrics: dict[str, Any] = {"samples": []}
    assert _outbox(case.dsn, lambda conn, key: outbox.enqueue(conn, key, "metrics", metrics)) == 1
    assert lines(case.cli("status")[1], "runner.status.outbox") == [
        {"position": "unknown", "last_origin_seq": "1", "next_origin_seq": "2", "pushed_origin_seq": "0",
         "backlog": "1"}
    ]  # fmt: skip
    case.sql("DELETE FROM runner.outbox")  # the wipe of the store (DR-01) leaves no item
    assert _outbox(case.dsn, lambda conn, key: outbox.adopt_hub_position(conn, key, 41)) is True
    code, out, _ = case.cli("status")
    assert code == 0
    assert lines(out, "runner.status.outbox") == [
        {"position": "known", "last_origin_seq": "41", "next_origin_seq": "42", "pushed_origin_seq": "41",
         "backlog": "0"}
    ]  # fmt: skip
    assert _outbox(case.dsn, lambda conn, key: outbox.enqueue(conn, key, "metrics", metrics)) == 42


def test_status_after_a_stop_for_a_missing_receipt_shows_the_number_behind_the_hub(case: Case) -> None:
    """The next item follows the hub's position at the stop (`outbox.UNPROVEN`), not the highest stored one."""
    case.enroll(kind="org")
    metrics: dict[str, Any] = {"samples": []}
    assert _outbox(case.dsn, lambda conn, key: outbox.adopt_hub_position(conn, key, 1)) is True
    assert _outbox(case.dsn, lambda conn, key: outbox.enqueue(conn, key, "metrics", metrics)) == 2
    case.sql("INSERT INTO runner.sync_state (key, value) VALUES (%s, '5')", outbox.UNPROVEN)
    assert lines(case.cli("status")[1], "runner.status.outbox") == [
        {"position": "known", "last_origin_seq": "2", "next_origin_seq": "6", "pushed_origin_seq": "1",
         "backlog": "1"}
    ]  # fmt: skip
    assert _outbox(case.dsn, lambda conn, key: outbox.enqueue(conn, key, "metrics", metrics)) == 6


def test_status_hides_store_errors(tmp_path: Path) -> None:
    with pytest.raises(RunnerError, match="store_unavailable"):
        doctor_cli._rows("host=127.0.0.1 port=1 dbname=none connect_timeout=1", tmp_path)


def test_status_and_doctor_count_the_vms_per_guest_stand_and_the_disk_of_the_goldens(
    case: Case, tmp_path: Path
) -> None:
    """HOT-38: VMs per golden (and so per guest stand), whether that guest is supported, the role of each golden and
    the space its instance takes; doctor warns about VMs below the minimum and goldens the clean-up would remove."""
    lima = tmp_path / "lima"
    case.env["LIMA_HOME"] = str(lima)
    ensure_private_dir(case.home)
    goldens = [  # version, guest, state, minute of built_at
        ("2.1.330-0.12.0-20261130", "0.12.0", "ready", 50),
        ("2.1.330-0.7.0-20261128", "0.7.0", "retired", 40),
        ("2.1.330-0.5.0-20261126", "0.5.0", "retired", 30),
        ("2.1.330-0.2.0-20261124-2", "0.2.0", "retired", 20),
        ("cache-tag", "0.12.0", "building", 10),
    ]
    for version, guest, state, minute in goldens:
        name = version if version == "cache-tag" else f"golden-{version}"
        case.sql(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at,"
            " state) VALUES (%s, %s, '2.1.330', %s, 'sha256:x', %s, %s)",
            version, name, guest, datetime(2026, 11, 30, 12, minute, tzinfo=UTC), state,
        )  # fmt: skip
    (lima / "golden-2.1.330-0.12.0-20261130").mkdir(parents=True)
    (lima / "golden-2.1.330-0.12.0-20261130" / "diffdisk").write_bytes(b"x" * 8192)
    (lima / "golden-2.1.330-0.5.0-20261126").mkdir()
    (lima / "golden-2.1.330-0.5.0-20261126" / "basedisk").write_bytes(b"y" * 4096)
    case.sql("UPDATE runner.golden SET lima_name = 'cache-golden-abc' WHERE version = '2.1.330-0.7.0-20261128'")
    now = datetime(2026, 11, 30, 13, tzinfo=UTC)
    vms = [
        ("vm-00000001", "2.1.330-0.12.0-20261130", "running"),
        ("vm-00000002", "2.1.330-0.2.0-20261124-2", "stopped"),
        ("vm-00000003", "2.1.330-0.2.0-20261124-2", "running"),
        ("vm-00000004", "gone-golden", "stopped"),
        ("vm-00000005", "2.1.330-0.5.0-20261126", "deleted"),
    ]
    for vm_id, golden, state in vms:
        case.sql(
            "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
            " memory_mib, created_at) VALUES (%s, %s, %s, %s, %s, %s, 'x', 4, 8192, %s)",
            vm_id, "arp-" + vm_id[3:], golden, pid("wg"), pid("org"), state, now,
        )  # fmt: skip
    code, out, _ = case.cli("--json", "status")
    assert code == 0
    facts = json.loads(out)["facts"]
    shown = [{k: v for k, v in fact.items() if k != "fact"} for fact in facts if fact["fact"] == "runner.status.golden"]
    sized = [item for item in shown if isinstance(item["bytes"], int)]
    assert [item["version"] for item in sized] == ["2.1.330-0.12.0-20261130", "2.1.330-0.5.0-20261126"]
    assert sized[0]["bytes"] >= 8192
    assert sized[1]["bytes"] >= 4096
    assert [{k: v for k, v in item.items() if k != "bytes"} for item in shown] == [
        {"version": "2.1.330-0.12.0-20261130", "guest_version": "0.12.0", "state": "ready", "vms": 1,
         "supported": True, "role": "current"},
        {"version": "2.1.330-0.7.0-20261128", "guest_version": "0.7.0", "state": "retired", "vms": 0,
         "supported": True, "role": "unused"},
        {"version": "2.1.330-0.5.0-20261126", "guest_version": "0.5.0", "state": "retired", "vms": 0,
         "supported": True, "role": "unused"},
        {"version": "2.1.330-0.2.0-20261124-2", "guest_version": "0.2.0", "state": "retired", "vms": 2,
         "supported": False, "role": "kept"},
        {"version": "cache-tag", "guest_version": "0.12.0", "state": "building", "vms": 0, "supported": True,
         "role": "kept"},
        {"version": "gone-golden", "guest_version": "unknown", "state": "unknown", "vms": 1, "supported": False,
         "role": "kept"},
    ]  # fmt: skip
    assert shown[1]["bytes"] == "unknown"  # a shared cache is not measured
    [total] = [fact for fact in facts if fact["fact"] == "runner.status.goldens"]
    assert total["count"] == 6
    assert total["bytes"] == sized[0]["bytes"] + sized[1]["bytes"]
    assert (total["unused"], total["unused_bytes"]) == (2, sized[1]["bytes"])
    assert (total["min_guest"], total["vms_unsupported"]) == ("0.3.0", 3)
    found = check_map(case.cli("doctor")[1])
    assert found["guest_stand"] == [("warn", "guest_unsupported", "3")]
    assert found["golden_disk"] == [("warn", "unused", "2")]
    # once the old VMs and the unused goldens are gone: all supported, the space in MiB
    case.sql("UPDATE runner.vm SET state = 'deleted' WHERE id <> 'vm-00000001'")
    case.sql("DELETE FROM runner.golden WHERE state = 'retired'")
    (lima / "golden-2.1.330-0.12.0-20261130" / "diffdisk").write_bytes(b"x" * (3 * checks.MIB))
    found = check_map(case.cli("doctor")[1])
    assert found["guest_stand"] == [("ok", "supported", "1")]
    assert found["golden_disk"] == [("ok", "measured", "3")]


def test_doctor_names_the_stopped_vms_that_fill_the_disk(case: Case, tmp_path: Path) -> None:
    """The acceptance state: stopped outdated VMs held for days by a child session or by unsaved work keep
    their disks and retired goldens, the free disk takes no further VM start, and `golden_disk` stays ok. The doctor
    names their number, bytes and causes by the hub's figure, and the missing room."""
    case.enroll()
    case.golden()
    lima = tmp_path / "lima"
    case.env["LIMA_HOME"] = str(lima)
    now = datetime.fromtimestamp(WALL, tz=UTC)

    def blocks(name: str, size: int) -> int:
        (lima / name).mkdir(parents=True)
        (lima / name / "disk").write_bytes(b"x" * size)
        measured = capacity_module.allocated_bytes(lima / name)
        assert measured is not None
        assert measured >= size
        return measured

    def vm(number: int, golden: str, state: str) -> str:
        vm_id = f"vm-0000000{number}"
        case.sql(
            "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
            " memory_mib, created_at) VALUES (%s, %s, %s, %s, %s, %s, 'x', 4, 8192, %s)",
            vm_id, f"arp-{number}", golden, pid("wg"), pid("org"), state, now,
        )  # fmt: skip
        return vm_id

    def hold(vm_id: str, reason: str, since: timedelta) -> None:
        case.sql(
            "INSERT INTO runner.golden_switch_hold (vm_id, reason, session_key, since) VALUES (%s, %s, '', %s)",
            vm_id, reason, now - since,
        )  # fmt: skip

    for version in ("old1", "old2", "old3"):
        case.sql(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at,"
            " state) VALUES (%s, %s, '2.1.330', '0.12.0', 'sha256:x', %s, 'retired')",
            version, f"golden-{version}", now - timedelta(days=9),
        )  # fmt: skip
    goldens = blocks("golden-old1", 8192) + blocks("golden-old2", 4096)
    blocks("golden-old3", 4096)
    sizes = [blocks(f"arp-{number}", 4096 * number) for number in (1, 2, 3)]
    hold(vm(1, "old1", "stopped"), "subagent", timedelta(days=4))
    hold(vm(2, "old2", "stopped"), "workspace_incomplete", timedelta(days=7))
    hold("vm-00000002", "capacity", timedelta(minutes=5))  # a young cause beside the old one is not named
    hold(vm(3, "old3", "stopped"), "subagent", timedelta(hours=2))  # held, but not for long
    hold(vm(4, "old3", "running"), "session_active", timedelta(days=5))  # it works: no stopped VM
    case.disk = diskfit.Figures(30_720, 0, None, 0, 204_800)
    code, out, err = case.cli("doctor")
    assert (code, err) == (0, "")
    found = check_map(out)
    assert found["golden_disk"][0][:2] == ("ok", "measured")
    since = [(now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ") for days in (4, 7)]
    causes = f"subagent=1,subagent_since={since[0]},workspace_incomplete=1,workspace_incomplete_since={since[1]}"
    value = f"vms=2,bytes={sizes[0] + sizes[1]},after_s=86400,{causes},goldens=2,golden_bytes={goldens}"
    assert found["stopped_vms"] == [("warn", "held_too_long", value)]
    assert found["disk_room"] == [("warn", "low", "free_mib=30720,room_mib=10240,needed_mib=16384,build_mib=15360")]

    # the figure is the hub's: with a longer one the same VMs are only held, without one the doctor says so
    decided.install({"vm_held_warn_s": 30 * 86_400})
    [(result, detail, shown)] = check_map(case.cli("doctor")[1])["stopped_vms"]
    assert (result, detail) == ("ok", "held")
    assert str(shown).startswith("vms=3,")
    decided.install(None, base={key: value for key, value in decided.PLATFORM.items() if key != "vm_held_warn_s"})
    [(result, detail, shown)] = check_map(case.cli("doctor")[1])["stopped_vms"]
    assert (result, detail) == ("warn", "after_unknown")
    assert ",after_s=unknown," in str(shown)


def test_the_disk_room_is_low_when_a_start_fits_but_a_golden_build_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """The larger need decides: today a start takes more than the disk a build gets, so the build's disk is set above it
    here. A room that takes the start alone is low, and one that takes both is not."""
    assert storage.BUILD_MIB == golden_module.BUILD_DISK_GIB * 1024 == 15_360
    monkeypatch.setattr(storage, "BUILD_MIB", 30_720)
    start_only = checks.check_disk_room(diskfit.Figures(40_960, 0, None, 0, 204_800))
    value = "free_mib=40960,room_mib=20480,needed_mib=16384,build_mib=30720"
    assert start_only == checks.Check("disk_room", checks.WARN, "low", value)
    both = checks.check_disk_room(diskfit.Figures(51_200, 0, None, 0, 204_800))
    assert (both.result, both.detail) == (checks.OK, "room")


def test_the_storage_checks_say_what_they_cannot_read(tmp_path: Path) -> None:
    unread = checks.check_stopped_vms(checks.StoreFacts(), 86_400, WALL)
    assert unread == checks.Check("stopped_vms", checks.WARN, "unknown")
    assert checks.check_disk_room(None) == checks.Check("disk_room", checks.WARN, "unreadable")
    # a work volume with a limit of its own binds where it holds less
    work = checks.check_disk_room(diskfit.Figures(102_400, 0, 30_720, 0, 204_800))
    assert (work.detail, work.value) == ("low", "free_mib=30720,room_mib=10240,needed_mib=16384,build_mib=15360")
    # a VM without a readable directory still counts
    vm = storage.HeldVm("vm-1", "old", (("subagent", datetime(2026, 1, 1, tzinfo=UTC)),), None)
    assert storage.stopped_vms([vm], [], 3600, datetime(2026, 1, 2, tzinfo=UTC)) == (
        False,
        "held_too_long",
        "vms=1,bytes=unknown,after_s=3600,subagent=1,subagent_since=2026-01-01T00:00:00Z,goldens=0,golden_bytes=0",
    )
    # the volume of the nearest directory that exists is measured
    figures = storage.measure(tmp_path / "not" / "there", mounted=lambda _path: False)
    assert figures is not None
    assert (figures.container_free_mib > 0, figures.work_free_mib) == (True, None)


def test_status_shows_the_work_vm_slots(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-059 addendum 4: held (a VM that is not stopped, a pool entry), free, stopped and waiting, and what the
    device's admission sees free; the slots follow what the admission admits - the RAM above the reserve with the
    overcommit (no fixed number: a former `AGENT_RUNNER_WORKVM_SLOTS` is ignored); the host's base need is 4 GiB and
    every VM adds its host share (ADR-075 addendum 4)."""
    monkeypatch.setattr(capacity_module, "physical_memory_mib", lambda: 65536)  # 60 GiB, twice: 54 VMs of 2 GiB + 208
    case.env["AGENT_RUNNER_WORKVM_SLOTS"] = "0"
    [unbounded] = lines(case.cli("status")[1], "runner.status.workvm")
    assert (unbounded["slots"], unbounded["held"]) == ("54", "0")
    assert "disk_quota_gib" not in unbounded  # #1855: no work VM disk quota, the hub allocates the measured disk
    case.env["AGENT_RUNNER_MEMORY_RESERVE_MIB"] = "32768"  # a set reserve replaces the base need
    assert lines(case.cli("status")[1], "runner.status.workvm")[0]["slots"] == "29"
    del case.env["AGENT_RUNNER_WORKVM_SLOTS"]
    case.env["AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB"] = "500"  # retired (#1855): ignored, never shown
    now = datetime(2026, 11, 26, 9, tzinfo=UTC)
    for number, (slot, state) in enumerate(((0, "running"), (1, "stopped"), (1, "deleted"), (3, "stopped")), start=1):
        scope_task = pid(f"t{number}")
        case.sql(
            "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, requested_by, org_id, wg_id, size, cpus,"
            " memory_mib, disk_gib, image, state, created_at, last_used_at) VALUES (%s, %s, %s, 'task', %s, %s, %s,"
            " %s, 'standard', 4, 8192, 50, 'img', %s, %s, %s)",
            f"wvm-0000000{number}", f"wp-wvm-{number}", slot, scope_task, scope_task, pid("org"), pid("wg"), state,
            now, now,
        )  # fmt: skip
    case.sql(  # ML-18: a session's VM the hub placed on another device holds nothing here
        "INSERT INTO runner.workvm (id, lima_name, scope, task_id, requested_by, org_id, wg_id, cpus, memory_mib,"
        " disk_gib, image, state, created_at, last_used_at, remote_placement, remote_target, remote_ticket) VALUES"
        " ('wvm-0000000a', 'placed-a', 'task', %s, %s, %s, %s, 4, 8192, 50, '', 'running', %s, %s, %s, %s, 'a')",
        pid("t9"), pid("t9"), pid("org"), pid("wg"), now, now, pid("placement"), pid("target"),
    )  # fmt: skip
    case.sql(
        "INSERT INTO runner.workvm_pool (lima_name, slot, image, memory_mib, state, created_at)"
        " VALUES ('wp-wvm-pool', 2, 'img', 8192, 'ready', %s)",
        now,
    )
    case.sql(
        "INSERT INTO runner.workvm_wait (ticket, slot, since)"
        " VALUES ('00000000000000aa', NULL, now() - interval '90 s'), ('00000000000000bb', 1, now())"
    )
    [found] = lines(case.cli("status")[1], "runner.status.workvm")
    oldest = int(found.pop("oldest_wait_s"))
    # the load average per core and the bound of the work and CI VM queue: no longer the heartbeat's two counters
    # (`cpu_load_pct`, `cpu_load_max_pct`, removed by ADR-819), so the fact does not carry their names
    load = int(found.pop("load_pct"))  # of the machine running the test
    cpu_max = str(round(admission.cpu_load_max(None) * 100))  # about 1-2 cores of the test machine stay free
    assert found == {"slots": "29", "held": "2", "free": "27", "stopped": "2", "waiting": "2",
                     "memory_free_mib": str(32768 - 2 * (8192 + 208)), "load_max_pct": cpu_max,
                     "disk_used_gib": "200"}  # fmt: skip
    assert 90 <= oldest < 150
    assert load >= 0
    # the device's admission per kind: active instances and the queue (a session hold counts while it runs)
    case.sql(
        "INSERT INTO runner.workvm_wait (ticket, kind, since, until) VALUES ('00000000000000cc', 'session', now(),"
        " now() + interval '60 s'), ('00000000000000ee', 'session', now(), now() - interval '1 s')"
    )
    kinds = {
        fact["kind"]: (fact["active"], fact["waiting"])
        for fact in lines(case.cli("status")[1], "runner.status.admission")
    }
    assert kinds == {"session": ("0", "1"), "work": ("1", "2"), "ci": ("0", "0")}


def test_status_without_a_store_shows_no_work_vm_slots(case: Case) -> None:
    exists = cluster_tools(case.dsn, case.stops)
    missing = type(exists)(ensure=exists.ensure, stop=exists.stop, create_database=exists.create_database,
                           exists=lambda path: False)  # fmt: skip
    captured = case.make_host(case.env, cluster=missing)
    assert run_cli(["status"], captured.host) == 0
    assert lines(captured.stdout.getvalue(), "runner.status.workvm") == []


def test_config_loading_needs_no_hub(case: Case) -> None:
    del case.env["AGENT_RUNNER_HUB_URL"]
    assert load_config(case.env, platform="darwin", require=frozenset()).hub_url is None
    assert case.cli("status")[0] == 0
    assert utc_ms(0) == "1970-01-01T00:00:00.000Z"


@pytest.mark.parametrize("name", ["OPERATOR_SUBSCRIPTION_DIR", "OPERATOR_SUBSCRIPTION_ORGS"])
def test_left_settings_of_the_token_files_are_named_as_ignored_and_no_file_is_touched(
    case: Case, tmp_path: Path, name: str
) -> None:
    """ADR-538, amended 2026-12-27: `doctor` warns that the token files are ignored and names what replaces them; it
    reads and deletes none of them, whatever the setting says."""
    assert check_map(case.cli("doctor")[1])["operator_subscriptions"] == [("ok", "off", None)]
    directory = tmp_path / "operator-subscriptions"
    directory.mkdir(mode=0o755)
    kept = directory / "seat.token"
    kept.write_text("subscription-double-token\n")
    kept.chmod(0o000)
    case.env[f"AGENT_RUNNER_{name}"] = str(directory)
    out = case.cli("doctor")[1]
    replaced = "replaced_by_further_subscription_use_pool"
    assert check_map(out)["operator_subscriptions"] == [("warn", "token_files_ignored", replaced)]
    assert str(directory) not in out
    assert "seat" not in out
    kept.chmod(0o600)
    assert kept.read_text() == "subscription-double-token\n"


def test_the_volume_check_follows_the_installed_work_vm_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """No `WORKVM_SLOTS` any more (ADR-059 addendum 4): the slots follow the RAM, and the volume is checked once the
    slot accounts are installed; a device without the accounts has none (`off`)."""
    from types import SimpleNamespace  # noqa: PLC0415
    from typing import cast  # noqa: PLC0415

    from agent_runner.config import Config  # noqa: PLC0415
    from agent_runner.doctor import cli as doctor_cli  # noqa: PLC0415
    from agent_runner.vm import capacity as capacity_module  # noqa: PLC0415

    def config(self_mode: bool = False) -> Config:
        return cast(Config, SimpleNamespace(workvm_slots_self=self_mode, memory_reserve_mib=None, vm_prefix="dfx-",
                                            workvm_ssh_port_base=47200))  # fmt: skip

    asked: list[list[str]] = []

    def installed(answer: bool) -> Any:
        def probe(slots: Any) -> bool:
            asked.append([account for _, account, _ in slots])
            return answer

        return probe

    # the admission admits three work VMs of one core: the RAM above the base need with the overcommit (twice 3400 MiB)
    monkeypatch.setattr(capacity_module, "physical_memory_mib", lambda: 4096 + 3400)
    assert doctor_cli.workvm_slots(config(), installed(True)) == 3
    assert doctor_cli.workvm_slots(config(), installed(False)) == 0
    assert asked == [["dfx-wvm00", "dfx-wvm01", "dfx-wvm02"]] * 2
    assert doctor_cli.workvm_slots(config(self_mode=True), installed(False)) == 3  # self mode: no accounts
    monkeypatch.setattr(capacity_module, "physical_memory_mib", lambda: 4096 + 8400)
    monkeypatch.setattr("agent_runner.workvm.service.installed", lambda slots: False)
    assert doctor_cli.workvm_slots(config()) == 0  # the daemon's own probe


def test_the_volume_of_the_work_vm_slots_must_hang_at_its_mount_point() -> None:
    """HOT-25: after a restart without the fstab entry the volume hangs under /Volumes; doctor names it, and warns while
    the entry for this volume's UUID is missing."""
    from types import SimpleNamespace  # noqa: PLC0415
    from typing import cast  # noqa: PLC0415

    from agent_runner.config import Config  # noqa: PLC0415
    from agent_runner.errors import RunnerError  # noqa: PLC0415
    from agent_runner.workvm.volume import Volume  # noqa: PLC0415

    uuid = "0A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"
    entry = f"UUID={uuid} /var/agent-workvm apfs rw\n"

    def config(self_mode: bool = False) -> Config:
        return cast(Config, SimpleNamespace(workvm_slots_self=self_mode))

    def check(found: Volume | Exception | None, fstab: str | None = entry, slots: int = 2) -> checks.Check:
        def find() -> Volume | None:
            if isinstance(found, Exception):
                raise found
            return found

        return checks.check_workvm_volume(config(), slots, find, lambda: fstab)

    here = Volume("disk3s7", uuid, "/private/var/agent-workvm")

    def result(found: Volume | Exception | None, fstab: str | None = entry) -> tuple[str, str, object]:
        done = check(found, fstab)
        return done.result, done.detail, done.value

    assert check(None, slots=0) == checks.Check("workvm_volume", "ok", "off")
    assert checks.check_workvm_volume(config(True), 2, lambda: None, lambda: "") == checks.Check(
        "workvm_volume", "ok", "self"
    )
    assert result(here) == ("ok", "mounted", "/var/agent-workvm")
    assert result(RunnerError("workvm_volume", "diskutil")) == ("fail", "unreadable", None)
    assert result(None) == ("fail", "missing", "AgentWorkVM")
    assert result(Volume("disk3s7", uuid, "/Volumes/AgentWorkVM")) == ("fail", "not_mounted", "/Volumes/AgentWorkVM")
    assert result(Volume("disk3s7", uuid, "")) == ("fail", "not_mounted", "-")
    assert result(here, "") == ("warn", "fstab_missing", "/var/agent-workvm")
    assert result(here, "UUID=OTHER /var/agent-workvm apfs rw\n") == ("warn", "fstab_missing", "/var/agent-workvm")
    assert result(here, None) == ("warn", "fstab_unreadable", "/etc/fstab")
    options = checks.DoctorOptions()
    if sys.platform == "darwin":
        found = options.volume()
        assert found is None or isinstance(found, Volume)
    else:  # no diskutil outside macOS (the runner device is a Mac): the volume is unreadable, never guessed
        with pytest.raises(RunnerError, match="workvm_volume"):
            options.volume()
    assert isinstance(options.fstab(), str | None)


def test_the_boundary_of_the_work_vms_fails_without_a_running_watcher() -> None:
    """HOT-57: after the update the watcher's LaunchDaemon was not loaded and `doctor` said nothing. Now the check
    fails when no watcher runs (no fresh state), when the watcher reports a problem, and when the live filter does not
    match the rendered anchor."""
    from types import SimpleNamespace  # noqa: PLC0415
    from typing import cast  # noqa: PLC0415

    from agent_runner.config import Config  # noqa: PLC0415
    from agent_runner.workvm.firewall import Status  # noqa: PLC0415

    def config(self_mode: bool = False) -> Config:
        return cast(Config, SimpleNamespace(workvm_slots_self=self_mode))

    asked: list[str] = []

    def check(state: str | None, status: Status | None, slots: int = 2, self_mode: bool = False) -> tuple[Any, ...]:
        def boundary() -> Status | None:
            asked.append("boundary")
            return status

        done = checks.check_workvm_boundary(config(self_mode), slots, lambda: state, boundary)
        assert done.name == "workvm_boundary"
        return done.result, done.detail, done.value

    holds = Status((), "utun4")
    assert check(None, holds, slots=0) == ("ok", "off", None)
    assert check(None, holds, self_mode=True) == ("ok", "self", None)
    assert asked == []
    assert check(None, holds) == ("fail", "watcher_down", None)  # the incident
    assert check("unhooked", holds) == ("fail", "watcher_unhooked", None)
    assert asked == []  # the watcher is read first
    assert check("ok utun4", None) == ("fail", "unreadable", None)
    assert check("ok -", Status(("anchor_mismatch", "table_stale"), None)) == (
        "fail",
        "anchor_mismatch",
        "anchor_mismatch,table_stale",
    )
    assert check("ok -", Status((), None)) == ("warn", "no_internet", None)
    assert check("ok utun4", holds) == ("ok", "internet", "utun4")
    options = checks.DoctorOptions()
    assert options.boundary is None
    assert isinstance(options.watcher_state(), str | None)


def test_doctor_reads_the_boundary_of_the_installed_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace  # noqa: PLC0415
    from typing import cast  # noqa: PLC0415

    from agent_runner.config import Config  # noqa: PLC0415
    from agent_runner.doctor import cli as doctor_cli  # noqa: PLC0415
    from agent_runner.vm import capacity as capacity_module  # noqa: PLC0415
    from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
    from agent_runner.workvm.firewall import Status  # noqa: PLC0415

    config = cast(
        Config,
        SimpleNamespace(workvm_slots_self=False, memory_reserve_mib=None, vm_prefix="dfx-", workvm_ssh_port_base=47200),
    )
    seen: list[Any] = []
    monkeypatch.setattr(capacity_module, "physical_memory_mib", lambda: 4096 + 3 * 8400)
    monkeypatch.setattr(workvm_service, "installed_slots", lambda slots: slots[:2])

    def boundary_status(slots: Any) -> Status:
        seen.append(slots)
        return Status((), None)

    monkeypatch.setattr(workvm_service, "boundary_status", boundary_status)
    assert doctor_cli.read_boundary(config) == Status((), None)
    assert seen == [[(0, "dfx-wvm00", 47200), (1, "dfx-wvm01", 47201)]]


def test_the_fstab_reads_as_empty_when_missing_and_as_none_when_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agent_runner.workvm import volume  # noqa: PLC0415

    monkeypatch.setattr(volume, "FSTAB", str(tmp_path / "fstab"))
    assert checks.read_fstab() == ""
    (tmp_path / "fstab").write_text("x\n")
    assert checks.read_fstab() == "x\n"
    (tmp_path / "fstab").write_bytes(b"\xff\xfe")
    assert checks.read_fstab() is None
    monkeypatch.setattr(volume, "FSTAB", str(tmp_path))
    assert checks.read_fstab() is None
