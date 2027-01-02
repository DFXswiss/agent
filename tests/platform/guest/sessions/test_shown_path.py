"""U-GST-shown: a conversation restored from its archive keeps its work directory (ADR-072 amendment of 2027-01-02,
ADR-5806 step 5; 05-runner.md sections 4.3 and 6.3).

The new session's directory on disk is its own; its program sees it under the ID of the session the conversation's
paths come from (``agent_guest.shown``). These tests run the guest's own path: export, stage, restore and start, then
what the control process does with the paths such a program hands over. The byte rewrite an archive of another form
still gets is covered by ``test_contexts.py``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from agent_guest import contexts, draftpr, sessions, shown
from agent_guest.control import ControlContext
from agent_guest.control_routes import hooks as control_hooks
from agent_guest.hook_summary import HookSummaries
from agent_guest.limits import HookLimits
from agent_guest.policy import Policy
from agent_guest.sandbox import unit
from agent_guest.state import Session, StateError
from agent_guest.transcript import cwd_key
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION
from tests.platform.guest.sessions.test_codex_lifecycle import FakeLauncher, codex_request, enable, state_of, wait_for
from tests.platform.guest.sessions.test_contexts import (
    CID,
    OLD,
    assistant,
    build_session,
    context_json,
    export,
    line,
    members,
    prompt,
    restore_request,
    stage_raw,
    staged_from_export,
    tar_of,
)

THIRD = "01a1ee56-5e00-7003-8f1b-340691d99fc0"
FOREIGN = "01a1ee56-5e00-7003-8f1b-340691d99fd0"


@pytest.fixture(autouse=True)
def quiet_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The transcripts here are written just before the export: no settle time (``test_settle.py`` covers it)."""
    monkeypatch.setattr(contexts, "SETTLE_SECONDS", 0.0)


def restored(manager: sessions.SessionManager, context: ControlContext, client: ControlClient) -> tuple[Path, Path]:
    """The session ``SESSION`` restored from the checkpoint of ``OLD``: (directory of ``OLD``, its own)."""
    old, base = staged_from_export(manager, context, client)
    reply = client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    return old, base


def at_rest(manager: sessions.SessionManager, context: ControlContext, state: str) -> Session:
    """The restored session stopped and in ``state``. A ``suspended`` one keeps its account, which the next start
    checks; any other is the test user's, as its files are (``build_session`` leaves one the same way)."""
    manager.stop(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    uid = session.uid if state == "suspended" else os.getuid()
    resting = Session(SESSION, uid, "0" * 64, state, session.workspace, CID, "2026-11-21T10:00:00.000Z")
    context.state.save_session(resting)
    return resting


def staged_record(manager: sessions.SessionManager, session_id: str) -> tuple[contexts.Staged, str | None]:
    found = contexts.staged(manager.paths.sessions_root, session_id)
    assert found is not None
    return found, shown.read_root(found.path)


def test_a_chain_of_restores_keeps_the_first_work_directory_and_rewrites_nothing(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A -> B -> C: the checkpoint of the restored session names the work directory of the first one, its conversation
    is the bytes the first one wrote, and so is what is staged for the third session."""
    old, base = restored(manager, context, control_client)
    seen = old / "work"
    key = cwd_key(str(seen))
    first = (old / "home" / ".claude" / "projects" / key / f"{CID}.jsonl").read_bytes()
    complete = first[: first.rindex(b"\n") + 1]
    session = at_rest(manager, context, "idle")
    assert session.workspace == str(base / "work")  # the control process keeps working on the directory on disk
    conversation = base / "home" / ".claude" / "projects" / key / f"{CID}.jsonl"
    written = conversation.stat().st_mtime
    assert contexts.waits_for_input(session, 60, wall=lambda: written + 61)  # found under the shown key
    reply = export(control_client, SESSION)
    assert reply.status == 200, reply.body
    found = members(reply.body)
    head = json.loads(found["context.json"])
    assert (head["session_id"], head["cwd"]) == (SESSION, str(seen))
    assert found[f"transcript/projects/{key}/{CID}.jsonl"] == complete
    assert not [name for name in found if cwd_key(str(base / "work")) in name]

    real = contexts.replace_bytes

    def only_the_own_name(path: str, pairs: Sequence[tuple[bytes, bytes]]) -> None:
        # the archived session's own directory, which this conversation does not name, is the only text looked for
        assert [pair for pair in pairs if pair[0] != pair[1]] == [(f"{base}/".encode(), f"{old}/".encode())]
        real(path, pairs)

    monkeypatch.setattr(contexts, "replace_bytes", only_the_own_name)
    assert stage_raw(control_client, reply.body, THIRD).status == 200
    staging, root = staged_record(manager, THIRD)
    assert root == OLD
    assert Path(staging.path, "transcript", "projects", key, f"{CID}.jsonl").read_bytes() == complete
    assert contexts.staged_base(staging, str(base.parent / THIRD)) == str(old)


def test_a_path_by_the_restored_sessions_own_name_is_the_shown_one_after_the_next_restore(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """The runner names a file it placed for the window by the session's own directory. A unit binds that name only
    while it is its own, so the next stage writes the shown one in its place, once: the program of the third session
    still reads the file, and a further restore finds nothing to replace."""
    old, base = restored(manager, context, control_client)
    seen = str(old / "work")
    place = "attachments/window-1/note.txt"
    conversation = base / "home" / ".claude" / "projects" / cwd_key(seen) / f"{CID}.jsonl"
    before = conversation.read_bytes()
    placed = line(prompt(f"look at {base}/work/{place}", seen)) + line(assistant("msg_2", "I did", seen))
    conversation.write_bytes(before + placed)
    at_rest(manager, context, "idle")
    reply = export(control_client, SESSION)
    assert reply.status == 200, reply.body
    assert stage_raw(control_client, reply.body, THIRD).status == 200
    staging, root = staged_record(manager, THIRD)
    assert root == OLD
    written = Path(staging.path, "transcript", "projects", cwd_key(seen), f"{CID}.jsonl").read_bytes()
    assert written == before + placed.replace(str(base).encode(), str(old).encode())
    assert str(base).encode() not in written
    # the third session's policy finds the path the conversation now names; the one before would be another session's
    third = base.parent / THIRD
    (third / "work" / "attachments" / "window-1").mkdir(parents=True)
    (third / "work" / place).write_text("placed\n")
    rules = Policy(str(third / "work"), str(third / "harness.md"), shown=seen)
    assert rules.evaluate("Read", {"file_path": f"{seen}/{place}"}).decision == "allow"
    assert rules.evaluate("Read", {"file_path": f"{base}/work/{place}"}).decision == "deny"


def test_the_own_name_in_a_further_programs_thread_is_replaced_too(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    """The same for the rollout of the second program (rule E-100: every program)."""
    root = manager.paths.sessions_root
    seen, own = f"{root}/{OLD}/work", f"{root}/{FOREIGN}/work"
    rollout = f"sessions/2026/12/14/rollout-2026-12-14T10-00-00-{CID}.jsonl"

    def thread(path: str) -> bytes:
        content = [{"type": "input_text", "text": f"look at {path}/attachments/window-1/a.png"}]
        said = {"type": "message", "role": "user", "content": content}
        return line({"type": "session_meta", "payload": {"id": CID, "cwd": seen}}) + line(
            {"type": "response_item", "payload": said}
        )

    head = context_json(agent_kind="codex-app-server", session_id=FOREIGN, cwd=seen, transcript_files=[rollout])
    raw = tar_of(("context.json", head), (f"transcript/{rollout}", thread(own)))
    reply = stage_raw(control_client, raw, THIRD)
    assert reply.status == 200, reply.body
    staging, recorded = staged_record(manager, THIRD)
    assert recorded == OLD
    assert Path(staging.path, "transcript", rollout).read_bytes() == thread(seen)


def test_an_existing_sandbox_keeps_its_shown_directory_and_a_foreign_archive_is_rewritten_into_it(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A sandbox is shown to its program under one name for as long as it exists: an archive that names another
    session's directory is rewritten into that name once, at the stage."""
    old, base = restored(manager, context, control_client)
    at_rest(manager, context, "suspended")
    foreign = f"{base.parent}/{FOREIGN}/work"
    raw = tar_of(
        ("context.json", context_json(session_id=FOREIGN, cwd=foreign)),
        (f"transcript/projects/{cwd_key(foreign)}/{CID}.jsonl", line(prompt("elsewhere", foreign))),
        ("work/a.txt", b"from elsewhere\n"),
    )
    assert stage_raw(control_client, raw).status == 200
    staging, root = staged_record(manager, SESSION)
    assert root == OLD
    assert contexts.keeps_path(staging, str(base))
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    seen = str(old / "work")
    conversation = base / "home" / ".claude" / "projects" / cwd_key(seen) / f"{CID}.jsonl"
    assert conversation.read_bytes() == line(prompt("elsewhere", seen))
    assert shown.read_root(str(base)) == OLD
    assert (base / "work" / "a.txt").read_text() == "from elsewhere\n"
    manager.stop(SESSION)


def test_a_restore_into_the_shown_sandbox_keeps_every_file_of_the_conversation(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A conversation's files may have any names, also one that is another's with a suffix: each keeps its own bytes,
    with the archived session's own directory replaced where a file names it and without it."""
    old, base = restored(manager, context, control_client)
    seen = str(old / "work")
    home = base / "home" / ".claude" / "projects" / cwd_key(seen)
    results = home / CID / "tool-results"
    results.mkdir(parents=True, exist_ok=True)
    texts = {
        "named": f"written to {base}/work/a.txt\n",
        "named.restore": "the sibling of a file with a match\n",
        "plain": "no path at all\n",
        "plain.restore": "the sibling of a file without a match\n",
    }
    for name, text in texts.items():
        (results / name).write_text(text)
    session = at_rest(manager, context, "suspended")
    context.state.save_session(replace(session, uid=os.getuid(), state="idle"))  # the owner of the files here
    reply = export(control_client, SESSION)
    assert reply.status == 200, reply.body
    context.state.save_session(session)
    for name in texts:
        (results / name).unlink()
    assert stage_raw(control_client, reply.body).status == 200
    staging, root = staged_record(manager, SESSION)
    assert root == OLD
    expected = {**texts, "named": f"written to {old}/work/a.txt\n"}
    below = Path(staging.path, "transcript", "projects", cwd_key(seen), CID, "tool-results")
    assert {entry.name: entry.read_text() for entry in below.iterdir() if entry.name in texts} == expected
    assert not list(Path(staging.path).rglob(f"{contexts.REPLACE_PREFIX}*"))
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    assert {name: (results / name).read_text() for name in texts} == expected
    manager.stop(SESSION)


def test_an_archive_whose_work_directory_is_no_session_directory_of_this_guest_gets_the_sessions_own(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    session_paths: sessions.Paths,
) -> None:
    """The fallback, and what every archive got before: its paths are rewritten to the new session's own directory,
    which is then the only name in the unit."""
    elsewhere = f"/var/other-root/{OLD}/work"
    raw = tar_of(
        ("context.json", context_json(cwd=elsewhere)),
        (f"transcript/projects/{cwd_key(elsewhere)}/{CID}.jsonl", line(prompt("hello", elsewhere))),
        ("work/a.txt", b"alpha\n"),
    )
    assert stage_raw(control_client, raw).status == 200
    _, root = staged_record(manager, SESSION)
    assert root == SESSION
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    base = Path(manager.paths.sessions_root, SESSION)
    own = str(base / "work")
    conversation = base / "home" / ".claude" / "projects" / cwd_key(own) / f"{CID}.jsonl"
    assert conversation.read_bytes() == line(prompt("hello", own))
    assert shown.base(str(base)) == str(base)
    assert sessions.credential_provisioned(context, SESSION)  # the program starts only now, with its launch file
    argv = json.loads(Path(session_paths.launch_dir, f"{SESSION}.json").read_text())["argv"]
    assert f"BindPaths={unit.session_dir(SESSION)}" in argv
    assert f"WorkingDirectory={unit.session_dir(SESSION)}/work" in argv
    manager.stop(SESSION)


def test_a_staging_written_for_another_name_is_not_restored_into_an_existing_sandbox(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """Only a staging older than the sandbox can name another directory than the sandbox is shown under: it is refused
    and discarded, and the sandbox keeps its files. The next stage is written for the sandbox as it is."""
    old, base = restored(manager, context, control_client)
    at_rest(manager, context, "suspended")
    seen = str(old / "work")
    raw = tar_of(
        ("context.json", context_json(session_id=SESSION, cwd=seen)),
        (f"transcript/projects/{cwd_key(seen)}/{CID}.jsonl", line(prompt("elsewhere", seen))),
        ("work/a.txt", b"from elsewhere\n"),
    )
    (base / "work" / "a.txt").write_text("as the sandbox has it\n")
    assert stage_raw(control_client, raw).status == 200
    staging, _ = staged_record(manager, SESSION)
    record = Path(staging.path, shown.ROOT_FILE)
    record.unlink()
    shown.write_root(staging.path, SESSION)  # as a stage before the sandbox existed would have recorded it
    assert not contexts.keeps_path(staging, str(base))
    with pytest.raises(sessions.SessionError) as error:
        manager.create(restore_request())
    assert error.value.code == "state_conflict"
    assert (base / "work" / "a.txt").read_text() == "as the sandbox has it\n"
    assert shown.read_root(str(base)) == OLD
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None
    # a staging without a record (a guest before the record wrote it) names the sandbox's own directory
    assert stage_raw(control_client, raw).status == 200
    staging, root = staged_record(manager, SESSION)
    assert root == OLD
    Path(staging.path, shown.ROOT_FILE).unlink()
    assert contexts.staged_base(staging, str(base)) == str(base)
    assert not contexts.keeps_path(staging, str(base))


def test_a_staging_without_a_record_is_restored_under_the_sessions_own_name(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A staging a guest before the record wrote: its paths are the session's own, and no record reaches the sandbox."""
    base = Path(manager.paths.sessions_root, SESSION)
    own = str(base / "work")
    elsewhere = f"/var/other-root/{OLD}/work"
    raw = tar_of(
        ("context.json", context_json(cwd=elsewhere)),
        (f"transcript/projects/{cwd_key(elsewhere)}/{CID}.jsonl", line(prompt("hello", elsewhere))),
        ("work/a.txt", b"alpha\n"),
    )
    assert stage_raw(control_client, raw).status == 200
    staging, _ = staged_record(manager, SESSION)
    Path(staging.path, shown.ROOT_FILE).unlink()
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    assert not (base / shown.ROOT_FILE).exists()
    assert (base / "home" / ".claude" / "projects" / cwd_key(own) / f"{CID}.jsonl").exists()
    assert list(json.loads((base / "home" / ".claude" / ".claude.json").read_text())["projects"]) == [own]
    manager.stop(SESSION)


def test_the_control_process_takes_a_restored_programs_paths_as_its_own_directory(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """The program of the restored session names its files below the shown directory; the hook decision, the scan hint
    and the pull request check work on the session's directory on disk, never on the session that name belongs to."""
    old, base = restored(manager, context, control_client)
    (old / "work" / "only-old.txt").symlink_to("/etc/passwd")
    seen, own = str(old / "work"), str(base / "work")

    def decide(path: str) -> str:
        args = {"session_id": SESSION, "tool_name": "Read", "tool_input": {"file_path": path}}
        return str(control_hooks.pre_tool_use(context, args)["decision"])

    assert decide(f"{seen}/a.txt") == "allow"
    assert decide(f"{own}/a.txt") == "allow"
    # judged as a missing file of its own: the link the session of that name has there is never followed
    assert decide(f"{seen}/only-old.txt") == "allow"
    assert decide(f"{old}/home/.claude/settings.json") == "deny"  # its own home, by either name
    assert decide(f"{base.parent}/{FOREIGN}/work/a.txt") == "deny"
    control_hooks.FILE_HINTS.take(SESSION)
    assert control_hooks.file_changed(context, {"session_id": SESSION, "path": f"{seen}/a.txt"}) == {}
    assert control_hooks.file_changed(context, {"session_id": SESSION, "path": f"{own}/src/b.py"}) == {}
    assert control_hooks.FILE_HINTS.take(SESSION) == [f"{own}/a.txt", f"{own}/src/b.py"]
    for outside in (f"{old}/home/x", f"{base.parent}/{FOREIGN}/work/a.txt", seen):
        with pytest.raises(StateError) as error:
            control_hooks.file_changed(context, {"session_id": SESSION, "path": outside})
        assert error.value.code == "request_invalid"
    assert draftpr.checkout_repo(own, f"{seen}/repos/o/n/a.py") == "o/n"
    assert draftpr.checkout_repo(own, f"{own}/repos/o/n/a.py") == "o/n"
    assert draftpr.checkout_repo(own, f"{base.parent}/{FOREIGN}/work/repos/o/n/a.py") is None
    # the session the name belongs to is not restored: the same text is another session's directory for it
    assert draftpr.checkout_repo(seen, f"{own}/repos/o/n/a.py") is None
    manager.stop(SESSION)


def test_the_journal_names_a_path_as_the_sessions_program_does(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """The decision is taken for the place on disk, its record holds the shown path: the same text as the records of
    the program's tools, whichever name the call used."""
    old, base = restored(manager, context, control_client)
    context.journal.summaries = HookSummaries(HookLimits(summary_seconds=0))  # a record of its own for every call

    def journaled(path: str) -> tuple[str, str]:
        args = {"session_id": SESSION, "tool_name": "Read", "tool_input": {"file_path": path}}
        control_hooks.pre_tool_use(context, args)
        found, _ = context.journal.read(after=0, limit=10000)
        body = [record["body"] for record in found if record["kind"] == "session.hook"][-1]
        return body["decision"], body["path"]

    for name in (f"{old}/work/a.txt", f"{base}/work/a.txt", "a.txt"):
        assert journaled(name) == ("allow", f"{old}/work/a.txt")
    home = f"home/.claude/{CID}"
    for name in (f"{old}/{home}", f"{base}/{home}"):
        assert journaled(name) == ("deny", f"{old}/{home}")
    # a link that climbs through the shown name is judged and journaled as the session's own place
    (base / "work" / "climbs").symlink_to(f"../../{OLD}/work/a.txt")
    (base / "work" / "climbs-home").symlink_to(f"../../{OLD}/{home}")
    assert journaled("climbs") == ("allow", f"{old}/work/a.txt")
    assert journaled("climbs-home") == ("deny", f"{old}/{home}")
    for outside in (f"{base.parent}/{FOREIGN}/work/a.txt", "/nowhere/passwd"):
        assert journaled(outside) == ("deny", os.path.realpath(outside))
    manager.stop(SESSION)


def test_a_further_programs_thread_is_started_in_the_shown_work_directory(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    """The second program gets its thread's work directory from the guest: the shown one (rule E-100: every program)."""
    launcher = FakeLauncher()
    enable(manager, launcher)
    manager.create(codex_request())
    base = Path(session_paths.sessions_root, SESSION)
    shown.write_root(str(base), OLD)  # as a restore records it
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    assert launcher.process is not None
    thread = next(value for value in launcher.process.transport.requests if value.get("method") == "thread/start")
    assert thread["params"]["cwd"] == f"{session_paths.sessions_root}/{OLD}/work"
    argv, _ = launcher.calls[0]
    own, seen = unit.session_dir(SESSION), unit.session_dir(OLD)
    assert f"BindPaths={own} {own}:{seen}" in argv
    assert f"WorkingDirectory={seen}/work" in argv
    assert f"--setenv=CODEX_HOME={seen}/codex" in argv
    session = context.state.session(SESSION)
    assert session is not None
    assert session.workspace == str(base / "work")
    manager.stop(SESSION)


def test_the_archive_of_a_session_never_restored_names_its_own_directory(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    base = build_session(manager, context)
    reply = export(control_client)
    assert reply.status == 200, reply.body
    assert json.loads(members(reply.body)["context.json"])["cwd"] == str(base / "work")
