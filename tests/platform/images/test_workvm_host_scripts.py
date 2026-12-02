"""U-RUN-workvm host scripts: `images/workvm/host-rehearsal.sh` and `egress-check.sh` (13-work-vm.md section 6.4,
KOR-29 operations finding 1). Both need root, pf and the Cloudflare client on a test device; here they are parsed by
`/bin/sh -n` and their text is checked for the rules of the finding: never load the main ruleset or switch pf off, a
timer that survives a lost operator session, no rehearsal on a device with an installation, and the hook check on
the first `anchor` line of the main ruleset."""

from __future__ import annotations

import os
import re
import socket
import subprocess
from pathlib import Path

import pytest

WORKVM = Path(__file__).resolve().parents[3] / "images" / "workvm"
REHEARSAL = WORKVM / "host-rehearsal.sh"
EGRESS = WORKVM / "egress-check.sh"
REBOOT = WORKVM / "after-reboot-check.sh"
PROBE = WORKVM / "continuous-probe.sh"
FIRST_ANCHOR = "grep -n '^anchor ' | head -n 1"
HOOK_CASE = """*:'anchor "com.apple/*"'*)"""


@pytest.mark.parametrize("script", [REHEARSAL, EGRESS, REBOOT, PROBE], ids=["rehearsal", "egress", "reboot", "probe"])
def test_parses_is_executable_and_never_touches_the_main_ruleset(script: Path) -> None:
    assert subprocess.run(["/bin/sh", "-n", str(script)], check=False).returncode == 0
    assert os.access(script, os.X_OK)
    code = "\n".join(
        line for line in script.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )
    assert not re.search(r"pfctl[^\n|;]*-f\s+/etc/pf\.conf", code)
    assert not re.search(r"pfctl[^\n|;]*\s-d\b", code)
    # the rehearsal flushes only through `workvm uninstall`, and its own scratch probe table (a child without rules)
    flushes = re.findall(r"pfctl[^\n|;]*\s-F\b[^\n]*", code)
    assert all("com.apple/zzz.agent-workvm-probe" in line for line in flushes)


@pytest.mark.parametrize("script", [REHEARSAL, EGRESS], ids=["rehearsal", "egress"])
def test_the_hook_is_the_first_anchor_line(script: Path) -> None:
    text = script.read_text(encoding="utf-8")
    assert FIRST_ANCHOR in text
    assert HOOK_CASE in text


def test_rehearsal_timer_survives_a_lost_session_and_uninstalls() -> None:
    text = REHEARSAL.read_text(encoding="utf-8")
    assert "trap '' HUP" in text
    timer = text[text.index('trap "" HUP') :]  # the timer's own shell as well
    assert timer.index('sleep "$1"') < timer.index("workvm uninstall") < timer.index("$((deadline * 60))")
    assert "nohup sh -c" in text


def test_rehearsal_refuses_a_device_with_an_installation() -> None:
    text = REHEARSAL.read_text(encoding="utf-8")
    assert "this device already has a work VM installation" in text
    refusal = text[: text.index("this device already has a work VM installation")]
    assert "/etc/sudoers.d/agent-runner-workvm" in refusal
    assert "/var/agent-workvm" in refusal


def test_rehearsal_refuses_without_arguments_and_root() -> None:
    done = subprocess.run(["/bin/sh", str(REHEARSAL)], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 2
    assert "--runner-account" in done.stderr
    if os.geteuid() == 0:
        pytest.fail("the hermetic suite never runs as root")
    args = ["--runner-account", "nobody", "--site-ip", "192.0.2.1"]
    done = subprocess.run(["/bin/sh", str(REHEARSAL), *args], capture_output=True, text=True, timeout=30, check=False)
    assert (done.returncode, done.stderr) == (2, "host-rehearsal: run as root\n")


def test_egress_check_covers_tcp_udp_and_icmp_to_the_site_network() -> None:
    text = EGRESS.read_text(encoding="utf-8")
    for name in ("lan_udp", "lan_icmp_slot_socket", "vm_lan_icmp", "vm_lan_tcp", "vm_lan_udp"):
        assert f"report {name} " in text
    assert "192.0.2.1" in text  # a documentation address that answers marks faked echo replies


def test_after_reboot_check_is_read_only_and_refuses_without_root() -> None:
    text = REBOOT.read_text(encoding="utf-8")
    for name in ("volume_mounted", "volume_name", "watcher_state", "anchor_first", "hook"):
        assert f"report {name} " in text
    # Lima cannot start with a root-owned _config (HOT-18): the check names the owner and the mode
    assert """[ "$config" = "$account 700" ]""" in text
    assert 'report "lima_config_$account" ' in text
    assert '[ ! -L "$home/lima" ]' in text  # a slot account could point its lima/ at another slot's
    assert 'report watcher_state fail "stale ${age}s"' in text  # an `ok` no running watcher wrote fails (HOT-57)
    assert "after-reboot-check.sh" in REHEARSAL.read_text(encoding="utf-8")
    done = subprocess.run(["/bin/sh", str(REBOOT), "--accounts", "x"], capture_output=True, text=True, check=False)
    assert (done.returncode, done.stderr) == (2, "after-reboot-check: --accounts needs a number\n")
    done = subprocess.run(["/bin/sh", str(REBOOT), "--bogus"], capture_output=True, text=True, check=False)
    assert done.returncode == 2
    if os.geteuid() == 0:
        pytest.fail("the hermetic suite never runs as root")
    done = subprocess.run(["/bin/sh", str(REBOOT)], capture_output=True, text=True, check=False)
    assert (done.returncode, done.stderr) == (2, "after-reboot-check: run as root\n")


def test_rehearsal_sets_the_runner_home_private_and_saves_pf_state_from_stdout_only() -> None:
    text = REHEARSAL.read_text(encoding="utf-8")
    assert 'mkdir -p "$home" && chmod 0700 "$home"' in text  # the runner refuses a readable home, whatever the umask
    assert "umask" not in text  # a global umask would also narrow what `install` creates
    saved = [line for line in text.splitlines() if line.startswith("pfctl ") and '>"$log/before.' in line]
    assert saved
    assert all("2>/dev/null" in line and "2>&1" not in line for line in saved)  # as the comparisons (ALTQ notices)
    assert 'pfctl -sA 2>/dev/null | cmp -s - "$log/before.anchors"' in text


def test_rehearsal_probes_continuously_and_saves_the_state_of_every_hit() -> None:
    text = REHEARSAL.read_text(encoding="utf-8")
    assert '"$probe_script" --port "$port" --site-address "$site_target"' in text  # as the slot account
    assert '--loopback "$lima_gateway"' in text  # with --vm: inside the VM, towards the host's loopback
    assert "phase_file" not in text  # the trace answer decides (warp=off), no marker can lag
    snapshot = text[text.index("snapshot() {") : text.index("watch_hits() {")]
    for saved in (
        "anchor.txt",
        "table.txt",
        "children.txt",
        "main.txt",
        "client.txt",
        "states.txt",
        "info.txt",
        "client-status.txt",
        "watcher.txt",
    ):
        assert saved in snapshot
    assert text.index("stop_prober\n") < text.index('"$runner" workvm uninstall >"$log/uninstall.txt"')
    assert "pf-table-probe.txt" in text  # how pf takes `::` into a table, read back from pf itself


def _listener() -> tuple[socket.socket, int]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(64)
    return server, server.getsockname()[1]


def _probe(*args: str) -> list[str]:
    done = subprocess.run(
        ["/bin/sh", str(PROBE), *args, "--interval", "0.1", "--duration", "2"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def test_continuous_probe_reports_every_reached_target_with_its_time(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    trace.write_text("ip=192.0.2.9\nwarp=off\n")  # left past the client
    server, port = _listener()
    try:
        lines = _probe("--port", str(port), "--trace-url", trace.as_uri())
    finally:
        server.close()
    loopback = [line for line in lines if line.startswith(f"hit loopback 127.0.0.1:{port} t=")]
    internet = [line for line in lines if line.startswith("hit internet warp=off ip=192.0.2.9 t=")]
    assert len(loopback) >= 5  # tried again and again, not once
    assert len(internet) >= 5
    assert re.fullmatch(r"done tries=\d+", lines[-1])
    assert int(lines[-1].split("=")[1]) >= 10


def test_continuous_probe_is_silent_when_the_boundary_holds(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    trace.write_text("ip=192.0.2.9\nwarp=on\n")  # through the client: the intended way out
    server, port = _listener()
    server.close()  # nothing listens: the port is closed
    lines = _probe("--port", str(port), "--site-address", "127.0.0.1", "--trace-url", trace.as_uri())
    assert [line for line in lines if line.startswith("hit ")] == []
    assert lines[-1].startswith("done tries=")


def test_continuous_probe_refuses_bad_arguments() -> None:
    for args, message in (
        ([], "--port needs a number"),
        (["--port", "x"], "--port needs a number"),
        (["--port", "1", "--duration", "0.5"], "--duration needs whole seconds"),
        (["--port"], "--port needs a value"),
        (["--bogus", "1"], "unknown option --bogus"),
    ):
        done = subprocess.run(["/bin/sh", str(PROBE), *args], capture_output=True, text=True, check=False)
        assert (done.returncode, done.stderr) == (2, f"continuous-probe: {message}\n")
