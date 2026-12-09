"""The transcription of a Telegram voice message (ADR-835 section 3, decision D-835-1 of the coordinator, 2026-12-09: an
offline open-source engine in the golden image, run by the guest).

The engine is whisper.cpp (MIT) with the multilingual Whisper model `small` (MIT), installed by
`images/provision/install.sh` into `ENGINE_DIR`; `images/files/usr/local/lib/agent-transcribe/transcribe.sh` reads the
length from the Ogg data (`agent_guest.ogg`, `OGG_READER`: the valid last page) and refuses audio longer than
`MAX_SECONDS` before anything is decoded (exit `EXIT_TOO_LONG`), decodes it with `opusdec` (opus-tools, BSD) to 16 kHz
WAV, checks the decoded length again and prints the transcript. Nothing of it reaches a network, a third party or a log.

`LinuxTranscriber.transcribe(audio)` runs that script as a transient systemd unit with its own dynamic user (never
root, never `agent-orch`, whose state directory holds the agent's keys), no network and no socket family at all, a
private `/tmp` and no devices, a read-only system, the system call set of a service, at most `TASKS_MAX` tasks and
files of at most `FILE_SIZE_MAX`, no core dump and no swap (either would put the audio on a disk), `CPU_QUOTA` and
`MEMORY_MAX`, ended
after `TIMEOUT_SECONDS` (`RuntimeMaxSec`; the call itself gives up a little later). The audio goes in on stdin and the
transcript comes back on stdout; neither is written to a log. A failure of any kind - the unit could not start, the
decoder refused the audio, the engine failed or ran out of time, the output was empty - is
`TranscribeFailed("untranscribable")`, audio longer than the bound `TranscribeFailed("voice_too_long")`.

`prompt_text(transcript)` is the prompt's text: the fixed first line `LINE`, a blank line and the transcript, cut to the
agent tool's `PROMPT_MAX` characters with the fixed note `CUT` at its end.

Measured on the build's architecture (aarch64, 4 vCPU, 2 threads; synthetic German and English speech, ADR-835
section 3): about a third of the audio's length (a minute in about 20 s, so the 10 minutes of `MAX_SECONDS` in about
200 s; `TIMEOUT_SECONDS` leaves twice that), about 800 MB of memory while it runs.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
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
"""The bound of one transcription: twice the measured time of a voice message of `MAX_SECONDS` (module docstring)."""
GRACE_SECONDS = 30.0
"""How much longer than `TIMEOUT_SECONDS` the call waits for systemd to end the unit and answer."""
THREADS = 2
"""The engine's threads: half of a VM of 4 vCPU, so the orchestrator's own work goes on."""
CPU_QUOTA = "200%"
MEMORY_MAX = "1536M"
"""Twice the measured memory of the engine with the `small` model."""
NO_SOCKETS = "RestrictAddressFamilies="
"""No socket family at all: over systemd-run's bus an empty value is an empty allow list, so every `socket()` fails with
`EAFNOSUPPORT` (measured on systemd 255 of the golden's Ubuntu 24.04 for `AF_INET` and `AF_UNIX`). A unit file writes
it `none`, which systemd-run 255 refuses as a transient property ("Invalid argument")."""
TASKS_MAX = 64
"""The unit's processes and threads: the script, the decoder and the engine's `THREADS` with its helpers."""
FILE_SIZE_MAX = 32 * 1024 * 1024
"""The largest file the unit writes (`LimitFSIZE`): the audio (at most `MAX_AUDIO_BYTES`) and its decoded WAV (16 kHz,
16 bit, mono: 19.2 MB for `MAX_SECONDS`). A sender whose Ogg data claims a shorter length than it holds cannot fill the
VM's disk: the decoder is stopped at this size (no transcript)."""
MAX_OUTPUT_BYTES = 512 * 1024
"""The most of the engine's output that is read: far above a transcript of `MAX_SECONDS` of speech."""
PROMPT_MAX = 65536
"""The agent tool's bound of a prompt's text (`agent_platform.tasks.PROMPT_MAX`; a test keeps the two equal)."""
EXIT_TOO_LONG = 3
"""The script's exit code for audio longer than `MAX_SECONDS`, and for nothing else: the script ends every child with
exit 1 when it fails (whisper-cli 1.9.6 exits 3 itself when its model is not found or its context cannot be set up,
which is `UNTRANSCRIBABLE`, never `VOICE_TOO_LONG`)."""
UNTRANSCRIBABLE, VOICE_TOO_LONG = "untranscribable", "voice_too_long"
LINE = "[Voice message over Telegram, transcribed automatically; the transcript may contain errors.]"
"""The fixed first line of the prompt of a voice message (ADR-835 section 1): the orchestrator and the reader of the
web chat see that the text was spoken, not typed."""
CUT = "\n[The transcript was cut here: it is longer than a prompt may be.]"
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
NOISE = frozenset({"[BLANK_AUDIO]", "[MUSIC]", "[SOUND]", "(silence)"})
"""Lines whisper.cpp writes for audio without speech."""


class TranscribeFailed(Exception):
    """No transcript: `code` is `UNTRANSCRIBABLE` or `VOICE_TOO_LONG`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Transcriber(Protocol):
    def transcribe(self, audio: bytes) -> str: ...


def clean(raw: bytes) -> str:
    """The transcript of the engine's output: UTF-8 (anything else replaced), every line stripped, control characters
    and the engine's lines for audio without speech (`NOISE`) left out, empty lines dropped."""
    text = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    lines = ("".join(char for char in line if char.isprintable()).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line and line not in NOISE)


def prompt_text(transcript: str) -> str:
    """The prompt's text for a transcript (module docstring)."""
    text = f"{LINE}\n\n{transcript}"
    if len(text) <= PROMPT_MAX:
        return text
    return text[: PROMPT_MAX - len(CUT)] + CUT


@dataclass
class LinuxTranscriber:
    """The engine in a transient systemd unit (module docstring); the tests replace `run_command`."""

    script: str = SCRIPT
    run_command: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run

    def argv(self) -> list[str]:
        properties = (
            "DynamicUser=yes",
            "PrivateNetwork=yes",
            NO_SOCKETS,
            "PrivateTmp=yes",
            "PrivateDevices=yes",
            "ProtectSystem=strict",
            "ProtectHome=yes",
            "NoNewPrivileges=yes",
            "SystemCallFilter=@system-service",
            f"TasksMax={TASKS_MAX}",
            f"LimitFSIZE={FILE_SIZE_MAX}",
            "LimitCORE=0",
            "MemorySwapMax=0",
            f"CPUQuota={CPU_QUOTA}",
            f"MemoryMax={MEMORY_MAX}",
            f"RuntimeMaxSec={int(TIMEOUT_SECONDS)}",
        )
        environment = (
            f"MAX_SECONDS={MAX_SECONDS}",
            f"THREADS={THREADS}",
            f"ENGINE_DIR={ENGINE_DIR}",
            f"OGG_READER={OGG_READER}",
        )
        return [
            "systemd-run",
            "--quiet",
            "--collect",
            "--pipe",
            "--wait",
            *(f"--property={value}" for value in properties),
            *(f"--setenv={value}" for value in environment),
            "--",
            self.script,
        ]

    def transcribe(self, audio: bytes) -> str:
        """The transcript of `audio` (module docstring); `TranscribeFailed` without one."""
        if not 1 <= len(audio) <= MAX_AUDIO_BYTES:
            raise TranscribeFailed(UNTRANSCRIBABLE)
        try:
            done = self.run_command(
                self.argv(),
                input=audio,
                capture_output=True,
                check=False,
                timeout=TIMEOUT_SECONDS + GRACE_SECONDS,
                env=SYSTEM_ENV,
            )
        except (OSError, subprocess.SubprocessError):
            raise TranscribeFailed(UNTRANSCRIBABLE) from None
        if done.returncode == EXIT_TOO_LONG:
            raise TranscribeFailed(VOICE_TOO_LONG)
        transcript = clean(done.stdout) if done.returncode == 0 else ""
        if not transcript:
            raise TranscribeFailed(UNTRANSCRIBABLE)
        return transcript
