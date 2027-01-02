"""Checks of `agent-runner doctor` (05-runner.md section 1.2; 03-api.md sections 1 and 6.1).

Every check yields one `Check(name, result, detail, value)`: result `ok`, `warn` or `fail`, a closed `detail` code
and an optional value (versions, counts, seconds; never a secret). The order is fixed:

- `os`: ok for `darwin` (the only supported OS, KONZEPT section 3); fail `unsupported` otherwise.
- `lima`: ok for `limactl` >= 2.3.0; fail `lima_missing` / `lima_version`.
- `vz`: ok when `limactl info` lists the `vz` VM type; fail `vz_unavailable`.
- `postgresql`: ok when the runner store answers and the running server asks for the password at a login of the
  role `agent` without it (value `auth=scram-sha-256`; `store.cluster.store_auth` over the DSN of the opened store,
  05 section 1.4); fail `store_auth` when the server lets the role in without a password (value `auth=none`) or gives
  neither answer (value `auth=unknown`); warn `store_missing` before the first `run`/`enroll`; fail
  `store_unavailable`.
- `store_connections` (HOT-40): the running daemon's store connections as the server sees them (`pg_stat_activity`):
  ok `free`; warn `saturated` when every connection of its pool is busy (the size the daemon stored at its start,
  `store.pool.SIZE_KEY`), warn `outbox_lock_waits` when `store.pool.LOCK_WAITS_WARN` or more of them wait for the
  outbox lock (`pg_locks`: exactly the key `sync.outbox.LOCK_ID`, no other advisory lock); value
  `busy=<n>/<size>,lock_waits=<n>`. Warn `unknown` when the store cannot be read.
- `golden`: ok with a `ready` golden image; fail `no_golden`.
- `guest_stand` (HOT-38): ok `supported` (value: the VMs); warn `guest_unsupported` (value: the VMs whose guest is
  below the runner's minimum while the current golden reaches it, `vm.guest_stand`).
- `golden_disk` (HOT-38): ok `measured` (value: MiB of all golden instances); warn `unused` (value: the goldens the
  clean-up removes: not current, no VM, not being built).
- `stopped_vms` (`doctor.storage`): the stopped VMs a cause keeps from the switch to the newest golden (ADR-093 section
  1), with their bytes, the causes with the oldest `since` of each, and the goldens only they keep. Ok `none` / `held`;
  warn `held_too_long` when a cause is older than the hub's `decisions.vm_held_warn_s`, `after_unknown` while the hub
  sent no such figure, `unknown` when the store cannot be read. It never deletes anything.
- `disk_room` (`doctor.storage`): ok `room` while the free disk takes beside its reserve the larger of one more VM start
  (`vm.diskfit`, the rule of the device's last check and of the hub; the switch to a new golden needs it as well) and
  the build of a golden (`vm.golden.BUILD_DISK_GIB`); warn `low` when it does not, or `unreadable`. Value
  `free_mib=<n>,room_mib=<n>,needed_mib=<n>,build_mib=<n>`.
- `landlock`: ok for Landlock ABI >= 4 in the golden's build record; warn `record_missing`; fail for ABI < 4.
- `login_cli`: the host program of the subscription login (`LOGIN_ARGV`, default `claude setup-token`, 05 section
  11.2), looked up with the login's own `relay.resolve` in the daemon's `PATH` (the `PATH` of the installed
  LaunchDaemon plist; without a plist the caller's); fail `login_cli_missing` when it is missing or cannot be
  executed. For the default command `claude --version` runs with a time limit in a temporary directory with the
  login's allow-list environment (`relay.login_env`; no profile of an account is read): fail `login_cli_missing` when
  it cannot start or exits with a failure; ok with the version when it equals the Claude Code pin of the golden build
  (`images/versions.json` through `golden.load_source`); warn `version_mismatch` (value: the version found),
  `version_unknown` (no answer within the limit, or no version in the output) or `pin_missing` (the pin cannot be
  read; value: the version found). A different `LOGIN_ARGV` (a test double) is only checked for being executable: ok
  `executable`. It stays until the strip of ADR-538 (step P6), while the login still runs on the device.
- `program_login_cli`: the host program of the second agent program's subscription login (`config.PROGRAM_LOGIN_ARGV`,
  fixed in the code and no device setting: the pinned build the installation put at `host/bin/codex`,
  `install.hosttools.ensure_program`; `program.login` takes the first program's paths only, ADR-1027 amendment
  decision A), as `login_cli`: resolved with `relay.resolve` (an absolute program, never looked up in a `PATH`); ok
  `stripped` when it is absent (no file at its path) on a device without the login browser (`<home>/ms-playwright`:
  stripped per rule E-62, the release brings no login program back, `scripts/release/runner_update.py`
  `program_login`); fail `program_login_cli_missing` when it is missing elsewhere, cannot be executed, cannot start or
  exits with a failure;
  `<program> --version` runs like the login's version check of `login_cli`, ok `version` when it equals the golden's
  pin (`images/versions.json` `codex`), else warn `version_mismatch`, `version_unknown` or `pin_missing` as there.
- `hardware_only` (rule E-62, ADR-538 section 6): a runner device is only hardware. Ok `clean` when none of the items
  below is left on the device; warn `credential_functions` otherwise, the value naming each item left
  (never a value of it): `setting:<NAME>` for every setting of `CREDENTIAL_SETTINGS` set in the caller's environment or
  in the installed LaunchDaemon plist, `program:<name>` for every login program of `LOGIN_PROGRAMS` (`claude`,
  `codex`) in the daemon's `PATH` (the plist's, without a plist the caller's) or in the directory of the second
  program's fixed login command, and `program:codex` also while a build folder `codex-<sha12>` of the installation is
  left in the directory above it (`host/`, `install.hosttools`: deleting only the link `host/bin/codex` leaves the
  binary there), `extra:login` while the `login` extra is importable,
  `browser:chromium` while `<home>/ms-playwright` (`login.profile.BROWSERS_DIR`) exists, and `store:<table>` for every
  table of `CREDENTIAL_TABLES` with a row and `store:scope_key` for a held credential or platform key, and
  `store:unknown` when a store exists but cannot be read (so `clean` always means the tables were looked at). It warns
  until the strip of ADR-538 step P6. It does not see a file whose setting is gone, a Chromium elsewhere, a login
  program outside that `PATH`, the settings of a plist that cannot be read (read like a missing plist) or the App key
  file of the CI controller (named in its own configuration); the strip procedure checks those by hand
  (runner-installation.md section 7). Ok `central_executor` only on a central executor (ADR-538 section 1), where the
  credential functions belong: the signed `GET /v1/device/state` of the `hub` check verifies with the pinned hub key,
  and a central certificate of its section `central` verifies under the configured root key and names this device,
  which the platform log of the store - verified again under the root key, not stopped - certifies at or before the
  certificate's `seq` with exactly this device's keys (`central_named`, the check of `central.role.names`). Otherwise
  the listing above.
- `hub`: ok when a signed `GET /v1/device/state` verifies with the pinned hub key (value `active` or
  `pending_certification`); not enrolled: warn `not_enrolled` when `GET /v1/config` answers; fail with the closed code
  otherwise (`hub_unreachable`, `response_unsigned`, `key_revoked`, ...).
- `clock`: ok for a skew against the hub's `hub_time` below 5 s; warn `no_hub_time`; fail `skew_seconds`. The skew is
  how far `hub_time` lies outside the round trip of the signed request (`round_trip_skew`): the hub stamps it before
  it builds the desired state, so the time it builds and sends the answer is no skew.
- `textfile`: ok when the textfile directory is writable or the sink is off; fail `textfile_unwritable`.
- `operator_subscriptions` (ADR-538): ok `off` without the former settings of the operator's token files
  (`config.TOKEN_FILE_NAMES`); warn `token_files_ignored` when one is still set - a token file is no subscription and
  no access any more, and the daemon reads none - with what replaces the files as the value
  (`config.TOKEN_FILES_REPLACED`: a further subscription with `use: pool`, runbooks/operator-subscriptions.md). No
  directory is read and no file is deleted; no organization is shown.
- `operator_github` (KOR-27, ADR-053): ok `off` without the setting, ok `usable` when the operator's GitHub token
  file passes the checks of every connect (`github.operator`), else warn with the reason (`missing`, `directory`,
  `not_regular`, `owner`, `mode`, `unreadable`, `format`): connects of approved users fail until it is fixed, the
  daemon runs on; `value` is `OPERATOR_GITHUB_ORG` when set (KOR-47). Never the
  token, the account or the approved users.
- `test_mode`: ok for `AGENT_RUNNER_TEST_MODE=0`; warn `test_mode_on` (production MUST run with 0).
- `workvm_volume` (HOT-25): ok `off` without work VM slots, ok `self` in self mode (no slot accounts), ok `mounted`
  when the volume `AgentWorkVM` (found by name in `diskutil list`) hangs at `/var/agent-workvm` and `/etc/fstab`
  names it by its UUID as the only entry for that path (value: the path); fail `missing` (no such volume),
  `not_mounted` (it hangs elsewhere, value: where, `-` when unmounted; after a restart without the entry it hangs
  under `/Volumes`) or `unreadable` (diskutil's answer); warn `fstab_missing` (an installation before HOT-25: the
  next restart would move it) or `fstab_unreadable`. Remedy: run `workvm install` again as root; it mounts the volume
  back and writes the entry.
- `workvm_image` (HOT-60): ok `off` without work VM slots, ok `current` (value: the image) when the newest `ready` work
  image carries the source tag of the runner's own `images/` (`workvm.image.source_tag`); warn `outdated` (value
  `<image>:source=<tag>`), `no_image` (value: the tag), `source_unreadable` or `unknown` (the store cannot be read,
  as `workvm_queue`). Remedy: `agent-runner workvm image build` (the root maintenance does it by itself).
- `workvm_boundary` (HOT-57): ok `off` / `self` as `workvm_volume`; fail `watcher_down` when the watcher of the
  boundary does not run (its state file is missing or older than `firewall.STATE_FRESH_SECONDS`), `watcher_unhooked` /
  `watcher_unordered` / `watcher_state` for its own findings, `unreadable`, or the first problem of the boundary check
  (`anchor_mismatch`, `not_hooked`, ...; value: every problem); warn `no_internet` while the boundary holds without
  the Cloudflare client; ok `internet` (value: the tunnel interface). Remedy: `workvm install` again as root; the
  maintenance daemon also loads an installed but unloaded watcher again within 15 minutes.
- `service_throttle` (HOT-61): the installed LaunchDaemon plist of the runner; ok `interactive` with `ProcessType`
  `Interactive` (no launchd limits), ok `no_service` without a plist; warn `throttled` otherwise (value: the
  `ProcessType`, `default` without the key: launchd throttles CPU and I/O of the runner, its PostgreSQL and the Lima
  host agents it starts). Remedy: install or update the runner again; the store restarts under the new plist.
- `open_files` (HOT-61): the soft limit of open files the daemon set at its last start and its need
  (`agent_runner.files`, stored under `files.STATE_KEY`); ok `enough`, fail `too_small` (the limit is below the need),
  warn `unknown` (no daemon start of this version yet, or the store cannot be read); value `limit=<n>,need=<n>`.
- `workvm_queue` (owner, 2026-12-03): ok `empty` / `moving`, fail `stuck` when a work VM request has waited longer
  than 60 s (value `waiting=<n>,oldest_s=<s>`, for `stuck` also `,granted_s=<s>`: the seconds since the queue last
  granted a request its VM - new, pooled or resumed, `runner.sync_state` `workvm_granted`; `none` before the first;
  a fact the device reports, ADR-953: the runner release's preflight judges whether such a queue still moves); warn
  `unknown` without the store. The release's operational check runs it after the restart; the runner log names what
  held a request back (`runner.alert workvm_start_wait`).
- `sync`: ok when nothing waits for an operator; one fail per marker: `device_revoked`, `sync_fatal`
  (`origin_seq_conflict`, ...), `platform_stopped`, `org_stopped`. An `origin_seq_conflict` a power cut left behind
  repairs itself (`sync.push`), unless nothing proves what the hub has (`unproven`, `unsettled` in the runner's log).

The `sync` failures are the conditions that need an operator (05 section 2.3, decisions/RUN-03.md item 11):
`agent-runner doctor --clear <name>` removes the persisted marker after the cause was dealt with; the running daemon
keeps its in-memory state, so it takes effect at the next daemon start.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
from psycopg import sql

from agent_runner import config as runner_config
from agent_runner import files
from agent_runner.central import role
from agent_runner.config import (
    DEFAULT_LOGIN_ARGV,
    PREFIX,
    TOKEN_FILE_NAMES,
    TOKEN_FILES_REPLACED,
    Config,
    check_platform,
)
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import verify_platform_log
from agent_runner.doctor import storage
from agent_runner.encoding import b64u_decode
from agent_runner.enroll.platform import fetch_hub_config
from agent_runner.errors import RunnerError
from agent_runner.github import operator as operator_github
from agent_runner.identity import Identity
from agent_runner.install.layout import RUNNER_PROCESS_TYPE
from agent_runner.login.profile import BROWSERS_DIR, extra_installed
from agent_runner.login.relay import LoginFailed, login_env, resolve, resolved
from agent_runner.orgs.book import PLATFORM_STOP as PLATFORM_STOPPED
from agent_runner.store import pool as store_pool
from agent_runner.store.cluster import AUTH_METHOD
from agent_runner.sync.http import HubClient, HubRefusal, HubTransportError
from agent_runner.sync.outbox import LOCK_ID as OUTBOX_LOCK_ID
from agent_runner.vm import diskfit, guest_stand
from agent_runner.vm import golden as golden_module
from agent_runner.vm import lima as lima_module
from agent_runner.workvm import firewall, volume
from agent_runner.workvm import image as workvm_image
from agent_runner.workvm.accounts import HOME_ROOT, VOLUME_NAME
from agent_runner.workvm.manager import SLOW_QUEUE_SECONDS
from agent_runner.workvm.records import GRANTED_KEY

OK = "ok"
WARN = "warn"
FAIL = "fail"
SERVICE_THROTTLE = "service_throttle"
OPEN_FILES = "open_files"
MAX_SKEW_S = 5
MIN_LANDLOCK_ABI = 4
MIB = 1024 * 1024
STATE_TARGET = "/v1/device/state"
OPERATOR_KEYS = ("sync_fatal", "platform_stopped")
ORG_STOPPED = "org_stopped_"
REVOKED = "device_revoked"
REMOVED = "device_removed"
LOGIN_CLI = "login_cli"
PROGRAM_LOGIN_CLI = "program_login_cli"
PROGRAM_PIN = "codex"
"""The second program's pin in `images/versions.json` (the golden's build, `install.hosttools.ensure_program`)."""
OPERATOR_SUBSCRIPTIONS = "operator_subscriptions"
LOGIN_VERSION_TIMEOUT_S = 10.0
_CLI_VERSION_RE = re.compile(r"(?<![\w.])(\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(?![\w.-])")
"""The first `X.Y.Z[-pre]` of `claude --version` (`2.1.330 (Claude Code)`)."""
FAILED_EXIT = "failed"
"""`login_cli_version`: the command ended with a failure exit."""
HARDWARE_ONLY = "hardware_only"
CREDENTIAL_SETTINGS = (
    "OPENROUTER_KEY_FILE",
    "OPENROUTER_MANAGEMENT_KEY_FILE",
    "DFX_KEY_MAX_HEADROOM_USD",
    "DFX_KEY_MAX_PER_ORG",
    "DFX_KEY_MAX_KEYS",
    "DFX_KEY_MAX_USD_PER_DAY",
    "OPERATOR_GITHUB_TOKEN_FILE",
    "OPERATOR_GITHUB_USERS",
    "OPERATOR_GITHUB_ORG",
    "LOGIN_ARGV",
    "SUBSCRIPTION_LOGIN_ARGV",
    "LOGIN_AUTOMATION",
    "LOGIN_SANDBOX",
    "CLAUDE_TOKEN_URL",
    "CLAUDE_OAUTH_CLIENT_ID",
    "ANTHROPIC_USAGE_URL",
    "GITHUB_CLIENT_ID",
    "GITHUB_OAUTH_CLIENT_ID",
    "GITHUB_APP_SLUG",
    "MODEL_UPSTREAM_ANTHROPIC",
    "MODEL_UPSTREAM_OPENROUTER",
    "GITHUB_API_URL",
    "GITHUB_WEB_URL",
    "MAC_MDM_COMMAND",
)
"""The settings of credential functions that ADR-538 section 6 moves to the central executor (`MAC_MDM_COMMAND`: the
operator's MDM connector of the dedicated Macs, which calls the MDM's API with the operator's credential)."""
LOGIN_PROGRAMS = ("claude", "codex")
"""Login programs a runner device does not need (ADR-538 section 1): the first program's and the second program's,
looked up in the daemon's `PATH` and in the directory of the second program's fixed login command
(`config.PROGRAM_LOGIN_ARGV`)."""
CREDENTIAL_TABLES = (
    "credential_cache",
    "github_identity_cache",
    "github_minted",
    "subscription_cache",
    "subscription_generation",
    "program_renewal",
    "subscription_renewal",
    "credential_renewal",
    "login_refusal",
    "operator_binding",
    "operator_origin",
    "operator_github_user",
    "mailbox_seen",
    "access_limit",
    "dfx_key",
    "dfx_key_issued",
    "orchestrator_state",
    "central_kept_copy",
    "central_kept_params",
    "central_ended",
)
"""Store tables that hold credentials or the state of a credential function (tokens, records, bindings and origins of
the operator pool, the operator's GitHub users, the seen mailbox records, the used-up and blocked accesses a release
before ADR-818 kept on the device (`access_limit`: no longer read or written, the hub keeps the limits), DFX keys, the
state of a hosted orchestrator with its agent key sealed under the owner's `CK`, a central executor's sealed copies of
the results and pre-check items of handed-over operations and the operations it ended); with them the `scope_key` rows
of the scopes `cred` and `platform` (ADR-538 section 6)."""
_MS_TIME_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{3})Z")


@dataclass(frozen=True)
class Check:
    name: str
    result: str
    detail: str
    value: str | int | None = None


@dataclass
class DoctorOptions:
    """Injectable parts (tests): hub transport, wall clock, `limactl` runner (default: the one on `PATH`), time limit
    of the login command's version query, whether the `login` extra is importable."""

    transport: httpx.AsyncBaseTransport | None = None
    wall: Callable[[], float] = time.time
    limactl: lima_module.LimactlRun | None = None
    login_timeout: float = LOGIN_VERSION_TIMEOUT_S
    login_extra: Callable[[], bool] = extra_installed
    volume: Callable[[], volume.Volume | None] = field(default_factory=lambda: find_volume)
    fstab: Callable[[], str | None] = field(default_factory=lambda: read_fstab)
    watcher_state: Callable[[], str | None] = field(default_factory=lambda: firewall.read_state)
    boundary: Callable[[Config], firewall.Status | None] | None = None
    """The boundary check of the installed slots (None: `doctor.cli.read_boundary`)."""
    container: Callable[[str], str | None] | None = None
    """The readiness of the login container's image (None: `doctor.cli.container_ready`)."""
    disk: Callable[[Path], diskfit.Figures | None] = storage.measure
    """The free space of the device's volumes, by the Lima home of its VMs."""


def find_volume() -> volume.Volume | None:
    return volume.find(volume.run_command)


def read_fstab() -> str | None:
    """`/etc/fstab` (world-readable): empty when the file does not exist, None when it cannot be read."""
    try:
        return Path(volume.FSTAB).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        return None


@dataclass
class StoreFacts:
    """What the checks read from the store."""

    exists: bool = True
    """False when the runner has no store yet (before the first `run` or `enroll`)."""
    reachable: bool = False
    golden: str | None = None
    state: dict[str, str] = field(default_factory=dict)
    connections: dict[str, tuple[int, int]] = field(default_factory=dict)
    """`application_name` -> (connections not idle, connections waiting for the outbox lock) of the running daemon."""
    goldens: list[guest_stand.GoldenUse] = field(default_factory=list)
    """Every golden version with its VMs and disk space (`vm.guest_stand.golden_uses`, HOT-38)."""
    held_vms: list[storage.HeldVm] = field(default_factory=list)
    """The stopped VMs a cause keeps from the golden switch (`doctor.storage.read_held`)."""
    work_image: str | None = None
    """The newest `ready` work image (`runner.workvm_image`, HOT-60)."""
    workvm_waiting: tuple[int, int] = (0, 0)
    """The work VM requests waiting in the queue now (`runner.workvm_wait` without a hold) and the seconds the oldest of
    them has waited."""
    workvm_granted_s: int | None = None
    """The seconds since the queue last granted a request its VM - a new VM, a pool entry or a stopped VM started
    again (`runner.sync_state` key `workvm.records.GRANTED_KEY`, written by the daemon at every grant); None before the
    first. A fact the doctor reports with `stuck` (ADR-953); it judges nothing by it."""
    credentials: list[str] = field(default_factory=list)
    """The credential tables with a row (`CREDENTIAL_TABLES`, then `scope_key`), rule E-62."""
    platform_entries: list[object] = field(default_factory=list)
    """The stored copy of the platform log (`runner.platform_log_entry`, by `seq`), for `central_named` to verify."""


WORKVM_QUEUE = "workvm_queue"


def check_workvm_queue(facts: StoreFacts) -> Check:
    """`workvm_queue` (owner, 2026-12-03: no session waits minutes for a work VM; the release's operational check runs
    it after the restart): ok `empty` when no work VM request waits, ok `moving` while the oldest has waited at most
    `SLOW_QUEUE_SECONDS` (the bound of the runner's own alarm), fail `stuck` when it waited longer (value
    `waiting=<n>,oldest_s=<s>`, for `stuck` also `,granted_s=<s>`: the time since the queue's last grant, `none` before
    the first - a fact for the runner release's preflight, which judges whether such a queue still moves, ADR-953);
    warn `unknown` when the store cannot be read. The runner log names what held it back (`runner.alert
    workvm_start_wait`)."""
    if not facts.reachable:
        return Check(WORKVM_QUEUE, WARN, "unknown")
    waiting, oldest = facts.workvm_waiting
    value = f"waiting={waiting},oldest_s={oldest}"
    if waiting == 0:
        return Check(WORKVM_QUEUE, OK, "empty", value)
    if oldest > SLOW_QUEUE_SECONDS:
        granted = facts.workvm_granted_s
        return Check(WORKVM_QUEUE, FAIL, "stuck", f"{value},granted_s={'none' if granted is None else granted}")
    return Check(WORKVM_QUEUE, OK, "moving", value)


def check_os(platform: str, env: Mapping[str, str] | None = None, machine: str | None = None) -> Check:
    """`os`: macOS, or the central executor's Linux aarch64 host that `LOGIN_SANDBOX=container` names
    (`config.check_platform`)."""
    if platform == "darwin":
        return Check("os", OK, "supported", "darwin")
    try:
        check_platform(platform, env, machine)
    except RunnerError:
        return Check("os", FAIL, "unsupported", platform)
    return Check("os", OK, "supported", "linux-container")


LOGIN_CONTAINER = "login_container"


def check_login_container(config: Config, ready: Callable[[str], str | None]) -> Check:
    """`login_container` (the central executor's Linux host only): the Docker engine and the image of the login
    containers carry a login (`login.container.ready`; `ready(image)` answers None or the refusal's reason)."""
    image = config.login_container_image
    reason = "image_unset" if image is None else ready(image)
    if reason is not None:
        return Check(LOGIN_CONTAINER, FAIL, reason)
    return Check(LOGIN_CONTAINER, OK, "ready")


def check_lima(limactl: lima_module.LimactlRun) -> Check:
    client = lima_module.Lima(limactl)
    try:
        found = client.check_version()
    except lima_module.LimaVersionError:
        return Check("lima", FAIL, "lima_version")
    except lima_module.LimaError:
        return Check("lima", FAIL, "lima_missing")
    return Check("lima", OK, "version", ".".join(str(part) for part in found))


def check_vz(limactl: lima_module.LimactlRun) -> Check:
    done = limactl(["info"], 30.0)
    try:
        info = json.loads(done.stdout) if done.returncode == 0 else None
    except ValueError:
        info = None
    types = info.get("vmTypes") if isinstance(info, dict) else None
    if isinstance(types, list) and "vz" in types:
        return Check("vz", OK, "available")
    return Check("vz", FAIL, "vz_unavailable")


def read_store(dsn: str | None, lima_home: Path | None = None) -> StoreFacts:
    """The facts of the store; the golden figures only with the Lima home of the instances (`lima_home`)."""
    if dsn is None:
        return StoreFacts(exists=False)
    try:
        with psycopg.connect(dsn) as conn:
            row = conn.execute(
                "SELECT version FROM runner.golden WHERE state = 'ready' ORDER BY built_at DESC NULLS LAST, version"
                " DESC LIMIT 1"
            ).fetchone()
            state = {str(key): str(value) for key, value in conn.execute("SELECT key, value FROM runner.sync_state")}
            connections = {
                str(name): (int(busy), int(waits))
                for name, busy, waits in conn.execute(
                    "SELECT a.application_name, count(*) FILTER (WHERE a.state <> 'idle'),"
                    " count(*) FILTER (WHERE EXISTS (SELECT 1 FROM pg_locks l WHERE l.pid = a.pid"
                    " AND l.locktype = 'advisory' AND NOT l.granted AND l.classid::bigint = 0"
                    " AND l.objid::bigint = %s AND l.objsubid = 1))"
                    " FROM pg_stat_activity a WHERE a.datname = current_database() AND a.pid <> pg_backend_pid()"
                    " GROUP BY a.application_name",
                    (OUTBOX_LOCK_ID,),
                )
            }
            goldens = [] if lima_home is None else guest_stand.golden_uses(conn, lima_home)
            held_vms = [] if lima_home is None else storage.read_held(conn, lima_home)
            table = conn.execute("SELECT to_regclass('runner.workvm_image')").fetchone()
            work = (
                conn.execute(
                    "SELECT name FROM runner.workvm_image WHERE state = 'ready' ORDER BY built_at DESC LIMIT 1"
                ).fetchone()
                if table is not None and table[0] is not None
                else None
            )
            waiting = conn.execute(
                "SELECT count(*), COALESCE(EXTRACT(EPOCH FROM now() - min(since)), 0)::bigint"
                " FROM runner.workvm_wait WHERE until IS NULL AND kind <> 'session'"
            ).fetchone()
            started = conn.execute(
                "SELECT max(EXTRACT(EPOCH FROM now())::bigint - value::bigint) FROM runner.sync_state"
                " WHERE key = %s AND value ~ '^[0-9]{1,12}$'",
                (GRANTED_KEY,),
            ).fetchone()
            credentials = held_credentials(conn)
            entries = [
                parse_json(str(found[0]).encode("ascii"))
                for found in conn.execute("SELECT entry_text FROM runner.platform_log_entry ORDER BY seq")
            ]
    except psycopg.Error:
        return StoreFacts()
    assert waiting is not None  # an aggregate always has its row
    assert started is not None
    return StoreFacts(
        reachable=True,
        golden=None if row is None else str(row[0]),
        state=state,
        connections=connections,
        goldens=goldens,
        held_vms=held_vms,
        work_image=None if work is None else str(work[0]),
        workvm_waiting=(int(waiting[0]), int(waiting[1])),
        workvm_granted_s=None if started[0] is None else max(int(started[0]), 0),
        credentials=credentials,
        platform_entries=entries,
    )


def held_credentials(conn: psycopg.Connection[Any]) -> list[str]:
    """The credential tables of the store that hold a row (`CREDENTIAL_TABLES`), then `scope_key` when a credential key
    or a platform key is held (rule E-62)."""
    held = []
    for table in CREDENTIAL_TABLES:
        query = sql.SQL("SELECT EXISTS (SELECT 1 FROM runner.{})").format(sql.Identifier(table))
        if _exists(conn.execute(query).fetchone()):
            held.append(table)
    keys = conn.execute("SELECT EXISTS (SELECT 1 FROM runner.scope_key WHERE scope IN ('cred', 'platform'))")
    if _exists(keys.fetchone()):
        held.append("scope_key")
    return held


def _exists(row: tuple[Any, ...] | None) -> bool:
    return bool(row and row[0])


def check_store(facts: StoreFacts, auth: str) -> Check:
    """`postgresql` (module docstring); `auth` is `store.cluster.store_auth` of the runner's cluster."""
    if not facts.exists:
        return Check("postgresql", WARN, "store_missing")
    if not facts.reachable:
        return Check("postgresql", FAIL, "store_unavailable")
    if auth != AUTH_METHOD:
        return Check("postgresql", FAIL, "store_auth", f"auth={auth}")
    return Check("postgresql", OK, "reachable", f"auth={AUTH_METHOD}")


def check_store_connections(facts: StoreFacts) -> Check:
    """The daemon's store connections (HOT-40): its pools are full (`saturated`) or `store.pool.LOCK_WAITS_WARN` or
    more connections wait for the outbox lock (`outbox_lock_waits`); value `busy=<n>/<size>,lock_waits=<n>`."""
    if not facts.reachable:
        return Check("store_connections", WARN, "unknown")
    sizes = facts.state.get(store_pool.SIZE_KEY, "").split()
    size = int(sizes[0]) if sizes and sizes[0].isdigit() else None
    busy, waits = facts.connections.get(store_pool.NAME, (0, 0))
    value = f"busy={busy}/{size if size is not None else '-'},lock_waits={waits}"
    if size is not None and busy >= size:
        return Check("store_connections", WARN, "saturated", value)
    if waits >= store_pool.LOCK_WAITS_WARN:
        return Check("store_connections", WARN, "outbox_lock_waits", value)
    return Check("store_connections", OK, "free", value)


def check_golden(facts: StoreFacts) -> Check:
    if facts.golden is None:
        return Check("golden", FAIL, "no_golden")
    return Check("golden", OK, "ready", facts.golden)


def check_guest_stand(facts: StoreFacts) -> Check:
    """`guest_stand` (HOT-38): ok `supported` (value: the VMs) when no VM runs a guest below the runner's minimum while
    the current golden reaches it; warn `guest_unsupported` (value: those VMs) otherwise. The switch replaces such VMs
    once their sessions are paused; until then no session starts on them."""
    current = next((use for use in facts.goldens if use.current), None)
    enforced = current is not None and current.supported
    below = sum(use.vms for use in facts.goldens if not use.supported) if enforced else 0
    if below:
        return Check("guest_stand", WARN, "guest_unsupported", below)
    return Check("guest_stand", OK, "supported", sum(use.vms for use in facts.goldens))


def check_golden_disk(facts: StoreFacts) -> Check:
    """`golden_disk` (HOT-38): ok `measured` (value: the MiB of all golden instances) while no golden is unused; warn
    `unused` (value: their number) when goldens wait for the clean-up (the daemon removes them every 10 min; a release
    in progress keeps them)."""
    unused = sum(1 for use in facts.goldens if use.unused)
    if unused:
        return Check("golden_disk", WARN, "unused", unused)
    return Check("golden_disk", OK, "measured", sum(use.bytes or 0 for use in facts.goldens) // MIB)


def check_stopped_vms(facts: StoreFacts, after_s: int | None, wall: float) -> Check:
    """`stopped_vms` (`doctor.storage`); `after_s` is the hub's `decisions.vm_held_warn_s`, None without one."""
    if not facts.reachable:
        return Check(storage.STOPPED_VMS, WARN, "unknown")
    good, detail, value = storage.stopped_vms(
        facts.held_vms, facts.goldens, after_s, datetime.fromtimestamp(wall, tz=UTC)
    )
    return Check(storage.STOPPED_VMS, OK if good else WARN, detail, value)


def check_disk_room(figures: diskfit.Figures | None) -> Check:
    """`disk_room` (`doctor.storage`)."""
    good, detail, value = storage.disk_room(figures)
    return Check(storage.DISK_ROOM, OK if good else WARN, detail, value)


def check_landlock(facts: StoreFacts, records: Path) -> Check:
    if facts.golden is None:
        return Check("landlock", FAIL, "no_golden")
    try:
        document = json.loads((records / f"{facts.golden}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Check("landlock", WARN, "record_missing")
    build = document.get("build") if isinstance(document, dict) else None
    abi = build.get("landlock_abi") if isinstance(build, dict) else None
    if not isinstance(abi, int) or isinstance(abi, bool):
        return Check("landlock", WARN, "record_missing")
    return Check("landlock", OK if abi >= MIN_LANDLOCK_ABI else FAIL, "abi", abi)


def login_cli_version(program: str, timeout: float) -> str | None:
    """The version `program --version` reports, run like the login: in a new temporary directory (0700, removed
    afterwards) with `relay.login_env` as the complete environment and its own process group. `FAILED_EXIT` for a
    failure exit; None when it does not end within `timeout` seconds (the group is killed; a descendant that left the
    group and keeps the output open is waited for once more as long, then left) or prints no version; `OSError` when
    it cannot be started."""
    with tempfile.TemporaryDirectory(prefix="agent-runner-doctor-") as temporary:
        workdir = Path(temporary)
        for sub in ("home", "config", "tmp"):
            (workdir / sub).mkdir(mode=0o700)
        with subprocess.Popen(
            [program, "--version"],
            cwd=workdir,
            env=login_env(workdir, program),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            try:
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.communicate(timeout=timeout)
                return None
    if process.returncode != 0:
        return FAILED_EXIT
    match = _CLI_VERSION_RE.search(output.decode("utf-8", "replace"))
    return None if match is None else match.group(1)


def golden_pin(template: Path | None) -> str | None:
    """The Claude Code version the golden build pins (the same source as `image build`); None when unreadable."""
    try:
        return golden_module.load_source(template).claude_version
    except RunnerError:
        return None


def check_login_cli(config: Config, search_path: str, timeout: float) -> Check:
    try:
        program = resolve(config.login_argv, search_path)[0]
    except LoginFailed:
        return Check(LOGIN_CLI, FAIL, "login_cli_missing")
    if config.login_argv != DEFAULT_LOGIN_ARGV:
        return Check(LOGIN_CLI, OK, "executable")
    try:
        found = login_cli_version(program, timeout)
    except OSError:
        found = FAILED_EXIT
    if found == FAILED_EXIT:
        return Check(LOGIN_CLI, FAIL, "login_cli_missing")
    if found is None:
        return Check(LOGIN_CLI, WARN, "version_unknown")
    pin = golden_pin(config.golden_template)
    if pin is None:
        return Check(LOGIN_CLI, WARN, "pin_missing", found)
    return Check(LOGIN_CLI, OK, "version", found) if found == pin else Check(LOGIN_CLI, WARN, "version_mismatch", found)


def program_pin(template: Path | None) -> str | None:
    """The second program's version the golden build pins (`PROGRAM_PIN`); None when unreadable."""
    try:
        found = golden_module.load_source(template).versions.get(PROGRAM_PIN)
    except RunnerError:
        return None
    return found if isinstance(found, str) else None


def check_program_login_cli(config: Config, search_path: str, timeout: float) -> Check:
    """`program_login_cli` (module docstring); the lookup the login makes (`login.program_login`), which never uses
    `search_path` for the absolute fixed command."""
    missing = Check(PROGRAM_LOGIN_CLI, FAIL, "program_login_cli_missing")
    program = resolved(runner_config.PROGRAM_LOGIN_ARGV, search_path)  # the lookup of the feature `login.program` too
    if program is None:
        # absent on a stripped device (no login browser, rule E-62): the release brings no login program back; one
        # that is there and does not resolve (not executable) is a broken install, which the release installs again
        stripped = not _present(config.home / BROWSERS_DIR) and not _present(Path(runner_config.PROGRAM_LOGIN_ARGV[0]))
        return Check(PROGRAM_LOGIN_CLI, OK, "stripped") if stripped else missing
    try:
        found = login_cli_version(program, timeout)
    except OSError:
        found = FAILED_EXIT
    if found == FAILED_EXIT:
        return missing
    if found is None:
        return Check(PROGRAM_LOGIN_CLI, WARN, "version_unknown")
    pin = program_pin(config.golden_template)
    if pin is None:
        return Check(PROGRAM_LOGIN_CLI, WARN, "pin_missing", found)
    return Check(PROGRAM_LOGIN_CLI, *((OK, "version") if found == pin else (WARN, "version_mismatch")), found)


def _present(path: Path) -> bool:
    """Whether `path` exists; a path that cannot be examined counts as present (it may still hold the browser)."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _build_copies(host: Path, program: str) -> bool:
    """Whether `host` (the directory above the second program's fixed login command) holds a build folder
    `<program>-<sha12>` of the installation (`install.hosttools`): the binary stays there when only the link
    `host/bin/<program>` is deleted. A directory that cannot be read counts as holding one, as in `_present`."""
    try:
        return any(entry.name.startswith(f"{program}-") for entry in host.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def central_named(root: str | None, identity: Identity | None, state: StateRead, facts: StoreFacts) -> bool:
    """This device is a central executor by the hub's signed word and its own check (module docstring,
    `hardware_only`): never without an enrolled platform device, a root key, a verified answer of the hub, a platform
    log that verifies again or with a stopped one."""
    if root is None or identity is None or identity.device.kind != "platform" or state.answer is None:
        return False
    if not facts.platform_entries or PLATFORM_STOPPED in facts.state:
        return False
    try:
        platform = verify_platform_log(facts.platform_entries, root).state
    except CryptoError:
        return False
    return role.names(root, platform, state.answer, identity)


def check_hardware_only(
    env: Mapping[str, str],
    search_path: str,
    home: Path,
    facts: StoreFacts,
    login_extra: Callable[[], bool],
    *,
    central: bool = False,
) -> Check:
    """Rule E-62: what of a credential function is left on this device (module docstring). A central executor
    (`central`: `central_named`) is no runner device: the credential functions belong there."""
    if central:
        return Check(HARDWARE_ONLY, OK, "central_executor")
    left = [f"setting:{name}" for name in CREDENTIAL_SETTINGS if env.get(PREFIX + name, "")]
    login = Path(runner_config.PROGRAM_LOGIN_ARGV[0])
    programs = os.pathsep.join([search_path, str(login.parent)])
    copies = _build_copies(login.parent.parent, login.name)
    left += [
        f"program:{name}"
        for name in LOGIN_PROGRAMS
        if shutil.which(name, path=programs) is not None or (name == login.name and copies)
    ]
    if login_extra():
        left.append("extra:login")
    if _present(home / BROWSERS_DIR):
        left.append("browser:chromium")
    left += [f"store:{table}" for table in facts.credentials]
    if facts.exists and not facts.reachable:
        left.append("store:unknown")
    if left:
        return Check(HARDWARE_ONLY, WARN, "credential_functions", ",".join(left))
    return Check(HARDWARE_ONLY, OK, "clean")


def _ms_time(text: object) -> float | None:
    match = _MS_TIME_RE.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        return None
    year, month, day, hour, minute, second, milli = (int(part) for part in match.groups())
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=UTC).timestamp() + milli / 1000
    except ValueError:
        return None


async def _state(identity: Identity, options: DoctorOptions) -> Mapping[str, Any]:
    client = HubClient(
        hub_url=identity.device.hub_url,
        key_id="device." + uuid.UUID(identity.device.device_id).hex,
        signing_key=identity.keys.signing_key(),
        hub_key=b64u_decode(identity.device.hub_key),
        transport=options.transport,
        wall=options.wall,
    )
    try:
        return await client.request("GET", STATE_TARGET)
    finally:
        await client.aclose()


def _anonymous(config: Config, options: DoctorOptions) -> Check:
    """Not enrolled: is the configured hub reachable at all?"""
    if config.hub_url is not None:
        try:
            asyncio.run(fetch_hub_config(config.hub_url, options.transport))
        except RunnerError as error:
            return Check("hub", FAIL, error.code)
    return Check("hub", WARN, "not_enrolled")


@dataclass(frozen=True)
class StateRead:
    """One signed `GET /v1/device/state` of an enrolled device (`read_state`): the verified answer or why there is
    none, and the device clock before and after it."""

    answer: Mapping[str, Any] | None = None
    error: HubRefusal | HubTransportError | None = None
    sent: float = 0.0
    received: float = 0.0


def read_state(identity: Identity, options: DoctorOptions) -> StateRead:
    """The signed device state, read once for the `hub` and `clock` checks and for `central_named`."""
    sent = options.wall()
    try:
        answer = asyncio.run(_state(identity, options))
    except (HubRefusal, HubTransportError) as error:
        return StateRead(error=error, sent=sent, received=options.wall())
    return StateRead(answer=answer, sent=sent, received=options.wall())


def check_hub(
    config: Config, identity: Identity | None, options: DoctorOptions, read: StateRead
) -> tuple[Check, Check]:
    """The hub check and the clock check, from the signed device state `read` already (`read_state`; unused while the
    device is not enrolled)."""
    if identity is None:
        return _anonymous(config, options), Check("clock", WARN, "no_hub_time")
    found = read
    if isinstance(found.error, HubRefusal):
        return Check("hub", FAIL, found.error.code), Check("clock", WARN, "no_hub_time")
    if isinstance(found.error, HubTransportError):
        # an answer outside the signature window says the clocks differ by more than 120 s
        error = found.error
        clock = Check("clock", FAIL, "skew_seconds", ">120") if error.reason == "response_time_skew" else None
        return Check("hub", FAIL, error.reason), clock or Check("clock", WARN, "no_hub_time")
    answer = found.answer
    assert answer is not None  # `read_state` gives an answer or an error
    state = answer.get("state")
    hub = Check("hub", OK, "pinned_key", state if state in ("active", "pending_certification") else "unknown")
    hub_time = _ms_time(answer.get("hub_time"))
    if hub_time is None:
        return hub, Check("clock", WARN, "no_hub_time")
    skew = round_trip_skew(found.sent, found.received, hub_time)
    return hub, Check("clock", OK if abs(skew) < MAX_SKEW_S else FAIL, "skew_seconds", round(skew))


def round_trip_skew(sent: float, received: float, hub_time: float) -> float:
    """How far the device clock is off the hub's, judged against the round trip: the hub stamped `hub_time` somewhere
    between the request leaving (`sent`, device clock) and its answer arriving (`received`), so only the distance
    outside that window is skew. Positive: the device clock is ahead. The time the hub takes to build its answer and
    the transfer are no skew. A device clock that is really off still lies outside the window by its skew less at most
    the round trip: ahead less the time until the hub stamped `hub_time` (the request's way to the hub), behind less
    the time after it (the hub's build and the answer's way back)."""
    if hub_time < sent:
        return sent - hub_time
    if hub_time > received:
        return received - hub_time
    return 0.0


def check_textfile(directory: Path | None) -> Check:
    if directory is None:
        return Check("textfile", OK, "off")
    probe = directory / f".doctor-{secrets.token_hex(4)}.tmp"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        probe.unlink()
    except OSError:
        return Check("textfile", FAIL, "textfile_unwritable")
    return Check("textfile", OK, "writable")


def check_operator_subscriptions(config: Config) -> Check:
    if not set(config.ignored) & set(TOKEN_FILE_NAMES):
        return Check(OPERATOR_SUBSCRIPTIONS, OK, "off")
    return Check(OPERATOR_SUBSCRIPTIONS, WARN, "token_files_ignored", TOKEN_FILES_REPLACED)


def check_operator_github(config: Config) -> Check:
    result, detail = operator_github.check(config)
    return Check("operator_github", result, detail, config.operator_github_org)


def check_test_mode(test_mode: bool) -> Check:
    return Check("test_mode", WARN, "test_mode_on") if test_mode else Check("test_mode", OK, "off")


def check_workvm_volume(
    config: Config, slots: int, find: Callable[[], volume.Volume | None], fstab: Callable[[], str | None]
) -> Check:
    """The volume of the slot homes (HOT-25); `off` on a device whose RAM holds no work VM slot (`accounts.slot_count`:
    the RAM decides, there is no slot setting, ADR-059 addendum 4)."""
    if slots == 0:
        return Check("workvm_volume", OK, "off")
    if config.workvm_slots_self:
        return Check("workvm_volume", OK, "self")
    try:
        found = find()
    except RunnerError:
        return Check("workvm_volume", FAIL, "unreadable")
    if found is None:
        return Check("workvm_volume", FAIL, "missing", VOLUME_NAME)
    return _volume_in_place(found, fstab)


def _volume_in_place(found: volume.Volume, fstab: Callable[[], str | None]) -> Check:
    if not volume.same_place(found.mountpoint):
        return Check("workvm_volume", FAIL, "not_mounted", found.mountpoint or "-")
    text = fstab()
    if text is None:
        return Check("workvm_volume", WARN, "fstab_unreadable", volume.FSTAB)
    if volume.with_entry(text, found.uuid) is not None:
        return Check("workvm_volume", WARN, "fstab_missing", HOME_ROOT)
    return Check("workvm_volume", OK, "mounted", HOME_ROOT)


def check_workvm_image(facts: StoreFacts, slots: int, tag: str | None) -> Check:
    """The `ready` work image against the runner's own sources (`workvm.image.freshness`, HOT-60)."""
    if slots == 0:
        return Check("workvm_image", OK, "off")
    if not facts.reachable:  # the store says nothing about the image: no `no_image` on a guess
        return Check("workvm_image", WARN, "unknown")
    if tag is None:
        return Check("workvm_image", WARN, "source_unreadable")
    found = workvm_image.freshness(tag, facts.work_image)
    if found == workvm_image.MISSING:
        return Check("workvm_image", WARN, "no_image", tag)
    if found == workvm_image.OUTDATED:
        return Check("workvm_image", WARN, "outdated", f"{facts.work_image}:source={tag}")
    return Check("workvm_image", OK, "current", facts.work_image)


def check_workvm_boundary(
    config: Config,
    slots: int,
    watcher_state: Callable[[], str | None],
    boundary: Callable[[], firewall.Status | None],
) -> Check:
    """The network boundary of the work VMs (HOT-57): `off` without slots, `self` in self mode; fail when no watcher
    runs (no fresh state: `watcher_down`) or it reports a problem (`watcher_unhooked`, ...), or when the live filter
    does not match the rendered anchor (the first problem of `firewall.check`, value: all of them); ok `internet`
    (value: the tunnel interface) or warn `no_internet` (the boundary holds, the device's Cloudflare client is not
    connected)."""
    if slots == 0 or config.workvm_slots_self:
        return Check("workvm_boundary", OK, "off" if slots == 0 else "self")
    problem = firewall.state_problem(watcher_state())
    if problem is not None:
        return Check("workvm_boundary", FAIL, problem)
    status = boundary()
    if status is None or status.problems:
        found = ("unreadable",) if status is None else status.problems
        return Check("workvm_boundary", FAIL, found[0], ",".join(found) if status is not None else None)
    if status.egress is None:
        return Check("workvm_boundary", WARN, "no_internet")
    return Check("workvm_boundary", OK, "internet", status.egress)


def check_service_throttle(plist: Mapping[str, Any] | None) -> Check:
    """`service_throttle` (HOT-61, module docstring): whether launchd runs the runner's daemon unthrottled."""
    if plist is None:
        return Check(SERVICE_THROTTLE, OK, "no_service")
    found = plist.get("ProcessType")
    if found == RUNNER_PROCESS_TYPE:
        return Check(SERVICE_THROTTLE, OK, "interactive", found)
    return Check(SERVICE_THROTTLE, WARN, "throttled", found if isinstance(found, str) and found else "default")


def check_open_files(facts: StoreFacts) -> Check:
    """`open_files` (HOT-61, module docstring): the soft limit the daemon set at its last start against its need."""
    parts = facts.state.get(files.STATE_KEY, "").split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return Check(OPEN_FILES, WARN, "unknown")
    limit, needed = int(parts[0]), int(parts[1])
    value = f"limit={limit},need={needed}"
    if limit < needed:
        return Check(OPEN_FILES, FAIL, "too_small", value)
    return Check(OPEN_FILES, OK, "enough", value)


def check_sync(facts: StoreFacts) -> list[Check]:
    """One failure per marker that waits for an operator (none: one `ok`)."""
    found: list[Check] = []
    state = facts.state
    if REVOKED in state:
        found.append(Check("sync", FAIL, REVOKED, state[REVOKED]))
    for key in OPERATOR_KEYS:
        if key in state:
            found.append(Check("sync", FAIL, key, state[key]))
    for key in sorted(state):
        if key.startswith(ORG_STOPPED):
            found.append(Check("sync", FAIL, "org_stopped", f"{key[len(ORG_STOPPED) :]}:{state[key]}"))
    return found or [Check("sync", OK, "clear")]


def clearable(name: str) -> bool:
    """A marker `doctor --clear` may remove (never `device_revoked`: a revoked device enrolls again)."""
    return name in OPERATOR_KEYS or bool(re.fullmatch(ORG_STOPPED + "[0-9a-f]{32}", name))


def clear_marker(dsn: str, name: str) -> bool:
    try:
        with psycopg.connect(dsn) as conn:
            cur = conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (name,))
            return cur.rowcount == 1
    except psycopg.Error:
        raise RunnerError("store_unavailable") from None
