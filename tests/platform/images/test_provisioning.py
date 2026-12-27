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

from agent_guest import config as guest_config
from agent_runner.vm import golden as golden_build
from agent_runner.workvm import image as workvm_image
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
    # the further agent programs (ADR-1027): `install_runtime KEY ...` reads `KEY` and its four archive pins
    for part in ("tarball_url", "tarball_sha256", "tarball_member", "tarball_member_size"):
        assert f'$(version "${{key}}_{part}")' in text
    runtimes = re.findall(r"^install_runtime ([a-z]+) ", text, re.MULTILINE)
    assert runtimes == ["codex", "agy"]
    used |= {f"{key}{suffix}" for key in runtimes for suffix in ("", "_tarball_url", "_tarball_sha256")}
    used |= {f"{key}_tarball_member{suffix}" for key in runtimes for suffix in ("", "_size")}
    # `buildkit_image` is the builder of an image build in a CI VM (ADR-865, `agent_runner.ci.build`), not provisioned
    # the pins only the work image reads (`workvm/provision.sh`, checked by test_image_tag against SOURCE_PINS)
    work_image_only = set(workvm_image.SOURCE_PINS) - used
    assert used == set(versions) - {"ubuntu_image_url", "ubuntu_image_digest", "buildkit_image"} - work_image_only
    for value in versions.values():
        assert value not in text


def test_every_download_is_verified_before_use() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    # Claude Code (2), Node, every wheel of the agent tool, py-spy, the further agent programs' runtimes, the
    # transcription engine's source and model, and the wheels of the guest agent's boot key (the agent tool's pins,
    # verified again)
    assert text.count("$(fetch ") == 9
    assert 'sha256sum -c --status || die "sha256 mismatch for $url"' in text
    assert len(re.findall(r"^\s*curl ", text, re.MULTILINE)) == 1  # only inside fetch()


def test_install_places_the_specified_artefacts() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    for fragment in (
        "install -y -q --no-install-recommends tmux nftables acl ",
        "npm install --global --prefix",
        "--offline",
        'install -m 0755 -o root -g root "$binary" /opt/claude/claude',
        # the further agent programs of ADR-1027, each pinned, root-owned, probed and recorded by `install_runtime`
        'install_runtime codex /opt/codex codex "codex-cli " app-server\n',
        'install_runtime agy /opt/agy agy "" acp\n',
        'rm -f "$dir/$binary" "$dir/install.json"',
        'install -m 0755 -o root -g root "$rt_stage/$binary" "$dir/$binary"',
        '[ "$(HOME=/nonexistent "$dir/$binary" --version)" = "${line}${rt_version}" ]',
        'HOME=/nonexistent "$dir/$binary" $subcommand --help',
        'chmod 0644 "$dir/install.json"',
        'cp -R "$BUNDLE/src/agent_guest" /opt/agent-guest/agent_guest',
        "find /opt/agent-guest/agent_guest -type d -exec chmod 0755 {} +",
        "find /opt/agent-guest/agent_guest -type f -exec chmod 0644 {} +",
        '"$IMAGES/mcp.json" /opt/agent-guest/mcp.json',
        '"$IMAGES/harness/RULES.md" /opt/agent-guest/harness/RULES.md',
        # the reference of the rules (ADR-2944): none of an earlier image stays, all of this one is root's
        "rm -rf /opt/agent-guest/harness/topics /opt/agent-guest/harness/operations",
        '-m 0644 -o root -g root "$IMAGES"/harness/topics/*.md /opt/agent-guest/harness/topics/',
        '-m 0644 -o root -g root "$IMAGES"/harness/operations/*.md /opt/agent-guest/harness/operations/',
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
    # a monitor's check runs as a dynamic user of its own per run (ADR-940 section 3): no shared account
    assert "agent-monitor" not in text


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


FAKE_DPKG = """#!/bin/bash
# the fake package database: one installed package per line of $STATE
[ "$1 $2" = "-W -f=\\${db:Status-Abbrev} \\${Package}\\n" ] || exit 9
sed 's/^/ii /' "$STATE"
printf 'rc only-its-configuration\\n'
"""
"""`dpkg-query` of the fake package database: every package of `$STATE` installed (`ii`), and one that left only its
configuration (`rc`), which counts as not installed."""
FAKE_APT = """#!/bin/bash
# apt-get -o DPkg::Lock::Timeout=300 install|purge -y -q [--no-install-recommends] <packages>
shift 2
action=$1
shift 3
[ "$1" != "--no-install-recommends" ] || shift
echo "$action $*" >>"$CALLS"
case "$action" in
install)
  if [ "$*" = "build-essential cmake" ]; then
    printf '%s\\n' $ADDS >>"$STATE"
    [ -z "${CUT:-}" ] || { rm -f "$CUT"; exit 100; }
  fi
  printf '%s\\n' "$@" >>"$STATE"
  ;;
purge)
  for package in "$@" $ALSO_PURGED; do
    [ "$package" = "${KEEPS:-}" ] || sed -i "/^$package\\$/d" "$STATE"
  done
  ;;
esac
LC_ALL=C sort -u -o "$STATE" "$STATE"
"""
"""`apt-get` of the fake package database: the install of the build tools adds `$ADDS` and the two named packages (once
`$CUT` names a file: only `$ADDS`, then it fails, as an install cut short), a purge removes the packages it names and
`$ALSO_PURGED` (a purge that takes more), all but `$KEEPS` (a purge that leaves one); each call is written to
`$CALLS`."""
BEFORE = ["base-files", "libc6", "python3"]
"""The packages of the image before the step."""
BUILD = ["binutils", "cpp", "g++", "gcc", "make"]
"""What the build tools' install adds besides `build-essential` and `cmake`."""


def _purge_step(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """Run the step of `install.sh` from its install of the decoder to its last check against the fake package database
    (`FAKE_DPKG`, `FAKE_APT`; the downloads, the build and `install` are no-ops): its result, the installed packages
    after it and the purges it asked for."""
    text = INSTALL.read_text(encoding="utf-8")
    start = text.index("whisper_version=$(version whisper_cpp)")
    step = text[start : text.index("/opt/agent-transcribe/whisper-cli --help")]
    bin_dir, cache = tmp_path / "bin", tmp_path / "cache"
    bin_dir.mkdir(exist_ok=True)
    cache.mkdir(exist_ok=True)
    fakes = {"dpkg-query": FAKE_DPKG, "apt-get": FAKE_APT}
    fakes.update(dict.fromkeys(("apt-mark", "cmake", "install", "tar"), "#!/bin/bash\nexit 0\n"))
    for name, body in fakes.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    state = tmp_path / "state"
    if not state.exists():
        state.write_text("".join(f"{package}\n" for package in BEFORE))
    prelude = 'set -euo pipefail\ndie() { echo "$*" >&2; exit 1; }\nlog() { :; }\nversion() { echo "$1"; }\n'
    prelude += 'fetch() { echo "$CACHE/$3"; }\n'
    done = subprocess.run(
        ["bash", "-c", prelude + step],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "CACHE": str(cache),
            "STATE": str(state),
            "CALLS": str(tmp_path / "calls"),
            "ADDS": " ".join(BUILD),
            **env,
        },
    )
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    return done, state.read_text(encoding="utf-8").split(), [call for call in calls if call.startswith("purge ")]


def test_the_purge_takes_exactly_what_the_build_tools_install_added(tmp_path: Path) -> None:
    """Against a fake package database: the step purges by name exactly the packages the build tools' install added
    (not the decoder and `libgomp1`, installed before it, not a package of the image), leaves the image's packages and
    the decoder, and keeps no list in the cache."""
    done, after, purges = _purge_step(tmp_path)
    assert done.returncode == 0, done.stderr
    assert after == sorted([*BEFORE, "libgomp1", "opus-tools"])
    assert purges == [f"purge {' '.join(sorted([*BUILD, 'build-essential', 'cmake']))}"]
    assert list((tmp_path / "cache").iterdir()) == []


def test_a_run_cut_short_inside_the_build_tools_install_is_purged_by_the_next_run(tmp_path: Path) -> None:
    """The first try of the build tools' install is cut short after it added some packages: the list before it stays in
    the cache, so the next run diffs against it and purges what both tries added."""
    cut = tmp_path / "cut"
    cut.write_text("once")
    first, after_first, _ = _purge_step(tmp_path, CUT=str(cut))
    assert first.returncode != 0
    assert set(BUILD) <= set(after_first)
    assert (tmp_path / "cache" / "whisper-packages-before").read_text(encoding="utf-8").split() == sorted(
        [*BEFORE, "libgomp1", "opus-tools"]
    )
    second, after, _ = _purge_step(tmp_path)
    assert second.returncode == 0, second.stderr
    assert after == sorted([*BEFORE, "libgomp1", "opus-tools"])


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"KEEPS": "make"}, "build packages left in the image: make"),
        ({"ALSO_PURGED": "python3"}, "packages of the image purged with the build tools: python3"),
    ],
    ids=["one_left", "one_taken"],
)
def test_the_step_fails_when_the_purge_leaves_one_or_takes_one_of_the_image(
    tmp_path: Path, env: dict[str, str], message: str
) -> None:
    """A purge that leaves a build package, or that takes a package the image had before the build tools' install,
    fails the build with the package's name."""
    done, _after, _purges = _purge_step(tmp_path, **env)
    assert done.returncode == 1
    assert done.stderr.strip().splitlines()[-1] == message


def test_runtime_archive_extraction_accepts_only_the_exact_regular_member() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    for fragment in (
        'rt_member_size=$(version "${key}_tarball_member_size")',
        'python3 -I - "$rt_archive" "$rt_member" "$rt_member_size" "$rt_stage/$binary"',
        "expected_size = int(expected_size_text)",
        "members = archive.getmembers()",
        "len(members) != 1",
        "members[0].name != expected_name",
        "not members[0].isreg()",
        "member.size != expected_size",
        "source = archive.extractfile(member)",
        'open(target, "xb")',
        "output.tell() != expected_size",
    ):
        assert fragment in text, fragment
    assert "256 * 1024 * 1024" not in text
    runtime_block = text.split("install_runtime() {", 1)[1].split('log "users and groups"', 1)[0]
    assert "tar -x" not in runtime_block
    assert "extractall" not in runtime_block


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


# The import names of a tool wheel that are not the wheel's name (cffi ships its C backend as a module of its own).
WHEEL_MODULES = {"cffi": ("cffi", "_cffi_backend")}
# Put before the golden's own import check: the interpreter finds only what `/opt/agent-orch/lib` holds in the image -
# the standard library, the copied tree (argv[1]) and the modules of the tool's wheels (argv[2]) - and nothing of the
# test environment's other distributions (psycopg, fastapi, ...) or of the source tree.
GOLDEN_ONLY = """
import importlib.abc, importlib.machinery, sys
LIB, WHEELS = sys.argv[1], frozenset(sys.argv[2].split(","))
TREE = frozenset({"agent_platform", "agent_runner", "agent_guest", "agent_cli"})


class GoldenOnly(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top in TREE:
            found = importlib.machinery.PathFinder.find_spec(name, [LIB] if path is None else path)
            if found is None:
                raise ModuleNotFoundError(f"No module named {name!r} in the golden's tree", name=name)
            return found
        # `_sysconfigdata_<abiflags>_<platform>_<multiarch>` is the standard library's own build configuration
        # (`sysconfig` imports it, e.g. for `zoneinfo`'s TZPATH); its name depends on the platform, so it is missing
        # from `sys.stdlib_module_names`, yet every CPython ships it in its standard library
        if top in sys.stdlib_module_names or top.startswith("_sysconfigdata") or top in WHEELS:
            return None
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)


sys.meta_path.insert(0, GoldenOnly())
"""


def test_the_agent_tool_loads_from_the_golden_tree_with_its_wheels_only(tmp_path: Path) -> None:
    """The golden's own import check of the agent tool (install.sh step `agent tool`, which ends the build with `the
    agent tool does not load as agent-orch`), run on the tree the build copies to `/opt/agent-orch/lib` - the bundle's
    members (`golden._bundle_members`) of the parts install.sh copies - with nothing importable beyond the standard
    library and the tool's wheels. The static closure above cannot see a module the tree lacks or a distribution the
    test environment has; this runs the imports themselves (the release of 2026-12-14 failed on `psycopg`)."""
    text = INSTALL.read_text(encoding="utf-8")
    found = re.search(r"^for part in ([a-z_ ]+); do$", text, re.MULTILINE)
    assert found is not None
    parts = found.group(1).split()
    assert parts == ["agent_platform", "agent_runner", "agent_guest"]
    copied = " ".join(f'"$BUNDLE/{name}"' for name in golden_build.TOOL_FILES)
    assert f'install -m 0644 {copied} "$tool_dir.part/lib/agent_cli/"' in text
    lib = tmp_path / "lib"
    for name, path in golden_build._bundle_members(golden_build.load_source(root=IMAGES.parent)):
        top = name.split("/")
        if top[0] == "src" and (top[1] in parts or name in golden_build.TOOL_FILES):
            (lib / name[4:]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, lib / name[4:])
    start = text.index("runuser -u agent-orch -- /usr/bin/python3 -I -c \"$(cat <<'PY'\n")
    check = text[text.index("\n", start) + 1 : text.index("\nPY\n", start)]
    assert 'sys.path.insert(0, "/opt/agent-orch/lib")' in check
    check = check.replace('"/opt/agent-orch/lib"', "LIB")
    wheels = [module for wheel in tool_wheels(text) for module in WHEEL_MODULES.get(wheel, (wheel,))]
    done = subprocess.run(
        [sys.executable, "-I", "-c", GOLDEN_ONLY + check, str(lib), ",".join(wheels)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_the_guest_agents_cryptography_is_the_pinned_wheel_for_the_control_process_alone() -> None:
    """ADR-538 section 3 (step P3), key-model.md KM-37: the boot key's library is the ``cryptography`` wheel the agent
    tool already pins, with its dependencies and nothing else, unpacked into a tree only root - the control process -
    reaches; the build proves that the key is made with exactly that copy and that no other account reaches it."""
    text = INSTALL.read_text(encoding="utf-8")
    start = text.index('log "guest cryptography"')
    block = text[start : text.index('log "managed settings"', start)]
    found = re.search(r'^GUEST_WHEELS="([a-z0-9_ ]+)"$', block, re.MULTILINE)
    assert found is not None
    wheels = found.group(1).split()
    # cryptography -> cffi -> pycparser; no wheel of its own: the pins are the agent tool's
    assert wheels == ["cffi", "cryptography", "pycparser"]
    assert set(wheels) < set(tool_wheels(text))
    assert (
        'fetch "$(version "tool_wheel_${wheel}_url")" "$(version "tool_wheel_${wheel}_sha256")" "$wheel.whl"' in block
    )
    # the only third-party import of the guest package is the one these wheels provide
    third = {
        name.split(".")[0]
        for path in sorted((SRC / "agent_guest").rglob("*.py"))
        for name in imports_of(path)
        if name.split(".")[0] not in STDLIB and not name.startswith("agent_")
    }
    assert third == {"cryptography"}
    # root's tree, closed for group and others, at the path the guest's configuration names
    assert "crypto_dir=/opt/agent-guest/crypto\n" in block
    assert 'install -d -m 0700 -o root -g root "$crypto_dir.part"' in block
    assert 'chown -R root:root "$crypto_dir.part"' in block
    assert 'chmod -R go-rwx "$crypto_dir.part"' in block
    assert block.index('chmod -R go-rwx "$crypto_dir.part"') < block.index('mv "$crypto_dir.part" "$crypto_dir"')
    assert guest_config.DEFAULTS["CRYPTO_LIB"] == "/opt/agent-guest/crypto"
    # the build's own proof: made as the control process starts, with that copy, and closed to the other accounts
    assert "(cd /opt/agent-guest && /usr/bin/python3 -E -s -c" in block
    assert 'key = bootkey.create("/opt/agent-guest/crypto")' in block
    assert 'assert cryptography.__file__.startswith("/opt/agent-guest/crypto/")' in block
    assert 'die "the guest agent cannot make its boot key"' in block
    assert "for account in platform agent-orch nobody; do" in block
    assert 'die "$account can reach $crypto_dir"' in block
    # the control process is the root service that runs from /opt/agent-guest; the API process is another account
    units = IMAGES / "files" / "etc" / "systemd" / "system"
    control = (units / "agent-guest-control.service").read_text(encoding="utf-8")
    assert "User=root\n" in control
    assert "WorkingDirectory=/opt/agent-guest\n" in control
    assert "User=platform\n" in (units / "agent-guest-api.service").read_text(encoding="utf-8")
