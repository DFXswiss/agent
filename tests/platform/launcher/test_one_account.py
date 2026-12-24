"""L6 of ADR-2020: one account, no sudo, no per-slot accounts.

The installation (images/launcher/install.sh, run by package ML-08) creates exactly one account with the fixed
numeric IDs the launcher drops to (launcher/internal/config/config.go), and no file below /etc/sudoers.d; nothing of
the launcher calls sudo or names a slot account.
"""

from __future__ import annotations

import re

from tests.platform.launcher.source import IMAGES, INSTALL, LAUNCHER, go_const


def test_the_installation_creates_exactly_one_account_with_the_compiled_ids() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    users = set(re.findall(r'dscl \. -create "/Users/([^"/]+)"', text))
    groups = set(re.findall(r'dscl \. -create "/Groups/([^"/]+)"', text))
    assert users == {"$name"}
    assert groups == {"$name"}
    assert re.search(r"^name=_agentlauncher$", text, re.M)
    assert re.search(rf"^uid={go_const('internal/config/config.go', 'UID')}$", text, re.M)
    assert re.search(rf"^gid={go_const('internal/config/config.go', 'GID')}$", text, re.M)
    assert 'dscl . -create "/Users/$name" UniqueID "$uid"' in text
    assert "dseditgroup" not in text
    assert "sysadminctl" not in text


def test_no_sudo_rule_no_wrapper_and_no_slot_account() -> None:
    for path in [*IMAGES.glob("*.sh"), *LAUNCHER.rglob("*.go")]:
        comment = "#" if path.suffix == ".sh" else "//"
        code = "\n".join(
            line for line in path.read_text(encoding="utf-8").splitlines() if not line.strip().startswith(comment)
        )
        assert "/etc/sudoers" not in code, path
        assert not re.search(r"(^|[;&|(]\s*|\s)sudo\s", code, re.M), path
        assert "slot" not in code.lower(), path


def test_the_uninstallation_removes_the_one_account() -> None:
    text = (IMAGES / "uninstall.sh").read_text(encoding="utf-8")
    assert re.search(r"^name=_agentlauncher$", text, re.M)
    assert 'dscl . -delete "/Users/$name"' in text
    assert 'dscl . -delete "/Groups/$name"' in text
    # the account goes only with --vms, after the directory proved UID and GID 470 the installation's and after its
    # processes and files: nothing is left to an orphaned UID. The arguments are closed: no argument keeps vms=0, the
    # one argument --vms sets vms=1, and any other argument or more than one ends in usage with exit 2 (the behaviour:
    # test_script_scenarios.py, test_a_refused_invocation_of_the_way_back_ends_and_removes_nothing)
    parser = re.search(r"^case \$# in\n(.*?)^esac$", text, re.M | re.S)
    assert parser
    arms = parser.group(1)
    assert re.findall(r"^(\S+)\)", arms, re.M) == ["0", "1", "*"]
    assert re.search(r"^0\) vms=0 ;;$", arms, re.M)
    assert re.search(r'^\t\[ "\$1" = --vms \] \|\| usage ', arms, re.M)
    assert re.search(r"^\tvms=1$", arms, re.M)
    assert re.search(r"^\*\) usage ", arms, re.M)
    assert re.findall(r"\bvms=(\d)", text) == ["0", "1"]
    assert re.search(r"^usage\(\) \{\n\t[^\n]*\n\texit 2\n\}$", text, re.M)
    assert text.index("case $# in") < text.index('launchctl bootout system "$plist"')
    checks = text.index('if [ "$vms" = 1 ]; then')
    plain = text.index('if [ "$vms" = 0 ]; then')
    stop = text.index("launchctl bootout system")
    assert checks < stop < plain
    # without --vms the script ends in its own branch, before any process or file of the account is touched
    assert text.index("\texit 0\nfi\n", plain) < text.index("pkill -KILL") < text.index('rm -rf "$home"')
    assert text.index('rm -rf "$home"') < text.index('dscl . -delete "/Users/$name"')
    # the leftover check searches the Data volume too: `/` alone never reaches it on current macOS (firmlinks)
    assert 'find / /System/Volumes/Data -xdev -user "$uid" -print -quit' in text
    assert 'pgrep -U "$uid"' in text
