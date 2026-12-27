"""The builder of the golden image in a build VM without KVM (`agent_runner.vm.golden_chroot`,
`images/provision/chroot-build.sh`; ML-05 part 2 step 3): the phases and steps in their order over a fake shell, the
result read and checked, and the script that reuses the golden's provisioning instead of copying it."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import golden
from agent_runner.vm import golden_chroot as chroot

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / chroot.SCRIPT
PROVISION = ROOT / "images" / "provision"
TREE = "/workspace/source"
SHA = "a" * 64
CLOSE_LINE = f'{{"sha256": "{SHA}", "size_bytes": 1610612736}}\n'


class FakeShell:
    """The build VM: records every call and answers the phase `close` and the step `claude`; `raising` names, by a part
    of the step or phase, what the shell raises instead of running it (a timeout, a broken transport)."""

    def __init__(
        self,
        source: golden.Source,
        *,
        failing: str | None = None,
        claude: str | None = None,
        close: str = CLOSE_LINE,
        raising: dict[str, BaseException] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.failing = failing
        self.claude = claude if claude is not None else f"{source.claude_version} (Claude Code)\n"
        self.close = close
        self.raising = {} if raising is None else raising

    def __call__(self, argv: list[str], timeout: float) -> tuple[int, str]:
        assert timeout == golden.INSTALL_TIMEOUT_S
        self.calls.append(argv)
        step = argv[6:] if argv[2] == "run" else argv[2:3]
        for part, error in self.raising.items():
            if part in " ".join(step):
                raise error
        if self.failing is not None and self.failing in " ".join(step):
            return 1, ""
        if argv[2] == "close":
            return 0, "agent-golden-chroot: compressed qcow2\n" + self.close
        if step[:1] == ["/opt/claude/claude"]:
            return 0, self.claude
        return 0, ""

    def phases(self) -> list[str]:
        return [call[2] for call in self.calls]


@pytest.fixture
def source() -> golden.Source:
    return golden.load_source(root=ROOT)


def builder(
    shell: FakeShell, events: list[tuple[str, dict[str, str | int | bool]]] | None = None
) -> chroot.ChrootBuilder:
    found = [] if events is None else events
    return chroot.ChrootBuilder(
        shell=shell, tree=TREE, user="runner", uid=501, announce=lambda name, fields: found.append((name, fields))
    )


def test_a_build_runs_the_phases_and_the_golden_steps_in_order(source: golden.Source) -> None:
    shell = FakeShell(source)
    events: list[tuple[str, dict[str, str | int | bool]]] = []
    made = builder(shell, events)
    found = made.build(source, "/var/tmp/bundle.tar")
    assert [fields["step"] for name, fields in events if name == "image.step"] == list(made.steps)
    assert all(re.fullmatch(r"\d+\.\d{3}", str(fields["seconds"])) for _name, fields in events)
    assert found == chroot.Built(sha256=SHA, size_bytes=1610612736)
    assert shell.phases() == ["open", "put", "run", "run", "run", "run", "run", "run", "close"]
    assert all(call[:2] == ["bash", f"{TREE}/{chroot.SCRIPT}"] for call in shell.calls)
    assert all(call[3:5] == ["--work", chroot.WORK] for call in shell.calls)
    assert shell.calls[0][5:] == ["--user", "runner", "--uid", "501"]
    assert shell.calls[1][5:] == ["/var/tmp/bundle.tar", golden.GUEST_BUNDLE]
    bundle = golden.GUEST_BUNDLE_DIR
    steps = [call[6:] for call in shell.calls[2:-1]]
    assert steps == [
        ["sh", "-c", golden.UNPACK_SCRIPT, "sh", bundle, golden.GUEST_BUNDLE],
        ["bash", f"{bundle}/images/provision/10-slim.sh"],
        ["env", f"AGENT_GOLDEN_CIDATA={chroot.CIDATA}", "bash", f"{bundle}/images/provision/install.sh"],
        ["sh", "-c", golden.CONTRACTS_SCRIPT, "sh", f"{bundle}/contracts", f"{golden.GUEST_ROOT}/contracts"],
        ["/opt/claude/claude", "--version"],
        ["sh", "-c", golden.SEAL_SCRIPT, "sh", golden.TOKEN_FILE, bundle],
    ]
    assert all(call[5] == "--" for call in shell.calls[2:-1])
    assert list(made.steps) == ["open", "put", "bundle", "slim", "install", "contracts", "claude", "seal", "close"]
    # the check of automatic updates asks `systemctl is-active`, which a chroot answers for every unit: a booted guest's
    assert not [call for call in shell.calls if f"{bundle}/{golden.NO_AUTO_UPDATES_CHECK}" in call]
    assert chroot.describe(made, found) == {"image": {"sha256": SHA, "size_bytes": 1610612736}, "steps": made.steps}


@pytest.mark.parametrize("failing", ["open", "put", "10-slim.sh", "install.sh", "--version", "close"])
def test_a_failed_phase_removes_the_build_and_names_its_step(source: golden.Source, failing: str) -> None:
    shell = FakeShell(source, failing=failing)
    events: list[tuple[str, dict[str, str | int | bool]]] = []
    with pytest.raises(RunnerError) as raised:
        builder(shell, events).build(source, "/var/tmp/bundle.tar")
    assert raised.value.code == "golden_chroot_failed"
    assert ("image.failed", {"step": raised.value.name}) in events
    assert shell.phases()[-1] == "abort"
    assert shell.phases().count("abort") == 1


def test_another_claude_than_the_pin_fails_the_build(source: golden.Source) -> None:
    shell = FakeShell(source, claude="0.0.1 (Claude Code)\n")
    events: list[tuple[str, dict[str, str | int | bool]]] = []
    with pytest.raises(RunnerError) as raised:
        builder(shell, events).build(source, "/var/tmp/bundle.tar")
    assert (raised.value.code, raised.value.name) == ("golden_chroot_failed", "claude_version")
    assert events[-1] == ("image.failed", {"step": "claude_version"})
    assert shell.phases()[-2:] == ["run", "abort"]


def test_the_builder_bounds_the_image_it_reports(source: golden.Source) -> None:
    shell = FakeShell(source)
    small = chroot.ChrootBuilder(shell=shell, tree=TREE, user="runner", uid=501, max_bytes=1610612735)
    with pytest.raises(RunnerError) as raised:
        small.build(source, "/var/tmp/bundle.tar")
    assert (raised.value.code, raised.value.name) == ("golden_chroot_failed", "close")
    assert shell.phases()[-2:] == ["close", "abort"]


def test_a_shell_that_cannot_run_fails_the_phase(source: golden.Source) -> None:
    calls: list[list[str]] = []

    def broken(argv: list[str], timeout: float) -> tuple[int, str]:
        calls.append(argv)
        raise OSError("gone")

    with pytest.raises(RunnerError) as raised:
        chroot.ChrootBuilder(shell=broken, tree=TREE, user="runner", uid=501).build(source, "/var/tmp/bundle.tar")
    assert raised.value.name == "open"
    assert [call[2] for call in calls] == ["open", "abort"]


class TransportError(Exception):
    """A shell whose connection to the build VM broke."""


TIMEOUT = subprocess.TimeoutExpired(["bash", "chroot-build.sh"], golden.INSTALL_TIMEOUT_S)
NESTED = "[" * 100000 + "]" * 100000 + "\n"
"""A `close` line nested deeper than the JSON decoder recurses: `json.loads` raises `RecursionError`, not a `ValueError`
(review of #3376)."""


@pytest.mark.parametrize(
    ("close", "bound"),
    [
        (f'{{"sha256": "{"A" * 64}", "size_bytes": 1610612736}}\n', chroot.MAX_IMAGE_BYTES),
        (CLOSE_LINE, 1610612735),
        (NESTED, chroot.MAX_IMAGE_BYTES),
    ],
    ids=["digest out of form", "image above the bound", "nested too deep"],
)
def test_a_close_result_out_of_form_is_announced_failed_not_done(source: golden.Source, close: str, bound: int) -> None:
    shell = FakeShell(source, close=close)
    events: list[tuple[str, dict[str, str | int | bool]]] = []
    made = chroot.ChrootBuilder(
        shell=shell, tree=TREE, user="runner", uid=501, max_bytes=bound, announce=lambda n, f: events.append((n, f))
    )
    with pytest.raises(RunnerError) as raised:
        made.build(source, "/var/tmp/bundle.tar")
    assert (raised.value.code, raised.value.name) == ("golden_chroot_failed", "close")
    assert events[-1] == ("image.failed", {"step": "close"})
    assert "close" not in made.steps
    assert shell.phases()[-2:] == ["close", "abort"]


@pytest.mark.parametrize("error", [TIMEOUT, TransportError("reset")], ids=["timeout", "transport"])
def test_a_shell_that_times_out_or_breaks_fails_its_phase(source: golden.Source, error: Exception) -> None:
    shell = FakeShell(source, raising={"install.sh": error})
    events: list[tuple[str, dict[str, str | int | bool]]] = []
    with pytest.raises(RunnerError) as raised:
        builder(shell, events).build(source, "/var/tmp/bundle.tar")
    assert (raised.value.code, raised.value.name) == ("golden_chroot_failed", "install")
    assert events[-1] == ("image.failed", {"step": "install"})
    assert shell.phases()[-1] == "abort"


def test_a_timeout_of_the_clean_up_keeps_the_error_of_the_failed_phase(source: golden.Source) -> None:
    shell = FakeShell(source, failing="10-slim.sh", raising={"abort": TIMEOUT})
    with pytest.raises(RunnerError) as raised:
        builder(shell).build(source, "/var/tmp/bundle.tar")
    assert (raised.value.code, raised.value.name) == ("golden_chroot_failed", "slim")
    assert shell.phases()[-1] == "abort"


def test_discard_after_a_build_removes_it_and_never_raises_an_error(source: golden.Source) -> None:
    shell = FakeShell(source)
    made = builder(shell)
    made.build(source, "/var/tmp/bundle.tar")
    made.discard()
    assert shell.phases()[-2:] == ["close", "abort"]
    shell.raising["abort"] = TIMEOUT
    made.discard()
    assert shell.phases()[-1] == "abort"
    shell.raising["abort"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        made.discard()


@pytest.mark.parametrize(
    ("user", "uid"),
    [
        ("Runner", 501),
        ("", 501),
        ("a" * 33, 501),
        ("runner", 0),
        ("runner", 65534),
        ("runner", True),
    ],
)
def test_a_default_user_out_of_form_is_refused(user: str, uid: int) -> None:
    with pytest.raises(RunnerError) as raised:
        chroot.ChrootBuilder(shell=lambda argv, timeout: (0, ""), tree=TREE, user=user, uid=uid)
    assert (raised.value.code, raised.value.name) == ("usage", "user")


def test_the_last_line_names_the_image() -> None:
    assert chroot.built("log\n" + CLOSE_LINE) == chroot.Built(sha256=SHA, size_bytes=1610612736)
    assert chroot.built(CLOSE_LINE).report() == {"event": "built", "sha256": SHA, "size_bytes": 1610612736}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json\n",
        '["a"]\n',
        f'{{"sha256": "{SHA}"}}\n',
        f'{{"sha256": "{SHA}", "size_bytes": 1, "more": 1}}\n',
        f'{{"sha256": "{"A" * 64}", "size_bytes": 1}}\n',
        f'{{"sha256": "{SHA}", "size_bytes": 0}}\n',
        f'{{"sha256": "{SHA}", "size_bytes": true}}\n',
        f'{{"sha256": "{SHA}", "size_bytes": 68719476737}}\n',
        NESTED,
    ],
)
def test_a_result_out_of_form_fails_the_close(text: str) -> None:
    with pytest.raises(RunnerError) as raised:
        chroot.built(text)
    assert (raised.value.code, raised.value.name) == ("golden_chroot_failed", "close")


def test_a_smaller_bound_refuses_a_larger_image() -> None:
    with pytest.raises(RunnerError):
        chroot.built(CLOSE_LINE, 1610612735)
    assert chroot.built(CLOSE_LINE, 1610612736).size_bytes == 1610612736


def test_the_copied_image_is_checked_against_the_named_one(tmp_path: Path) -> None:
    image = tmp_path / "golden.qcow2"
    data = os.urandom(3 * chroot.HASH_CHUNK_BYTES + 17)
    image.write_bytes(data)
    named = chroot.Built(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    chroot.verify(image, named)
    for wrong in (chroot.Built(sha256=SHA, size_bytes=len(data)), chroot.Built(named.sha256, len(data) + 1)):
        with pytest.raises(RunnerError) as raised:
            chroot.verify(image, wrong)
        assert raised.value.name == "image"


def test_the_script_is_lint_free_strict_bash() -> None:
    """As `tests/platform/images/test_provisioning.py` lints the provisioning: shellcheck at style, else bash -n."""
    shellcheck = shutil.which("shellcheck")
    argv = ["bash", "-n"] if shellcheck is None else [shellcheck, "--severity=style"]
    done = subprocess.run([*argv, str(SCRIPT)], check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/bin/bash"
    assert "set -euo pipefail" in lines


def test_the_script_copies_no_step_of_the_golden_provisioning() -> None:
    """One source of truth: the script runs `10-slim.sh` and `install.sh` from the bundle and holds no line of theirs,
    but the conventions of every provisioning script (the root check, the reader of a pin, the wait for the dpkg
    lock)."""
    own = {line.strip() for line in SCRIPT.read_text(encoding="utf-8").splitlines()}
    conventions = {
        '[ "$(id -u)" -eq 0 ] || die "must run as root"',
        "version() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "
        '"$IMAGES/versions.json" "$1"; }',
        "apt-get -o DPkg::Lock::Timeout=300 update -q",
    }
    for name in ("10-slim.sh", "install.sh"):
        theirs = {line.strip() for line in (PROVISION / name).read_text(encoding="utf-8").splitlines()}
        shared = {line for line in own & theirs if len(line) > 24 and not line.startswith("#")}
        assert shared <= conventions, (name, shared)


def test_the_script_reads_the_pins_and_the_disk_of_the_template() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "url=$(version ubuntu_image_url)" in text
    assert "sha=$(version ubuntu_image_digest)" in text
    assert """disk=$(sed -n 's/^disk: *\\([1-9][0-9]*\\)GiB$/\\1/p' "$IMAGES/golden.yaml")""" in text
    assert 'qemu-img convert -c -f raw -O qcow2 "$WORK/disk.raw"' in text
    assert f"CIDATA={chroot.CIDATA}\n" in text
    assert "CIDATA=${AGENT_GOLDEN_CIDATA:-/mnt/lima-cidata}" in (PROVISION / "install.sh").read_text(encoding="utf-8")


def test_the_installer_starts_no_service_it_cannot_start_in_a_chroot() -> None:
    """`systemctl --now` needs a running service manager, which a chroot lacks: the installer enables and then
    restarts, which loads the firewall in a VM as before and is a no-op in the chroot of a build VM."""
    text = (PROVISION / "install.sh").read_text(encoding="utf-8")
    assert not [line for line in text.splitlines() if line.startswith("systemctl ") and "--now" in line]
    assert "systemctl enable nftables.service\nsystemctl restart nftables.service\n" in text


def script(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), *argv], check=False, capture_output=True, text=True)


def test_the_builders_work_directory_has_the_scripts_form() -> None:
    assert re.fullmatch(r"/(var/)?tmp/agent-golden[A-Za-z0-9_-]*", chroot.WORK)
    assert '[[ "$WORK" =~ ^/(var/)?tmp/agent-golden[A-Za-z0-9_-]*$ ]]' in SCRIPT.read_text(encoding="utf-8")


OWN_WORK = "/tmp/agent-golden-test-refused"
USER = ["--user", "runner", "--uid", "501"]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        ([], "usage: chroot-build.sh"),
        (["open", "--work"], "--work needs a value"),
        (["open", *USER], "--work must be"),
        (["abort", "--work", "/var"], "--work must be"),
        (["abort", "--work", "/tmp/agent-golden/../../etc"], "--work must be"),
        (["abort", "--work", "/home/agent-golden"], "--work must be"),
        (["open", "--work", OWN_WORK, "--user", "Root", "--uid", "501"], "--user must be a user name"),
        (["open", "--work", OWN_WORK, "--user", "runner", "--uid", "0501"], "--uid must be a user ID"),
        (["open", "--work", OWN_WORK, "--user", "runner", "--uid", "65534"], "--uid must be a user ID"),
        (["open", "--work", OWN_WORK, *USER, "more"], "open takes no further argument"),
        (["put", "--work", OWN_WORK, "/etc/hostname"], "put needs a file and its place"),
        (["put", "--work", OWN_WORK, "/etc/hostname", "/tmp/.."], "put places a file in /tmp of the root"),
        (["put", "--work", OWN_WORK, "/etc/hostname", "/etc/hostname"], "put places a file in /tmp of the root"),
        (["put", "--work", OWN_WORK, "/etc/hostname", "/tmp/a/b"], "put places a file in /tmp of the root"),
        (["run", "--work", OWN_WORK, "--"], "run needs a command"),
        (["close", "--work", OWN_WORK, "more"], "close takes no further argument"),
        (["abort", "--work", OWN_WORK, "more"], "abort takes no further argument"),
        (["build", "--work", OWN_WORK], "unknown phase build"),
    ],
)
def test_the_script_refuses_arguments_out_of_form_before_anything(argv: list[str], message: str) -> None:
    done = script(*argv)
    assert done.returncode == 1
    assert message in done.stderr
    assert not Path(OWN_WORK).exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal of a user other than root")
def test_the_script_refuses_to_run_without_root() -> None:
    done = script("open", "--work", OWN_WORK, *USER)
    assert done.returncode == 1
    assert "must run as root" in done.stderr
    assert not Path(OWN_WORK).exists()


@pytest.fixture
def own_work() -> Iterator[Path]:
    work = Path(OWN_WORK)
    assert not work.exists()
    work.mkdir(mode=0o700)
    try:
        yield work
    finally:
        subprocess.run(["umount", "-R", str(work / "root")], check=False, capture_output=True)
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.geteuid() != 0, reason="the guards of a build, as root")
def test_abort_removes_no_directory_open_did_not_make(own_work: Path) -> None:
    (own_work / "kept").write_text("x", encoding="utf-8")
    done = script("abort", "--work", OWN_WORK)
    assert done.returncode == 1
    assert "is no work directory of a build" in done.stderr
    assert (own_work / "kept").exists()
    assert script("abort", "--work", OWN_WORK + "-absent").returncode == 0


@pytest.mark.skipif(os.geteuid() != 0, reason="the guards of a build, as root")
def test_put_writes_through_no_link_and_abort_removes_the_marked_build(own_work: Path, tmp_path: Path) -> None:
    (own_work / "agent-golden-chroot").touch()
    root = own_work / "root"
    root.mkdir()
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", str(root)], check=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "tmp").symlink_to(outside)
    bundle = tmp_path / "bundle.tar"
    bundle.write_text("bundle", encoding="utf-8")
    done = script("put", "--work", OWN_WORK, str(bundle), "/tmp/agent-golden.tar")
    assert done.returncode == 1
    assert "put writes through no link" in done.stderr
    assert not list(outside.iterdir())
    (root / "tmp").unlink()
    (root / "tmp").mkdir()
    (root / "tmp" / "agent-golden.tar").symlink_to(outside / "written")
    again = script("put", "--work", OWN_WORK, str(bundle), "/tmp/agent-golden.tar")
    assert "put writes through no link" in again.stderr
    assert not list(outside.iterdir())
    (root / "tmp" / "agent-golden.tar").unlink()
    assert "put copies a regular file" in script("put", "--work", OWN_WORK, str(tmp_path), "/tmp/x").stderr
    assert script("put", "--work", OWN_WORK, str(bundle), "/tmp/agent-golden.tar").returncode == 0
    assert (root / "tmp" / "agent-golden.tar").read_text(encoding="utf-8") == "bundle"
    assert script("abort", "--work", OWN_WORK).returncode == 0
    assert not own_work.exists()
    assert bundle.exists()
