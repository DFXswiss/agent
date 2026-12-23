"""The launcher's shell scripts run under the bash 3.2 of macOS (ADR-2020, ML-04).

The release build of the launcher runs scripts/launcher/go.sh on macOS, whose bash is 3.2; the installation, the way
back and the stall rehearsal run under its sh. None of them may use a construct of bash 4 or later: associative arrays,
mapfile/readarray, case changes in expansions, `&>>`, coproc or `|&`. Checked by reading the scripts, and every POSIX
script is parsed by the sh of the test machine.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.platform.launcher.source import IMAGES, ROOT

SCRIPTS = [
    ROOT / "scripts" / "launcher" / "go.sh",
    ROOT / "scripts" / "launcher" / "check.sh",
    IMAGES / "install.sh",
    IMAGES / "uninstall.sh",
    IMAGES / "stall-rehearsal.sh",
]
BASH4 = {
    "associative array": re.compile(r"\b(declare|typeset|local)\s+-[a-zA-Z]*A"),
    "mapfile": re.compile(r"\bmapfile\b"),
    "readarray": re.compile(r"\breadarray\b"),
    "lower case expansion": re.compile(r"\$\{[^}]*,,?\}|\$\{[^}]*,,[^}]*\}"),
    "upper case expansion": re.compile(r"\$\{[^}]*\^\^?[^}]*\}"),
    "append of both outputs": re.compile(r"&>>"),
    "coproc": re.compile(r"\bcoproc\b"),
    "pipe of both outputs": re.compile(r"\|&"),
    "name reference": re.compile(r"\b(declare|typeset|local)\s+-[a-zA-Z]*n\b"),
    "transformation": re.compile(r"\$\{[^}]*@[QEPAa]\}"),
}


def code(path: Path) -> str:
    """The script without its comment lines (a comment may name what it avoids)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.strip().startswith("#"))


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda path: path.name)
def test_no_construct_of_bash_4(path: Path) -> None:
    text = code(path)
    found = [name for name, pattern in BASH4.items() if pattern.search(text)]
    assert found == [], (path.name, found)


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda path: path.name)
def test_every_script_names_its_shell_and_parses(path: Path) -> None:
    first = path.read_text(encoding="utf-8").splitlines()[0]
    assert first in {"#!/bin/sh", "#!/usr/bin/env bash"}, (path.name, first)
    shell = "sh" if first == "#!/bin/sh" else "bash"
    found = shutil.which(shell)
    assert found, shell
    parsed = subprocess.run([found, "-n", str(path)], capture_output=True, text=True, check=False)
    assert parsed.returncode == 0, (path.name, parsed.stderr)


def test_the_guard_finds_what_it_forbids() -> None:
    samples = {
        "associative array": "declare -A SHA256=([a]=b)",
        "mapfile": "mapfile -t lines < file",
        "readarray": "readarray lines",
        "lower case expansion": 'echo "${name,,}"',
        "upper case expansion": 'echo "${name^^}"',
        "append of both outputs": "make &>> log",
        "coproc": "coproc cat",
        "pipe of both outputs": "make |& tee log",
        "name reference": "local -n ref=value",
        "transformation": 'echo "${name@Q}"',
    }
    for name, sample in samples.items():
        assert BASH4[name].search(sample), name
    # what bash 3.2 has stays allowed
    for allowed in ('case "$platform" in linux-amd64) sum=1 ;; esac', 'echo "${name:-x}" "${#name}"', "a || b"):
        assert not any(pattern.search(allowed) for pattern in BASH4.values()), allowed
