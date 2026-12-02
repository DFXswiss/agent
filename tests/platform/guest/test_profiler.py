"""U-GST-profiler: the options, command lines and captures of an operator's py-spy profile (05-runner.md section 5.6,
ADR-465). Bounds of the duration and rate, one capture per process, bounded output, and never local variables."""

from __future__ import annotations

import base64
import gzip
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_guest import profiler
from agent_guest.profiler import Options, ProfileError

from . import pyspy_fake


def code_of(call: Any) -> str:
    with pytest.raises(ProfileError) as raised:
        call()
    return raised.value.code


# --- options -------------------------------------------------------------------------------------------------------


def test_a_record_has_defaults_and_its_flags_in_a_fixed_order() -> None:
    assert profiler.parse_options({"mode": "record"}) == Options("record", 30, 100, ())
    found = profiler.parse_options({"mode": "record", "seconds": 300, "rate": 1000, "subprocesses": True, "gil": True})
    assert found == Options("record", 300, 1000, ("gil", "subprocesses"))
    assert found.format == "speedscope"
    assert profiler.parse_options({"mode": "record", "idle": False}).flags == ()


def test_a_dump_takes_only_native_and_subprocesses() -> None:
    found = profiler.parse_options({"mode": "dump", "native": True, "subprocesses": False})
    assert (found.mode, found.flags, found.format) == ("dump", ("native",), "text")
    for extra in ({"seconds": 5}, {"rate": 5}, {"threads": True}, {"gil": True}, {"idle": True}):
        assert code_of(lambda extra=extra: profiler.parse_options({"mode": "dump", **extra})) == "request_invalid"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"mode": "trace"},
        {"mode": "record", "seconds": 0},
        {"mode": "record", "seconds": 301},
        {"mode": "record", "seconds": True},
        {"mode": "record", "seconds": 1.5},
        {"mode": "record", "rate": 0},
        {"mode": "record", "rate": 1001},
        {"mode": "record", "native": 1},
        {"mode": "record", "locals": True},
        {"mode": "record", "target": "control"},
    ],
)
def test_options_outside_the_bounds_are_refused(body: dict[str, Any]) -> None:
    assert code_of(lambda: profiler.parse_options(body)) == "request_invalid"


def test_extra_keys_are_left_to_the_caller_and_the_body_round_trips() -> None:
    assert profiler.parse_options({"mode": "dump", "target": "x"}, extra=("target",)).mode == "dump"
    for options in (Options("record", 12, 7, ("threads", "native")), Options("dump", flags=("subprocesses",))):
        assert profiler.parse_options(profiler.options_body(options)) == options
    assert profiler.options_body(Options("dump")) == {"mode": "dump"}


# --- command lines: never local variables --------------------------------------------------------------------------


def test_the_record_command_line_is_nonblocking_speedscope() -> None:
    options = Options("record", 10, 50, ("threads", "gil", "idle", "subprocesses"))
    assert profiler.argv("/bin/py-spy", 42, options, "/tmp/x.json") == [
        "/bin/py-spy",
        "record",
        "--pid",
        "42",
        "--nonblocking",
        "--format",
        "speedscope",
        "--output",
        "/tmp/x.json",
        "--duration",
        "10",
        "--rate",
        "50",
        "--threads",
        "--gil",
        "--idle",
        "--subprocesses",
    ]
    assert profiler.argv("/bin/py-spy", 42, Options("dump")) == ["/bin/py-spy", "dump", "--pid", "42", "--nonblocking"]


def test_a_native_capture_pauses_each_sampled_thread() -> None:
    """py-spy unwinds native stacks only by pausing the thread for its sample and refuses `--native` with
    `--nonblocking`: a native capture runs without it."""
    record = profiler.argv("/bin/py-spy", 42, Options("record", 10, 50, ("gil", "native")), "/tmp/x.json")
    assert "--nonblocking" not in record
    assert record[-2:] == ["--gil", "--native"]
    dump = profiler.argv("/bin/py-spy", 42, Options("dump", flags=("native", "subprocesses")))
    assert dump == ["/bin/py-spy", "dump", "--pid", "42", "--native", "--subprocesses"]


def test_no_option_of_any_request_reaches_local_variables() -> None:
    for mode, flags in (("record", profiler.RECORD_FLAGS), ("dump", profiler.DUMP_FLAGS)):
        options = profiler.parse_options({"mode": mode, **dict.fromkeys(flags, True)})
        command = profiler.argv("/bin/py-spy", 7, options, "/tmp/o")
        assert not {"--locals", "-l"} & set(command)
        assert not any(word.startswith("--locals") for word in command)


@pytest.mark.parametrize("word", ["--locals", "--locals=true", "-l", "-nl", "-ln"])
def test_a_command_line_that_names_local_variables_is_refused(word: str) -> None:
    assert code_of(lambda: profiler.checked(["py-spy", "dump", "--pid", "1", word])) == "locals"


def test_other_words_pass_the_check() -> None:
    command = ["py-spy", "record", "-r", "100", "-o", "/tmp/l.json", "--rate", "--native", "-", "--nonblocking"]
    assert profiler.checked(command) == command


def test_a_bad_pid_or_a_record_without_output_is_refused() -> None:
    assert code_of(lambda: profiler.argv("/bin/py-spy", 0, Options("dump"))) == "request_invalid"
    assert code_of(lambda: profiler.argv("/bin/py-spy", True, Options("dump"))) == "request_invalid"
    assert code_of(lambda: profiler.argv("/bin/py-spy", 3, Options("record"))) == "request_invalid"


# --- one capture per process ---------------------------------------------------------------------------------------


def test_a_second_capture_of_the_same_process_is_busy() -> None:
    captures = profiler.Captures()
    captures.acquire("control")
    assert captures.busy("control")
    assert code_of(lambda: captures.acquire("control")) == "busy"
    captures.acquire("server")
    captures.release("control")
    assert not captures.busy("control")
    captures.acquire("control")


# --- captures --------------------------------------------------------------------------------------------------------


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    binary = pyspy_fake.install(tmp_path)
    log = tmp_path / "calls.jsonl"
    for name, value in pyspy_fake.environment(log).items():
        monkeypatch.setenv(name, value)
    return binary, log


def test_a_record_returns_the_speedscope_document(fake: tuple[Path, Path], tmp_path: Path) -> None:
    binary, log = fake
    data = profiler.capture(4242, Options("record", 2, 10, ("gil",)), binary=str(binary), scratch=str(tmp_path))
    assert json.loads(data) == pyspy_fake.SPEEDSCOPE
    (call,) = pyspy_fake.calls(log)
    assert call[:5] == ["record", "--pid", "4242", "--nonblocking", "--format"]
    assert call[-5:] == ["--duration", "2", "--rate", "10", "--gil"]
    assert list(tmp_path.glob("profile-*")) == []  # the scratch folder is removed


def test_a_dump_returns_the_text(fake: tuple[Path, Path]) -> None:
    binary, log = fake
    assert profiler.capture(4242, Options("dump"), binary=str(binary)).decode() == pyspy_fake.DUMP
    assert pyspy_fake.calls(log) == [["dump", "--pid", "4242", "--nonblocking"]]


def test_a_missing_binary_runs_nothing(tmp_path: Path) -> None:
    assert code_of(lambda: profiler.capture(1, Options("dump"), binary=str(tmp_path / "none"))) == "binary_missing"


@pytest.mark.parametrize(("mode", "code"), [("fail", "failed"), ("nooutput", "failed")])
def test_a_failed_py_spy_is_failed(
    fake: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, mode: str, code: str
) -> None:
    monkeypatch.setenv("FAKE_PYSPY_MODE", mode)
    assert code_of(lambda: profiler.capture(1, Options("record", 1), binary=str(fake[0]))) == code


def test_an_empty_dump_is_an_answer(fake: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """py-spy writes nothing for a process without Python threads; only an empty record is a failure."""
    monkeypatch.setenv("FAKE_PYSPY_MODE", "nooutput")
    assert profiler.capture(1, Options("dump"), binary=str(fake[0])) == b""


def test_a_py_spy_that_does_not_end_is_a_timeout(fake: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_PYSPY_MODE", "sleep")
    monkeypatch.setattr(profiler, "GRACE_SECONDS", 0.5)
    assert code_of(lambda: profiler.capture(1, Options("dump"), binary=str(fake[0]))) == "timeout"


def test_a_py_spy_that_cannot_start_is_failed(fake: tuple[Path, Path]) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        raise OSError("exec format error")

    assert code_of(lambda: profiler.capture(1, Options("dump"), binary=str(fake[0]), run=refuse)) == "failed"


@pytest.mark.parametrize("mode", ["record", "dump"])
def test_an_output_over_the_bound_is_too_large(
    fake: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("FAKE_PYSPY_MODE", "big")
    monkeypatch.setenv("FAKE_PYSPY_BYTES", "2048")
    monkeypatch.setattr(profiler, "MAX_OUTPUT_BYTES", 1024)
    options = Options(mode, 1) if mode == "record" else Options("dump")
    assert code_of(lambda: profiler.capture(1, options, binary=str(fake[0]))) == "too_large"


def test_a_record_that_grows_after_its_size_was_read_is_too_large(
    fake: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def grows(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        Path(command[command.index("--output") + 1]).write_bytes(b"{}")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def size_then_lower(path: str) -> int:
        monkeypatch.setattr(profiler, "MAX_OUTPUT_BYTES", 1)  # the size check passed; the read finds more
        return 1

    monkeypatch.setattr(os.path, "getsize", size_then_lower)
    assert code_of(lambda: profiler.capture(1, Options("record", 1), binary=str(fake[0]), run=grows)) == "too_large"


def test_timeouts_cover_the_duration_and_the_grace() -> None:
    assert profiler.timeout_of(Options("record", 40)) == 40 + profiler.GRACE_SECONDS
    assert profiler.timeout_of(Options("dump")) == profiler.GRACE_SECONDS


# --- the wire --------------------------------------------------------------------------------------------------------


def test_pack_and_unpack_round_trip_without_a_time_stamp() -> None:
    packed = profiler.pack(b"profile", Options("record"))
    assert (packed["format"], packed["bytes"]) == ("speedscope", 7)
    assert packed == profiler.pack(b"profile", Options("record"))  # gzip without mtime: the same bytes every time
    assert profiler.unpack(packed) == b"profile"
    assert profiler.pack(b"", Options("dump"))["format"] == "text"


def test_a_profile_one_device_request_cannot_carry_back_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    assert profiler.MAX_PACKED_BYTES == profiler.MAX_CHUNKS * profiler.CHUNK_BYTES
    monkeypatch.setattr(profiler, "MAX_PACKED_BYTES", 64)
    assert len(profiler.compress(b"a" * 10_000)) <= 64  # repetitive text packs small
    noise = bytes((i * 7919) % 251 for i in range(4096))
    assert code_of(lambda: profiler.compress(noise)) == "too_large"
    assert code_of(lambda: profiler.pack(noise, Options("dump"))) == "too_large"


def test_unpack_refuses_what_does_not_match() -> None:
    packed = profiler.pack(b"profile", Options("record"))
    bad = [
        {**packed, "data": "!!"},
        {**packed, "data": base64.b64encode(b"not gzip").decode()},
        {**packed, "bytes": 8},
        {**packed, "sha256": "0" * 64},
        {key: value for key, value in packed.items() if key != "data"},
    ]
    for item in bad:
        assert code_of(lambda item=item: profiler.unpack(item)) == "failed"
    big = {**profiler.pack(b"x" * 10, Options("dump"))}
    assert code_of(lambda: profiler.unpack(big, limit=5)) == "failed"
    assert gzip.decompress(base64.b64decode(packed["data"])) == b"profile"


def test_fields_text_names_keys_and_values() -> None:
    assert profiler.fields_text({"process": "control", "result": "ok"}) == "process=control result=ok"
