"""A stand-in for py-spy (no target process is read): it appends its argv as one JSON line to ``$FAKE_PYSPY_LOG``,
refuses ``--native`` with ``--nonblocking`` as py-spy 0.4.4 does (exit 1) and, by ``$FAKE_PYSPY_MODE``, writes a
small speedscope document to ``--output`` (``record``) or a thread dump to standard output (``dump``) - ``ok`` -,
exits 3 (``fail``), sleeps (``sleep``), writes nothing (``nooutput``) or writes ``$FAKE_PYSPY_BYTES`` bytes
(``big``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SPEEDSCOPE = {
    "$schema": "https://www.speedscope.app/file-format-schema.json",
    "shared": {
        "frames": [
            {"name": "<module>", "file": "/opt/agent-guest/agent_guest/control.py", "line": 438},
            {"name": "wait", "file": "/usr/lib/python3.12/threading.py", "line": 355},
            {"name": "_watch", "file": "/opt/agent-guest/agent_guest/sessions.py", "line": 120},
        ]
    },
    "profiles": [
        {
            "type": "sampled",
            "name": "MainThread",
            "unit": "none",
            "startValue": 0,
            "endValue": 3,
            "samples": [[0, 1], [0, 1], [0, 2]],
            "weights": [1, 1, 1],
        },
        {"type": "evented", "name": "ignored", "unit": "none", "startValue": 0, "endValue": 0, "events": []},
    ],
}
DUMP = "Process 4242: python3 -m agent_guest.control\nPython v3.12.3\n\nThread 1 (idle): MainThread\n    wait\n"

SCRIPT = """import json, os, sys, time
log = os.environ.get("FAKE_PYSPY_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(sys.argv[1:]) + "\\n")
mode = os.environ.get("FAKE_PYSPY_MODE", "ok")
if mode == "fail":
    sys.exit(3)
if "--native" in sys.argv and "--nonblocking" in sys.argv:
    print("Can't get native stack traces with the --nonblocking option.", file=sys.stderr)  # py-spy 0.4.4
    sys.exit(1)
if mode == "sleep":
    time.sleep(30)
args = sys.argv[1:]
if mode == "nooutput":
    sys.exit(0)
if mode == "big":
    data = b"x" * int(os.environ["FAKE_PYSPY_BYTES"])
elif args[0] == "record":
    data = os.environ["FAKE_PYSPY_SPEEDSCOPE"].encode()
else:
    data = os.environ["FAKE_PYSPY_DUMP"].encode()
if args[0] == "record":
    with open(args[args.index("--output") + 1], "wb") as handle:
        handle.write(data)
else:
    sys.stdout.buffer.write(data)
"""


def install(folder: Path) -> Path:
    """Write the stand-in as an executable ``py-spy`` into ``folder``."""
    path = folder / "py-spy"
    path.write_text(f"#!{sys.executable}\n{SCRIPT}", encoding="utf-8")
    path.chmod(0o755)
    return path


def environment(log: Path, mode: str = "ok") -> dict[str, str]:
    return {
        "FAKE_PYSPY_LOG": str(log),
        "FAKE_PYSPY_MODE": mode,
        "FAKE_PYSPY_SPEEDSCOPE": json.dumps(SPEEDSCOPE),
        "FAKE_PYSPY_DUMP": DUMP,
    }


def calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
