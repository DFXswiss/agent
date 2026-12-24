"""L1, L2, L3 and L7 of ADR-2020 in the launcher's LaunchDaemon (images/launcher/swiss.dfx.agent-launcher.plist).

KeepAlive and RunAtLoad start it again after every exit, AbandonProcessGroup keeps Lima's host agents running across a
restart (D-2020-12), ThrottleInterval keeps the restart within the 30 seconds of L7, and no launchd limit key bounds
macOS instead of the launcher (D-2020-12): it lowers its own limits.
"""

from __future__ import annotations

import plistlib
import re

from tests.platform.launcher.source import INSTALL, PLIST

LIMIT_KEYS = ("SoftResourceLimits", "HardResourceLimits")


def job() -> dict[str, object]:
    loaded: dict[str, object] = plistlib.loads(PLIST.read_bytes())
    return loaded


def test_the_job_starts_again_after_every_exit_and_keeps_the_host_agents() -> None:
    found = job()
    assert found["Label"] == "swiss.dfx.agent-launcher"
    assert found["KeepAlive"] is True
    assert found["RunAtLoad"] is True
    assert found["AbandonProcessGroup"] is True
    throttle = found["ThrottleInterval"]
    assert isinstance(throttle, int)
    assert throttle <= 10


def test_the_job_names_no_limit_key_and_no_account() -> None:
    found = job()
    for key in (*LIMIT_KEYS, "UserName", "GroupName", "InitGroups", "Umask", "Nice"):
        assert key not in found, key
    # nowhere outside the comment, which explains why the keys are missing
    assert "ResourceLimits" not in re.sub(r"<!--.*?-->", "", PLIST.read_text(encoding="utf-8"), flags=re.S)


def test_the_job_runs_the_one_program_and_writes_no_output_of_its_own() -> None:
    found = job()
    assert found["ProgramArguments"] == ["/opt/dfx-agent-launcher/bin/agent-launcher"]
    assert found["StandardOutPath"] == found["StandardErrorPath"] == "/dev/null"
    assert set(found) == {
        "Label",
        "ProgramArguments",
        "RunAtLoad",
        "KeepAlive",
        "AbandonProcessGroup",
        "ThrottleInterval",
        "ProcessType",
        "StandardOutPath",
        "StandardErrorPath",
        "WorkingDirectory",
    }


def test_the_installation_installs_exactly_this_plist() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    # `$root` is empty on a device (LAUNCHER_TEST_ROOT is set only by tests/platform/launcher/test_script_scenarios.py)
    assert '"$release/swiss.dfx.agent-launcher.plist" "$root$plist"' in text
    assert "plist=/Library/LaunchDaemons/swiss.dfx.agent-launcher.plist" in text
    assert "root=${LAUNCHER_TEST_ROOT:-}" in text
