"""U-GST-transcribe: the transcription of a Telegram voice message (ADR-835 section 3, ``agent_guest.transcribe``) -
the sandboxed unit's command line, every outcome of a run, the cleaning of the engine's output, the prompt's text, and
the image's script run for real against stub binaries of the decoder and the engine (the engine itself is never run in
a test)."""

from __future__ import annotations

import os
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest

from agent_guest import ogg as ogg_module
from agent_guest import transcribe
from agent_guest.transcribe import LinuxTranscriber, TranscribeFailed

from .test_ogg import page

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "images/files/usr/local/lib/agent-transcribe/transcribe.sh"
AUDIO = b"OggS\x00fake-opus"


class Runs:
    """`subprocess.run`'s double: each call answers with the next exit code and stdout, or raises."""

    def __init__(self, *answers: tuple[int, bytes] | BaseException) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((argv, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        code, stdout = answer
        return subprocess.CompletedProcess(argv, code, stdout, b"")


def failed(transcriber: LinuxTranscriber, audio: bytes = AUDIO) -> str:
    with pytest.raises(TranscribeFailed) as error:
        transcriber.transcribe(audio)
    return error.value.code


def test_the_unit_runs_the_script_sandboxed_with_the_audio_on_stdin() -> None:
    runs = Runs((0, b" Hello orchestrator.\n"))
    assert LinuxTranscriber(run_command=runs).transcribe(AUDIO) == "Hello orchestrator."
    ((argv, kwargs),) = runs.calls
    assert argv[:5] == ["systemd-run", "--quiet", "--collect", "--pipe", "--wait"]
    assert argv[-2:] == ["--", transcribe.SCRIPT]
    for setting in (
        "--property=DynamicUser=yes",
        "--property=PrivateNetwork=yes",
        "--property=RestrictAddressFamilies=",  # over the bus: the empty allow list, no socket family at all
        "--property=PrivateTmp=yes",
        "--property=PrivateDevices=yes",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes",
        "--property=NoNewPrivileges=yes",
        "--property=SystemCallFilter=@system-service",
        f"--property=TasksMax={transcribe.TASKS_MAX}",
        "--property=LimitFSIZE=33554432",
        "--property=LimitCORE=0",  # no core dump, which would hold the audio
        "--property=MemorySwapMax=0",  # no swap either: the audio and its WAV never reach a disk that way
        f"--property=CPUQuota={transcribe.CPU_QUOTA}",
        f"--property=MemoryMax={transcribe.MEMORY_MAX}",
        "--property=RuntimeMaxSec=420",
        "--setenv=MAX_SECONDS=600",
        f"--setenv=THREADS={transcribe.THREADS}",
        f"--setenv=ENGINE_DIR={transcribe.ENGINE_DIR}",
        f"--setenv=OGG_READER={transcribe.OGG_READER}",
    ):
        assert setting in argv
    assert not any("agent-orch" in word for word in argv)  # never the account that holds the agent's keys
    # the bound of a file holds the largest audio and the WAV of the longest voice message (16 kHz, 16 bit, mono)
    needed = max(transcribe.MAX_AUDIO_BYTES, 44 + transcribe.MAX_SECONDS * 16000 * 2)
    assert needed <= transcribe.FILE_SIZE_MAX
    assert kwargs["input"] == AUDIO
    assert kwargs["timeout"] == transcribe.TIMEOUT_SECONDS + transcribe.GRACE_SECONDS
    assert kwargs["env"] == transcribe.SYSTEM_ENV
    assert kwargs["capture_output"] is True
    assert kwargs["check"] is False


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((3, b""), transcribe.VOICE_TOO_LONG),
        ((1, b"partial"), transcribe.UNTRANSCRIBABLE),
        ((0, b""), transcribe.UNTRANSCRIBABLE),
        ((0, b"[BLANK_AUDIO]\n \n"), transcribe.UNTRANSCRIBABLE),
        (subprocess.TimeoutExpired(["systemd-run"], 450), transcribe.UNTRANSCRIBABLE),
        (OSError("no systemd-run"), transcribe.UNTRANSCRIBABLE),
    ],
)
def test_every_failure_is_one_of_two_codes(answer: tuple[int, bytes] | BaseException, code: str) -> None:
    assert failed(LinuxTranscriber(run_command=Runs(answer))) == code


@pytest.mark.parametrize("audio", [b"", b"\0" * (transcribe.MAX_AUDIO_BYTES + 1)])
def test_audio_out_of_bounds_is_refused_without_a_run(audio: bytes) -> None:
    runs = Runs()
    assert failed(LinuxTranscriber(run_command=runs), audio) == transcribe.UNTRANSCRIBABLE
    assert runs.calls == []


def test_clean_keeps_the_spoken_lines_only() -> None:
    raw = b" Hello\x07 there. \n[BLANK_AUDIO]\n\n Zweite Zeile\t \n (silence)\n\xff end"
    assert transcribe.clean(raw) == "Hello there.\nZweite Zeile\n� end"


def test_clean_reads_at_most_the_bound() -> None:
    raw = b"a" * (transcribe.MAX_OUTPUT_BYTES + 10)
    assert len(transcribe.clean(raw)) == transcribe.MAX_OUTPUT_BYTES


def test_the_prompt_text_is_the_fixed_line_and_the_transcript_cut_to_the_prompts_bound() -> None:
    assert transcribe.prompt_text("hi") == f"{transcribe.LINE}\n\nhi"
    exact = "x" * (transcribe.PROMPT_MAX - len(transcribe.LINE) - 2)
    assert transcribe.prompt_text(exact) == f"{transcribe.LINE}\n\n{exact}"
    long = transcribe.prompt_text(exact + "y")
    assert len(long) == transcribe.PROMPT_MAX
    assert long.endswith(transcribe.CUT)
    assert long.startswith(transcribe.LINE)


# -- the image's script against stub binaries --------------------------------------------------------------------------


def _wav(path: Path, seconds: int) -> None:
    with wave.open(str(path), "wb") as found:
        found.setnchannels(1)
        found.setsampwidth(2)
        found.setframerate(16000)
        found.writeframes(b"\0\0" * 16000 * seconds)


def _stubs(
    tmp_path: Path, seconds: int, *, decoder_fails: bool = False, decoder_exit: int = 1, engine_exit: int = 0
) -> dict[str, str]:
    """A `opusdec` that writes a WAV of `seconds` (or fails with `decoder_exit`) and an engine that prints its
    arguments and exits `engine_exit` (whisper-cli 1.9.6 exits 3 itself for a missing model or a failed context)."""
    bin_dir, engine = tmp_path / "bin", tmp_path / "engine"
    bin_dir.mkdir()
    engine.mkdir()
    source = tmp_path / "decoded.wav"
    _wav(source, seconds)
    decoder = f"exit {decoder_exit}" if decoder_fails else f'touch "{tmp_path}/decoded"; cp "{source}" "$5"'
    (bin_dir / "opusdec").write_text(f'#!/bin/bash\n[ "$1 $2 $3" = "--quiet --rate 16000" ] || exit 9\n{decoder}\n')
    (engine / "whisper-cli").write_text(f'#!/bin/bash\necho " spoken words"\necho "args: $*"\nexit {engine_exit}\n')
    for path in (bin_dir / "opusdec", engine / "whisper-cli"):
        path.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MAX_SECONDS": "600",
        "THREADS": "2",
        "ENGINE_DIR": str(engine),
        "OGG_READER": ogg_module.__file__,
        "TMPDIR": str(tmp_path),
    }


def ogg(seconds: int, *, granule: int | None = None) -> bytes:
    """Ogg data whose valid last page names `seconds` of audio at 48 kHz (its granule position), after a first page."""
    return page(0, flags=0x02) + page(seconds * 48000 if granule is None else granule)


def _script(env: dict[str, str], audio: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    data = ogg(10) if audio is None else audio
    return subprocess.run(["bash", str(SCRIPT)], input=data, capture_output=True, check=False, env=env, timeout=30)


def test_the_script_decodes_checks_the_length_and_runs_the_engine(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 600), ogg(600))
    assert done.returncode == 0
    lines = done.stdout.decode().splitlines()
    assert lines[0] == " spoken words"
    assert lines[1].startswith(f"args: -m {tmp_path}/engine/ggml-small.bin -l auto -t 2 -nt -np -f ")
    assert lines[1].endswith("/voice.wav")
    assert not list(tmp_path.glob("tmp.*"))  # its work directory is gone


def test_the_script_refuses_a_long_voice_message_by_its_ogg_data_before_decoding(tmp_path: Path) -> None:
    """The last page's granule position names the length: nothing is decoded, so no large WAV is ever written."""
    done = _script(_stubs(tmp_path, 1), ogg(601))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_TOO_LONG, b"")
    assert not (tmp_path / "decoded").exists()


def test_the_script_checks_the_decoded_length_again(tmp_path: Path) -> None:
    """The granule position is the sender's word: audio that decodes longer than it claims is refused all the same
    (and its WAV is bounded by the unit's `LimitFSIZE` meanwhile)."""
    done = _script(_stubs(tmp_path, 601), ogg(10))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_TOO_LONG, b"")
    assert (tmp_path / "decoded").exists()


def test_an_oggs_inside_the_audio_does_not_name_the_length(tmp_path: Path) -> None:
    """The last page's payload ends with `OggS` and a header naming an hour: only the valid page counts (`ogg`)."""
    crafted = b"OggS\x00\x00" + struct.pack("<q", 48000 * 3600) + b"\x00" * 13
    done = _script(_stubs(tmp_path, 12), page(0, flags=0x02) + page(48000 * 12, crafted))
    assert done.returncode == 0
    assert (tmp_path / "decoded").exists()


def test_a_negative_granule_position_counts_as_no_length(tmp_path: Path) -> None:
    """-1 marks a page on which no packet ends: the decoded length decides."""
    assert _script(_stubs(tmp_path, 5), ogg(0, granule=-1)).returncode == 0


@pytest.mark.parametrize("audio", [b"no ogg at all", b"\x00" * 30 + b"OggS\x00\x00\x01"], ids=["no_page", "cut_page"])
def test_audio_without_a_readable_ogg_page_is_refused_before_decoding(tmp_path: Path, audio: bytes) -> None:
    done = _script(_stubs(tmp_path, 1), audio)
    assert done.returncode not in (0, transcribe.EXIT_TOO_LONG)
    assert done.stdout == b""
    assert not (tmp_path / "decoded").exists()


def test_the_script_fails_when_the_decoder_refuses_the_audio(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 1, decoder_fails=True))
    assert done.returncode not in (0, transcribe.EXIT_TOO_LONG)
    assert done.stdout == b""


@pytest.mark.parametrize("code", [1, 3, 9])
def test_an_engine_that_fails_is_untranscribable_also_with_exit_3(tmp_path: Path, code: int) -> None:
    """whisper-cli 1.9.6 exits 3 itself for a model it cannot find or a context it cannot set up: the script answers 1
    for every failure of the engine, so only its own length checks are `VOICE_TOO_LONG` - run end to end through
    `LinuxTranscriber`, with the unit replaced by the script itself."""
    env = _stubs(tmp_path, 10, engine_exit=code)
    done = _script(env)
    assert (done.returncode, done.stdout.startswith(b" spoken words")) == (1, True)

    def unit(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert argv[-1] == transcribe.SCRIPT
        return subprocess.run(
            ["bash", str(SCRIPT)], input=kwargs["input"], capture_output=True, check=False, env=env, timeout=30
        )

    assert failed(LinuxTranscriber(run_command=unit), ogg(10)) == transcribe.UNTRANSCRIBABLE


def test_a_decoder_that_exits_3_is_no_length_refusal(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 1, decoder_fails=True, decoder_exit=3))
    assert (done.returncode, done.stdout) == (1, b"")


@pytest.mark.parametrize(
    "reader",
    ["print('ten')", "print('')", "print('-5')", "import sys; sys.exit(3)"],
    ids=["word", "empty", "sign", "3"],
)
def test_a_length_that_is_no_whole_number_is_no_length_refusal(tmp_path: Path, reader: str) -> None:
    """The Ogg reader's answer is checked to be digits before it is compared: anything else - or the reader's own exit
    3 - is exit 1, never a failed comparison that reads as "too long"."""
    env = _stubs(tmp_path, 1)
    script = tmp_path / "reader.py"
    script.write_text(reader + "\n")
    env["OGG_READER"] = str(script)
    done = _script(env)
    assert (done.returncode, done.stdout) == (1, b"")
    assert not (tmp_path / "decoded").exists()


def test_a_decoded_length_that_cannot_be_read_is_no_length_refusal(tmp_path: Path) -> None:
    """A decoder that writes no WAV the script can read: exit 1, the engine never runs."""
    env = _stubs(tmp_path, 1)
    (tmp_path / "bin" / "opusdec").write_text('#!/bin/bash\necho "not a wav" > "$5"\n')
    done = _script(env)
    assert (done.returncode, done.stdout) == (1, b"")


def test_the_script_is_where_the_image_installs_it() -> None:
    installed = "/" + str(SCRIPT.relative_to(ROOT / "images/files"))
    assert installed == transcribe.SCRIPT
