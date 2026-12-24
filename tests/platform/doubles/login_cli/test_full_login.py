"""U-DBL-login (KOR-71): the full login of the login-CLI double (``auth login``) and the refresh grant of the
auth-page double - the link of the code page on the screen, the keychain asked through ``PATH`` (the file is written
only after a refused write or a probe exception; failed lookups stop login), the store of the real program,
and the rotation of refresh tokens."""

from __future__ import annotations

import http.client
import io
import json
import os
import ssl
import subprocess
import time
import urllib.error
from collections.abc import Mapping
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from agent_doubles.login_cli import cli, codes
from agent_doubles.login_cli.cli import PROMPT, VISIT, authorize_url, main
from agent_runner.login import full_login, setup_token
from agent_runner.login.screen import Screen

from .conftest import USER, Login
from .test_authpage import _exchange_body, _token_request


class _Out(io.StringIO):
    """Standard output of an in-process run: hands `stdin` to the double once the input field is drawn."""

    def __init__(self, fd: int, stdin: bytes | None) -> None:
        super().__init__()
        self.fd, self.stdin = fd, stdin

    def write(self, text: str) -> int:
        written = super().write(text)
        if self.fd >= 0 and ">\r\n" in text:
            if self.stdin is not None:
                os.write(self.fd, self.stdin)
                os.close(self.fd)
            self.fd = -1
        return written


def _argv(login: Login, *extra: str) -> list[str]:
    assert login.ca is not None
    return ["auth", "login", "--claudeai", "--auth-url", login.auth.page_url, "--ca-file", str(login.ca.ca_file),
            "--seed", "s", "--prompt-delay", "0", *extra]  # fmt: skip


def _run(
    argv: list[str],
    stdin: bytes | None,
    keychain: Mapping[str, int | None],
    urlopen: Any = None,
    **environ: str,
) -> tuple[int, list[str], list[Any]]:
    """Run the double in process; exit code, screen rows, the calls of `run` (browser and `security`); `urlopen`
    replaces the token request."""
    calls: list[Any] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((argv, kwargs))
        result = keychain[argv[1]] if argv[0] == "security" else 0
        if result is None:
            raise OSError("no security")
        return subprocess.CompletedProcess(argv, result)

    read_fd, write_fd = os.pipe()
    out = _Out(write_fd, stdin)
    try:
        environ = {"BROWSER": "/capture", "PATH": "/private", **environ}
        extra = {} if urlopen is None else {"urlopen": urlopen}
        code = main(argv, stdin_fd=read_fd, out=out, environ=environ, run=run, **extra)
    finally:
        os.close(read_fd)
        if out.fd >= 0 or stdin is None:
            os.close(write_fd)
    screen = Screen(50, cli.DEFAULT_COLUMNS)
    screen.feed(out.getvalue())
    return code, [line for line in screen.lines() if line], calls


def test_the_full_login_shows_the_code_page_and_writes_the_store_when_the_keychain_is_refused(
    login: Login, tmp_path: Path
) -> None:
    url = authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE, email=USER)
    pasted = login.code_for(url)
    code, lines, calls = _run(
        _argv(login, "--email", USER),
        (pasted + "\r").encode(),
        {"find-generic-password": 44, "-i": 1},
        CLAUDE_CONFIG_DIR=str(tmp_path),
    )
    assert code == 0, lines
    assert "Opening browser to sign in…" in lines
    assert lines[lines.index(VISIT) + 1] == url
    assert lines[lines.index(VISIT) + 2] == f"{PROMPT} >"
    assert lines[-1] == "Login successful."
    browser, security, write = calls
    assert parse_qs(urlsplit(browser[0][1]).query)["redirect_uri"] == ["http://localhost:45454/callback"]
    assert security[0] == ["security", *cli.KEYCHAIN_PROBE]
    assert security[1]["env"] == {"PATH": "/private"}
    assert security[1]["stdin"] == subprocess.DEVNULL
    assert write[0] == ["security", "-i"]
    assert write[1]["input"] == b""
    assert write[1]["env"] == {"PATH": "/private"}
    assert codes.access_token(codes.DEFAULT_SEED, 1) not in repr(calls)
    assert codes.refresh_token(codes.DEFAULT_SEED, 1) not in repr(calls)
    stored = json.loads((tmp_path / ".credentials.json").read_text())["claudeAiOauth"]
    assert stored["accessToken"] == codes.access_token(codes.DEFAULT_SEED, 1)
    assert stored["refreshToken"] == codes.refresh_token(codes.DEFAULT_SEED, 1)
    assert stored["scopes"] == codes.FULL_SCOPE.split()
    assert (stored["subscriptionType"], stored["rateLimitTier"]) == ("max", "default_claude_max_20x")
    assert (tmp_path / ".credentials.json").stat().st_mode & 0o777 == 0o600
    assert json.loads((tmp_path / ".claude.json").read_text())["oauthAccount"] == {"emailAddress": USER}


def test_variant_other_account_stores_another_address_than_the_one_that_signed_in(login: Login, tmp_path: Path) -> None:
    url = authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE, email=USER)
    pasted = login.code_for(url)
    argv = _argv(login, "--email", USER, "--variant", "other-account")
    keychain = {"find-generic-password": 44, "-i": 1}
    code, lines, _ = _run(argv, (pasted + "\r").encode(), keychain, CLAUDE_CONFIG_DIR=str(tmp_path))
    assert (code, lines[-1]) == (0, "Login successful.")
    assert json.loads((tmp_path / ".claude.json").read_text())["oauthAccount"] == {"emailAddress": cli.OTHER_ACCOUNT}


@pytest.mark.parametrize("keychain", [0, 44])
def test_a_usable_keychain_gets_the_login_instead_of_the_file(login: Login, tmp_path: Path, keychain: int) -> None:
    pasted = login.code_for(authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE))
    code, lines, _ = _run(
        _argv(login),
        (pasted + "\n").encode(),
        {"find-generic-password": keychain, "-i": 0},
        CLAUDE_CONFIG_DIR=str(tmp_path),
    )
    assert (code, lines[-1]) == (0, "Login successful.")
    assert not (tmp_path / ".credentials.json").exists()


@pytest.mark.parametrize("keychain", [{"find-generic-password": None}, {"find-generic-password": 44, "-i": None}])
def test_a_missing_security_counts_as_refused_and_no_profile_asks_fewer_scopes(
    login: Login, tmp_path: Path, keychain: dict[str, int | None]
) -> None:
    pasted = login.code_for(authorize_url(login.auth.page_url, "s", scope=cli.NO_PROFILE_SCOPE))
    argv = _argv(login, "--variant", "no-profile")
    code, lines, _ = _run(argv, (pasted + "\n").encode(), keychain, CLAUDE_CONFIG_DIR=str(tmp_path))
    assert code == 0
    assert lines[-1] == "Login successful."
    stored = json.loads((tmp_path / ".credentials.json").read_text())["claudeAiOauth"]
    assert stored["scopes"] == cli.NO_PROFILE_SCOPE.split()


def test_without_a_configuration_directory_nothing_is_stored(login: Login) -> None:
    pasted = login.code_for(authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE))
    for keychain in ({"find-generic-password": 44, "-i": 1}, {"find-generic-password": 0, "-i": 0}):
        assert _run(_argv(login), (pasted + "\n").encode(), keychain)[0] == 0
        pasted = login.code_for(authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE))


@pytest.mark.parametrize(("stdin", "message"), [(None, "timed out waiting"), (b"", "")])
def test_a_failed_full_login_shows_the_error(login: Login, stdin: bytes | None, message: str) -> None:
    code, lines, _ = _run(_argv(login, "--code-timeout", "0.2"), stdin, {})
    assert code == 1
    assert lines[-1].startswith(f"OAuth error: {message}".rstrip())


@pytest.mark.parametrize("pasted", [b"wrong\n", b"not-the-code#s-state\n"])
def test_a_refused_code_ends_the_full_login_at_once(login: Login, pasted: bytes) -> None:
    """Like the real program (2.1.355 and 2.1.330, CLI-355 decision 7): a refused code ends `auth login` at once with
    its own text and exit 1, before the keychain is asked; it does not wait for `--code-timeout`."""
    started = time.monotonic()
    code, lines, calls = _run(_argv(login, "--code-timeout", "30"), pasted, {"find-generic-password": 44})
    assert time.monotonic() - started < 10
    assert (code, lines[-2:]) == (1, ["Finishing sign-in…", cli.REFUSED])
    assert not any(argv[0] == "security" for argv, _ in calls)


class _Answer:
    """A token endpoint's answer for an injected `urlopen`."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def _answering(body: bytes) -> Any:
    def urlopen(_request: Any, **_kwargs: Any) -> _Answer:
        return _Answer(body)

    return urlopen


def _refusing(status: int, error: dict[str, str]) -> Any:
    def urlopen(request: Any, **_kwargs: Any) -> Any:
        body = io.BytesIO(json.dumps(error).encode())
        raise urllib.error.HTTPError(request.full_url, status, "refused", Message(), body)

    return urlopen


def _state_code() -> bytes:
    """A pasted ``CODE#STATE`` that passes the double's own checks, so the token request is made."""
    return f"some-code#{codes.oauth_state('s')}\n".encode()


@pytest.mark.parametrize(
    "urlopen",
    [
        _answering(b"not json"),
        _answering(json.dumps({"token_type": "Bearer"}).encode()),
        _answering(json.dumps({"access_token": "not-a-token"}).encode()),
        _refusing(500, {"error": "server_error", "error_description": "injected fault"}),
        _refusing(400, {"error": "invalid_request", "error_description": "missing field"}),
    ],
    ids=["invalid-json", "no-token", "malformed-token", "server-error", "other-error"],
)
def test_a_technical_failure_of_the_exchange_is_no_refused_code(login: Login, urlopen: Any) -> None:
    """A token endpoint that answers with invalid JSON, no valid token or an error other than a refused grant ends the
    full login with exit 1 and `cli.FAILED_PREFIX` and its reason, never with the refusal text (CLI-355 follow-up)."""
    code, lines, calls = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=urlopen)
    assert code == 1
    assert lines[-1].startswith(cli.FAILED_PREFIX)
    assert cli.REFUSED not in lines
    assert not any(argv[0] == "security" for argv, _ in calls)


def test_a_failed_connection_to_the_token_endpoint_is_no_refused_code(login: Login) -> None:
    """The token endpoint cannot be reached (nothing listens on the port): a technical failure, not a refused code."""
    argv = [*_argv(login)]
    argv[argv.index("--auth-url") + 1] = "https://127.0.0.1:9"
    code, lines, _ = _run(argv, _state_code(), {"find-generic-password": 44})
    assert code == 1
    assert lines[-1].startswith(f"{cli.FAILED_PREFIX}token request failed")
    assert cli.REFUSED not in lines


def test_a_grant_the_endpoint_refuses_is_a_refused_code(login: Login) -> None:
    """``invalid_grant`` from the token endpoint is the refused code: the refusal text and exit 1."""
    refused = _refusing(400, {"error": cli.REFUSED_GRANT, "error_description": "Invalid 'code' in request."})
    code, lines, _ = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=refused)
    assert (code, lines[-1]) == (1, cli.REFUSED)


@pytest.mark.parametrize(
    "description",
    ["OAuth error: That code wasn't accepted", "That code wasn't accepted. It may be incomplete"],
    ids=["oauth-error", "refusal-text"],
)
def test_a_description_of_the_endpoint_never_reaches_the_full_login_screen(login: Login, description: str) -> None:
    """A server error whose description holds a label the relay reads as a refused code (`setup_token.ERROR_LABEL`,
    or with the prefix `full_login.REFUSED_LABEL`): the full login shows its own reason, the status, and neither
    label; the token setup keeps the description in its error row (the exception's message)."""
    failing = _refusing(500, {"error": "server_error", "error_description": description})
    code, lines, _ = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=failing)
    assert (code, lines[-1]) == (1, f"{cli.FAILED_PREFIX}Request failed with status code 500")
    assert not setup_token.shown(lines, setup_token.ERROR_LABEL)
    assert not setup_token.shown(lines, full_login.REFUSED_LABEL)
    with pytest.raises(cli.ExchangeFailed) as failed:
        cli.exchange("https://127.0.0.1:1", "s", _state_code().decode().strip(), None, failing)
    assert (str(failed.value), failed.value.reason) == (description, "Request failed with status code 500")


class _Unreadable(io.BytesIO):
    """An error body whose read fails like a connection that drops."""

    def read(self, *_args: Any) -> bytes:
        raise ConnectionResetError


class _Truncated(_Answer):
    """An answer whose body ends before its announced length."""

    def read(self) -> bytes:
        raise http.client.IncompleteRead(b'{"access_tok', 64)


def _truncated(_request: Any, **_kwargs: Any) -> _Truncated:
    return _Truncated(b"")


def _unreadable_error(request: Any, **_kwargs: Any) -> Any:
    raise urllib.error.HTTPError(request.full_url, 500, "refused", Message(), _Unreadable())


@pytest.mark.parametrize(
    ("urlopen", "reason"),
    [
        (_truncated, "token request failed (IncompleteRead)"),
        (_unreadable_error, "Request failed with status code 500"),
    ],
    ids=["truncated-answer", "unreadable-error-body"],
)
def test_an_answer_that_cannot_be_read_is_a_technical_failure(login: Login, urlopen: Any, reason: str) -> None:
    """A truncated answer on the success path and an error body that cannot be read on the error path end the full
    login with exit 1 and the double's own reason, not with an uncaught exception or the refusal text."""
    code, lines, calls = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=urlopen)
    assert (code, lines[-2:]) == (1, ["Finishing sign-in…", f"{cli.FAILED_PREFIX}{reason}"])
    assert not any(argv[0] == "security" for argv, _ in calls)


NESTED = b"[" * 100_000
"""A body nested far beyond the recursion limit: up to Python 3.13 the decoder raises `RecursionError` for it (not
`ValueError`), a later one may parse deeper and then find it unterminated; either way no valid answer."""


def _nested_error(request: Any, **_kwargs: Any) -> Any:
    raise urllib.error.HTTPError(request.full_url, 500, "refused", Message(), io.BytesIO(NESTED))


@pytest.mark.parametrize(
    ("urlopen", "reason"),
    [
        (_answering(NESTED), "token request failed ("),
        (_nested_error, "Request failed with status code 500"),
    ],
    ids=["nested-answer", "nested-error-body"],
)
def test_a_body_nested_too_deep_is_a_technical_failure(login: Login, urlopen: Any, reason: str) -> None:
    """An answer and an error body nested too deep to decode end the full login with exit 1 and the double's own
    reason, no refusal label and no keychain call; the exchange raises `cli.ExchangeFailed`, not the decoder's
    exception."""
    code, lines, calls = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=urlopen)
    assert code == 1
    assert lines[-1].startswith(f"{cli.FAILED_PREFIX}{reason}")
    assert not setup_token.shown(lines, setup_token.ERROR_LABEL)
    assert not setup_token.shown(lines, full_login.REFUSED_LABEL)
    assert not any(argv[0] == "security" for argv, _ in calls)
    with pytest.raises(cli.ExchangeFailed) as failed:
        cli.exchange("https://127.0.0.1:1", "s", _state_code().decode().strip(), None, urlopen)
    assert failed.value.reason.startswith(reason)


def _technical(login: Login, urlopen: Any) -> cli.ExchangeFailed:
    """The full login with `urlopen` ends as a technical failure (exit 1, the double's own reason as the last row,
    neither label the relay reads as a refused code, no keychain call), and the exchange raises
    `cli.ExchangeFailed` with that reason; the exception."""
    code, lines, calls = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=urlopen)
    assert code == 1
    assert not setup_token.shown(lines, setup_token.ERROR_LABEL)
    assert not setup_token.shown(lines, full_login.REFUSED_LABEL)
    assert not any(argv[0] == "security" for argv, _ in calls)
    with pytest.raises(cli.ExchangeFailed) as failed:
        cli.exchange("https://127.0.0.1:1", "s", _state_code().decode().strip(), None, urlopen)
    assert lines[-1] == f"{cli.FAILED_PREFIX}{failed.value.reason}"
    return failed.value


class _Failing(_Answer):
    """An answer whose read raises `error`."""

    def __init__(self, error: Exception) -> None:
        super().__init__(b"")
        self.error = error

    def read(self) -> bytes:
        raise self.error


def _reading(error: Exception) -> Any:
    def urlopen(_request: Any, **_kwargs: Any) -> _Failing:
        return _Failing(error)

    return urlopen


class _FailingBody(io.BytesIO):
    """An error body whose read raises `error`."""

    def __init__(self, error: Exception) -> None:
        super().__init__(b"")
        self.error = error

    def read(self, *_args: Any) -> bytes:
        raise self.error


def _error_reading(error: Exception) -> Any:
    def urlopen(request: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError(request.full_url, 500, "refused", Message(), _FailingBody(error))

    return urlopen


def _raising(error: Exception) -> Any:
    def urlopen(_request: Any, **_kwargs: Any) -> Any:
        raise error

    return urlopen


def _error_body(status: int, body: bytes) -> Any:
    def urlopen(request: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError(request.full_url, status, "refused", Message(), io.BytesIO(body))

    return urlopen


OVERFLOW = "cannot fit 'int' into an index-sized integer"
"""The message of the `OverflowError` a read with an oversized length raises."""


@pytest.mark.parametrize(
    ("urlopen", "reason"),
    [
        (_reading(OverflowError(OVERFLOW)), "token request failed (OverflowError)"),
        (_error_reading(OverflowError(OVERFLOW)), "Request failed with status code 500"),
    ],
    ids=["answer-overflow", "error-body-overflow"],
)
def test_a_read_that_overflows_is_a_technical_failure(login: Login, urlopen: Any, reason: str) -> None:
    """A read of the answer or of an error body that raises `OverflowError` (a huge decimal Content-Length reaches
    the buffered read as an oversized length): the double's own reason, the status for the error body."""
    assert _technical(login, urlopen).reason == reason


class _Unexpected(Exception):
    """An exception type no list of expected failures names."""


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),
        ssl.SSLError("bad record mac"),
        KeyError("x"),
        ZeroDivisionError(),
        MemoryError(),
        _Unexpected(),
    ],
    ids=["timeout", "ssl", "key-error", "arithmetic", "memory", "unexpected"],
)
def test_whatever_the_request_raises_is_a_technical_failure(login: Login, error: Exception) -> None:
    """Whatever an (injected) request raises ends as a technical failure naming only the exception's class."""
    assert _technical(login, _raising(error)).reason == f"token request failed ({type(error).__name__})"


@pytest.mark.parametrize(
    "body", [b"[]", b'"token"', b"7", b"null", b"true"], ids=["list", "text", "number", "null", "bool"]
)
def test_an_answer_that_is_no_object_is_a_technical_failure(login: Login, body: bytes) -> None:
    """A JSON answer that is no object holds no token: a technical failure, not an exception of its shape."""
    assert _technical(login, _answering(body)).reason == cli.NO_TOKEN


@pytest.mark.parametrize(
    "body",
    [
        b"[1]",
        b'"invalid_grant"',
        b"null",
        json.dumps({"error": ["invalid_grant"]}).encode(),
        json.dumps({"error": {"code": "invalid_grant"}}).encode(),
        json.dumps({"error": "server_error", "error_description": ["OAuth error"]}).encode(),
        json.dumps({"error": "server_error", "error_description": {"text": "OAuth error"}}).encode(),
        json.dumps({"error": "server_error", "error_description": 7}).encode(),
        json.dumps({"error": "server_error", "error_description": ""}).encode(),
    ],
    ids=[
        "list",
        "text",
        "null",
        "error-list",
        "error-object",
        "description-list",
        "description-object",
        "description-number",
        "description-empty",
    ],
)
def test_an_error_body_of_another_shape_is_a_technical_failure(login: Login, body: bytes) -> None:
    """An error body that is no object, names its error in another shape than text, or describes it with something
    other than text: a technical failure; the token setup's row (the exception's message) and the full login's
    screen both name only the status, never the raw value."""
    failed = _technical(login, _error_body(400, body))
    assert (str(failed), failed.reason) == ("Request failed with status code 400",) * 2


def test_a_refused_grant_whose_description_is_no_text_shows_the_status(login: Login) -> None:
    """A refused grant stays a refused code when its description is no text; the token setup's row then names the
    status instead of the raw value."""
    refusing = _error_body(400, json.dumps({"error": cli.REFUSED_GRANT, "error_description": ["x"]}).encode())
    code, lines, _ = _run(_argv(login), _state_code(), {"find-generic-password": 44}, urlopen=refusing)
    assert (code, lines[-1]) == (1, cli.REFUSED)
    with pytest.raises(cli.LoginError) as refused:
        cli.exchange("https://127.0.0.1:1", "s", _state_code().decode().strip(), None, refusing)
    assert not isinstance(refused.value, cli.ExchangeFailed)
    assert str(refused.value) == "Request failed with status code 400"


def test_an_error_without_a_numeric_status_names_none(login: Login) -> None:
    """An (injected) error whose status is no number: a technical failure that names no status."""

    def urlopen(request: Any, **_kwargs: Any) -> Any:
        error: Any = urllib.error.HTTPError(request.full_url, 500, "refused", Message(), io.BytesIO(b"{}"))
        error.code = "teapot"
        raise error

    failed = _technical(login, urlopen)
    assert (str(failed), failed.reason) == ("Request failed", "Request failed")


def _token_answer(**fields: Any) -> bytes:
    """A token answer with a valid token and `fields` (without ``expires_in`` unless given)."""
    body = {"token_type": "Bearer", "access_token": codes.access_token(codes.DEFAULT_SEED, 1), **fields}
    return json.dumps(body).encode()


def _stores_nothing(login: Login, tmp_path: Path, fields: dict[str, Any], reason: str) -> None:
    """The full login with a token answer of `fields` ends with exit 1 and `reason` before the keychain is asked and
    stores nothing; the exchange raises `cli.ExchangeFailed` with that reason."""
    urlopen = _answering(_token_answer(**fields))
    code, lines, calls = _run(
        _argv(login),
        _state_code(),
        {"find-generic-password": 44, "-i": 1},
        urlopen=urlopen,
        CLAUDE_CONFIG_DIR=str(tmp_path),
    )
    assert (code, lines[-1]) == (1, f"{cli.FAILED_PREFIX}{reason}")
    assert not any(argv[0] == "security" for argv, _ in calls)
    assert not (tmp_path / ".credentials.json").exists()
    assert "oauthAccount" not in json.loads((tmp_path / ".claude.json").read_text(encoding="utf-8"))
    with pytest.raises(cli.ExchangeFailed) as failed:
        cli.exchange("https://127.0.0.1:1", "s", _state_code().decode().strip(), None, urlopen)
    assert failed.value.reason == reason


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"expires_in": "3600"},
        {"expires_in": 3600.5},
        {"expires_in": True},
        {"expires_in": 0},
        {"expires_in": -1},
        {"expires_in": codes.TOKEN_LIFETIME + 1},
        {"expires_in": 10**400},
    ],
    ids=["missing", "text", "fraction", "boolean", "zero", "negative", "above-the-bound", "too-large"],
)
def test_a_token_answer_without_a_valid_expiry_stores_nothing(
    login: Login, tmp_path: Path, fields: dict[str, Any]
) -> None:
    """A token answer whose ``expires_in`` is missing, not a whole number, a boolean, not positive or too large (above
    `codes.TOKEN_LIFETIME`, also one too large for the expiry time `Flow.store` computes) is a technical failure of
    the exchange: the full login ends with exit 1 and the double's own reason before the keychain is asked, and
    nothing is stored."""
    _stores_nothing(login, tmp_path, fields, cli.NO_EXPIRY)


@pytest.mark.parametrize(
    "fields",
    [
        {"refresh_token": ["refresh"]},
        {"refresh_token": 7},
        {"scope": ["user:inference"]},
        {"scope": 7},
        {"account": {"email_address": {"address": "a@example.test"}}},
        {"account": {"email_address": ["a@example.test"]}},
    ],
    ids=["refresh-list", "refresh-number", "scope-list", "scope-number", "email-object", "email-list"],
)
def test_a_malformed_field_the_full_login_stores_stores_nothing(
    login: Login, tmp_path: Path, fields: dict[str, Any]
) -> None:
    """A token answer with a valid token and expiry whose ``refresh_token``, ``scope`` or ``account.email_address`` is
    neither text nor null is a technical failure of the exchange (`Flow.store` writes these fields): exit 1 and the
    double's own reason before the keychain is asked, nothing stored."""
    _stores_nothing(login, tmp_path, {"expires_in": codes.FULL_LIFETIME, **fields}, cli.FIELD_INVALID)


def test_a_failed_lookup_stops_login_without_a_store(login: Login, tmp_path: Path) -> None:
    pasted = login.code_for(authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE))
    code, lines, calls = _run(
        _argv(login), (pasted + "\n").encode(), {"find-generic-password": 1}, CLAUDE_CONFIG_DIR=str(tmp_path)
    )
    assert code == 1
    assert lines[-1] == (
        "Couldn't log in: Couldn't save your login. If your Mac's keychain is locked, unlock it and log in again."
    )
    assert len(calls) == 2
    assert not (tmp_path / ".credentials.json").exists()


def test_only_the_two_commands_are_known() -> None:
    assert main(["auth", "logout", "--auth-url", "https://127.0.0.1:1"]) == cli.EXIT_USAGE


def test_the_refresh_grant_rotates_the_refresh_token(login: Login) -> None:
    pasted = login.code_for(authorize_url(login.auth.page_url, "s", scope=codes.FULL_SCOPE))
    status, answer = _token_request(login, _exchange_body(login, pasted))
    assert status == 200
    assert (answer["expires_in"], answer["scope"]) == (codes.FULL_LIFETIME, codes.FULL_SCOPE)
    first = answer["refresh_token"]
    refresh = {"grant_type": "refresh_token", "refresh_token": first, "client_id": codes.CLIENT_ID}
    status, renewed = _token_request(login, refresh)
    assert status == 200
    assert renewed["refresh_token"] != first
    assert renewed["access_token"] != answer["access_token"]
    assert renewed["scope"] == codes.FULL_SCOPE
    # the used refresh token is dead, as is an unknown one
    assert _token_request(login, refresh) == (
        400,
        {"error": "invalid_grant", "error_description": "Invalid refresh token"},
    )
    assert _token_request(login, {**refresh, "refresh_token": "unknown"})[0] == 400
    # malformed refresh requests are failures of the client
    assert _token_request(login, {**refresh, "client_id": "other"})[1]["error_description"] == "unknown client_id"
    assert (
        _token_request(login, {"grant_type": "refresh_token", "client_id": codes.CLIENT_ID})[1]["error_description"]
        == "missing refresh_token"
    )
    login.auth.run.failures.clear()


def test_a_setup_token_login_gets_no_refresh_token(login: Login) -> None:
    pasted = login.code_for(authorize_url(login.auth.page_url, "s"))
    status, answer = _token_request(login, _exchange_body(login, pasted))
    assert status == 200
    assert "refresh_token" not in answer
    assert answer["expires_in"] == codes.TOKEN_LIFETIME
