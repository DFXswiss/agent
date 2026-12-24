"""The files of the launcher (ADR-2020, package ML-04) as the guards of tests/platform/launcher read them."""

from __future__ import annotations

import os
import re
import struct
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LAUNCHER = ROOT / "launcher"
IMAGES = ROOT / "images" / "launcher"
PLIST = IMAGES / "swiss.dfx.agent-launcher.plist"
INSTALL = IMAGES / "install.sh"
BUILD = LAUNCHER / "build" / "agent-launcher-darwin-arm64"
CONTRACT = ROOT / "contracts" / "launcher" / "objects.json"

_COMMENT = re.compile(r"(?<!:)//[^\n]*|/\*.*?\*/", re.S)
"""A Go comment; the `//` of an address in a string (`https://`) follows a colon and is none."""


def go_files(*, tests: bool = False) -> dict[str, str]:
    """Every Go source of the launcher by its path below launcher/, without its comments; test files only on request."""
    found: dict[str, str] = {}
    for path in sorted(LAUNCHER.rglob("*.go")):
        if path.name.endswith("_test.go") and not tests:
            continue
        if "build" in path.relative_to(LAUNCHER).parts:
            continue
        found[path.relative_to(LAUNCHER).as_posix()] = _COMMENT.sub("", path.read_text(encoding="utf-8"))
    return found


def go_const(path: str, name: str) -> str:
    """The value text of a Go constant `name = value` in launcher/<path>."""
    match = re.search(rf"^\s*{name}\s*=\s*(.+?)\s*$", (LAUNCHER / path).read_text(encoding="utf-8"), re.M)
    assert match, (path, name)
    return match.group(1)


CHECK_RESULT = "LAUNCHER_CHECK_RESULT"
"""The environment variable that names the file `make launcher-check` leaves its result in when it runs beside the
tests (the part `launcher` of the parts step of the job `check`, .github/workflows/platform-pr-check.yml, which
names the build that part writes in `LAUNCHER_BINARY`)."""
CHECK_WAIT = 170.0
"""The seconds `built_binary` waits for that result: under the limit of a test (180 s, tests/platform/pytest.ini),
and about twice what the check takes alone (68 to 87 s on GitHub's runner). The part is the first of its lane: it
starts with the tests and has only them beside it, at a lower priority. Beside the web part as well it took 120 s
(run 51547383463)."""
CHECK_SKIPPED = ("LAUNCHER_CHECK", "skipped")
"""The environment variable and its value by which the job `check` says that this run has no launcher check: a push
runs none (ADR-1998, amendment of 2026-12-24), and the release suites run it on the release head."""


def check_skipped() -> bool:
    """Whether this run has no launcher check and so no build of it to read (`CHECK_SKIPPED`). A test that needs the
    build is skipped then: building it here would fetch the Go toolchain inside a push run."""
    name, value = CHECK_SKIPPED
    return os.environ.get(name) == value


def wait_for_check(result: Path, seconds: float) -> None:
    """Returns once `result` is there: the launcher check beside the tests ended, so nothing writes its build any
    more. A check that does not end in `seconds` fails the test that asked."""
    deadline = time.monotonic() + seconds
    while not result.is_file():
        assert time.monotonic() < deadline, f"the launcher check left no result at {result} in {seconds:g} s"
        time.sleep(0.2)


def built_binary() -> Path:
    """The darwin/arm64 build of the launcher: `make launcher-check` writes it. The job `check` runs that beside the
    consistency tests of a feature pull request and names its result in `CHECK_RESULT`, which is waited for here, so
    the build is read whole. Where no build is found, it is built here with the pinned toolchain."""
    beside = os.environ.get(CHECK_RESULT)
    if beside:
        wait_for_check(Path(beside), CHECK_WAIT)
    path = Path(os.environ.get("LAUNCHER_BINARY", BUILD))
    if not path.is_file():
        go = subprocess.run([str(ROOT / "scripts/launcher/go.sh")], check=True, capture_output=True, text=True)
        env = {
            **os.environ,
            "GOOS": "darwin",
            "GOARCH": "arm64",
            "CGO_ENABLED": "0",
            "GOTOOLCHAIN": "local",
            "GOFLAGS": "-mod=readonly",
            "GOPROXY": "off",
        }
        subprocess.run(
            [go.stdout.strip(), "build", "-trimpath", "-o", str(path), "./cmd/agent-launcher"],
            cwd=LAUNCHER,
            env=env,
            check=True,
            capture_output=True,
        )
    return path


LC_SYMTAB, LC_DYSYMTAB = 0x2, 0xB
MH_MAGIC_64 = 0xFEEDFACF


def imported_symbols(data: bytes) -> list[str]:
    """The undefined symbols of a 64-bit Mach-O file: what it imports from its libraries (LC_DYSYMTAB's range of
    undefined symbols over LC_SYMTAB, as Go's debug/macho ImportedSymbols reads them)."""
    magic, _, _, _, ncmds, _, _, _ = struct.unpack_from("<IiiIIIII", data, 0)
    assert magic == MH_MAGIC_64, "no 64-bit Mach-O file"
    offset = 32
    symtab: tuple[int, ...] | None = None
    dysymtab: tuple[int, ...] | None = None
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, offset)
        if cmd == LC_SYMTAB:
            symtab = struct.unpack_from("<IIII", data, offset + 8)
        elif cmd == LC_DYSYMTAB:
            dysymtab = struct.unpack_from("<IIIIII", data, offset + 8)
        offset += size
    assert symtab is not None, "no symbol table"
    assert dysymtab is not None, "no dynamic symbol table"
    symoff, nsyms, stroff, _ = symtab
    first, count = dysymtab[4], dysymtab[5]
    names: list[str] = []
    for index in range(first, min(first + count, nsyms)):
        strx: int = struct.unpack_from("<I", data, symoff + 16 * index)[0]
        end = data.index(b"\0", stroff + strx)
        names.append(data[stroff + strx : end].decode("ascii", "replace"))
    return names
