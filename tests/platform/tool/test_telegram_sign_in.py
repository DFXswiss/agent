"""The Telegram sign-in as a program of its own (`vault.telegram_sign_in`, ADR-904 stage S2b, key-model.md KM-37): the
tool starts `vault.SIGN_IN_PROGRAM` with the command's real standard input when it has a file descriptor (the
terminal) and with the given text otherwise, and takes only the program's one answer line - the fields, or a failure
of the closed lists; any other answer (the program printed no JSON, nothing at all, an unknown code: the client library
is missing on this computer) is `internal`. The sign-in against the MTProto double is in `test_vault_telegram`."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from agent_platform import vault
from agent_platform.commands import Context
from agent_platform.errors import PlatformError


def _program(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(vault, "SIGN_IN_PROGRAM", (sys.executable, "-c", code))


def _context(tmp_path: Path, stdin: io.TextIOBase | object) -> Context:
    return Context({"AGENT_PLATFORM_HOME": str(tmp_path / "home"), "SIGN_IN_TEST": "env"}, stdin)  # type: ignore[arg-type]


# echoes the first line of its stdin and an environment variable of the command as the fields
ECHO = (
    "import json, os, sys; line = sys.stdin.readline().strip(); "
    "print('a prompt goes to stderr', file=sys.stderr); "
    "print(json.dumps({'fields': {'api_id': line, 'env': os.environ['SIGN_IN_TEST']}}))"
)


def test_a_terminal_is_handed_to_the_program_as_its_own_stdin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _program(monkeypatch, ECHO)
    typed = tmp_path / "typed.txt"
    typed.write_text("12345\n", encoding="utf-8")
    with typed.open(encoding="utf-8") as terminal:  # a real file descriptor, as the terminal has one
        assert vault.telegram_sign_in(_context(tmp_path, terminal)) == {"api_id": "12345", "env": "env"}


def test_a_given_text_is_written_to_the_programs_stdin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _program(monkeypatch, ECHO)
    assert vault.telegram_sign_in(_context(tmp_path, io.StringIO("678\n"))) == {"api_id": "678", "env": "env"}


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"error": "telegram_refused", "reason": "code"}, ("telegram_refused", "code")),
        ({"error": "invalid_argument", "reason": "phone"}, ("invalid_argument", "phone")),
        ({"error": "telegram_unreachable"}, ("telegram_unreachable", None)),
        # a reason outside the closed list is not passed on
        ({"error": "telegram_refused", "reason": "something else"}, ("telegram_refused", None)),
    ],
)
def test_a_failure_keeps_the_programs_code_and_known_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: dict[str, str], expected: tuple[str, str | None]
) -> None:
    _program(monkeypatch, f"import json, sys; print(json.dumps({answer!r})); sys.exit(1)")
    with pytest.raises(PlatformError) as failed:
        vault.telegram_sign_in(_context(tmp_path, io.StringIO("")))
    assert (failed.value.code, failed.value.fields.get("reason")) == expected


@pytest.mark.parametrize(
    "code",
    [
        "print('Traceback: ModuleNotFoundError: telethon'); raise SystemExit(1)",  # the last line is no JSON
        "raise SystemExit(1)",  # nothing at all (the client library is missing and the import failed)
        "import json; print(json.dumps({'error': 'something_else', 'reason': 'code'}))",  # an unknown code
        "import json; print(json.dumps(['fields']))",  # JSON of another form
        "import json; print(json.dumps({'fields': {'api_id': '1'}})); raise SystemExit(1)",  # fields but a failure
    ],
)
def test_any_other_answer_is_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    _program(monkeypatch, code)
    with pytest.raises(PlatformError) as failed:
        vault.telegram_sign_in(_context(tmp_path, io.StringIO("")))
    assert (failed.value.code, failed.value.fields) == ("internal", {})


def test_the_program_is_the_sign_in_module() -> None:
    program = vault.SIGN_IN_PROGRAM
    assert program == (sys.executable, "-m", "agent_platform.telegramlogin")
