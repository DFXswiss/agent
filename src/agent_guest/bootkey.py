"""The boot key of the guest agent (ADR-538 section 3, step P3; 04-crypto.md section 4.15b; key-model.md KM-37).

The control process draws one X25519 key pair when it starts and keeps the private key in its memory only: it is
never written to a file, the journal, a log or a socket, and a restart of the control process or of the VM draws a new
one. The public key is reported in the answer of ``POST /v1/sessions`` (``boot_key``, 03-api.md section 7.1), so a
central party can seal an item to this guest and the runner, which carries the item, cannot open it. A guest of a
golden before P3 reports no key; its sessions keep the former path (ADR-538 section 4).

**Sealing.** An item sealed to the boot key is the single-shot HPKE seal of 04-crypto.md section 1 (RFC 9180 base
mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-256-GCM, empty AAD), ``enc(32) || ct``; its ``info`` is named by
the step that defines the item, never by this module. ``BootKey.open`` is the only use of the private key.

**The library.** X25519 and HPKE are not in the standard library. This module is the one place of the guest package
that imports pyca ``cryptography``, and only inside its functions, so every other process that loads the package (the
API process, the agent tool, the sandbox helpers) stays without it. The golden unpacks the wheels pinned in
``images/versions.json`` into ``/opt/agent-guest/crypto`` (``AGENT_GUEST_CRYPTO_LIB``), owned by root with mode
``0700``: the control process runs as root and reads it, the API process (``platform``) and the session accounts do
not. A control process that cannot load the library from exactly that directory does not start
(``bootkey_unavailable``) - also when another copy of the library is importable: there is no guest of this stand
without a boot key and none that takes its cryptography from elsewhere.
"""

from __future__ import annotations

import base64
import importlib
import os
import sys
from typing import Any

PUBLIC_BYTES = 32
"""An X25519 public key, and ``enc`` of a sealed item."""
TAG_BYTES = 16
"""The AES-GCM tag: the shortest sealed item is ``enc`` and the tag of an empty plaintext."""


class BootKeyError(Exception):
    """``bootkey_unavailable`` (the library does not load), ``hpke_short`` or ``decrypt_failed`` (04-crypto.md
    section 8), and ``key_invalid`` for a recipient key ``seal_to`` cannot seal to."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _library(path: str) -> tuple[Any, Any, type[Exception]]:
    """pyca's HPKE module, its X25519 private key class and the error of a failed open, loaded from ``path``, which
    comes first on the import path (``bootkey_unavailable`` when it does not load or loaded from elsewhere)."""
    if path not in sys.path:
        sys.path.insert(0, path)
    # inside the function on purpose: only the control process, which makes a boot key, ever loads the library
    try:
        import cryptography  # noqa: PLC0415
        from cryptography.exceptions import InvalidTag  # noqa: PLC0415
        from cryptography.hazmat.primitives import hpke  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey  # noqa: PLC0415
    except ImportError:
        raise BootKeyError("bootkey_unavailable") from None
    # the library that loaded is the one of `path` and no other copy the interpreter happens to find (a system
    # package, a copy loaded earlier): another one is as good as none
    try:
        pinned = os.path.samefile(os.path.join(path, "cryptography", "__init__.py"), str(cryptography.__file__))
    except OSError:
        pinned = False
    if not pinned:
        raise BootKeyError("bootkey_unavailable")
    return hpke, X25519PrivateKey, InvalidTag


class BootKey:
    """The key pair of this start of the control process; the private key has no accessor."""

    def __init__(self, hpke: Any, private: Any, refused: type[Exception]) -> None:
        self._suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
        self._private = private
        self._refused = refused
        self.public: bytes = private.public_key().public_bytes_raw()

    @property
    def public_text(self) -> str:
        """The public key as base64url without padding (43 characters), as the session start answer names it."""
        return base64.urlsafe_b64encode(self.public).rstrip(b"=").decode("ascii")

    def open(self, info: bytes, sealed: bytes) -> bytes:
        """The plaintext of ``enc || ct`` sealed to this key under ``info``: ``hpke_short`` below ``enc`` and the tag,
        ``decrypt_failed`` for every other failure (another key, another ``info``, a changed byte)."""
        if len(sealed) < PUBLIC_BYTES + TAG_BYTES:
            raise BootKeyError("hpke_short")
        try:
            opened: bytes = self._suite.decrypt(sealed, self._private, info=info)
        except self._refused:
            raise BootKeyError("decrypt_failed") from None
        return opened


def create(library: str) -> BootKey:
    """A new boot key (``bootkey_unavailable`` when the library of ``library`` does not load)."""
    hpke, private_key, refused = _library(library)
    return BootKey(hpke, private_key.generate(), refused)


# -- the other primitives of a handed-over operation (ADR-538 section 4b; 04-crypto.md sections 4.15f and 4.15g) ----
# The control process seals an item to the central executor the hub named and opens the parts of a transfer whose key
# its boot key opened (``agent_guest.handover``). They use the library ``create`` loaded from its pinned directory; the
# imports stay inside the functions, so no other process that loads the package loads the library.

NONCE_BYTES = 12
"""The AES-GCM nonce in front of an item's content and of each part."""


def seal_to(public: bytes, info: bytes, plaintext: bytes) -> bytes:
    """The single-shot HPKE seal of 04-crypto.md section 1 to the X25519 key ``public`` (``enc || ct``, empty AAD);
    ``key_invalid`` for a key that is not 32 bytes and for a small-order point (all zero bytes, for example), whose
    shared secret the library refuses."""
    from cryptography.hazmat.primitives import hpke  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey  # noqa: PLC0415

    suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
    try:
        recipient = X25519PublicKey.from_public_bytes(public)
        sealed: bytes = suite.encrypt(plaintext, recipient, info=info)
    except ValueError:
        raise BootKeyError("key_invalid") from None
    return sealed


def aead_seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """``nonce(12) || AES-256-GCM(key, plaintext, aad)`` with a random nonce."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415

    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def ed25519_key() -> Any:
    """A new Ed25519 private key of the library ``create`` loaded from its pinned directory: the key of the session
    VM's own link to the hub (ML-06 second part, ``agent_guest.hublink``), held in this process's memory only, like the
    boot key. The module is named to the importer, so only the control process, which made the boot key, loads it."""
    module = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
    return module.Ed25519PrivateKey.generate()


def aead_open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    """The inverse of ``aead_seal``: ``decrypt_failed`` for a short blob, another key or AAD or a changed byte."""
    from cryptography.exceptions import InvalidTag  # noqa: PLC0415
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415

    if len(blob) < NONCE_BYTES + TAG_BYTES:
        raise BootKeyError("decrypt_failed")
    try:
        opened: bytes = AESGCM(key).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], aad)
    except InvalidTag:
        raise BootKeyError("decrypt_failed") from None
    return opened
