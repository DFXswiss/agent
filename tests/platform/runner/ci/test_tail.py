"""The failure tail of a CI check (`agent_runner.ci.tail`, ADR-080 clarification of 2026-12-16)."""

from __future__ import annotations

import time

import pytest

from agent_runner.ci.tail import MASK, TAIL_BYTES, TAIL_STATES, failure_tail, masked

GH = "ghp_" + "A1b2" * 9
# the samples are put together at run time, so no file of the repository holds the form of a real secret
DASHES = "-" * 5
BEGIN, END = DASHES + "BEGIN ", DASHES + "END "
PRIVATE = "PRIVATE " + "KEY" + DASHES
AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
SLACK = "xo" + "xb-" + "1234567890-abc"


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (f"token {GH} here", "token [masked] here"),
        ("pat github_pat_" + "x1" * 20 + " end", "pat [masked] end"),
        ("gitlab glpat-" + "a" * 20, "gitlab [masked]"),
        ("slack " + SLACK, "slack [masked]"),
        (f"aws {AWS} id", "aws [masked] id"),
        ("key sk-" + "a" * 24, "key [masked]"),
        ("jwt eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl ok", "jwt [masked] ok"),
        ("clone https://user:hunter2secret@example.com/r.git", "clone https://user:[masked]@example.com/r.git"),
        ("Authorization: Bearer abcdefgh12345678", "Authorization: Bearer [masked]"),
        ("Authorization: Basic dXNlcjpwYXNz", "Authorization: Basic [masked]"),
        ("DB_PASSWORD=hunter2 next", "DB_PASSWORD=[masked] next"),
        ('"api_key": "abc def"', '"api_key": [masked]'),
        ("client_secret: 'quoted value'", "client_secret: [masked]"),
        ("AWS_ACCESS_KEY_ID=abc;rest", "AWS_ACCESS_KEY_ID=[masked];rest"),
        ("nothing secret here: 42 passed", "nothing secret here: 42 passed"),
    ],
)
def test_masked_replaces_every_known_secret_form(text: str, kept: str) -> None:
    assert masked(text) == kept


def test_a_private_key_block_is_one_mask_also_when_it_never_ends() -> None:
    block = f"before\n{BEGIN}RSA {PRIVATE}\nMIIabc\nxyz\n{END}RSA {PRIVATE}\nafter"
    assert masked(block) == f"before\n{MASK}\nafter"
    one_line = f"a {BEGIN}{PRIVATE}abc{END}{PRIVATE} b\nnext"
    assert masked(one_line) == f"{MASK}\nnext"
    open_ended = f"x\n{BEGIN}OPENSSH {PRIVATE}\nAAAA\nBBBB"
    assert masked(open_ended) == f"x\n{MASK}"


def test_the_tail_is_the_masked_last_8_kib_and_drops_a_cut_character() -> None:
    assert failure_tail("") is None
    assert failure_tail("short output\n") == "short output\n"
    long = "é" * TAIL_BYTES  # two bytes each: the cut may fall inside one
    tail = failure_tail(long)
    assert tail is not None
    assert len(tail.encode()) <= TAIL_BYTES
    assert set(tail) == {"é"}
    # a secret is masked before the cut, so one across the cut leaves no part of it
    crossing = GH + "y" * (TAIL_BYTES - 10)
    cut = failure_tail(crossing)
    assert cut is not None
    assert "ghp_" not in cut
    assert "A1b2" not in cut


def test_only_red_ends_keep_a_tail() -> None:
    assert frozenset({"failed", "timed_out", "error"}) == TAIL_STATES


def test_untrusted_output_does_not_slow_the_masking() -> None:
    """Every pattern has bounded repetitions: a hostile 32 KiB output (the most the area reads) masks quickly."""
    hostile = "a" * 32768 + "password" * 4096 + "=" + BEGIN * 3000
    started = time.monotonic()
    masked(hostile)
    assert time.monotonic() - started < 2.0
