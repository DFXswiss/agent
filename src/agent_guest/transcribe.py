"""The transcription of a Telegram voice message (ADR-835 section 3, decision D-835-1 of the coordinator, 2026-12-09: an
offline open-source engine in the golden image, run by the guest).

The engine is whisper.cpp (MIT) with the multilingual Whisper model `small` (MIT), installed by
`images/provision/install.sh` into `ENGINE_DIR`; `images/files/usr/local/lib/agent-transcribe/transcribe.sh` reads the
length from the Ogg data (`agent_guest.ogg`, `OGG_READER`: the valid last page) and refuses audio longer than
`MAX_SECONDS` before anything is decoded (exit `EXIT_TOO_LONG`), decodes it with `opusdec` (opus-tools, BSD) to 16 kHz
WAV of two channels (`--force-stereo`: a family-1 stream, up to 8 channels, is mixed down to two; a family-255 stream is
refused by the decoder, no transcript), checks the decoded length again and prints the transcript. Nothing of it
reaches a network, a third party or a log.

`LinuxTranscriber.transcribe(audio)` runs that script as a transient systemd unit with its own dynamic user (never
root, never `agent-orch`, whose state directory holds the agent's keys), no network and no socket family at all, a
private work directory in RAM of `TMP_SIZE_MAX` (`TMP_DIR`, `TemporaryFileSystem`), no devices and no shared IPC, an
empty root of its own (`ROOT_DIR`) in which it sees, read-only, only the system's programs and libraries
(`SYSTEM_PATHS`), the script, the engine and the Ogg reader (`LinuxTranscriber.visible`) - no other file of the guest,
also none that every account may read -, a read-only system in which the unit writes only its work directory in RAM
and its own `/run` (`PRIVATE_RUN`), both private to the unit, counted to `MEMORY_MAX` and gone with it (the private
`/tmp` and `/var/tmp` that `DynamicUser` forces, `PrivateTmp`, are made inaccessible, `InaccessiblePaths`, so the unit
cannot fill the guest's disk through them: `TMP_DIR`), the system call set of a service for
the native architecture only, no capabilities, no other processes visible, no kernel tunables, modules, logs, clock,
host name or control groups to change, no namespaces, no realtime scheduling, a locked personality, files only for
its own user (`UMask=0077`), at most `TASKS_MAX` tasks and files of at most `FILE_SIZE_MAX`, no core dump and no swap
(either would put the audio on a disk; with the work directory in RAM the audio and its WAV never reach one),
`CPU_MAX_PERCENT` and `MEMORY_MAX` (a child the kernel ends for memory fails the script, `EXIT_KILLED`, not the unit:
`OOMPolicy=continue`; in a VM short of memory the kernel ends the unit's processes before the guest's services and
sessions, `OOM_SCORE_ADJUST`), ended after `TIMEOUT_SECONDS` (`RuntimeMaxSec`, killed `STOP_SECONDS` later at the
latest; the whole call, with the stop of the leftovers before it and the stop of its own unit after a wait that ran
out, takes at most `GRACE_SECONDS` more: `LinuxTranscriber.transcribe`). The audio goes in on stdin and the
transcript comes back on stdout, of which at most `MAX_OUTPUT_BYTES` are kept (`run_capped`, the rest is read and
dropped); neither is written to a log.

Two kinds of failure are told apart. This audio has no transcript - the script's own `EXIT_NO_TRANSCRIPT` (the Ogg
reader, the decoder, the WAV reader or the engine failed on it, or the engine printed nothing), output without a spoken
line,
or the unit ran its whole `TIMEOUT_SECONDS` (`RuntimeMaxSec` ended it; final, as the same audio would run out of time
again) - is `TranscribeFailed(UNTRANSCRIBABLE)`, and audio longer than the bound `TranscribeFailed(VOICE_TOO_LONG)`:
the voice message is answered and settled. The call failed - `systemd-run` could not be run (`OSError`, another
`SubprocessError`), the call's own wait ran out - its bound of `TIMEOUT_SECONDS` + `GRACE_SECONDS` counts from before
the stop of the leftovers (below), and the unit's call gets what is left of it less `STOP_SECONDS`, kept for the stop of
its own unit (`subprocess.TimeoutExpired`:
systemd-run or the bus hung, since the unit itself is ended after `TIMEOUT_SECONDS` and stopped within `STOP_SECONDS`;
a unit that already runs is stopped by its name - `UNIT_PREFIX` and a random part, `systemctl stop`, `stop_unit` -;
one that a hung systemd-run or bus starts only after that stop is the stated residual risk below), a child of the
script was killed (`EXIT_KILLED`: the out-of-memory killer, also one of the whole VM), the image is broken (a child
could not be run, or the engine could not load its model: `EXIT_UNAVAILABLE`), the unit did not start or ended
with any other status (`systemd-run` exits 1 itself when it cannot start the unit) - is
`TranscribeFailed(UNAVAILABLE)`: nothing about the audio is known, so the guest answers `unavailable` and the runner
hands the voice message over again later. Residual risk, stated: whether the unit ran its whole time is measured over
the whole call, from before `systemd-run` starts the unit (the unit's own start is not reported with `--quiet`), so a
unit that failed for another reason after a start so slow that both together took `TIMEOUT_SECONDS` is taken as ran
out - `UNTRANSCRIBABLE` (the person is asked to send it again or write) instead of a later hand-over.

Before each transcription, and once when the control process starts (`agent_guest.orchestrator`), every unit of a
former transcription that still runs is stopped (`LinuxTranscriber.stop_leftovers`, `LEFTOVERS`): one that a hung
systemd-run or bus started only after its call's stop, or one a former control process left. That stop counts to the
call's bound and is waited for at most `LEFTOVER_STOP_SECONDS` (systemd goes on with a stop that takes longer, at most
the leftover's own `TimeoutStopSec`, beside the new unit); the unit's call gets what is left, still more than the
unit's own end, so a stop that hangs never costs the guest's bound or a final answer. The guest runs one
transcription at a time and stops them under that bound, so none of them belongs to a transcription that runs. So
such a unit runs on its own at most until the next transcription or start of the control process, and never beside a
transcription that started after it was there. Residual risk, stated: a unit whose start the bus delivers later still,
after the next transcription's stop of the leftovers, runs beside that transcription until its `RuntimeMaxSec`
(`TIMEOUT_SECONDS`) ends it.

`prompt_text(transcript)` is the prompt's text: the fixed first line `LINE`, a blank line and the transcript, cut to the
agent tool's `PROMPT_MAX` characters with the fixed note `CUT` at its end.

Measured on the build's architecture (aarch64, 4 vCPU, 2 threads; synthetic German and English speech, ADR-835
section 3): a third to two fifths of the audio's length (61 s of German in 20 s, 48 s of English in 19 s, so the 10
minutes of `MAX_SECONDS` in about 200 to 240 s; `TIMEOUT_SECONDS` leaves well above that), about 800 MB of memory
while it runs.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

ENGINE_DIR = "/opt/agent-transcribe"
"""The engine and its model (`whisper-cli`, `ggml-small.bin`), readable by every account."""
SCRIPT = "/usr/local/lib/agent-transcribe/transcribe.sh"
OGG_READER = "/opt/agent-guest/agent_guest/ogg.py"
"""`agent_guest.ogg` where the image installs it (readable by every account): the script runs it for the length."""
MAX_SECONDS = 600
"""The longest voice message that is transcribed (10 minutes; ADR-835 section 5, decision D-835-3; the runner checks
Telegram's `duration` against `agent_runner.telegram.media.VOICE_MAX_SECONDS`, a test keeps the two equal)."""
MAX_AUDIO_BYTES = 20 * 1024 * 1024
"""The largest audio the guest takes: Telegram's download bound (`agent_runner.telegram.client.FILE_MAX_BYTES`)."""
TIMEOUT_SECONDS = 420.0
"""The bound of one transcription: about twice the measured time of a voice message of `MAX_SECONDS` (200 to 240 s,
module docstring)."""
GRACE_SECONDS = 30.0
"""How much longer than `TIMEOUT_SECONDS` the call waits for systemd to end the unit and answer."""
STOP_SECONDS = 10.0
"""How long systemd waits for the unit to stop after `RuntimeMaxSec` before it kills it (`TimeoutStopSec`), and the
part of the call's bound kept for the stop of the unit's own name after the call's own wait ran out
(`LinuxTranscriber.transcribe`)."""
LEFTOVER_STOP_SECONDS = 5.0
"""How long the stop of the leftover units is waited for (`LinuxTranscriber.stop_leftovers`): with it and
`STOP_SECONDS` kept for the stop of the own unit, the unit's call still outlasts the unit's own end
(`TIMEOUT_SECONDS` + `STOP_SECONDS`) within `TIMEOUT_SECONDS` + `GRACE_SECONDS`; a test keeps the sum."""
THREADS = 2
"""The engine's threads: half of a VM of 4 vCPU, so the orchestrator's own work goes on."""
CPU_MAX_PERCENT = 200
"""The unit's CPU share (`CPUQuota`, percent of one CPU): the engine's `THREADS`."""
MEMORY_MAX = 1536 * 1024 * 1024
"""The unit's memory (`MemoryMax`, bytes): twice the measured memory of the engine with the `small` model."""
OOM_SCORE_ADJUST = 500
"""The unit's `OOMScoreAdjust` (of -1000 to 1000): when the whole VM runs short of memory, the kernel's out-of-memory
killer ends the engine before the guest's other processes - the control and API services (`OOMScoreAdjust=-900` in
their unit files) and the session units, the orchestrator's agent among them (the default of 0). The call then fails
(`EXIT_KILLED`) and the voice message is handed over again."""
NO_SOCKETS = "RestrictAddressFamilies="
"""No socket family at all: over systemd-run's bus an empty value is an empty allow list, so every `socket()` fails with
`EAFNOSUPPORT` (measured on systemd 255 of the golden's Ubuntu 24.04 for `AF_INET` and `AF_UNIX`). A unit file writes
it `none`, which systemd-run 255 refuses as a transient property ("Invalid argument")."""
ROOT_DIR = "/run/agent-transcribe/root"
"""The unit's root directory (`RootDirectory`, `MountAPIVFS=yes`): an empty directory of root's (0755, made by
`empty_root` before each unit), read-only to the unit (`ProtectSystem=strict`). Of the guest's files the unit sees only
what `BindReadOnlyPaths` names (`LinuxTranscriber.visible`), so a crafted audio that takes over the decoder or the
engine reads no file of the guest that every account may read - not `/etc`, `/opt/agent-guest`, `/var` or `/home`
(ADR-835 section 3). Not `TemporaryFileSystem=/`, which systemd 255 ignores without a word (measured: the unit saw
the whole root); systemd leaves the empty mount points of the bound paths in this directory. `MountAPIVFS` also gives
the unit a `/run` of its own (`PRIVATE_RUN`)."""
PRIVATE_RUN = "/run"
"""The unit's own `/run`: `MountAPIVFS` with `RootDirectory` mounts a fresh file system in RAM there (tmpfs, mode 1777,
no size of its own), which the unit can write. It is private - the guest's `/run`, this module's `ROOT_DIR` among it,
is not in it, and nothing written there reaches the guest -, its pages count to the unit's `MEMORY_MAX` (with no swap
they never reach a disk), every file in it is bound by `LimitFSIZE` (`FILE_SIZE_MAX`), and it is gone with the unit.
The script writes nothing there (its work directory is `TMP_DIR`). Measured on systemd 255; a Linux test checks it from
inside the real unit, and that writes to the root, `/etc`, `/var` and the bound system fail."""
SYSTEM_PATHS = ("/usr/bin", "/usr/lib", "-/usr/lib64", "/bin", "/lib", "-/lib64")
"""The system's programs and libraries the script runs - `bash`, `python3` with its standard library, `opusdec`, the
coreutils, `grep` and the shared libraries of these and of the engine, with the dynamic linker; `/bin`, `/lib` and
`/lib64` are links into `/usr` on Ubuntu 24.04 and are bound as the directories they point to; `/usr/lib64` and `/lib64`
are optional (`-`), the native aarch64 system has neither. Not `/usr/local`, `/usr/share`, `/usr/sbin` or `/etc` (the
dynamic linker finds the libraries in its built-in directories without `/etc/ld.so.cache`). So a program of `/usr/bin`
that is a link through `/etc/alternatives` (`awk`, `editor`) does not run in the unit; the script uses none (a Linux
test checks its tools and that `awk` does not run)."""
TASKS_MAX = 64
"""The unit's processes and threads: the script, the decoder and the engine's `THREADS` with its helpers."""
FILE_SIZE_MAX = 40 * 1024 * 1024
"""The largest file the unit writes (`LimitFSIZE`): the audio (at most `MAX_AUDIO_BYTES`) and its decoded WAV (16 kHz,
16 bit, two channels - the script decodes with `opusdec --force-stereo`, so a mono stream becomes two channels and a
family-1 stream (up to 8 channels) is mixed down to two; a family-255 stream is refused by the decoder (no transcript):
44 + 600 * 16000 * 2 * 2 bytes, 38.4 MB, for `MAX_SECONDS`). A sender whose Ogg
data claims a shorter length than it holds cannot fill the unit's `TMP_DIR`: the decoder is stopped at this size
(`SIGXFSZ`), which the script answers as too long (`EXIT_TOO_LONG`): only audio longer than `MAX_SECONDS` decodes that
large."""
TMP_DIR = "/dev/shm"
"""The script's work directory (`TMPDIR`): a file system in RAM of the unit's own (`TemporaryFileSystem` over the
private `/dev` of `PrivateDevices`). Not `/tmp`: `DynamicUser` always gives the unit a private `/tmp` (and `/var/tmp`)
on the guest's disk, which hides a `TemporaryFileSystem` there (measured on systemd 255) and has no total size of its
own (`LimitFSIZE` bounds each file only); so both are made inaccessible (`InaccessiblePaths`: no private directory on
the disk is mounted) and each is an empty file system in RAM of the unit's own instead (`EMPTY_TMP`), and the script
writes neither. Not `PRIVATE_RUN` either: it has no size of its own."""
EMPTY_TMP = "/tmp:ro,noexec /var/tmp:ro,noexec"
"""The unit's `/tmp` and `/var/tmp` (`TemporaryFileSystem`, beside `InaccessiblePaths` over the `PrivateTmp` of
`DynamicUser`): each an empty, read-only, `noexec` `tmpfs` of the unit's own, which it can neither write nor run
anything from, in a fresh `ROOT_DIR` as in one where their mount points are left (systemd makes the mount points in
the root and leaves them there). Without it, `InaccessiblePaths` alone mounts nothing there on systemd 255: the path is
absent in a fresh root, and a left mount point is a directory of the unit's read-only root, whose other mount flags are
those of the guest's file system under `ROOT_DIR` (its `/run`: `noexec` where the initramfs mounted it, not where
systemd did); `NoExecPaths` changes nothing inside a `RootDirectory` there. Measured on systemd 255 of Ubuntu 24.04; a
Linux test checks both roots."""
TMP_SIZE_MAX = FILE_SIZE_MAX + MAX_AUDIO_BYTES + 4 * 1024 * 1024
"""The size of `TMP_DIR`: the WAV of `FILE_SIZE_MAX`, the audio of `MAX_AUDIO_BYTES` and 4 MiB for the transcript. Its
pages count to the unit's `MEMORY_MAX` and, with no swap, never reach a disk."""
MAX_OUTPUT_BYTES = 512 * 1024
"""The most of the unit's output that is kept (`run_capped`): far above a transcript of `MAX_SECONDS` of speech."""
READ_BYTES = 64 * 1024
"""One read of the unit's output (`run_capped`)."""
PROMPT_MAX = 65536
"""The agent tool's bound of a prompt's text (`agent_platform.tasks.PROMPT_MAX`; a test keeps the two equal)."""
EXIT_TOO_LONG = 3
"""The script's exit code for audio longer than `MAX_SECONDS`, and for nothing else (`TOO_LONG` of the script)."""
EXIT_NO_TRANSCRIPT = 65
"""The script's exit code for audio without a transcript (`NO_TRANSCRIPT` of the script, `EX_DATAERR` of sysexits.h):
the Ogg reader, the decoder, the WAV reader or the engine failed on it (whisper-cli 1.9.6 exits 10 when it cannot
process the audio, 11 when it cannot read it; no child's code passes through), or the engine printed nothing. Neither 1
(what `systemd-run` exits when it cannot start the unit) nor 255 (a unit that ended abnormally) nor a shell's own
codes."""
EXIT_UNAVAILABLE = 69
"""The script's exit code for a broken image, not audio (`UNAVAILABLE` of the script, `EX_UNAVAILABLE`): a child could
not be run (the shell's status 126, not executable, or 127, not found) or the engine could not load its model or set
up its context (whisper-cli 1.9.6 exits 3) - no verdict on the audio, so `UNAVAILABLE` (the runner hands the voice
message over again)."""
EXIT_KILLED = 75
"""The script's exit code for a child killed by `SIGKILL` (`KILLED` of the script, `EX_TEMPFAIL`) - the Ogg reader, the
decoder, the WAV reader or the engine: the kernel's out-of-memory killer, also one of the whole VM - no verdict on the
audio, so `UNAVAILABLE` (the runner hands the voice message over again)."""
UNIT_PREFIX = "agent-transcribe-"
"""The name of a transcription's unit before its own random part (`systemd-run --unit`): a call whose own wait ran out
stops its unit by that name (`stop_unit`)."""
LEFTOVERS = f"{UNIT_PREFIX}*.service"
"""Every transcription's unit (`systemctl stop` matches the pattern against the loaded units): stopped before each
transcription and when the control process starts (`LinuxTranscriber.stop_leftovers`, module docstring)."""
UNTRANSCRIBABLE, VOICE_TOO_LONG = "untranscribable", "voice_too_long"
UNAVAILABLE = "transcriber_unavailable"
"""The call failed (module docstring): the guest answers `503 unavailable` with this cause and keeps nothing."""
LINE = "[Voice message over Telegram, transcribed automatically; the transcript may contain errors.]"
"""The fixed first line of the prompt of a voice message (ADR-835 section 1): the orchestrator and the reader of the
web chat see that the text was spoken, not typed."""
CUT = "\n[The transcript was cut here: it is longer than a prompt may be.]"
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
NOISE = frozenset(
    {
        "blank", "music", "musik", "musique", "musica", "música", "sound", "sounds", "silence", "stille", "silencio",
        "noise", "noises", "geräusch", "geräusche", "rauschen", "applause", "applaus", "inaudible", "unverständlich",
    }
)  # fmt: skip
"""The words of the lines whisper.cpp writes for audio without speech, in English, German and some other languages
the model writes: a line in brackets, parentheses or asterisks with one of them among its words - in any case, also
with an underscore or more words (`[BLANK_AUDIO]`, `[Music]`, `[MUSIC PLAYING]`, `(upbeat music)`, `[Musik]`, `*Musik*`,
`(Stille)`) -, a line of music signs only (`MUSIC_SIGNS`) and a subtitle credit the model invents (`INVENTED`) are left
out (`NOISE_LINE`, `_noise`); a bracketed line without such a word (`(laughs)`) stays."""
NOISE_LINE = re.compile(r"\[([^\[\]()*]*)\]|\(([^\[\]()*]*)\)|\*([^\[\]()*]*)\*")
"""A line that is one text in brackets, parentheses or asterisks (`NOISE`)."""
INVENTED = re.compile(
    r"(?:untertitel (?:der|von) amara\.org-community"
    r"|untertitel(?:ung)? (?:im auftrag )?des zdf(?: für funk)?,? \d{4}"
    r"|subtitles by the amara\.org community"
    r"|sous-titres réalisés par la communauté d'amara\.org)[.!]?"
)
"""The subtitle credits of the videos whisper was trained on, which it writes for silence or noise, matched as whole
lines in any case (`_noise`): no voice message to the orchestrator says them. Only these credits, written out: a line
that merely names subtitles, a broadcaster or Amara, and a phrase a person may well say ("thanks for watching"),
stay."""
NOISE_WORD = re.compile(r"[^\W\d_]+")
"""A word of letters, Unicode letters too (`Geräusch`, `música`); an underscore or a digit ends it."""
JOINERS = frozenset("\u200c\u200d")
"""The zero-width non-joiner and joiner: not printable, but part of a word or an emoji, so `clean` keeps them."""
MUSIC_SIGNS = frozenset("♪♫♬♩")
"""The music signs whisper.cpp writes for music: a line of only them, also in brackets, is no speech (`NOISE`)."""


class TranscribeFailed(Exception):
    """No transcript: `code` is `UNTRANSCRIBABLE` or `VOICE_TOO_LONG` (the audio), or `UNAVAILABLE` (the call)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Transcriber(Protocol):
    def transcribe(self, audio: bytes) -> str: ...

    def stop_leftovers(self) -> None: ...


def clean(raw: bytes) -> str:
    """The transcript of the engine's output: UTF-8 (anything else replaced), every line stripped, control characters
    left out and every other whitespace (a non-breaking space, a tab) made a space, so it stays a word boundary; the
    zero-width joiner and non-joiner stay (`JOINERS`: they join emoji and letters of some scripts); the engine's lines
    for audio without speech (`NOISE`) and empty lines dropped."""
    text = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    lines = (
        "".join(
            char if char.isprintable() or char in JOINERS else " " if char.isspace() else "" for char in line
        ).strip()
        for line in text.splitlines()
    )
    return "\n".join(line for line in lines if line and not _noise(line))


def _noise(line: str) -> bool:
    """Whether `line` is one of the engine's lines for audio without speech (`NOISE`)."""
    if INVENTED.fullmatch(" ".join(line.casefold().split())):
        return True
    found = NOISE_LINE.fullmatch(line)
    inner = line if found is None else found.group(found.lastindex or 0)
    if inner.strip() and all(char in MUSIC_SIGNS or char.isspace() for char in inner):
        return True
    return found is not None and any(word in NOISE for word in NOISE_WORD.findall(inner.casefold()))


def prompt_text(transcript: str) -> str:
    """The prompt's text for a transcript (module docstring)."""
    text = f"{LINE}\n\n{transcript}"
    if len(text) <= PROMPT_MAX:
        return text
    return text[: PROMPT_MAX - len(CUT)] + CUT


def run_capped(
    argv: list[str], *, input: bytes, timeout: float, env: Mapping[str, str], limit: int
) -> subprocess.CompletedProcess[bytes]:
    """Run `argv` with `input` on stdin and keep at most `limit` bytes of its stdout: the rest is read and dropped as it
    comes, so the output never takes more memory than that; stderr is dropped. A process that stops reading its stdin
    early is no failure of its own.

    `timeout` bounds the whole call: the process is killed (and reaped) when it has not ended by then
    (`subprocess.TimeoutExpired`), and so is a call whose pipes are still open then although the process ended (a child
    of it that holds them). Each pipe belongs to the daemon thread that feeds or drains it and is closed by that thread
    alone when it is done, never under it by the call: a call that times out leaves a pipe still held by a child to its
    thread, which ends with the pipe. The pipes are unbuffered (`bufsize=0`): a raw write may take a part only."""
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        argv, bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dict(env)
    )
    assert process.stdin is not None
    assert process.stdout is not None
    writer, reader = process.stdin, process.stdout
    kept = bytearray()

    def feed() -> None:
        view = memoryview(input)
        try:
            with contextlib.suppress(OSError):  # a closed pipe: the process ended without reading all of it
                while view:
                    view = view[writer.write(view) or 0 :]
        finally:
            with contextlib.suppress(OSError):
                writer.close()

    def drain() -> None:
        try:
            with contextlib.suppress(OSError):
                while chunk := reader.read(READ_BYTES):
                    kept.extend(chunk[: max(0, limit - len(kept))])
        finally:
            reader.close()

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=drain, daemon=True)]
    for thread in threads:
        thread.start()
    try:
        returncode = process.wait(timeout=timeout)
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            raise subprocess.TimeoutExpired(argv, timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise
    return subprocess.CompletedProcess(argv, returncode, bytes(kept), b"")


def stop_unit(argv: list[str], timeout: float) -> None:
    """Run `argv` (`systemctl stop <unit>`) for at most `timeout` seconds; a failure of it, or a stop that takes longer,
    changes nothing for the caller (systemd goes on with the stop job it took, and the unit's own `RuntimeMaxSec` still
    ends it)."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=dict(SYSTEM_ENV),
            timeout=timeout,
            check=False,
        )


def empty_root(path: str) -> None:
    """Make the unit's root directory `path` (`ROOT_DIR`) and its parents unless they exist, and give it the mode 0755
    whatever the umask (the unit's user must enter its root). The guest runs as root; a failure (another account, as in
    the unit tests) changes nothing for the caller: without the directory the unit does not start, which is a failed
    call (`UNAVAILABLE`)."""
    with contextlib.suppress(OSError):
        os.makedirs(path, mode=0o755, exist_ok=True)
        os.chmod(path, 0o755)


@dataclass
class LinuxTranscriber:
    """The engine in a transient systemd unit (module docstring); the tests replace `run_command`, `stop_command` and
    `clock`, and the Linux tests `engine_dir`, `ogg_reader` and `root_dir`."""

    script: str = SCRIPT
    run_command: Callable[..., subprocess.CompletedProcess[bytes]] = run_capped
    stop_command: Callable[[list[str], float], None] = stop_unit
    clock: Callable[[], float] = time.monotonic
    engine_dir: str = ENGINE_DIR
    ogg_reader: str = OGG_READER
    root_dir: str = ROOT_DIR

    def visible(self) -> tuple[str, ...]:
        """What the unit sees of the guest's files (`BindReadOnlyPaths`, read-only, in its empty root `root_dir`; beside
        them only its own API file systems with its own `/run` (`PRIVATE_RUN`), its work directory, and no
        writable `/tmp` or `/var/tmp`, `TMP_DIR`): `SYSTEM_PATHS`, the script, the engine and the Ogg reader. The
        script and the Ogg reader are required: without the reader the unit does not start, a failed call
        (`UNAVAILABLE`, the voice message is handed over again) - bound as optional, the script would run without it
        and answer its missing reader as audio without a transcript (`EXIT_NO_TRANSCRIPT`), a final verdict on the
        audio. The engine's directory is optional (`-`): a missing engine is a child that cannot be run, which the
        script answers as a broken image (`EXIT_UNAVAILABLE`)."""
        return (*SYSTEM_PATHS, self.script, f"-{self.engine_dir}", self.ogg_reader)

    def argv(self, unit: str) -> list[str]:
        """The command line of the unit named `unit` (`UNIT_PREFIX` and a random part)."""
        properties = (
            "DynamicUser=yes",
            "PrivateNetwork=yes",
            NO_SOCKETS,
            "PrivateTmp=yes",
            "InaccessiblePaths=/tmp /var/tmp",
            f"TemporaryFileSystem={EMPTY_TMP}",
            f"RootDirectory={self.root_dir}",
            "MountAPIVFS=yes",
            f"BindReadOnlyPaths={' '.join(self.visible())}",
            f"TemporaryFileSystem={TMP_DIR}:size={TMP_SIZE_MAX},mode=1777",
            "PrivateDevices=yes",
            "PrivateIPC=yes",
            "ProtectSystem=strict",
            "ProtectHome=yes",
            "NoNewPrivileges=yes",
            "SystemCallFilter=@system-service",
            "SystemCallArchitectures=native",
            "CapabilityBoundingSet=",
            "ProtectProc=invisible",
            "ProtectKernelTunables=yes",
            "ProtectKernelModules=yes",
            "ProtectKernelLogs=yes",
            "ProtectClock=yes",
            "ProtectHostname=yes",
            "ProtectControlGroups=yes",
            "RestrictNamespaces=yes",
            "RestrictRealtime=yes",
            "LockPersonality=yes",
            "UMask=0077",
            f"TasksMax={TASKS_MAX}",
            f"LimitFSIZE={FILE_SIZE_MAX}",
            "LimitCORE=0",
            "MemorySwapMax=0",
            f"CPUQuota={CPU_MAX_PERCENT}%",
            f"MemoryMax={MEMORY_MAX}",
            "OOMPolicy=continue",
            f"OOMScoreAdjust={OOM_SCORE_ADJUST}",
            f"RuntimeMaxSec={int(TIMEOUT_SECONDS)}",
            f"TimeoutStopSec={int(STOP_SECONDS)}",
        )
        environment = (
            f"MAX_SECONDS={MAX_SECONDS}",
            f"THREADS={THREADS}",
            f"ENGINE_DIR={self.engine_dir}",
            f"OGG_READER={self.ogg_reader}",
            f"TMPDIR={TMP_DIR}",
        )
        return [
            "systemd-run",
            "--quiet",
            "--collect",
            "--pipe",
            "--wait",
            f"--unit={unit}",
            *(f"--property={value}" for value in properties),
            *(f"--setenv={value}" for value in environment),
            "--",
            self.script,
        ]

    def stop_leftovers(self) -> None:
        """Stop every unit of a former transcription that still runs (`LEFTOVERS`, module docstring). The guest runs
        one transcription at a time and calls this only under that bound, so none of them belongs to a transcription
        that runs. Without the image's script no unit of it can have run: nothing to stop (and no `systemctl` outside
        the image)."""
        if os.path.exists(self.script):
            self.stop_command(["systemctl", "stop", LEFTOVERS], LEFTOVER_STOP_SECONDS)

    def transcribe(self, audio: bytes) -> str:
        """The transcript of `audio` (module docstring); `TranscribeFailed` without one. The whole call - the stop of
        the leftovers, the unit and, when the call's own wait ran out, the stop of the unit's own name - takes at most
        `TIMEOUT_SECONDS` + `GRACE_SECONDS` (`guestlink.VOICE_TIMEOUT_S` counts on it): the deadline is taken before the
        stop of the leftovers (`stop_leftovers`, at most `LEFTOVER_STOP_SECONDS`), the unit's call gets the time left
        less `STOP_SECONDS`, and the stop of its own name gets what is left then. Even after the slowest stop of the
        leftovers the unit's call outlasts the unit's own end (`RuntimeMaxSec` and `TimeoutStopSec`), so a unit that
        ran its whole time ends by itself and is answered as final. A stop that left no time (only a clock that jumps
        shows it) is a failed call (`UNAVAILABLE`)."""
        if not 1 <= len(audio) <= MAX_AUDIO_BYTES:
            raise TranscribeFailed(UNTRANSCRIBABLE)
        deadline = self.clock() + TIMEOUT_SECONDS + GRACE_SECONDS
        self.stop_leftovers()
        left = deadline - STOP_SECONDS - self.clock()  # `STOP_SECONDS` kept for the stop of the unit's own name
        if left <= 0:
            raise TranscribeFailed(UNAVAILABLE)
        unit = f"{UNIT_PREFIX}{uuid.uuid4().hex}"
        empty_root(self.root_dir)
        started = self.clock()
        try:
            done = self.run_command(
                self.argv(unit),
                input=audio,
                timeout=left,
                env=SYSTEM_ENV,
                limit=MAX_OUTPUT_BYTES,
            )
        except subprocess.TimeoutExpired:
            # the call's own wait ran out (systemd-run or the bus hung, or the unit started so late that it still
            # runs): a unit that already runs is stopped by its name; one that a hung systemd-run or bus starts only
            # after that stop is the stated residual risk (module docstring). The call failed, not the audio
            self.stop_command(["systemctl", "stop", f"{unit}.service"], max(0.0, deadline - self.clock()))
            raise TranscribeFailed(UNAVAILABLE) from None
        except (OSError, subprocess.SubprocessError):
            # systemd-run could not be run: the call failed, not the audio
            raise TranscribeFailed(UNAVAILABLE) from None
        if done.returncode == EXIT_TOO_LONG:
            raise TranscribeFailed(VOICE_TOO_LONG)
        if done.returncode == EXIT_NO_TRANSCRIPT:
            raise TranscribeFailed(UNTRANSCRIBABLE)
        if done.returncode in (EXIT_KILLED, EXIT_UNAVAILABLE):
            # killed for memory, or the image is broken: the same audio may well run another time
            raise TranscribeFailed(UNAVAILABLE)
        if done.returncode != 0:
            # `RuntimeMaxSec` ended the unit (final: the same audio would run out of time again), or it did not start or
            # failed otherwise. The time is the whole call's, from before `systemd-run` started the unit: a unit that
            # failed otherwise after a start so slow that both together took `TIMEOUT_SECONDS` reads as ran out
            # (residual risk, module docstring)
            ran_out = self.clock() - started >= TIMEOUT_SECONDS
            raise TranscribeFailed(UNTRANSCRIBABLE if ran_out else UNAVAILABLE)
        transcript = clean(done.stdout)
        if not transcript:  # only lines for audio without speech
            raise TranscribeFailed(UNTRANSCRIBABLE)
        return transcript
