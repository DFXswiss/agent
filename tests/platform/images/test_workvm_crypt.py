"""U-IMG-crypt (ADR-776 section 4): `workvm-job crypt` opens the task volume of a work VM - a plain dm-crypt device
under the key on stdin, ext4 made once, the task's directories bind-mounted onto it - idempotently, and never formats
over a volume another key does not open.

The system calls are recorded (`Calls`), so every path runs as a normal user; with root, `cryptsetup` and
`AGENT_CRYPT_REAL=1` (the work VM of this change, never GitHub's runners) the volume is made for real below a temporary
directory and checked to hold no plaintext."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

HELPER = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files" / "usr" / "local" / "sbin" / "workvm-job"


def load_helper() -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_job_crypt", str(HELPER))
    spec = importlib.util.spec_from_loader("workvm_job_crypt", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Calls:
    """`_run_quiet` and `_mounted` of the helper: the commands run, their answers and what is mounted."""

    def __init__(self) -> None:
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
        if argv[0] == "cp":  # `cp -a SOURCE/. TARGET/`
            shutil.copytree(argv[2].removesuffix("/."), argv[3], dirs_exist_ok=True)
        return True

    def is_mounted(self, path: str) -> bool:
        return path in self.mounted


@pytest.fixture
def helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    module = load_helper()
    root = tmp_path / "vm"
    bound = tuple(str(root / name) for name in ("workspace", "tmp", "root"))
    (root / "root").mkdir(parents=True)
    (root / "root" / ".bashrc").write_text("image content")
    calls = Calls()
    monkeypatch.setattr(module, "VOLUME_DIR", str(root / "task"))
    monkeypatch.setattr(module, "VOLUME", str(root / "task" / "volume"))
    monkeypatch.setattr(module, "DEVICE", str(root / "task" / "device"))
    monkeypatch.setattr(module, "MOUNT", str(root / "task" / "mnt"))
    monkeypatch.setattr(module, "BOUND", bound)
    monkeypatch.setattr(module, "_run_quiet", calls.quiet)
    monkeypatch.setattr(module, "_mounted", calls.is_mounted)
    return types.SimpleNamespace(module=module, calls=calls, root=root, bound=bound)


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
    assert volume.stat().st_size == 1024**3  # sparse, of the size asked for
    assert oct(volume.stat().st_mode & 0o777) == "0o600"
    mount = helper.module.MOUNT
    assert (Path(mount + helper.bound[2]) / ".bashrc").read_text() == "image content"  # the image's content, once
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
    helper.calls.mounted.clear()  # a restart: nothing is mounted, the device is gone
    crypt(helper, monkeypatch, key)
    assert json.loads(capsys.readouterr().out) == {"state": "reopened"}
    assert not any(argv[0] == "mkfs.ext4" for argv in helper.calls.run)  # never formatted again


def test_a_key_that_does_not_open_the_volume_is_refused_without_formatting(
    helper: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    crypt(helper, monkeypatch, secrets.token_bytes(64))
    helper.calls.mounted.clear()
    helper.calls.fail.add("blkid")  # no file system under another key
    helper.calls.run.clear()
    with pytest.raises(SystemExit) as refused:
        crypt(helper, monkeypatch, secrets.token_bytes(64))
    assert refused.value.code == helper.module.CRYPT_FAILED
    assert ("cryptsetup", "close", helper.module.MAPPER) in helper.calls.run
    assert not any(argv[0] == "mkfs.ext4" for argv in helper.calls.run)
    assert "key_mismatch" in capsys.readouterr().err


@pytest.mark.parametrize(
    "case",
    [
        ("0", 64, None, "size"),
        ("x", 64, None, "size"),
        ("1", 63, None, "key"),
        ("1", 65, None, "key"),
        ("1", 64, "cryptsetup", "open"),
        ("1", 64, "mkfs.ext4", "mkfs"),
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


def test_the_runner_and_the_helper_agree() -> None:
    from agent_runner.workvm import jobs  # noqa: PLC0415

    module = load_helper()
    assert (module.HELPER_VERSION, module.CRYPT_FAILED) == (jobs.HELPER_VERSION, jobs.CRYPT_FAILED)
    assert jobs.crypt_argv(50) == ["sudo", "-n", jobs.HELPER, "crypt", "50"]
    assert module.ROOT in module.BOUND  # the jobs and their output lie on the volume too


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
    monkeypatch.setattr(module, "MAPPER", "workvm-task-test")
    monkeypatch.setattr(module, "DEVICE", "/dev/mapper/workvm-task-test")
    monkeypatch.setattr(module, "MOUNT", str(root / "task" / "mnt"))
    monkeypatch.setattr(module, "BOUND", bound)
    monkeypatch.setattr(module, "SERVICES", ())
    key = secrets.token_bytes(64)
    reader = types.SimpleNamespace(buffer=types.SimpleNamespace(read=lambda _n: key))
    monkeypatch.setattr(module.sys, "stdin", reader)
    try:
        module.cmd_crypt("1")
        (Path(bound[0]) / "notes.txt").write_text("SECRET OF THE TASK\n" * 5000)
    finally:
        for path in (*bound, module.MOUNT):
            subprocess.run(["umount", path], check=False)
        subprocess.run(["cryptsetup", "close", module.MAPPER], check=False)
    assert b"SECRET OF THE TASK" not in Path(module.VOLUME).read_bytes()
