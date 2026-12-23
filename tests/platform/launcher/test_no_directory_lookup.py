"""L1 of ADR-2020: the launcher looks up no account at run time.

Checked here: the dependency list of the build (no module at all besides the standard library), the source (no
os/user, no cgo, no directory function, no program that asks the directory service), the symbols the built binary
imports and that the plist names no UserName, GroupName or InitGroups.
"""

from __future__ import annotations

import plistlib
import re

from tests.platform.launcher.source import IMAGES, LAUNCHER, PLIST, built_binary, go_files, imported_symbols

DIRECTORY_FUNCTIONS = (
    "getpwnam",
    "getpwuid",
    "getpwent",
    "getgrnam",
    "getgrgid",
    "getgrent",
    "getgrouplist",
    "getlogin",
    "initgroups",
    "mbr_",
    "od",
    "DS",
    "getuserattr",
)
"""Prefixes of the libSystem functions that ask the directory service (Open Directory: `od*`, the DirectoryService
API `DS*`, the membership API `mbr_*`)."""
PROGRAMS = ("id", "dscl", "dseditgroup", "sysadminctl", "sudo", "login", "su", "dirhelper")


def test_the_build_depends_on_no_module() -> None:
    text = (LAUNCHER / "go.mod").read_text(encoding="utf-8")
    assert "require" not in text
    assert not (LAUNCHER / "go.sum").exists()
    assert not (LAUNCHER / "vendor").exists()


def test_the_source_imports_no_user_package_and_no_cgo() -> None:
    for path, text in go_files().items():
        assert '"os/user"' not in text, path
        assert not re.search(r'^\s*import\s+"C"|^\s*"C"\s*$', text, re.M), path
        assert "golang.org/x/sys" not in text, path
        for name in DIRECTORY_FUNCTIONS[:10]:
            assert name not in text, (path, name)


def test_the_source_starts_no_program_that_asks_the_directory_service() -> None:
    for path, text in go_files().items():
        for literal in re.findall(r'"([^"\n`]*)"', text):
            if literal.startswith("/"):
                assert literal.rsplit("/", 1)[-1] not in PROGRAMS, (path, literal)
        # the one process start of the launcher is limactl by its configured path (L2)
        for call in re.findall(r"exec\.Command\w*\(([^,)]*)", text):
            assert call.strip() == "r.Limactl", (path, call)


def test_the_built_binary_imports_no_directory_function() -> None:
    symbols = [name.removeprefix("_") for name in imported_symbols(built_binary().read_bytes())]
    assert symbols, "the binary imports nothing - no Mach-O file of the launcher"
    found = [name for name in symbols if name.startswith(DIRECTORY_FUNCTIONS)]
    assert found == [], found
    # the system calls the ADR names are there, by the runtime's own path or the launcher's trampolines
    for name in ("setgroups", "setgid", "setuid", "sysctl", "host_statistics", "host_statistics64", "proc_pid_rusage"):
        assert name in symbols, name


def test_the_stall_rehearsal_names_no_account_and_bounds_every_service_call() -> None:
    """L10: while opendirectoryd is frozen the rehearsal itself must not hang on a lookup."""
    text = (IMAGES / "stall-rehearsal.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
    for word in ("pgrep -U", "pgrep -u", "pkill -U", "pkill -u", "ps -u", "ps -U", "sudo ", "id -un", "whoami", "dscl"):
        assert word not in code, word
    for program in ("launchctl", "pkill", "pgrep"):
        for line in code.splitlines():
            if re.search(rf"(^|[\s;(|]){program}\s", line):
                assert "bounded 20 " + program in line, line
    assert re.search(r'"\$limactl" --version', code)
    assert "bounded 20 env -i" in code
    # no false PASS (tests/platform/launcher/test_script_scenarios.py runs it): a host agent only by a positive process
    # ID, records only of this rehearsal, an interrupt ends it after the verified resume
    assert "/^[1-9][0-9]*$/p" in code
    assert "fresh " in code
    assert "trap interrupted INT TERM" in code
    assert "exit 130" in code


def test_the_plist_names_no_account() -> None:
    job = plistlib.loads(PLIST.read_bytes())
    for key in ("UserName", "GroupName", "InitGroups"):
        assert key not in job, key
