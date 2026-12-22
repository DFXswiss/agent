"""LaunchDaemon of the runner (docs/platform/spec/05-runner.md section 1.1, 00-overview.md section 7).

`/Library/LaunchDaemons/swiss.dfx.agent-runner.plist` with `UserName=<runner user>`, `RunAtLoad`, `KeepAlive`,
`ProcessType=Interactive` (no launchd throttling, HOT-61), the same `SoftResourceLimits` and `HardResourceLimits` of
processes, open files (HOT-61) and core files (`launchd_limits.runner_limits`, ADR-2020 L2 and L3),
`EnvironmentVariables` (`AGENT_RUNNER_HOME`, `PATH`, the runner account's `HOME` and the other non-default runner
settings, see decisions/RUN-01.md) and logs in `$AGENT_RUNNER_HOME/log/runner.{out,err}.log`. Install and
uninstall run `launchctl bootout` / `bootstrap system` (root required). Under pytest the plist is written into the
runner home and launchctl is never called (pattern of `agent_cli.daemon.install_and_start_service`).

On the central executor's Linux host (`Config.container_host`) the same commands write, enable and remove the system
unit `/etc/systemd/system/agent-runner.service` instead (`unit_text`): `User=` the unprivileged service account (not
root, in no group of `PRIVILEGED_GROUPS`, kept running without a session, its own rootless Docker engine up), no
capability and no new privilege by any path (`HARDENING`), `XDG_RUNTIME_DIR` its own runtime directory, where its
rootless engine's socket lies. Under pytest the unit goes into the runner home and systemctl is never called.
"""

from __future__ import annotations

import dataclasses
import os
import plistlib
import re
import secrets
from pathlib import Path
from typing import Any

from agent_runner import files, launchd_limits
from agent_runner.config import DEFAULT_HOME_RELATIVE, PREFIX, PRIVILEGED_GROUPS, Config, check_home, environment
from agent_runner.errors import RunnerError
from agent_runner.host import Account, Host
from agent_runner.identity import ensure_private_dir
from agent_runner.install.layout import RUNNER_PROCESS_TYPE

LABEL = "swiss.dfx.agent-runner"
PLIST_NAME = f"{LABEL}.plist"
DOMAIN = "system"
DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
_USER_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
_UNLOADED = ("no such process", "could not find service", "not loaded", "not found")


def plist_path(config: Config, host: Host) -> Path:
    """Where the plist goes: the system LaunchDaemons directory, or the runner home under pytest."""
    if host.under_pytest:
        return config.home / PLIST_NAME
    return host.launch_daemons_dir / PLIST_NAME


def runner_user(host: Host, requested: str | None) -> str:
    """The unprivileged account that runs the daemon: `--user`, else `SUDO_USER`, else the current user."""
    name = requested or host.env.get("SUDO_USER") or host.user()
    if not _USER_RE.fullmatch(name) or name == "root":
        raise RunnerError("service_user_invalid")
    return name


def plist_data(config: Config, host: Host, user: str) -> dict[str, Any]:
    """The plist of the runner account `user` (`service_user_invalid` for an unknown account); its environment names
    the account's `HOME`, so a command run with exactly this environment (`env -i`, as
    `scripts/release/runner_update.py` runs the doctor) finds `~/.lima` as the daemon does."""
    account = host.account(user)
    if account is None:
        raise RunnerError("service_user_invalid")
    env = environment(config)
    env["PATH"] = host.env.get("PATH") or DEFAULT_PATH
    env["HOME"] = str(account.home)
    return {
        "Label": LABEL,
        "ProgramArguments": host.program(),
        "UserName": user,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": RUNNER_PROCESS_TYPE,
        **launchd_limits.runner_limits(configured=config.store_connections),
        "EnvironmentVariables": env,
        "StandardOutPath": str(config.log_dir / "runner.out.log"),
        "StandardErrorPath": str(config.log_dir / "runner.err.log"),
    }


def _write_plist(path: Path, data: dict[str, Any]) -> None:
    """Replace `path` atomically with mode 0644 (launchd refuses group- or world-writable plists)."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except PermissionError:
        raise RunnerError("service_permission") from None
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), 0o644)
        plistlib.dump(data, handle, sort_keys=True)
    os.replace(temporary, path)


def _unloaded(stdout: str, stderr: str) -> bool:
    text = f"{stdout}\n{stderr}".lower()
    return any(needle in text for needle in _UNLOADED)


def _bootout(host: Host) -> None:
    done = host.launchctl(["bootout", f"{DOMAIN}/{LABEL}"])
    if done.returncode != 0 and not _unloaded(done.stdout, done.stderr):
        raise RunnerError("service_bootout_failed")


def _owned_dirs(config: Config, account: Account, host: Host) -> None:
    """As root: create the home and `log/` (and missing parents below the account's home) owned by the account."""
    missing: list[Path] = []
    cursor = config.log_dir
    while not cursor.exists() and not cursor.is_symlink():
        missing.append(cursor)
        cursor = cursor.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        host.chown(directory, account.uid, account.gid)
    for directory in (config.home, config.log_dir):
        ensure_private_dir(directory)
        host.chown(directory, account.uid, account.gid)


def prepare(config: Config, host: Host, user: str | None) -> tuple[Config, str]:
    """Resolve the runner account and its home; create home and `log/` owned by that account.

    Without an explicit `AGENT_RUNNER_HOME` the home is the default below the runner account's home directory, not
    below the home of the (root) caller.
    """
    name = runner_user(host, user)
    account = host.account(name)
    if account is None:
        raise RunnerError("service_user_invalid")
    if PREFIX + "HOME" not in host.env:
        config = dataclasses.replace(config, home=check_home(account.home / DEFAULT_HOME_RELATIVE))
    if host.geteuid() == 0:
        _owned_dirs(config, account, host)
    else:
        for directory in (config.home, config.log_dir):
            ensure_private_dir(directory)
    return config, name


UNIT_NAME = "agent-runner.service"
HARDENING = (
    "NoNewPrivileges=yes",
    "RestrictSUIDSGID=yes",
    "LockPersonality=yes",
    "PrivateTmp=yes",
    "ProtectSystem=full",
    "CapabilityBoundingSet=",
    "AmbientCapabilities=",
)
"""The unit's own bounds: the daemon gains no privilege by any path (no setuid, no capability), and `/usr`, `/boot` and
`/etc` are read-only to it."""


def unit_path(config: Config, host: Host) -> Path:
    """Where the unit goes: the system unit directory, or the runner home under pytest."""
    if host.under_pytest:
        return config.home / UNIT_NAME
    return host.systemd_dir / UNIT_NAME


def _unit_quote(value: str) -> str:
    """One word of a unit's `ExecStart=` or `Environment=` (systemd's double quotes; `%` doubled, never a specifier)."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def service_account(host: Host, user: str | None) -> tuple[str, Account]:
    """The unprivileged service account of the central executor's Linux host: not root, in no group of
    `PRIVILEGED_GROUPS` (`service_user_privileged`), kept running without a session (`service_linger_missing`), with
    its own rootless Docker engine up (`docker_rootless_missing`)."""
    name = runner_user(host, user)
    account = host.account(name)
    if account is None or account.uid == 0:
        raise RunnerError("service_user_invalid")
    if host.groups(name, account.gid) & PRIVILEGED_GROUPS:
        raise RunnerError("service_user_privileged")
    if not (host.linger_dir / name).exists():
        raise RunnerError("service_linger_missing")
    if not (host.runtime_root / str(account.uid) / "docker.sock").exists():
        raise RunnerError("docker_rootless_missing")
    return name, account


def unit_text(config: Config, host: Host, name: str, account: Account) -> str:
    """The system unit that runs the daemon as the service account (module docstring of `install`)."""
    env = environment(config)
    env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    env["HOME"] = str(account.home)
    env["XDG_RUNTIME_DIR"] = str(host.runtime_root / str(account.uid))
    user_unit = f"user@{account.uid}.service"
    lines = [
        "[Unit]",
        "Description=agent.dfx.swiss runner (central executor)",
        f"Wants=network-online.target {user_unit}",
        f"After=network-online.target {user_unit}",
        "",
        "[Service]",
        "Type=simple",
        f"User={name}",
        f"Group={account.gid}",
        "ExecStart=" + " ".join(_unit_quote(word) for word in host.program()),
        "Restart=always",
        "RestartSec=5",
        f"LimitNOFILE={files.plist_limit()}",
        f"StandardOutput=append:{config.log_dir / 'runner.out.log'}",
        f"StandardError=append:{config.log_dir / 'runner.err.log'}",
        *HARDENING,
        *(f"Environment={_unit_quote(f'{key}={value}')}" for key, value in sorted(env.items())),
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ]
    return "\n".join(lines)


def _write_text(path: Path, text: str) -> None:
    """Replace `path` atomically with mode 0644."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except PermissionError:
        raise RunnerError("service_permission") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o644)
        handle.write(text)
    os.replace(temporary, path)


def _install_unit(config: Config, host: Host, user: str | None) -> Path:
    """The central executor's Linux host: the system unit of the daemon under its unprivileged service account,
    enabled and started (`systemctl`, root required)."""
    if not host.under_pytest and host.geteuid() != 0:
        raise RunnerError("service_permission")
    name, account = service_account(host, user)
    config, name = prepare(config, host, name)
    path = unit_path(config, host)
    _write_text(path, unit_text(config, host, name, account))
    if host.under_pytest:
        return path
    for argv in (["daemon-reload"], ["enable", "--now", UNIT_NAME], ["restart", UNIT_NAME]):
        if host.systemctl(argv).returncode != 0:
            raise RunnerError("service_bootstrap_failed")
    return path


def install(config: Config, host: Host, *, user: str | None = None) -> Path:
    """Write the plist and (re)load the daemon; returns the plist path. On the central executor's Linux host
    (`Config.container_host`) a LaunchDaemon does not exist: there it writes, enables and starts the systemd unit of the
    daemon under the service account instead (`_install_unit`), which runs it as that account, never as root."""
    if config.container_host:
        return _install_unit(config, host, user)
    config, name = prepare(config, host, user)
    path = plist_path(config, host)
    _write_plist(path, plist_data(config, host, name))
    if host.under_pytest:
        return path
    _bootout(host)
    done = host.launchctl(["bootstrap", DOMAIN, str(path)])
    if done.returncode != 0:
        raise RunnerError("service_bootstrap_failed")
    return path


def read_plist(path: Path) -> dict[str, Any] | None:
    """The installed plist, None when it does not exist or cannot be parsed."""
    try:
        with path.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return data if isinstance(data, dict) else None


def uninstall(config: Config, host: Host) -> bool:
    """Unload the daemon and remove the plist (on the central executor's Linux host: the unit); returns whether one
    was removed."""
    if config.container_host:
        path = unit_path(config, host)
        if not host.under_pytest:
            host.systemctl(["disable", "--now", UNIT_NAME])
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except PermissionError:
            raise RunnerError("service_permission") from None
        if not host.under_pytest:
            host.systemctl(["daemon-reload"])
        return True
    path = plist_path(config, host)
    if not host.under_pytest:
        _bootout(host)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except PermissionError:
        raise RunnerError("service_permission") from None
    return True
