"""U-RUN-tunnel (vector): the records of `agent_runner.vnc.tunnel` as the browser terminal reads and writes them
(KONZEPT E-56 change of 2026-12-04). `web/tests/core/terminal/tunnel-vector.json` holds a fixed key, request ID and the
records of both directions; this test computes them again with the runner's code, and the web client's test
(`web/tests/core/terminal/tunnel.test.ts`) checks its own records against the same file, so both sides agree byte for
byte. `python tests/platform/runner/vnc/test_tunnel_vector.py` writes the file anew."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path

from agent_runner.vnc.tunnel import CLIENT, DEVICE, Tunnel

VECTOR = Path(__file__).resolve().parents[4] / "web" / "tests" / "core" / "terminal" / "tunnel-vector.json"
REQUEST_ID = "01a24224-0af1-7068-9d51-8df40839013b"
CHUNKS = {"c2d": ["SSH-2.0-agent-browser", "\x03", ""], "d2c": ["SSH-2.0-OpenSSH_9.6", "\x1b[2J\x1b[H", ""]}


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def build() -> dict[str, object]:
    key = hashlib.sha256(b"agent.dfx.swiss vectors v1 terminal tunnel").digest()
    client, device = Tunnel(key, REQUEST_ID, CLIENT), Tunnel(key, REQUEST_ID, DEVICE)
    records = {
        "c2d": [b64u(client.seal(chunk.encode())) for chunk in CHUNKS["c2d"]],
        "d2c": [b64u(device.seal(chunk.encode())) for chunk in CHUNKS["d2c"]],
    }
    return {
        "about": "Records of a terminal tunnel (agent_runner.vnc.tunnel, ADR-106 section 3): written by this test.",
        "key": b64u(key),
        "request_id": REQUEST_ID,
        "chunks": CHUNKS,
        "records": records,
    }


def text() -> str:
    return json.dumps(build(), indent=2, sort_keys=True) + "\n"


def test_the_vector_file_is_the_runners_records() -> None:
    assert VECTOR.read_text(encoding="utf-8") == text()


def test_the_records_open_on_the_other_side() -> None:
    data = build()
    key = base64.urlsafe_b64decode(str(data["key"]) + "=")
    device = Tunnel(key, REQUEST_ID, DEVICE)
    client = Tunnel(key, REQUEST_ID, CLIENT)
    records = data["records"]
    assert isinstance(records, dict)
    for record, chunk in zip(records["c2d"], CHUNKS["c2d"], strict=True):
        assert device.open(base64.urlsafe_b64decode(record + "=" * (-len(record) % 4))) == chunk.encode()
    for record, chunk in zip(records["d2c"], CHUNKS["d2c"], strict=True):
        assert client.open(base64.urlsafe_b64decode(record + "=" * (-len(record) % 4))) == chunk.encode()


if __name__ == "__main__":  # pragma: no cover - writes the vector file
    VECTOR.parent.mkdir(parents=True, exist_ok=True)
    VECTOR.write_text(text(), encoding="utf-8")
    sys.exit(0)
