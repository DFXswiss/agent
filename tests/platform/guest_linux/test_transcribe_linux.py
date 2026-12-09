"""The transcription unit of a Telegram voice message under systemd (ADR-835 section 3, ``agent_guest.transcribe``).

The real ``systemd-run`` takes every pinned setting of ``LinuxTranscriber.argv`` (pinned in
``tests/platform/guest/test_transcribe``) and runs a command in that sandbox in place of the transcription script; the
engine itself is not run.
"""

from __future__ import annotations

import shlex
import subprocess
import textwrap

import pytest

from agent_guest.transcribe import TMP_SIZE_MAX, LinuxTranscriber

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
    argv = LinuxTranscriber(script="/bin/sh").argv()
    done = subprocess.run([*argv, "-c", PROBE], capture_output=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.decode().splitlines()
    fstype, umask, uid = lines[:3]
    assert fstype.split() == ["tmpfs", f"{TMP_SIZE_MAX // 2**20}M"]
    assert umask == "0077"
    assert uid != "0"
    assert lines[3:] == ["AF_UNIX refused", "AF_INET refused", "AF_INET6 refused"]
