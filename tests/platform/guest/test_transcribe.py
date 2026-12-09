"""U-GST-transcribe: the transcription of a Telegram voice message (ADR-835 section 3, ``agent_guest.transcribe``) -
the sandboxed unit's command line, every outcome of a run, the cleaning of the engine's output, the prompt's text, and
the image's script run for real against stub binaries of the decoder and the engine (the engine itself is never run in
a test)."""

from __future__ import annotations

import os
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest

from agent_guest import transcribe
from agent_guest.transcribe import LinuxTranscriber, TranscribeFailed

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
        "--property=PrivateTmp=yes",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes",
        "--property=NoNewPrivileges=yes",
        f"--property=CPUQuota={transcribe.CPU_QUOTA}",
        f"--property=MemoryMax={transcribe.MEMORY_MAX}",
        "--property=RuntimeMaxSec=420",
        "--setenv=MAX_SECONDS=600",
        f"--setenv=THREADS={transcribe.THREADS}",
        f"--setenv=ENGINE_DIR={transcribe.ENGINE_DIR}",
    ):
        assert setting in argv
    assert not any("agent-orch" in word for word in argv)  # never the account that holds the agent's keys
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


def _stubs(tmp_path: Path, seconds: int, *, decoder_fails: bool = False) -> dict[str, str]:
    """A `opusdec` that writes a WAV of `seconds` (or fails) and an engine that prints its arguments."""
    bin_dir, engine = tmp_path / "bin", tmp_path / "engine"
    bin_dir.mkdir()
    engine.mkdir()
    source = tmp_path / "decoded.wav"
    _wav(source, seconds)
    decoder = "exit 1" if decoder_fails else f'cp "{source}" "$5"'
    (bin_dir / "opusdec").write_text(f'#!/bin/bash\n[ "$1 $2 $3" = "--quiet --rate 16000" ] || exit 9\n{decoder}\n')
    (engine / "whisper-cli").write_text('#!/bin/bash\necho " spoken words"\necho "args: $*"\n')
    for path in (bin_dir / "opusdec", engine / "whisper-cli"):
        path.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MAX_SECONDS": "600",
        "THREADS": "2",
        "ENGINE_DIR": str(engine),
        "TMPDIR": str(tmp_path),
    }


def _script(env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["bash", str(SCRIPT)], input=AUDIO, capture_output=True, check=False, env=env, timeout=30)


def test_the_script_decodes_checks_the_length_and_runs_the_engine(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 600))
    assert done.returncode == 0
    lines = done.stdout.decode().splitlines()
    assert lines[0] == " spoken words"
    assert lines[1].startswith(f"args: -m {tmp_path}/engine/ggml-small.bin -l auto -t 2 -nt -np -f ")
    assert lines[1].endswith("/voice.wav")
    assert not list(tmp_path.glob("tmp.*"))  # its work directory is gone


def test_the_script_refuses_audio_longer_than_the_bound(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 601))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_TOO_LONG, b"")


def test_the_script_fails_when_the_decoder_refuses_the_audio(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 1, decoder_fails=True))
    assert done.returncode not in (0, transcribe.EXIT_TOO_LONG)
    assert done.stdout == b""


def test_the_script_is_where_the_image_installs_it() -> None:
    installed = "/" + str(SCRIPT.relative_to(ROOT / "images/files"))
    assert installed == transcribe.SCRIPT
