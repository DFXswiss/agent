"""The request of a fetch: what the runner sends is read, everything else is refused."""

from __future__ import annotations

import pytest

from agent_gitmirror import wire
from agent_runner.github import gitwire
from agent_runner.github.gitwire import DELIM, FLUSH, pkt

SHA = "a1" * 20
OTHER = "b2" * 20
LONG = "c3" * 32
FETCH = pkt(b"command=fetch\n")
WANT = pkt(f"want {SHA}\n".encode())


@pytest.mark.parametrize(
    "options", [{}, {"depth": 1}, {"filtered": gitwire.NO_BLOBS}, {"filtered": gitwire.COMMITS_ONLY, "depth": 50}]
)
def test_the_requests_of_the_runner(options: dict[str, object]) -> None:
    assert wire.wants(gitwire.fetch_request([SHA, OTHER, SHA], **options)) == [SHA, OTHER]  # type: ignore[arg-type]
    assert wire.wants(gitwire.fetch_request([LONG], **options)) == [LONG]  # type: ignore[arg-type]


def test_a_request_without_an_object_format_and_with_haves() -> None:
    body = FETCH + pkt(b"agent=git/2.50") + DELIM + WANT + pkt(f"have {OTHER}".encode()) + FLUSH
    assert wire.wants(body) == [SHA]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"zzzz",
        FLUSH,
        FETCH + FLUSH,
        FETCH + DELIM + FLUSH,
        FETCH + DELIM + WANT,
        FETCH + DELIM + WANT + FLUSH + FLUSH,
        FETCH + DELIM + WANT + DELIM + FLUSH,
        FETCH + DELIM + WANT + b"0002" + FLUSH,
        FETCH + DELIM + WANT + b"0004" + FLUSH,
        FETCH + DELIM + WANT + b"ffff" + b"x" * 70000,
        FETCH + DELIM + WANT + b"0009ab",
        FETCH + DELIM + pkt(b"want \xff") + FLUSH,
        DELIM + WANT + FLUSH,
        FETCH + FETCH + DELIM + WANT + FLUSH,
        FETCH + pkt(b"server-option=x") + DELIM + WANT + FLUSH,
        pkt(b"command=ls-refs\n") + DELIM + pkt(b"peel") + FLUSH,
        gitwire.refs_request(["refs/heads/"]),
        FETCH + DELIM + WANT + pkt(b"want-ref refs/heads/main") + FLUSH,
        FETCH + DELIM + WANT + pkt(b"filter sparse:oid=main:x") + FLUSH,
        FETCH + DELIM + WANT + pkt(b"deepen 0") + FLUSH,
        FETCH + DELIM + pkt(f"want {SHA.upper()}".encode()) + FLUSH,
        FETCH + DELIM + pkt(b"done") + FLUSH,
        FETCH + DELIM + WANT + pkt(f"want {LONG}".encode()) + FLUSH,
        FETCH + pkt(b"object-format=sha256") + DELIM + WANT + FLUSH,
        gitwire.fetch_request([f"{number:040x}" for number in range(65)]),
    ],
)
def test_every_other_body_is_refused(body: bytes) -> None:
    with pytest.raises(wire.RequestInvalid):
        wire.wants(body)


def test_as_many_wants_as_allowed() -> None:
    shas = [f"{number:040x}" for number in range(wire.WANTS)]
    assert wire.wants(gitwire.fetch_request(shas)) == shas
