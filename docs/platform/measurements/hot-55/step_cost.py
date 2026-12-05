"""HOT-55: what one ``TranscriptFollower.step()`` costs when nothing new was written, by transcript size.

Usage: python3 step_cost.py <src dir> <work dir>

For transcripts of 0.5, 5 and 50 MB (lines like Claude Code's: assistant texts, tool uses, tool results of 5 to
200 KB) the follower reads the file once to its end, then ``step()`` runs 2000 times without new data; prints the
median wall and CPU time of one step per size, and the time of the first, full read.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

SRC, WORK = sys.argv[1], Path(sys.argv[2])
sys.path.insert(0, SRC)

from agent_guest.clock import SystemClock  # noqa: E402
from agent_guest.journal import Journal  # noqa: E402
from agent_guest.schema import SchemaSet  # noqa: E402
from agent_guest.state import Session, State  # noqa: E402
from agent_guest.transcript import TranscriptFollower, cwd_key  # noqa: E402

FILLER = "lorem ipsum dolor sit amet def return class import self " * 4000


def transcript_lines(size: int) -> list[str]:
    lines, total, n = [], 0, 0
    while total < size:
        n += 1
        tool = f"toolu_{n:08d}"
        text = {"type": "text", "text": FILLER[: 200 + (n % 7) * 900]}
        use = {"type": "tool_use", "id": tool, "name": "Read", "input": {"file_path": f"/w/f{n}"}}
        outcome = {"type": "tool_result", "tool_use_id": tool, "content": FILLER[: (5000, 40000, 200000)[n % 3]]}
        for entry in (
            {"type": "assistant", "uuid": f"a{n}", "message": {"id": f"m{n}", "role": "assistant", "content": [text]}},
            {"type": "assistant", "uuid": f"t{n}", "message": {"id": f"m{n}", "role": "assistant", "content": [use]}},
            {"type": "user", "uuid": f"r{n}", "message": {"role": "user", "content": [outcome]}},
        ):
            line = json.dumps(entry) + "\n"
            lines.append(line)
            total += len(line)
    return lines


def main() -> int:
    contracts = str(Path(SRC).parent / "contracts")
    results = {}
    for size in (500_000, 5_000_000, 50_000_000):
        base = WORK / f"s{size}"
        workspace = base / "work"
        project = base / "home" / ".claude" / "projects" / cwd_key(str(workspace))
        project.mkdir(parents=True, exist_ok=True)
        name = "0b7c8f3e-1111-4222-8333-444455556666"
        (project / f"{name}.jsonl").write_text("".join(transcript_lines(size)), encoding="utf-8")
        journal = Journal.open(str(base / "journal.db"), SystemClock(), SchemaSet(contracts))
        state = State(journal)
        session_id = "01a20000-0000-7000-8000-000000000001"
        state.save_session(Session(session_id, os.getuid(), "0" * 64, "working", str(workspace), name, "x"))
        follower = TranscriptFollower(journal, state, session_id, str(base), os.getuid())
        began = time.perf_counter()
        while True:
            follower.step()
            if not follower.reader.more:
                break
        first = time.perf_counter() - began
        walls, cpus = [], []
        for _ in range(2000):
            wall, cpu = time.perf_counter(), time.thread_time()
            follower.step()
            walls.append(time.perf_counter() - wall)
            cpus.append(time.thread_time() - cpu)
        results[f"{size / 1e6:g} MB"] = {
            "first_read_s": round(first, 3),
            "step_wall_us": round(statistics.median(walls) * 1e6, 1),
            "step_cpu_us": round(statistics.median(cpus) * 1e6, 1),
        }
        journal.close()
    print(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
