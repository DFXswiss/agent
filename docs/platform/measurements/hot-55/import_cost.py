"""HOT-55: how long the control process needs to import a checkout into a session while the others work.

Usage: python3 import_cost.py <work dir> <control socket> <control token> <tar file>

Imports the tar (``POST /v1/sessions/{id}/files/import``, like ``github.checkout``) into a new directory of the first
waiting session of ``<work dir>/sessions.json`` and prints the files, the seconds and the milliseconds per file.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import sys
import time
from pathlib import Path

WORK, CONTROL, TOKEN, TAR = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]


class Unix(http.client.HTTPConnection):
    def __init__(self) -> None:
        super().__init__("localhost", timeout=1800)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(CONTROL)


def main() -> int:
    active = json.loads((WORK / "sessions.json").read_text())["active"]
    waiting = [sid for sid, meta in active.items() if not meta.get("working", True)] or list(active)
    size = os.path.getsize(TAR)
    connection = Unix()
    began = time.monotonic()
    with open(TAR, "rb") as body:
        # refused before the whole body was read (a broken pipe): the answer says why
        with contextlib.suppress(BrokenPipeError):
            connection.request(
                "POST",
                f"/v1/sessions/{waiting[0]}/files/import?dir=import-{int(time.time())}&replace=false",
                body=body,
                headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/x-tar",
                    "Content-Length": str(size),
                },
            )
        response = connection.getresponse()
        answer = response.read()
    seconds = time.monotonic() - began
    result: dict[str, object] = {"status": response.status, "seconds": round(seconds, 2)}
    if response.status == 200:
        files = int(json.loads(answer)["files"])
        result.update(files=files, ms_per_file=round(seconds * 1000 / max(files, 1), 2))
    else:
        result["answer"] = answer[:300].decode("utf-8", "replace")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
