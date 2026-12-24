"""The files of the launcher (ADR-2020, package ML-04) as the guards of tests/platform/launcher read them."""

from __future__ import annotations

import os
import re
import struct
import subprocess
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


CHECK_SKIPPED = ("LAUNCHER_CHECK", "skipped")
"""The environment variable and its value by which the part `platform` (`platform tests`) of platform-pr-check.yml
tells its platform tests not to read the launcher's build. Where the part `build` (`release build`) runs the launcher
check (a feature head that changes what the check reads, the merge queue, a dispatch on develop or main), it runs the
guard of the build itself on its own runner, right after the build (`scripts/light_consistency.py launcher`, which
runs it without this variable). Where it runs none (a push and a dispatch on staging, ADR-1998, amendment of
2026-12-24; a feature branch that changes nothing the check reads since its merge base with develop, ADR-2546), the
release suites build and check the launcher on the release head."""


def check_skipped() -> bool:
    """Whether the test that reads the launcher's build is skipped here (`CHECK_SKIPPED`): building it in the
    platform tests would fetch the Go toolchain and build there, which the part `build` already does."""
    name, value = CHECK_SKIPPED
    return os.environ.get(name) == value


def built_binary() -> Path:
    """The darwin/arm64 build of the launcher: `make launcher-check` writes it (the part `build` of
    platform-pr-check runs it right before the guard that reads the build); elsewhere it is built here with the pinned
    toolchain."""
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
