"""L1 of ADR-2020: the launcher looks up no account at run time.

Checked here: the dependency list of the build (no module at all besides the standard library), the source (no
os/user, no cgo, no directory function, no program that asks the directory service), the symbols the built binary
imports and that the plist names no UserName, GroupName or InitGroups.
"""

from __future__ import annotations

import plistlib
import re

import pytest

from tests.platform.launcher import source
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
    if source.check_skipped():
        pytest.skip("no light job builds the launcher; the heavy suites run this guard on their build")
    symbols = [name.removeprefix("_") for name in imported_symbols(built_binary().read_bytes())]
    assert symbols, "the binary imports nothing - no Mach-O file of the launcher"
    found = [name for name in symbols if name.startswith(DIRECTORY_FUNCTIONS)]
    assert found == [], found
    # the system calls the ADR names are there, by the runtime's own path or the launcher's trampolines
    for name in ("setgroups", "setgid", "setuid", "sysctl", "host_statistics", "host_statistics64", "proc_pid_rusage"):
        assert name in symbols, name


def test_the_platform_tests_of_the_light_job_skip_the_guard_of_the_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform tests of the part `platform` are told not to read the launcher's build (`CHECK_SKIPPED`): the
    guard of the built binary is skipped there instead of building one, which would fetch the Go toolchain; the heavy
    test run `web/static checks of the end-to-end tests` runs it on the build of `make launcher-check`. Any
    other value skips nothing."""
    name, value = source.CHECK_SKIPPED
    monkeypatch.setenv(name, value)
    assert source.check_skipped()
    with pytest.raises(pytest.skip.Exception, match="no light job builds the launcher; the heavy suites"):
        test_the_built_binary_imports_no_directory_function()
    for other in ("", "run", value.upper()):
        monkeypatch.setenv(name, other)
        assert not source.check_skipped()
    monkeypatch.delenv(name)
    assert not source.check_skipped()


SERVICE_PROGRAMS = ("launchctl", "pkill", "pgrep", "ps")
"""The programs of the rehearsal that ask a system service and run only under `bounded`."""
BOUND = re.compile(r'\bbounded (?:(\d+)|"\$\{1:-(\d+)\}") $')
"""`bounded` with a bound of whole seconds, or the bound of a function's first argument with its default, right before
a program."""
MESSAGE = re.compile(r'\b(?:echo|say|fail) +"[^"]*"')
"""The text of a message the rehearsal prints: no call, also where it names a program."""


def unbounded_calls(code: str) -> list[str]:
    """The lines of shell code that call a service program other than as `bounded <bound up to 20> <program>`."""
    found: list[str] = []
    for line in code.splitlines():
        stripped = MESSAGE.sub("", line)
        for program in SERVICE_PROGRAMS:
            for call in re.finditer(rf"(?:^|(?<=[\s;(|])){program}\s", stripped):
                bound = BOUND.search(stripped[: call.start()])
                if not bound or int(bound.group(1) or bound.group(2)) > 20:
                    found.append(line)
    return found


def test_the_bound_guard_finds_an_unbounded_call_and_no_message() -> None:
    for line in (
        'launchctl print "$label"',
        "x=$(pgrep -x opendirectoryd)",
        "bounded 30 pkill -CONT -x opendirectoryd",
        'bounded "${1:-60}" launchctl print "$label"',
        'say "x" ; ps -o stat= -p 1',
    ):
        assert unbounded_calls(line) == [line], line
    for line in (
        'bounded "${1:-20}" launchctl print "$label" | sed -n p',
        'echo "stall-rehearsal: pkill -STOP ended with $stopped" >&2',
        "case $(bounded 20 ps -o stat= -p 1) in T*) ok=0 ;; esac",
    ):
        assert unbounded_calls(line) == [], line


def test_the_stall_rehearsal_names_no_account_and_bounds_every_service_call() -> None:
    """L10: while opendirectoryd is frozen the rehearsal itself must not hang on a lookup."""
    text = (IMAGES / "stall-rehearsal.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
    for word in ("pgrep -U", "pgrep -u", "pkill -U", "pkill -u", "ps -u", "ps -U", "sudo ", "id -un", "whoami", "dscl"):
        assert word not in code, word
    assert unbounded_calls(code) == []
    # the bound of launcher_pid is its argument: none (20) or the time left of a restart, at most 20
    assert sorted(re.findall(r"launcher_pid(?: (\S+))?\)", code)) == ["", "", '"$left"']
    assert '[ "$left" -le 20 ] || left=20' in code
    assert re.search(r'"\$limactl" --version', code)
    assert "bounded 20 env -i" in code
    # no false PASS (tests/platform/launcher/test_script_scenarios.py runs it): a host agent only by a positive process
    # ID, records only of this rehearsal, an interrupt ends it after the verified resume
    assert "/^[1-9][0-9]*$/p" in code
    assert "fresh " in code
    assert "trap interrupted INT TERM" in code
    assert "exit 130" in code
    # only the watcher's own bound measures a lookup; the resume runs to its check; the freeze holds to the end
    assert 'if [ "$timed_out" = 1 ]; then' in code
    assert "trap '' INT TERM" in code
    assert "still_frozen || fail" in code


def test_the_plist_names_no_account() -> None:
    job = plistlib.loads(PLIST.read_bytes())
    for key in ("UserName", "GroupName", "InitGroups"):
        assert key not in job, key
