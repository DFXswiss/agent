"""U-HUB-dfx-app (ADR-1759 section 5): the hub's key of the one GitHub App of DFX Agent from the per-device secrets
socket (`agent_hub.dfx_app.socket_key`), with the contract of the infrastructure's existing client (`fetch.js`,
`start.sh`): one line `AGENT_HUB_DFX_APP_KEY=<base64 PEM>`, at most 1 MiB, closed by the service.

Every case runs against an inert socket (`socket_fixture.serve`) with a key the test generated: the valid answer, each
form the client refuses, a missing path, a regular file in its place, a service that never closes, and that no
refusal, repr or log line holds the value and nothing reaches `os.environ`.
"""

from __future__ import annotations

import logging
import os
import socket
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import socket_key
from agent_hub.dfx_app.provider import DfxAppError
from tests.platform.hub.dfx_app.socket_fixture import b64, serve

NAME = "AGENT_HUB_DFX_APP_KEY"


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def small_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=1024)


def test_the_socket_hands_over_the_key_in_memory(key: rsa.RSAPrivateKey) -> None:
    before = dict(os.environ)
    with serve(f"{NAME}={b64(key)}\n".encode()) as path:
        found = socket_key.fetch(path)
    assert found.public_key().public_numbers() == key.public_key().public_numbers()
    assert dict(os.environ) == before
    assert NAME not in os.environ


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda v: b"", id="empty"),
        pytest.param(lambda v: f"{NAME}={v}".encode(), id="no-final-newline"),
        pytest.param(lambda v: f"OTHER_NAME={v}\n".encode(), id="other-name"),
        pytest.param(lambda v: f"{NAME}={v}\nEXTRA=1\n".encode(), id="extra-name"),
        pytest.param(lambda v: f"{NAME}={v}\n{NAME}={v}\n".encode(), id="name-twice"),
        pytest.param(lambda v: f"{NAME}=\n".encode(), id="empty-value"),
        pytest.param(lambda v: f"{NAME}={v}\r\n".encode(), id="carriage-return"),
        pytest.param(lambda v: f"agent_hub_dfx_app_key={v}\n".encode(), id="lower-case-name"),
        pytest.param(lambda v: f"{NAME}={v[:40]}\x00{v[40:]}\n".encode(), id="nul"),
        pytest.param(lambda v: f"{NAME}=".encode() + b"\xff\xfe" + b"\n", id="not-utf8"),
        pytest.param(lambda v: f"{NAME}=bm90IGEga2V5\n".encode(), id="not-a-key"),
        pytest.param(lambda v: f"{NAME}={v[:-8]}\n".encode(), id="cut-key"),
        pytest.param(lambda v: f"{NAME}= {v}\n".encode(), id="space-in-base64"),
    ],
)
def test_every_form_the_existing_client_refuses_is_refused_without_the_value(
    key: rsa.RSAPrivateKey, answer: object, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    value = b64(key)
    with serve(answer(value)) as path, pytest.raises(DfxAppError) as raised:  # type: ignore[operator]
        socket_key.fetch(path)
    assert raised.value.code == "delivery_invalid"
    shown = str(raised.value) + repr(raised.value) + caplog.text + str(raised.value.message)
    assert value[60:120] not in shown


def test_a_key_below_2048_bits_is_refused(small_key: rsa.RSAPrivateKey) -> None:
    with serve(f"{NAME}={b64(small_key)}\n".encode()) as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path)
    assert raised.value.code == "delivery_invalid"


def test_an_answer_over_one_mebibyte_is_refused(key: rsa.RSAPrivateKey) -> None:
    with serve(b"A" * (socket_key.MAX_BYTES + 10)) as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path)
    assert raised.value.code == "delivery_invalid"


def test_a_missing_socket_is_unavailable(tmp_path: Path) -> None:
    with pytest.raises(DfxAppError) as raised:
        socket_key.fetch(tmp_path / "missing.sock")
    assert raised.value.code == "delivery_unavailable"


def test_a_plaintext_file_never_stands_in_for_the_socket(key: rsa.RSAPrivateKey, tmp_path: Path) -> None:
    """A regular file with a valid answer is refused before it is read: no file fallback."""
    path = tmp_path / "agent-hub.sock"
    path.write_text(f"{NAME}={b64(key)}\n")
    with pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path)
    assert raised.value.code == "delivery_unavailable"
    with pytest.raises(DfxAppError) as raised:
        socket_key.fetch(tmp_path)
    assert raised.value.code == "delivery_unavailable"


def test_a_socket_without_a_listener_is_unavailable(key: rsa.RSAPrivateKey) -> None:
    with serve(b"") as path:
        stale = path
    # the fixture removed its directory; a socket left without its service behaves the same
    with pytest.raises(DfxAppError) as raised:
        socket_key.fetch(stale)
    assert raised.value.code == "delivery_unavailable"


def test_a_service_that_does_not_close_times_out() -> None:
    with serve(b"", hold=True) as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path, timeout=0.3)
    assert raised.value.code == "delivery_timeout"


def test_a_service_that_trickles_its_answer_ends_at_the_overall_deadline(key: rsa.RSAPrivateKey) -> None:
    """Each byte comes well within a single read's timeout, but the whole answer never comes in time: the read ends
    with `delivery_timeout` at the one deadline of the answer, not after the answer's length times the trickle."""
    with serve(f"{NAME}={b64(key)}\n".encode(), trickle=0.02) as path:
        started = time.monotonic()
        with pytest.raises(DfxAppError) as raised:
            socket_key.fetch(path, timeout=0.5)
        elapsed = time.monotonic() - started
    assert raised.value.code == "delivery_timeout"
    assert 0.4 <= elapsed < 1.5


def test_the_deadline_spans_the_connect_and_every_read_and_the_buffer_is_wiped(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One monotonic deadline: the connect gets the whole timeout, each read only what remains; once it is spent the
    read ends before another `recv`, and the bytes read so far are overwritten."""
    now = [100.0]
    timeouts: list[float] = []
    wiped: list[bytes] = []
    original = socket_key._wipe

    def wipe(buffer: bytearray) -> None:
        original(buffer)
        wiped.append(bytes(buffer))

    class Trickle:
        def __init__(self) -> None:
            self.reads = 0
            self.closed = False

        def settimeout(self, seconds: float) -> None:
            timeouts.append(seconds)

        def recv(self, size: int) -> bytes:
            self.reads += 1
            now[0] += 0.4  # every read takes 0.4 s, each well within a single read's timeout
            return b"A"

        def close(self) -> None:
            self.closed = True

    trickle = Trickle()

    def connect(_path: str, seconds: float) -> Trickle:
        timeouts.append(seconds)
        return trickle

    monkeypatch.setattr(socket_key, "_wipe", wipe)
    with serve(b"") as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path, timeout=1.0, connect=connect, clock=lambda: now[0])  # type: ignore[arg-type]
    assert raised.value.code == "delivery_timeout"
    assert trickle.reads == 3  # 0.4 + 0.4 + 0.4 > 1.0: no fourth read
    assert trickle.closed
    assert timeouts == pytest.approx([1.0, 1.0, 0.6, 0.2])
    assert wiped == [b"\x00\x00\x00"]


def test_a_deadline_spent_before_the_connect_ends_without_a_connection() -> None:
    """The deadline is taken before the first step: once it is spent before the connect, no connection is made and
    the read ends with `delivery_timeout`, with a clock that has moved on and with no time at all."""
    now = [0.0]
    connects: list[str] = []

    def clock() -> float:
        now[0] += 1.0  # every look at the clock takes a second: the 0.5 s are spent before the connect
        return now[0]

    def connect(path: str, _seconds: float) -> socket.socket:
        connects.append(path)
        raise AssertionError("no connect after the deadline")

    with serve(b"") as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path, timeout=0.5, connect=connect, clock=clock)
    assert raised.value.code == "delivery_timeout"
    with serve(b"") as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path, timeout=0.0, connect=connect)
    assert raised.value.code == "delivery_timeout"
    assert connects == []


def test_a_normal_answer_and_a_retry_after_a_trickled_one_succeed(key: rsa.RSAPrivateKey) -> None:
    with serve(f"{NAME}={b64(key)}\n".encode(), trickle=0.02) as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path, timeout=0.3)
    assert raised.value.code == "delivery_timeout"
    with serve(f"{NAME}={b64(key)}\n".encode()) as path:
        found = socket_key.fetch(path, timeout=0.5)
    assert found.public_key().public_numbers() == key.public_key().public_numbers()


def test_the_contract_of_the_existing_client() -> None:
    """The limits are the existing client's: 1 MiB and 180 seconds (`fetch.js`)."""
    assert (socket_key.MAX_BYTES, socket_key.TIMEOUT_SECONDS, socket_key.NAME) == (1024 * 1024, 180.0, NAME)


def test_a_socket_file_without_a_listener_is_unavailable(tmp_path: Path) -> None:
    """A socket file left behind by a stopped service: the connection is refused."""
    import socket as socket_module  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    folder = Path(tempfile.mkdtemp(prefix="dfxs-", dir="/tmp"))
    path = folder / "s.sock"
    stale = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    stale.bind(str(path))
    stale.close()
    try:
        with pytest.raises(DfxAppError) as raised:
            socket_key.fetch(path)
        assert raised.value.code == "delivery_unavailable"
    finally:
        path.unlink()
        folder.rmdir()


def test_a_connection_lost_while_reading_is_unavailable_and_keeps_nothing(key: rsa.RSAPrivateKey) -> None:
    class Lost:
        def __init__(self) -> None:
            self.sent = False
            self.closed = False

        def recv(self, size: int) -> bytes:
            if not self.sent:
                self.sent = True
                return f"{NAME}={b64(key)[:100]}".encode()
            raise ConnectionResetError

        def settimeout(self, seconds: float) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    lost = Lost()
    with serve(b"") as path, pytest.raises(DfxAppError) as raised:
        socket_key.fetch(path, connect=lambda _path, _timeout: lost)  # type: ignore[arg-type,return-value]
    assert raised.value.code == "delivery_unavailable"
    assert lost.closed
