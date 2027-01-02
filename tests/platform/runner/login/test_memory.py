"""U-RUN-login: the reading of a device's free memory (`login.memory`). No login uses it any more (rule E-110); the module
stays until the change that removes the login container."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_runner.login import memory
from agent_runner.vm import capacity

MIB = 1024 * 1024
UID = 1000


def _linux(tmp_path: Path, *, available_kib: int | None, files: dict[str, str] | None = None) -> int | None:
    meminfo = tmp_path / "meminfo"
    line = "" if available_kib is None else f"MemAvailable:   {available_kib} kB\n"
    meminfo.write_text(f"MemTotal:       32000000 kB\n{line}Buffers: 1 kB\n")
    folder = tmp_path / f"user-{UID}.slice"
    folder.mkdir()
    for name, text in (files or {}).items():
        (folder / name).write_text(text)
    return memory.linux_mib(meminfo, tmp_path, UID)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (None, 8192),
        ({"memory.max": "max\n", "memory.current": "1\n"}, 8192),  # no limit
        ({"memory.max": f"{6144 * MIB}\n"}, 8192),  # no reading of what is used
        ({"memory.max": f"{6144 * MIB}\n", "memory.current": f"{2048 * MIB}\n"}, 4096),
        (
            {
                "memory.max": f"{6144 * MIB}\n",
                "memory.current": f"{2048 * MIB}\n",
                "memory.stat": f"anon 5\ninactive_file {1024 * MIB}\n",
            },
            5120,  # the kernel gives the file cache back first
        ),
        ({"memory.max": f"{1024 * MIB}\n", "memory.current": f"{2048 * MIB}\n"}, 0),
        ({"memory.max": f"{65536 * MIB}\n", "memory.current": "0\n"}, 8192),  # the machine has less
    ],
)
def test_linux_takes_the_smaller_of_the_machine_and_the_limit_of_the_account(
    tmp_path: Path, files: dict[str, str] | None, expected: int
) -> None:
    assert _linux(tmp_path, available_kib=8192 * 1024, files=files) == expected


def test_linux_without_a_reading_names_none(tmp_path: Path) -> None:
    assert _linux(tmp_path, available_kib=None) is None
    assert memory.linux_mib(tmp_path / "absent", tmp_path) is None


@pytest.mark.parametrize(("used", "expected"), [(6000, 10000), (None, None), (20000, None)])
def test_macos_takes_the_newest_probe(monkeypatch: pytest.MonkeyPatch, used: int | None, expected: int | None) -> None:
    monkeypatch.setattr(capacity, "physical_memory_mib", lambda: 16000)
    monkeypatch.setattr(capacity, "fresh_used_mib", lambda: used)
    assert memory.available_mib("darwin") == expected


def test_every_other_platform_reads_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory, "linux_mib", lambda: 7)
    assert memory.available_mib("linux") == 7


@pytest.mark.parametrize(("free", "expected"), [(None, False), (512, False), (511, True)])
def test_low_says_no_only_to_a_reading_below_the_last_bound(
    monkeypatch: pytest.MonkeyPatch, free: int | None, expected: bool
) -> None:
    monkeypatch.setattr(memory, "available_mib", lambda: free)
    assert memory.low() is expected
