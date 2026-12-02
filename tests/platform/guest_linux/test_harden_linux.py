"""Linux-only: the real ``harden.sh`` of the image picks the Lima default user's sudo rule from the operator-root
parameter (ADR-465 section 6 and its addendum; 05-runner.md section 3.1).

Every case runs the script as root in a private mount namespace (``unshare --mount``) over a copy of ``/etc`` and
empty ``/run``, ``/mnt`` and ``/usr/local/lib``, so neither the host's sudoers nor its users change, and asks ``sudo
-l -U`` what the Lima default user and a session-like user may run afterwards:

* exactly ``on`` gives the Lima default user root; ``off``, no parameter at all (a runner that does not hand it over)
  or any other value gives only the restarts of the guest services and Lima's two reads - and no py-spy, which the
  operator's capture never needs (it runs in the root control process);
* a full grant of an earlier boot never survives a boot that is not ``on``, also when that boot fails;
* a session user gets no sudo rule in either case, and cloud-init's grant and the ``sudo`` group are gone.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.linux

FILES = Path(__file__).resolve().parents[3] / "images" / "files" / "usr" / "local" / "lib" / "agent-guest"
LIMA_USER = "hardenlima"
SESSION_USER = "hardensession"
FULL = "(root) NOPASSWD: ALL"
RESTART = "/usr/bin/systemctl restart agent-guest-control"
LIMA_READ = "/usr/bin/cat /mnt/lima-cidata/param.env"

# $1 scratch directory, $2 directory of harden.sh and its templates, $3 the staged parameter ("-": none), $4 the rule
# of an earlier boot ("-": none, "full": the operator's root), $5 "broken" for a lima.env harden.sh cannot read.
SCENARIO = r"""
set -euo pipefail
scratch=$1 files=$2 value=$3 earlier=$4 cidata=$5
cp -a /etc "$scratch/etc"
mount --bind "$scratch/etc" /etc
mount -t tmpfs tmpfs /run
mount -t tmpfs tmpfs /mnt
mount -t tmpfs tmpfs /usr/local/lib
if [ -d /var/lib/agent-golden ]; then mount -t tmpfs tmpfs /var/lib/agent-golden; fi
install -d /usr/local/lib/agent-guest
cp "$files/harden.sh" "$files/sudoers.in" "$files/sudoers-operator-root.in" /usr/local/lib/agent-guest/
getent group agent-ctl >/dev/null || groupadd --system agent-ctl
getent group sudo >/dev/null || groupadd --system sudo
useradd --no-create-home --shell /bin/sh hardenlima
useradd --no-create-home --shell /bin/sh hardensession
usermod -aG sudo hardenlima
printf 'hardenlima ALL=(ALL) NOPASSWD:ALL\n' >/etc/sudoers.d/90-cloud-init-users
chmod 0440 /etc/sudoers.d/90-cloud-init-users
if [ "$earlier" = full ]; then
  printf 'hardenlima ALL=(root) NOPASSWD: ALL\n' >/etc/sudoers.d/90-agent-guest
  chmod 0440 /etc/sudoers.d/90-agent-guest
fi
install -d -m 0700 /mnt/lima-cidata
if [ "$cidata" = broken ]; then
  printf 'LIMA_CIDATA_USER=nosuchuser\n' >/mnt/lima-cidata/lima.env
else
  printf 'LIMA_CIDATA_USER=hardenlima\n' >/mnt/lima-cidata/lima.env
fi
if [ "$value" != - ]; then
  install -d -m 0700 /run/agent-guest-param
  printf '%s' "$value" >/run/agent-guest-param/operator-root
fi
rc=0
bash /usr/local/lib/agent-guest/harden.sh >"$scratch/harden.log" 2>&1 || rc=$?
echo "rc=$rc"
echo "--- lima"
sudo -l -U hardenlima 2>&1 || true
echo "--- session"
sudo -l -U hardensession 2>&1 || true
echo "--- files"
ls -A /etc/sudoers.d
echo "--- groups"
id -nG hardenlima
echo "--- staged"
ls -A /run
echo "--- log"
cat "$scratch/harden.log"
"""


@dataclass(frozen=True)
class Outcome:
    rc: int
    lima: str
    session: str
    files: list[str]
    groups: list[str]
    run: list[str]
    log: str


def harden(tmp_path: Path, value: str | None, *, earlier: str = "-", cidata: str = "ok") -> Outcome:
    arguments = [str(tmp_path), str(FILES), "-" if value is None else value, earlier, cidata]
    done = subprocess.run(
        ["unshare", "--mount", "--propagation", "private", "bash", "-c", SCENARIO, "scenario", *arguments],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    head, rest = done.stdout.split("--- lima\n", 1)
    lima, rest = rest.split("--- session\n", 1)
    session, rest = rest.split("--- files\n", 1)
    files, rest = rest.split("--- groups\n", 1)
    groups, rest = rest.split("--- staged\n", 1)
    run, log = rest.split("--- log\n", 1)
    return Outcome(
        rc=int(head.strip().removeprefix("rc=")),
        lima=lima,
        session=session,
        files=files.split(),
        groups=groups.split(),
        run=run.split(),
        log=log,
    )


def assert_restricted(outcome: Outcome) -> None:
    assert outcome.rc == 0, outcome.log
    assert RESTART in outcome.lima
    assert LIMA_READ in outcome.lima
    assert FULL not in outcome.lima
    assert "py-spy" not in outcome.lima
    assert "agent-guest-harden: operator root: off" in outcome.log


def assert_common(outcome: Outcome) -> None:
    assert "is not allowed to run sudo" in outcome.session
    assert "90-cloud-init-users" not in outcome.files
    assert "sudo" not in outcome.groups
    assert "agent-guest-param" not in outcome.run  # the staged parameters are consumed


def test_on_gives_the_lima_user_root(tmp_path: Path) -> None:
    outcome = harden(tmp_path, "on")
    assert outcome.rc == 0, outcome.log
    assert FULL in outcome.lima
    assert "agent-guest-harden: operator root: on" in outcome.log
    assert_common(outcome)
    assert "90-agent-guest" in outcome.files


@pytest.mark.parametrize("value", [None, "off", "", "On", "ON", "on\n", " on", "yes", "1", "true"])
def test_anything_but_on_is_the_restricted_rule(tmp_path: Path, value: str | None) -> None:
    outcome = harden(tmp_path, value)
    assert_restricted(outcome)
    assert_common(outcome)


def test_off_replaces_the_operators_root_of_an_earlier_boot(tmp_path: Path) -> None:
    outcome = harden(tmp_path, "off", earlier="full")
    assert_restricted(outcome)
    assert_common(outcome)
    assert "removed the operator's root of an earlier boot" in outcome.log


def test_a_failed_boot_that_is_not_on_keeps_no_full_grant(tmp_path: Path) -> None:
    """Fail closed: the boot fails (no Lima default user), and the earlier boot's root is gone anyway."""
    outcome = harden(tmp_path, None, earlier="full", cidata="broken")
    assert outcome.rc == 1
    assert "Lima default user not found" in outcome.log
    assert "90-agent-guest" not in outcome.files
    assert FULL not in outcome.lima


def test_a_failed_boot_that_is_on_keeps_the_earlier_rule(tmp_path: Path) -> None:
    """A boot that stays `on` and fails before step 1 keeps the image's rule of the previous boot, as before."""
    outcome = harden(tmp_path, "on", earlier="full", cidata="broken")
    assert outcome.rc == 1
    assert "90-agent-guest" in outcome.files
    assert FULL in outcome.lima
