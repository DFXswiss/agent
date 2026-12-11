"""U-GST-orchestrator: a Telegram voice message for the claimed hosted orchestrator (ADR-835; ``POST
/v1/sessions/{id}/orchestrator/telegram/voice``, ``Orchestrator.telegram_voice``): only the claimed orchestrator's
running session gets it, the guest transcribes it (the engine is a fake here, ``test_transcribe`` has the real unit's
command line) and hands the transcript after the fixed first line to the tool exactly as a text, no transcript is
``request_invalid`` with its cause, and neither audio nor transcript reaches a command line, journal or log."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import string
import subprocess
import sys
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from agent_guest import orchestrator, transcribe
from agent_guest.config import GuestConfig
from agent_guest.control import ControlContext, ControlService
from agent_guest.control_routes import orchestrator as routes
from agent_guest.orchestrator import Orchestrator, Record
from agent_guest.state import Session
from agent_guest.transcribe import TranscribeFailed
from tests.platform.guest.conftest import SESSION_ID, ControlClient
from tests.platform.guest.orchestrator.conftest import KEYS, OTHER_ID, FakeTool, set_state
from tests.platform.guest.orchestrator.test_routes import claim
from tests.platform.guest.orchestrator.test_telegram import (
    ANSWER,
    COMMAND,
    PROMPT_ID,
    TASK_ID,
    ready,
    refused,
)

__all__ = ["ready"]  # the fixture of test_telegram: the claimed orchestrator of the idle session

AUDIO = b"OggS\x00fake-opus"
TRANSCRIPT = "Please look at the failing build, the secret word is zebra-quartz."
PATH = f"/v1/sessions/{SESSION_ID}/orchestrator/telegram/voice"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


BODY = {"audio": b64u(AUDIO), "prompt_id": PROMPT_ID}
ROOT = Path(__file__).resolve().parents[4]


def test_the_routes_bounds_follow_the_largest_audio() -> None:
    """The request schema's `maxLength` is exactly the base64url length of `transcribe.MAX_AUDIO_BYTES`, and the
    route's `VOICE_MAX_BODY` holds that audio with its JSON frame and little more: none of the three can change
    alone."""
    contract = ROOT / "contracts/guest/orchestrator-telegram-voice.request.json"
    schema = json.loads(contract.read_text(encoding="utf-8"))
    largest = len(b64u(b"\0" * transcribe.MAX_AUDIO_BYTES))
    assert largest == (4 * transcribe.MAX_AUDIO_BYTES + 2) // 3
    assert schema["properties"]["audio"]["maxLength"] == largest
    framed = len(json.dumps({"audio": "a" * largest, "prompt_id": PROMPT_ID}).encode())
    assert framed <= routes.VOICE_MAX_BODY < largest + 2 * 1024 * 1024


ALPHABET = string.ascii_uppercase + string.ascii_lowercase + string.digits + "-_"


@pytest.mark.parametrize("prefix", ["", "QUJD"])
def test_canonical_base64url_is_exactly_what_encodes_its_own_bytes(prefix: str) -> None:
    """`canonical_b64u` against the codec for every last character of every length mod 4: a text is canonical exactly
    when it has a length base64url can have and encoding its decoded bytes gives it back (no unused bits set)."""
    for length in range(1, 5):
        for last in ALPHABET:
            text = prefix + "A" * (length - 1) + last
            expected = length != 1 and b64u(orchestrator.b64u_decode(text)) == text
            assert routes.canonical_b64u(text) is expected, text


MEMORY_CHECK = """
import resource, sys
from pathlib import Path
from agent_guest.schema import SchemaSet
body = {"audio": "A" * int(sys.argv[2]), "prompt_id": sys.argv[3]}
assert SchemaSet(sys.argv[1]).errors("guest/orchestrator-telegram-voice.request.json", body) == []
status = Path("/proc/self/status")
if status.exists():
    print(next(line.split()[1] for line in status.read_text().splitlines() if line.startswith("VmHWM:")))
else:
    print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
"""
"""The peak of this process alone, in KiB. Not `ru_maxrss` on Linux: the kernel keeps the high-water mark of the
memory a process had before its `exec` - for the child of a pytest worker that is the worker's own peak, hundreds of
MB in a full CI shard - while `VmHWM` belongs to the memory of the new program only. macOS has no `/proc` and its
`ru_maxrss` counts in bytes and starts with the new program."""


def test_the_schema_check_of_the_largest_audio_stays_small() -> None:
    """The guest checks a request against its schema in the control process (`MemoryMax=2G`): the largest audio's body
    (27962027 characters) stays far below that. `common.json#/$defs/b64u` repeats a group of four characters, and
    Python's regex engine keeps state per pass of it - that pattern took the check from 86 MB to 866 MB; the schema's
    alphabet alone stays near the body's own size. In a subprocess, so the peak is this check's alone."""
    largest = len(b64u(b"\0" * transcribe.MAX_AUDIO_BYTES))
    assert largest == 27962027
    found = subprocess.run(
        [sys.executable, "-c", MEMORY_CHECK, str(ROOT / "contracts"), str(largest), PROMPT_ID],
        capture_output=True,
        check=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])},
    )
    peak_kib = int(found.stdout)  # `VmHWM` of the check's own program (`MEMORY_CHECK`)
    assert peak_kib < 300 * 1024, peak_kib


class FakeTranscriber:
    """The engine's double: the transcript, or the failure, of every call; the audio it got."""

    def __init__(self, transcript: str = TRANSCRIPT, fail: str | None = None) -> None:
        self.transcript = transcript
        self.fail = fail
        self.audio: list[bytes] = []
        self.during: list[Callable[[], None]] = []
        self.leftover_stops = 0

    def stop_leftovers(self) -> None:
        self.leftover_stops += 1

    def transcribe(self, audio: bytes) -> str:
        self.audio.append(audio)
        for action in self.during:
            action()
        if self.fail is not None:
            raise TranscribeFailed(self.fail)
        return self.transcript


@pytest.fixture
def engine(ready: Orchestrator) -> FakeTranscriber:
    found = FakeTranscriber()
    ready.transcriber = found
    return found


def test_the_transcript_goes_to_the_tool_as_the_text_after_the_fixed_line(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert engine.audio == [AUDIO]
    assert tool.calls[-1] == ("telegram-prompt", "--session")
    text = f"{transcribe.LINE}\n\n{TRANSCRIPT}"
    assert tool.inputs[-1] == {"session_id": SESSION_ID, "task_id": TASK_ID, "text": text, "prompt_id": PROMPT_ID}


@pytest.mark.parametrize("code", [transcribe.UNTRANSCRIBABLE, transcribe.VOICE_TOO_LONG])
def test_no_transcript_is_request_invalid_with_its_cause_and_sends_nothing(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool, code: str
) -> None:
    engine.fail = code
    calls = len(tool.calls)
    error = refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert (error.code, error.cause) == ("request_invalid", code)
    assert len(tool.calls) == calls


def test_another_session_is_not_found_and_nothing_is_transcribed(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram_voice(OTHER_ID, AUDIO, PROMPT_ID)).code == "not_found"
    ready._save(Record(SESSION_ID, "keys", KEYS, "x"))
    assert refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID)).code == "state_conflict"
    assert engine.audio == []
    assert len(tool.calls) == calls


def test_a_session_that_stopped_during_the_transcription_gets_nothing(
    ready: Orchestrator, engine: FakeTranscriber, context: ControlContext, tool: FakeTool
) -> None:
    """The transcription takes minutes: the session is checked again after it."""
    engine.during = [lambda: set_state(context, "stopping")]
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID)).code == "state_conflict"
    assert engine.audio == [AUDIO]
    assert len(tool.calls) == calls


def test_the_default_engine_is_the_sandboxed_unit(
    ready: Orchestrator, tool: FakeTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[FakeTranscriber] = []

    def factory() -> FakeTranscriber:
        made.append(FakeTranscriber())
        return made[-1]

    monkeypatch.setattr(transcribe, "LinuxTranscriber", factory)
    assert ready.transcriber is None
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert [engine.audio for engine in made] == [[AUDIO]]
    ready.stop_transcriptions()  # the leftovers too, by the same default engine
    assert [engine.leftover_stops for engine in made] == [0, 1]


def test_a_started_control_process_stops_the_leftover_transcriptions(
    guest_config: GuestConfig, tool: FakeTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start of the control process stops every transcription unit a former one left (`stop_transcriptions`): in
    the background (`spawn`), not in the start itself, started before the check of a stale orchestrator (which may take
    time), and under the bound of one transcription at a time - while a transcription runs, the stop waits for it, so
    it never stops a transcription of this process."""
    service = ControlService(guest_config, startup=[])
    context = service.start()
    try:
        jobs: list[Callable[[], None]] = []
        order: list[str] = []

        def spawn(job: Callable[[], None]) -> None:
            order.append("spawn")
            jobs.append(job)

        engine = FakeTranscriber()
        created = orchestrator.install(context, Orchestrator(context, tool, spawn=spawn, transcriber=engine))
        check = created.check

        def checked() -> None:
            order.append("check")
            check()

        monkeypatch.setattr(created, "check", checked)
        routes.startup(context)
        assert order == ["spawn", "check"]
        assert engine.leftover_stops == 0
        (job,) = jobs
        assert created._transcribing.acquire(blocking=False)  # a transcription runs
        stopper = threading.Thread(target=job, daemon=True)
        stopper.start()
        stopper.join(0.2)
        assert stopper.is_alive()
        assert engine.leftover_stops == 0
        created._transcribing.release()
        stopper.join(5)
        assert engine.leftover_stops == 1
    finally:
        service.stop()


@pytest.mark.parametrize(
    ("code", "expected"), [("prompt_taken", "id_conflict"), ("invalid_argument", "request_invalid")]
)
def test_a_refusal_of_the_tool_keeps_its_code_as_the_cause(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool, code: str, expected: str
) -> None:
    """A refusal after which the voice message never comes again drops its kept transcript."""
    tool.fail[COMMAND] = code
    error = refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert (error.code, error.cause) == (expected, code)
    assert ready._transcripts == {}


@pytest.mark.parametrize("code", ["hub_unreachable", "orchestrator_starting"])
def test_a_repeat_after_an_open_outcome_reuses_the_transcript(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool, code: str
) -> None:
    """An outcome the runner cannot know (`unavailable`), or one it holds the update for (`state_conflict`): the
    runner hands the same voice message over again, which is not transcribed again."""
    tool.fail[COMMAND] = code
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert list(ready._transcripts) == [PROMPT_ID]
    del tool.fail[COMMAND]
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert engine.audio == [AUDIO]
    assert tool.inputs[-1]["text"] == f"{transcribe.LINE}\n\n{TRANSCRIPT}"


def test_a_sent_prompt_keeps_its_transcript_for_the_repeat_of_a_lost_answer(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """The prompt went out, but its answer may be the one the runner lost: the transcript stays, the repeat sends the
    kept text without a new transcription, and the hub's `prompt_taken` drops it; a new hand-over then transcribes."""
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert list(ready._transcripts) == [PROMPT_ID]
    tool.fail[COMMAND] = "prompt_taken"
    error = refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert (error.code, error.cause) == ("id_conflict", "prompt_taken")
    assert engine.audio == [AUDIO]  # the repeat was not transcribed again
    assert tool.inputs[-1]["text"] == f"{transcribe.LINE}\n\n{TRANSCRIPT}"
    assert ready._transcripts == {}
    del tool.fail[COMMAND]
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert engine.audio == [AUDIO, AUDIO]


def test_a_kept_transcript_serves_for_at_most_its_time(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """A kept transcript is used for `TRANSCRIPT_KEEP_MAX_S` from its transcription (a repeat does not extend it);
    later it is dropped and the voice message transcribed again."""
    now = [100.0]
    ready.monotonic = lambda: now[0]
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    now[0] += orchestrator.TRANSCRIPT_KEEP_MAX_S - 1
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert engine.audio == [AUDIO]
    now[0] += 1
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert engine.audio == [AUDIO, AUDIO]
    assert ready._transcripts[PROMPT_ID][2] == now[0]  # kept anew


def test_every_expired_transcript_is_dropped_at_the_next_voice_message(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """The bound holds for all kept transcripts, not only for the `prompt_id` asked for: another voice message's
    transcript that reached `TRANSCRIPT_KEEP_MAX_S` is dropped at the next lookup or keep of any voice message; a
    younger one stays."""
    now = [100.0]
    ready.monotonic = lambda: now[0]
    first, second, third = (f"0193000a-0000-7000-8000-0000000002{n:02d}" for n in range(3))
    assert ready.telegram_voice(SESSION_ID, AUDIO, first) == ANSWER  # sent: kept for a repeat of a lost answer
    now[0] += 60
    assert ready.telegram_voice(SESSION_ID, AUDIO, second) == ANSWER
    assert list(ready._transcripts) == [first, second]
    now[0] += orchestrator.TRANSCRIPT_KEEP_MAX_S - 60  # the first one's time is up, the second one's not
    assert list(ready._transcripts) == [first, second]  # nothing runs between two voice messages
    assert ready.telegram_voice(SESSION_ID, AUDIO, third) == ANSWER
    assert list(ready._transcripts) == [second, third]
    assert len(engine.audio) == 3


def test_a_failed_call_of_the_transcription_is_unavailable_and_keeps_nothing(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """`transcribe.UNAVAILABLE` (the unit could not be run, did not start or ended with any other status) says nothing
    about the audio: `503 unavailable` with that cause, nothing sent and nothing kept, so the runner's repeat
    transcribes it again."""
    engine.fail = transcribe.UNAVAILABLE
    calls = len(tool.calls)
    error = refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert (error.code, error.cause) == ("unavailable", transcribe.UNAVAILABLE)
    assert (ready._transcripts, len(tool.calls)) == ({}, calls)
    engine.fail = None
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert engine.audio == [AUDIO, AUDIO]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (OSError("no systemd-run"), ("unavailable", transcribe.UNAVAILABLE)),
        # systemd-run could not start the unit, or the script failed by itself
        ((1, b""), ("unavailable", transcribe.UNAVAILABLE)),
        ((transcribe.EXIT_NO_TRANSCRIPT, b""), ("request_invalid", transcribe.UNTRANSCRIBABLE)),
        ((transcribe.EXIT_TOO_LONG, b""), ("request_invalid", transcribe.VOICE_TOO_LONG)),
    ],
    ids=["oserror", "exit_1", "no_transcript", "too_long"],
)
def test_the_unit_s_outcome_reaches_the_route_as_its_refusal(
    ready: Orchestrator, tool: FakeTool, answer: tuple[int, bytes] | BaseException, expected: tuple[str, str]
) -> None:
    """The real `LinuxTranscriber` with the unit's double: a unit that cannot be run or does not start (exit 1) holds
    the voice message (`unavailable`); the script's own codes settle it (`request_invalid`)."""

    def unit(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, answer[0], answer[1], b"")

    ready.transcriber = transcribe.LinuxTranscriber(run_command=unit)
    error = refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert (error.code, error.cause) == expected
    assert ready._transcripts == {}


def test_a_kept_transcript_is_cut_to_the_prompts_bound(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """A transcript longer than a prompt is kept as the prompt's text, already cut: no kept entry is larger than a
    prompt, and the repeat sends exactly that text."""
    engine.transcript = "x" * (transcribe.PROMPT_MAX * 2)
    tool.fail[COMMAND] = "hub_unreachable"
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    digest, kept, _kept_at = ready._transcripts[PROMPT_ID]
    assert len(kept) == transcribe.PROMPT_MAX
    assert kept == transcribe.prompt_text(engine.transcript)
    assert digest == hashlib.sha256(AUDIO).hexdigest()
    del tool.fail[COMMAND]
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert tool.inputs[-1]["text"] == kept
    assert len(engine.audio) == 1


def test_two_hand_overs_of_one_voice_message_never_run_at_once(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """A repeat of the same `prompt_id` while its hand-over runs (the runner gave up waiting) is `state_conflict` with
    the cause `voice_in_progress` and transcribes nothing; another voice message that needs a transcription meanwhile
    is `state_conflict` with the cause `transcriber_busy` (one transcription at a time) and transcribes nothing either,
    while one whose transcript is kept goes on; a finished hand-over, also a failed one, frees its ID and the
    transcriber."""
    other, kept = "0193000a-0000-7000-8000-0000000000a2", "0193000a-0000-7000-8000-0000000000a3"
    tool.fail[COMMAND] = "hub_unreachable"
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, kept))  # transcribed and kept, its prompt not sent
    del tool.fail[COMMAND]
    seen: list[tuple[str, str | None]] = []
    passed: list[dict[str, object]] = []

    def meanwhile() -> None:
        engine.during = []
        for prompt_id in (PROMPT_ID, other):
            error = refused(partial(ready.telegram_voice, SESSION_ID, AUDIO, prompt_id))
            seen.append((error.code, error.cause))
        passed.append(ready.telegram_voice(SESSION_ID, AUDIO, kept))  # needs no transcription

    engine.during = [meanwhile]
    assert ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID) == ANSWER
    assert seen == [
        ("state_conflict", orchestrator.VOICE_IN_PROGRESS),
        ("state_conflict", orchestrator.TRANSCRIBER_BUSY),
    ]
    assert passed == [ANSWER]
    assert len(engine.audio) == 2  # the kept one before, then the first one; the others transcribed nothing
    assert ready._voices == set()
    assert ready.telegram_voice(SESSION_ID, AUDIO, other) == ANSWER  # the transcriber is free again
    assert len(engine.audio) == 3
    engine.fail = transcribe.UNTRANSCRIBABLE  # other audio: the kept transcript of the first one does not serve it
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO + b"other", PROMPT_ID))
    assert ready._voices == set()
    assert not ready._transcribing.locked()  # a failed transcription frees the transcriber as well


def test_the_end_of_the_orchestrator_drops_every_kept_transcript(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """The user's content does not outlive the orchestrator it was for: its end (`_end`, here by the runner's
    `end_pairing`) drops every kept transcript at once, not only at the next voice message."""
    tool.fail[COMMAND] = "hub_unreachable"
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    del tool.fail[COMMAND]
    assert list(ready._transcripts) == [PROMPT_ID]
    record = ready.record()
    assert record is not None
    ready.end_pairing(SESSION_ID, record.pairing_id)
    assert ready.record() is None
    assert ready._transcripts == {}


def test_an_end_during_the_transcription_keeps_nothing(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    """The orchestrator ends while a voice message is transcribed (`end_pairing` from another thread): the transcript
    that comes after the end is not kept - it would outlive the orchestrator it was for - and nothing is sent."""
    record = ready.record()
    assert record is not None
    engine.during = [lambda: ready.end_pairing(SESSION_ID, record.pairing_id)]
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID)).code == "state_conflict"
    assert ready._transcripts == {}
    assert ready.record() is None
    assert len(tool.calls) == calls


def test_an_end_before_the_hash_of_the_audio_keeps_nothing(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orchestrator ends right after the first check of the record, before the audio's hash: the end counter was
    read with that check (`_telegram_task`), so the transcript is not kept and nothing is sent."""
    record = ready.record()
    assert record is not None

    def sha256(data: bytes) -> object:
        if data == AUDIO:
            ready.end_pairing(SESSION_ID, record.pairing_id)
        return hashlib.sha256(data)

    monkeypatch.setattr(orchestrator, "hashlib", type("Hashes", (), {"sha256": staticmethod(sha256)}))
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID)).code == "state_conflict"
    assert ready._transcripts == {}
    assert ready.record() is None
    assert len(tool.calls) == calls


def test_an_end_whose_tool_stop_fails_still_drops_every_kept_transcript(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_end` drops the kept transcripts first: a stop of the tool that fails leaves none behind, and the end is
    counted, so a transcription still running keeps nothing."""
    tool.fail[COMMAND] = "hub_unreachable"
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    del tool.fail[COMMAND]
    record = ready.record()
    assert record is not None
    assert list(ready._transcripts) == [PROMPT_ID]
    ends = ready._ends

    def broken() -> None:
        raise RuntimeError("the tool did not stop")

    monkeypatch.setattr(tool, "stop", broken)
    with pytest.raises(RuntimeError):
        ready._end(record)
    assert ready._transcripts == {}
    assert ready._ends == ends + 1


@pytest.mark.parametrize("fails", [False, True], ids=["replaced", "failed"])
def test_an_import_that_replaces_the_record_drops_every_kept_transcript(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool, fails: bool
) -> None:
    """`import_state` replaces the orchestrator's record (here a keys phase of the same pairing), or removes it when
    the import fails: every kept transcript goes with the record it was for."""
    tool.fail[COMMAND] = "hub_unreachable"
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    del tool.fail[COMMAND]
    record = ready.record()
    assert record is not None
    assert list(ready._transcripts) == [PROMPT_ID]
    ready._save(Record(SESSION_ID, "keys", {"pairing_id": record.pairing_id}))
    if fails:
        tool.fail["import"] = "tool_failed"
        assert refused(lambda: ready.import_state(SESSION_ID, {"pairing_id": record.pairing_id, "files": {}})).code == (
            "unavailable"
        )
        assert ready.record() is None
    else:
        ready.import_state(SESSION_ID, {"pairing_id": record.pairing_id, "files": {}})
        assert ready.record() == Record(SESSION_ID, "claimed", {"pairing_id": record.pairing_id})
    assert ready._transcripts == {}


def test_a_kept_transcript_serves_only_the_same_audio(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    tool.fail[COMMAND] = "hub_unreachable"
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO + b"other", PROMPT_ID))
    assert engine.audio == [AUDIO, AUDIO + b"other"]
    assert len(ready._transcripts) == 1


def test_a_session_that_stopped_during_the_transcription_keeps_it_for_the_repeat(
    ready: Orchestrator, engine: FakeTranscriber, context: ControlContext
) -> None:
    engine.during = [lambda: set_state(context, "stopping")]
    refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert list(ready._transcripts) == [PROMPT_ID]


def test_at_most_the_bound_of_transcripts_is_kept_the_oldest_dropped_first(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    tool.fail[COMMAND] = "hub_unreachable"
    ids = [f"0193000a-0000-7000-8000-0000000001{n:02d}" for n in range(orchestrator.TRANSCRIPTS_MAX + 2)]
    for prompt_id in [*ids, ids[-1]]:  # the last one again: kept once, as the newest
        refused(partial(ready.telegram_voice, SESSION_ID, AUDIO, prompt_id))
    assert list(ready._transcripts) == ids[2:]
    assert len(engine.audio) == len(ids)


def test_an_answer_of_the_tool_outside_the_voice_contract_is_unavailable(
    ready: Orchestrator, engine: FakeTranscriber, tool: FakeTool
) -> None:
    tool.answers[COMMAND] = {"ok": True, **ANSWER, "scope_seq": 0}
    error = refused(lambda: ready.telegram_voice(SESSION_ID, AUDIO, PROMPT_ID))
    assert (error.code, error.cause) == ("unavailable", "tool_failed")


# -- the control route -------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("orch", "session")
def test_the_route_over_the_control_socket(
    control_client: ControlClient, context: ControlContext, tool: FakeTool, orch: Orchestrator, session: Session
) -> None:
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (404, {"error": "not_found"})
    claim(control_client, context)
    orch.task = {SESSION_ID: TASK_ID}.get
    engine = FakeTranscriber()
    orch.transcriber = engine
    tool.answers[COMMAND] = {"ok": True, **ANSWER}
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (200, ANSWER)
    assert engine.audio == [AUDIO]
    orch._transcripts.clear()  # as after the repeat's `prompt_taken`: the next hand-over transcribes again
    engine.fail = transcribe.UNTRANSCRIBABLE
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid", "detail": {"cause": "untranscribable"}})
    engine.fail = transcribe.UNAVAILABLE
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (
        503,
        {"error": "unavailable", "detail": {"cause": "transcriber_unavailable"}},
    )
    engine.fail = None
    tool.fail[COMMAND] = "hub_unreachable"
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (503, {"error": "unavailable", "detail": {"cause": "hub_unreachable"}})
    # not canonical - a length base64url cannot have, or unused bits set in the last character: the schema admits the
    # alphabet, the route refuses it before it decodes, and the engine never runs
    for audio in ("AAAAA", "AB", "QUJDAB", "AAB", "QUJDAAB"):
        reply = control_client.request("POST", PATH, {"audio": audio, "prompt_id": PROMPT_ID})
        assert (reply.status, reply.json()) == (400, {"error": "request_invalid", "detail": {"pointers": ["/audio"]}})
    for body in (
        {},
        {"audio": BODY["audio"]},
        {"prompt_id": PROMPT_ID},
        {"audio": "", "prompt_id": PROMPT_ID},
        {"audio": "QUJD=", "prompt_id": PROMPT_ID},
        {"audio": "QU+/", "prompt_id": PROMPT_ID},
        {"audio": "AB", "prompt_id": PROMPT_ID},  # not canonical: unused bits of its last character set
        {**BODY, "text": "hi"},
        {"audio": 5, "prompt_id": PROMPT_ID},
        {"audio": BODY["audio"], "prompt_id": "not-a-uuid"},
    ):
        assert control_client.request("POST", PATH, body).status == 400, body
    assert len(engine.audio) == 4
    reply = control_client.request("POST", f"/v1/sessions/{OTHER_ID}/orchestrator/telegram/voice", BODY)
    assert reply.status == 404


@pytest.mark.usefixtures("orch", "session")
def test_audio_and_transcript_reach_no_journal_and_no_log(
    control_client: ControlClient,
    context: ControlContext,
    tool: FakeTool,
    orch: Orchestrator,
    capfd: pytest.CaptureFixture[str],
) -> None:
    claim(control_client, context)
    orch.task = {SESSION_ID: TASK_ID}.get
    orch.transcriber = FakeTranscriber()
    tool.answers[COMMAND] = {"ok": True, **ANSWER}
    assert control_client.request("POST", PATH, BODY).status == 200
    tool.fail[COMMAND] = "internal"
    assert control_client.request("POST", PATH, BODY).status == 503
    with context.journal.transaction() as db:
        dumped = "\n".join(db.iterdump())
    captured = capfd.readouterr()
    for place in (dumped, captured.out, captured.err):
        assert "zebra-quartz" not in place
        assert BODY["audio"] not in place
