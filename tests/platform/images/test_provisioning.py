"""U-RUN-golden (provisioning part): the shell scripts of the golden image are lint-free and follow
docs/platform/spec/05-runner.md section 3.1 (idempotent, guarded, pinned and verified downloads)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.platform.test_import_boundaries import SRC, STDLIB, imports_of

IMAGES = Path(__file__).resolve().parents[3] / "images"
INSTALL = IMAGES / "provision" / "install.sh"
SLIM = IMAGES / "provision" / "10-slim.sh"
HARDEN = IMAGES / "files" / "usr" / "local" / "lib" / "agent-guest" / "harden.sh"
SCRIPTS = [SLIM, INSTALL, HARDEN]


def _inline_scripts(tmp_path: Path) -> list[Path]:
    golden = yaml.safe_load((IMAGES / "golden.yaml").read_text(encoding="utf-8"))
    paths = []
    for index, step in enumerate(golden["provision"]):
        if "script" in step:
            path = tmp_path / f"golden-provision-{index}.sh"
            path.write_text(step["script"], encoding="utf-8")
            paths.append(path)
    return paths


def _lint(paths: list[Path]) -> subprocess.CompletedProcess[str]:
    shellcheck = shutil.which("shellcheck")
    if shellcheck is not None:
        return subprocess.run(
            [shellcheck, "--severity=style", *map(str, paths)], check=False, capture_output=True, text=True
        )
    for path in paths:
        done = subprocess.run(["bash", "-n", str(path)], check=False, capture_output=True, text=True)
        if done.returncode != 0:
            return done
    return done


def test_scripts_are_lint_free(tmp_path: Path) -> None:
    done = _lint([*SCRIPTS, *_inline_scripts(tmp_path)])
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_scripts_are_strict_bash(script: Path) -> None:
    lines = script.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/bin/bash"
    assert "set -euo pipefail" in lines


def test_slim_step_is_guarded_and_masks_wait_online() -> None:
    text = SLIM.read_text(encoding="utf-8")
    assert '[ -f "$GUARD" ] && exit 0' in text
    assert text.rstrip().endswith('touch "$GUARD"')
    assert "systemctl mask systemd-networkd-wait-online.service" in text
    # no background job of the base image may reach the internet from an agent VM (E2E egress check, SCN-02)
    assert "systemctl mask fwupd-refresh.timer fwupd-refresh.service" in text
    for timer in ("apt-daily.timer", "apt-daily-upgrade.timer", "motd-news.timer", "update-notifier-download.timer"):
        assert timer in text
    # boot-time internet jobs of the base image (entropy seeding, Ubuntu Pro status): masked, never started (A-20)
    joined = text.replace("\\\n", " ")
    masked = joined.split("systemctl mask pollinate.service", 1)[1].split("\n", 1)[0].split()
    assert set(masked) == {
        "ubuntu-advantage.service",
        "ua-reboot-cmds.service",
        "ua-timer.timer",
        "ua-timer.service",
        "esm-cache.service",
        "apt-news.service",
    }
    # socket-activated root services: the abstract iscsid socket and the LXD installer (ADR-045)
    assert "systemctl mask iscsid.socket iscsid.service lxd-installer.socket lxd-installer.service" in text
    assert "GRUB_TIMEOUT=0" in text
    for package in ("snapd", "modemmanager", "unattended-upgrades", "needrestart"):
        assert package in text


def test_install_applies_the_kernel_settings_before_the_self_test() -> None:
    text = (IMAGES / "provision" / "install.sh").read_text(encoding="utf-8")
    assert "sysctl -q -p /etc/sysctl.d/60-agent-guest.conf" in text
    assert '[ "$(cat /proc/sys/vm/memfd_noexec)" = 2 ] || die' in text


def test_install_is_guarded_by_the_specified_file() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert "GUARD=/var/lib/agent-golden.done\n" in text
    assert 'if [ -f "$GUARD" ]; then' in text
    assert text.rstrip().endswith('log "done"')
    assert 'touch "$GUARD"\nlog "done"' in text


def test_install_requires_the_slim_step_and_drops_apple_double_files() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert "[ -f /var/lib/agent-golden/slim.done ] || die" in text
    assert """find "$BUNDLE/images" "$BUNDLE/src" -name '._*' -type f -delete""" in text


def test_install_refuses_a_different_test_mode_after_the_guard() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert '[ "$recorded" = "$TEST_MODEL_PORT" ] || die' in text


@pytest.mark.parametrize("script", [SLIM, INSTALL], ids=lambda path: path.name)
def test_apt_waits_for_the_dpkg_lock(script: Path) -> None:
    calls = re.findall(r"^\s*apt-get (.*)$", script.read_text(encoding="utf-8"), re.MULTILINE)
    assert calls
    assert all(call.startswith("-o DPkg::Lock::Timeout=300 ") or call == "clean" for call in calls)


def tool_wheels(text: str) -> list[str]:
    """The wheel names of the agent tool (``TOOL_WHEELS`` of install.sh)."""
    found = re.search(r'^TOOL_WHEELS="([a-z0-9_ ]+)"$', text, re.MULTILINE)
    assert found is not None
    return found.group(1).split()


def test_install_reads_every_pin_from_versions_json() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    versions = json.loads((IMAGES / "versions.json").read_text(encoding="utf-8"))
    used = set(re.findall(r"\$\(version ([a-z_0-9]+)\)", text))
    assert '$(version "tool_wheel_${wheel}_url")' in text
    assert '$(version "tool_wheel_${wheel}_sha256")' in text
    used |= {f"tool_wheel_{name}_{part}" for name in tool_wheels(text) for part in ("url", "sha256")}
    assert used == set(versions) - {"ubuntu_image_url", "ubuntu_image_digest"}
    for value in versions.values():
        assert value not in text


def test_every_download_is_verified_before_use() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    # Claude Code (2), Node, every wheel of the agent tool, py-spy, the transcription engine's source and model
    assert text.count("$(fetch ") == 7
    assert 'sha256sum -c --status || die "sha256 mismatch for $url"' in text
    assert len(re.findall(r"^\s*curl ", text, re.MULTILINE)) == 1  # only inside fetch()


def test_install_places_the_specified_artefacts() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    for fragment in (
        "install -y -q --no-install-recommends tmux nftables acl ",
        "npm install --global --prefix",
        "--offline",
        'install -m 0755 -o root -g root "$binary" /opt/claude/claude',
        'cp -R "$BUNDLE/src/agent_guest" /opt/agent-guest/agent_guest',
        "find /opt/agent-guest/agent_guest -type d -exec chmod 0755 {} +",
        "find /opt/agent-guest/agent_guest -type f -exec chmod 0644 {} +",
        '"$IMAGES/mcp.json" /opt/agent-guest/mcp.json',
        '"$IMAGES/harness/RULES.md" /opt/agent-guest/harness/RULES.md',
        "python3 -E -s -m agent_guest.sandbox.settings --output /etc/claude-code/managed-settings.json",
        "useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin platform",
        "groupadd --system agent-ctl",
        'gpasswd -M "$lima_user" agent-ctl',
        "nft -c -f /etc/nftables.conf",
        "systemctl enable agent-guest-harden.service agent-guest-control.service agent-guest-api.service",
        # the main orchestrator's agent tool (05-runner.md section 17.4)
        "groupadd --system agent-orch",
        "useradd --system --gid agent-orch --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin"
        " agent-orch",
        '"$IMAGES/mcp-orchestrator.json" /opt/agent-guest/mcp-orchestrator.json',
        'python3 -I -m zipfile -e "$file" "$tool_dir.part/lib"',
        'chown -R root:agent-orch "$tool_dir.part"',
        'find "$tool_dir.part" -type d -exec chmod 0750 {} +',
        'find "$tool_dir.part/lib" -type f -exec chmod 0640 {} +',
        "runuser -u agent-orch -- /usr/bin/python3 -I -c",
        # the transcription of Telegram voice messages (ADR-835 section 3)
        "install -y -q --no-install-recommends opus-tools libgomp1\n",
        "apt-mark manual opus-tools libgomp1",
        "install -y -q --no-install-recommends build-essential cmake\n",
        "--target whisper-cli",
        "-DGGML_NATIVE=OFF",  # built for the architecture, not for the build VM's CPU
        'install -m 0755 -o root -g root "$CACHE/whisper.cpp/build/bin/whisper-cli" /opt/agent-transcribe/whisper-cli',
        'install -m 0644 -o root -g root "$model" /opt/agent-transcribe/ggml-small.bin',
        "purge -y -q $build_packages\n",  # exactly what the build tools' install added, never `--autoremove`
    ):
        assert fragment in text, fragment


def test_the_transcription_engine_is_where_the_guest_runs_it() -> None:
    """`agent_guest.transcribe` runs the engine and the model of `ENGINE_DIR`, by the script the image installs."""
    from agent_guest import transcribe  # noqa: PLC0415 - the guest's constants, only for the comparison

    text = INSTALL.read_text(encoding="utf-8")
    assert f"{transcribe.ENGINE_DIR}/whisper-cli" in text
    assert f"{transcribe.ENGINE_DIR}/ggml-small.bin" in text
    script = (IMAGES / "files" / transcribe.SCRIPT.lstrip("/")).read_text(encoding="utf-8")
    assert '"$ENGINE_DIR/whisper-cli" -m "$ENGINE_DIR/ggml-small.bin"' in script
    # the Ogg reader is the guest package's file, installed readable by every account
    assert 'python3 -I "$OGG_READER"' in script
    assert transcribe.OGG_READER == "/opt/agent-guest/agent_guest/ogg.py"
    assert 'cp -R "$BUNDLE/src/agent_guest" /opt/agent-guest/agent_guest' in text
    assert "find /opt/agent-guest/agent_guest -type f -exec chmod 0644 {} +" in text
    # the build tools are removed in the same step that installed them, by name (no `--autoremove`): the installed
    # packages before their install - written once into the cache, before the first try, so a run cut short inside the
    # install diffs against it again - and after it, and the purge of exactly that difference after the build
    start = text.index("# The transcription of Telegram voice messages")
    step = text[start : text.index("command -v opusdec >/dev/null")]
    order = (
        "install -y -q --no-install-recommends opus-tools libgomp1\n",
        "build_before=$CACHE/whisper-packages-before\n",
        'if [ ! -f "$build_before" ]; then\n',
        '  installed_packages >"$build_before.part"\n',
        '  mv -f "$build_before.part" "$build_before"\n',
        "install -y -q --no-install-recommends build-essential cmake\n",
        'LC_ALL=C comm -13 "$build_before" <(installed_packages) >>"$build_list"\n',
        'build_packages=$(LC_ALL=C sort -u "$build_list")\n',
        '--build "$CACHE/whisper.cpp/build"',
        "purge -y -q $build_packages\n",
        "left=$(LC_ALL=C comm -12 <(printf '%s\\n' \"$build_packages\") <(installed_packages))\n",
        '[ -z "$left" ] || die "build packages left in the image: $left"\n',
        'gone=$(LC_ALL=C comm -23 "$build_before" <(installed_packages))\n',
        '[ -z "$gone" ] || die "packages of the image purged with the build tools: $gone"\n',
        'rm -f "$build_list" "$build_before"\n',
        '/opt/agent-transcribe/whisper-cli --help >/dev/null 2>&1 || die "whisper-cli does not run"\n',
    )
    found = [step.index(fragment) for fragment in order]
    assert found == sorted(found)
    # only installed packages count (`ii`), not those that left only their configuration
    assert "dpkg-query -W -f='${db:Status-Abbrev} ${Package}\\n' | awk '$1 == \"ii\" { print $2 }'" in step
    # the comment names the command that runs
    assert "(`dpkg-query -W -f='${db:Status-Abbrev} ${Package}\\n'`, only the lines of status\n# `ii`" in step
    assert "build-essential cmake\n" not in step[step.index("purge -y -q") :]  # no purge by the two names alone
    assert "--autoremove" not in text.replace("`--autoremove`", "")


def test_install_never_starts_the_guest_services() -> None:
    # The build VM keeps the full sudo of the Lima user until it is stopped; clones start the services at boot.
    text = INSTALL.read_text(encoding="utf-8")
    assert "--now agent-guest" not in text
    assert "systemctl start agent-guest" not in text
    assert "systemctl restart agent-guest" not in text


def test_session_mount_options_are_checked() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert "for option in noexec nosuid nodev; do" in text


def test_test_mode_port_is_validated() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert "--test-model-port)" in text
    assert "^[1-9][0-9]{0,4}$" in text
    assert "getent ahostsv4 host.lima.internal" in text


def test_harden_replaces_cloud_inits_sudo_with_the_images_rule_and_installs_the_token() -> None:
    text = HARDEN.read_text(encoding="utf-8")
    # cloud-init's grant is removed before anything else can fail; the image's rule (sudoers.in or, for a staged `on`,
    # sudoers-operator-root.in) takes its place.
    assert text.index('rm -f "$CLOUD_INIT_SUDOERS"') < text.index("lima_user=")
    for fragment in (
        'gpasswd -M "$lima_user" agent-ctl',
        "for group in sudo admin wheel; do",
        'if ! visudo -cqf "$rendered"; then\n  rm -f "$rendered"',
        "SUDOERS_FILE=/etc/sudoers.d/90-agent-guest",
        "TOKEN_FILE=/etc/agent-guest/control-token",
        "^[A-Za-z0-9_-]{43}$",
        'chmod 0600 "$tmp"',
        'mv -f "$tmp" "$TOKEN_FILE"',
        'rm -f "$STAGED"',
    ):
        assert fragment in text, fragment


def test_harden_writes_the_test_mode_grant_only_in_a_test_mode_golden() -> None:
    text = HARDEN.read_text(encoding="utf-8")
    # TEST_MODE is unchanged (ADR-036): its own grant is removed on every boot before any exit path and written only
    # for a TEST_MODE install record; the operator's root (sudoers-operator-root.in) does not depend on it (ADR-465
    # section 6 and its addendum).
    removed = text.index('rm -f "$TEST_SUDOERS_FILE"')
    assert removed < text.index("lima_user=")
    assert text.index('mv -f "$rendered" "$SUDOERS_FILE"') < text.index('python3 -I -c "$TEST_MODE_CHECK"')
    for fragment in (
        "TEST_SUDOERS_FILE=/etc/sudoers.d/91-agent-guest-test",
        "INSTALL_RECORD=/var/lib/agent-golden/install.json",
        'if python3 -I -c "$TEST_MODE_CHECK" "$INSTALL_RECORD" 2>/dev/null; then',
        "printf '%s ALL=(root) NOPASSWD: ALL\\n' \"$lima_user\"",
        'mv -f "$rendered" "$TEST_SUDOERS_FILE"',
    ):
        assert fragment in text, fragment


def test_harden_picks_the_rule_from_the_operator_root_parameter_and_fails_closed() -> None:
    """ADR-465 addendum: the root rule only for a staged `on`; the restricted rule is the default; a full grant of an
    earlier boot goes before anything can fail on a boot that is not `on`."""
    text = HARDEN.read_text(encoding="utf-8")
    for fragment in (
        "SUDOERS_TEMPLATE=/usr/local/lib/agent-guest/sudoers.in\n",
        "OPERATOR_ROOT_TEMPLATE=/usr/local/lib/agent-guest/sudoers-operator-root.in\n",
        "operator_root=off\n"
        'if python3 -I -c "$OPERATOR_ROOT_CHECK" "$STAGED_OPERATOR_ROOT" 2>/dev/null; then\n'
        "  operator_root=on\nfi\n",
        'template=$SUDOERS_TEMPLATE\nif [ "$operator_root" = on ]; then\n  template=$OPERATOR_ROOT_TEMPLATE\nfi\n',
        'sed "s/@LIMA_USER@/$lima_user/g" "$template" >"$rendered"',
        'log "operator root: $operator_root"',
    ):
        assert fragment in text, fragment
    # the parameter is read before the staged directory goes, and before anything can fail
    decided = text.index('if python3 -I -c "$OPERATOR_ROOT_CHECK"')
    assert decided < text.index('rm -rf "$(dirname "$STAGED")"')
    assert decided < text.index("exit 1")
    removed = text.index(
        'if [ "$operator_root" != on ] && [ -e "$SUDOERS_FILE" ] && '
        "grep -Eq 'NOPASSWD:[[:space:]]*ALL[[:space:]]*$' \"$SUDOERS_FILE\"; then\n"
        '  rm -f "$SUDOERS_FILE"'
    )
    assert decided < removed < text.index("lima_user=") < text.index("exit 1")
    # the template is chosen only by the parameter, never by TEST_MODE (ADR-036 keeps its own file)
    assert text.count("template=") == 2
    assert text.index('mv -f "$rendered" "$SUDOERS_FILE"') < text.index('python3 -I -c "$TEST_MODE_CHECK"')


def _check(name: str) -> str:
    line = next(line for line in HARDEN.read_text(encoding="utf-8").splitlines() if line.startswith(f"{name}="))
    return line.split("=", 1)[1].strip("'")


def _test_mode_check() -> str:
    return _check("TEST_MODE_CHECK")


@pytest.mark.parametrize(
    ("staged", "granted"),
    [
        (b"on", True),
        (b"off", False),
        (b"", False),
        (b"On", False),
        (b"ON", False),
        (b"on\n", False),
        (b" on", False),
        (b"yes", False),
        (b"1", False),
        (b"true", False),
        (b"\xff", False),
        (None, False),  # no parameter: a runner that does not hand it over
    ],
)
def test_harden_operator_root_check_grants_only_exactly_on(tmp_path: Path, staged: bytes | None, granted: bool) -> None:
    path = tmp_path / "operator-root"
    if staged is not None:
        path.write_bytes(staged)
    done = subprocess.run(
        [sys.executable, "-I", "-c", _check("OPERATOR_ROOT_CHECK"), str(path)], capture_output=True, check=False
    )
    assert (done.returncode == 0) is granted


def test_harden_operator_root_check_refuses_a_directory(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-I", "-c", _check("OPERATOR_ROOT_CHECK"), str(tmp_path)], capture_output=True, check=False
    )
    assert done.returncode != 0


@pytest.mark.parametrize(
    ("rule", "removed"),
    [
        ("lima ALL=(root) NOPASSWD: ALL\n", True),
        ("lima ALL=(root) NOPASSWD:ALL  \n", True),
        ("lima ALL=(root) NOPASSWD: AGENT_GUEST_RESTART, LIMA_READ\n", False),
    ],
)
def test_harden_recognises_an_earlier_full_grant(tmp_path: Path, rule: str, removed: bool) -> None:
    """The pattern harden.sh removes an earlier boot's operator root with matches the rendered root rule and never the
    restricted one (both rendered from the image's templates in other tests)."""
    path = tmp_path / "90-agent-guest"
    path.write_text(rule, encoding="utf-8")
    done = subprocess.run(
        ["grep", "-Eq", "NOPASSWD:[[:space:]]*ALL[[:space:]]*$", str(path)], capture_output=True, check=False
    )
    assert (done.returncode == 0) is removed
    for name, full in (("sudoers.in", False), ("sudoers-operator-root.in", True)):
        rendered = tmp_path / name
        template = IMAGES / "files" / "usr" / "local" / "lib" / "agent-guest" / name
        rendered.write_text(template.read_text(encoding="utf-8").replace("@LIMA_USER@", "lima"), encoding="utf-8")
        found = subprocess.run(
            ["grep", "-Eq", "NOPASSWD:[[:space:]]*ALL[[:space:]]*$", str(rendered)], capture_output=True, check=False
        )
        assert (found.returncode == 0) is full


@pytest.mark.parametrize(
    ("record", "granted"),
    [
        ('{"test_mode": true, "test_model_port": 9}', True),
        ('{"test_mode": false, "test_model_port": null}', False),
        ('{"test_mode": "true"}', False),
        ("{}", False),
        ("not json", False),
        (None, False),
    ],
)
def test_harden_test_mode_check_grants_only_a_test_mode_record(
    tmp_path: Path, record: str | None, granted: bool
) -> None:
    path = tmp_path / "install.json"
    if record is not None:
        path.write_text(record, encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", "-c", _test_mode_check(), str(path)], capture_output=True, check=False)
    assert (done.returncode == 0) is granted


def test_the_agent_tool_wheels_cover_its_third_party_imports() -> None:
    """The tool in the image (key-model.md KM-37 exception) gets exactly the distributions its imports need, each pinned
    by URL and sha256: the closure of ``agent_platform`` reaches only ``httpx`` and ``cryptography`` outside the
    standard library and the bundled packages, and these with their dependencies are the wheels."""

    def path_of(name: str) -> Path | None:
        base = SRC.joinpath(*name.split("."))
        for candidate in (base / "__init__.py", base.with_suffix(".py")):
            if candidate.is_file():
                return candidate
        return None

    seen: set[str] = set()
    third: set[str] = set()
    todo = ["agent_platform.__main__", "agent_platform.relay", "agent_platform.session"]
    while todo:
        name = todo.pop()
        path = path_of(name)
        if name in seen or path is None:
            continue
        seen.add(name)
        parts = name.split(".")
        todo += [".".join(parts[:index]) for index in range(1, len(parts))]
        for found in imports_of(path):
            top = found.split(".")[0]
            if top in STDLIB:
                continue
            if top.startswith("agent_"):
                todo.append(found)
            else:
                third.add(top)
    assert {name.split(".")[0] for name in seen} == {"agent_platform", "agent_runner", "agent_guest", "agent_cli"}
    assert {name for name in seen if name.startswith("agent_cli")} <= {"agent_cli", "agent_cli.keys"}
    assert third == {"httpx", "cryptography"}
    text = INSTALL.read_text(encoding="utf-8")
    wheels = tool_wheels(text)
    # httpx -> anyio, certifi, httpcore, idna; httpcore -> h11; anyio -> typing_extensions; cryptography -> cffi;
    # cffi -> pycparser
    assert (
        sorted(wheels)
        == wheels
        == sorted(
            {
                "httpx",
                "anyio",
                "certifi",
                "httpcore",
                "idna",
                "h11",
                "typing_extensions",
                "cryptography",
                "cffi",
                "pycparser",
            }
        )
    )
    versions = json.loads((IMAGES / "versions.json").read_text(encoding="utf-8"))
    for name in wheels:
        url, digest = versions[f"tool_wheel_{name}_url"], versions[f"tool_wheel_{name}_sha256"]
        assert url.startswith("https://files.pythonhosted.org/packages/")
        assert url.endswith(".whl")
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert "none-any" in url or "aarch64" in url
