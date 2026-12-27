"""The hardware name of a computer (`agent_runner.hardware`): the proposal for its device's label on macOS (model and
chip), on Linux (maker and model, the device-tree model) and the host name as the fallback."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from agent_runner import hardware

PROFILER_STUDIO = """Hardware:

    Hardware Overview:

      Model Name: Mac Studio
      Model Identifier: Mac16,9
      Chip: Apple M5 Ultra
      Total Number of Cores: 32
      Memory: 256 GB
      Serial Number (system): XXXXXXXXXX
"""
PROFILER_LAPTOP = "Hardware Overview:\n  Model Name: MacBook Pro\n  Chip: Apple M4 Max\n  Chip: Apple M9\n"
PROFILER_INTEL = "Hardware Overview:\n  Model Name: Mac mini\n  Processor Name: 6-Core Intel Core i7\n"
VENDOR = hardware.DMI / "sys_vendor"
PRODUCT = hardware.DMI / "product_name"


def profiler(rc: int, stdout: str) -> hardware.Run:
    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        assert list(argv) == list(hardware.PROFILER)
        return subprocess.CompletedProcess(list(argv), rc, stdout, "")

    return run


def files(found: dict[Path, str]) -> hardware.Read:
    return found.get


def test_a_mac_is_named_by_model_and_chip() -> None:
    def name(output: str) -> str | None:
        return hardware.suggestion(platform="darwin", run=profiler(0, output), hostname=lambda: "unused")

    assert name(PROFILER_STUDIO) == "Mac Studio M5 Ultra"
    assert name(PROFILER_LAPTOP) == "MacBook Pro M4 Max"
    assert name(PROFILER_INTEL) == "Mac mini"
    assert hardware.mac_name("Model Name: Mac mini\nChip: Apple \n") == "Mac mini"
    assert hardware.mac_name("Model Name: Mac Pro\nChip: M2 Ultra\n") == "Mac Pro M2 Ultra"
    assert hardware.mac_name("Chip: Apple M4\n") is None
    assert hardware.mac_name("Model Name: Unknown\nChip: Apple M4\n") is None


def test_a_mac_without_an_answer_of_the_profiler_falls_back_to_the_host_name() -> None:
    assert hardware.suggestion(platform="darwin", run=profiler(1, PROFILER_STUDIO), hostname=lambda: "office.lan") == (
        "office"
    )
    assert hardware.suggestion(platform="darwin", run=profiler(0, ""), hostname=lambda: "build-01") == "build-01"


def test_a_linux_computer_is_named_by_maker_and_model() -> None:
    def name(found: dict[Path, str]) -> str | None:
        return hardware.suggestion(platform="linux", read=files(found), hostname=lambda: "fallback")

    assert name({VENDOR: "Dell Inc.\n", PRODUCT: "PowerEdge R650\n"}) == "Dell Inc. PowerEdge R650"
    # the maker is left out when the model starts with it
    assert name({VENDOR: "LENOVO\n", PRODUCT: "Lenovo ThinkStation P3\n"}) == "Lenovo ThinkStation P3"
    assert name({VENDOR: "To Be Filled By O.E.M.\n", PRODUCT: "X570 Taichi\n"}) == "X570 Taichi"
    # placeholders count as unset; the device-tree model of a single-board computer is next
    tree = {VENDOR: "System manufacturer", PRODUCT: "System Product Name", hardware.DEVICE_TREE_MODEL: "Board 5\x00"}
    assert name(tree) == "Board 5"
    assert name({VENDOR: "Maker"}) == "fallback"
    assert name({}) == "fallback"


def test_other_systems_and_the_host_name_fallback() -> None:
    assert hardware.suggestion(platform="win32", hostname=lambda: "desk-7.example.org") == "desk-7"
    assert hardware.suggestion(platform="win32", hostname=lambda: "localhost") is None
    assert hardware.suggestion(platform="win32", hostname=lambda: " ") is None

    def broken() -> str:
        raise OSError("no name")

    assert hardware.suggestion(platform="win32", hostname=broken) is None


@pytest.mark.parametrize(
    ("full", "expected"),
    [
        ("runner-07.example.org", "runner-07"),
        ("runner-07", "runner-07"),
        (" Runner-07.example.net\n", "Runner-07"),
        ("localhost", None),
        ("LOCALHOST.localdomain", None),
        ("localhost.lan", None),
        ("", None),
        ("   ", None),
        (".example.org", None),
        ("r\u00e9seau-07.example.org", "r\u00e9seau-07"),
        ("runner\u200b-07", "runner-07"),
    ],
)
def test_this_host_name_is_the_first_label_of_the_host_name(full: str, expected: str | None) -> None:
    """ADR-3033: the device's own name for `Agent-Host-Name`, whatever the hardware name is; never `localhost` or empty
    (also not as the first label of a longer name)."""
    assert hardware.this_host_name(lambda: full) == expected


def test_this_host_name_without_a_readable_host_name() -> None:
    def broken() -> str:
        raise OSError("no name")

    assert hardware.this_host_name(broken) is None
    found = hardware.this_host_name()
    assert found is None or 1 <= len(found) <= hardware.NAME_MAX


def test_clean_makes_one_line_within_the_label_limit() -> None:
    assert hardware.clean(None) is None
    assert hardware.clean(" \t\n") is None
    assert hardware.clean("Mac\u200b Studio\n M5\tUltra\x07") == "Mac Studio M5 Ultra"
    assert hardware.clean("A\u200bB\u0085C") == "AB C"
    words = "Word " * 30
    cut = hardware.clean(words)
    assert cut is not None
    assert len(cut) <= hardware.NAME_MAX
    assert cut.endswith("Word")
    assert hardware.clean("x" * 150) == "x" * hardware.NAME_MAX
    assert hardware.profiler_fields("A: 1\nA: 2\nno colon\n: empty key\nB:\n") == {"A": "1"}


def test_read_text_and_the_profiler_runner(tmp_path: Path) -> None:
    model = tmp_path / "model"
    model.write_bytes(b"Board 4 Model B\x00")
    assert hardware.read_text(model) == "Board 4 Model B "
    assert hardware.read_text(tmp_path / "missing") is None
    done = hardware.run_profiler([sys.executable, "-c", "print('Model Name: Mac mini')"])
    assert (done.returncode, done.stdout.strip()) == (0, "Model Name: Mac mini")
    missing = hardware.run_profiler([str(tmp_path / "no-such-program")])
    assert (missing.returncode, missing.stdout) == (1, "")


def test_run_profiler_ends_a_hanging_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hardware, "PROFILER_TIMEOUT_S", 0.2)
    done = hardware.run_profiler([sys.executable, "-c", "import time; time.sleep(5)"])
    assert (done.returncode, done.stdout) == (1, "")


def test_the_real_computer_gets_a_proposal_or_none() -> None:
    found = hardware.suggestion()
    assert found is None or 1 <= len(found) <= hardware.NAME_MAX
