"""The checkpoint of a session of the second agent program (ADR-1027, the owner's decision of 2026-12-14): the same
sealed path as the first program's - export, the runner's inspection, stage, restore -, with the rollout of its thread
as the conversation (``agent_guest.contexts``, ``agent_runner.contexts.archive``)."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from agent_guest import codex_runtime, contexts, sessions, shown, transcript
from agent_guest.control import ControlContext
from agent_guest.files import FilesError
from agent_guest.sandbox import unit
from agent_guest.schema import SchemaSet
from agent_guest.state import Session
from agent_runner.contexts import archive
from agent_runner.contexts.restore import compatible
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, TASK
from tests.platform.guest.sessions.test_contexts import (
    CID,
    OLD,
    PLACEHOLDER,
    Entry,
    context_json,
    entry,
    export,
    members,
    recorder,
    stage_raw,
    tar_of,
)

DAY = "sessions/2026/12/14"
ROLLOUT = f"{DAY}/rollout-2026-12-14T10-00-00-{CID}.jsonl"
OTHER = "0b7e2c1d-4a5f-4e3b-8c9d-1e2f3a4b5c6d"
CODEX = {"agent_kind": "codex-app-server", "agent_version": codex_runtime.CAPABILITY}


@pytest.fixture(autouse=True)
def quiet_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rollouts here are written just before the export: no settle time."""
    monkeypatch.setattr(contexts, "SETTLE_SECONDS", 0.0)


def line(value: dict[str, Any]) -> bytes:
    return json.dumps(value).encode() + b"\n"


def message(role: str, text: str) -> dict[str, Any]:
    kind = "input_text" if role == "user" else "output_text"
    content = [{"type": kind, "text": text}]
    return {"type": "response_item", "payload": {"type": "message", "role": role, "content": content}}


def call(name: str = "mcp__platform__get_context") -> dict[str, Any]:
    return {"type": "response_item", "payload": {"type": "function_call", "name": name, "call_id": "c1"}}


def meta(cwd: str) -> dict[str, Any]:
    return {"type": "session_meta", "payload": {"id": CID, "cwd": cwd}}


def conversation(work: Path) -> bytes:
    return (
        line(meta(str(work)))
        + line(message("user", "hello"))
        + line(call())
        + line({"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1"}})
        + line(message("assistant", f"I read {work}/a.txt"))
    )


def build_codex_session(
    manager: sessions.SessionManager,
    context: ControlContext,
    *,
    lines: bytes | None = None,
    state: str = "idle",
    thread: str | None = CID,
) -> Path:
    """A session of the second program with its state directory: the rollout of its thread, the rollout of another
    thread, the root's configuration and a log; returns its base."""
    base = Path(manager.paths.sessions_root, OLD)
    work = base / "work"
    work.mkdir(parents=True)
    state_dir = base / unit.CODEX_STATE_DIR
    day = state_dir / DAY
    day.mkdir(parents=True)
    (state_dir / ROLLOUT).write_bytes((conversation(work) if lines is None else lines) + b'{"type":"resp')
    (day / f"rollout-2026-12-14T09-00-00-{OTHER}.jsonl").write_bytes(line(message("user", "foreign")))
    (state_dir / unit.CODEX_CONFIG_TARGET).write_text("[root]\n")
    (state_dir / "log").mkdir()
    (state_dir / "log" / "codex-tui.log").write_text("log\n")
    (work / "a.txt").write_text("alpha\n")
    session = Session(
        id=OLD,
        uid=os.getuid(),
        token_sha256="0" * 64,
        state=state,
        workspace=str(work),
        claude_session_id=thread,
        created_at="2026-12-14T10:00:00.000Z",
    )
    context.state.save_session(session)
    identity = {"task_id": TASK, "parent_session_id": None, "depth": 0}
    manager._write_meta(OLD, {"identity": identity, "program": "codex-app-server"})
    return base


# -- the rules of the program's records ---------------------------------------------------------------------------


def test_the_records_of_a_turn_of_the_second_program() -> None:
    assert contexts.codex_facts(line(message("user", "x"))) == ("user", False)
    assert contexts.codex_facts(line(message("assistant", "x"))) == ("assistant", True)
    assert contexts.codex_facts(line(call())) == (None, False)
    for name in sorted(contexts.CODEX_CALLS):
        assert contexts.codex_facts(line({"type": "response_item", "payload": {"type": name}})) == (None, False)
    for other in (
        message("developer", "x"),
        {"type": "response_item", "payload": {"type": "message", "role": 3}},
        {"type": "response_item", "payload": {"type": "reasoning"}},
        {"type": "response_item", "payload": "x"},
        {"type": "event_msg", "payload": {"type": "message", "role": "user"}},
        meta("/w"),
    ):
        assert contexts.codex_facts(line(other)) == (None, None)
    assert contexts.codex_facts(b"not json") == (None, None)
    assert contexts.codex_facts(b"[1]") == (None, None)
    ended = [line(message("user", "x")), line(message("assistant", "y"))]
    assert contexts.codex_has_turn(ended)
    assert not contexts.codex_has_turn([line(message("user", "x")), line(call())])
    assert contexts.codex_turn_ended(reversed(ended))
    assert not contexts.codex_turn_ended(reversed([*ended, line(call())]))
    assert contexts.codex_turn_ended(reversed([*ended, line(meta("/w"))]))  # no message after it: still ended
    assert not contexts.codex_turn_ended([])


def test_the_rollout_of_a_thread_is_found_in_its_dated_place_only(tmp_path: Path) -> None:
    base = tmp_path / "base"
    state_dir = base / unit.CODEX_STATE_DIR
    base.mkdir()
    fd = os.open(base, os.O_RDONLY)
    try:
        assert contexts.rollout(fd, CID, os.getuid()) is None  # no state directory
        (state_dir / DAY).mkdir(parents=True)
        assert contexts.rollout(fd, CID, os.getuid()) is None  # no rollout
        (state_dir / ROLLOUT).write_text("{}\n")
        newer = f"sessions/2026/12/15/rollout-2026-12-15T08-00-00-{CID}.jsonl"
        (state_dir / "sessions/2026/12/15").mkdir()
        (state_dir / newer).write_text("{}\n")
        # what is never a rollout of the thread: another thread, a wrong name, a wrong place, a link, a directory
        (state_dir / f"{DAY}/rollout-2026-12-14T10-00-00-{OTHER}.jsonl").write_text("{}\n")
        (state_dir / f"{DAY}/rollout-{CID}.jsonl").write_text("{}\n")
        (state_dir / "sessions/2026/12/16").mkdir()
        os.symlink(state_dir / ROLLOUT, state_dir / f"sessions/2026/12/16/rollout-2026-12-16T00-00-00-{CID}.jsonl")
        (state_dir / f"sessions/2026/12/17/rollout-2026-12-17T00-00-00-{CID}.jsonl").mkdir(parents=True)
        (state_dir / f"sessions/x/12/14/rollout-2026-12-14T10-00-00-{CID}.jsonl").parent.mkdir(parents=True)
        (state_dir / f"sessions/x/12/14/rollout-2026-12-14T10-00-00-{CID}.jsonl").write_text("{}\n")
        (state_dir / "sessions/2027").write_text("a file where a year belongs\n")
        os.symlink(state_dir / "sessions/2026", state_dir / "sessions/2028")  # a link where a year belongs
        assert contexts.rollout(fd, CID, os.getuid()) == newer  # the newest of the thread
        assert contexts.rollout(fd, CID, os.getuid() + 1) is None  # another user's files are never the conversation
        assert contexts.rollout(fd, OTHER, os.getuid()) == f"{DAY}/rollout-2026-12-14T10-00-00-{OTHER}.jsonl"
        assert contexts._open_rollout(fd, None, os.getuid()) is None
        assert contexts._open_rollout(fd, "sessions/missing/x.jsonl", os.getuid()) is None
        assert contexts._open_rollout(fd, f"{DAY}/missing.jsonl", os.getuid()) is None
        assert contexts._open_rollout(fd, ROLLOUT, os.getuid() + 1) is None
        opened = contexts._open_rollout(fd, ROLLOUT, os.getuid())
        assert opened is not None
        os.close(opened)
    finally:
        os.close(fd)


# -- export -------------------------------------------------------------------------------------------------------


def test_the_export_holds_only_the_threads_rollout_and_the_workspace(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, schemas: SchemaSet
) -> None:
    base = build_codex_session(manager, context)
    reply = export(control_client)
    assert reply.status == 200, reply.body
    found = members(reply.body)
    # never the root's configuration, the log, another thread's rollout or anything else of the state directory (and,
    # since the ADR-072 addendum of 2026-12-12, no workspace)
    assert list(found) == ["context.json", f"transcript/{ROLLOUT}"]
    described = json.loads(found["context.json"])
    assert schemas.errors("guest/session-context-export.response.json", described) == []
    assert {key: described[key] for key in ("agent_kind", "agent_version", "claude_session_id")} == {
        **CODEX,
        "claude_session_id": CID,
    }
    assert described["transcript_files"] == [ROLLOUT]
    assert described["cwd"] == str(base / "work")
    rollout = found[f"transcript/{ROLLOUT}"]
    assert rollout == conversation(base / "work")  # the incomplete last line is cut, nothing else changes
    # the runner's inspection of the same archive: the conversation is the rollout, and it waits for input
    inspected = archive.inspect(io.BytesIO(reply.body), archive.limits_for(1 << 30, 1 << 30))
    assert (inspected.agent_kind, inspected.claude_session_id) == ("codex-app-server", CID)
    assert inspected.turn_ended is True
    assert inspected.conversation_sha256 == hashlib.sha256(rollout).hexdigest()
    assert inspected.max_version is None
    assert compatible(inspected, None, "codex-app-server")
    assert compatible(inspected, "0.0.1", "codex-app-server")  # no version rule of the transcript
    assert not compatible(inspected, None)  # never into a session of the first program
    assert not compatible(inspected, None, "antigravity-cli")


@pytest.mark.parametrize(
    "lines",
    [line(message("user", "hello")), line(message("user", "hello")) + line(call()), b""],
    ids=["no-answer", "a-call-only", "empty"],
)
def test_a_rollout_without_a_complete_turn_is_a_state_conflict(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, lines: bytes
) -> None:
    build_codex_session(manager, context, lines=lines, state="working")  # exported at once, no wait for an answer
    reply = export(control_client)
    assert (reply.status, reply.json()["error"]) == (409, "state_conflict")


def test_a_session_without_its_rollout_or_thread_is_a_state_conflict(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    base = build_codex_session(manager, context)
    (base / unit.CODEX_STATE_DIR / ROLLOUT).unlink()
    assert export(control_client).json()["error"] == "state_conflict"
    context.state.save_session(
        Session(OLD, os.getuid(), "0" * 64, "idle", str(base / "work"), None, "2026-12-14T10:00:00.000Z")
    )
    assert export(control_client).json()["error"] == "state_conflict"


def test_a_working_session_is_exported_at_once_and_an_idle_one_waits_for_the_answer(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    base = build_codex_session(manager, context, lines=line(message("user", "hi")) + line(message("assistant", "a")))
    session = context.state.session(OLD)
    assert session is not None
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    fd = os.open(base, os.O_RDONLY)
    try:
        found = contexts.codex_conversation(contexts.rollout(fd, CID, os.getuid()), os.getuid())
        clock = contexts.Settle(state=lambda: "idle", monotonic=lambda: now[0], sleep=sleep)
        contexts.settle(fd, session, "", clock, found)  # the last record is an answer: at once
        assert now[0] == 0.0
        with (base / unit.CODEX_STATE_DIR / ROLLOUT).open("ab") as rollout:
            rollout.write(b"\n" + line(call()))  # ends the cut line, then a complete call
        contexts.settle(fd, session, "", clock, found)  # a call after it: waits until the bound
        assert now[0] >= contexts.SETTLE_MAX_SECONDS
    finally:
        os.close(fd)


def test_the_export_route_names_the_first_program_for_its_sessions(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A session without a recorded program is the first program's: its export is the Claude transcript (none
    here)."""
    build_codex_session(manager, context)
    manager._write_meta(OLD, {"identity": {"task_id": TASK, "parent_session_id": None, "depth": 0}})
    assert export(control_client).json()["error"] == "state_conflict"


# -- pictures -------------------------------------------------------------------------------------------------------

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"


def screenshot_output() -> dict[str, Any]:
    """A tool's screenshot as the pinned version writes it: a ``function_call_output`` whose output holds an
    ``input_image`` content item with a data URL."""
    items = [{"type": "input_text", "text": "the page"}, {"type": "input_image", "image_url": PNG, "detail": "auto"}]
    return {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": items}}


def pictured(work: Path) -> bytes:
    """A rollout with pictures: a screenshot of a tool, a picture of the user's message and a data URL in a text."""
    user = message("user", "look")
    user["payload"]["content"].append({"type": "input_image", "image_url": PNG})
    return (
        line(meta(str(work)))
        + line(user)
        + line(call("mcp__platform__browser_screenshot"))
        + line(screenshot_output())
        + line(message("assistant", f"I saw {PNG} in {work}"))
    )


def test_a_rollout_line_loses_its_pictures_in_the_programs_own_shape() -> None:
    """Review 1 of #1072: the pinned version stores a picture as an ``input_image`` item; the checkpoint keeps the
    item's place as an ``input_text`` item with the placeholder, and every data URL left in a text becomes it too."""
    cleaned = contexts.rollout_without_pictures(line(screenshot_output()), PLACEHOLDER)
    assert cleaned.endswith(b"\n")
    assert json.loads(cleaned)["payload"]["output"] == [
        {"type": "input_text", "text": "the page"},
        {"type": "input_text", "text": PLACEHOLDER},
    ]
    text = json.loads(contexts.rollout_without_pictures(line(message("assistant", f"a {PNG} b")), PLACEHOLDER))
    assert text["payload"]["content"][0]["text"] == f"a {PLACEHOLDER} b"
    plain = line(message("assistant", "no picture"))
    assert contexts.rollout_without_pictures(plain, PLACEHOLDER) is plain  # untouched, not rewritten
    named = line(message("assistant", "the word input_image only"))
    assert contexts.rollout_without_pictures(named, PLACEHOLDER) is named  # a mark, but no picture
    assert contexts.rollout_without_pictures(b'{"input_image": broken\n', PLACEHOLDER) == b""  # not checkable
    assert contexts.rollout_without_pictures(b"[" * 100_000 + b"data:image/\n", PLACEHOLDER) == b""
    # the first program's rule does not see these pictures: the reason of this one
    assert b"base64," in transcript.without_pictures(line(screenshot_output()), PLACEHOLDER)


def test_a_checkpoint_of_the_second_program_holds_no_picture_and_restores_its_thread(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """ADR-072 addendum 2026-12-12 (a checkpoint holds no picture) for the second program: the screenshot of a tool,
    the picture of a message and a data URL in a text leave the export; every line stays JSON of the program's own
    shape, the turn stays complete, and the staged and restored rollout is the thread a resume continues."""
    build_codex_session(manager, context, lines=pictured(Path(manager.paths.sessions_root, OLD, "work")))
    reply = export(control_client)
    assert reply.status == 200, reply.body
    rollout = members(reply.body)[f"transcript/{ROLLOUT}"]
    assert b"base64," not in rollout
    assert b"input_image" not in rollout
    records = [json.loads(item) for item in rollout.splitlines()]
    assert len(records) == 5  # no line left out
    assert records[3]["payload"]["output"][1] == {"type": "input_text", "text": PLACEHOLDER}
    assert records[1]["payload"]["content"][1] == {"type": "input_text", "text": PLACEHOLDER}
    assert PLACEHOLDER in records[4]["payload"]["content"][0]["text"]
    assert contexts.codex_has_turn(rollout.splitlines())
    inspected = archive.inspect(io.BytesIO(reply.body), archive.limits_for(1 << 30, 1 << 30))
    assert inspected.turn_ended
    # stage and restore: the rollout without pictures is the thread of the new sandbox
    assert stage_raw(control_client, reply.body).status == 200
    staged = contexts.staged(manager.paths.sessions_root, SESSION)
    assert staged is not None
    new = sandbox_of(manager)
    contexts.restore(staged, str(new), recorder([]))
    restored = (new / unit.CODEX_STATE_DIR / ROLLOUT).read_bytes()
    assert b"base64," not in restored
    assert restored == rollout  # the new sandbox is shown under the old name: no byte of the thread changes
    fd = os.open(new, os.O_RDONLY)
    try:
        assert contexts.rollout(fd, CID, os.getuid()) == ROLLOUT  # what `thread/resume` names as its `path`
    finally:
        os.close(fd)


RECORDED = Path(__file__).parent / "fixtures" / "rollout-pictures-0.166.0.jsonl"
"""A rollout the pinned version (0.166.0) wrote for one turn that took a screenshot through the guest's MCP server, with
a model that takes pictures (probe for Review 2 of #1072): the raw MCP result in the ``McpToolCall`` item of an
``event_msg`` ``item_completed`` record and the picture of the ``function_call_output`` as an ``input_image``."""
SHOT = "iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEElEQVR4nGP4z8AARwzEcQCukw/x0F8jngAAAABJRU5ErkJggg=="
"""The base64 of the screenshot in the recorded rollout."""


def test_the_recorded_rollout_of_the_pinned_version_loses_every_picture() -> None:
    """Review 2 of #1072: the pinned version keeps the raw MCP result (``{"type":"image","data":...}``) in its records,
    not only the ``input_image`` of the tool's output - both leave the checkpoint in their own shape, every other line
    stays byte for byte, and the turn stays complete."""
    lines = RECORDED.read_bytes().splitlines(keepends=True)
    assert sum(SHOT.encode() in line for line in lines) == 2
    cleaned = [contexts.rollout_without_pictures(line, PLACEHOLDER) for line in lines]
    assert all(cleaned)  # no line left out
    assert not any(SHOT[:24].encode() in line or b"data:image/" in line for line in cleaned)
    records = [json.loads(line) for line in cleaned]
    [mcp_call] = [r for r in records if (r.get("payload") or {}).get("item", {}).get("type") == "McpToolCall"]
    assert mcp_call["payload"]["item"]["result"]["content"][1] == {"type": "text", "text": PLACEHOLDER}
    assert mcp_call["payload"]["item"]["result"]["content"][0]["type"] == "text"  # the tool's text stays
    [output] = [r for r in records if (r.get("payload") or {}).get("type") == "function_call_output"]
    assert output["payload"]["output"][2] == {"type": "input_text", "text": PLACEHOLDER}
    untouched = [(line, clean) for line, clean in zip(lines, cleaned, strict=True) if SHOT.encode() not in line]
    assert all(line is clean for line, clean in untouched)
    assert contexts.codex_has_turn(cleaned)


def record(payload: dict[str, Any], kind: str = "event_msg") -> bytes:
    return line({"timestamp": "2026-12-14T10:00:00.000Z", "type": kind, "payload": payload})


@pytest.mark.parametrize(
    ("dirty", "where"),
    [
        # the legacy history's end of an MCP call, its result in an `Ok`
        (
            record(
                {
                    "type": "mcp_tool_call_end",
                    "call_id": "c1",
                    "result": {"Ok": {"content": [{"type": "image", "data": SHOT, "mimeType": "image/png"}]}},
                }
            ),
            ("payload", "result", "Ok", "content", 0),
        ),
        # a generated picture (the feature is off; a rollout of an older configuration may hold one), here a bitmap
        # whose base64 no signature of `PICTURE_SIGNATURES` names: only the rule of its record finds it
        (
            record(
                {"type": "image_generation_call", "id": "ig_1", "status": "completed", "result": "Qk0" + "A" * 60},
                "response_item",
            ),
            ("payload", "result"),
        ),
    ],
    ids=["mcp_tool_call_end", "image_generation_call"],
)
def test_every_shape_of_a_picture_the_program_writes_leaves(dirty: bytes, where: tuple[Any, ...]) -> None:
    cleaned = contexts.rollout_without_pictures(dirty, PLACEHOLDER)
    assert SHOT[:24].encode() not in cleaned
    assert b"Qk0AAAA" not in cleaned
    value: Any = json.loads(cleaned)
    for key in where:
        value = value[key]
    assert value in ({"type": "text", "text": PLACEHOLDER}, PLACEHOLDER)


def test_base64_of_a_picture_in_any_text_or_record_leaves_and_what_cannot_be_cleaned_is_left_out() -> None:
    """Fail closed (Review 2 of #1072): the text preview of an oversized result that cut a picture's JSON, and a record
    of a kind no rule names, lose the base64 run of a picture; a line that would keep one - a run or a data URL of a
    picture in base64 in a key, as no JSON - is left out of the checkpoint."""
    preview = '{"content":[{"type":"image","data":"' + SHOT + "...(truncated)"
    shown = record({"type": "item_completed", "text": preview})
    cut = json.loads(contexts.rollout_without_pictures(shown, PLACEHOLDER))
    assert cut["payload"]["text"] == '{"content":[{"type":"image","data":"' + PLACEHOLDER + "...(truncated)"
    jpeg = "/9j/4AAQSkZJRgABAQAAAQABAAD" + "B" * 64
    other = json.loads(contexts.rollout_without_pictures(record({"type": "future_kind", "blob": jpeg}), PLACEHOLDER))
    assert other["payload"]["blob"] == PLACEHOLDER
    for gif in ("R0lGODlh" + "A" * 40, "UklGR" + "B" * 40):
        assert gif not in contexts.rollout_without_pictures(record({"type": "x", "v": gif}), PLACEHOLDER).decode()
    assert contexts.rollout_without_pictures(record({"type": "x", SHOT: 1}), PLACEHOLDER) == b""  # in a key
    assert contexts.rollout_without_pictures(record({"type": "x", "data:image/gif;base64,R0": 1}), PLACEHOLDER) == b""
    assert contexts.rollout_without_pictures(b"{" + SHOT.encode() + b"\n", PLACEHOLDER) == b""  # no JSON


@pytest.mark.parametrize(
    "text",
    [
        "background: url('data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22/>')",
        "a data URL starts with data:image/ and names its type",
        "data:image/svg+xml;utf8,<svg/>",
    ],
    ids=["css_svg", "prose", "svg_utf8"],
)
@pytest.mark.parametrize("role", ["user", "assistant"])
def test_a_mention_of_a_data_url_that_is_no_picture_keeps_its_record(text: str, role: str) -> None:
    """Review 2 of #1138: only a data URL of a picture in base64 is a picture (ADR-072 addendum 2026-12-12 point 2, the
    first program's rule); a prompt or a final answer that only mentions ``data:image/`` stays byte for byte, in the
    message and in a record of a kind no rule names."""
    for kept in (line(message(role, text)), record({"type": "x", "text": text, "data:image/": 1})):
        assert contexts.rollout_without_pictures(kept, PLACEHOLDER) is kept
    changed = line(message(role, f"{text} {PNG}"))
    cleaned = json.loads(contexts.rollout_without_pictures(changed, PLACEHOLDER))
    assert cleaned["payload"]["content"][0]["text"] == f"{text} {PLACEHOLDER}"
    # no false alarm: an image object without a payload and a short run stay as they are
    link = record({"type": "x", "content": [{"type": "image", "url": "https://example.com/a.png"}], "id": "/9j/abc"})
    assert contexts.rollout_without_pictures(link, PLACEHOLDER) is link


@pytest.mark.parametrize("key", [SHOT, "data:image/png;base64,AAAA"], ids=["picture_run", "data_url"])
def test_a_line_the_cleaning_changed_but_that_still_holds_a_picture_is_left_out(key: str) -> None:
    """Fail closed after the cleaning: the ``input_image`` item of the record is replaced, but a picture in a
    key - which no rule rewrites - stays in the line written again, so the whole line is left out."""
    picture = {"type": "input_image", "image_url": "data:image/png;base64," + SHOT}
    both = record({"type": "message", "content": [picture], key: 1}, "response_item")
    assert contexts.rollout_without_pictures(both, PLACEHOLDER) == b""


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "image_generation_call", "id": "ig_1", "status": "in_progress"},
        {"type": "image_generation_call", "id": "ig_1", "status": "failed", "result": None},
    ],
    ids=["without_result", "null_result"],
)
def test_a_generated_picture_without_a_result_gets_no_placeholder(payload: dict[str, Any]) -> None:
    """Only a ``result`` text is a picture: a call without one, or with ``null``, stays as the program wrote it."""
    unchanged = record(payload, "response_item")
    assert contexts.rollout_without_pictures(unchanged, PLACEHOLDER) is unchanged
    assert PLACEHOLDER.encode() not in contexts.rollout_without_pictures(unchanged, PLACEHOLDER)


def test_a_checkpoint_of_the_recorded_rollout_holds_no_picture(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """The whole sealed path with the pinned version's own lines: export, the runner's inspection, stage, restore."""
    build_codex_session(manager, context, lines=RECORDED.read_bytes())
    reply = export(control_client)
    assert reply.status == 200, reply.body
    assert SHOT[:24].encode() not in reply.body
    assert b"data:image/" not in reply.body
    inspected = archive.inspect(io.BytesIO(reply.body), archive.limits_for(1 << 30, 1 << 30))
    assert inspected.turn_ended
    assert stage_raw(control_client, reply.body).status == 200
    staged = contexts.staged(manager.paths.sessions_root, SESSION)
    assert staged is not None
    new = sandbox_of(manager)
    contexts.restore(staged, str(new), recorder([]))
    assert SHOT[:24].encode() not in (new / unit.CODEX_STATE_DIR / ROLLOUT).read_bytes()


# -- stage and restore ----------------------------------------------------------------------------------------------


def sandbox_of(manager: sessions.SessionManager) -> Path:
    """The new session's sandbox: its directories and the root's configuration placeholder in its state directory."""
    base = Path(manager.paths.sessions_root, SESSION)
    for sub in ("work", "home", unit.CODEX_STATE_DIR):
        (base / sub).mkdir(parents=True)
    (base / unit.CODEX_STATE_DIR / unit.CODEX_CONFIG_TARGET).write_text("")
    return base


def test_stage_and_restore_put_the_rollout_back_and_hand_over_only_its_directory(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    old = build_codex_session(manager, context)
    raw = export(control_client).body
    assert stage_raw(control_client, raw).status == 200
    staged = contexts.staged(manager.paths.sessions_root, SESSION)
    assert staged is not None
    assert staged.context["agent_kind"] == "codex-app-server"
    base = sandbox_of(manager)
    state_dir = base / unit.CODEX_STATE_DIR
    (state_dir / DAY).mkdir(parents=True)
    (state_dir / ROLLOUT).write_text("stale\n")  # a rollout of the same name is replaced
    seen: list[Entry] = []
    contexts.restore(staged, str(base), recorder(seen))
    restored = (state_dir / ROLLOUT).read_bytes()
    # the thread keeps the work directory it was recorded with: the new sandbox is shown under the old name
    assert restored == conversation(old / "work")
    assert shown.read_root(str(base)) == OLD
    assert (base / transcript.BASELINE_FILE).exists()
    assert (state_dir / unit.CODEX_CONFIG_TARGET).read_text() == ""  # the root's placeholder stays as it was
    assert entry(state_dir / "sessions") in seen
    assert entry(state_dir / ROLLOUT) in seen
    assert entry(state_dir / unit.CODEX_CONFIG_TARGET) not in seen  # never handed to the session user
    assert entry(base / "home" / ".claude") not in seen


def test_a_restore_without_a_rollout_hands_over_no_state_directory(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    (staging / "work").mkdir(parents=True)
    (staging / transcript.BASELINE_FILE).write_text("{}")
    base = tmp_path / "srv" / SESSION
    for sub in ("work", "home", unit.CODEX_STATE_DIR):
        (base / sub).mkdir(parents=True)
    seen: list[Entry] = []
    found = contexts.Staged(str(staging), {"agent_kind": "codex-app-server", "cwd": str(base / "work")})
    contexts.restore(found, str(base), recorder(seen))
    assert not (base / unit.CODEX_STATE_DIR / "sessions").exists()
    assert [name for _, name in seen] == ["work"]


def test_a_restore_refuses_a_link_where_it_needs_a_dated_directory(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    (staging / "transcript" / DAY).mkdir(parents=True)
    (staging / "transcript" / ROLLOUT).write_text("{}\n")
    base = tmp_path / "srv" / SESSION
    for sub in ("work", "home", unit.CODEX_STATE_DIR):
        (base / sub).mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, base / unit.CODEX_STATE_DIR / "sessions")
    found = contexts.Staged(str(staging), {"agent_kind": "codex-app-server", "cwd": str(base / "work")})
    with pytest.raises(NotADirectoryError):
        contexts.restore(found, str(base), recorder([]))
    assert list(outside.iterdir()) == []  # nothing was moved through the link


@pytest.mark.parametrize(
    "items",
    [
        ((f"transcript/{DAY}/rollout-2026-12-14T10-00-00-{OTHER}.jsonl", b"{}\n"),),  # another thread
        ((f"transcript/{DAY}/rollout-{CID}.jsonl", b"{}\n"),),  # not the program's name
        ((f"transcript/sessions/x/12/14/rollout-2026-12-14T10-00-00-{CID}.jsonl", b"{}\n"),),  # no date
        ((f"transcript/{ROLLOUT}", None),),  # a directory with the rollout's name
        (("transcript/sessions/2026", b"x"),),  # a file where a year belongs
        (("transcript/sessions", b"x"),),
        ((f"transcript/projects/-k/{CID}.jsonl", b"{}\n"),),  # the first program's layout
        (("transcript/config.toml", b"x"),),  # never the configuration
    ],
)
def test_stage_refuses_anything_but_the_threads_rollout(
    manager: sessions.SessionManager, control_client: ControlClient, items: tuple[tuple[str, bytes | None], ...]
) -> None:
    raw = tar_of(("context.json", context_json(**CODEX, transcript_files=[ROLLOUT])), *items)
    reply = stage_raw(control_client, raw)
    assert reply.json()["error"] == "request_invalid", reply.body
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None


def test_stage_accepts_the_threads_rollout_and_refuses_an_unknown_agent_kind(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    rollout = (f"transcript/{ROLLOUT}", line(message("user", "x")))
    accepted = stage_raw(control_client, tar_of(("context.json", context_json(**CODEX)), rollout))
    assert accepted.status == 200, accepted.body
    unknown = tar_of(("context.json", context_json(agent_kind="other-program")), rollout)
    assert stage_raw(control_client, unknown).json()["error"] == "request_invalid"
    with pytest.raises(FilesError):
        contexts.check_context(context_json(agent_kind="other-program"))
    assert contexts.check_context(context_json())["agent_kind"] == "claude-code"
    without = json.loads(context_json())
    del without["agent_kind"]
    assert "agent_kind" not in contexts.check_context(json.dumps(without).encode())  # an older archive
