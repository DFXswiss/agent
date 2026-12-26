"""U-IMG-crypt (ADR-776 section 4): `workvm-job crypt` opens the task volume of a work VM - a plain dm-crypt device
under the key on stdin, ext4 made once, the task's directories bind-mounted onto it - idempotently and under a lock,
makes an interrupted first opening or copy again, leaves room beside the volume on the VM's disk, and never formats
over a volume another key does not open.

The system calls are recorded (`Calls`), so every path runs as a normal user; with root, `cryptsetup` and
`AGENT_CRYPT_REAL=1` (the work VM of this change, never GitHub's runners) the volume is made for real below a temporary
directory and checked to hold no plaintext."""

from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

HELPER = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files" / "usr" / "local" / "sbin" / "workvm-job"
GIB = 1024**3
LOOP = "/dev/loop7"
DIRECT = ("losetup", "--direct-io=on", LOOP)


def load_helper() -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_job_crypt", str(HELPER))
    spec = importlib.util.spec_from_loader("workvm_job_crypt", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Calls:
    """`_run_quiet` and `_mounted` of the helper: the commands run, their answers, what is mounted and the device
    (`cryptsetup open` makes it, `close` removes it)."""

    def __init__(self, device: str) -> None:
        self.device = device
        self.run: list[tuple[str, ...]] = []
        self.fail: set[str] = set()
        self.mounted: set[str] = set()
        self.active: set[str] = set()

    def quiet(self, *argv: str, stdin: bytes | None = None) -> bool:
        self.run.append(argv)
        name = argv[0] if argv[0] != "systemctl" else f"systemctl {argv[1]}"
        if name in self.fail or " ".join(argv[:2]) in self.fail:
            return False
        if argv[0] == "systemctl" and argv[1] == "is-active":
            return argv[-1] in self.active
        if argv[0] == "mount":
            self.mounted.add(argv[-1])
        if argv[:2] == ("cryptsetup", "open"):
            Path(self.device).touch()
        if argv[:2] == ("cryptsetup", "close"):
            Path(self.device).unlink(missing_ok=True)
        if argv[0] == "cp":  # `cp -a SOURCE/. TARGET/`
            shutil.copytree(argv[2].removesuffix("/."), argv[3], dirs_exist_ok=True)
        return True

    def is_mounted(self, path: str) -> bool:
        return path in self.mounted

    def restart(self) -> None:
        """A restart of the VM: nothing is mounted, the device is gone."""
        self.mounted.clear()
        Path(self.device).unlink(missing_ok=True)


@pytest.fixture
def helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    module = load_helper()
    root = tmp_path / "vm"
    bound = tuple(str(root / name) for name in ("workspace", "tmp", "root"))
    (root / "root").mkdir(parents=True)
    (root / "root" / ".bashrc").write_text("image content")
    calls = Calls(str(root / "device"))
    allocated: list[int] = []

    def allocate(path: str, size: int) -> None:  # sparse here: the size is what counts
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.ftruncate(fd, size)
        os.close(fd)
        allocated.append(size)

    monkeypatch.setattr(module, "VOLUME_DIR", str(root / "task"))
    monkeypatch.setattr(module, "VOLUME", str(root / "task" / "volume"))
    monkeypatch.setattr(module, "VOLUME_NEW", str(root / "task" / "volume.new"))
    monkeypatch.setattr(module, "LOCK", str(root / "task" / "lock"))
    monkeypatch.setattr(module, "DEVICE", calls.device)
    monkeypatch.setattr(module, "MOUNT", str(root / "task" / "mnt"))
    monkeypatch.setattr(module, "BOUND", bound)
    (root / "usr").mkdir()
    monkeypatch.setattr(module, "SYSTEM", (str(root / "usr"), str(root / "opt")))  # the image has no /opt here
    monkeypatch.setattr(module, "_run_quiet", calls.quiet)
    monkeypatch.setattr(module, "_mounted", calls.is_mounted)
    monkeypatch.setattr(module, "_loop_of", lambda path: LOOP if path == module.VOLUME else "")
    monkeypatch.setattr(module, "_allocate", allocate)
    free = types.SimpleNamespace(bytes=100 * GIB)
    monkeypatch.setattr(module, "_free_bytes", lambda _path: free.bytes)
    return types.SimpleNamespace(module=module, calls=calls, root=root, bound=bound, allocated=allocated, free=free)


def crypt(helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, key: bytes, size: str = "1") -> Any:
    reader = types.SimpleNamespace(buffer=types.SimpleNamespace(read=lambda _n: key))
    monkeypatch.setattr(helper.module.sys, "stdin", reader)
    helper.module.cmd_crypt(size)


def test_a_first_opening_makes_the_volume_and_moves_the_task_s_directories_onto_it(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    helper.calls.active = {"docker.service"}
    crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert json.loads(capsys.readouterr().out) == {"state": "created"}
    commands = [argv[0] if argv[0] != "systemctl" else " ".join(argv[:2]) for argv in helper.calls.run]
    assert commands.index("cryptsetup") < commands.index("mkfs.ext4") < commands.index("mount")
    assert ("systemctl", "stop", "docker.service") in helper.calls.run
    assert ("systemctl", "start", "docker.service") in helper.calls.run  # stopped only while its directories moved
    volume = Path(helper.module.VOLUME)
    assert volume.stat().st_size == GIB == helper.allocated[0]  # of the size asked for
    assert oct(volume.stat().st_mode & 0o777) == "0o600"
    assert not Path(helper.module.VOLUME_NEW).exists()
    mount = helper.module.MOUNT
    assert (Path(mount + helper.bound[2]) / ".bashrc").read_text() == "image content"  # the image's content, once
    assert not list(Path(mount + str(helper.root)).glob("*.partial"))
    assert set(helper.bound) <= helper.calls.mounted


def test_an_open_volume_answers_at_once_and_a_restarted_vm_opens_it_again(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = secrets.token_bytes(64)
    crypt(helper, monkeypatch, key)
    capsys.readouterr()
    helper.calls.run.clear()
    crypt(helper, monkeypatch, key)
    assert json.loads(capsys.readouterr().out) == {"state": "open"}
    assert helper.calls.run == []
    helper.calls.restart()
    crypt(helper, monkeypatch, key)
    assert json.loads(capsys.readouterr().out) == {"state": "reopened"}
    assert not any(argv[0] == "mkfs.ext4" for argv in helper.calls.run)  # never formatted again


def test_the_volume_writes_with_direct_io_before_every_mount(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A commit on the volume must not wait for the page cache of the VM's disk: on the first opening, after a restart
    and for a device an interrupted opening left open."""
    key = secrets.token_bytes(64)
    mount = ("mount", helper.module.DEVICE, helper.module.MOUNT)
    crypt(helper, monkeypatch, key)
    assert helper.calls.run.index(DIRECT) < helper.calls.run.index(mount)
    helper.calls.restart()
    helper.calls.run.clear()
    crypt(helper, monkeypatch, key)
    assert helper.calls.run.index(DIRECT) < helper.calls.run.index(mount)
    helper.calls.mounted.clear()  # the device is open, nothing is mounted
    helper.calls.run.clear()
    crypt(helper, monkeypatch, key)
    assert not any(argv[0] == "cryptsetup" for argv in helper.calls.run)
    assert helper.calls.run.index(DIRECT) < helper.calls.run.index(mount)


def test_a_volume_without_its_loop_device_is_refused(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(helper.module, "_loop_of", lambda _path: "")
    with pytest.raises(SystemExit) as refused:
        crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert refused.value.code == helper.module.CRYPT_FAILED
    assert "crypt: direct_io" in capsys.readouterr().err
    assert helper.calls.mounted == set()


@pytest.mark.parametrize(
    ("code", "answer", "name"),
    [(0, "/dev/loop3\n", "/dev/loop3"), (0, "", ""), (0, "/dev/loop3\n/dev/loop4\n", ""), (1, "/dev/loop3\n", "")],
)
def test_the_loop_device_of_a_file_is_the_only_one_losetup_names(
    monkeypatch: pytest.MonkeyPatch, code: int, answer: str, name: str
) -> None:
    module = load_helper()
    asked: list[tuple[str, ...]] = []

    def run(argv: tuple[str, ...], **_options: object) -> subprocess.CompletedProcess[str]:
        asked.append(argv)
        return subprocess.CompletedProcess(argv, code, answer, "")

    monkeypatch.setattr(module, "subprocess", types.SimpleNamespace(run=run))
    assert module._loop_of("/a/volume") == name
    assert asked == [("losetup", "--noheadings", "--output", "NAME", "--associated", "/a/volume")]


def test_a_key_that_does_not_open_the_volume_is_refused_without_formatting(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    crypt(helper, monkeypatch, secrets.token_bytes(64))
    helper.calls.restart()
    helper.calls.fail.add("blkid")  # no file system under another key
    helper.calls.run.clear()
    with pytest.raises(SystemExit) as refused:
        crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert refused.value.code == helper.module.CRYPT_FAILED
    assert ("cryptsetup", "close", helper.module.MAPPER) in helper.calls.run
    assert not any(argv[0] == "mkfs.ext4" for argv in helper.calls.run)
    assert "key_mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("interrupted", ["cryptsetup", "mkfs.ext4"])
def test_an_interrupted_first_opening_is_made_again_from_the_beginning(
    helper: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interrupted: str,
) -> None:
    key = secrets.token_bytes(64)
    helper.calls.fail.add(interrupted)
    with pytest.raises(SystemExit):
        crypt(helper, monkeypatch, key)
    assert not Path(helper.module.VOLUME).exists()  # nothing counts as a volume yet: never `key_mismatch` after it
    helper.calls.fail.clear()
    helper.calls.run.clear()
    capsys.readouterr()
    crypt(helper, monkeypatch, key)
    assert json.loads(capsys.readouterr().out) == {"state": "created"}
    if interrupted == "mkfs.ext4":  # the device the interrupted opening left open is closed first
        assert helper.calls.run[0] == ("cryptsetup", "close", helper.module.MAPPER)
    assert any(argv[0] == "mkfs.ext4" for argv in helper.calls.run)
    assert Path(helper.module.VOLUME).exists()
    assert not Path(helper.module.VOLUME_NEW).exists()


def test_an_interrupted_copy_is_made_again_whole(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = secrets.token_bytes(64)
    inside = Path(helper.module.MOUNT + helper.bound[2])
    real: Callable[..., bool] = helper.calls.quiet

    def cut_off(*argv: str, stdin: bytes | None = None) -> bool:
        if argv[0] == "cp" and argv[2].startswith(helper.bound[2]):  # half a copy, then the end
            (Path(argv[3]) / "half").write_text("x")
            return False
        return real(*argv, stdin=stdin)

    monkeypatch.setattr(helper.module, "_run_quiet", cut_off)
    with pytest.raises(SystemExit):
        crypt(helper, monkeypatch, key)
    assert not inside.exists()  # only the partial copy, never taken as the directory
    monkeypatch.setattr(helper.module, "_run_quiet", real)
    helper.calls.mounted.discard(helper.bound[0])
    helper.calls.mounted.discard(helper.bound[1])
    crypt(helper, monkeypatch, key)
    assert sorted(path.name for path in inside.iterdir()) == [".bashrc"]  # whole, without the leftover
    assert not Path(str(inside) + ".partial").exists()


def test_the_whole_opening_holds_the_volume_s_lock(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[bool] = []
    real: Callable[..., bool] = helper.calls.quiet

    def probe(*argv: str, stdin: bytes | None = None) -> bool:
        with open(helper.module.LOCK, "a") as other:  # another `crypt` of the same VM
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(True)
            else:
                held.append(False)
        return real(*argv, stdin=stdin)

    monkeypatch.setattr(helper.module, "_run_quiet", probe)
    crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert held
    assert all(held)


def test_a_volume_leaves_room_beside_it_and_a_disk_without_room_is_refused(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    helper.free.bytes = 30 * GIB
    crypt(helper, monkeypatch, secrets.token_bytes(64), "50")
    assert helper.allocated == [30 * GIB - 1536 * 1024**2]  # the free space less the 1.5 GiB reserve, no share
    helper.free.bytes = 2560 * 1024**2 + 1024**2 + 1
    assert helper.module.volume_bytes(50) == GIB + 1024**2  # less the reserve, in whole MiB
    helper.free.bytes = 2560 * 1024**2 - 1
    with pytest.raises(SystemExit) as refused:
        helper.module.volume_bytes(50)
    assert refused.value.code == helper.module.CRYPT_FAILED
    assert "crypt: space" in capsys.readouterr().err


@pytest.mark.parametrize(
    "case",
    [
        ("0", 64, None, "size"),
        ("x", 64, None, "size"),
        ("1", 63, None, "key"),
        ("1", 65, None, "key"),
        ("1", 64, "cryptsetup", "open"),
        ("1", 64, "mkfs.ext4", "mkfs"),
        ("1", 64, "losetup", "direct_io"),
        ("1", 64, "mount", "mount"),
        ("1", 64, "cp", "copy"),
    ],
)
def test_refusals_exit_with_their_code(
    helper: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, int, str | None, str],
) -> None:
    size, key, failing, reason = case
    if failing is not None:
        helper.calls.fail.add(failing)
    with pytest.raises(SystemExit) as refused:
        crypt(helper, monkeypatch, secrets.token_bytes(key), size)
    assert refused.value.code == helper.module.CRYPT_FAILED
    assert f"crypt: {reason}" in capsys.readouterr().err


def test_a_device_an_interrupted_opening_left_that_does_not_close_is_refused(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Path(helper.calls.device).touch()
    helper.calls.fail.add("cryptsetup close")
    with pytest.raises(SystemExit):
        crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert "crypt: open" in capsys.readouterr().err
    assert not any(argv[0] == "mkfs.ext4" for argv in helper.calls.run)


def test_a_bind_that_fails_refuses_and_starts_the_stopped_services_again(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper.calls.active = {"containerd.service"}
    real: Callable[..., bool] = helper.calls.quiet

    def quiet(*argv: str, stdin: bytes | None = None) -> bool:
        if argv[:2] == ("mount", "--bind"):
            return False
        return real(*argv, stdin=stdin)

    monkeypatch.setattr(helper.module, "_run_quiet", quiet)
    with pytest.raises(SystemExit):
        crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert ("systemctl", "start", "containerd.service") in helper.calls.run


def test_what_the_task_installs_is_overlaid_on_the_volume_also_after_a_restart(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """15 GiB per vCPU (2026-12-19): the trees the task installs into lie on the volume as overlays - the image's tree
    below, the upper layer on the volume -, mounted at the first opening and again after a restart; a tree the image
    does not have is left alone, and an open volume with its overlays answers `open` at once."""
    key = secrets.token_bytes(64)
    crypt(helper, monkeypatch, key)
    usr = str(helper.root / "usr")
    layers = f"{helper.module.MOUNT}/system/{usr.strip('/').replace('/', '_')}"
    options = f"lowerdir={usr},upperdir={layers}/upper,workdir={layers}/work"
    overlay = ("mount", "-t", "overlay", "overlay", "-o", options, usr)
    assert helper.calls.run.count(overlay) == 1
    assert Path(layers, "upper").is_dir()
    assert Path(layers, "work").is_dir()
    assert not any(str(helper.root / "opt") in argv for argv in helper.calls.run)
    before = len(helper.calls.run)
    crypt(helper, monkeypatch, key)
    assert not any(argv[:3] == ("mount", "-t", "overlay") for argv in helper.calls.run[before:])  # `open`
    helper.calls.restart()
    crypt(helper, monkeypatch, key)
    assert helper.calls.run.count(overlay) == 2


def test_an_overlay_that_fails_refuses_the_opening(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    helper.calls.fail.add("mount -t")
    with pytest.raises(SystemExit) as refused:
        crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert refused.value.code == helper.module.CRYPT_FAILED
    assert "crypt: overlay" in capsys.readouterr().err


def test_the_runner_and_the_helper_agree() -> None:
    from agent_runner.workvm import jobs  # noqa: PLC0415

    module = load_helper()
    assert (module.HELPER_VERSION, module.CRYPT_FAILED) == (jobs.HELPER_VERSION, jobs.CRYPT_FAILED)
    assert jobs.crypt_argv(50) == ["sudo", "-n", jobs.HELPER, "crypt", "50"]


def test_every_state_directory_of_the_platform_s_helpers_lies_on_the_volume() -> None:
    from agent_runner.workvm import browser_helper  # noqa: PLC0415

    module = load_helper()
    files = HELPER.parents[2]  # images/workvm/files/usr
    browse = (files / "local" / "bin" / "workvm-browse").read_text()
    browser = (files / "local" / "bin" / "workvm-browser").read_text()
    found = {
        module.ROOT,  # the jobs and their output
        browser_helper.STATE_DIR.rstrip("/"),  # the platform browser's profile, uploads, downloads, screenshots
        *re.findall(r"'(/var/lib/[^']+)'", browse),  # `workvm-browse` screenshots
        *re.findall(r"'(/var/lib/[^']+)'", browser),
    }
    assert len(found) >= 3
    for path in found:
        assert any(path == bound or path.startswith(bound + "/") for bound in module.BOUND), path
    assert "workvm-browser.service" in module.SERVICES  # stopped while its directory moves


def test_the_system_calls_of_the_helper(tmp_path: Path) -> None:
    module = load_helper()
    assert module._run_quiet("true") is True
    assert module._run_quiet("false") is False
    assert module._run_quiet("cat", stdin=b"key") is True
    if shutil.which("mountpoint") is not None:
        assert module._mounted("/") is True
    assert module._mounted(str(tmp_path)) is False


def test_the_allocation_reserves_the_blocks(tmp_path: Path) -> None:
    module = load_helper()
    path = tmp_path / "volume"
    module._allocate(str(path), 4 * 1024**2)
    assert path.stat().st_size == 4 * 1024**2
    assert path.stat().st_blocks * 512 >= 4 * 1024**2  # reserved, not sparse
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert module._free_bytes(str(tmp_path)) > 0


@pytest.mark.skipif(
    os.environ.get("AGENT_CRYPT_REAL") != "1" or os.geteuid() != 0 or shutil.which("cryptsetup") is None,
    reason="a real dm-crypt volume needs root and cryptsetup (AGENT_CRYPT_REAL=1)",
)
def test_on_a_real_device_nothing_the_task_wrote_is_on_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load_helper()
    root = tmp_path / "vm"
    bound = (str(root / "workspace"),)
    monkeypatch.setattr(module, "VOLUME_DIR", str(root / "task"))
    monkeypatch.setattr(module, "VOLUME", str(root / "task" / "volume"))
    monkeypatch.setattr(module, "VOLUME_NEW", str(root / "task" / "volume.new"))
    monkeypatch.setattr(module, "LOCK", str(root / "task" / "lock"))
    monkeypatch.setattr(module, "MAPPER", "workvm-task-test")
    monkeypatch.setattr(module, "DEVICE", "/dev/mapper/workvm-task-test")
    monkeypatch.setattr(module, "MOUNT", str(root / "task" / "mnt"))
    monkeypatch.setattr(module, "BOUND", bound)
    installed = root / "usr"  # never the VM's own trees: an overlay over the running system's /usr stays mounted
    installed.mkdir(parents=True)
    monkeypatch.setattr(module, "SYSTEM", (str(installed),))
    monkeypatch.setattr(module, "SERVICES", ())
    key = secrets.token_bytes(64)
    reader = types.SimpleNamespace(buffer=types.SimpleNamespace(read=lambda _n: key))
    monkeypatch.setattr(module.sys, "stdin", reader)
    try:
        for opening in ("created", "reopened"):
            module.cmd_crypt("1")
            loop = module._loop_of(module.VOLUME)
            assert (Path("/sys/block") / Path(loop).name / "loop" / "dio").read_text().strip() == "1"
            if opening == "created":  # a restart: everything unmounted, the device and its loop device gone
                for path in (str(installed), *bound, module.MOUNT):
                    subprocess.run(["umount", path], check=True)
                subprocess.run(["cryptsetup", "close", module.MAPPER], check=True)
        table = subprocess.run(
            ["dmsetup", "table", "--showkeys", module.MAPPER], capture_output=True, text=True, check=True
        ).stdout
        assert key.hex() in table  # the device key is the derived key itself, never a hash of it
        (Path(bound[0]) / "notes.txt").write_text("SECRET OF THE TASK\n" * 5000)
        (installed / "tool").write_text("INSTALLED BY THE TASK\n" * 5000)  # through the overlay, onto the volume
        assert (
            "INSTALLED BY THE TASK"
            in (
                Path(module.MOUNT)
                / "system"
                / installed.relative_to("/").as_posix().replace("/", "_")
                / "upper"
                / "tool"
            ).read_text()
        )
    finally:
        for path in (str(installed), *bound, module.MOUNT):
            subprocess.run(["umount", path], check=False)
        subprocess.run(["cryptsetup", "close", module.MAPPER], check=False)
    disk = Path(module.VOLUME).read_bytes()
    assert b"SECRET OF THE TASK" not in disk
    assert b"INSTALLED BY THE TASK" not in disk
    assert not (installed / "tool").exists()  # the image's tree itself never got it


IMAGES = HELPER.parents[5]


def test_the_journal_beside_the_volume_is_capped_by_the_image() -> None:
    """Review 1 of #1858: the reserve of 1.5 GiB beside the task volume holds what grows outside it - the journal
    first -, so the image caps the journal (`SystemMaxUse=256M`) and `provision.sh` installs that drop-in."""
    conf = (IMAGES / "workvm" / "files" / "etc" / "systemd" / "journald.conf.d" / "workvm.conf").read_text()
    lines = [line.strip() for line in conf.splitlines() if line.strip() and not line.startswith("#")]
    assert lines[0] == "[Journal]"
    assert "SystemMaxUse=256M" in lines
    provision = (IMAGES / "workvm" / "provision.sh").read_text()
    assert '"$FILES/etc/systemd/journald.conf.d/workvm.conf" /etc/systemd/journald.conf.d/workvm.conf' in provision
    assert load_helper().RESERVE_BYTES > 256 * 1024**2  # the capped journal fits the reserve with room to spare


def test_the_work_image_is_built_at_15_gib_the_smallest_disk_of_every_class() -> None:
    """Review 1 of #1858: a work VM of 1 vCPU gets exactly 15 GiB only while the work image is built at 15 GiB (Lima
    never shrinks a clone); the golden has the same pin (`test_golden_template.py`)."""
    import yaml  # noqa: PLC0415 - only this test reads a template

    template = yaml.safe_load((IMAGES / "workvm.yaml").read_text())
    assert template["disk"] == "15GiB"
