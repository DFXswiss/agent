"""The transcription unit of a Telegram voice message under systemd (ADR-835 section 3, ``agent_guest.transcribe``).

The real ``systemd-run`` takes every pinned setting of ``LinuxTranscriber.argv`` (pinned in
``tests/platform/guest/test_transcribe``) and runs a command in that sandbox in place of the transcription script; the
engine itself is not run. The image's script runs with the real decoder of the image (``opusdec``, and ``opusenc`` of
the same package for its input), also inside the real unit, whose view of the file system is checked from inside:
none of the guest's files that every account may read.
"""

from __future__ import annotations

import contextlib
import os
import re
import resource
import shlex
import shutil
import signal
import subprocess
import textwrap
import uuid
import wave
from pathlib import Path
from typing import Any

import pytest

from agent_guest import ogg as ogg_module
from agent_guest import transcribe
from agent_guest.transcribe import TMP_SIZE_MAX, LinuxTranscriber, TranscribeFailed

from .conftest import SRC, TEST_ROOT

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
PROBE = (
    'd=$(mktemp -d); echo "fs $(findmnt -no FSTYPE,SIZE -T "$d")"; echo "umask $(umask)"; echo "uid $(id -u)";'
    ' echo "oom $(cat /proc/self/oom_score_adj)"; cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup);'
    ' for file in memory.max memory.swap.max pids.max cpu.max; do echo "$file $(cat "$cg/$file")"; done;'
    ' echo "fsize $(ulimit -f)"; echo "net $(ls /sys/class/net)";'
    f" /usr/bin/python3 -I -c {shlex.quote(SOCKETS)}"
)
"""Reports from inside the unit, one line each with its name first: the file system of its work directory with its
size, its umask, its user ID, its `oom_score_adj`, the bounds of its own control group (memory, swap, tasks, CPU), the
file size bound of its shell (`ulimit -f`, in blocks of 512 bytes in `/bin/sh`), its network interfaces and the sockets
(`SOCKETS`)."""


def _reader() -> str:
    """A copy of the Ogg reader outside `/root` and `/home` (which `ProtectHome` hides), readable by every account: the
    unit binds the reader as required (`LinuxTranscriber.visible`), so a unit of these tests needs one that exists."""
    directory = TEST_ROOT / "transcribe-reader"
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    for path in (TEST_ROOT, directory):
        path.chmod(0o755)
    reader = directory / "ogg.py"
    shutil.copy(ogg_module.__file__, reader)
    reader.chmod(0o644)
    return str(reader)


def _shell() -> LinuxTranscriber:
    """The transcriber whose unit runs `/bin/sh` in place of the script, with every pinned setting."""
    return LinuxTranscriber(script="/bin/sh", ogg_reader=_reader())


def test_the_real_unit_starts_with_every_setting() -> None:
    """The work directory is a file system in RAM of `TMP_SIZE_MAX`, the umask 0077, the user a dynamic one (not
    root), the out-of-memory killer's score raised by `OOM_SCORE_ADJUST` (ended before the guest's processes), the
    control group bounds memory to `MEMORY_MAX` without swap, the tasks to `TASKS_MAX` and the CPU to
    `CPU_MAX_PERCENT`, a file to `FILE_SIZE_MAX`, the only network interface is the unit's own loopback
    (`PrivateNetwork=yes`), and no socket at all can be opened (`RestrictAddressFamilies=` with the empty list): not
    even `AF_UNIX`."""
    transcribe.empty_root(transcribe.ROOT_DIR)
    argv = _shell().argv(f"{transcribe.UNIT_PREFIX}probe")
    done = subprocess.run([*argv, "-c", PROBE], capture_output=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.decode().splitlines()
    found = dict(line.split(" ", 1) for line in lines[:10])
    assert found["fs"].split() == ["tmpfs", f"{TMP_SIZE_MAX // 2**20}M"]
    assert found["umask"] == "0077"
    assert found["uid"] != "0"
    assert int(found["oom"]) == transcribe.OOM_SCORE_ADJUST > 0
    assert int(found["memory.max"]) == transcribe.MEMORY_MAX
    assert found["memory.swap.max"] == "0"
    assert int(found["pids.max"]) == transcribe.TASKS_MAX
    assert found["cpu.max"] == f"{transcribe.CPU_MAX_PERCENT * 1000} 100000"
    assert int(found["fsize"]) * 512 == transcribe.FILE_SIZE_MAX
    assert found["net"] == "lo"
    assert lines[10:] == ["AF_UNIX refused", "AF_INET refused", "AF_INET6 refused"]


GUEST_FILES = ("/etc/passwd", "/etc/hostname", "/var/lib/dpkg/status", "/usr/share/common-licenses/GPL-3")
"""Files of every Ubuntu 24.04 system that every account may read, outside the unit's bound paths."""
READ_ONLY = ("/", "/etc", "/var", "/usr/bin", "/usr/lib")
"""The directories of the unit that it cannot write: its root, `/etc`, `/var` and the bound system."""
VIEW = (
    'echo "root $(ls -A / | tr "\\n" " ")"; echo "usr $(ls -A /usr | tr "\\n" " ")";'
    f' for path in {" ".join(GUEST_FILES)} "$SECRET"; do'
    '   if cat "$path" >/dev/null 2>&1; then echo "$path readable"; else echo "$path hidden"; fi; done;'
    f" for path in {' '.join(READ_ONLY)}; do"
    '   (echo x >"${path%/}/written") 2>/dev/null && echo "$path writable" || echo "$path read-only"; done;'
    f' echo "run $(findmnt -no FSTYPE -T {transcribe.PRIVATE_RUN}) $(stat -c %a {transcribe.PRIVATE_RUN})";'
    f' (echo x >"{transcribe.PRIVATE_RUN}/$MARK") 2>/dev/null && echo "run writable" || echo "run read-only";'
    f' [ -e {Path(transcribe.ROOT_DIR).parent} ] && echo "run the guest\'s" || echo "run its own";'
    " for path in /tmp /var/tmp; do"
    '   (echo x >"$path/written") 2>/dev/null && echo "$path writable" || echo "$path read-only";'
    '   if [ -e "$path" ]; then echo "$path $(findmnt -no TARGET,FSTYPE,OPTIONS -T "$path") $(ls -A "$path" | wc -l)";'
    '   else echo "$path absent"; fi;'
    " done"
)
"""Reports from inside the unit what it sees of the file system: the entries of its root and of `/usr`, whether it can
read the guest's files that every account may read (`GUEST_FILES` and `SECRET`, a world-readable file of the test),
whether it can write its root, `/etc`, `/var` and the bound system (`READ_ONLY`), the file system and mode of its
`/run` (`PRIVATE_RUN`), whether it can write a file `MARK` there and whether that `/run` holds the guest's
(`ROOT_DIR`'s parent is in the guest's `/run`), and whether it can write its `/tmp` and `/var/tmp`, with the mount that
holds each (its target, file system and mount options) and the number of its entries, or `absent` (`InaccessiblePaths`
over the `PrivateTmp` that `DynamicUser` forces, so no private directory on the guest's disk is mounted, and
`transcribe.EMPTY_TMP` over both: an empty, read-only `tmpfs` of the unit's own that runs nothing)."""
TMP_MOUNT_POINTS = ("var/tmp", "tmp")
"""The mount points of `/tmp` and `/var/tmp` in the unit's root directory (`ROOT_DIR`), deepest first: a fresh root
has none (the guest makes it in its `/run` after each boot), a root that a unit of before used holds both, as systemd
leaves the empty mount points of its mounts there. Whether the guest's `/run` is `noexec` (Ubuntu's initramfs mounts
it so, systemd itself does not) must change nothing in the unit."""


@pytest.mark.parametrize("mount_points", [False, True], ids=["fresh_root", "left_mount_points"])
def test_the_real_unit_sees_none_of_the_guest_s_files(mount_points: bool) -> None:
    """The unit's root is empty but for its API file systems and the bound paths (`RootDirectory`,
    `BindReadOnlyPaths`; systemd leaves the empty mount points of the bound paths in it, names without content): a
    file of the guest that every account may read - `/etc/passwd`, the package list under `/var`, a file of
    `/usr/share`, a world-readable file of the test - cannot be read; the same files outside the unit can be read. The
    unit writes nothing in its root, `/etc`, `/var` or the bound system; what it can write is its own: the `/run` of
    `MountAPIVFS` (`PRIVATE_RUN`), a file system in RAM of mode 1777 without the guest's `/run` in it, whose file does
    not reach the guest's `/run`, besides its work directory. Its `/tmp` and `/var/tmp` (the `PrivateTmp` that
    `DynamicUser` forces, on the guest's disk without a total size) are made inaccessible (`InaccessiblePaths`), and
    the unit cannot write either: in a fresh root as where their mount points are left in the root
    (`TMP_MOUNT_POINTS`), each is an empty, read-only, `noexec` `tmpfs` mounted there for the unit
    (`transcribe.EMPTY_TMP`), not a directory of its root, whose mount flags follow the guest's `/run`."""
    TEST_ROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    TEST_ROOT.chmod(0o755)
    secret = TEST_ROOT / "world-readable.txt"
    secret.write_text("not for the transcription\n")
    secret.chmod(0o644)
    mark = f"agent-transcribe-test-{uuid.uuid4().hex}"
    transcribe.empty_root(transcribe.ROOT_DIR)
    root = Path(transcribe.ROOT_DIR)
    try:
        for name in TMP_MOUNT_POINTS:
            if mount_points:
                (root / name).mkdir(mode=0o755, parents=True, exist_ok=True)
            else:
                with contextlib.suppress(FileNotFoundError):
                    (root / name).rmdir()
        argv = _shell().argv(f"{transcribe.UNIT_PREFIX}view")
        done = subprocess.run(
            [*argv[:6], f"--setenv=SECRET={secret}", f"--setenv=MARK={mark}", *argv[6:], "-c", VIEW],
            capture_output=True, timeout=60, check=False,
        )  # fmt: skip
    finally:
        for name in TMP_MOUNT_POINTS:
            with contextlib.suppress(FileNotFoundError):
                (root / name).rmdir()
    assert done.returncode == 0, done.stderr
    lines = done.stdout.decode().splitlines()
    assert set(lines[0].split()[1:]) <= {"root", "bin", "lib", "lib64", "usr", "dev", "proc", "sys", "run", "tmp",
                                         "var", "etc", "opt", "home"}  # fmt: skip
    assert "tmp" in lines[0].split()[1:]
    assert set(lines[1].split()[1:]) <= {"bin", "lib", "lib64", "local"}
    assert lines[2:-4] == [
        *(f"{path} hidden" for path in GUEST_FILES),
        f"{secret} hidden",
        *(f"{path} read-only" for path in READ_ONLY),
        "run tmpfs 1777",
        "run writable",
        "run its own",
    ]
    assert lines[-4::2] == ["/tmp read-only", "/var/tmp read-only"]
    for path, mount in (("/tmp", lines[-3]), ("/var/tmp", lines[-1])):
        name, target, fstype, options, entries = mount.split()
        assert (name, target, fstype, entries) == (path, path, "tmpfs", "0"), mount
        assert {"ro", "noexec", "nosuid", "nodev"} <= set(options.split(",")), mount
    assert Path(transcribe.ROOT_DIR).parent.is_dir()  # the guest's `/run` holds it, the unit's does not
    assert not (Path(transcribe.PRIVATE_RUN) / mark).exists()
    outside = subprocess.run(["cat", *GUEST_FILES, str(secret)], capture_output=True, timeout=60, check=False)
    assert outside.returncode == 0, outside.stderr


TOOLS = ("bash", "mktemp", "rm", "cat", "python3", "opusdec", "grep")
"""Every program the image's script runs: its interpreter and each command of it (a test keeps the list whole)."""


def _links(path: str) -> list[str]:
    """Every name `path` passes through up to the file it names, `path` itself first."""
    found = [path]
    while os.path.islink(found[-1]):
        target = os.readlink(found[-1])
        found.append(os.path.normpath(os.path.join(os.path.dirname(found[-1]), target)))
    return found


def test_the_script_s_tools_resolve_without_etc_alternatives() -> None:
    """The unit sees no `/etc`, so a program of `/usr/bin` that is a link through `/etc/alternatives` does not run in
    it (`transcribe.SYSTEM_PATHS`): each of the script's programs resolves without one, and every command of the script
    is one of them. `awk`, such a link on Ubuntu 24.04, is not found in the real unit."""
    script = (SRC.parent / "images/files/usr/local/lib/agent-transcribe/transcribe.sh").read_text(encoding="utf-8")
    assert script.startswith("#!/bin/bash\n")
    for tool in TOOLS:
        names = _links(f"/usr/bin/{tool}")
        assert os.path.isfile(names[-1]), names
        assert not any(name.startswith("/etc/") for name in names), names
    assert all(re.search(rf"\b{tool}\b", script) for tool in TOOLS)
    called = set(re.findall(r"(?:^\s*|\$\(|\|\| |&& )([a-z][a-z0-9-]*)\b(?!=)", script, re.MULTILINE))
    assert called - set(TOOLS) <= {"readonly", "failed", "engine_failed", "decoder_failed", "exit", "trap", "set"}
    assert any(name.startswith("/etc/alternatives/") for name in _links("/usr/bin/awk"))
    transcribe.empty_root(transcribe.ROOT_DIR)
    argv = _shell().argv(f"{transcribe.UNIT_PREFIX}alternatives")
    done = subprocess.run([*argv, "-c", "awk 'BEGIN { exit 0 }'"], capture_output=True, timeout=60, check=False)
    assert done.returncode == 127, done.stderr


ENGINE = (
    "#!/bin/sh\nfor last; do :; done\n"
    "exec python3 -I -c \"import sys, wave; w = wave.open(sys.argv[1]); print('spoken', w.getnchannels(),"
    ' w.getframerate())" "$last"\n'
)
"""The engine's double: reports the channels and the rate of the WAV the script hands it (its last argument)."""


def _file_size_bound() -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (transcribe.FILE_SIZE_MAX, transcribe.FILE_SIZE_MAX))


def test_the_real_decoder_mixes_a_multichannel_voice_message_of_ten_minutes_down_to_two_channels(
    tmp_path: Path,
) -> None:
    """A 6-channel Opus stream of `MAX_SECONDS` (channel mapping family 1, encoded by the real `opusenc`): the image's
    script decodes it with the real `opusdec --force-stereo` to a WAV of two channels at 16 kHz within the unit's
    `LimitFSIZE` (`FILE_SIZE_MAX`, set here as the unit sets it) and hands it to the engine. Without `--force-stereo`
    the same stream decodes to six channels, 115.2 MB, and the decoder is ended by `SIGXFSZ` at the bound."""
    seconds, channels = transcribe.MAX_SECONDS, 6
    source, audio = tmp_path / "six.wav", tmp_path / "six.opus"
    with wave.open(str(source), "wb") as found:
        found.setnchannels(channels)
        found.setsampwidth(2)
        found.setframerate(16000)
        found.writeframes(b"\0\0" * channels * 16000 * seconds)
    subprocess.run(["opusenc", "--quiet", str(source), str(audio)], check=True, timeout=600)
    source.unlink()
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "whisper-cli").write_text(ENGINE)
    (engine / "whisper-cli").chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    env = {
        **transcribe.SYSTEM_ENV,
        "MAX_SECONDS": str(seconds),
        "THREADS": "2",
        "ENGINE_DIR": str(engine),
        "OGG_READER": str(ogg_module.__file__),
        "TMPDIR": str(work),
    }
    script = SRC.parent / "images/files/usr/local/lib/agent-transcribe/transcribe.sh"
    done = subprocess.run(
        ["bash", str(script)], input=audio.read_bytes(), capture_output=True, env=env, timeout=600,
        preexec_fn=_file_size_bound, check=False,
    )  # fmt: skip
    assert (done.returncode, done.stdout.decode().split()) == (0, ["spoken", "2", "16000"]), done.stderr
    unmixed = subprocess.run(
        ["opusdec", "--quiet", "--rate", "16000", str(audio), str(work / "unmixed.wav")],
        capture_output=True, timeout=600, preexec_fn=_file_size_bound, check=False,
    )  # fmt: skip
    assert unmixed.returncode == -signal.SIGXFSZ
    assert (work / "unmixed.wav").stat().st_size == transcribe.FILE_SIZE_MAX


def test_the_image_s_script_transcribes_in_the_real_unit_with_the_real_decoder(tmp_path: Path) -> None:
    """The whole path in the restricted unit: copies of the image's script, the Ogg reader and the engine's double
    (outside `/root`, which `ProtectHome` hides) are the only files of the guest the unit sees besides the system; the
    script reads the length with `python3`, decodes with the real `opusdec` into its work directory in RAM and hands
    the WAV of two channels at 16 kHz to the engine, whose answer is the transcript. A file the engine reads besides its
    own is not there."""
    TEST_ROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    TEST_ROOT.chmod(0o755)
    image = TEST_ROOT / "transcribe-image"
    shutil.rmtree(image, ignore_errors=True)
    (image / "engine").mkdir(parents=True)
    for directory in (image, image / "engine"):
        directory.chmod(0o755)
    script = image / "transcribe.sh"
    shutil.copy(SRC.parent / "images/files/usr/local/lib/agent-transcribe/transcribe.sh", script)
    script.chmod(0o755)
    reader = image / "ogg.py"
    shutil.copy(ogg_module.__file__, reader)
    reader.chmod(0o644)
    engine = image / "engine" / "whisper-cli"
    engine.write_text(ENGINE.replace("#!/bin/sh\n", "#!/bin/sh\ncat /etc/passwd >/dev/null 2>&1 && exit 1\n", 1))
    engine.chmod(0o755)
    source, audio = tmp_path / "voice.wav", tmp_path / "voice.opus"
    with wave.open(str(source), "wb") as found:
        found.setnchannels(1)
        found.setsampwidth(2)
        found.setframerate(48000)
        found.writeframes(b"\0\0" * 48000 * 3)
    subprocess.run(["opusenc", "--quiet", str(source), str(audio)], check=True, timeout=120)
    transcriber = LinuxTranscriber(script=str(script), engine_dir=str(image / "engine"), ogg_reader=str(reader))
    assert transcriber.transcribe(audio.read_bytes()) == "spoken 2 16000"


NAMESPACE_FAILED = 226
"""What `systemd-run --wait` exits for a unit that did not start because a required bound path is missing (systemd's
`EXIT_NAMESPACE`; the guest's unit tests answer it as a failed call)."""


def test_a_missing_ogg_reader_is_a_failed_call_not_a_verdict_on_the_audio(tmp_path: Path) -> None:
    """The Ogg reader is bound as required (`LinuxTranscriber.visible`): without it the real unit does not start, and
    the call fails (`UNAVAILABLE`, the voice message is handed over again). Bound as optional (`-`), as before, the same
    unit runs the image's script without its reader, which answers `EXIT_NO_TRANSCRIPT` - a final verdict on audio
    that was never read."""
    TEST_ROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    TEST_ROOT.chmod(0o755)
    image = TEST_ROOT / "transcribe-no-reader"
    shutil.rmtree(image, ignore_errors=True)
    try:
        image.mkdir(mode=0o755)
        image.chmod(0o755)
        script = image / "transcribe.sh"
        shutil.copy(SRC.parent / "images/files/usr/local/lib/agent-transcribe/transcribe.sh", script)
        script.chmod(0o755)
        missing = str(image / "ogg.py")
        transcriber = LinuxTranscriber(script=str(script), engine_dir=str(image / "engine"), ogg_reader=missing)
        source, audio = tmp_path / "voice.wav", tmp_path / "voice.opus"
        with wave.open(str(source), "wb") as found:
            found.setnchannels(1)
            found.setsampwidth(2)
            found.setframerate(48000)
            found.writeframes(b"\0\0" * 48000)
        subprocess.run(["opusenc", "--quiet", str(source), str(audio)], check=True, timeout=120)
        with pytest.raises(TranscribeFailed) as failed:
            transcriber.transcribe(audio.read_bytes())
        assert failed.value.code == transcribe.UNAVAILABLE
        transcribe.empty_root(transcribe.ROOT_DIR)
        argv = transcriber.argv(f"{transcribe.UNIT_PREFIX}no-reader")
        required = subprocess.run(argv, input=audio.read_bytes(), capture_output=True, timeout=60, check=False)
        # systemd's own status of a unit whose mount namespace cannot be set up (226, `EXIT_NAMESPACE`), which
        # systemd-run passes on: none of the script's codes
        assert (required.returncode, required.stdout) == (NAMESPACE_FAILED, b""), required
        optional = [word.replace(f" {missing}", f" -{missing}") for word in argv]
        assert optional != argv
        done = subprocess.run(optional, input=audio.read_bytes(), capture_output=True, timeout=60, check=False)
        assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    finally:
        shutil.rmtree(image, ignore_errors=True)


def _family_255(family_1: bytes) -> bytes:
    """The stream `family_1` with its channel mapping family set to 255 (discrete channels; the mapping table has the
    same layout) and the first page's CRC computed again: the encoder of the image's package writes no such stream."""
    data = bytearray(family_1)
    segments = data[26]
    head = 27 + segments
    assert data[head : head + 8] == b"OpusHead"
    assert data[head + 18] == 1
    data[head + 18] = 255
    end = head + sum(data[27:head])
    data[22:26] = bytes(4)
    data[22:26] = ogg_module.crc(bytes(data[:end])).to_bytes(4, "little")
    return bytes(data)


def test_the_real_decoder_refuses_a_stream_of_discrete_channels(tmp_path: Path) -> None:
    """A stream of channel mapping family 255 is refused by the real `opusdec`, with `--force-stereo` as without: the
    image's script answers `EXIT_NO_TRANSCRIPT` (the audio has no transcript), the engine never runs."""
    source, audio = tmp_path / "six.wav", tmp_path / "six.opus"
    with wave.open(str(source), "wb") as found:
        found.setnchannels(6)
        found.setsampwidth(2)
        found.setframerate(16000)
        found.writeframes(b"\0\0" * 6 * 16000 * 3)
    subprocess.run(["opusenc", "--quiet", str(source), str(audio)], check=True, timeout=120)
    discrete = _family_255(audio.read_bytes())
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "whisper-cli").write_text('#!/bin/sh\ntouch "$0.ran"\necho spoken\n')
    (engine / "whisper-cli").chmod(0o755)
    env = {
        **transcribe.SYSTEM_ENV,
        "MAX_SECONDS": str(transcribe.MAX_SECONDS),
        "THREADS": "2",
        "ENGINE_DIR": str(engine),
        "OGG_READER": str(ogg_module.__file__),
        "TMPDIR": str(tmp_path),
    }
    script = SRC.parent / "images/files/usr/local/lib/agent-transcribe/transcribe.sh"
    done = subprocess.run(["bash", str(script)], input=discrete, capture_output=True, env=env, timeout=120, check=False)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    assert not (engine / "whisper-cli.ran").exists()


def _state(unit: str) -> str:
    found = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, check=False)
    return found.stdout.strip()


def test_a_leftover_unit_is_stopped_before_the_next_transcription() -> None:
    """A unit of a former transcription that still runs - as one that a hung `systemd-run` or bus started only after
    its call's stop, here a unit of that name that sleeps - is stopped before the next transcription's unit starts
    (`stop_leftovers`), and that transcription runs; a unit of another name stays."""
    TEST_ROOT.mkdir(mode=0o755, parents=True, exist_ok=True)
    TEST_ROOT.chmod(0o755)
    speaker = TEST_ROOT / "transcribe-speaks.sh"
    speaker.write_text("#!/bin/sh\ncat >/dev/null\necho ' spoken words'\n")
    speaker.chmod(0o755)
    leftover, other = f"{transcribe.UNIT_PREFIX}leftover.service", "agent-test-not-a-transcription.service"
    try:
        for unit in (leftover, other):
            started = subprocess.run(
                ["systemd-run", "--quiet", "--collect", f"--unit={unit}", "sleep", "300"], timeout=60, check=False
            )
            assert started.returncode == 0
            assert _state(unit) == "active"
        assert LinuxTranscriber(script=str(speaker), ogg_reader=_reader()).transcribe(b"OggS") == "spoken words"
        assert _state(leftover) in ("inactive", "failed", "unknown")
        assert _state(other) == "active"
    finally:
        subprocess.run(["systemctl", "stop", leftover, other], timeout=60, check=False)


def test_a_call_whose_wait_runs_out_stops_its_unit() -> None:
    """The call's own wait runs out while the unit still runs (here a script that sleeps, with a wait of 2 s): the
    call is `UNAVAILABLE`, and its unit, which already runs, is stopped by its name (`systemctl stop`)."""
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
        LinuxTranscriber(script=str(sleeper), run_command=short, ogg_reader=_reader()).transcribe(b"OggS")
    assert failed.value.code == transcribe.UNAVAILABLE
    (unit,) = units
    state = subprocess.run(["systemctl", "is-active", f"{unit}.service"], capture_output=True, text=True, check=False)
    assert state.stdout.strip() in ("inactive", "failed", "unknown"), state.stdout
    assert not Path(f"/run/systemd/transient/{unit}.service").exists()
