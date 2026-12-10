"""U-GST-journalseal (ADR-776 section 4): the guest journal's content of a session sealed under its journal key
(`agent_guest.journalseal`): the cipher, the key kept in the session's encrypted base, the journal, the pending calls
and the prompt registry.

The proof on a real ext4 file system with the `encrypt` feature (root, `AGENT_FSCRYPT_REAL=1`) writes a session's
records through the journal and its key through the session's encrypted folder, and finds no record content on the disk
image - neither in the database, its WAL nor in the free space after the purge - while the runner's key opens them."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from agent_guest import fscrypt, journalseal, metrics, transcript
from agent_guest.control import ControlContext
from agent_guest.journal import Journal, JournalError
from agent_guest.prompts import PromptRegistry, prompt_sha256
from agent_guest.state import Session, StateError
from tests.platform.guest.conftest import SESSION_ID, FakeClock

MARKER = "LOG LINE 7f3a9c OF A PRODUCTION SERVICE"


def test_a_sealed_text_opens_only_for_its_session_and_purpose_with_its_key() -> None:
    fs_key = secrets.token_bytes(64)
    key = journalseal.journal_key(fs_key)
    assert key == journalseal.journal_key(fs_key)
    assert len(key) == 64
    assert key != journalseal.journal_key(secrets.token_bytes(64))
    text = journalseal.seal(key, SESSION_ID, "session.output", MARKER.encode())
    assert text.startswith("v1.")
    assert MARKER not in text
    assert journalseal.open_text(key, SESSION_ID, "session.output", text) == MARKER.encode()
    assert text != journalseal.seal(key, SESSION_ID, "session.output", MARKER.encode())  # a new nonce each time
    assert journalseal.open_text(key, SESSION_ID, "x", journalseal.seal(key, SESSION_ID, "x", b"")) == b""
    other = journalseal.journal_key(secrets.token_bytes(64))
    for wrong in (
        (other, SESSION_ID, "session.output", text),  # another key: the destroyed task key's
        (key, "01a1ee56-5e00-7003-8f1b-340691d99fff", "session.output", text),  # another session
        (key, SESSION_ID, "session.tool", text),  # another kind
        (key, SESSION_ID, "session.output", text[:-2] + ("AA" if text[-2:] != "AA" else "BB")),  # changed
        (key, SESSION_ID, "session.output", "v2." + text[3:]),
        (key, SESSION_ID, "session.output", "v1.!!"),
        (key, SESSION_ID, "session.output", "v1.A"),  # no base64
        (key, SESSION_ID, "session.output", "v1.AAAA"),  # too short
        (key[:32], SESSION_ID, "session.output", text),
    ):
        with pytest.raises(journalseal.SealError):
            journalseal.open_text(*wrong)
    with pytest.raises(ValueError, match="64 bytes"):
        journalseal.seal(key[:32], SESSION_ID, "x", b"x")
    assert journalseal.sealed_text({"sealed": text}) == text
    assert journalseal.sealed_text(journalseal.envelope(text)) == text
    for body in ({"sealed": 1}, {"sealed": text, "x": 1}, {"text": text}, [text], None):
        assert journalseal.sealed_text(body) is None


def test_the_prompt_digest_is_keyed_with_the_journal_key() -> None:
    key = journalseal.journal_key(secrets.token_bytes(64))
    assert journalseal.digest(None, "yes") == prompt_sha256("yes")  # without a key as before
    keyed = journalseal.digest(key, "yes")
    assert keyed != prompt_sha256("yes")
    assert keyed == journalseal.digest(key, "yes")
    assert keyed != journalseal.digest(journalseal.journal_key(secrets.token_bytes(64)), "yes")


def sealer_for(root: Path, encrypted: set[str], marks: Path | None = None) -> journalseal.Sealer:
    """A sealer whose folders `encrypted` have a policy while they exist (a missing one has none, as in the kernel)."""
    return journalseal.Sealer(
        lambda sid: str(root / sid),
        lambda base: Path(base).name in encrypted and Path(base).is_dir(),
        None if marks is None else str(marks),
    )


def test_the_key_lies_in_the_encrypted_base_and_outlives_a_restart_of_the_control_process(tmp_path: Path) -> None:
    (tmp_path / SESSION_ID).mkdir()
    fs_key = secrets.token_bytes(64)
    sealer = sealer_for(tmp_path, {SESSION_ID})
    key = sealer.put(SESSION_ID, fs_key)
    assert key == journalseal.journal_key(fs_key)
    file = tmp_path / SESSION_ID / journalseal.KEY_FILE
    assert file.read_bytes() == key
    assert stat.S_IMODE(file.stat().st_mode) == 0o400
    assert sealer.put(SESSION_ID, fs_key) == key  # the same key again: the file stays
    assert sealer_for(tmp_path, {SESSION_ID}).key(SESSION_ID) == key  # a new control process reads it from the base
    sealer.forget(SESSION_ID)
    assert sealer.key(SESSION_ID) == key  # forgotten in memory only: still readable while the folder is unlocked
    file.chmod(0o600)
    file.write_bytes(b"short")
    sealer.forget(SESSION_ID)
    assert sealer.key(SESSION_ID) is None  # a file that is no key is none
    assert sealer.locked(SESSION_ID)
    file.unlink()
    file.mkdir()  # a name that opens but does not read
    assert journalseal.read_key(str(tmp_path / SESSION_ID)) is None
    plain = "01a1ee56-5e00-7003-8f1b-340691d99fd2"
    (tmp_path / plain).mkdir()
    assert sealer.put(plain, fs_key) is None  # a folder without a policy never gets the key in clear
    assert not (tmp_path / plain / journalseal.KEY_FILE).exists()
    assert sealer.key(plain) is None
    assert sealer.key(plain) is None  # the second answer from memory
    assert not sealer.locked(plain)


def test_records_and_columns_of_a_session_are_sealed_and_a_locked_folder_writes_no_content(tmp_path: Path) -> None:
    (tmp_path / SESSION_ID).mkdir()
    sealer = sealer_for(tmp_path, {SESSION_ID})
    key = sealer.put(SESSION_ID, secrets.token_bytes(64))
    assert key is not None
    text = json.dumps({"text": MARKER})
    stored = sealer.record(SESSION_ID, "session.output", text)
    sealed = journalseal.sealed_text(json.loads(stored))
    assert sealed is not None
    assert MARKER not in stored
    assert journalseal.open_text(key, SESSION_ID, "session.output", sealed).decode() == text
    column = sealer.column(SESSION_ID, journalseal.ANSWER, text)
    assert MARKER not in column
    assert sealer.opened(SESSION_ID, journalseal.ANSWER, column) == text
    assert sealer.opened(SESSION_ID, journalseal.SPEAKER, column) is None  # another column's text does not open
    assert sealer.opened(SESSION_ID, journalseal.ANSWER, text) == text  # a column written in clear
    (tmp_path / SESSION_ID / journalseal.KEY_FILE).unlink()  # a restarted VM: the file does not open
    sealer.forget(SESSION_ID)
    assert sealer.opened(SESSION_ID, journalseal.ANSWER, column) is None
    with pytest.raises(journalseal.Locked):
        sealer.record(SESSION_ID, "session.output", text)
    state = json.dumps({"state": "failed", "reason": "vm_restarted"})
    assert sealer.record(SESSION_ID, "session.state", state) == state  # codes only, in clear
    with pytest.raises(journalseal.Locked):  # a late answer of a locked session is never stored in clear
        sealer.column(SESSION_ID, journalseal.ANSWER, text)
    plain = "01a1ee56-5e00-7003-8f1b-340691d99fd2"
    assert sealer.record(plain, "session.output", text) == text  # a session without a folder key: as before
    assert sealer.column(plain, journalseal.ANSWER, text) == text
    # a session whose base was removed (cleanup without purge) stays locked once this process knew its key
    (tmp_path / SESSION_ID).rmdir()
    assert sealer.locked(SESSION_ID)
    with pytest.raises(journalseal.Locked):
        sealer.record(SESSION_ID, "session.output", text)


def test_a_session_keyed_once_stays_locked_after_its_removal_and_a_restart_until_its_purge(tmp_path: Path) -> None:
    """The mark outside the folder: a folder locked by a restart of the VM, whose key the control process never held,
    removed by the cleanup - the process and the next one write nothing of the session in clear (no late answer of a
    pending call), until the purge removes the mark with the session's rows."""
    root, marks = tmp_path / "sessions", tmp_path / "meta"
    (root / SESSION_ID).mkdir(parents=True)
    text = json.dumps({"text": MARKER})
    assert sealer_for(root, {SESSION_ID}, marks).put(SESSION_ID, secrets.token_bytes(64)) is not None
    mark = marks / (SESSION_ID + journalseal.MARK_SUFFIX)
    assert mark.exists()
    assert mark.read_bytes() == b""  # the session's ID only, no key
    (root / SESSION_ID / journalseal.KEY_FILE).unlink()  # a restart of the VM: the folder does not open
    restarted = sealer_for(root, {SESSION_ID}, marks)
    restarted.forget(SESSION_ID)  # the cleanup locks the folder (no key in this process) ...
    shutil.rmtree(root / SESSION_ID)  # ... and removes it with the meta file
    for sealer in (restarted, sealer_for(root, {SESSION_ID}, marks)):  # also after a restart of the control process
        assert sealer.key(SESSION_ID) is None
        assert sealer.locked(SESSION_ID)
        with pytest.raises(journalseal.Locked):
            sealer.column(SESSION_ID, journalseal.ANSWER, text)
        with pytest.raises(journalseal.Locked):
            sealer.record(SESSION_ID, "session.output", text)
    restarted.unmark(SESSION_ID)  # the purge removed its rows
    restarted.unmark(SESSION_ID)  # a mark already gone
    assert not sealer_for(root, {SESSION_ID}, marks).locked(SESSION_ID)
    sealer_for(root, set()).unmark(SESSION_ID)  # a sealer without marks has none to remove


def test_a_key_kept_by_an_earlier_process_is_marked_and_a_mark_that_cannot_be_written_fails_the_put(
    tmp_path: Path,
) -> None:
    root, marks = tmp_path / "sessions", tmp_path / "meta"
    base = root / SESSION_ID
    base.mkdir(parents=True)
    key = journalseal.journal_key(secrets.token_bytes(64))
    journalseal.write_key(str(base), key)  # a session keyed before its mark existed
    assert sealer_for(root, {SESSION_ID}, marks).key(SESSION_ID) == key
    assert (marks / (SESSION_ID + journalseal.MARK_SUFFIX)).exists()
    blocked = tmp_path / "blocked"
    blocked.write_text("")  # no directory: the mark cannot be written
    with pytest.raises(FileExistsError):
        sealer_for(root, {SESSION_ID}, blocked).put(SESSION_ID, secrets.token_bytes(64))
    assert sealer_for(root, {SESSION_ID}, blocked).key(SESSION_ID) == key  # reading the key still works


def test_a_refusal_of_the_kernel_counts_as_an_encrypted_folder(tmp_path: Path) -> None:
    def refused(base: str) -> bool:
        raise fscrypt.FscryptError("get_policy", OSError(5, "EIO"))

    sealer = journalseal.Sealer(lambda sid: str(tmp_path / sid), refused)
    assert sealer.locked(SESSION_ID)
    default = journalseal.Sealer(lambda sid: str(tmp_path / sid))  # the kernel's own answer: no such directory
    assert not default.locked(SESSION_ID)


def journal_bytes(path: Path) -> bytes:
    return b"".join(p.read_bytes() for p in path.parent.glob(path.name + "*"))


@pytest.fixture
def sealed_context(context: ControlContext, session: Session, tmp_path: Path) -> journalseal.Sealer:
    root = tmp_path / "sessions"
    (root / SESSION_ID).mkdir(parents=True)
    sealer = sealer_for(root, {SESSION_ID})
    sealer.put(SESSION_ID, secrets.token_bytes(64))
    context.journal.sealer = sealer
    return sealer


def test_the_journal_pending_calls_and_prompts_of_a_session_hold_its_content_only_sealed(
    context: ControlContext, sealed_context: journalseal.Sealer, tmp_path: Path
) -> None:
    sealer = sealed_context
    key = sealer.key(SESSION_ID)
    assert key is not None
    pending_id = context.pending.create(SESSION_ID, "query", {"tool": "list_tasks", "arguments": {}})
    answer = {"status": "ok", "result": {"text": MARKER}}
    context.pending.answer(pending_id, answer)
    context.pending.answer(pending_id, answer)  # the same answer again: no change
    with pytest.raises(StateError, match="state_conflict"):
        context.pending.answer(pending_id, {"status": "ok", "result": {}})
    assert context.pending.wait(pending_id, 0, SESSION_ID) == answer
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION_ID, "01a1ee56-5e00-7003-8f1b-340691d99fa1", "Please read " + MARKER, "Speaker " + MARKER)
    assert registry.decide(SESSION_ID, "Please read " + MARKER) == (True, "Speaker " + MARKER)
    records, _head = context.journal.read(after=0, limit=100)
    mine = [record for record in records if record["session_id"] == SESSION_ID]
    content = [record for record in mine if record["kind"] not in journalseal.CLEAR_KINDS]
    assert {record["kind"] for record in content} == {"platform.query", "session.hook"}
    assert all(journalseal.sealed_text(record["body"]) is not None for record in content)
    clear = [record["body"] for record in mine if record["kind"] == "session.state"]
    assert clear[0]["state"] == "prompt_accepted"  # codes, times and IDs stay in clear
    opened = {
        record["kind"]: json.loads(
            journalseal.open_text(key, SESSION_ID, record["kind"], record["body"]["sealed"]).decode()
        )
        for record in content
    }
    assert opened["platform.query"]["pending_id"] == pending_id
    assert opened["session.hook"]["decision"] == "allow"
    context.journal.checkpoint()
    path = Path(context.config.journal)
    assert MARKER.encode() not in journal_bytes(path)  # neither the database nor its WAL hold it
    with context.journal.transaction() as db:
        digest = db.execute("SELECT sha256 FROM prompt_registry WHERE session_id = ?", (SESSION_ID,)).fetchone()[0]
    assert digest != prompt_sha256("Please read " + MARKER)
    # a restarted VM before the session's resume: its records with content are refused, its answers do not open
    (tmp_path / "sessions" / SESSION_ID / journalseal.KEY_FILE).unlink()
    sealer.forget(SESSION_ID)
    with pytest.raises(JournalError, match="folder_locked"):
        context.journal.append(
            "session.output", {"message_id": "m1", "role": "assistant", "text": "x", "turn": 1}, SESSION_ID
        )
    context.journal.append("guest.error", {"code": "pending_expired"}, SESSION_ID)
    assert context.pending.wait(pending_id, 0, SESSION_ID) is None
    context.pending.answer(pending_id, {"status": "ok", "result": {}})  # not comparable any more: taken as it is
    with pytest.raises(StateError, match="not_found"):  # nothing of a locked session is stored in clear
        context.pending.create(SESSION_ID, "query", {"tool": "list_tasks", "arguments": {}})
    with pytest.raises(StateError, match="not_found"):
        registry.register(SESSION_ID, "01a1ee56-5e00-7003-8f1b-340691d99fa2", "x", "Speaker " + MARKER)


TOOL = {
    "tool_use_id": "t1",
    "name": "Read",
    "input_summary": "a.txt",
    "input": "{}",
    "result_summary": MARKER,
    "is_error": False,
    "duration_ms": 3,
}
DENY = {"event": "PreToolUse", "tool": "Bash", "decision": "deny", "rule": 2, "reason": "no", "path": "/x"}


def test_the_guest_reads_its_sealed_records_back_where_it_counts_or_compares_them(
    context: ControlContext, sealed_context: journalseal.Sealer, tmp_path: Path
) -> None:
    """The counters of `metrics` and the transcript reader read hook, tool and output records back: they open them;
    one that does not open (the folder locked) counts and names nothing."""
    journal = context.journal
    journal.append("session.tool", TOOL, SESSION_ID)
    journal.append("session.hook", DENY, SESSION_ID)
    journal.append("session.output", {"message_id": "m1", "role": "assistant", "text": MARKER, "turn": 1}, SESSION_ID)
    assert transcript.hook_wrote(journal, SESSION_ID, "t1")
    assert not transcript.hook_wrote(journal, SESSION_ID, "t2")
    assert transcript.journaled_keys(journal, SESSION_ID) == {"session.tool:t1", "session.output:m1"}
    counters = metrics.JournalCounters()
    counters.update(context)
    assert counters.of(SESSION_ID)["hook_denies"] == 1
    with journal.transaction() as db:
        stored = db.execute("SELECT body FROM journal WHERE kind = 'session.tool'").fetchone()[0]
    assert journal.body(SESSION_ID, "session.tool", stored)["tool_use_id"] == "t1"
    assert journal.body(None, "guest.error", '{"code":"x"}') == {"code": "x"}
    changed = stored.replace(stored[20:24], "AAAA" if stored[20:24] != "AAAA" else "BBBB")
    assert journal.body(SESSION_ID, "session.tool", changed) == {}  # changed: opens to nothing
    (tmp_path / "sessions" / SESSION_ID / journalseal.KEY_FILE).unlink()
    sealed_context.forget(SESSION_ID)
    assert journal.body(SESSION_ID, "session.tool", stored) == {}
    assert not transcript.hook_wrote(journal, SESSION_ID, "t1")
    assert transcript.journaled_keys(journal, SESSION_ID) == set()
    context.journal.sealer = None
    assert transcript.hook_wrote(journal, SESSION_ID, "t9") is False  # without a sealer: as before


def test_a_journal_without_a_sealer_writes_as_before(tmp_path: Path) -> None:
    journal = Journal.open(str(tmp_path / "journal.db"), FakeClock())
    try:
        journal.append("guest.error", {"code": "pending_expired"}, SESSION_ID)
        records, _ = journal.read(after=0, limit=10)
        assert records[0]["body"] == {"code": "pending_expired"}
    finally:
        journal.close()


@pytest.mark.skipif(
    os.environ.get("AGENT_FSCRYPT_REAL") != "1" or os.geteuid() != 0 or shutil.which("mkfs.ext4") is None,
    reason="a real ext4 file system with the encrypt feature needs root (AGENT_FSCRYPT_REAL=1)",
)
def test_on_a_real_file_system_no_record_content_of_a_session_is_on_the_disk(tmp_path: Path) -> None:
    """The proof: the journal (outside the folder, as `/var/lib/agent-guest/journal.db`) and the session's encrypted
    folder share one ext4 file system; a session's records with a unique log line are journaled, answered and purged.
    The image never holds the line - not in the database, the WAL, the key file or the free space - and the runner's
    key (from the task key) opens the records while it exists; without it nothing does."""
    image, mount = tmp_path / "fs.img", tmp_path / "mnt"
    with open(image, "wb") as out:
        out.truncate(64 * 1024 * 1024)
    subprocess.run(["mkfs.ext4", "-q", "-O", "encrypt", str(image)], check=True)
    mount.mkdir()
    subprocess.run(["mount", "-o", "loop", str(image), str(mount)], check=True)
    try:
        sessions_root = mount / "sessions"
        sessions_root.mkdir()
        fs_key = secrets.token_bytes(64)
        identifier = fscrypt.add_key(str(mount), fs_key)
        base = sessions_root / SESSION_ID
        base.mkdir(mode=0o711)
        fscrypt.set_policy(str(base), identifier)
        sealer = journalseal.Sealer(lambda sid: str(sessions_root / sid))
        key = sealer.put(SESSION_ID, fs_key)
        assert key == journalseal.journal_key(fs_key)
        journal = Journal.open(str(mount / "journal" / "journal.db"), FakeClock())
        journal.sealer = sealer
        try:
            for turn in range(200):
                journal.append("session.output", {"text": f"{MARKER} {turn}"}, SESSION_ID)
            records, head = journal.read(after=0, limit=1000)
            first = records[0]["body"]["sealed"]
            assert journalseal.open_text(key, SESSION_ID, "session.output", first).decode().find(MARKER) > 0
            journal.ack(head)
            os.sync()
            assert MARKER.encode() not in image.read_bytes()  # sealed from the first write: never in clear
            with journal.transaction() as db:
                db.execute("DELETE FROM journal WHERE session_id = ?", (SESSION_ID,))  # the purge
            journal.truncate()
        finally:
            journal.close()
        sealer.forget(SESSION_ID)
        assert fscrypt.drop(str(mount), str(base)) is True  # the folder and its key file go with the folder key
        assert sealer.key(SESSION_ID) is None
    finally:
        subprocess.run(["umount", str(mount)], check=True)
    data = image.read_bytes()
    assert MARKER.encode() not in data
    assert key not in data  # the journal key itself never lies on the disk in clear
    with pytest.raises(journalseal.SealError):  # what a leftover block holds opens with no other key
        journalseal.open_text(journalseal.journal_key(secrets.token_bytes(64)), SESSION_ID, "session.output", first)
