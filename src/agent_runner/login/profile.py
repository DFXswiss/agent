"""Install profiles of the runner service and the `LOGIN_AUTOMATION` and `GUEST_OPERATOR_ROOT` defaults (05-runner.md
sections 1.3, 3.1 and 11.3).

`agent-runner service install --profile platform|org`:

- `platform` (DFX platform devices): installs the `login` extra when it is missing (`pip install playwright>=1.65`
  with this installation's interpreter) and Chromium into `<runner home>/ms-playwright` (`playwright install
  chromium`, idempotent), both as the runner account when the caller is root, and writes `LOGIN_AUTOMATION=on` and
  `GUEST_OPERATOR_ROOT=on` (the operator's root in every guest VM, ADR-465 addendum) into the LaunchDaemon
  environment (the daemon finds that Chromium through `sandbox.use_browsers`); as root it also installs the pinned
  py-spy for the operator's profiles (`profiling.install.ensure`, 05-runner.md section 5.6);
- `org` (devices of an organisation): writes `LOGIN_AUTOMATION=off` and `GUEST_OPERATOR_ROOT=off`;
- no profile: both defaults follow the device kind recorded at enrollment (`config.load_config`).

An explicit `AGENT_RUNNER_LOGIN_AUTOMATION` or `AGENT_RUNNER_GUEST_OPERATOR_ROOT` always wins over the profile: that
is how an organisation's device admin switches the operator's root on for their own device
(`runner-installation.md`). Under pytest no installer command runs (the
plist goes into the test home, pattern of `service.install`). A device that has the setting on but lacks the extra
falls back to the relay at run time (`login_automation_failed`).
"""

from __future__ import annotations

import dataclasses
import importlib.util
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from agent_runner import service
from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.host import CommandRunner, Host
from agent_runner.profiling import install as profiling_install

PROFILES = ("platform", "org")
EXTRA_MODULE = "playwright"
EXTRA_REQUIREMENT = "playwright>=1.65"
BROWSERS_DIR = "ms-playwright"
INSTALL_TIMEOUT_S = 1800.0
ENV_PROGRAM = "/usr/bin/env"


def run_install(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run one installer step (list form, output captured, at most `INSTALL_TIMEOUT_S` for the browser download)."""
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, check=False, timeout=INSTALL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(argv), 124, "", "timed out")


def extra_installed(find_spec: Callable[[str], Any] = importlib.util.find_spec) -> bool:
    """True when the `login` extra (Playwright for Python) can be imported."""
    return find_spec(EXTRA_MODULE) is not None


def install_steps(home: Path, user: str | None, *, with_package: bool, with_browser: bool = True) -> list[list[str]]:
    """The installer commands: Playwright for Python (when missing) and its Chromium into `home/ms-playwright`, run as
    the runner account `user` through `sudo -u` when the caller is root (None: as the caller). Without `with_browser`
    no Chromium comes onto the host (the central executor's Linux host: the browser lives in each login's container)."""
    prefix = [] if user is None else ["sudo", "-u", user, "-H"]
    env = [ENV_PROGRAM, f"PLAYWRIGHT_BROWSERS_PATH={home / BROWSERS_DIR}"]
    steps = [[*prefix, *env, sys.executable, "-m", EXTRA_MODULE, "install", "chromium"]] if with_browser else []
    if with_package:
        steps.insert(0, [*prefix, sys.executable, "-m", "pip", "install", EXTRA_REQUIREMENT])
    return steps


def install_extra(steps: list[list[str]], run: CommandRunner) -> None:
    """Run the installer steps; `RunnerError` when one fails."""
    for argv in steps:
        if run(argv).returncode != 0:
            raise RunnerError("login_extra_install_failed")


def apply(
    config: Config,
    profile: str | None,
    host: Host,
    *,
    user: str | None = None,
    run: CommandRunner = run_install,
    find_spec: Callable[[str], Any] = importlib.util.find_spec,
    profiler: Callable[[str], object] = profiling_install.ensure,
) -> Config:
    """`config` with the profile's `LOGIN_AUTOMATION` and `GUEST_OPERATOR_ROOT` (each unless set explicitly);
    `platform` installs the extra and its
    Chromium for the runner account `user` (resolved like `service install --user`) and, as root, the pinned py-spy
    with its wrapper and sudoers rule (`profiler`, `profiling.install.ensure`)."""
    if profile is None:
        return config
    if profile not in PROFILES:
        raise RunnerError("config_invalid", "profile")
    automation = profile == "platform"
    if automation and not host.under_pytest:
        prepared, name = service.prepare(config, host, user)
        root = host.geteuid() == 0
        steps = install_steps(
            prepared.home,
            name if root else None,
            with_package=not extra_installed(find_spec),
            with_browser=not config.container_host,
        )
        install_extra(steps, run)
        # the profiler's wrapper comes with a sudoers rule: never on the central executor's Linux host, whose service
        # account holds no sudo of any kind
        if root and not config.container_host:
            profiler(name)
    if not config.login_automation_set:
        config = dataclasses.replace(config, login_automation=automation, login_automation_set=True)
    if not config.guest_operator_root_set:
        config = dataclasses.replace(config, guest_operator_root=automation, guest_operator_root_set=True)
    return config
