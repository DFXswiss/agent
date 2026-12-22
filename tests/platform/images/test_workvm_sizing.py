"""The disk of a one-core work VM at 15 GiB per vCPU (13-work-vm.md section 10, `workvm-job crypt`), with the figures
measured on 2026-12-19 in 313 observations of 23 running work VMs (all of 50 GiB then):

- the image leaves 4,065,189,888 bytes in use on the root file system when the task volume is made (both measured VMs:
  the volume of 37,455,134,720 and 37,456,183,296 bytes was four fifths of the free space then);
- case A, a one-core VM: 6,869,082,112 bytes (6.397 GiB) installed outside the task volume since it was made,
  `/workspace` 1,387,614,208 bytes;
- case B, another one-core VM: `/workspace` alone 4.482 GiB.

The two are separate VMs, never added. On a real loop disk of the image's root partition at 15 GiB (the disk less
`/boot` and `/boot/efi`, ext4 with 0 reserved blocks and 8 KiB per inode as the image has), the helper's own
`volume_bytes` and `_allocate`, a plain dm-crypt device and ext4, each case is played as root, as the jobs run: the
installs through an overlay whose upper layer lies on the volume (`SYSTEM`), the workspace on the volume. Before the
overlays, case A ran out of space on the root file system after 4.0 GiB, with 3.9 GiB of the volume unused."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.platform.images.test_workvm_crypt import load_helper

GIB, MIB = 2**30, 2**20
PARTITION = 15 * GIB - 1_074_807_296
BASELINE = 4_065_189_888
CASES = {"A": (6_869_082_112, 1_387_614_208), "B": (0, int(4.482 * GIB))}

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_CRYPT_REAL") != "1" or os.geteuid() != 0 or shutil.which("cryptsetup") is None,
    reason="a real loop disk, dm-crypt and overlay need root and cryptsetup (AGENT_CRYPT_REAL=1)",
)


def run(*argv: str, stdin: bytes | None = None) -> None:
    subprocess.run(argv, input=stdin, check=True, capture_output=True)


def avail(path: Path) -> int:
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def fill(path: Path, size: int) -> int:
    """`size` bytes allocated at `path` in 64 MiB steps; the bytes it got before ENOSPC."""
    got = 0
    with path.open("wb") as file:
        while got < size:
            step = min(64 * MIB, size - got)
            try:
                os.posix_fallocate(file.fileno(), got, step)
            except OSError as error:
                if error.errno == 28:  # ENOSPC
                    return got
                raise
            got += step
    return got


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_one_core_work_vm_holds_each_measured_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    installs, workspace = CASES[case]
    module = load_helper()
    disk, root, task = tmp_path / "disk.img", tmp_path / "root", tmp_path / "task"
    root.mkdir()
    task.mkdir()
    with disk.open("wb") as file:
        file.truncate(PARTITION)
    run("mkfs.ext4", "-q", "-F", "-m", "0", "-i", "8192", str(disk))
    mapper = f"workvm-sizing-{case.lower()}"
    mounted: list[Path] = []
    try:
        run("mount", "-o", "loop", str(disk), str(root))
        mounted.append(root)
        assert fill(root / "image", BASELINE) == BASELINE
        monkeypatch.setattr(module, "VOLUME_DIR", str(root / "var" / "lib" / "workvm-task"))
        os.makedirs(module.VOLUME_DIR)
        before = avail(root)
        size = module.volume_bytes(15)
        volume = root / "var" / "lib" / "workvm-task" / "volume"
        module._allocate(str(volume), size)
        assert size == (before - module.RESERVE_BYTES) // MIB * MIB
        assert avail(root) >= module.RESERVE_BYTES  # the reserve beside the preallocated volume
        run(
            "cryptsetup", "open", "--type", "plain", "--cipher", "aes-xts-plain64", "--key-size", "512",
            "--key-file", "/dev/stdin", str(volume), mapper, stdin=secrets.token_bytes(64),
        )  # fmt: skip
        run("mkfs.ext4", "-q", "-F", f"/dev/mapper/{mapper}")
        run("mount", f"/dev/mapper/{mapper}", str(task))
        mounted.append(task)
        usr = root / "usr"
        (usr / "bin").mkdir(parents=True)
        (task / "upper").mkdir()
        (task / "work").mkdir()
        options = f"lowerdir={usr},upperdir={task}/upper,workdir={task}/work"
        run("mount", "-t", "overlay", "overlay", "-o", options, str(usr))
        mounted.append(usr)
        outside = avail(root)
        assert fill(usr / "installed", installs) == installs  # the installs land on the volume
        assert fill(task / "workspace", workspace) == workspace
        assert avail(root) == outside  # nothing of either grew beside the volume
        assert fill(root / "journal", 256 * MIB) == 256 * MIB  # the capped journal still fits beside it
    finally:
        for path in reversed(mounted):
            subprocess.run(["umount", str(path)], check=False)
        subprocess.run(["cryptsetup", "close", mapper], check=False)
