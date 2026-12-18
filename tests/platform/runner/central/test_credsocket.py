"""The credentials of an external image rule from the secrets socket of the executor's own device
(`agent_runner.central.credsocket`; ADR-538 section 4c, amendment of #1632): a fake of DFXServer/dfxcore's `serve.sh`
answers on a real Unix socket, and every way the socket can fail refuses - never a fall back."""

from __future__ import annotations

import base64
import contextlib
import os
import shutil
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from agent_runner.central import builds, credsocket

NAMES = {
    "source": "socket",
    "app_id": 7,
    "token_host": "auth.registry.test",
    "registry_token": "REGISTRY_TOKEN",
    "registry_username": "REGISTRY_USERNAME",
    "signing_key": "IMAGE_SIGNING_KEY",
    "app_key": "BUILD_APP_KEY",
}
SIGNING = ec.generate_private_key(ec.SECP256R1())
APP = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def pem(key: ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey) -> str:
    found: bytes = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return found.decode()


def line(value: str) -> str:
    """A key as the socket carries it: the base64 of its PEM in one line (`base64 -w0 key.pem`)."""
    return base64.b64encode(value.encode()).decode()


def answer(**values: str) -> bytes:
    found = {
        "OTHER_STACK_VALUE": "not-for-the-builds",
        "REGISTRY_TOKEN": "dckr_pat_example",
        "REGISTRY_USERNAME": "example-org",
        "IMAGE_SIGNING_KEY": line(pem(SIGNING)),
        "BUILD_APP_KEY": line(pem(APP)),
        **values,
    }
    return "".join(f"{name}={value}\n" for name, value in found.items() if value is not None).encode()


@contextlib.contextmanager
def short_dir() -> Iterator[Path]:
    """A directory short enough for a Unix socket's path, of this user, mode 0700."""
    found = Path(tempfile.mkdtemp(prefix="cs", dir="/tmp"))
    try:
        yield found
    finally:
        shutil.rmtree(found, ignore_errors=True)


@contextlib.contextmanager
def served(data: bytes | None, *, mode: int = 0o600, hold: threading.Event | None = None) -> Iterator[Path]:
    """A fake of dfxcore's `serve.sh`: every connection gets `data` and is closed (None: closed at once, as `serve.sh`
    on a failure of its own); with `hold`, the answer waits for it."""
    with short_dir() as directory:
        path = directory / "builds.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, mode)
        server.listen(4)
        server.settimeout(0.05)
        stop = threading.Event()

        def loop() -> None:
            while not stop.is_set():
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    continue
                with connection:
                    if hold is not None:
                        hold.wait(5)
                    if data:
                        with contextlib.suppress(OSError):
                            connection.sendall(data)

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        try:
            yield path
        finally:
            stop.set()
            if hold is not None:
                hold.set()
            thread.join(5)
            server.close()


def refused(code: str, path: Path | None, names: Any = NAMES, **kwargs: Any) -> None:
    with pytest.raises(builds.Refused) as found:
        credsocket.external(path, names, **kwargs)
    assert found.value.code == code
    assert str(found.value) == code  # a refusal names its code only, never a value


def test_the_values_come_from_the_socket_in_memory_only() -> None:
    with served(answer()) as path:
        found = credsocket.external(path, NAMES)
        assert (found.registry_username, found.registry_token) == ("example-org", "dckr_pat_example")
        assert found.signing_key == pem(SIGNING).strip()
        assert found.app_key == pem(APP).strip()
        assert "dckr_pat_example" not in repr(found)  # never shown
        assert credsocket.read(path, ["REGISTRY_TOKEN"]) == {"REGISTRY_TOKEN": "dckr_pat_example"}  # only what is named
        assert sorted(entry.name for entry in path.parent.iterdir()) == ["builds.sock"]  # nothing written


def test_without_the_setting_nothing_is_read() -> None:
    refused(credsocket.UNAVAILABLE, None)
    assert not credsocket.ready(None)


def test_ready_checks_the_socket_without_reading_it() -> None:
    hold = threading.Event()
    with served(answer(), hold=hold) as path:
        assert credsocket.ready(path)  # no connection: the held answer is never waited for
        path.chmod(0o660)
        assert not credsocket.ready(path)
        hold.set()


def test_a_missing_path_or_no_socket_is_refused() -> None:
    with short_dir() as directory:
        refused(credsocket.UNAVAILABLE, directory / "absent.sock")
        (directory / "file.sock").write_text("REGISTRY_TOKEN=x\n")
        os.chmod(directory / "file.sock", 0o600)
        refused(credsocket.UNAVAILABLE, directory / "file.sock")
        refused(credsocket.UNAVAILABLE, directory)


def test_a_link_to_the_socket_is_refused() -> None:
    with served(answer()) as path:
        link = path.parent / "link.sock"
        link.symlink_to(path)
        refused(credsocket.UNAVAILABLE, link)


@pytest.mark.parametrize("mode", [0o660, 0o666, 0o604, 0o620])
def test_a_socket_others_may_open_is_refused(mode: int) -> None:
    with served(answer(), mode=mode) as path:
        refused(credsocket.UNAVAILABLE, path)


def test_a_socket_of_another_owner_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with served(answer()) as path:
        monkeypatch.setattr(os, "geteuid", lambda: os.stat(path).st_uid + 1)
        refused(credsocket.UNAVAILABLE, path)


def test_a_directory_others_may_write_is_refused() -> None:
    with served(answer()) as path:
        os.chmod(path.parent, 0o777)
        refused(credsocket.UNAVAILABLE, path)
        os.chmod(path.parent, 0o700)
        assert credsocket.external(path, NAMES).registry_username == "example-org"


def test_a_directory_of_another_owner_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with served(answer()) as path:
        real = Path.lstat

        def lstat(self: Path) -> Any:
            found = real(self)
            if self == path.parent:
                return os.stat_result((found.st_mode, 0, 0, 0, found.st_uid + 4242, 0, 0, 0, 0, 0))
            return found

        monkeypatch.setattr(Path, "lstat", lstat)
        refused(credsocket.UNAVAILABLE, path)


def test_a_socket_nobody_serves_is_refused() -> None:
    with short_dir() as directory:
        path = directory / "dead.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, 0o600)
        server.close()  # the file stays, nobody listens: the connection is refused
        refused(credsocket.UNAVAILABLE, path)


def test_an_empty_answer_is_refused() -> None:
    """`serve.sh` sends nothing on every failure of its own (PIN guard, a value that did not decrypt)."""
    with served(None) as path:
        refused(credsocket.UNAVAILABLE, path)


def test_an_answer_that_does_not_come_in_time_is_refused() -> None:
    hold = threading.Event()
    with served(answer(), hold=hold) as path:
        refused(credsocket.UNAVAILABLE, path, timeout=0.2)
        hold.set()


def test_an_answer_too_large_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credsocket, "MAX_BYTES", 64)
    with served(answer()) as path:
        refused(credsocket.UNAVAILABLE, path)


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe=\n",  # no UTF-8
        b"REGISTRY_TOKEN=x",  # no final line break
        b"REGISTRY_TOKEN=x\r\n",  # CR
        b"registry_token=x\n",  # a name out of form
        b"REGISTRY_TOKEN x\n",
        b"REGISTRY_TOKEN=a\x00b\n",  # NUL
        b"\n",
    ],
)
def test_an_answer_out_of_form_is_refused(data: bytes) -> None:
    with served(data) as path:
        refused(credsocket.INVALID, path)


def test_a_name_twice_is_refused() -> None:
    with served(answer() + b"REGISTRY_TOKEN=second\n") as path:
        refused(credsocket.INVALID, path)


@pytest.mark.parametrize("name", ["REGISTRY_TOKEN", "REGISTRY_USERNAME", "IMAGE_SIGNING_KEY", "BUILD_APP_KEY"])
def test_a_missing_or_empty_value_is_refused(name: str) -> None:
    with served(answer(**{name: None})) as path:  # type: ignore[arg-type]
        refused(credsocket.MISSING, path)
    with served(answer(**{name: ""})) as path:
        refused(credsocket.MISSING, path)


@pytest.mark.parametrize(
    "values",
    [
        {"REGISTRY_TOKEN": "has space"},
        {"REGISTRY_USERNAME": "x" * 4097},
        {"IMAGE_SIGNING_KEY": "not base64!"},
        {"IMAGE_SIGNING_KEY": line("no pem")},
        {"IMAGE_SIGNING_KEY": base64.b64encode(b"\xff\xfe").decode()},
        {"IMAGE_SIGNING_KEY": "A" * (credsocket.MAX_KEY_CHARS + 4)},
        {"IMAGE_SIGNING_KEY": line(pem(APP))},  # an RSA key signs no image
        {"IMAGE_SIGNING_KEY": line(pem(ec.generate_private_key(ec.SECP384R1())))},
        {"BUILD_APP_KEY": line("-----BEGIN X-----\nnot a key line!\n-----END X-----")},
    ],
)
def test_a_value_out_of_its_form_is_refused(values: dict[str, str]) -> None:
    with served(answer(**values)) as path:
        refused(credsocket.INVALID, path)


@pytest.mark.parametrize("names", [[], ["A", "A"], ["lower"]])
def test_names_out_of_form_are_refused_before_any_read(names: list[str]) -> None:
    with pytest.raises(builds.Refused, match=credsocket.INVALID):
        credsocket.read(Path("/nonexistent/socket"), names)
