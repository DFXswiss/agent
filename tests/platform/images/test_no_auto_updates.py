"""HOT-60: no automatic package update in a work VM or a session VM. In a fresh work VM `apt-daily-upgrade` caught up
the run the image had missed since its build, upgraded libc6, python3.12 and 50 more packages, and needrestart then
restarted every service and the units of running and finished jobs (`systemctl restart ... workvm-job-<id>.service`).

Both provisionings turn the updates off; `images/no-auto-updates-check.sh` checks the built image at the smoke step of
both builds (`agent_runner.workvm.image.SMOKE_SCRIPT`, golden step `updates`). Here the check runs against fake
`systemctl`, `dpkg-query` and `apt-config` on `PATH`."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_runner.vm import golden
from agent_runner.workvm import image

IMAGES = Path(__file__).resolve().parents[3] / "images"
CHECK = IMAGES / "no-auto-updates-check.sh"
WORK = IMAGES / "workvm" / "provision.sh"
SLIM = IMAGES / "provision" / "10-slim.sh"
UNITS = ("apt-daily.timer", "apt-daily-upgrade.timer", "apt-daily.service", "apt-daily-upgrade.service",
         "unattended-upgrades.service")  # fmt: skip
OFF = 'APT::Periodic::Update-Package-Lists "0";\nAPT::Periodic::Unattended-Upgrade "0";\n'


def fake_bin(tmp_path: Path, *, enabled: dict[str, str], active: set[str], installed: set[str], apt: str) -> Path:
    """`systemctl is-enabled|is-active`, `dpkg-query` and `apt-config dump` as shell scripts in a directory."""
    directory = tmp_path / "bin"
    directory.mkdir()
    cases = "".join(f'  "is-enabled {unit}") echo {state};;\n' for unit, state in enabled.items())
    cases += "".join(f'  "is-active --quiet {unit}") exit 0;;\n' for unit in active)
    (directory / "systemctl").write_text(
        f'#!/bin/bash\ncase "$*" in\n{cases}  is-enabled*) echo not-found; exit 1;;\n  *) exit 3;;\nesac\n'
    )
    known = "".join(f'  "{name}") printf "install ok installed";;\n' for name in installed)
    (directory / "dpkg-query").write_text(f'#!/bin/bash\ncase "${{@: -1}}" in\n{known}  *) exit 1;;\nesac\n')
    (directory / "apt-config").write_text(f"#!/bin/bash\nprintf '%s' '{apt}'\n")
    for tool in directory.iterdir():
        tool.chmod(0o755)
    return directory


def check(tmp_path: Path, **world: object) -> subprocess.CompletedProcess[str]:
    directory = fake_bin(tmp_path, **world)  # type: ignore[arg-type]
    bash = shutil.which("bash")
    assert bash is not None
    return subprocess.run(
        [bash, str(CHECK)],
        env={"PATH": f"{directory}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_clean_image_passes(tmp_path: Path) -> None:
    done = check(tmp_path, enabled=dict.fromkeys(UNITS, "masked"), active=set(), installed=set(), apt=OFF)
    assert (done.returncode, done.stdout, done.stderr) == (0, "no-auto-updates: ok\n", "")


def test_the_base_image_as_it_was_fails_and_names_every_finding(tmp_path: Path) -> None:
    """What the work image held before HOT-60 (measured in a work VM)."""
    done = check(
        tmp_path,
        enabled={
            "apt-daily.timer": "enabled",
            "apt-daily-upgrade.timer": "enabled",
            "apt-daily.service": "static",
            "apt-daily-upgrade.service": "static",
            "unattended-upgrades.service": "enabled",
        },
        active={"apt-daily.timer", "unattended-upgrades.service"},
        installed={"unattended-upgrades", "needrestart"},
        apt='APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n',
    )
    assert done.returncode == 1
    for finding in (
        "apt-daily.timer is enabled",
        "apt-daily-upgrade.timer is enabled",
        "apt-daily.service is static",
        "unattended-upgrades.service is enabled",
        "apt-daily.timer is active",
        "the package unattended-upgrades is installed",
        "the package needrestart is installed",
        "APT::Periodic still asks for updates",
    ):
        assert f"no-auto-updates: {finding}" in done.stderr, finding


@pytest.mark.parametrize("state", ["disabled", "static", "enabled-runtime", "indirect"])
def test_only_masked_or_absent_units_pass(tmp_path: Path, state: str) -> None:
    enabled = dict.fromkeys(UNITS, "masked") | {"apt-daily-upgrade.timer": state}
    done = check(tmp_path, enabled=enabled, active=set(), installed=set(), apt=OFF)
    assert done.returncode == 1
    assert f"apt-daily-upgrade.timer is {state}" in done.stderr


def test_both_provisionings_turn_off_what_the_check_checks() -> None:
    for script in (WORK, SLIM):
        joined = script.read_text(encoding="utf-8").replace("\\\n", " ")
        masked = re.search(r"^systemctl mask (apt-daily\.timer [^\n]+)$", joined, re.MULTILINE)
        assert masked is not None, script
        assert set(masked.group(1).split()) == set(UNITS), script
        for setting in ("Update-Package-Lists", "Download-Upgradeable-Packages", "Unattended-Upgrade"):
            assert f'APT::Periodic::{setting} \\"0\\";' in joined or f'APT::Periodic::{setting} "0";' in joined
    work = WORK.read_text(encoding="utf-8")
    assert "for package in unattended-upgrades needrestart; do" in work
    assert "$nrconf{override_rc}{qr(^workvm-job-)} = 0;" in work
    assert work.index('log "no automatic package updates') < work.index('log "packages"')  # off before apt runs
    slim = SLIM.read_text(encoding="utf-8")
    for package in ("unattended-upgrades", "needrestart"):
        assert package in slim.split("for package in", 1)[1].split("; do", 1)[0]


def test_both_provisionings_stop_the_units_before_they_mask_them() -> None:
    # `systemctl mask` leaves a running unit active, and the check refuses an active unit: the golden build failed at
    # its step `updates` with "unattended-upgrades.service is active" while every unit was masked
    for script in (WORK, SLIM):
        joined = script.read_text(encoding="utf-8").replace("\\\n", " ")
        stopped = re.search(r"^systemctl stop (apt-daily\.timer [^\n]+?) 2>/dev/null \|\| true$", joined, re.MULTILINE)
        assert stopped is not None, script
        assert set(stopped.group(1).split()) == set(UNITS), script
        assert stopped.start() < joined.index("systemctl mask apt-daily.timer"), script


def test_both_builds_run_the_check_on_the_built_image() -> None:
    # the work image installs the check (its smoke step runs after a reboot that empties /tmp with the bundle)
    work = WORK.read_text(encoding="utf-8")
    installed = f'install -m 0755 "$IMAGES/no-auto-updates-check.sh" {image.INSTALLED_UPDATES_CHECK}'
    assert installed in work
    assert work.index(installed) < work.index(f"\n{image.INSTALLED_UPDATES_CHECK}\n")  # and runs it at its end
    assert image.INSTALLED_UPDATES_CHECK in image.SMOKE_SCRIPT.split(" && ")
    assert image.NO_AUTO_UPDATES_CHECK == golden.NO_AUTO_UPDATES_CHECK == "images/no-auto-updates-check.sh"
    assert (IMAGES / golden.NO_AUTO_UPDATES_CHECK.removeprefix("images/")).is_file()
