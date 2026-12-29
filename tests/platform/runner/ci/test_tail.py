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
        # after `=` the value runs to the next whitespace or quote, with `;`, `,`, `}` and `]` (Review 2, pass 5)
        ("AWS_ACCESS_KEY_ID=abc;rest next", "AWS_ACCESS_KEY_ID=[masked] next"),
        ("DB_PASSWORD=aB3}xY9zz next", "DB_PASSWORD=[masked] next"),
        ("DB_PASSWORD=aB3]xY9zz,q next", "DB_PASSWORD=[masked] next"),
        ("PASSWORD=sk-" + "a" * 24 + "+restOfSecret next", "PASSWORD=[masked] next"),
        (f"API_KEY={GH}.more next", "API_KEY=[masked] next"),
        # after `:` it stops at JSON punctuation, also behind a masked token
        (f'{{"token":"{GH}","n":1}}', '{"token":[masked],"n":1}'),
        (f"api_key: {GH}.more, next", "api_key: [masked], next"),
        ("nothing secret here: 42 passed", "nothing secret here: 42 passed"),
        ("db.password=hunter2", "db.password=[masked]"),
        ('token: "never closed', "token: [masked]"),
        # a file or test name with a secret's word keeps its test name and line (Review 2 of #1420)
        (
            "FAILED tests/test_token.py::test_refresh - AssertionError",
            "FAILED tests/test_token.py::test_refresh - AssertionError",
        ),
        ("src/credential.ts:12:5 - error TS2322", "src/credential.ts:12:5 - error TS2322"),
        ("tests/test_password_reset::test_x", "tests/test_password_reset::test_x"),
        # ... while every assignment form stays masked (Review 2 of #1420, pass 3)
        ("jwt.secret.key=abc123", "jwt.secret.key=[masked]"),
        ("app.token.value= hunter2", "app.token.value= [masked]"),
        ("client-secret.v2=qq", "client-secret.v2=[masked]"),
        ("password:12345678", "password:[masked]"),
        ("PGPASSWORD:5ecret", "PGPASSWORD:[masked]"),
        ("API_KEY:4f3e9a0b1c2d3e4f", "API_KEY:[masked]"),
        # a token inside an assignment is masked once, not as `[masked]]` (Review 1, pass 6)
        (f"TOKEN={GH}", "TOKEN=[masked]"),
        ("password=sk-" + "a" * 24, "password=[masked]"),
        # the rest of a value after a masked token is masked with it (Review 1, pass 7)
        ("password=sk-" + "a" * 24 + ":hunter2rest next", "password=[masked] next"),
        (f"SECRET={GH}%2Fmore", "SECRET=[masked]"),
        ("TOKEN=eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl~sig", "TOKEN=[masked]"),
        (f"export GITHUB_TOKEN={GH}\nnext", "export GITHUB_TOKEN=[masked]\nnext"),
        # a name with more than 64 characters before the secret's word
        (
            "a.very.long.spring.cloud.configuration.namespace.for.the.service.db.password=hunter2",
            "a.very.long.spring.cloud.configuration.namespace.for.the.service.db.password=[masked]",
        ),
        ("X" * 70 + "_PASSWORD=hunter2", "X" * 70 + "_PASSWORD=[masked]"),
        (
            "spring.security.oauth2.client.registration.azure-active-directory.client-secret=s3cr3tvalue",
            "spring.security.oauth2.client.registration.azure-active-directory.client-secret=[masked]",
        ),
        (
            "SPRING_SECURITY_OAUTH2_CLIENT_REGISTRATION_AZURE_ACTIVE_DIRECTORY_CLIENT_SECRET=s3cr3tvalue",
            "SPRING_SECURITY_OAUTH2_CLIENT_REGISTRATION_AZURE_ACTIVE_DIRECTORY_CLIENT_SECRET=[masked]",
        ),
        ("tests/test_token.py:12: AssertionError", "tests/test_token.py:12: AssertionError"),
        ("token_test.go:45: want 3", "token_test.go:45: want 3"),
        ("token:9abcdef0123", "token:[masked]"),
        ("x=eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", "x=[masked]"),
        ('{"api_key":12345}', '{"api_key":[masked]}'),
    ],
)
def test_masked_replaces_every_known_secret_form(text: str, kept: str) -> None:
    assert masked(text) == kept


@pytest.mark.parametrize("value", ["x" * 5000, "a1" * 3000])
def test_a_value_is_masked_to_its_end_however_long(value: str) -> None:
    """No length bound leaves a part of a secret behind (Review 2 of #1420)."""
    for text in (f'password="{value}" next', f"SECRET={value} next", f"Authorization: Bearer {value} next"):
        found = masked(text)
        assert value[:8] not in found, text[:20]
        assert found.endswith("[masked] next"), found[:60]
    assert masked("ghp_" + "A" * 300 + " next") == "[masked] next"


def test_a_private_key_block_is_one_mask_also_when_it_never_ends() -> None:
    block = f"before\n{BEGIN}RSA {PRIVATE}\nMIIabc\nxyz\n{END}RSA {PRIVATE}\nafter"
    assert masked(block) == f"before\n{MASK}\nafter"
    one_line = f"a {BEGIN}{PRIVATE}abc{END}{PRIVATE} b\nnext"
    assert masked(one_line) == f"{MASK}\nnext"
    open_ended = f"x\n{BEGIN}OPENSSH {PRIVATE}\nAAAA\nBBBB"
    assert masked(open_ended) == f"x\n{MASK}"


def test_a_key_block_that_began_before_the_text_is_masked_up_to_its_end() -> None:
    """The CI area reads the last 32 KiB of the output: a key block whose BEGIN line lies before them has only its END
    line in the text, and its body lines before it are masked (Review 2 of #1420)."""
    cut = f"MIIEpAIBAAKCAQEA\nbody2\n{END}RSA {PRIVATE}\nafter\n{BEGIN}{PRIVATE}\nkey2\n{END}{PRIVATE}\nlast"
    assert masked(cut) == f"{MASK}\nafter\n{MASK}\nlast"
    # many blocks in a row, the first cut by the window: no body line of any of them reaches the tail
    blocks = "".join(f"{BEGIN}{PRIVATE}\n" + "Q" * 3000 + f"\n{END}{PRIVATE}\n" for _ in range(12))
    tail = failure_tail("Q" * 2000 + f"\n{END}{PRIVATE}\n" + blocks + "done\n")
    assert tail is not None
    assert "Q" not in tail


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


@pytest.mark.timing  # a wall-clock bound (CONTRIBUTING: `timing`): 2.088 s next to three workers in shard 11/63
def test_untrusted_output_does_not_slow_the_masking() -> None:
    """Every pattern ends in one open character class after a bounded start: a hostile output larger than the 32 KiB
    the area reads masks quickly. It measures wall-clock time, so it runs only in a measuring run, alone and without
    the coverage tracer: in shard 11/63 of staging a0be4251 the same calls took 2.088 s next to three other workers."""
    hostile = "a" * 32768 + "password" * 4096 + "=" + BEGIN * 3000 + 'token: "' + "x" * 32768 + "ghp_" * 8000
    started = time.monotonic()
    masked(hostile)
    # a run of the JSON Web Token's class without a dot, ten times what the area reads (quadratic before, Review 1)
    masked("eyJ-" * 80000)
    masked("x" * 320000 + "password")  # one long run of name characters: one try of the assignment's name
    assert time.monotonic() - started < 2.0
