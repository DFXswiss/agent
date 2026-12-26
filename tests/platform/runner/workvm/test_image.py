"""Work image build (docs/platform/spec/13-work-vm.md section 4): `image.Builder` against a stateful `limactl`
stand-in (`FakeLimactl.run`, the `LimactlRun` of a real `Lima`), a temporary `images/` tree and, for the registry, a
real PostgreSQL database. Nothing needs Lima or root."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tarfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.errors import RunnerError
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.vm.lima import Lima, LimaError
from agent_runner.workvm import image, jobs, records

PREFIX = "wp-t-"
DISK = b"head" + bytes(3 * image.CHUNK) + b"tail" + bytes(image.CHUNK)
AT = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)


@dataclass
class FakeLimactl:
    """Instances in a dict and directories below `home`; `fail[key]` answers one operation or guest step."""

    home: Path
    instances: dict[str, str] = field(default_factory=dict)
    fail: dict[str, tuple[int, str]] = field(default_factory=dict)
    vanish_on: str | None = None
    vanish_skip: int = 0
    """Calls of `vanish_on` that pass before the instance vanishes (the build stops its VM twice: reboot, stop)."""
    sock: str = "dir"
    disk: str | None = "disk"
    """The disk file a new instance gets: `disk` (Lima 2.x), `diffdisk` (older Lima) or none."""
    calls: list[list[str]] = field(default_factory=list)
    bundle: list[str] = field(default_factory=list)
    modes: dict[str, int] = field(default_factory=dict)

    def _list(self, names: Sequence[str]) -> tuple[int, str, str]:
        if names and names[0] not in self.instances:
            return 1, "", f"No instance matching {names[0]} found\n"
        shown = names or sorted(self.instances)
        lines = [
            json.dumps(
                {"name": n, "status": self.instances[n], "dir": str(self.home / n), "cpus": 4, "memory": 0, "disk": 0}
            )
            for n in shown
        ]
        return 0, "".join(line + "\n" for line in lines), ""

    @staticmethod
    def _shell_key(argv: Sequence[str]) -> str:
        text = " ".join(argv)
        for key, marker in (("provision", "provision.sh"), ("smoke", "selftest"), ("extract", "tar -xf")):
            if marker in text:
                return key
        return "seal"

    def _act(self, op: str, argv: list[str]) -> tuple[int, str, str]:
        if op == "--version":
            return 0, "limactl version 2.3.0\n", ""
        if op == "list":
            return self._list(argv[2:])
        if op == "create":
            name = argv[2].removeprefix("--name=")
            directory = self.home / name
            directory.mkdir(parents=True)
            if self.sock == "dir":
                (directory / "sock").mkdir()
                (directory / "sock").chmod(0o000)
            elif self.sock == "link":
                (directory / "sock").symlink_to(self.home)
            if self.disk is not None:
                (directory / self.disk).write_bytes(DISK)
            self.instances[name] = "Stopped"
        elif op == "start":
            self.instances[argv[-1]] = "Running"
        elif op == "copy":
            with tarfile.open(argv[1]) as archive:
                self.bundle = archive.getnames()
                self.modes = {member.name: member.mode for member in archive.getmembers()}
        elif op == "stop":
            self.instances[argv[1]] = "Stopped"
        elif op == "rename":
            (self.home / argv[1]).rename(self.home / argv[2])
            self.instances[argv[2]] = self.instances.pop(argv[1])
        elif op == "delete":
            if argv[2] not in self.instances:
                return 0, "", f"Ignoring non-existent instance {argv[2]}\n"
            del self.instances[argv[2]]
            shutil.rmtree(self.home / argv[2], ignore_errors=True)
        return 0, "", ""

    def run(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        args = list(argv)
        self.calls.append(args)
        op = args[0]
        key = self._shell_key(args[3:]) if op == "shell" else op
        if key in self.fail:
            code, stderr = self.fail[key]
            return subprocess.CompletedProcess(args, code, "", stderr)
        code, out, err = self._act(op, args)
        if op == self.vanish_on:
            if self.vanish_skip:
                self.vanish_skip -= 1
            else:
                self.instances.clear()
        return subprocess.CompletedProcess(args, code, out, err)

    def lima(self) -> Lima:
        return Lima(self.run, prefix=PREFIX)


def make_images(root: Path) -> Path:
    """An `images/` tree with the files a bundle keeps and the ones it leaves out; returns the template."""
    images = root / "images"
    (images / "workvm" / "files").mkdir(parents=True)
    (images / "workvm" / "provision.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (images / "workvm" / "provision.sh").chmod(0o755)
    (images / "workvm" / "files" / "job").write_text("job\n", encoding="utf-8")
    (images / "versions.json").write_text("{}\n", encoding="utf-8")
    (images / "workvm.yaml").write_text("vmType: vz\n", encoding="utf-8")
    (images / ".DS_Store").write_text("x", encoding="utf-8")
    (images / "workvm" / "x.pyc").write_bytes(b"x")
    (images / "__pycache__").mkdir()
    (images / "__pycache__" / "y.txt").write_text("y", encoding="utf-8")
    (images / ".hidden").mkdir()
    (images / ".hidden" / "z.txt").write_text("z", encoding="utf-8")
    (images / "link").symlink_to(images / "versions.json")
    return images / "workvm.yaml"


@dataclass
class Rig:
    fake: FakeLimactl
    template: Path
    scratch: Path
    exports: Path
    facts: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    registered: list[tuple[str, datetime]] = field(default_factory=list)

    def builder(self, *, export: bool = False, **overrides: Any) -> image.Builder:
        fields: dict[str, Any] = {
            "lima": self.fake.lima(),
            "template": self.template,
            "scratch": self.scratch,
            "register": lambda name, at: self.registered.append((name, at)),
            "export_dir": self.exports if export else None,
            "announce": lambda name, values: self.facts.append((name, values)),
            "log": self.logs.append,
            "now": lambda: AT,
            "token_hex": lambda n: "ab" * n,
        }
        fields.update(overrides)
        return image.Builder(**fields)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    for name in ("lima", "scratch", "exports"):
        (tmp_path / name).mkdir()
    return Rig(
        FakeLimactl(tmp_path / "lima"), make_images(tmp_path / "tree"), tmp_path / "scratch", tmp_path / "exports"
    )


STEPS = ["create", "start", "bundle", "provision", "reboot", "smoke", "seal", "stop", "rename"]
BUILD = f"{PREFIX}wimg-build-abababab"


def test_build_in_self_mode(rig: Rig) -> None:
    final = f"{PREFIX}wimg-20261123-{image.source_tag(rig.template.parent)}"  # HOT-60: the source tag, not random
    built = rig.builder().build()
    assert (built.name, built.export) == (final, None)
    assert built.seconds >= 0
    names = [(name, values["step"], values["name"]) for name, values in rig.facts]
    expected = [("workvm.image", step, BUILD) for step in STEPS] + [("workvm.image", "register", final)]
    assert names == expected
    assert rig.registered == [(final, AT)]
    assert rig.fake.instances == {final: "Stopped"}
    assert not (rig.fake.home / final / "sock").exists()
    assert rig.fake.bundle == [
        "images/versions.json",
        "images/workvm.yaml",
        "images/workvm/files/job",
        "images/workvm/provision.sh",
    ]
    assert rig.fake.modes["images/workvm/provision.sh"] == 0o755
    assert rig.fake.modes["images/workvm.yaml"] == 0o644
    provision = [call for call in rig.fake.calls if call[0] == "shell" and "bash" in call]
    assert provision == [
        ["shell", "--workdir", "/", BUILD, "sudo", "bash", "/tmp/agent-workvm/images/workvm/provision.sh"]
    ]
    assert ["create", "-y", f"--name={BUILD}", str(rig.template)] in rig.fake.calls
    assert list(rig.scratch.iterdir()) == []
    assert list(rig.exports.iterdir()) == []


@pytest.mark.parametrize("disk", ["disk", "diffdisk"])
def test_build_with_slot_accounts_exports_the_disk(rig: Rig, disk: str) -> None:
    rig.fake.disk = disk
    built = rig.builder(export=True).build("v1")
    assert built.name == f"{PREFIX}wimg-v1"
    assert built.export == rig.exports / f"{PREFIX}wimg-v1.img"
    assert built.export.read_bytes() == DISK
    assert built.export.stat().st_mode & 0o777 == 0o644
    assert sorted(path.name for path in rig.exports.iterdir()) == [f"{PREFIX}wimg-v1.img"]
    assert [values["step"] for _, values in rig.facts][-2:] == ["export", "register"]
    assert rig.fake.instances == {}  # the device holds the image once: the slots clone from the exported disk


def test_a_build_instance_that_cannot_be_deleted_goes_with_the_next_build(runner_dsn: str, rig: Rig) -> None:
    """The image is ready all the same; an instance beside an exported disk, also one of an earlier version of the
    runner, is deleted after the next build. Without the exported disk it stays: it is the only copy then."""
    assert migrate(runner_dsn).status == "applied"
    name, alone = f"{PREFIX}wimg-v1", f"{PREFIX}wimg-alone"
    rig.fake.fail["delete"] = (1, "busy\n")
    assert rig.builder(export=True).build("v1").name == name
    assert rig.facts[-1] == ("workvm.image.instance_kept", {"name": name})
    assert rig.registered == [(name, AT)]
    assert rig.fake.instances == {name: "Stopped"}
    del rig.fake.fail["delete"]
    image.register_ready(runner_dsn, name, AT)
    image.register_ready(runner_dsn, alone, AT.replace(hour=11))
    _instance(rig, alone)
    assert image.retire_superseded(runner_dsn, rig.fake.lima(), rig.exports) == [name]
    assert rig.fake.instances == {alone: "Stopped"}
    assert list(rig.exports.iterdir()) == []


def test_the_kept_image_loses_an_instance_beside_its_exported_disk(runner_dsn: str, rig: Rig) -> None:
    """An earlier version of the runner kept the build instance beside the exported disk."""
    assert migrate(runner_dsn).status == "applied"
    name = f"{PREFIX}wimg-v1"
    image.register_ready(runner_dsn, name, AT)
    _instance(rig, name)
    (rig.exports / f"{name}.img").write_bytes(DISK)
    assert image.retire_superseded(runner_dsn, rig.fake.lima(), rig.exports) == []
    assert rig.fake.instances == {}
    assert (rig.exports / f"{name}.img").read_bytes() == DISK


@pytest.mark.parametrize(
    ("suffix", "setup", "error"),
    [
        ("Bad Name", None, ("usage", "name")),
        (None, "no_source", ("workvm_image_source_missing", None)),
        (None, "no_exports", ("workvm_not_installed", "images")),
        ("v1", "exists", ("workvm_image_exists", None)),
        ("v1", "exported", ("workvm_image_exists", None)),
    ],
)
def test_build_refusals(rig: Rig, suffix: str | None, setup: str | None, error: tuple[str, str | None]) -> None:
    if setup == "no_source":
        (rig.template.parent / "workvm" / "provision.sh").unlink()
    if setup == "no_exports":
        rig.exports.rmdir()
    if setup == "exists":
        rig.fake.instances[f"{PREFIX}wimg-v1"] = "Stopped"
    if setup == "exported":
        (rig.exports / f"{PREFIX}wimg-v1.img").write_bytes(DISK)
    with pytest.raises(RunnerError) as caught:
        rig.builder(export=True).build(suffix)
    assert (caught.value.code, caught.value.name) == error
    assert not any(call[0] == "create" for call in rig.fake.calls)


@pytest.mark.parametrize("key", ["create", "start", "copy", "extract", "provision", "smoke", "seal", "stop", "rename"])
def test_failed_step_deletes_the_instance(rig: Rig, key: str) -> None:
    rig.fake.fail[key] = (1, f"boom {key}\n")
    with pytest.raises(LimaError):
        rig.builder(export=True).build()
    assert rig.fake.instances == {}
    assert rig.facts[-1][0] == "workvm.image.failed"
    assert rig.logs
    assert f"boom {key}" in rig.logs[-1]
    assert rig.registered == []
    assert list(rig.exports.iterdir()) == []
    assert list(rig.scratch.iterdir()) == []


def test_failure_without_lima_detail_is_not_logged(rig: Rig) -> None:
    def refuse(name: str, at: datetime) -> None:
        raise RunnerError("store_unavailable")

    with pytest.raises(RunnerError, match="store_unavailable"):
        rig.builder(export=True, register=refuse).build("v1")
    assert rig.facts[-1] == ("workvm.image.failed", {"step": "register", "name": f"{PREFIX}wimg-v1"})
    assert rig.logs == []
    assert rig.fake.instances == {}
    assert list(rig.exports.iterdir()) == []


def test_lima_error_without_detail_is_not_logged(rig: Rig) -> None:
    rig.fake.fail["stop"] = (1, "")
    with pytest.raises(LimaError):
        rig.builder().build()
    assert rig.logs == []


@pytest.mark.parametrize(("vanish_on", "skip", "step"), [("stop", 1, "stop"), ("rename", 0, "export")])
def test_instance_gone(rig: Rig, vanish_on: str, skip: int, step: str) -> None:
    rig.fake.vanish_on = vanish_on
    rig.fake.vanish_skip = skip  # the stop of the reboot before the smoke test passes
    with pytest.raises(RunnerError) as caught:
        rig.builder(export=True).build()
    assert (caught.value.code, caught.value.name) == ("workvm_image_failed", step)


def test_failed_export_removes_the_partial_copy(rig: Rig) -> None:
    def broken(source: Path, target: Path) -> None:
        target.write_bytes(b"partial")
        raise OSError("disk full")

    with pytest.raises(RunnerError) as caught:
        rig.builder(export=True, copy_disk=broken).build("v1")
    assert (caught.value.code, caught.value.name) == ("workvm_image_failed", "export")
    assert str(caught.value.__cause__) == "disk full"
    assert rig.facts[-1] == ("workvm.image.failed", {"step": "export", "name": f"{PREFIX}wimg-v1"})
    assert list(rig.exports.iterdir()) == []
    assert rig.fake.instances == {}


def test_missing_disk_fails_the_export_with_its_path(rig: Rig) -> None:
    rig.fake.disk = None
    with pytest.raises(RunnerError) as caught:
        rig.builder(export=True).build("v1")
    assert (caught.value.code, caught.value.name) == ("workvm_image_failed", "export")
    path = str(rig.fake.home / f"{PREFIX}wimg-v1" / "disk")
    assert rig.facts[-1] == ("workvm.image.failed", {"step": "export", "name": f"{PREFIX}wimg-v1", "path": path})
    assert list(rig.exports.iterdir()) == []
    assert rig.fake.instances == {}


def test_cleanup_tolerates_a_failing_delete(rig: Rig) -> None:
    rig.fake.fail["provision"] = (1, "")
    rig.fake.fail["delete"] = (1, "busy\n")
    with pytest.raises(LimaError) as caught:
        rig.builder().build()
    assert caught.value.operation == "shell"
    assert rig.fake.instances == {BUILD: "Running"}


def test_copy_sparse(tmp_path: Path) -> None:
    source = tmp_path / "disk"
    source.write_bytes(DISK)
    target = tmp_path / "copy"
    image.copy_sparse(source, target)
    assert target.read_bytes() == DISK
    assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        image.copy_sparse(source, target)
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    image.copy_sparse(empty, tmp_path / "empty-copy")
    assert (tmp_path / "empty-copy").read_bytes() == b""


def test_registry(runner_dsn: str) -> None:
    assert migrate(runner_dsn).status == "applied"
    assert image.list_images(runner_dsn) == []
    image.register_ready(runner_dsn, f"{PREFIX}wimg-b", AT.replace(hour=11))
    image.register_ready(runner_dsn, f"{PREFIX}wimg-a", AT)
    assert image.list_images(runner_dsn) == [
        image.Image(f"{PREFIX}wimg-a", "ready", AT),
        image.Image(f"{PREFIX}wimg-b", "ready", AT.replace(hour=11)),
    ]

    async def ready() -> str | None:
        db = await open_pool(runner_dsn, min_size=1, max_size=1)
        try:
            return await records.ready_image(db)
        finally:
            await db.close()

    assert asyncio.run(ready()) == f"{PREFIX}wimg-b"


def _states(dsn: str) -> dict[str, str]:
    return {row.name: row.state for row in image.list_images(dsn)}


def _instance(rig: Rig, name: str) -> None:
    (rig.fake.home / name).mkdir()
    rig.fake.instances[name] = "Stopped"


def test_superseded_images_are_retired_and_only_the_newest_stays(runner_dsn: str, rig: Rig) -> None:
    """HOT-60 review, KONZEPT E-96: after a build a device keeps one work image, however many were built; the older ones
    lose instance, disk and clone template and are `retired` (oldest first). An image already retired and a
    name outside the runner's prefix are handled too."""
    assert migrate(runner_dsn).status == "applied"
    names = [f"{PREFIX}wimg-{letter}" for letter in "abcde"]
    foreign = "other-wimg-x"
    image.register_ready(runner_dsn, foreign, AT.replace(hour=0))
    for hour, name in enumerate(names, start=1):
        image.register_ready(runner_dsn, name, AT.replace(hour=hour))
    gone = f"{PREFIX}wimg-gone"
    image.register_ready(runner_dsn, gone, AT.replace(hour=0, minute=30))
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute("UPDATE runner.workvm_image SET state = 'retired' WHERE name = %s", (gone,))
    for name in names[:3]:
        _instance(rig, name)
    for name in names:
        for suffix in (".img", ".yaml"):
            (rig.exports / f"{name}{suffix}").write_bytes(b"x")
    facts: list[tuple[str, dict[str, Any]]] = []

    retired = image.retire_superseded(runner_dsn, rig.fake.lima(), rig.exports, lambda n, f: facts.append((n, f)))

    assert retired == [foreign, *names[:4]]
    assert facts == [("workvm.image.retired", {"name": name}) for name in retired]
    assert sorted(rig.fake.instances) == []
    assert sorted(path.name for path in rig.exports.iterdir()) == sorted(
        f"{names[4]}{suffix}" for suffix in (".img", ".yaml")
    )
    assert _states(runner_dsn) == {
        foreign: "retired",
        gone: "retired",
        **dict.fromkeys(names[:4], "retired"),
        names[4]: "ready",
    }
    assert ["delete", "-f", foreign] not in rig.fake.calls
    assert image.retire_superseded(runner_dsn, rig.fake.lima(), rig.exports) == []


def test_sources_built_again_on_one_day_are_the_newest_image(runner_dsn: str, rig: Rig) -> None:
    """An image's name holds its day and its sources, so a way back on the same day builds a retired name again: the
    device keeps that image and retires the one between."""
    assert migrate(runner_dsn).status == "applied"
    first, second = f"{PREFIX}wimg-a", f"{PREFIX}wimg-b"
    for hour, (name, retired) in enumerate(((first, []), (second, [first]), (first, [second])), start=8):
        built = rig.builder(
            export=True,
            now=lambda hour=hour: AT.replace(hour=hour),
            register=lambda name, at: image.register_ready(runner_dsn, name, at),
        ).build(name.removeprefix(f"{PREFIX}wimg-"))
        assert built.name == name
        assert image.retire_superseded(runner_dsn, rig.fake.lima(), rig.exports) == retired
        assert [path.name for path in rig.exports.iterdir()] == [f"{name}.img"]
    assert _states(runner_dsn) == {first: "ready", second: "retired"}


def test_an_image_that_cannot_be_removed_stays_ready(runner_dsn: str, rig: Rig) -> None:
    """A failed delete of the instance or of the exported disk keeps the image `ready` (tried after the next build);
    in self mode (no export directory) only the instance goes."""
    assert migrate(runner_dsn).status == "applied"
    # `blocked` and `old` are outside the runner's prefix: Lima is not asked, so only the disk can fail
    stuck, kept = f"{PREFIX}wimg-stuck", f"{PREFIX}wimg-kept"
    blocked, old = "other-wimg-blocked", "other-wimg-old"
    for hour, name in enumerate((stuck, blocked, old, kept), start=1):
        image.register_ready(runner_dsn, name, AT.replace(hour=hour))
    _instance(rig, stuck)
    (rig.exports / f"{blocked}.img").mkdir()  # a directory in the way: unlink fails
    rig.fake.fail["delete"] = (1, "boom")
    facts: list[tuple[str, dict[str, Any]]] = []
    announce = lambda n, f: facts.append((n, f))  # noqa: E731

    assert image.retire_superseded(runner_dsn, rig.fake.lima(), rig.exports, announce) == [old]
    assert facts == [
        ("workvm.image.retire_failed", {"name": stuck}),
        ("workvm.image.retire_failed", {"name": blocked}),
        ("workvm.image.retired", {"name": old}),
    ]
    assert _states(runner_dsn)[stuck] == _states(runner_dsn)[blocked] == "ready"

    del rig.fake.fail["delete"]
    assert image.retire_superseded(runner_dsn, rig.fake.lima(), None) == [stuck, blocked]
    assert stuck not in rig.fake.instances
    assert (rig.exports / f"{blocked}.img").is_dir()  # self mode exports nothing and removes nothing there
    assert _states(runner_dsn)[kept] == "ready"


def test_bundle_members_skip_links_hidden_and_caches(tmp_path: Path) -> None:
    template = make_images(tmp_path)
    names = [name for name, _ in image.bundle_members(template.parent)]
    assert names == [
        "images/versions.json",
        "images/workvm.yaml",
        "images/workvm/files/job",
        "images/workvm/provision.sh",
    ]
    assert os.path.islink(template.parent / "link")


@pytest.mark.parametrize("sock", ["link", "none"])
def test_socket_dir_only_removed_when_a_real_directory(rig: Rig, sock: str) -> None:
    rig.fake.sock = sock
    built = rig.builder().build("v1")
    assert (rig.fake.home / built.name / "sock").is_symlink() == (sock == "link")


def test_the_smoke_test_checks_the_write_through_disks_after_a_reboot(rig: Rig) -> None:
    """HOT-61: the build VM is stopped and started before the smoke test, which checks the mode the boot left (no
    trigger of its own) and fails without a virtio disk or with one still in `write back`."""
    steps = image.SMOKE_SCRIPT.split(" && ")
    check = ["ls /sys/block/vd*/queue/write_cache", "! grep -l back /sys/block/vd*/queue/write_cache"]
    start = steps.index(check[0])
    assert steps[start : start + 2] == check
    assert start < steps.index("/usr/local/sbin/workvm-job selftest")
    assert "udevadm" not in image.SMOKE_SCRIPT
    rig.builder().build()
    ops = [call[0] if call[0] != "shell" else " ".join(call[4:]) for call in rig.fake.calls]
    provision = next(index for index, op in enumerate(ops) if "provision.sh" in op)
    smoke = next(index for index, op in enumerate(ops) if "selftest" in op)
    assert [op for op in ops[provision + 1 : smoke] if op in ("stop", "start")] == ["stop", "start"]
    for character in ("'", '"', "$"):
        assert character not in image.WRITE_THROUGH_CHECK


def test_the_smoke_test_uses_nothing_of_the_bundle_the_reboot_removed() -> None:
    """Review 1 of HOT-60: the smoke step ran the update check from the bundle below /tmp, which the step `reboot`
    empties (Ubuntu's tmp.conf), so every build failed there. The smoke step runs only what the image itself holds."""
    assert image.GUEST_BUNDLE_DIR.startswith("/tmp/")
    assert "/tmp/" not in image.SMOKE_SCRIPT
    assert image.INSTALLED_UPDATES_CHECK in image.SMOKE_SCRIPT.split(" && ")


def test_the_smoke_test_checks_the_job_helper_and_the_platform_browser() -> None:
    steps = image.SMOKE_SCRIPT.split(" && ")
    assert steps[-7:] == [
        "/usr/local/sbin/workvm-job selftest",
        f'[ "$(/usr/local/sbin/workvm-job version)" = {jobs.HELPER_VERSION} ]',  # HOT-60: the runner's helper
        '[ "$(/usr/local/sbin/workvm-job list)" = "[]" ]',  # HOT-60: no job of the build is left in the image
        "/usr/local/sbin/no-auto-updates-check",  # HOT-60: no automatic package updates, installed into the image
        "/usr/local/bin/workvm-browser selftest",
        "{ systemctl stop workvm-browser.service || true; }",
        "rm -rf /var/lib/workvm-browser /run/workvm-browser.sock",
    ]
