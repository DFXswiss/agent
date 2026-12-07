"""U-RUN-cfpages-blake3 (ADR-524 section 4): the plain-Python BLAKE3 of the asset keys against the official test
vectors (input `i % 251` for `i` in `range(length)`; the 32-byte hashes of BLAKE3's `test_vectors.json`, which the
reference implementation reproduces), and the faster module `blake3` taken when it is installed."""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from agent_runner.cfpages import blake3

VECTORS = {
    0: "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
    1: "2d3adedff11b61f14c886e35afa036736dcd87a74d27b5c1510225d0f592e213",
    63: "e9bc37a594daad83be9470df7f7b3798297c3d834ce80ba85d6e207627b7db7b",
    64: "4eed7141ea4a5cd4b788606bd23f46e212af9cacebacdc7d1f4c6dc7f2511b98",
    65: "de1e5fa0be70df6d2be8fffd0e99ceaa8eb6e8c93a63f2d8d1c30ecb6b263dee",
    1023: "10108970eeda3eb932baac1428c7a2163b0e924c9a9e25b35bba72b28f70bd11",
    1024: "42214739f095a406f3fc83deb889744ac00df831c10daa55189b5d121c855af7",
    1025: "d00278ae47eb27b34faecf67b4fe263f82d5412916c1ffd97c8cb7fb814b8444",
    2048: "e776b6028c7cd22a4d0ba182a8bf62205d2ef576467e838ed6f2529b85fba24a",
    2049: "5f4d72f40d7a5f82b15ca2b2e44b1de3c2ef86c426c95c1af0b6879522563030",
    3072: "b98cb0ff3623be03326b373de6b9095218513e64f1ee2edd2525c7ad1e5cffd2",
    3073: "7124b49501012f81cc7f11ca069ec9226cecb8a2c850cfe644e327d22d3e1cd3",
    4096: "015094013f57a5277b59d8475c0501042c0b642e531b0a1c8f58d2163229e969",
    4097: "9b4052b38f1c5fc8b1f9ff7ac7b27cd242487b3d890d15c96a1c25b8aa0fb995",
    5120: "9cadc15fed8b5d854562b26a9536d9707cadeda9b143978f319ab34230535833",
    5121: "628bd2cb2004694adaab7bbd778a25df25c47b9d4155a55f8fbd79f2fe154cff",
    6144: "3e2e5b74e048f3add6d21faab3f83aa44d3b2278afb83b80b3c35164ebeca205",
    7168: "61da957ec2499a95d6b8023e2b0e604ec7f6b50e80a9678b89d2628e99ada77a",
    8192: "aae792484c8efe4f19e2ca7d371d8c467ffb10748d8a5a1ae579948f718a2a63",
    8193: "bab6c09cb8ce8cf459261398d2e7aef35700bf488116ceb94a36d0f5f1b7bc3b",
    16384: "f875d6646de28985646f34ee13be9a576fd515f76b5b0a26bb324735041ddde4",
    31744: "62b6960e1a44bcc1eb1a611a8d6235b6b4b78f32e7abc4fb4c6cdcce94895c47",
    102400: "bc3e3d41a1146b069abffad3c0d44860cf664390afce4d9661f7902e7943e085",
}


@pytest.mark.parametrize(("length", "expected"), sorted(VECTORS.items()))
def test_the_reference_hash_matches_the_official_vectors(length: int, expected: str) -> None:
    assert blake3.reference(bytes(index % 251 for index in range(length))).hex() == expected


def test_the_installed_module_is_taken_when_there_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = ModuleType("blake3")

    class Hasher:
        def __init__(self, data: bytes) -> None:
            self.data = data

        def digest(self) -> bytes:
            return blake3.reference(self.data)

    fake.blake3 = Hasher  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "blake3", fake)
    native = blake3._native()
    assert native is not None
    assert native(b"").hex() == VECTORS[0]
    monkeypatch.setitem(sys.modules, "blake3", None)  # an import of it fails: the reference is used
    assert blake3._native() is None
    assert blake3.digest(b"x") == blake3.reference(b"x")
