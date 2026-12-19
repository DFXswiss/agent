"""An inert per-device secrets socket for the tests of `agent_hub.dfx_app.socket_key` (ADR-1759 section 5).

`serve(answer)` binds a Unix stream socket in a fresh short directory under `/tmp` (the path of a Unix socket is
limited to about 100 bytes), answers every connection with `answer` as the per-connection service of the
infrastructure does - write, then close - and removes the directory afterwards. `hold` keeps the connection open
without an answer (a service that does not finish). The answer is built by the test from a key the test generated; no
fixture holds a key.
"""

from __future__ import annotations

import base64
import shutil
import socket
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def b64(key: rsa.RSAPrivateKey) -> str:
    """The value the socket carries: the standard base64 of the key in PEM, one line."""
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return base64.b64encode(pem).decode("ascii")


@contextmanager
def serve(answer: bytes, *, hold: bool = False, trickle: float | None = None) -> Iterator[Path]:
    """`trickle` sends the answer one byte at a time, `trickle` seconds apart (a service that never stalls a single
    read long enough for a per-read timeout, but never finishes in time either)."""
    folder = Path(tempfile.mkdtemp(prefix="dfxs-", dir="/tmp"))
    path = folder / "s.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    server.settimeout(0.2)
    stop = threading.Event()
    held: list[socket.socket] = []

    def run() -> None:
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if hold:
                held.append(conn)
                continue
            with conn:
                if trickle is None:
                    conn.sendall(answer)
                    continue
                for index in range(len(answer)):
                    if stop.wait(trickle):
                        break
                    try:
                        conn.sendall(answer[index : index + 1])
                    except OSError:
                        break

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield path
    finally:
        stop.set()
        thread.join(timeout=2)
        for conn in held:
            conn.close()
        server.close()
        shutil.rmtree(folder, ignore_errors=True)
