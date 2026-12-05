"""A small py-spy profile in speedscope's format and a thread dump, as a device sends them (05-runner.md 5.6)."""

from __future__ import annotations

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
