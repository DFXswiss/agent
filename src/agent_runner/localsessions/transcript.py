"""The text log of a local session (KONZEPT E-46 and E-47, ADR-308 section 7; 05-runner.md section 18).

A local session is never recorded as a terminal (E-46). What agent.dfx.swiss shows of it is Claude Code's own
transcript as text, the same records the guest writes for a session in a VM (`agent_guest.transcript`):
`session.output` per assistant message and `session.tool` per tool call with its result.

The agent tool starts Claude Code with `--session-id <session_id>` in the session's working directory, so its
transcript is `<config dir>/projects/<cwd key>/<session_id>.jsonl` (`host.session_path`, `host.config_dir`).
`LocalTranscript.step()` reads the complete lines written since the last call through the guest's `LineReader`
(`scanner.open_dir`/`open_file`: no symlinks, a regular file of the Mac's owner) and turns them into records with the
guest's `TranscriptParser`; an open message is written after the guest's `QUIET_SECONDS` without new lines. Work per
call is bounded like the guest's: one `LineReader.read` (at most `MAX_READ` bytes) per `step()`, the rest of a long
transcript - after a restart the reader begins at its start - comes with the next steps. Only `finish()` reads to the
end and writes what is still open (a tool call without result as `interrupted`): it is called when the session really
ended (its tmux session is gone, or it is stopped), never when only the runner stops.

Records in the outbox (`confirm`, their `<kind>:<message_id|tool_use_id>` key) are kept in `<base>/transcript-keys`
(one per line, 0600), so a restarted runner that reads the file again sends nothing twice. Without a PostToolUse hook
on the Mac every tool record comes from the transcript (`hook_owned` does not apply).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

from agent_guest.scanner import open_dir, open_file
from agent_guest.transcript import QUIET_SECONDS, LineReader, Record, TranscriptParser, cwd_key, entries

KEYS_FILE = "transcript-keys"


def _key(record: Record) -> str:
    return f"{record.kind}:{record.key}"


class LocalTranscript:
    """Follows the transcript of one local session."""

    def __init__(
        self,
        session_id: str,
        config: str,
        cwd: str,
        base: Path,
        uid: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.parts = ["projects", cwd_key(cwd)]
        self.name = f"{session_id}.jsonl"
        self.base = base
        self.uid = uid
        self.clock = clock
        self.parser = TranscriptParser()
        self.reader = LineReader()
        self.sent = self._load()
        self._last_data = clock()

    def _load(self) -> set[str]:
        try:
            text = (self.base / KEYS_FILE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return set()
        return {line for line in text.splitlines() if line}

    def _read(self) -> list[Record]:
        """The records of one bounded read (`LineReader.read`, at most `MAX_READ` bytes); `reader.more` tells whether
        more is waiting."""
        self.reader.more = False
        try:
            directory = open_dir(self.config, self.parts)
        except OSError:
            return []
        records: list[Record] = []
        try:
            try:
                fd, status = open_file(directory, self.name, self.uid)
            except OSError:
                return []
            try:
                lines = self.reader.read(fd, status)
            finally:
                os.close(fd)
            for entry in entries(lines):
                records.extend(self.parser.feed(entry))
            if lines:
                self._last_data = self.clock()
        finally:
            os.close(directory)
        return records

    def step(self) -> list[Record]:
        """The records that became complete in one bounded read since the last call (none of them sent before)."""
        records = self._read()
        if not self.reader.more and self.clock() - self._last_data >= QUIET_SECONDS:
            records.extend(self.parser.flush())
        return self._fresh(records)

    def finish(self) -> list[Record]:
        """The last records of a session that ended: the file to its end, then everything still open (a tool call
        without result ends as `interrupted`)."""
        records = self._read()
        while self.reader.more:
            records.extend(self._read())
        return self._fresh([*records, *self.parser.finish()])

    def _fresh(self, records: list[Record]) -> list[Record]:
        return [record for record in records if _key(record) not in self.sent]

    def confirm(self, records: list[Record]) -> None:
        """`records` are in the outbox: a restarted runner never sends them again."""
        if not records:
            return
        self.sent.update(_key(record) for record in records)
        descriptor = os.open(self.base / KEYS_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write("".join(f"{_key(record)}\n" for record in records))
