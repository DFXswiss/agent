"""U-RUN-workvm slot partial clones (HOT-59): the leftover of an interrupted clone in a slot account's Lima home is
removed through the same `sudo -n -u <account> <wrapper>` as every `limactl` call of that slot, never by the runner
touching the directory (the runner account may not read a slot home, 0700).

The double for slot accounts: a `sudo` on `PATH` that checks `-n -u <account>`, records the account and runs the
program as the test's own account; the program is the real wrapper of `accounts.wrapper_script` (so its checks and its
removal are what production runs), and `limactl` behind it is a small script that answers like Lima 2.3.0 for an
instance directory without `lima.yaml` (listed `Broken`, `delete -f` refuses it "in case it is currently being cloned
into", `cmd/limactl/delete.go`).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import lima as lima_module
from agent_runner.vm.lima import Instance, Lima, LimaError
from agent_runner.workvm import accounts
from agent_runner.workvm.shell import SlotCommand

PREFIX = "agent"
NAME = "agentwvm-0a1b2c3d"

SUDO = """#!/bin/sh
[ "$1" = -n ] && [ "$2" = -u ] || {{ echo "sudo double: unexpected $*" >&2; exit 1; }}
printf '%s\\n' "$3" >> "{log}"
shift 3
exec "$@"
"""

LIMACTL = """#!/bin/sh
name=$(for last; do :; done; echo "$last")
dir="$LIMA_HOME/$name"
case "$1" in
  list)
    if [ -d "$dir" ]; then
      printf '{"name":"%s","status":"Broken","dir":"%s","LimaHome":"%s"}\\n' "$name" "$dir" "$LIMA_HOME"
    else
      echo "level=fatal msg=\\"No instance matching $name\\"" >&2; exit 1
    fi ;;
  delete)
    if [ -d "$dir" ] && [ ! -e "$dir/lima.yaml" ]; then
      echo "level=fatal msg=\\"instance \\`$name\\` directory exists but its lima.yaml could not be read; it was NOT \
deleted, in case it is currently being cloned into.\\"" >&2
      exit 1
    fi
    rm -rf "$dir"
    echo "level=warning msg=\\"Ignoring non-existent instance \\`$name\\`\\"" >&2 ;;
esac
"""


def _executable(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class Slots:
    """One slot account (the test's own account name) with its home below `root`, reached only through the doubles."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.account = subprocess.run(["/usr/bin/id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
        if not accounts._ACCOUNT_RE.fullmatch(self.account) or os.geteuid() < accounts._MIN_UID:
            pytest.skip("the account running the tests has no valid slot account name or UID")
        bindir = tmp_path / "bin"
        bindir.mkdir()
        self.sudo_log = tmp_path / "sudo.log"
        _executable(bindir / "sudo", SUDO.format(log=self.sudo_log))
        limactl = _executable(bindir / "limactl", LIMACTL)
        self.root = tmp_path / "homes"
        self.lima_home = self.root / self.account / "lima"
        self.lima_home.mkdir(parents=True)
        self.wrapper = _executable(
            tmp_path / "wrapper", accounts.wrapper_script({self.account: os.geteuid()}, str(self.root), str(limactl))
        )
        monkeypatch.setenv("PATH", f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}")
        self.command = SlotCommand((self.account,), wrapper=str(self.wrapper), home_root=str(self.root))

    def broken(self, name: str = NAME) -> Path:
        """The leftover of HOT-59: `disk`, `boot-session.tmp` and `ha.stderr.log`, no `lima.yaml`."""
        directory = self.lima_home / name
        directory.mkdir()
        for file in ("disk", "boot-session.tmp", "ha.stderr.log"):
            (directory / file).write_bytes(b"x")
        return directory

    def accounts_used(self) -> list[str]:
        return self.sudo_log.read_text(encoding="utf-8").split() if self.sudo_log.exists() else []

    def wrap(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sudo", "-n", "-u", self.account, str(self.wrapper), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )


@pytest.fixture
def slots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Slots:
    def untouched(_instance: Instance, _timeout: float) -> bool:
        raise AssertionError("the runner touched a slot home itself")

    monkeypatch.setattr(lima_module, "remove_own_partial", untouched)
    return Slots(tmp_path, monkeypatch)


def test_a_broken_leftover_in_a_slot_home_goes_through_the_wrapper(slots: Slots) -> None:
    directory = slots.broken()
    lima = slots.command.lima(0, PREFIX)
    assert lima.delete(NAME) is True
    assert not directory.exists()
    assert set(slots.accounts_used()) == {slots.account}  # every step as the slot account
    assert lima.get(NAME) is None


def test_a_leftover_gone_meanwhile_counts_as_not_there(slots: Slots) -> None:
    remover = slots.command.partial_remover(0)
    assert remover is not None

    def gone(instance: Instance, timeout: float) -> bool:
        for file in Path(instance.dir).iterdir():  # another deletion won the race
            file.unlink()
        Path(instance.dir).rmdir()
        return remover(instance, timeout)

    lima = Lima(slots.command.sync_runner(0), prefix=PREFIX, remove_partial=gone)
    slots.broken()
    assert lima.delete(NAME) is False
    slots.broken()
    with pytest.raises(lima_module.LimaNotFound):
        lima.delete(NAME, missing_ok=False)


def test_a_directory_with_lima_yaml_is_refused_and_kept(slots: Slots) -> None:
    directory = slots.broken()
    lima = slots.command.lima(0, PREFIX)
    remover = slots.command.partial_remover(0)
    assert remover is not None
    (directory / "lima.yaml").write_text("x", encoding="utf-8")  # written after Lima listed it Broken
    instance = Instance(NAME, "Broken", str(directory), 0, 0, 0, {"LimaHome": str(slots.lima_home)})
    with pytest.raises(LimaError) as caught:
        remover(instance, 30.0)
    assert caught.value.code == "lima_failed"
    assert "has_lima_yaml" in caught.value.detail
    assert directory.joinpath("disk").exists()
    assert lima.prefix == PREFIX


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ((NAME, "extra"), "usage"),
        (("../other",), "name"),
        (("Agent",), "name"),
        (("a/b",), "name"),
        (("-rf",), "name"),
        (("a..b",), "name"),
        (("a-",), "name"),
    ],
)
def test_the_wrapper_refuses_anything_but_an_instance_name(slots: Slots, args: tuple[str, ...], reason: str) -> None:
    done = slots.wrap(accounts.PARTIAL_VERB, *args)
    assert done.returncode == 1
    assert f"NOT removed: {reason}" in done.stderr


def test_the_wrapper_never_follows_a_symbolic_link(slots: Slots, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_bytes(b"x")
    (slots.lima_home / NAME).symlink_to(target)
    done = slots.wrap(accounts.PARTIAL_VERB, NAME)
    assert (done.returncode, "not_a_directory" in done.stderr) == (1, True)
    assert (target / "keep").exists()
    directory = slots.broken("agentwvm-1a1b2c3d")
    (directory / "lima.yaml").symlink_to(target / "keep")
    assert "has_lima_yaml" in slots.wrap(accounts.PARTIAL_VERB, directory.name).stderr
    assert directory.exists()


def test_the_wrapper_knows_its_account_by_uid_without_a_name_lookup(slots: Slots, tmp_path: Path) -> None:
    """2026-12-22: `opendirectoryd` of a production runner device answered no lookup, and the wrapper's `id -un` hung
    five minutes in every `limactl` call of the runner. The wrapper now takes its account from the numeric UID written
    in at installation: a slot whose name is not the login name of the UID still works, which a name lookup (red
    before: `id -un` named the test's own account, no slot) refused."""
    root = tmp_path / "slots"
    lima_home = root / "agentwvm07" / "lima"
    (lima_home / NAME).mkdir(parents=True)
    limactl = tmp_path / "bin" / "limactl"
    text = accounts.wrapper_script({"agentwvm07": os.geteuid()}, str(root), str(limactl))
    assert "/usr/bin/id -u)" in text
    assert "-un" not in text
    wrapper = _executable(tmp_path / "by-uid", text)
    done = subprocess.run(
        [str(wrapper), accounts.ALLOCATED_VERB, NAME], capture_output=True, text=True, check=False, timeout=30
    )
    assert (done.returncode, done.stdout.split()[0]) == (0, NAME)
    other = _executable(tmp_path / "other-uid", accounts.wrapper_script({"agentwvm07": os.geteuid() + 1}, str(root)))
    refused = subprocess.run([str(other), "list"], capture_output=True, text=True, check=False, timeout=30)
    assert (refused.returncode, "refused for this account" in refused.stderr) == (126, True)
    assert slots.accounts_used() == []


@pytest.mark.parametrize(("mapping", "field"), [({}, "accounts"), ({"wvm00": 0}, "uid"), ({"Bad": 600}, "account")])
def test_the_wrapper_takes_only_valid_accounts_and_uids(mapping: dict[str, int], field: str) -> None:
    with pytest.raises(RunnerError) as caught:
        accounts.wrapper_script(mapping)
    assert (caught.value.code, caught.value.name) == ("workvm_accounts_invalid", field)


def test_the_wrapper_answers_absent_for_a_missing_directory(slots: Slots) -> None:
    done = slots.wrap(accounts.PARTIAL_VERB, NAME)
    assert (done.returncode, done.stdout.strip()) == (0, accounts.PARTIAL_ABSENT)


def test_an_older_wrapper_makes_the_deletion_fail_not_the_task(slots: Slots, tmp_path: Path) -> None:
    """A wrapper of an installation before HOT-59 passes the word to `limactl`: a `lima_failed`, retried later."""
    slots.broken()
    old = tmp_path / "old-wrapper"
    _executable(old, "#!/bin/sh\necho 'unknown flag' >&2\nexit 1\n")
    command = SlotCommand((slots.account,), wrapper=str(old), home_root=str(slots.root))
    remover = command.partial_remover(0)
    assert remover is not None
    instance = Instance(NAME, "Broken", str(slots.lima_home / NAME), 0, 0, 0, {"LimaHome": str(slots.lima_home)})
    with pytest.raises(LimaError) as caught:
        remover(instance, 30.0)
    assert caught.value.code == "lima_failed"


def test_a_slot_without_its_home_has_no_leftover(tmp_path: Path) -> None:
    command = SlotCommand(("agentwvm00",), home_root=str(tmp_path / "gone"))
    remover = command.partial_remover(0)
    assert remover is not None
    assert remover(Instance(NAME, "Broken", "/x/" + NAME, 0, 0, 0, {}), 1.0) is False


def test_self_mode_removes_its_own_leftover_directly(tmp_path: Path) -> None:
    assert SlotCommand(()).partial_remover(0) is None
    assert SlotCommand(()).lima(0, PREFIX).remove_partial is lima_module.remove_own_partial
    gone = Instance(NAME, "Broken", str(tmp_path / NAME), 0, 0, 0, {})
    assert lima_module.remove_own_partial(gone, 1.0) is False  # removed meanwhile
    target = tmp_path / "elsewhere"
    target.mkdir()
    (tmp_path / NAME).symlink_to(target)
    with pytest.raises(LimaError) as caught:
        lima_module.remove_own_partial(gone, 1.0)
    assert caught.value.detail == "partial clone: not a directory"
    assert target.exists()


def test_a_wrapper_that_hangs_is_a_time_out(slots: Slots, tmp_path: Path) -> None:
    hanging = _executable(tmp_path / "hanging-wrapper", "#!/bin/sh\nexec sleep 30\n")
    command = SlotCommand((slots.account,), wrapper=str(hanging), home_root=str(slots.root))
    remover = command.partial_remover(0)
    assert remover is not None
    instance = Instance(NAME, "Broken", str(slots.lima_home / NAME), 0, 0, 0, {})
    with pytest.raises(lima_module.LimaTimeout):
        remover(instance, 0.3)


def test_a_file_system_error_of_the_removal_is_a_lima_failure_without_the_path(tmp_path: Path) -> None:
    """The class of HOT-59: whatever the removal raises, `delete` answers `LimaError`, never `OSError`."""
    directory = tmp_path / NAME
    directory.mkdir()

    def run(argv: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "list":
            line = f'{{"name":"{NAME}","status":"Broken","dir":"{directory}","LimaHome":"{tmp_path}"}}\n'
            return subprocess.CompletedProcess(argv, 0, line, "")
        return subprocess.CompletedProcess(argv, 1, "", 'msg="... it was NOT deleted, in case ..."')

    def denied(_instance: Instance, _timeout: float) -> bool:
        raise PermissionError(13, "Permission denied", str(directory / "lima.yaml"))

    lima = Lima(run, prefix=PREFIX, remove_partial=denied)  # type: ignore[arg-type]
    with pytest.raises(LimaError) as caught:
        lima.delete(NAME)
    assert (caught.value.code, caught.value.operation) == ("lima_failed", "delete")
    assert "PermissionError errno=EACCES" in caught.value.detail
    assert str(tmp_path) not in caught.value.detail
