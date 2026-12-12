"""U-GST-bootkey: the boot key of the guest agent (ADR-538 section 3, step P3; 04-crypto.md section 4.15b; key-model.md
KM-37; ``agent_guest.bootkey``).

The control process draws the key pair at its start, names the public key in every session start answer and opens what
was sealed to it; the private key is never written anywhere. A control process without the pinned library does not
start.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hpke as pyca_hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

from agent_guest import bootkey
from agent_guest.config import ConfigError, GuestConfig, load_config
from agent_guest.control import ControlContext, ControlService, StartupError
from agent_guest.schema import SchemaSet
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode
from tests.platform.guest import cryptolib
from tests.platform.guest.conftest import FakeClock

INFO = b"agent.dfx.swiss/v1/test-item\x00"
SUITE = pyca_hpke.Suite(pyca_hpke.KEM.X25519, pyca_hpke.KDF.HKDF_SHA256, pyca_hpke.AEAD.AES_256_GCM)


@pytest.fixture
def library(tmp_path: Path) -> Iterator[str]:
    """A library directory of this test only (``cryptolib.library``), taken off the import path afterwards."""
    path = cryptolib.library(tmp_path / "crypto")
    yield path
    while path in sys.path:
        sys.path.remove(path)


def test_a_boot_key_is_an_x25519_key_pair_whose_public_key_is_named_as_text(library: str, schemas: SchemaSet) -> None:
    key = bootkey.create(library)
    assert len(key.public) == bootkey.PUBLIC_BYTES == 32
    X25519PublicKey.from_public_bytes(key.public)
    assert len(key.public_text) == 43
    assert b64u_decode(key.public_text, 32) == key.public
    assert schemas.errors("common.json#/$defs/b64u_32", key.public_text) == []


def test_every_start_draws_a_new_key(library: str) -> None:
    assert bootkey.create(library).public != bootkey.create(library).public


def test_the_library_path_comes_first_on_the_import_path_and_only_once(library: str) -> None:
    assert library not in sys.path
    bootkey.create(library)
    bootkey.create(library)
    assert sys.path[0] == library
    assert sys.path.count(library) == 1


def test_it_opens_what_the_platform_seals_to_it(library: str) -> None:
    """The seal of 04-crypto.md section 1 (`agent_runner.crypto.hpke`, the copy of the reference) and pyca's own."""
    key = bootkey.create(library)
    for plaintext in (b"", b"grant", bytes(range(256)) * 300):
        assert key.open(INFO, hpke.seal(key.public, INFO, plaintext)) == plaintext
        sealed = SUITE.encrypt(plaintext, X25519PublicKey.from_public_bytes(key.public), info=INFO)
        assert key.open(INFO, sealed) == plaintext


def test_it_opens_nothing_else(library: str) -> None:
    key, other = bootkey.create(library), bootkey.create(library)
    sealed = hpke.seal(key.public, INFO, b"grant")
    refused = {
        "another key": (other, INFO, sealed),
        "another info": (key, INFO + b"x", sealed),
        "a changed ciphertext": (key, INFO, sealed[:-1] + bytes([sealed[-1] ^ 1])),
        "a changed enc": (key, INFO, bytes([sealed[0] ^ 1]) + sealed[1:]),
        "a small-order point": (key, INFO, bytes(32) + sealed[32:]),
        "a cut tag": (key, INFO, sealed[:-1]),
    }
    for name, (holder, info, item) in refused.items():
        with pytest.raises(bootkey.BootKeyError) as error:
            holder.open(info, item)
        assert error.value.code == "decrypt_failed", name
        assert str(error.value) == "decrypt_failed"
    for short in (b"", sealed[:32], sealed[:47]):
        with pytest.raises(bootkey.BootKeyError) as error:
            key.open(INFO, short)
        assert error.value.code == "hpke_short"
    assert len(hpke.seal(key.public, INFO, b"")) == bootkey.PUBLIC_BYTES + bootkey.TAG_BYTES == 48


def test_the_private_key_has_no_accessor_and_no_text(library: str) -> None:
    key = bootkey.create(library)
    private = vars(key)["_private"]
    assert isinstance(private, X25519PrivateKey)
    public = {name for name in dir(key) if not name.startswith("_")}
    assert public == {"open", "public", "public_text"}
    secret = private.private_bytes_raw()
    for text in (repr(key), str(key), repr(vars(key))):
        assert secret.hex() not in text
        assert repr(secret) not in text


def test_without_the_library_there_is_no_boot_key(library: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "cryptography.exceptions", None)
    with pytest.raises(bootkey.BootKeyError) as error:
        bootkey.create(library)
    assert error.value.code == "bootkey_unavailable"


def unavailable(path: Path) -> None:
    try:
        with pytest.raises(bootkey.BootKeyError) as error:
            bootkey.create(str(path))
        assert error.value.code == "bootkey_unavailable"
    finally:
        while str(path) in sys.path:
            sys.path.remove(str(path))


def test_a_library_that_is_importable_from_elsewhere_is_no_library(tmp_path: Path) -> None:
    """The interpreter of this test can import ``cryptography`` (the tests above do): a control process must not
    take that copy when its configured directory is missing, empty or holds another one - it has no boot key then."""
    assert importlib.util.find_spec("cryptography") is not None
    unavailable(tmp_path / "missing")
    empty = tmp_path / "empty"
    empty.mkdir()
    unavailable(empty)
    # a directory with a package of that name that is not the loaded one
    other = tmp_path / "other"
    (other / "cryptography").mkdir(parents=True)
    (other / "cryptography" / "__init__.py").write_text("", encoding="utf-8")
    unavailable(other)
    # a file where the package's directory should be
    odd = tmp_path / "odd"
    odd.mkdir()
    (odd / "cryptography").write_text("", encoding="utf-8")
    unavailable(odd)


def test_the_library_path_is_a_setting_with_the_goldens_default() -> None:
    assert load_config({}).crypto_lib == "/opt/agent-guest/crypto"
    assert load_config({"AGENT_GUEST_CRYPTO_LIB": "/srv/lib"}).crypto_lib == "/srv/lib"
    for value in ("", "relative/lib", "/a\nb", "/a\x00b"):
        with pytest.raises(ConfigError) as error:
            load_config({"AGENT_GUEST_CRYPTO_LIB": value})
        assert error.value.name == "CRYPTO_LIB"


def test_the_control_process_holds_one_key_it_can_open_items_with(
    context: ControlContext, guest_config: GuestConfig
) -> None:
    key = context.boot_key
    assert isinstance(key, bootkey.BootKey)
    assert guest_config.crypto_lib in sys.path
    assert key.open(INFO, hpke.seal(b64u_decode(key.public_text, 32), INFO, b"for this guest")) == b"for this guest"


def test_a_restarted_control_process_has_a_new_key(guest_config: GuestConfig, clock: FakeClock) -> None:
    keys = []
    for _ in range(2):
        service = ControlService(guest_config, clock)
        context = service.start()
        try:
            keys.append(context.boot_key.public)
        finally:
            service.stop()
    assert keys[0] != keys[1]


def test_a_control_process_without_the_library_does_not_start(guest_config: GuestConfig, clock: FakeClock) -> None:
    """Nothing is patched: ``cryptography`` is importable in this process, and the control process still refuses to
    start, because the library is not at its configured path."""
    config = replace(guest_config, crypto_lib="/nonexistent/agent-guest/crypto")
    service = ControlService(config, clock)
    try:
        with pytest.raises(StartupError) as error:
            service.start()
        assert (error.value.code, error.value.item) == ("bootkey_unavailable", "/nonexistent/agent-guest/crypto")
        assert service.context is None
        assert not os.path.exists(config.control_socket)
    finally:
        while config.crypto_lib in sys.path:
            sys.path.remove(config.crypto_lib)
