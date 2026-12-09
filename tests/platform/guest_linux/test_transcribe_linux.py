"""The transcription unit of a Telegram voice message under systemd (ADR-835 section 3, ``agent_guest.transcribe``).

The real ``systemd-run`` takes every pinned setting of ``LinuxTranscriber.argv`` (pinned in
``tests/platform/guest/test_transcribe``) and runs a command in that sandbox in place of the transcription script; the
engine itself is not run.
"""

from __future__ import annotations

import shlex
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest

from agent_guest import transcribe
from agent_guest.transcribe import TMP_SIZE_MAX, LinuxTranscriber, TranscribeFailed

from .conftest import TEST_ROOT

pytestmark = pytest.mark.linux

SOCKETS = textwrap.dedent(
    """
    import socket
    for name in ("AF_UNIX", "AF_INET", "AF_INET6"):
        try:
            socket.socket(getattr(socket, name)).close()
        except OSError:
            print(name, "refused")
        else:
            print(name, "allowed")
    """
)
"""Whether the unit may open a socket of each address family."""
PROBE = f'd=$(mktemp -d); findmnt -no FSTYPE,SIZE -T "$d"; umask; id -u; /usr/bin/python3 -I -c {shlex.quote(SOCKETS)}'
"""Reports from inside the unit: the file system of its work directory with its size, its umask, its user ID and the
sockets (`SOCKETS`)."""


def test_the_real_unit_starts_with_every_setting() -> None:
    """The work directory is a file system in RAM of `TMP_SIZE_MAX`, the umask 0077, the user a dynamic one (not
    root), and no socket at all can be opened (`RestrictAddressFamilies=` with the empty list): not even `AF_UNIX`."""
    argv = LinuxTranscriber(script="/bin/sh").argv(f"{transcribe.UNIT_PREFIX}probe")
    done = subprocess.run([*argv, "-c", PROBE], capture_output=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.decode().splitlines()
    fstype, umask, uid = lines[:3]
    assert fstype.split() == ["tmpfs", f"{TMP_SIZE_MAX // 2**20}M"]
    assert umask == "0077"
    assert uid != "0"
    assert lines[3:] == ["AF_UNIX refused", "AF_INET refused", "AF_INET6 refused"]


def test_a_call_whose_wait_runs_out_stops_its_unit() -> None:
    """The call's own wait runs out while the unit still runs (here a script that sleeps, with a wait of 2 s): the
    call is `UNAVAILABLE`, and its unit, stopped by its name (`systemctl stop`), does not outlive it."""
    TEST_ROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    TEST_ROOT.chmod(0o755)
    sleeper = TEST_ROOT / "transcribe-sleeps.sh"
    sleeper.write_text("#!/bin/sh\nexec sleep 300\n")
    sleeper.chmod(0o755)
    units: list[str] = []

    def short(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        units.append(argv[5].removeprefix("--unit="))
        return transcribe.run_capped(argv, **{**kwargs, "timeout": 2.0})

    with pytest.raises(TranscribeFailed) as failed:
        LinuxTranscriber(script=str(sleeper), run_command=short).transcribe(b"OggS")
    assert failed.value.code == transcribe.UNAVAILABLE
    (unit,) = units
    state = subprocess.run(["systemctl", "is-active", f"{unit}.service"], capture_output=True, text=True, check=False)
    assert state.stdout.strip() in ("inactive", "failed", "unknown"), state.stdout
    assert not Path(f"/run/systemd/transient/{unit}.service").exists()
