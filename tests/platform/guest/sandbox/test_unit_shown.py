"""U-GST-sandbox: the unit of a session whose program sees its session directory under another session's name
(``SessionSpec.shown_as``; ``agent_guest.shown``, ADR-072 amendment of 2027-01-02, 05-runner.md section 4.3).

The directory on disk is the session's own and the only one bound in: it is bound under its own name and under the
shown one, every read-only bind below it under both, and the program is started with the shown name."""

from __future__ import annotations

import pytest

from agent_guest.sandbox import unit
from tests.platform.guest.sandbox.test_unit_pure import EXPECTED_PROPERTIES, SID, THREAD, env, props, spec

ROOT = "0190a6c4-5b7e-7c3d-9f1a-2b3c4d5e6fa0"
OWN = f"/srv/sessions/{SID}"
SEEN = f"/srv/sessions/{ROOT}"
HARNESS = f"/run/agent-guest/harness/{SID}.md"


def test_a_session_is_shown_under_its_own_name_unless_the_start_names_another() -> None:
    assert unit.shown_dir(spec()) == OWN
    assert unit.shown_dir(spec(shown_as=SID)) == OWN
    assert unit.shown_dir(spec(shown_as=ROOT)) == SEEN
    plain = unit.build(spec(), ["--x"])
    assert unit.build(spec(shown_as=SID), ["--x"]) == plain  # its own name: the unit of a session never restored


def test_the_first_programs_unit_under_a_shown_name() -> None:
    argv = unit.build(spec(shown_as=ROOT), ["--x"])
    found = props(argv)
    changed = {
        f"WorkingDirectory={OWN}/work": f"WorkingDirectory={SEEN}/work",
        f"BindPaths={OWN}": f"BindPaths={OWN} {OWN}:{SEEN}",
    }
    assert found == [changed.get(value, value) for value in EXPECTED_PROPERTIES]
    assert "TemporaryFileSystem=/srv/sessions" in found  # nothing else of the sessions root is in the unit
    assert f"User={unit.user_name(SID)}" in found  # the account, the unit and the harness file stay the session's own
    assert f"--unit=agent-session-{SID}" in argv
    assert f"BindReadOnlyPaths={HARNESS}" in found
    started = env(argv)
    assert (started["HOME"], started["CLAUDE_CONFIG_DIR"]) == (f"{SEEN}/home", f"{SEEN}/home/.claude")
    assert {key: value for key, value in started.items() if OWN in value} == {}
    assert unit.launcher_args(spec(shown_as=ROOT)) == [
        "--session-dir",
        SEEN,
        "--harness",
        HARNESS,
        "--exec",
        unit.CLAUDE_BINARY,
        "--connect",
        "7700",
    ]


def test_the_second_programs_read_only_binds_hold_under_both_names() -> None:
    """Its configuration, its catalog and the protected names of the workspace are read-only whichever name a path
    takes: a bind under one name alone would leave the other name of the same directory writable."""
    selected = spec(agent="codex", shown_as=ROOT)
    argv = unit.systemd_run(
        selected,
        unit.launcher_command(selected, [unit.CODEX_BINARY, "app-server"]),
        unit_name=f"agent-session-{SID}",
        mode="pipe",
    )
    started = env(argv)
    assert (started["HOME"], started["CODEX_HOME"]) == (f"{SEEN}/home", f"{SEEN}/codex")
    binds = next(value for value in props(argv) if value.startswith("BindReadOnlyPaths=")).split("=", 1)[1].split(" ")
    protected = [
        bind
        for name in unit.CODEX_PROTECTED_NAMES
        for bind in (f"-{OWN}/work/{name}", f"-{OWN}/work/{name}:{SEEN}/work/{name}")
    ]
    assert binds == [
        f"{OWN}/config.toml:{OWN}/codex/config.toml",
        f"{OWN}/config.toml:{SEEN}/codex/config.toml",
        f"{OWN}/codex-models.json:{OWN}/codex/models.json",
        f"{OWN}/codex-models.json:{SEEN}/codex/models.json",
        *protected,
        HARNESS,
    ]
    assert unit.launcher_args(selected) == [
        "--session-dir",
        SEEN,
        "--harness",
        HARNESS,
        "--session-read-only",
        "--rw",
        f"{SEEN}/work",
        "--rw",
        f"{SEEN}/home",
        "--rw",
        f"{SEEN}/codex",
        "--exec",
        unit.CODEX_BINARY,
        "--connect",
        "7700",
    ]


def test_the_third_programs_settings_are_bound_under_both_names() -> None:
    selected = spec(agent="agy", shown_as=ROOT)
    source, inner = f"{OWN}/agy-settings.json", "home/.gemini/antigravity-cli/settings.json"
    assert f"BindReadOnlyPaths={source}:{OWN}/{inner} {source}:{SEEN}/{inner} {HARNESS}" in unit.properties(selected)
    assert unit.launcher_args(selected)[4:9] == ["--session-read-only", "--rw", f"{SEEN}/work", "--rw", f"{SEEN}/home"]


def test_the_terminal_client_of_a_shown_session() -> None:
    argv = unit.terminal_command(spec(agent="codex", shown_as=ROOT), THREAD)
    home, sockets = f"{SEEN}/terminal", f"/run/agent-guest/terminal/{SID}"
    started = env(argv)
    assert (started["HOME"], started["CODEX_HOME"]) == (home, home)
    found = props(argv)
    source = f"{OWN}/terminal.toml"
    assert (
        f"BindReadOnlyPaths={source}:{OWN}/terminal/config.toml {source}:{home}/config.toml {sockets} {HARNESS}"
    ) in found
    assert f"BindPaths={OWN} {OWN}:{SEEN}" in found
    assert f"BindsTo=agent-session-{SID}.service" in found  # bound to the session's own unit
    launcher = argv[argv.index("--session-dir") : argv.index("--exec")]
    assert launcher == ["--session-dir", SEEN, "--harness", HARNESS, "--session-read-only", "--rw", home]
    assert argv[argv.index("--exec") + 1] == unit.CODEX_BINARY


@pytest.mark.parametrize("name", ["not-a-session", ROOT.upper(), f"{ROOT}/..", ""])
def test_a_shown_name_that_is_no_session_id_is_refused(name: str) -> None:
    with pytest.raises(unit.UnitError):
        unit.build(spec(shown_as=name), ["--x"])
