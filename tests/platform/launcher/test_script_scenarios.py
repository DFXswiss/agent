"""The installation, the way back and the stall rehearsal run (ADR-2020 L6, L10; ML-04).

images/launcher/install.sh, uninstall.sh and stall-rehearsal.sh run here on Linux against stand-ins on PATH for the
programs of macOS they call (dscl, id, install, chown, launchctl, pkill, pgrep, ps, find, sleep, date and limactl).
Each stand-in records its call (date excepted) and answers from a state directory the test writes, so a test can make
the directory service fail, an ID collide, a process stay alive or a file be left; sleep and date share a scene clock,
so a rehearsal's waiting is counted without waiting that long, and no outcome depends on how loaded the machine is: a
bound of the rehearsal passes only on a command that hangs. LAUNCHER_TEST_ROOT puts every path the scripts write
below the test's directory, where the scene builds the directories of macOS the scripts write into but never create.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.platform.launcher.source import IMAGES

ORDER = "0193002d-0000-7000-8000-000000000a01"
SCRATCH_VM = "vm-00005c0a"
OLD = "2020-01-01T00:00:00.000Z"
LAUNCHER_HOME = "var/db/dfx-agent-launcher"
SETTINGS = "Library/Application Support/DFXAgentLauncher"
DAEMONS = "Library/LaunchDaemons"
PLIST = f"{DAEMONS}/swiss.dfx.agent-launcher.plist"
PROGRAM_DIR = "opt/dfx-agent-launcher"
# the directories of macOS the scripts write into and never create; the scene builds them as macOS has them
SYSTEM_DIRS = (DAEMONS, "Library/Application Support", "var/db")
# the account's record in the directory service (the path dscl takes, no home directory), joined from its parts
ACCOUNT_RECORD = "/".join(("", "Users", "_agentlauncher"))
# a file the search finds outside the launcher's home
LEFT = "/private/var/tmp/left-behind"
ARGS = ("https://hub.example", "/opt/lima/bin/limactl", "4", "user")
ACCOUNT = "_agentlauncher 470\n"
SYSTEM_USERS = "root 0\nnobody -2\n_www 70\n"
SYSTEM_PRIMARY = "root 0\nnobody -2\n_www 70\n"
SYSTEM_GROUPS = "wheel 0\nnobody -2\n_www 70\n"

RECORD = 'echo "$(basename "$0") $*" >> "$STANDIN_CALLS"'
STANDINS = {
    "dscl": r"""
state=$STANDIN_STATE
case "$2" in
-list)
  if [ -f "$state/dscl-list-fails" ]; then
    echo "dscl: DS Error: -14009 (eDSUnknownNodeName)" >&2
    exit 70
  fi
  case "$3 $4" in
  "/Users UniqueID") cat "$state/users" ;;
  "/Users PrimaryGroupID") cat "$state/primary" ;;
  "/Groups PrimaryGroupID") cat "$state/groups" ;;
  esac ;;
-delete)
  if [ -f "$state/dscl-delete-fails" ]; then
    echo "dscl: DS Error: -14120 (eDSPermissionError)" >&2
    exit 70
  fi ;;
esac
exit 0
""",
    "id": r"""
# lookups-fail: the lookup of root names its ID and still fails
if [ "$*" = "-u root" ] && [ -f "$STANDIN_STATE/lookups-fail" ]; then
  echo 0
  exit 1
fi
echo 0
""",
    "install": r"""
dir=no
while [ $# -gt 0 ]; do
  case "$1" in -d) dir=yes; shift ;; -o | -g | -m) shift 2 ;; *) break ;; esac
done
if [ "$dir" = yes ]; then mkdir -p "$@"; else cp "$1" "$2"; fi
""",
    "chown": "\n",
    "launchctl": r"""
state=$STANDIN_STATE
# a process that ended: gone, or a zombie its new parent did not reap yet
alive() { kill -0 "$1" 2> /dev/null && ! command -p ps -o stat= -p "$1" | grep -q Z; }
report() {
  format='{"at":"%s","event":"reported","open_orders":0}\n'
  printf "$format" "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" >> "$STANDIN_LOG"
}
# restart HOW: the new launcher writes its start record with its process ID, then its report, and launchd keeps HOW the
# one before it ended; no-start leaves out the start record (a report that only the process before it could have
# written), slow-print the report until a later print
restart() {
  echo "$1" > "$state/ended"
  "$STANDIN_SLEEP" 300 > /dev/null 2>&1 < /dev/null &
  echo $! > "$state/launcher"
  echo $! >> "$state/pids"
  if [ ! -f "$state/no-start" ]; then
    format='{"at":"%s","event":"start","pid":%s,"version":"2026.1223.1200"}\n'
    printf "$format" "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" "$!" >> "$STANDIN_LOG"
  fi
  [ -f "$state/silent" ] || [ -f "$state/slow-print" ] || report
}
case "$1" in
print)
  # unloaded: launchd knows no such job and answers 113, as for every service it does not know
  if [ -f "$state/unloaded" ]; then
    echo 'Could not find service "swiss.dfx.agent-launcher" in domain for system' >&2
    exit 113
  fi
  # slow-print: every print takes 20 s of the clock (date +%s), and the report comes once 60 s of it passed - after the
  # second print of the restart, beyond its 30 s
  if [ -f "$state/slow-print" ]; then
    clock=$(( $(cat "$state/clock" 2> /dev/null || echo 0) + 20 ))
    echo "$clock" > "$state/clock"
    [ "$clock" -ge 60 ] && report
  fi
  pid=$(cat "$state/launcher" 2> /dev/null)
  # KeepAlive: launchd starts the launcher again once it ended - here only by the rehearsal's kill -9
  if [ -n "$pid" ] && ! alive "$pid"; then
    restart "last terminating signal = Killed: 9"
    pid=$(cat "$state/launcher")
  fi
  # last-unreadable: launchd's answer names no last end; last-end replaces the one the stand-in kept
  if [ -f "$state/last-unreadable" ]; then
    printf 'system/swiss.dfx.agent-launcher = {\n\tpid = %s\n}\n' "$pid"
  else
    last="last exit code = (never exited)"
    [ -f "$state/ended" ] && last=$(cat "$state/ended")
    [ -f "$state/last-end" ] && last=$(cat "$state/last-end")
    printf 'system/swiss.dfx.agent-launcher = {\n\tpid = %s\n\t%s\n}\n' "$pid" "$last"
  fi
  # print-status: the answer above, and still a failure
  exit "$(cat "$state/print-status" 2> /dev/null || echo 0)" ;;
kickstart)
  [ -f "$state/interrupt" ] && kill -TERM "$PPID"
  # driver-dies: the VM's driver alone ends with the restart; its parent reaps it, so no zombie answers kill -0 after
  # the wait, however long a loaded machine takes for it
  if [ -f "$state/driver-dies" ]; then
    driver=$(cat "$state/driver-dies")
    kill -KILL "$driver"
    while kill -0 "$driver" 2> /dev/null; do
      "$STANDIN_SLEEP" 0.1
    done
  fi
  kill "$(cat "$state/launcher")"
  restart "last terminating signal = Terminated: 15" ;;
bootout)
  # bootout-fails: launchd refuses and keeps the job; stays-loaded: it answers, and the job stays all the same
  if [ -f "$state/bootout-fails" ]; then
    echo "Boot-out failed: 5: Input/output error" >&2
    exit 5
  fi
  [ -f "$state/stays-loaded" ] || : > "$state/unloaded" ;;
esac
exit 0
""",
    "pkill": r"""
state=$STANDIN_STATE
now=$(date -u +%Y-%m-%dT%H:%M:%S.000Z)
case "$1" in
-STOP)
  # the scratch order the operator queued begins as a delete of the scratch VM (scratch-kind names another kind,
  # scratch-target another VM; no-begun leaves the record out) and ends by its deadline during the freeze with an
  # evidence snapshot of a deadline (evidence-trigger names another trigger, no-evidence leaves it out), or with
  # scratch-done `done` with the VM gone
  if [ -f "$state/scratch" ]; then
    id=$(cat "$state/scratch")
    kind=$(cat "$state/scratch-kind" 2> /dev/null || echo delete)
    target=$(cat "$state/scratch-target" 2> /dev/null || echo vm-00005c0a)
    if [ ! -f "$state/no-begun" ]; then
      format='{"at":"%s","event":"order_begun","kind":"%s","order_id":"%s","target":"%s"}\n'
      printf "$format" "$now" "$kind" "$id" "$target" >> "$STANDIN_LOG"
    fi
    if [ -f "$state/scratch-done" ]; then
      rm -rf "$LAUNCHER_TEST_ROOT/var/db/dfx-agent-launcher/lima/$target"
      printf '{"at":"%s","event":"order_ended","order_id":"%s","outcome":"done"}\n' "$now" "$id" >> "$STANDIN_LOG"
    else
      format='{"at":"%s","event":"order_ended","fault":"deadline","order_id":"%s","outcome":"failed"}\n'
      printf "$format" "$now" "$id" >> "$STANDIN_LOG"
      if [ ! -f "$state/no-evidence" ]; then
        trigger=$(cat "$state/evidence-trigger" 2> /dev/null || echo deadline)
        format='{"event":"evidence","evidence":{"taken_at":"%s","trigger":"%s"}}\n'
        printf "$format" "$now" "$trigger" >> "$STANDIN_LOG"
      fi
    fi
  fi
  # the daemon is stopped from now on (ps answers T), unless thawed: launchd ran it again at once
  [ -f "$state/thawed" ] || : > "$state/frozen"
  # stop-hangs: the signal went out, but pkill does not return within its bound
  if [ -f "$state/stop-hangs" ]; then
    echo $$ > "$state/hangs"
    exec "$STANDIN_SLEEP" 300
  fi
  exit 0 ;;
-CONT)
  # interrupt-cont: an interrupt of the rehearsal while its SIGCONT goes out; cont-fails: every SIGCONT fails,
  # cont-fails-once only the first
  [ -f "$state/interrupt-cont" ] && kill -TERM "$PPID"
  [ -f "$state/cont-fails" ] && exit 1
  if [ -f "$state/cont-fails-once" ]; then
    rm -f "$state/cont-fails-once"
    exit 1
  fi
  rm -f "$state/frozen"
  exit 0 ;;
-KILL) exit "$(cat "$state/pkill-status" 2> /dev/null || echo 1)" ;;
esac
exit 0
""",
    "pgrep": r"""
case "$1" in
-x)
  # pgrep-fails: a listing that looks valid from a pgrep that fails; pgrep-empty: a success that lists nothing
  if [ -f "$STANDIN_STATE/pgrep-fails" ]; then
    echo 4242
    exit 3
  fi
  [ -f "$STANDIN_STATE/pgrep-empty" ] || echo 4242 ;;
-U) exit "$(cat "$STANDIN_STATE/pgrep-status" 2> /dev/null || echo 1)" ;;
esac
exit 0
""",
    "ps": r"""
[ -f "$STANDIN_STATE/ps-fails" ] && exit 1
if [ "$2" = pgid= ]; then
  # the process group of a VM's process: its own, as Lima's host agent leads one, unless `groups-of` names another;
  # pgid-fails: that answer, and still a failure
  group=$(awk -v pid="$4" '$1 == pid { print $2 }' "$STANDIN_STATE/groups-of" 2> /dev/null)
  echo "  ${group:-$4}"
  [ -f "$STANDIN_STATE/pgid-fails" ] && exit 1
  exit 0
fi
if [ -f "$STANDIN_STATE/still-stopped" ] || [ -f "$STANDIN_STATE/frozen" ]; then echo T; else echo Ss; fi
""",
    "find": r"""
if [ -f "$STANDIN_STATE/find-fails" ]; then
  echo "find: /System/Volumes/Data: Operation not permitted" >&2
  exit 1
fi
[ -f "$STANDIN_STATE/left" ] && cat "$STANDIN_STATE/left"
exit 0
""",
    "sleep": r"""
case "$1" in
1 | 30)
  echo $(( $(cat "$STANDIN_STATE/clock" 2> /dev/null || echo 0) + $1 )) > "$STANDIN_STATE/clock"
  exec "$STANDIN_SLEEP" 0.1 ;;
0 | 2) exit 0 ;;
esac
# the bound of `bounded`'s watcher: it passes only while a command hangs (a stand-in that hangs writes its process ID
# to `hangs` first; the mark stays and counts only while that process lives, so no other watcher can take it away),
# never by how long a loaded machine takes. It ends without passing when its watcher ended (the rehearsal's USR1),
# and ends its watcher when the shell that runs `bounded` is gone (an interrupted rehearsal). Its watcher is a subshell
# of the rehearsal: a parent that is none (the watcher ended before this stand-in started and handed it to another
# process), or a parent that is no longer the watcher, ends the wait, so no ID that is free again keeps it waiting
watcher=$PPID
case $(command -p ps -o args= -p "$watcher") in *stall-rehearsal.sh*) ;; *) exit 0 ;; esac
caller=$(command -p ps -o ppid= -p "$watcher" | tr -d ' ')
while :; do
  hanging=$(cat "$STANDIN_STATE/hangs" 2> /dev/null)
  [ -n "$hanging" ] && kill -0 "$hanging" 2> /dev/null && exit 0
  kill -0 "$watcher" 2> /dev/null || exit 0
  [ "$(command -p ps -o ppid= -p $$ | tr -d ' ')" = "$watcher" ] || exit 0
  if ! kill -0 "$caller" 2> /dev/null; then
    kill -KILL "$watcher"
    exit 0
  fi
  "$STANDIN_SLEEP" 0.05
done
""",
    "date": r"""
# the clock of the rehearsal: the epoch second the scene began plus the seconds the stand-ins let pass, for `+%s` and
# for every time written in UTC (the log's records and the rehearsal's own times), so no real time counts
now=$(( $(cat "$STANDIN_STATE/epoch") + $(cat "$STANDIN_STATE/clock" 2> /dev/null || echo 0) ))
if [ "$*" = +%s ]; then
  echo "$now"
  exit 0
fi
if [ "$1" = -u ]; then
  shift
  command -p date -u -d "@$now" "$@"
  exit $?
fi
command -p date "$@"
""",
}
"""The stand-ins by name. `sleep 1` and `sleep 30` sleep a tenth and let one or 30 seconds of the clock pass, `sleep 2`
(the way back) sleeps none, any other one (the watcher of `bounded`, `sleep 20` and the time left of a deadline) until
the watched command hangs; `date +%s` and every `date -u` tell the second the scene began plus the seconds of that
clock, every other `date` the real time. `date` records no call."""


@dataclass
class Device:
    """A scratch macOS of stand-ins below one directory."""

    root: Path
    bin: Path
    state: Path

    @property
    def log(self) -> Path:
        return self.root / LAUNCHER_HOME / "launcher.log"

    def flag(self, name: str, text: str = "") -> None:
        (self.state / name).write_text(text, encoding="utf-8")

    def calls(self) -> list[str]:
        path = self.state / "calls"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def run(
        self, script: str, *args: str, test_root: bool = True, usr1_ignored: bool = False
    ) -> subprocess.CompletedProcess[str]:
        """The script over the stand-ins; without test_root it runs without the harness's switch, as on a device. With
        usr1_ignored a shell that ignores USR1 starts it, so USR1 is ignored on the script's entry (an ignored signal
        stays ignored across exec)."""
        env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "LAUNCHER_TEST_ROOT": str(self.root),
            "STANDIN_STATE": str(self.state),
            "STANDIN_CALLS": str(self.state / "calls"),
            "STANDIN_LOG": str(self.log),
            "STANDIN_SLEEP": sleep(),
        }
        if not test_root:
            del env["LAUNCHER_TEST_ROOT"]
        ignoring = [shell(), "-c", "trap '' USR1; exec \"$@\"", shell()] if usr1_ignored else []
        return subprocess.run(
            [*ignoring, shell(), str(IMAGES / script), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def spawn(self) -> int:
        """A process that is no child of the test (its shell ends at once), so it is reaped when it is killed."""
        line = f'"{sleep()}" 300 > /dev/null 2>&1 < /dev/null & echo $!'
        started = subprocess.run([shell(), "-c", line], capture_output=True, text=True, check=True)
        pid = int(started.stdout.strip())
        with (self.state / "pids").open("a", encoding="utf-8") as pids:
            pids.write(f"{pid}\n")
        return pid

    def spawn_reaped(self) -> int:
        """A process whose own parent waits for it, so it is reaped as soon as it is killed: no zombie of it answers
        `kill -0` afterwards, whoever else would have to reap it."""
        written = self.state / f"reaped-{len(list(self.state.glob('reaped-*')))}"
        inner = f'"{sleep()}" 300 & echo $! > "{written}"; wait'
        line = f"{shlex.quote(shell())} -c {shlex.quote(inner)} > /dev/null 2>&1 < /dev/null &"
        subprocess.run([shell(), "-c", line], check=True)
        # far beyond a start on a loaded machine; a process that started ends the wait at once
        deadline = time.monotonic() + 60
        while not (written.exists() and written.read_text(encoding="utf-8").endswith("\n")):
            assert time.monotonic() < deadline, "the reaped process did not start"
            time.sleep(0.02)
        pid = int(written.read_text(encoding="utf-8"))
        with (self.state / "pids").open("a", encoding="utf-8") as pids:
            pids.write(f"{pid}\n")
        return pid


def shell() -> str:
    found = shutil.which("sh")
    assert found
    return found


def sleep() -> str:
    found = shutil.which("sleep")
    assert found
    return found


@pytest.fixture
def device(tmp_path: Path) -> Iterator[Device]:
    found = Device(root=tmp_path / "root", bin=tmp_path / "bin", state=tmp_path / "state")
    for path in (found.root, found.bin, found.state):
        path.mkdir()
    for system in SYSTEM_DIRS:
        (found.root / system).mkdir(parents=True)
    found.flag("epoch", f"{int(time.time())}\n")
    for name, body in STANDINS.items():
        script = found.bin / name
        record = "" if name == "date" else RECORD + "\n"
        script.write_text("#!/bin/sh\n" + record + body.lstrip("\n"), encoding="utf-8")
        script.chmod(0o755)
    yield found
    pids = found.state / "pids"
    for line in pids.read_text(encoding="utf-8").split() if pids.exists() else []:
        # only a stand-in process that still lives: an ID of one that ended may belong to another process by now
        with contextlib.suppress(OSError):
            if Path(f"/proc/{line}/cmdline").read_bytes().split(b"\0")[1:2] == [b"300"]:
                os.kill(int(line), signal.SIGKILL)


def directory(device: Device, users: str, primary: str, groups: str) -> None:
    device.flag("users", users)
    device.flag("primary", primary)
    device.flag("groups", groups)


def install(
    device: Device, tmp_path: Path, *, args: tuple[str, ...] = ARGS, missing: str = ""
) -> subprocess.CompletedProcess[str]:
    """install.sh with a release directory (without the file `missing`) and the pinned limactl of ARGS on the disk."""
    release = tmp_path / "release"
    release.mkdir()
    for name in ("agent-launcher", "swiss.dfx.agent-launcher.plist", "hub-roots.pem"):
        if name != missing:
            (release / name).write_text(name, encoding="utf-8")
    limactl = device.root / ARGS[1].lstrip("/")
    limactl.parent.mkdir(parents=True, exist_ok=True)
    limactl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    limactl.chmod(0o755)
    return device.run("install.sh", str(release), *args)


def created(device: Device) -> list[str]:
    return [call for call in device.calls() if call.startswith("dscl . -create")]


def test_a_clean_installation_creates_the_one_account_and_writes_its_files(device: Device, tmp_path: Path) -> None:
    directory(device, SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS)
    result = install(device, tmp_path)
    assert result.returncode == 0, result.stderr
    made = created(device)
    assert "dscl . -create /Groups/_agentlauncher PrimaryGroupID 470" in made
    assert f"dscl . -create {ACCOUNT_RECORD} UniqueID 470" in made
    assert f"dscl . -create {ACCOUNT_RECORD} PrimaryGroupID 470" in made
    config = json.loads((device.root / SETTINGS / "config.json").read_text(encoding="utf-8"))
    assert config["home"] == "/var/db/dfx-agent-launcher"
    assert config["ca_file"] == "/Library/Application Support/DFXAgentLauncher/hub-roots.pem"
    assert (config["limactl"], config["max_vms"], config["network"]) == ("/opt/lima/bin/limactl", 4, "user")
    assert (device.root / "opt/dfx-agent-launcher/bin/agent-launcher").is_file()
    for sub in ("identity/keys", "lima", "images", "run"):
        assert (device.root / LAUNCHER_HOME / sub).is_dir(), sub
    plist = device.root / PLIST
    assert plist.is_file()
    assert f"launchctl bootstrap system {plist}" in device.calls()


def test_a_second_installation_over_the_account_creates_nothing(device: Device, tmp_path: Path) -> None:
    directory(device, SYSTEM_USERS + ACCOUNT, SYSTEM_PRIMARY + ACCOUNT, SYSTEM_GROUPS + ACCOUNT)
    result = install(device, tmp_path)
    assert result.returncode == 0, result.stderr
    assert created(device) == []


@pytest.mark.parametrize(
    ("users", "primary", "groups", "reason"),
    [
        ("_agentlauncher 501\n", ACCOUNT, "", "the account _agentlauncher exists with UID 501"),
        (ACCOUNT, "_agentlauncher 20\n", "", "the account _agentlauncher exists with the group ID 20"),
        ("", "", "_agentlauncher 471\n", "the group _agentlauncher exists with GID 471"),
        ("_other 470\n", "_other 470\n", "", "UID 470 is taken by _other"),
        # every holder of the ID is examined, not only the first one
        (ACCOUNT + "_second 470\n", ACCOUNT, "", "UID 470 is taken by _agentlauncher _second"),
        ("", "", "staff 470\n", "GID 470 is taken by staff"),
        # an account whose primary group ID is 470 holds the GID also without a group record of it
        ("_other 501\n", "_other 470\n", "", "GID 470 is the primary group of _other"),
    ],
    ids=["account-uid", "account-group", "group-gid", "uid-taken", "uid-twice", "gid-taken", "gid-primary"],
)
def test_a_collision_refuses_before_anything_changes(
    device: Device, tmp_path: Path, *, users: str, primary: str, groups: str, reason: str
) -> None:
    directory(device, SYSTEM_USERS + users, SYSTEM_PRIMARY + primary, SYSTEM_GROUPS + groups)
    result = install(device, tmp_path)
    assert result.returncode == 3, result
    assert reason in result.stderr
    assert "nothing was changed" in result.stderr
    assert created(device) == []
    assert not (device.root / PROGRAM_DIR).exists()
    assert not (device.root / SETTINGS).exists()
    assert not (device.root / PLIST).exists()


def test_a_root_without_the_launch_daemons_of_macos_refuses_the_installation(device: Device, tmp_path: Path) -> None:
    directory(device, SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS)
    (device.root / DAEMONS).rmdir()
    result = install(device, tmp_path)
    assert result.returncode == 3, result
    assert "the system directory /Library/LaunchDaemons is missing" in result.stderr
    assert "nothing was changed" in result.stderr
    assert device.calls() == ["id -u"]
    assert not (device.root / DAEMONS).exists()
    assert not (device.root / PROGRAM_DIR).exists()


@pytest.mark.parametrize("answer", ["fails", "empty", "no-root"])
def test_a_directory_that_cannot_be_read_refuses_the_installation(device: Device, tmp_path: Path, answer: str) -> None:
    listings = {"fails": (SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS), "empty": ("", "", "")}
    # a listing that names no ID 0 is no usable answer of the directory
    directory(device, *listings.get(answer, (SYSTEM_USERS, SYSTEM_PRIMARY, "staff 20\n")))
    if answer == "fails":
        device.flag("dscl-list-fails")
    result = install(device, tmp_path)
    assert result.returncode == 3, result
    assert "nothing was changed" in result.stderr
    assert created(device) == []
    assert not (device.root / PROGRAM_DIR).exists()


@pytest.mark.parametrize(
    ("index", "value", "reason"),
    [
        (0, "http://hub.example", "the hub origin is no https://host[:port] without a path"),
        (0, "https://hub.example/v1", "the hub origin is no https://host[:port] without a path"),
        (0, 'https://hub.example","x":"y', "the hub origin holds a character outside"),
        (1, "opt/lima/bin/limactl", "the limactl path is not absolute"),
        (1, "/opt/lima/bin/../bin/limactl", "the limactl path is no clean path"),
        (1, "/opt/lima/bin/missing", "the limactl path names no executable file"),
        (2, "0", "max VMs is a whole number from 1 to 64"),
        (2, "65", "max VMs is a whole number from 1 to 64"),
        (2, "007", "max VMs is a whole number from 1 to 64"),
        (2, "4x", "max VMs is a whole number from 1 to 64"),
        (3, "bridged", "network is user or vznat"),
    ],
    ids=[
        "http",
        "path",
        "json",
        "relative",
        "unclean",
        "missing",
        "zero",
        "above",
        "leading-zero",
        "no-number",
        "network",
    ],
)
def test_an_argument_the_launcher_would_refuse_changes_nothing(
    device: Device, tmp_path: Path, *, index: int, value: str, reason: str
) -> None:
    """Every argument is checked against the launcher's configuration rules before the first change: a configuration
    the launcher refuses would leave a KeepAlive job that ends with exit 70 at every start."""
    directory(device, SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS)
    args = list(ARGS)
    args[index] = value
    result = install(device, tmp_path, args=tuple(args))
    assert result.returncode == 2, result
    assert reason in result.stderr
    assert "nothing was changed" in result.stderr
    assert device.calls() == ["id -u"]
    assert not (device.root / PROGRAM_DIR).exists()
    assert not (device.root / SETTINGS).exists()
    assert not (device.root / PLIST).exists()


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (ARGS[:3], "it takes exactly five arguments, not 4"),
        ((*ARGS, "extra"), "it takes exactly five arguments, not 6"),
        (("https://hub.example:99999", *ARGS[1:]), "the port of the hub origin is a whole number from 1 to 65535"),
        (("https://hub.example:65536", *ARGS[1:]), "the port of the hub origin is a whole number from 1 to 65535"),
        (("https://hub.example:0", *ARGS[1:]), "the port of the hub origin is a whole number from 1 to 65535"),
        (("https://hub.example:0443", *ARGS[1:]), "the port of the hub origin is a whole number from 1 to 65535"),
    ],
    ids=["missing", "extra", "port-above", "port-65536", "port-zero", "port-leading-zero"],
)
def test_a_refused_invocation_of_the_installation_changes_nothing(
    device: Device, tmp_path: Path, args: tuple[str, ...], reason: str
) -> None:
    """A missing or an extra argument and a port outside 1 to 65535 are refused with exit 2 before the first change,
    never by the shell's own error of an unset argument."""
    directory(device, SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS)
    result = install(device, tmp_path, args=args)
    assert result.returncode == 2, result
    assert reason in result.stderr
    assert "nothing was changed" in result.stderr
    assert device.calls() == ["id -u"]
    assert not (device.root / PROGRAM_DIR).exists()
    assert not (device.root / SETTINGS).exists()
    assert not (device.root / PLIST).exists()


def test_the_highest_port_is_installed(device: Device, tmp_path: Path) -> None:
    directory(device, SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS)
    result = install(device, tmp_path, args=("https://hub.example:65535", *ARGS[1:]))
    assert result.returncode == 0, result.stderr
    config = json.loads((device.root / SETTINGS / "config.json").read_text(encoding="utf-8"))
    assert config["hub_url"] == "https://hub.example:65535"


def test_a_release_without_one_of_its_files_changes_nothing(device: Device, tmp_path: Path) -> None:
    directory(device, SYSTEM_USERS, SYSTEM_PRIMARY, SYSTEM_GROUPS)
    result = install(device, tmp_path, missing="hub-roots.pem")
    assert result.returncode == 2, result
    assert "the release directory holds no hub-roots.pem" in result.stderr
    assert device.calls() == ["id -u"]
    assert created(device) == []


INSTALLED = (
    "opt/dfx-agent-launcher/bin/agent-launcher",
    f"{SETTINGS}/config.json",
    PLIST,
    f"{LAUNCHER_HOME}/lima/vm-0000abcd/lima.yaml",
)


def installed(device: Device) -> None:
    for path in INSTALLED:
        target = device.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")


def owned(device: Device) -> None:
    """The directory of an installation: the account and its group hold UID and GID 470, and nothing else does."""
    directory(device, SYSTEM_USERS + ACCOUNT, SYSTEM_PRIMARY + ACCOUNT, SYSTEM_GROUPS + ACCOUNT)


def test_the_way_back_without_vms_keeps_the_account_and_its_home(device: Device) -> None:
    installed(device)
    result = device.run("uninstall.sh")
    assert result.returncode == 0, result.stderr
    assert not (device.root / "opt/dfx-agent-launcher").exists()
    assert not (device.root / SETTINGS).exists()
    assert (device.root / LAUNCHER_HOME / "lima/vm-0000abcd/lima.yaml").is_file()
    assert [call for call in device.calls() if call.startswith(("pkill", "dscl"))] == []


def test_the_way_back_with_vms_removes_the_account_after_its_processes_and_files(device: Device) -> None:
    installed(device)
    owned(device)
    result = device.run("uninstall.sh", "--vms")
    assert result.returncode == 0, result.stderr
    calls = device.calls()
    order = [
        calls.index("pkill -KILL -U 470"),
        calls.index("pgrep -U 470"),
        calls.index("find / /System/Volumes/Data -xdev -user 470 -print -quit"),
        calls.index(f"dscl . -delete {ACCOUNT_RECORD}"),
        calls.index("dscl . -delete /Groups/_agentlauncher"),
    ]
    assert order == sorted(order)
    assert not (device.root / LAUNCHER_HOME).exists()


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ({"users": SYSTEM_USERS + "_someone 470\n"}, "UID 470 is not the account _agentlauncher"),
        ({"users": SYSTEM_USERS}, "held by: nobody"),
        ({"dscl-list-fails": ""}, "the accounts of the directory cannot be read"),
        (
            {"primary": SYSTEM_PRIMARY + "_agentlauncher 20\n"},
            "the account _agentlauncher has the primary group 20, not 470",
        ),
        ({"primary": SYSTEM_PRIMARY + ACCOUNT + "_other 470\n"}, "GID 470 is also the primary group of _agentlauncher"),
        ({"groups": SYSTEM_GROUPS + ACCOUNT + "staff 470\n"}, "GID 470 is held by the group _agentlauncher staff"),
        ({"groups": SYSTEM_GROUPS + "_agentlauncher 471\n"}, "the group _agentlauncher has GID 471, not 470"),
        # a successful answer that is empty or names no ID 0 proves nothing about GID 470
        ({"groups": ""}, "the directory answered no usable list of accounts and groups"),
        ({"users": ACCOUNT}, "the directory answered no usable list of accounts and groups"),
        ({"primary": "garbage\n"}, "the directory answered no usable list of accounts and groups"),
    ],
    ids=[
        "other-account",
        "no-account",
        "unreadable",
        "other-primary",
        "gid-primary",
        "gid-group",
        "group-gid",
        "empty-groups",
        "no-root",
        "broken-primary",
    ],
)
def test_the_way_back_changes_nothing_before_the_account_and_group_are_the_installations(
    device: Device, setup: dict[str, str], reason: str
) -> None:
    """Every check of the account and its group comes before anything ends or goes: on a refusal neither the job, nor
    the program, its settings and LaunchDaemon, nor a process or a file of the account is touched."""
    installed(device)
    owned(device)
    for name, text in setup.items():
        device.flag(name, text)
    result = device.run("uninstall.sh", "--vms")
    assert result.returncode == 1, result
    assert reason in result.stderr
    assert "the account stays" in result.stderr
    assert "nothing was ended" in result.stderr
    touched = ("launchctl", "pkill", "pgrep", "find", "dscl . -delete")
    assert [call for call in device.calls() if call.startswith(touched)] == []
    for path in INSTALLED:
        assert (device.root / path).is_file(), path


@pytest.mark.parametrize(
    ("flag", "text", "reason"),
    [
        ("pkill-status", "2", "the processes of UID 470 cannot be ended"),
        ("pgrep-status", "0", "processes of UID 470 are still alive"),
        ("pgrep-status", "3", "the processes of UID 470 cannot be listed"),
        ("find-fails", "", "the search for files of UID 470 failed"),
        ("left", f"{LEFT}\n", f"files of UID 470 are left (first: {LEFT})"),
    ],
    ids=["pkill-error", "alive", "pgrep-error", "find-error", "residual-file"],
)
def test_the_way_back_keeps_the_account_when_it_cannot_prove_it_is_unused(
    device: Device, flag: str, text: str, reason: str
) -> None:
    installed(device)
    owned(device)
    device.flag(flag, text)
    result = device.run("uninstall.sh", "--vms")
    assert result.returncode == 1, result
    assert reason in result.stderr
    assert "the account stays" in result.stderr
    assert [call for call in device.calls() if call.startswith("dscl . -delete")] == []
    if flag == "find-fails":
        # the error of the search stays visible
        assert "Operation not permitted" in result.stderr


def test_a_deletion_the_directory_refuses_fails_the_way_back_visibly(device: Device) -> None:
    installed(device)
    owned(device)
    device.flag("dscl-delete-fails")
    result = device.run("uninstall.sh", "--vms")
    assert result.returncode != 0
    assert "eDSPermissionError" in result.stderr
    assert "removed the program, the VMs" not in result.stdout


@pytest.mark.parametrize(
    "args",
    [("--vm",), ("-h",), ("--vms", "--vms"), ("--vms", "extra")],
    ids=["misspelt", "help", "twice", "extra"],
)
def test_a_refused_invocation_of_the_way_back_ends_and_removes_nothing(device: Device, args: tuple[str, ...]) -> None:
    """An argument other than --vms alone never selects the plain way back: it is refused before anything ends."""
    installed(device)
    owned(device)
    result = device.run("uninstall.sh", *args)
    assert result.returncode == 2, result
    assert "nothing was ended or removed" in result.stderr
    assert device.calls() == ["id -u"]
    for path in INSTALLED:
        assert (device.root / path).is_file(), path


def test_a_job_that_was_not_loaded_is_named_and_the_way_back_goes_on(device: Device) -> None:
    installed(device)
    device.flag("unloaded")
    result = device.run("uninstall.sh")
    assert result.returncode == 0, result.stderr
    assert "the job system/swiss.dfx.agent-launcher was not loaded" in result.stdout
    assert [call for call in device.calls() if call.startswith("launchctl bootout")] == []
    assert not (device.root / PLIST).exists()


def test_the_job_is_shown_gone_before_the_program_goes(device: Device) -> None:
    installed(device)
    result = device.run("uninstall.sh")
    assert result.returncode == 0, result.stderr
    assert "the job system/swiss.dfx.agent-launcher was booted out" in result.stdout
    calls = [call for call in device.calls() if call.startswith("launchctl")]
    assert calls == [
        "launchctl print system/swiss.dfx.agent-launcher",
        f"launchctl bootout system {device.root / PLIST}",
        "launchctl print system/swiss.dfx.agent-launcher",
    ]


@pytest.mark.parametrize(
    ("flag", "text", "reason"),
    [
        ("bootout-fails", "", "is still loaded after its bootout (bootout ended with 5; asked 10 times)"),
        ("stays-loaded", "", "is still loaded after its bootout (bootout ended with 0; asked 10 times)"),
        ("print-status", "1", "launchctl print system/swiss.dfx.agent-launcher ended with 1"),
    ],
    ids=["bootout-fails", "stays-loaded", "print-fails"],
)
@pytest.mark.parametrize("vms", [False, True], ids=["plain", "vms"])
def test_a_job_not_shown_gone_keeps_every_file(device: Device, flag: str, text: str, reason: str, vms: bool) -> None:
    """A bootout that fails, a job that stays loaded through the bounded wait and an inspection that fails end the way
    back with exit 1 before anything is removed or any process of the account is ended."""
    installed(device)
    owned(device)
    device.flag(flag, text)
    result = device.run("uninstall.sh", *(["--vms"] if vms else []))
    assert result.returncode == 1, result
    assert reason in result.stderr
    assert "nothing was removed" in result.stderr
    assert [call for call in device.calls() if call.startswith(("pkill", "pgrep", "find", "dscl . -delete"))] == []
    for path in INSTALLED:
        assert (device.root / path).is_file(), path
    printed = device.calls().count("launchctl print system/swiss.dfx.agent-launcher")
    # the first inspection, then one a second after the bootout until the bound
    assert printed == (1 if flag == "print-status" else 11)


def rehearsal(device: Device, *, limactl_answers: bool = True, limactl_script: str | None = None) -> None:
    """A device with an installed, reporting launcher and a VM whose host agent lives.

    The pinned limactl answers at once, or hangs like one that looks up its user until `bounded` kills it (the
    rehearsal runs it with an empty environment, so the stand-in names its mark of a hang and the real sleep itself);
    `limactl_script` replaces it, an empty text leaves it out of the disk.
    """
    limactl = device.bin / "limactl-pinned"
    hangs = f'#!/bin/sh\necho $$ > "{device.state / "hangs"}"\nexec "{sleep()}" 300\n'
    script = "#!/bin/sh\nexit 0\n" if limactl_answers else hangs
    if limactl_script != "":
        limactl.write_text(script if limactl_script is None else limactl_script, encoding="utf-8")
        limactl.chmod(0o755)
    settings = device.root / SETTINGS
    settings.mkdir(parents=True)
    config = json.dumps({"limactl": str(limactl)}, separators=(",", ":"))
    (settings / "config.json").write_text(config, encoding="utf-8")
    vm = device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd"
    vm.mkdir(parents=True)
    agent = device.spawn()
    (vm / "ha.pid").write_text(f"{agent}\n", encoding="utf-8")
    # the vz driver runs in the host agent: Lima's vz.pid holds the host agent's process ID
    (vm / "vz.pid").write_text(f"{agent}\n", encoding="utf-8")
    # the stopped scratch VM the operator's scratch order deletes
    (device.root / LAUNCHER_HOME / "lima" / SCRATCH_VM).mkdir()
    device.flag("launcher", f"{device.spawn()}\n")
    # records of earlier runs: never evidence of this one
    device.log.write_text(
        f'{{"at":"{OLD}","event":"reported","open_orders":0}}\n'
        f'{{"at":"{OLD}","event":"order_ended","fault":"deadline","order_id":"{ORDER}","outcome":"failed"}}\n'
        f'{{"event":"evidence","evidence":{{"taken_at":"{OLD}","trigger":"deadline"}}}}\n',
        encoding="utf-8",
    )


def test_the_rehearsal_passes_on_fresh_evidence_of_every_step(device: Device) -> None:
    rehearsal(device, limactl_answers=False)
    device.flag("scratch", ORDER)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout
    assert "leads its own process group" in result.stdout
    assert "of vm-0000abcd lives in the process group" in result.stdout
    calls = device.calls()
    assert calls.index("pkill -STOP -x opendirectoryd") < calls.index("pkill -CONT -x opendirectoryd")
    assert "launchctl kickstart -k system/swiss.dfx.agent-launcher" in calls
    # the rehearsal names no account to any program; `id -u root` is the check of the resumed directory service
    named = [call for call in calls if call != "id -u root" and (" -U " in call or " -u " in call)]
    assert named == []


DONE = {"scratch": ORDER, "scratch-done": ""}
"""The scratch order deletes the scratch VM and ends `done` (limactl answers)."""
BEGAN = "no stop or delete of a scratch VM that existed at the freeze began"
NO_EVIDENCE = "no evidence snapshot of a deadline since the freeze"


@pytest.mark.parametrize(
    ("setup", "answers", "failure"),
    [
        ({}, True, "no result of the scratch order"),
        ({"scratch": ORDER, "no-evidence": ""}, False, NO_EVIDENCE),
        # a snapshot of the watchdog shows no deadline of the scratch order's call
        ({"scratch": ORDER, "evidence-trigger": "watchdog"}, False, NO_EVIDENCE),
        # an order that ended by its deadline proves a limactl call only as a stop or delete of a scratch VM
        ({"scratch": ORDER, "scratch-kind": "start"}, False, f"the scratch order {ORDER} is no stop or delete"),
        ({"scratch": ORDER, "scratch-kind": "stop"}, False, f"the scratch VM {SCRATCH_VM} did not run at the freeze"),
        ({**DONE, "silent": ""}, True, "kickstart: no new launcher with a new report within 30 s"),
        # a report without the start record of the new process: the process before it may have written it
        ({**DONE, "no-start": ""}, True, "kickstart: no new launcher with a new report within 30 s"),
        # the report comes, but only after the restart's 30 s of the clock passed in slow calls of launchctl
        ({**DONE, "slow-print": ""}, True, "kickstart: no new launcher with a new report within 30 s"),
        ({**DONE, "cont-fails": ""}, True, "opendirectoryd was not resumed"),
        ({**DONE, "still-stopped": ""}, True, "opendirectoryd was not resumed"),
        ({**DONE, "lookups-fail": ""}, True, "lookups do not answer"),
        # an inspection of the resumed daemon that fails proves nothing, also with a listing that looks valid, and a
        # success that lists no daemon proves nothing either
        ({**DONE, "pgrep-fails": ""}, True, "opendirectoryd was not resumed"),
        ({**DONE, "pgrep-empty": ""}, True, "opendirectoryd was not resumed"),
        ({**DONE, "ps-fails": ""}, True, "opendirectoryd was not resumed"),
        # a process group that ps names in an answer it fails is no group
        ({**DONE, "pgid-fails": ""}, True, "is in the process group unknown, not its own"),
        # no proof that the scratch order made a limactl call: no begun record, a VM that was not there, a failure
        ({**DONE, "no-begun": ""}, True, BEGAN),
        ({**DONE, "scratch-target": "vm-0000beef"}, True, BEGAN),
        ({"scratch": ORDER}, True, f"the scratch order {ORDER} did not end done"),
        # launchd's state of the launcher at the end names no exit code
        ({**DONE, "last-unreadable": ""}, True, "launchd's state of the launcher could not be read"),
        # opendirectoryd ran again before the end of the observation: no step is known to have run during a freeze
        ({**DONE, "thawed": ""}, True, "opendirectoryd was not stopped at the end of the observation"),
    ],
    ids=[
        "stale-scratch-result",
        "no-evidence",
        "watchdog-evidence",
        "deadline-of-a-start",
        "deadline-of-a-stop-of-a-stopped-vm",
        "no-report-after-restart",
        "report-without-start",
        "report-after-deadline",
        "resume-fails",
        "still-stopped",
        "lookups",
        "pgrep-fails",
        "pgrep-empty",
        "ps-fails",
        "pgid-fails",
        "scratch-not-begun",
        "scratch-vm-absent",
        "scratch-not-done",
        "launchd-unread",
        "thawed",
    ],
)
def test_the_rehearsal_fails_on_missing_or_stale_evidence(
    device: Device, setup: dict[str, str], answers: bool, failure: str
) -> None:
    rehearsal(device, limactl_answers=answers)
    for name, text in setup.items():
        device.flag(name, text)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert failure in result.stdout, whole(device, result)
    assert "PASS" not in result.stdout, whole(device, result)


def whole(device: Device, result: subprocess.CompletedProcess[str]) -> str:
    """Everything a rehearsal left, for the message of a failed assertion: pytest cuts the compared texts to their
    ends, and a failure that shows only on a loaded runner is then seen once, without the lines that name its cause
    (which failures the rehearsal counted, what its shells wrote about ended processes, the calls of the stand-ins in
    their order and the records of the log)."""
    log = device.log.read_text(encoding="utf-8", errors="replace") if device.log.exists() else ""
    parts = {"stdout": result.stdout, "stderr": result.stderr, "calls": "\n".join(device.calls()), "log": log}
    return "\n".join(f"--- {name} ---\n{text}" for name, text in parts.items())


def test_the_rehearsal_passes_when_limactl_answers_and_the_scratch_vm_is_gone(device: Device) -> None:
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "measured: limactl --version answered" in result.stdout
    assert "PASS" in result.stdout
    assert not (device.root / LAUNCHER_HOME / "lima" / SCRATCH_VM).exists()


def test_a_freeze_with_more_than_30_s_without_a_report_fails(device: Device) -> None:
    """The reports are checked over the whole freeze: one minute after the restarts without a report fails."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "1")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "the longest time without a report during the freeze was" in result.stdout
    assert "PASS" not in result.stdout


def test_a_stop_that_does_not_return_keeps_the_resume_armed(device: Device) -> None:
    """A `pkill -STOP` that ran into its bound may have stopped opendirectoryd: the rehearsal ends and resumes it."""
    rehearsal(device)
    device.flag("scratch", ORDER)
    device.flag("stop-hangs")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "pkill -STOP ended with 124" in result.stderr
    calls = device.calls()
    assert calls.index("pkill -STOP -x opendirectoryd") < calls.index("pkill -CONT -x opendirectoryd")
    assert "opendirectoryd resumed, lookups answer again" in result.stdout


@pytest.mark.parametrize(
    ("script", "status"),
    [("exit 1", 1), ("exit 124", 124), ('kill -9 "$$"', 137)],
    ids=["error", "own-124", "own-signal"],
)
def test_a_limactl_that_answers_with_an_error_is_no_measurement(device: Device, script: str, status: int) -> None:
    """Only the bound of the rehearsal's own watcher measures a lookup: limactl's own 124 or its end by a signal is no
    measurement."""
    rehearsal(device, limactl_script=f"#!/bin/sh\n{script}\n")
    device.flag("scratch", ORDER)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"limactl --version ended with {status} while opendirectoryd was frozen: no measurement" in result.stdout
    assert "it looks up its user" not in result.stdout
    assert "PASS" not in result.stdout


@pytest.mark.parametrize(
    ("minutes", "test_root", "message"),
    [
        ("0", False, "a freeze of 0 minutes is no rehearsal"),
        ("x", True, "the minutes are no whole number"),
        ("-1", True, "the minutes are no whole number"),
    ],
    ids=["zero-on-a-device", "no-number", "negative"],
)
def test_the_rehearsal_refuses_a_freeze_without_whole_minutes(
    device: Device, minutes: str, test_root: bool, message: str
) -> None:
    """A freeze of 0 minutes runs only under the harness's own switch; on a device, and with no whole number, the
    rehearsal refuses before it calls any program."""
    rehearsal(device)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, minutes, test_root=test_root)
    assert result.returncode == 2, result.stdout + result.stderr
    assert message in result.stderr
    assert device.calls() == []


def test_the_rehearsal_refuses_a_start_with_usr1_ignored(device: Device) -> None:
    """USR1 ignored on entry stays ignored in every watcher of `bounded`, so no bound could end early and a late kill -9
    could hit a free process ID: the rehearsal refuses before it calls any program or freezes anything."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0", usr1_ignored=True)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "stall-rehearsal: USR1 is ignored, so no bound of a call could end early" in result.stderr
    assert result.stdout == ""
    assert device.calls() == []
    assert not (device.state / "frozen").exists()


def test_an_interrupt_while_the_resume_runs_is_ignored_until_it_is_verified(device: Device) -> None:
    """An interrupt during the SIGCONT neither starts a second resume nor ends the script before the check."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    device.flag("interrupt-cont")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opendirectoryd resumed, lookups answer again" in result.stdout
    assert "PASS" in result.stdout
    assert device.calls().count("pkill -CONT -x opendirectoryd") == 1
    assert not (device.state / "frozen").exists()


def test_a_resume_that_failed_stays_armed_and_is_tried_again_at_the_end(device: Device) -> None:
    """The first SIGCONT fails: the rehearsal fails with what to do by hand, and its end sends SIGCONT once more."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    device.flag("cont-fails-once")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "run 'killall -CONT opendirectoryd' by hand now" in result.stdout
    assert "opendirectoryd resumed, lookups answer again" in result.stdout
    assert "PASS" not in result.stdout
    assert device.calls().count("pkill -CONT -x opendirectoryd") == 2
    assert not (device.state / "frozen").exists()


def test_the_rehearsal_refuses_a_configuration_without_an_executable_limactl(device: Device) -> None:
    rehearsal(device, limactl_script="")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 2, result
    assert "the configuration names no executable limactl" in result.stderr
    assert "pkill -STOP -x opendirectoryd" not in device.calls()


def test_the_rehearsal_refuses_a_host_agent_without_a_positive_process_id(device: Device) -> None:
    rehearsal(device)
    (device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd" / "ha.pid").write_text("0\n", encoding="utf-8")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 2, result
    assert "runs no host agent" in result.stderr
    assert "pkill -STOP -x opendirectoryd" not in device.calls()


def _vm_pid(device: Device, name: str) -> str:
    return (device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd" / name).read_text(encoding="utf-8").strip()


def test_a_host_agent_outside_a_group_of_its_own_fails_the_rehearsal(device: Device) -> None:
    """The group end after a finished call would end a host agent in the call's group: the rehearsal fails on it."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    agent = _vm_pid(device, "ha.pid")
    device.flag("groups-of", f"{agent} 1\n")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"the host agent {agent} of vm-0000abcd is in the process group 1, not its own" in result.stdout
    assert "PASS" not in result.stdout


def _qemu(device: Device) -> int:
    """The rehearsal's device with a driver of its own process (qemu.pid) instead of vz.pid; its process ID."""
    vm = device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd"
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    (vm / "vz.pid").unlink()
    driver = device.spawn()
    (vm / "qemu.pid").write_text(f"{driver}\n", encoding="utf-8")
    return driver


@pytest.mark.parametrize("group", ["own", "agent"])
def test_a_qemu_driver_in_its_own_group_or_the_host_agents_passes(device: Device, group: str) -> None:
    driver = _qemu(device)
    expected = str(driver) if group == "own" else _vm_pid(device, "ha.pid")
    device.flag("groups-of", f"{driver} {expected}\n")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"the driver {driver} of vm-0000abcd lives in the process group {expected}" in result.stdout


def test_a_qemu_driver_in_another_group_fails_the_rehearsal(device: Device) -> None:
    driver = _qemu(device)
    device.flag("groups-of", f"{driver} 1\n")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"the driver {driver} of vm-0000abcd is in the process group 1, not its own" in result.stdout
    assert "PASS" not in result.stdout


def test_a_vm_without_a_living_driver_fails_the_rehearsal(device: Device) -> None:
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    (device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd" / "vz.pid").unlink()
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "vm-0000abcd has no living driver" in result.stdout
    assert "PASS" not in result.stdout


@pytest.mark.parametrize(
    ("last", "passes", "message"),
    [
        (
            "last terminating signal = Killed: 9",
            True,
            "launchd names the rehearsal's kill -9 as the launcher's last end",
        ),
        ("last exit code = 0", True, "PASS"),
        ("last exit code = 78", False, "xpcproxy ended the launcher with exit 78"),
        ("last terminating signal = Terminated: 15", False, "another last end of the launcher than the rehearsal's"),
        ("last exit code = (never exited)", False, "it names neither a last exit code nor a signal"),
    ],
    ids=["killed", "exit-0", "exit-78", "terminated", "never-exited"],
)
def test_launchds_last_end_of_the_launcher_is_read_in_each_wording(
    device: Device, last: str, passes: bool, message: str
) -> None:
    """After the rehearsal's kill -9 launchd names the launcher's last end by its signal or by an exit code: the signal
    of that kill and an exit code other than 78 pass, exit 78, another signal and a state that names neither fail."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    device.flag("last-end", last)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == (0 if passes else 1), result.stdout + result.stderr
    assert message in result.stdout
    assert ("PASS" in result.stdout) == passes


def test_the_rehearsal_passes_on_launchds_own_wording_after_the_kill(device: Device) -> None:
    """Without a wording of the test, the stand-in names the end launchd keeps: the kill -9 by its signal."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "launchd names the rehearsal's kill -9 as the launcher's last end (Killed: 9)" in result.stdout


def test_a_launchctl_print_that_fails_shows_no_launcher(device: Device) -> None:
    """A print that names a process ID and still fails proves nothing: the rehearsal refuses to start."""
    rehearsal(device)
    device.flag("scratch", ORDER)
    device.flag("print-status", "1")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "the launcher does not run (launchctl print failed or named no process ID)" in result.stderr
    assert "pkill -STOP -x opendirectoryd" not in device.calls()


@pytest.mark.parametrize("pair", ["stale-vz", "both", "qemu-is-the-agent"])
def test_a_contradictory_or_stale_driver_file_fails_the_rehearsal(device: Device, pair: str) -> None:
    """vz.pid names the host agent's own process and qemu.pid a process of its own, never both: a vz.pid that names
    another process fails even when that process leads a group of its own, and so do both files and a qemu.pid that
    names the host agent."""
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    vm = device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd"
    agent = _vm_pid(device, "ha.pid")
    if pair == "stale-vz":
        (vm / "vz.pid").write_text(f"{device.spawn()}\n", encoding="utf-8")
    elif pair == "both":
        (vm / "qemu.pid").write_text(f"{device.spawn()}\n", encoding="utf-8")
    else:
        (vm / "vz.pid").unlink()
        (vm / "qemu.pid").write_text(f"{agent}\n", encoding="utf-8")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "vm-0000abcd has no living driver: vz.pid must name the host agent" in result.stdout
    assert "PASS" not in result.stdout


def test_a_driver_that_alone_ends_with_the_restart_fails_the_rehearsal(device: Device) -> None:
    """The driver is checked after each restart and at the end, not only before the freeze: a qemu driver that ends
    with the kickstart while its host agent lives fails the rehearsal. Its parent reaps it at once, so no zombie of it
    answers the rehearsal's kill -0."""
    vm = device.root / LAUNCHER_HOME / "lima" / "vm-0000abcd"
    rehearsal(device)
    for name, text in DONE.items():
        device.flag(name, text)
    (vm / "vz.pid").unlink()
    driver = device.spawn_reaped()
    (vm / "qemu.pid").write_text(f"{driver}\n", encoding="utf-8")
    device.flag("driver-dies", f"{driver}\n")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"the driver {driver} of vm-0000abcd lives in the process group {driver}" in result.stdout
    assert f"the driver {driver} of vm-0000abcd ended with the restart" in result.stdout
    assert "the host agent of vm-0000abcd ended" not in result.stdout
    assert "PASS" not in result.stdout


def test_an_interrupted_rehearsal_resumes_the_directory_service_and_ends(device: Device) -> None:
    rehearsal(device)
    device.flag("scratch", ORDER)
    device.flag("interrupt")
    result = device.run("stall-rehearsal.sh", "vm-0000abcd", ORDER, "0")
    assert result.returncode == 130, result.stdout + result.stderr
    assert "interrupted" in result.stdout
    assert "PASS" not in result.stdout
    assert device.calls().count("pkill -CONT -x opendirectoryd") == 1
    assert "kill -9" not in result.stdout
