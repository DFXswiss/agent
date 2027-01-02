"""Transient systemd unit of a session sandbox (docs/platform/spec/05-runner.md section 4.3, ADR-008).

Builds the ``systemd-run`` argument list with every property of the table in 05 section 4.3: identity, the
allow-listed environment of 05 section 10.3 (nothing inherited), filesystem, kernel/process and system-call
hardening, network, the exec allow-list (``exec_paths`` recorded at golden build) and the resources of a main or
subagent session. The command inside the unit is the Landlock launcher (``landlock.py``) followed by the fixed
selected binary (Claude by default, capability-gated Codex in pipe mode). The result is deterministic for equal
input and contains no shell syntax (GST-02 quotes the Claude path for tmux).

Interface:

* ``SessionSpec`` - the per-session input (session id, token, model environment, kind, interpreter and exec paths)
* ``build(spec, claude_args) -> list[str]`` - ``systemd-run --pty --unit=agent-session-<id> --collect …`` for
  the session start (GST-02)
* ``systemd_run(spec, command, *, unit_name, mode="pty", extra_properties=()) -> list[str]`` - same properties
  around any command; ``mode="pipe"`` adds ``--pipe --wait`` (self-test probe)
* ``launcher_args(spec) -> list[str]`` - the session options of the launcher (also the probe's second layer)
* ``launcher_command(spec, program, *, extra_exec=(), extra_ro=(), extra_rw=(), extra_connect=()) -> list[str]`` -
  the launcher invocation; the extras exist for the self-test probe and tests only
* ``properties(spec) -> list[str]`` - the ``-p``/``--setenv`` arguments
* ``user_name(session_id) -> str`` - ``s-`` and the 30 hex digits of the session id without its fixed version and
  variant digits
* ``shown_dir(spec) -> str`` - the session directory as the unit's processes are told it: under the session's own ID,
  or under ``spec.shown_as``, the ID a restored conversation's paths name (``agent_guest.shown``, ADR-072 amendment of
  2027-01-02). The directory on disk is always ``session_dir(spec.session_id)``; a unit with ``shown_as`` has it bound
  under both names, with every read-only bind below it under both as well, and gets its work directory, ``HOME`` and
  the launcher's paths under the shown one
* ``terminal_command(spec, thread_id) -> list[str]`` - the terminal client of a session of the second program: the same
  account and hardening in a unit of its own, without the session token and without any network
* ``interpreter_paths(python="/usr/bin/python3", lib_root="/usr/lib") -> tuple[str, str]`` - realpath of the
  interpreter and its ``lib-dynload`` directory
* ``load_exec_paths(exec_paths_file=EXEC_PATHS_FILE, build_file=BUILD_FILE) -> tuple[str, ...]`` - the exec paths
  of the golden image, checked against ``exec_paths_sha256`` of ``build.json`` (SHA-256 hex of the canonical JSON of
  the sorted list, 04-crypto.md section 1)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

SESSIONS_ROOT = "/srv/sessions"
HARNESS_DIR = "/run/agent-guest/harness"
RUN_DIR = "/run"
CLAUDE_BINARY = "/opt/claude/claude"
CODEX_BINARY = "/opt/codex/codex"
LAUNCHER = "/opt/agent-guest/agent_guest/sandbox/landlock.py"
EXEC_PATHS_FILE = "/opt/agent-guest/exec-paths.json"
BUILD_FILE = "/opt/agent-guest/build.json"
PLATFORM_PORT = 7700
UNIT_PREFIX = "agent-session-"
CODEX_STATE_DIR = "codex"
CODEX_CONFIG_SOURCE = "config.toml"
CODEX_CONFIG_TARGET = "config.toml"
CODEX_CATALOG_SOURCE = "codex-models.json"
CODEX_CATALOG_TARGET = "models.json"
"""The second program's model catalog (``codex_runtime.catalog_text``), root-owned and bound read-only like its
configuration."""
TERMINAL_PREFIX = "agent-terminal-"
TERMINAL_DIR = "terminal"
"""The state directory of the second program's terminal client below the session base: never the session's own
(``CODEX_STATE_DIR``), whose conversation only the app server writes."""
TERMINAL_CONFIG_SOURCE = "terminal.toml"
TERMINAL_SOCKETS = "/run/agent-guest/terminal"
TERMINAL_SOCKET = "app.sock"
TERMINAL_RESOURCES = ("MemoryMax=512M", "MemorySwapMax=128M", "CPUQuota=50%", "TasksMax=64")
"""The bound of a client that only draws: measured about 100 MiB with the pinned version."""
CODEX_PROTECTED_NAMES = (
    ".git",
    ".claude",
    ".agents",
    ".gemini",
    ".codex",
    "AGENTS.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "GEMINI.md",
    ".mcp.json",
    ".claude.json",
    ".gitconfig",
)
"""Names of the workspace the second program's session gets bound read-only when they exist at its start (``-``: a
missing one is skipped), defence in depth below the guest's check of every file change (ADR-1027 amendment of
2026-12-13): the program's own sandbox is off, and Landlock cannot take a right back below the writable workspace."""
AGY_BINARY = "/opt/agy/agy"
AGY_STATE_DIR = "home/.gemini/antigravity-cli"
"""The third program's settings and data directory below the session base (its default ``--app-data-dir``)."""
AGY_SETTINGS_SOURCE = "agy-settings.json"
AGY_SETTINGS_TARGET = "settings.json"
AGY_GATEWAY = f"http://127.0.0.1:{PLATFORM_PORT}/model/google"
Agent = Literal["claude", "codex", "agy"]

# 05 section 10.3: always set, independent of the model access. `CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK`: a request that
# the provider's safety classifiers flag ends with the refusal instead of moving the session to another model of
# Claude Code's choice (automatic model fallback; cryptanalysis since 2.1.345), so a session never leaves its model
# silently (ADR-791). No model ID is fixed here: the models of the agent's own Opus and Sonnet choice come from the
# hub with the start (`DEFAULT_MODEL_KEYS`, decisions/CLI-355.md decision 9).
FIXED_MODEL_ENV = (
    ("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{PLATFORM_PORT}/model"),
    ("ANTHROPIC_API_KEY", ""),
    ("CLAUDE_CODE_MAX_RETRIES", "3"),
    ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
    ("CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK", "1"),
    # A model the gateway or the provider refuses ends the request visibly instead of Claude Code stepping down to an
    # older model by itself (measured with 2.1.355: Opus 5.6 -> 5.5 -> 5; decisions/CLI-355.md decision 10).
    ("CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK", "1"),
    # No terminal title: since 2.1.337 each title takes a model request on the session's model when non-essential
    # traffic is off (measured with 2.1.355: two extra requests per prompt, none with this; decisions/CLI-355.md
    # decision 11). Nothing of the platform reads a session's terminal title.
    ("CLAUDE_CODE_DISABLE_TERMINAL_TITLE", "1"),
    ("DISABLE_TELEMETRY", "1"),
    ("DISABLE_ERROR_REPORTING", "1"),
    ("DISABLE_AUTOUPDATER", "1"),
)
# 05 section 10.3: chosen by the runner per model access (platform model, catalog limits).
MODEL_ENV_KEYS = frozenset(
    {
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "CLAUDE_CODE_SUBAGENT_MODEL",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    }
)
# 05 section 10.3: on `subscription` and `api_key` access only these two, the models the hub decided for the agent's own
# Opus and Sonnet choice (`decisions.default_models`), passed by the runner unchanged and applied only when sent
# (decisions/CLI-355.md decision 9); a model passed by ID is not touched by them.
DEFAULT_MODEL_KEYS = frozenset({"ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL"})
COMPACT_VARIABLE = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
"""The context window the first program reckons with to compact earlier (ADR-5798), set only when the start names the
number. The second program reads its number from its configuration (``codex_runtime.config_text``). The third one gets
none: ``agy acp``, which the platform starts, ignores its variable at the pinned version."""
SESSION_ENV = (("TERM", "xterm-256color"), ("LANG", "C.UTF-8"), ("PATH", "/usr/bin:/bin"))

SWAP_MAX = "MemorySwapMax=512M"
"""The swap one session may use (ADR-364 addendum 1 point 4): the VM's zram is a net for peaks, so a session keeps a
hard bound - 4G of RAM plus at most 512M of swap, a quarter of the 2 GiB zram of an 8 GiB VM - instead of paging
without limit and starving the other sessions."""
RESOURCES = ("MemoryMax=4G", SWAP_MAX, "CPUQuota=200%", "TasksMax=256")
RUNTIME_MAX = {"main": "8h", "subagent": "30min"}

LANDLOCK_SYSCALLS = "landlock_create_ruleset landlock_add_rule landlock_restrict_self"
DENIED_SYSCALL_SETS = "@privileged @mount @debug @module @reboot @swap @obsolete @cpu-emulation"
# ADR-064 section 4: no socket of a session can get a name another session could reach (abstract unix sockets share the
# VM's network namespace); io_uring could bind and listen past this filter on newer kernels. EPERM, not a kill: a
# program that probes for these calls goes on.
REFUSED_SYSCALLS = "bind:EPERM listen:EPERM io_uring_setup:EPERM io_uring_enter:EPERM io_uring_register:EPERM"

EMPTY_RUN = f"TemporaryFileSystem={RUN_DIR}:ro,nosuid,nodev,noexec,mode=0755"
"""Beyond 05 section 4.3 (ATS-03, ADR-045): an empty, read-only ``/run`` instead of a tmpfs on one directory only; every
unix socket below ``/run`` (the resolver's varlink API - DNS past the egress rules or a private network -, socket
activation of root services, journald) is gone, and what a unit needs of ``/run`` is bound in by name. Shared with the
unit of a monitor's check (``agent_guest.monitor``, ADR-940 section 3): one decision for every unit that runs code a
session wrote."""
HIDDEN_RUN_SOCKETS = "InaccessiblePaths=-/run/dbus/system_bus_socket -/run/systemd/private -/run/systemd/transient"
"""Beyond the table of 05 section 4.3 (decision SBX-02 no. 24): the system bus, systemd's private socket and the
transient unit files expose every unit's environment (other sessions' tokens); Landlock cannot refuse a UNIX connect.
Kept next to ``EMPTY_RUN`` should a bind ever bring part of ``/run`` back; shared with the monitor's unit like it."""

# Values end up in space-separated systemd lists or are parsed by systemd: plain absolute paths only.
_PATH_RE = re.compile(r"/[A-Za-z0-9._+@/-]*")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,256}")
_ENV_VALUE_RE = re.compile(r"[\x20-\x7e]*")


class UnitError(ValueError):
    """Input that cannot be turned into a safe unit definition."""


@dataclass(frozen=True)
class SessionSpec:
    """Input of one session unit.

    ``session_id`` is the canonical (lower-case, hyphenated) UUID; ``token`` the session token (b64u);
    ``model_env`` only keys of ``MODEL_ENV_KEYS`` and only for Claude; ``python`` the resolved interpreter path and
    ``lib_dynload`` its extension directory (``interpreter_paths``); ``exec_paths`` the shared objects of
    ``load_exec_paths``. ``agent`` is a closed local selection; executable paths are not request data.
    """

    session_id: str
    token: str
    python: str
    lib_dynload: str
    exec_paths: Sequence[str]
    kind: Literal["main", "subagent"] = "main"
    model_env: Mapping[str, str] = field(default_factory=dict)
    agent: Agent = "claude"
    claude: str = CLAUDE_BINARY
    codex: str = CODEX_BINARY
    agy: str = AGY_BINARY
    launcher: str = LAUNCHER
    compact_tokens: int | None = None
    """The hub's number for an earlier compaction (``COMPACT_VARIABLE``), None for the program's own default."""
    terminal: bool = False
    """The unit of the second program's terminal client instead of the session's own (``terminal_command``)."""
    shown_as: str | None = None
    """The session ID under which the unit's processes see the session directory (``shown_dir``); None: its own."""

    @property
    def binary(self) -> str:
        """The one executable of the selected program (ADR-1027: exec of the program's binary only)."""
        return {"codex": self.codex, "agy": self.agy}.get(self.agent, self.claude)


def user_name(session_id: str) -> str:
    """Name of the session user (32 characters, the ``useradd`` limit): ``s-`` and the hex digits of the session id
    without digit 13 (the UUID version) and digit 17 (variant bits). The first 12 digits alone are the UUIDv7
    millisecond, which two sessions started in the same millisecond share."""
    digits = _session_uuid(session_id).hex
    return "s-" + digits[:12] + digits[13:16] + digits[17:]


def _session_uuid(session_id: str) -> uuid.UUID:
    try:
        parsed = uuid.UUID(session_id)
    except ValueError as exc:
        raise UnitError(f"session id is not a UUID: {session_id!r}") from exc
    if str(parsed) != session_id:
        raise UnitError(f"session id is not canonical: {session_id!r}")
    return parsed


def _path(value: str) -> str:
    if not _PATH_RE.fullmatch(value) or "/../" in value + "/" or "/./" in value + "/" or "//" in value:
        raise UnitError(f"unsupported path: {value!r}")
    return value


def session_dir(session_id: str) -> str:
    return f"{SESSIONS_ROOT}/{_session_uuid(session_id)}"


def shown_dir(spec: SessionSpec) -> str:
    """The session directory as the unit's processes are told it (module docstring)."""
    return session_dir(spec.session_id if spec.shown_as is None else spec.shown_as)


def _names(spec: SessionSpec) -> list[str]:
    """The names the session directory has inside the unit: its own and, when it differs, the shown one."""
    own, shown = session_dir(spec.session_id), shown_dir(spec)
    return [own] if shown == own else [own, shown]


def _bound(spec: SessionSpec, source: str, inner: str | None = None, *, optional: bool = False) -> list[str]:
    """The bind of ``source``, a path below the session directory on disk, to ``inner`` below that directory (None:
    the same place) under every name the directory has inside the unit; ``optional``: a missing source is skipped."""
    own, mark = session_dir(spec.session_id), "-" if optional else ""
    place = source[len(own) :] if inner is None else f"/{inner}"
    binds: list[str] = []
    for name in _names(spec):
        target = f"{name}{place}"
        binds.append(f"{mark}{source}" if target == source else f"{mark}{source}:{target}")
    return binds


def harness_file(session_id: str) -> str:
    return f"{HARNESS_DIR}/{_session_uuid(session_id)}.md"


def codex_home(session_id: str) -> str:
    return f"{session_dir(session_id)}/{CODEX_STATE_DIR}"


def codex_config_source(session_id: str) -> str:
    return f"{session_dir(session_id)}/{CODEX_CONFIG_SOURCE}"


def codex_config_target(session_id: str) -> str:
    return f"{codex_home(session_id)}/{CODEX_CONFIG_TARGET}"


def codex_catalog_source(session_id: str) -> str:
    return f"{session_dir(session_id)}/{CODEX_CATALOG_SOURCE}"


def codex_catalog_target(session_id: str) -> str:
    return f"{codex_home(session_id)}/{CODEX_CATALOG_TARGET}"


def agy_home(session_id: str) -> str:
    return f"{session_dir(session_id)}/{AGY_STATE_DIR}"


def agy_settings_source(session_id: str) -> str:
    return f"{session_dir(session_id)}/{AGY_SETTINGS_SOURCE}"


def agy_settings_target(session_id: str) -> str:
    return f"{agy_home(session_id)}/{AGY_SETTINGS_TARGET}"


def terminal_home(session_id: str) -> str:
    return f"{session_dir(session_id)}/{TERMINAL_DIR}"


def terminal_config_source(session_id: str) -> str:
    return f"{session_dir(session_id)}/{TERMINAL_CONFIG_SOURCE}"


def terminal_sockets(session_id: str) -> str:
    """The root-owned directory of the session's terminal socket; only its terminal unit sees it."""
    return f"{TERMINAL_SOCKETS}/{_session_uuid(session_id)}"


def terminal_socket(session_id: str) -> str:
    return f"{terminal_sockets(session_id)}/{TERMINAL_SOCKET}"


def _read_only_binds(spec: SessionSpec) -> list[str]:
    """The root-owned configuration of a piped program, mounted read-only over its placeholder in the session's
    directories, before the harness file."""
    if spec.terminal:
        return [
            *_bound(spec, terminal_config_source(spec.session_id), f"{TERMINAL_DIR}/{CODEX_CONFIG_TARGET}"),
            terminal_sockets(spec.session_id),
        ]
    if spec.agent == "codex":
        work = f"{session_dir(spec.session_id)}/work"
        state = CODEX_STATE_DIR
        return [
            *_bound(spec, codex_config_source(spec.session_id), f"{state}/{CODEX_CONFIG_TARGET}"),
            *_bound(spec, codex_catalog_source(spec.session_id), f"{state}/{CODEX_CATALOG_TARGET}"),
            *(bind for name in CODEX_PROTECTED_NAMES for bind in _bound(spec, f"{work}/{name}", optional=True)),
        ]
    if spec.agent == "agy":
        return _bound(spec, agy_settings_source(spec.session_id), f"{AGY_STATE_DIR}/{AGY_SETTINGS_TARGET}")
    return []


def environment(spec: SessionSpec) -> list[tuple[str, str]]:
    """The complete unit environment (05 sections 4.3 and 10.3), sorted by name."""
    if spec.terminal:
        # a screen and a keyboard: it reaches the guest over its socket alone and authenticates with nothing
        home = f"{shown_dir(spec)}/{TERMINAL_DIR}"
        return sorted([*SESSION_ENV, ("HOME", home), ("CODEX_HOME", home)])
    if not _TOKEN_RE.fullmatch(spec.token):
        raise UnitError("session token must be 16-256 b64u characters")
    unknown = sorted(set(spec.model_env) - MODEL_ENV_KEYS)
    if unknown:
        raise UnitError(f"environment not on the allow-list: {', '.join(unknown)}")
    if spec.agent not in ("claude", "codex", "agy"):
        raise UnitError(f"unknown agent {spec.agent!r}")
    if spec.agent != "claude" and spec.model_env:
        raise UnitError("a piped program does not accept a model environment")
    for key, value in spec.model_env.items():
        if not value or not _ENV_VALUE_RE.fullmatch(value):
            raise UnitError(f"invalid value for {key}")
    base = shown_dir(spec)
    env = dict(FIXED_MODEL_ENV) if spec.agent == "claude" else {}
    env.update(spec.model_env)
    env.update(SESSION_ENV)
    env.update(HOME=f"{base}/home", PLATFORM_SESSION_TOKEN=spec.token)
    if spec.agent == "claude":
        env.update(CLAUDE_CONFIG_DIR=f"{base}/home/.claude", ANTHROPIC_AUTH_TOKEN=spec.token)
        if spec.compact_tokens is not None:
            env[COMPACT_VARIABLE] = str(spec.compact_tokens)
    elif spec.agent == "codex":
        env["CODEX_HOME"] = f"{base}/{CODEX_STATE_DIR}"
    else:
        # ADR-1027: API-key mode towards the gateway, the session token as the key; never a provider key
        env.update(GOOGLE_GEMINI_BASE_URL=AGY_GATEWAY, GEMINI_API_KEY=spec.token)
    return sorted(env.items())


def exec_allow_list(spec: SessionSpec) -> list[str]:
    """``ExecPaths=``: the selected fixed binary, interpreter, dynload and golden paths."""
    head = [_path(spec.binary), _path(spec.python), _path(spec.lib_dynload)]
    tail = sorted({_path(path) for path in spec.exec_paths} - set(head))
    return head + tail


def _network(spec: SessionSpec) -> list[str]:
    """The session reaches the guest's port on the loopback; its terminal client only a unix socket."""
    if spec.terminal:
        return ["RestrictAddressFamilies=AF_UNIX", "IPAddressDeny=any"]
    return ["RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", "IPAddressDeny=any", "IPAddressAllow=localhost"]


def properties(spec: SessionSpec) -> list[str]:
    """All unit properties of 05 section 4.3 as ``systemd-run`` arguments, in table order."""
    if spec.kind not in RUNTIME_MAX:
        raise UnitError(f"unknown session kind {spec.kind!r}")
    user = user_name(spec.session_id)
    base = shown_dir(spec)
    props = [
        # Identity
        f"User={user}",
        f"Group={user}",
        f"WorkingDirectory={base}/work",
        "UMask=0077",
        # Filesystem
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateDevices=yes",
        "PrivateTmp=no",
        "TemporaryFileSystem=/tmp:rw,noexec,nosuid,nodev,mode=1777,size=512M",
        f"TemporaryFileSystem={SESSIONS_ROOT}",
        # the directory on disk, under its own name and under the shown one when that differs (`shown_dir`)
        "BindPaths=" + " ".join(_bound(spec, session_dir(spec.session_id))),
        # Beyond 05 section 4.3 (ATS-03, ADR-045, EMPTY_RUN): only the own harness file is bound into the empty /run.
        EMPTY_RUN,
        "BindReadOnlyPaths=" + " ".join([*_read_only_binds(spec), harness_file(spec.session_id)]),
        "InaccessiblePaths=/etc/agent-guest -/var/lib/agent-guest -/run/agent-guest/control.sock "
        "-/run/agent-guest/api.sock",
        # Beyond the table of 05 section 4.3 (decision SBX-02 no. 24, HIDDEN_RUN_SOCKETS).
        HIDDEN_RUN_SOCKETS,
        # Kernel and processes
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectKernelLogs=yes",
        "ProtectControlGroups=yes",
        "ProtectClock=yes",
        "ProtectHostname=yes",
        "RestrictNamespaces=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictRealtime=yes",
        "PrivateIPC=yes",
        "KeyringMode=private",
        "CapabilityBoundingSet=",
        "SystemCallArchitectures=native",
        # System calls
        f"SystemCallFilter=@system-service {LANDLOCK_SYSCALLS}",
        f"SystemCallFilter=~{DENIED_SYSCALL_SETS}",
        f"SystemCallFilter=~{REFUSED_SYSCALLS}",
        # Network
        *_network(spec),
        # Exec
        "NoExecPaths=/",
        "ExecPaths=" + " ".join(exec_allow_list(spec)),
        # Resources
        *(TERMINAL_RESOURCES if spec.terminal else RESOURCES),
        # IO of the session counted from its first byte (08-monitoring.md section 3; KOR-02, AUD-01 B-17): without it
        # `io.stat` exists only after the metrics call switched accounting on, up to one sampling interval later.
        "IOAccounting=yes",
        # a terminal client ends with its session's unit (`terminal_command`), never before it
        "RuntimeMaxSec=infinity" if spec.terminal else f"RuntimeMaxSec={RUNTIME_MAX[spec.kind]}",
    ]
    args: list[str] = []
    for prop in props:
        args += ["-p", prop]
    for key, value in environment(spec):
        args.append(f"--setenv={key}={value}")
    return args


def launcher_args(spec: SessionSpec) -> list[str]:
    """The launcher options of a session (05 section 4.3), without program; also the probe's second layer."""
    base = shown_dir(spec)
    args = [
        *["--session-dir", base, "--harness", harness_file(spec.session_id)],
    ]
    if spec.terminal:
        own = ["--session-read-only", "--rw", f"{base}/{TERMINAL_DIR}"]
        return [*args, *own, "--exec", _path(spec.binary)]
    if spec.agent != "claude":
        # A piped program needs mutable runtime state, but no write access to its root-owned configuration source or
        # the session base; the third program's state lies below home/.
        args.append("--session-read-only")
        writable = [f"{base}/work", f"{base}/home"]
        if spec.agent == "codex":
            writable.append(f"{base}/{CODEX_STATE_DIR}")
        for path in writable:
            args += ["--rw", path]
    return [*args, "--exec", _path(spec.binary), "--connect", str(PLATFORM_PORT)]


def launcher_command(
    spec: SessionSpec,
    program: Sequence[str],
    *,
    extra_exec: Sequence[str] = (),
    extra_ro: Sequence[str] = (),
    extra_rw: Sequence[str] = (),
    extra_connect: Sequence[int] = (),
) -> list[str]:
    """``python3 -I landlock.py <rules of this session> -- <program>``."""
    if not program:
        raise UnitError("empty program")
    args = [_path(spec.python), "-I", _path(spec.launcher), *launcher_args(spec)]
    for path in extra_exec:
        args += ["--exec", _path(path)]
    for port in extra_connect:
        args += ["--connect", str(int(port))]
    for path in extra_ro:
        args += ["--ro", _path(path)]
    for path in extra_rw:
        args += ["--rw", _path(path)]
    return [*args, "--", *program]


def systemd_run(
    spec: SessionSpec,
    command: Sequence[str],
    *,
    unit_name: str,
    mode: Literal["pty", "pipe"] = "pty",
    extra_properties: Sequence[str] = (),
) -> list[str]:
    """``systemd-run`` with all session properties around ``command`` (``mode="pipe"`` waits for the result)."""
    if not re.fullmatch(r"[a-z0-9-]{1,200}", unit_name):
        raise UnitError(f"invalid unit name {unit_name!r}")
    if mode == "pty":
        head = ["systemd-run", "--pty", f"--unit={unit_name}", "--collect", "--quiet"]
    elif mode == "pipe":
        head = ["systemd-run", "--pipe", "--wait", f"--unit={unit_name}", "--collect", "--quiet"]
    else:
        raise UnitError(f"unknown mode {mode!r}")
    extra: list[str] = []
    for prop in extra_properties:
        extra += ["-p", prop]
    return [*head, *properties(spec), *extra, "--", *command]


def terminal_command(spec: SessionSpec, thread_id: str) -> list[str]:
    """The terminal client of the session's conversation ``thread_id`` (``agent_guest.codex_terminal``): the same
    binary, account, filesystem and kernel hardening as the session's unit, bound to that unit's life."""
    if spec.agent != "codex":
        raise UnitError("only the second program has a terminal client of its own")
    if not re.fullmatch(r"[0-9a-f-]{36}", thread_id):
        raise UnitError("the conversation has no usable ID")
    shown = replace(spec, terminal=True)
    remote = f"unix://{terminal_socket(spec.session_id)}"
    command = launcher_command(shown, [spec.binary, "resume", thread_id, "--remote", remote])
    session_unit = f"{UNIT_PREFIX}{_session_uuid(spec.session_id)}.service"
    return systemd_run(
        shown,
        command,
        unit_name=TERMINAL_PREFIX + str(_session_uuid(spec.session_id)),
        extra_properties=[f"BindsTo={session_unit}", f"After={session_unit}"],
    )


def build(spec: SessionSpec, claude_args: Sequence[str]) -> list[str]:
    """The session start command: the unit ``agent-session-<id>`` running Claude Code inside the launcher."""
    command = launcher_command(spec, [spec.claude, *claude_args])
    return systemd_run(spec, command, unit_name=UNIT_PREFIX + str(_session_uuid(spec.session_id)))


def interpreter_paths(python: str = "/usr/bin/python3", lib_root: str = "/usr/lib") -> tuple[str, str]:
    """Resolved interpreter and its ``lib-dynload`` directory (Debian layout ``<lib_root>/pythonX.Y``)."""
    real = os.path.realpath(python)
    name = os.path.basename(real)
    if not re.fullmatch(r"python3\.\d+", name):
        raise UnitError(f"unexpected interpreter {real!r}")
    dynload = os.path.join(lib_root, name, "lib-dynload")
    if not os.path.isdir(dynload):
        raise UnitError(f"missing {dynload}")
    return real, dynload


def canonical_json(value: object) -> bytes:
    """Canonical JSON of 04-crypto.md section 1 (sorted keys, no whitespace, printable ASCII only)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if not all(0x20 <= ord(char) <= 0x7E for char in text) or "\\u" in text:
        raise UnitError("non_ascii")
    return text.encode("ascii")


def exec_paths_sha256(paths: Sequence[str]) -> str:
    """``exec_paths_sha256`` of ``build.json``: SHA-256 hex of the canonical JSON of the path list."""
    return hashlib.sha256(canonical_json(list(paths))).hexdigest()


def load_exec_paths(exec_paths_file: str = EXEC_PATHS_FILE, build_file: str = BUILD_FILE) -> tuple[str, ...]:
    """Exec paths of the golden image; refused unless sorted, unique, absolute and matching ``build.json``."""
    with open(exec_paths_file, encoding="utf-8") as fh:
        paths = json.load(fh)
    with open(build_file, encoding="utf-8") as fh:
        build_info = json.load(fh)
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise UnitError(f"{exec_paths_file}: expected a list of paths")
    if paths != sorted(set(paths)):
        raise UnitError(f"{exec_paths_file}: paths must be sorted and unique")
    for path in paths:
        _path(path)
    expected = build_info.get("exec_paths_sha256") if isinstance(build_info, dict) else None
    if expected != exec_paths_sha256(paths):
        raise UnitError(f"{exec_paths_file}: does not match exec_paths_sha256 of {build_file}")
    return tuple(paths)
