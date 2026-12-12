"""U-RUN-crypto (ADR-1035 section 5, 04-crypto.md section 4.11c): the sealed name of a watched repository and the
sealed body, tag and fingerprint of a pull request of the repository overview, and every refusal."""

from __future__ import annotations

import json

import pytest

from agent_runner.crypto import aead
from agent_runner.crypto import repos as crypto
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError

WK = bytes(range(32))
ORG = "11111111-1111-7111-8111-111111111111"
WG = "22222222-2222-7222-8222-222222222222"
WATCH = "33333333-3333-7333-8333-333333333333"
KEYS = crypto.keys(WK)
BODY = {
    "author": "someone",
    "base": "develop",
    "head": "feature/x",
    "number": 12,
    "repo": "Example-Org/Example.Repo",
    "title": "Grüezi \u2013 a title",
    "updated_at": "2026-12-12T12:00:00Z",
}


def code(error: pytest.ExceptionInfo[CryptoError]) -> str:
    return error.value.code


VECTOR_NAME = (
    "AAAAAAAAAAAAAAAAlW0i53hYBar99evL3bz3ynAFGnqaG5RX4jj2i6p9-BKf_sOtZMfZ9-HCJqKpdPeL3Lyl7Prs7dLV_lks24-W4oVZzhUTisfFIv"
    "q6D4a59pbWWRlk38Y0P6qOyGFTfGKMkjqkKIhcw0xJDAVwQvJ8BIpXWyqIrq11J0QLGtabrnFDjYs7JL24it7j7F2R9fjIOTxsEg_xsCutmD0W2SnU"
    "ZvD3KA2uQ9muQF6FvIrFN2c"
)
VECTOR_TAG, VECTOR_FP = "e3bPuu4YESfhbaO03-UxZ5P3fwoeHk7wr7U0nEA9lPw", "U6odYWr8b8OFfDb0h-box_9j9Sl9_cqJp09ZB_YWEIw"


def test_the_shared_values_of_the_browser_twin() -> None:
    """`web/tests/core/crypto/repos.test.ts` opens exactly these values (fixed nonces): one sealing, two readers."""
    body = {
        "author": "someone",
        "base": "develop",
        "head": "feature/grüezi",
        "number": 42,
        "repo": "Example-Org/Example.Repo",
        "title": 'Grüezi \u2013 a title with "quotes" and \\ backslash',
        "updated_at": "2026-12-12T12:00:00Z",
    }
    name = crypto.seal_watch(
        KEYS["watch"], org=ORG, wg=WG, epoch=3, watch_id=WATCH, repo="Example-Org/Example.Repo", nonce=bytes(12)
    )
    assert name == VECTOR_NAME
    tag, sealed, fp = crypto.seal_pull(KEYS, watch_id=WATCH, epoch=3, body=body, nonce=bytes([1]) * 12)
    assert (tag, fp) == (VECTOR_TAG, VECTOR_FP)
    assert sealed.startswith("AQEBAQEBAQEBAQEBDmeViFj931603RlNzIV77eg0MBGC12mU")


def test_the_keys_differ_and_derive_from_the_workgroup_key() -> None:
    assert len({*KEYS.values()}) == 4
    assert crypto.keys(WK) == KEYS
    assert crypto.keys(bytes(32)) != KEYS


def test_a_watched_name_seals_and_opens() -> None:
    sealed = crypto.seal_watch(KEYS["watch"], org=ORG, wg=WG, epoch=2, watch_id=WATCH, repo="Example-Org/repo")
    assert len(sealed) == 251
    opened = crypto.open_watch(KEYS["watch"], org=ORG, wg=WG, epoch=2, watch_id=WATCH, sealed=sealed)
    assert opened == "Example-Org/repo"
    # bound to the organization, workgroup, epoch and entry
    for changes in ({"org": WG}, {"wg": ORG}, {"epoch": 3}, {"watch_id": ORG}):
        args = {"org": ORG, "wg": WG, "epoch": 2, "watch_id": WATCH, **changes}
        with pytest.raises(CryptoError) as error:
            crypto.open_watch(KEYS["watch"], sealed=sealed, **args)  # type: ignore[arg-type]
        assert code(error) == "decrypt_failed"


def _seal_text(text: bytes, size: int = crypto.WATCH_BYTES) -> str:
    aad = crypto.watch_aad(ORG, WG, 1, WATCH)
    return b64u_encode(aead.seal_blob(KEYS["watch"], text + bytes(size - len(text)), aad))


@pytest.mark.parametrize(
    "text",
    [b"not json", b'{"other":"a/b"}', b'{"repo":"bad name"}', b'{"repo": "a/b"}', b"[1]"],
)
def test_a_watched_name_out_of_form_is_refused(text: bytes) -> None:
    with pytest.raises(CryptoError) as error:
        crypto.open_watch(KEYS["watch"], org=ORG, wg=WG, epoch=1, watch_id=WATCH, sealed=_seal_text(text))
    assert code(error) == "header_invalid"


def test_a_bad_repository_name_is_refused() -> None:
    for repo in ("no-slash", "-x/y", 5):
        with pytest.raises(CryptoError):
            crypto.repo_name(repo)
    with pytest.raises(CryptoError):
        crypto.seal_watch(KEYS["watch"], org=ORG, wg=WG, epoch=1, watch_id=WATCH, repo="bad")


def test_a_pull_request_seals_and_opens_bound_to_its_tag() -> None:
    tag, sealed, fp = crypto.seal_pull(KEYS, watch_id=WATCH, epoch=1, body=BODY)
    assert tag == crypto.tag(KEYS["tag"], "example-org/example.repo", 12)
    blob = b64u_decode(sealed)
    assert (len(blob) - 28) % crypto.PULL_BLOCK == 0
    assert crypto.open_pull(KEYS, watch_id=WATCH, epoch=1, pull_tag=tag, sealed=sealed) == BODY
    # equal content, equal fingerprint, whatever the nonce
    again = crypto.seal_pull(KEYS, watch_id=WATCH, epoch=1, body=BODY)
    assert (again[0], again[2]) == (tag, fp)
    assert again[1] != sealed
    assert crypto.seal_pull(KEYS, watch_id=WATCH, epoch=1, body={**BODY, "title": "other"})[2] != fp
    # another tag of the same entry does not open it
    other = crypto.tag(KEYS["tag"], "example-org/example.repo", 13)
    with pytest.raises(CryptoError) as error:
        crypto.open_pull(KEYS, watch_id=WATCH, epoch=1, pull_tag=other, sealed=sealed)
    assert code(error) == "decrypt_failed"


def test_a_long_title_is_cut() -> None:
    long = {**BODY, "title": "x" * 1000}
    tag, sealed, _fp = crypto.seal_pull(KEYS, watch_id=WATCH, epoch=1, body=long)
    assert crypto.open_pull(KEYS, watch_id=WATCH, epoch=1, pull_tag=tag, sealed=sealed)["title"] == "x" * 300


@pytest.mark.parametrize(
    "changes",
    [{"extra": 1}, {"author": 5}, {"base": "b" * 300}, {"number": 0}, {"repo": "bad"}, {"title": None}],
)
def test_a_body_out_of_form_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(CryptoError) as error:
        crypto.pull_body({**BODY, **changes})
    assert code(error) == "header_invalid"


def test_a_body_beyond_the_largest_block_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crypto, "PULL_MAX", 64)
    with pytest.raises(CryptoError) as error:
        crypto.pull_body(BODY)
    assert code(error) == "size_exceeded"


def _sealed_body(text: bytes, tag: str, size: int = 256) -> str:
    aad = crypto.pull_aad(WATCH, 1, tag)
    return b64u_encode(aead.seal_blob(KEYS["pull"], text + bytes(size - len(text)), aad))


def test_a_pull_request_out_of_form_is_refused() -> None:
    tag = crypto.tag(KEYS["tag"], BODY["repo"], 12)  # type: ignore[arg-type]
    cases = [
        5,  # no text
        b64u_encode(bytes(28 + 100)),  # no whole block
        b64u_encode(bytes(28 + 4096)),  # beyond the largest body
        _sealed_body(b"\xff\xfe", tag),  # no UTF-8
        _sealed_body(b"[1]", tag),  # no object
        _sealed_body(json.dumps({**BODY, "number": 13}, sort_keys=True, separators=(",", ":")).encode(), tag),
        _sealed_body(json.dumps(BODY).encode(), tag),  # not the body JSON form
    ]
    for sealed in cases:
        with pytest.raises(CryptoError) as error:
            crypto.open_pull(KEYS, watch_id=WATCH, epoch=1, pull_tag=tag, sealed=sealed)
        assert code(error) == "header_invalid", sealed
