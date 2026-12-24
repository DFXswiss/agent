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
import time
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
    # the rehearsal flushes only through `workvm uninstall`, its own scratch probe table (a child without rules) and
    # the scratch anchor of `cut_listing`, which no ruleset refers to
    flushes = re.findall(r"pfctl[^\n|;]*\s-F\b[^\n]*", code)
    assert all("com.apple/zzz.agent-workvm-probe" in line or '-a "$scratch"' in line for line in flushes)


BUSY = "pfctl: DIOCGETRULE: Resource busy"


def _cut_listing(pfctl: str, reads: int) -> str:
    """A script that runs `cut_listing` of the rehearsal with `pfctl` as the body of a stand-in; `$1` is the log
    directory, where `calls` keeps the arguments of every call."""
    text = REHEARSAL.read_text(encoding="utf-8")
    start = text.index("cut_listing() {")
    function = text[start : text.index("\n}\n", start) + 3]
    return f"""set -u
log=$1
turn=0
report() {{ echo "$1 $2 $3"; }}
pfctl() {{
  echo "$*" >>"$log/calls"
  case "$*" in *-sr*) ;; *) return 0 ;; esac
{pfctl}
}}
{function}
cut_listing {reads}
"""


@pytest.mark.parametrize(
    ("listed", "error", "result", "detail"),
    [
        (120, BUSY, "pass", "20 of 40 listings cut, each with the expected error, exit codes: 0"),
        (0, "pfctl: DIOCGETRULES: Device busy", "pass", "20 of 40 listings cut, each with the expected error"),
        (120, "", "fail", "20 of 20 cut listings without the expected error"),
        (120, "pfctl: DIOCGETRULE: Invalid argument", "fail", "20 of 20 cut listings without the expected error"),
        (300, "", "fail", "no listing cut in 50 reads, nothing proven"),
    ],
)
def test_rehearsal_checks_how_pfctl_reports_a_cut_listing(
    tmp_path: Path, listed: int, error: str, result: str, detail: str
) -> None:
    """`cut_listing` with a pfctl that cuts every second listing after `listed` rules, as a load does. The runner
    recognises a cut only by the error text: a short listing without it fails, and so does a run without any cut."""
    script = _cut_listing(
        f"""  echo "No ALTQ support in kernel" >&2
  if [ ! -e "$log/first" ]; then : >"$log/first"; cat "$log/cut-rules.txt"; return 0; fi
  turn=$((turn + 1))
  if [ $((turn % 2)) = 1 ]; then cat "$log/cut-rules.txt"; return 0; fi
  head -n {listed} "$log/cut-rules.txt"
  [ -z "{error}" ] || echo "{error}" >&2""",
        reads=50,
    )
    done = subprocess.run(
        ["/bin/sh", "-c", script, "rehearsal", str(tmp_path)], capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout.startswith(f"cut_listing {result} {detail}")
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert all("-a agent-workvm-cut-probe " in call for call in calls)  # never the main ruleset nor a child of Apple's
    assert calls[-1] == "-q -a agent-workvm-cut-probe -F all"  # nothing is left behind, and no load comes after it


def test_rehearsal_fails_when_the_scratch_anchor_was_not_loaded(tmp_path: Path) -> None:
    done = subprocess.run(
        ["/bin/sh", "-c", _cut_listing("  return 0", reads=50), "rehearsal", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, "cut_listing fail scratch anchor not loaded\n", "")


def test_the_loads_end_with_a_rehearsal_that_dies(tmp_path: Path) -> None:
    """Nothing may keep loading pf rules on the device once the rehearsal is gone, also when it was killed."""
    script = _cut_listing('  cat "$log/cut-rules.txt"', reads=1_000_000)
    calls = tmp_path / "calls"
    rehearsal = subprocess.Popen(["/bin/sh", "-c", script, "rehearsal", str(tmp_path)], stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 30
    try:
        while not calls.exists() or calls.read_text(encoding="utf-8").count(" -f ") < 5:
            assert time.monotonic() < deadline, "no loads"
            time.sleep(0.01)
        rehearsal.kill()
        rehearsal.wait(timeout=30)
        size = -1
        while size != calls.stat().st_size:  # a running loop writes thousands of lines in this time
            assert time.monotonic() < deadline, "the loads go on without the rehearsal"
            size = calls.stat().st_size
            time.sleep(0.5)
    finally:
        (tmp_path / "cut-stop").touch()  # ends the loop also when the test failed
        rehearsal.kill()
        rehearsal.wait(timeout=30)


def test_rehearsal_provokes_the_cut_before_it_saves_the_anchors() -> None:
    text = REHEARSAL.read_text(encoding="utf-8")
    assert text.index("\ncut_listing 3000\n") < text.index('pfctl -sA >"$log/before.anchors"')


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
