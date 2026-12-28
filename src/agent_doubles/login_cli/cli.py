"""The login-CLI double: behaves like ``claude setup-token`` against the auth-page double.

    python -m agent_doubles.login_cli setup-token --auth-url https://127.0.0.1:PORT --ca-file ca.pem [--seed S]

Like the real command (Claude Code 2.1.355, the golden's pin, recorded in KOR-21 and CLI-355) it builds an OAuth
authorize URL with PKCE (S256) and
a state. When ``BROWSER`` is set it starts ``$BROWSER`` with that URL and ``redirect_uri``
``http://localhost:45454/callback`` (the real program's link redirects to ``http://localhost:<port>/callback``) and
draws the code page's authorize URL on the screen (the default redirect, which is the one the code exchange uses).
The terminal UI is drawn the way the real program does (`Painter`): words are placed with cursor positioning
(``ESC[<n>G``) instead of spaces, a new frame moves the cursor up over the previous one and overwrites only the cells
that changed (a space only where another character stood, ``ESC[K``/``ESC[2K`` for what is left), a spinner cell
changes in place.

1. "· Opening browser to sign in…" with a spinner for ``--prompt-delay`` seconds (the real program shows its input
   field about 4 s after the URL); whatever is typed until then is dropped, as the real program drops it.
2. "Browser didn't open? Use the URL below to sign in (c to copy)", an empty row, the code page's URL, "Paste code
   here if prompted" and the input field, a row " >" without a frame (since 2.1.337); it reads one line
   ``CODE#STATE`` from standard input (a PTY in the runner).
3. "· Finishing sign-in…", the code exchange at the auth-page double's token endpoint (the code page's redirect, not
   the localhost one handed to ``BROWSER``), then either
   - the token screen ("✓ Long-lived authentication token created", "Your OAuth token (valid for 1 year):", the
     token on its own rows, "Store this token securely. …", "Use this token by setting: export
     CLAUDE_CODE_OAUTH_TOKEN=<token>"), and exit 0 by itself after ``SUCCESS_EXIT`` seconds, or
   - "✘ OAuth error: <message>" and "Press Enter to retry": like the real program the double does **not** end; it
     ignores further input and exits 1 only after ``--code-timeout`` seconds or when the terminal closes.

Exit 2 for invalid arguments. The state and verifier derive from ``--seed``, so a run is reproducible. When
``CLAUDE_CONFIG_DIR`` is set, the double writes a small ``.claude.json`` there at start (as the real CLI creates its
configuration), so callers can check that a temporary configuration directory is cleaned up.

``auth login [--claudeai] [--email ADDRESS]`` (KOR-71) behaves like the full login of the real program (2.1.330,
measured on 2026-11-30 past the code input; 2.1.355 up to the code input and with a wrong code, CLI-355): ``$BROWSER``
gets an authorize URL whose redirect is ``http://localhost:<port>/callback``; the screen shows "Opening browser to sign
in…", "If the browser didn't open, visit:", the code page's authorize URL (scopes `codes.FULL_SCOPE`, ``login_hint``
with ``--email``) and "Paste code here if prompted >", then "Finishing sign-in…". A refused code ends it at once with
`REFUSED` ("Couldn't log in: That code wasn't accepted. …") and exit 1, as the real program does - a missing code,
a code without its state, a wrong state, or a grant the endpoint refuses (``invalid_grant``, any description);
a technical failure (every other exception of the request or a read, an error answer whose ``error`` is not
``invalid_grant`` (also an error body that is no object or cannot be read), an answer that cannot
be read or parsed or is no object or holds no valid token, an ``expires_in`` that is missing, malformed or too large,
a ``refresh_token``, ``scope`` or ``account.email_address`` that is neither text nor null) ends with `FAILED_PREFIX`
and the double's own reason and exit 1, before the keychain is asked, never with the refusal text or a text of the
endpoint, and nothing is stored (assumed, see `FAILED_PREFIX`); no code before ``--code-timeout`` or the end of the
input shows "OAuth error: …" and stays open until then.
After the code exchange it asks the keychain whether it can be used - ``security find-generic-password
-s "Claude Code-credentials-double" -w`` through ``PATH``, a read only. A result other than 0 or 44 (found or not found)
shows "Couldn't log in: Couldn't save your login. If your Mac's keychain is locked, unlock it and log in again." and
exits 1 without storing. Otherwise it probes with ``security -i`` with empty input, so it never writes a keychain:
exit 0 stores nothing (the real program writes the keychain); a refused write or an exception from either probe writes
``$CLAUDE_CONFIG_DIR/.credentials.json`` (``claudeAiOauth`` with ``accessToken``, ``refreshToken``, ``expiresAt`` in ms,
``scopes``, ``subscriptionType`` ``max``, ``rateLimitTier``) and ``oauthAccount.emailAddress`` into ``.claude.json``,
shows "Login successful." and exits 0. Variant ``no-profile`` asks for the scopes without ``user:profile``; variant
``other-account`` stores `OTHER_ACCOUNT` as the account's address instead of the one that signed in. Without
``CLAUDE_CONFIG_DIR`` nothing is stored.

``login --device-auth`` is the second program's device-code login (openai/codex tag ``rust-v0.166.0``,
``codex-rs/login/src/device_code_auth.rs``): it gets a one-time code from the auth-page double, prints the address of
the code's page and the code (`DEVICE_LINK`, `DEVICE_CODE`), asks every ``--prompt-delay`` seconds (at most
`DEVICE_POLL`) whether the login was confirmed, stores it in ``$CODEX_HOME/auth.json`` and ends by itself with exit 0;
an error answer or no confirmation within ``--code-timeout`` ends it with exit 1 and nothing stored. Nothing is typed
into it. Variants ``no-url`` and ``other-account`` as below.

Variants (``--variant``): ``ok`` (default); ``no-url`` never opens a browser nor shows a URL and gives up after
``--code-timeout`` seconds; ``timeout`` shows the URL and the input field but ignores every input and fails after
``--code-timeout``. The layout follows the terminal's width (``--columns`` overrides it): longer rows, the URL and the
token are hard-wrapped, as the real UI does in a narrow window.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import select
import ssl
import subprocess
import sys
import termios
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlencode, urlsplit

from agent_doubles.login_cli import codes

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
CODE_TIMEOUT = 600.0
BROWSER_TIMEOUT = 10.0
PROMPT_DELAY = 1.5
SUCCESS_EXIT = 0.5
"""Seconds the token screen stays before the command ends by itself (the real program: 500 ms)."""
SPIN = 0.12
SPINNER = "·✢✳✶✻✽"
DEFAULT_COLUMNS = 1000
"""The width when standard output is no terminal (in-process tests)."""
PROMPT = "Paste code here if prompted"
ERROR_HINT = "Press Enter to retry"
TOKEN_MARKER = "Your OAuth token (valid for 1 year):"
VARIANTS = ("ok", "no-url", "timeout", "no-profile", "other-account")
OTHER_ACCOUNT = "other-account@example.test"
"""The address variant ``other-account`` stores: a login of another account than the one that signed in."""
VISIT = "If the browser didn't open, visit:"
REFUSED = (
    "Couldn't log in: That code wasn't accepted. It may be incomplete, expired, already used, or from an earlier "
    "sign-in attempt. Sign in again to get a new code."
)
"""The full login's answer to a refused code, word for word as the real program shows it before it ends."""
FAILED_PREFIX = "Couldn't log in: "
"""The start of the full login's answer to a technical failure of the code exchange (the token endpoint not
reached, any other exception of the request or a read than an error answer, an error answer other than a refused
grant, an answer that cannot be read or parsed or is no object, no valid token or expiry, a malformed stored field).
Measured: the real program ends a refused code with `REFUSED` and exit 1, with 2.1.330 and 2.1.355 (CLI-355
decision 7); it ends a failed keychain lookup, a failure to save the login, with ``Couldn't log in: Couldn't
save your login …`` and exit 1, with 2.1.330 only (KOR-71).
Assumed, measured with neither version (it needs a reachable account): a technical failure of the exchange
ends the same way, ``Couldn't log in: `` and a reason that is not the refusal, and exit 1. The double shows its
own reason after the prefix (`ExchangeFailed.reason`), never a text of the endpoint, so the relay does not read
it as a refused code."""
REFUSED_GRANT = "invalid_grant"
"""The token endpoint's error for a code it refuses (the auth-page double answers it with 400, as OAuth does)."""
DEVICE_LINK = "1. Open this link in your browser and sign in to your account"
DEVICE_CODE = "2. Enter this one-time code (expires in 15 minutes)"
DEVICE_POLL = 0.2
"""Seconds between two questions of the device-code login (the real program waits longer)."""
KEYCHAIN_PROBE = ("find-generic-password", "-s", "Claude Code-credentials-double", "-w")
KEYCHAIN_USABLE = (0, 44)
"""Lookup results that allow the write attempt: found, not found."""
NO_PROFILE_SCOPE = "user:inference user:sessions:claude_code"


class LoginError(Exception):
    """Ends the run with ``OAuth error: <message>``."""


class ExchangeFailed(LoginError):
    """A technical failure of the code exchange, not a refused code, state or grant: the request or a read failed
    outright (`_transport_failure`), the token endpoint answered with an error other than a refused grant, gave an
    answer that cannot be read or parsed or is no object, or gave no valid token, no valid expiry or a malformed field
    the full login stores. ``setup-token`` shows its message as every other ``OAuth error`` (KOR-21 decision 6): for
    an error answer the endpoint's description when it is non-empty text, else the status; the full login shows
    `FAILED_PREFIX` and `reason`, the double's own text, never a text of the endpoint (it could hold a relay label)."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def authorize_url(
    auth_url: str, seed: str, *, scope: str = codes.SCOPE, redirect_uri: str | None = None, email: str | None = None
) -> str:
    """The authorize URL of a run with `seed` against the auth-page double at `auth_url`."""
    _, challenge = codes.pkce(seed)
    query = {
        "code": "true",
        "client_id": codes.CLIENT_ID,
        "response_type": "code",
        "redirect_uri": redirect_uri or auth_url + codes.CALLBACK_PATH,
        "scope": scope,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": codes.oauth_state(seed),
    }
    if email is not None:
        query["login_hint"] = email
    return f"{auth_url}{codes.AUTHORIZE_PATH}?{urlencode(query)}"


def read_line(
    fd: int,
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    wait: Callable[..., Any] = select.select,
) -> str | None:
    """One line from `fd` (CR or LF ends it), None after `timeout` seconds; EOFError at end of input."""
    deadline = clock() + timeout
    buffer = b""
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        ready, _, _ = wait([fd], [], [], remaining)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            raise EOFError
        buffer += chunk
        for end in (b"\r", b"\n"):
            if end in buffer:
                return buffer.split(end, 1)[0].decode("utf-8", "replace").strip()


def open_browser(environ: Mapping[str, str], url: str, run: Callable[..., Any]) -> None:
    """Start ``$BROWSER url`` like the real CLI; any failure is ignored (the program draws its code page link on the
    screen anyway)."""
    browser = environ.get("BROWSER")
    if not browser:
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        run(
            [browser, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=BROWSER_TIMEOUT,
            check=False,
        )


def exchange(
    auth_url: str,
    seed: str,
    pasted: str,
    context: ssl.SSLContext | None,
    urlopen: Callable[..., Any],
) -> str:
    """The token for the pasted ``CODE#STATE``; LoginError otherwise."""
    return str(exchange_answer(auth_url, seed, pasted, context, urlopen)["access_token"])


def exchange_answer(
    auth_url: str,
    seed: str,
    pasted: str,
    context: ssl.SSLContext | None,
    urlopen: Callable[..., Any],
) -> dict[str, Any]:
    """The token endpoint's answer for the pasted ``CODE#STATE``; LoginError for a refused code, state or grant,
    `ExchangeFailed` for a technical failure of the exchange."""
    code, separator, state = pasted.partition("#")
    if not code or not separator:
        raise LoginError("Invalid code")
    if state != codes.oauth_state(seed):
        raise LoginError("Invalid state parameter")
    verifier, _ = codes.pkce(seed)
    body = {
        "grant_type": "authorization_code",
        "code": code,
        "state": state,
        "client_id": codes.CLIENT_ID,
        "redirect_uri": auth_url + codes.CALLBACK_PATH,
        "code_verifier": verifier,
        "expires_in": codes.TOKEN_LIFETIME,
    }
    request = urllib.request.Request(
        auth_url + codes.TOKEN_PATH,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=30, context=context) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise _error_answer(exc) from None
    except Exception as exc:
        # not reached, or the answer could not be read: every failure of the request and the read
        # (`_transport_failure` lists them)
        raise _transport_failure(exc) from None
    try:
        answer = json.loads(raw)
    except Exception as exc:
        # no JSON: also bytes that are no text, a body nested too deep (`RecursionError` up to Python 3.13, as
        # `agent_runner.crypto.encoding.parse_json` handles it), or an injected read that returned no bytes
        raise _transport_failure(exc) from None
    token = answer.get("access_token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not codes.TOKEN_PATTERN.fullmatch(token):
        raise ExchangeFailed(NO_TOKEN, NO_TOKEN)
    lifetime = answer.get("expires_in")
    if isinstance(lifetime, bool) or not isinstance(lifetime, int) or not 0 < lifetime <= codes.TOKEN_LIFETIME:
        raise ExchangeFailed(NO_EXPIRY, NO_EXPIRY)
    if not _stored_fields_valid(answer):
        raise ExchangeFailed(FIELD_INVALID, FIELD_INVALID)
    return dict(answer)


NO_TOKEN = "the token response holds no valid token"
"""The reason of a token answer without a valid token."""
NO_EXPIRY = "the token response holds no valid expiry"
"""The reason of a token answer whose ``expires_in`` is missing, not a whole number, a boolean, not positive or too
large (above `codes.TOKEN_LIFETIME`, the longest lifetime the auth-page double gives): checked before anything is
stored (`Flow.store` computes the expiry time from it)."""
FIELD_INVALID = "the token response holds a malformed field"
"""The reason of a token answer whose ``refresh_token``, ``scope`` or ``account.email_address`` is neither text nor
null: `Flow.store` writes them, and only text or null can be written whatever its content (a list nested near the
decoder's limit could fail to be written again)."""


def _stored_fields_valid(answer: Mapping[str, Any]) -> bool:
    """Whether the fields `Flow.store` reads besides the token and its expiry are absent or of the expected type."""
    for name in ("refresh_token", "scope"):
        if answer.get(name) is not None and not isinstance(answer[name], str):
            return False
    account = answer.get("account")
    email = account.get("email_address") if isinstance(account, dict) else None
    return email is None or isinstance(email, str)


def _transport_failure(exc: Exception) -> ExchangeFailed:
    """The token request failed or its answer could not be read or parsed: a technical failure whose reason names
    only the class of the exception.

    The read sites of the exchange (the request, the read and decoding of the answer here, the read and decoding of
    an error body in `_error_answer`, whose failure gives the status) catch `Exception`, which the lint allows:
    ``OSError`` (also a timeout, an SSL error and ``urllib.error.URLError``), ``http.client.HTTPException`` (also
    ``IncompleteRead``), ``ValueError`` (also ``UnicodeDecodeError`` and ``JSONDecodeError``), ``RecursionError``,
    ``OverflowError`` and every other ``ArithmeticError``, ``TypeError``, ``AttributeError``, ``LookupError`` and
    whatever an injected `urlopen` raises. ``KeyboardInterrupt``, ``SystemExit`` and ``GeneratorExit`` are no
    `Exception` and still end the program. ``MemoryError`` is caught on purpose: a body too large to hold is a
    failure of the exchange like any other, the failed allocation holds nothing, and the double ends with its
    technical-failure screen instead of a traceback."""
    text = f"token request failed ({type(exc).__name__})"
    return ExchangeFailed(text, text)


def _error_answer(exc: urllib.error.HTTPError) -> LoginError:
    """An error answer of the token endpoint: ``invalid_grant`` as ``error`` (`REFUSED_GRANT`) is a refused code,
    whatever the description; any other error answer is technical, also a body that cannot be read or decoded or is
    no object. The message (the token setup's ``OAuth error`` row) is the description when it is non-empty text,
    else the status; a technical failure's reason (the full login's screen) is the status only."""
    try:
        error = json.loads(exc.read())
    except Exception:
        error = None  # no body, or one that cannot be read or decoded
    code = error.get("error") if isinstance(error, dict) else None
    description = error.get("error_description") if isinstance(error, dict) else None
    detail = description if isinstance(description, str) and description else None
    number = getattr(exc, "code", None)  # an injected error may carry any status
    status = f"Request failed with status code {number}" if isinstance(number, int) else "Request failed"
    if code == REFUSED_GRANT:
        return LoginError(detail or status)  # the endpoint refused the code
    return ExchangeFailed(detail or status, status)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_doubles.login_cli", description="Login-CLI double (mimics claude setup-token)"
    )
    parser.add_argument("command", nargs="*", default=["setup-token"], help="setup-token | auth login | login")
    parser.add_argument("--device-auth", action="store_true", help="login: the second program's device-code login")
    parser.add_argument("--claudeai", action="store_true", help="auth login: the Claude subscription (the default)")
    parser.add_argument("--email", help="auth login: the address filled in on the login page")
    parser.add_argument("--auth-url", required=True, help="base URL of the auth-page double")
    parser.add_argument("--ca-file", type=Path, help="CA certificate that signed the auth-page double")
    parser.add_argument("--seed", default=codes.DEFAULT_SEED, help="seed of the state and the PKCE verifier")
    parser.add_argument("--variant", choices=VARIANTS, default="ok")
    parser.add_argument("--code-timeout", type=float, default=CODE_TIMEOUT, help="seconds to wait for the code")
    parser.add_argument(
        "--prompt-delay", type=float, default=PROMPT_DELAY, help="seconds from the URL until the input field shows"
    )
    parser.add_argument("--columns", type=int, default=0, help="lay out for this width (0: the terminal's width)")
    return parser


def _valid_auth_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/") or parts.query:
        raise ValueError("--auth-url must be a base URL (scheme://host:port)")
    return value.rstrip("/")


def terminal_columns(stream: TextIO) -> int:
    """The width of the terminal behind `stream`, `DEFAULT_COLUMNS` when it is none or reports no width."""
    try:
        return os.get_terminal_size(stream.fileno()).columns or DEFAULT_COLUMNS
    except (OSError, ValueError, AttributeError):
        return DEFAULT_COLUMNS


def wrap(text: str, columns: int) -> list[str]:
    """`text` cut into pieces of `columns` characters (a terminal UI hard-wraps long words); whole when 0."""
    if columns <= 0:
        return [text]
    return [text[i : i + columns] for i in range(0, len(text), columns)] or [""]


def _same(old: str, new: str, i: int) -> bool:
    """Cell `i` needs no write: it holds the same character, or a blank stays blank."""
    return old[i] == new[i] if i < len(old) else new[i] == " "


def redraw(old: str, new: str) -> str:
    """The output that turns the row `old` into `new` from column 1 on, as the real program draws: runs of changed
    cells, each placed with ``ESC[<n>G``; a space only where another character stood; ``ESC[K`` for a tail left."""
    out: list[str] = []
    col, i = 0, 0
    while i < len(new):
        if _same(old, new, i):
            i += 1
            continue
        j = i
        while j < len(new) and not _same(old, new, j):
            j += 1
        if col != i:
            out.append(f"\x1b[{i + 1}G")
        out.append(new[i:j])
        col = i = j
    if old[len(new) :].strip():
        if col != len(new):
            out.append(f"\x1b[{len(new) + 1}G")
        out.append("\x1b[K")
    return "".join(out)


class Painter:
    """Draws rows like the real program: static rows once, then frames that replace each other in place."""

    def __init__(self, stream: TextIO, columns: int) -> None:
        self.stream = stream
        self.columns = columns
        self.frame: list[str] = []

    def fit(self, rows: Sequence[str]) -> list[str]:
        return [piece.rstrip() for row in rows for piece in wrap(row, self.columns)]

    def emit(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()

    def static(self, rows: Sequence[str]) -> None:
        self.emit("".join(redraw("", row) + "\r\n" for row in self.fit(rows)))

    def show(self, rows: Sequence[str]) -> None:
        """Replace the current frame: up over it, rewrite the changed cells row by row, erase the rows left over."""
        new, old = self.fit(rows), self.frame
        out = [f"\r\x1b[{len(old)}A"] if old else []
        out += [redraw(old[i] if i < len(old) else "", row) + "\r\n" for i, row in enumerate(new)]
        if len(old) > len(new):
            out.append("\x1b[J")  # the rows left over below the new frame
        self.emit("".join(out))
        self.frame = new


@contextlib.contextmanager
def raw_input(fd: int) -> Iterator[None]:
    """Read keys as the real program does (Node's raw mode): no echo, no line editing, CR stays CR; output processing
    (LF -> CR LF) stays on. Without this, the terminal would echo the code into the drawn screen. No terminal: as is."""
    if not os.isatty(fd):
        yield
        return
    saved = termios.tcgetattr(fd)
    attrs = termios.tcgetattr(fd)
    attrs[0] &= ~(termios.ICRNL | termios.IXON | termios.BRKINT | termios.INPCK | termios.ISTRIP)
    attrs[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG | termios.IEXTEN)
    attrs[6][termios.VMIN], attrs[6][termios.VTIME] = 1, 0
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    try:
        yield
    finally:
        with contextlib.suppress(termios.error):
            termios.tcsetattr(fd, termios.TCSANOW, saved)


def drop_input(fd: int, wait: Callable[..., Any] = select.select) -> None:
    """Read and drop what was typed so far (the real program has no input field yet); stops at end of input."""
    while wait([fd], [], [], 0)[0]:
        if not os.read(fd, 4096):
            return


def linger(fd: int, seconds: float, *, clock: Callable[[], float], wait: Callable[..., Any]) -> None:
    """Stay open after an error like the real program: drop input until `seconds` pass or the input ends."""
    deadline = clock() + seconds
    with contextlib.suppress(EOFError):
        while clock() < deadline:
            read_line(fd, deadline - clock(), clock=clock, wait=wait)


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin_fd: int = 0,
    out: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
    run: Callable[..., Any] = subprocess.run,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    wait: Callable[..., Any] = select.select,
) -> int:
    """Run the double; the exit code."""
    stream = out if out is not None else sys.stdout
    env = os.environ if environ is None else environ
    try:
        args = build_parser().parse_args(argv)
        if args.command not in (["setup-token"], ["auth", "login"], ["login"]) or args.device_auth != (
            args.command == ["login"]
        ):
            raise ValueError("command must be setup-token, auth login or login --device-auth")
        auth_url = _valid_auth_url(args.auth_url)
        context = ssl.create_default_context(cafile=str(args.ca_file)) if args.ca_file is not None else None
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    except (ValueError, OSError, ssl.SSLError) as exc:
        print(f"login double: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.device_auth:
        return device_login(args, auth_url, context, stream, env=env, urlopen=urlopen, clock=clock, sleep=sleep)
    args.stdin_fd = stdin_fd
    config_dir = env.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        Path(config_dir).mkdir(parents=True, exist_ok=True)
        (Path(config_dir) / ".claude.json").write_text(json.dumps({"double": "login_cli"}) + "\n", encoding="utf-8")
    painter = Painter(stream, args.columns or terminal_columns(stream))
    painter.emit("\x1b[?25l\x1b[?2004h\x1b]0;Claude Code (login double)\x07")
    painter.static(["Welcome to Claude Code (login double)", "", HEADER, ""])
    flow = Flow(args, auth_url, context, painter, env, run, urlopen, clock, sleep, wait)
    if args.command == ["auth", "login"]:
        return flow.full_login(Path(config_dir) if config_dir else None)
    with raw_input(stdin_fd):
        try:
            token = flow.login()
        except LoginError as exc:
            painter.show([f" ✘ OAuth error: {exc}", "", f" {ERROR_HINT}"])
            linger(stdin_fd, args.code_timeout, clock=clock, wait=wait)
            painter.emit("\x1b[?25h")
            return EXIT_FAILED
    rows = [" ✓ Long-lived authentication token created", "", f" {TOKEN_MARKER}", ""]
    rows += [" " + part for part in wrap(token, max(painter.columns - 1, 1))]
    rows += ["", " Store this token securely. You won't be able to see it again.", ""]
    rows += [" Use this token by setting: export CLAUDE_CODE_OAUTH_TOKEN=<token>"]
    painter.show(rows)
    sleep(SUCCESS_EXIT)
    painter.emit("\x1b[?25h")
    return EXIT_OK


def _device_request(
    auth_url: str, path: str, body: Mapping[str, str], context: ssl.SSLContext | None, urlopen: Callable[..., Any]
) -> dict[str, Any] | None:
    """The answer of a device-code route, None while the login is not confirmed (403)."""
    request = urllib.request.Request(
        auth_url + path, data=json.dumps(body).encode(), headers={"content-type": "application/json"}, method="POST"
    )
    try:
        with urlopen(request, timeout=30, context=context) as response:
            return dict(json.loads(response.read()))
    except urllib.error.HTTPError as error:
        if error.code == 403:
            return None
        raise


def device_login(
    args: argparse.Namespace,
    auth_url: str,
    context: ssl.SSLContext | None,
    stream: TextIO,
    *,
    env: Mapping[str, str],
    urlopen: Callable[..., Any],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> int:
    """``login --device-auth`` (module docstring); the exit code."""

    def show(text: str) -> None:
        stream.write(text)
        stream.flush()

    show("\nWelcome to Codex (login double)\n\nFollow these steps to sign in using device code authorization:\n\n")
    end = clock() + args.code_timeout
    try:
        if args.variant == "no-url":
            sleep(args.code_timeout)
            return EXIT_FAILED
        started = _device_request(auth_url, codes.DEVICE_START_PATH, {}, context, urlopen) or {}
        show(f"{DEVICE_LINK}\n   {auth_url}{codes.DEVICE_PATH}\n\n{DEVICE_CODE}\n   {started['user_code']}\n\n")
        asked = {"device_id": str(started["device_id"])}
        while (answer := _device_request(auth_url, codes.DEVICE_TOKEN_PATH, asked, context, urlopen)) is None:
            if clock() >= end:
                show("Error: device auth timed out\n")
                return EXIT_FAILED
            sleep(min(args.prompt_delay, DEVICE_POLL))
    except (OSError, ValueError, KeyError) as error:
        show(f"Error: device auth failed ({type(error).__name__})\n")
        return EXIT_FAILED
    if args.variant == "other-account":
        answer["access_token"] = codes.device_token(args.seed, 0, OTHER_ACCOUNT)
    home = env.get("CODEX_HOME")
    if home:
        tokens = {name: answer.get(name) for name in ("access_token", "refresh_token", "account_id")}
        stored = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": {"id_token": "", **tokens}}
        target = Path(home) / "auth.json"
        target.write_text(json.dumps(stored), encoding="utf-8")
        target.chmod(0o600)
    show("Successfully logged in\n")
    return EXIT_OK


HEADER = " This will guide you through long-lived (1-year) auth token setup for your Claude account."


@dataclass
class Flow:
    """The interactive part: URL, input field, code, exchange; the token or LoginError."""

    args: argparse.Namespace
    auth_url: str
    context: ssl.SSLContext | None
    painter: Painter
    env: Mapping[str, str]
    run: Callable[..., Any]
    urlopen: Callable[..., Any]
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    wait: Callable[..., Any]

    def spin(self, text: str, seconds: float) -> None:
        """A status row whose first cell turns for `seconds` (at least one frame)."""
        end = self.clock() + seconds
        step = 0
        while True:
            self.painter.show([f" {SPINNER[step % len(SPINNER)]} {text}"])
            step += 1
            if self.clock() >= end:
                return
            self.sleep(SPIN)

    def login(self) -> str:
        args = self.args
        if args.variant == "no-url":
            self.spin("Opening browser to sign in…", 0)
            self.sleep(args.code_timeout)
            raise LoginError("timed out waiting for the browser")
        local = authorize_url(self.auth_url, args.seed, redirect_uri="http://localhost:45454/callback")
        url = authorize_url(self.auth_url, args.seed)
        self.spin("Opening browser to sign in…", 0)
        open_browser(self.env, local, self.run)
        self.spin("Opening browser to sign in…", args.prompt_delay)
        drop_input(args.stdin_fd, self.wait)
        rows = [" Browser didn't open? Use the URL below to sign in (c to copy)", "", *wrap(url, self.painter.columns)]
        rows += ["", f" {PROMPT}", " >"]
        self.painter.show(rows)
        if args.variant == "timeout":
            self.sleep(args.code_timeout)
            raise LoginError("timed out waiting for the authorization code")
        try:
            pasted = read_line(args.stdin_fd, args.code_timeout, clock=self.clock, wait=self.wait)
        except EOFError:
            raise LoginError("no code was entered") from None
        if pasted is None:
            raise LoginError("timed out waiting for the authorization code")
        self.spin("Finishing sign-in…", SPIN)
        return exchange(self.auth_url, args.seed, pasted, self.context, self.urlopen)

    def full_login(self, config_dir: Path | None) -> int:
        """``auth login`` (module docstring); the exit code."""
        args = self.args
        scope = NO_PROFILE_SCOPE if args.variant == "no-profile" else codes.FULL_SCOPE
        local = authorize_url(
            self.auth_url, args.seed, scope=scope, redirect_uri="http://localhost:45454/callback", email=args.email
        )
        url = authorize_url(self.auth_url, args.seed, scope=scope, email=args.email)
        with raw_input(args.stdin_fd):
            self.painter.static(["Opening browser to sign in…"])
            open_browser(self.env, local, self.run)
            self.sleep(args.prompt_delay)
            drop_input(args.stdin_fd, self.wait)
            self.painter.static([VISIT, *wrap(url, self.painter.columns), f"{PROMPT} >"])
            try:
                pasted = read_line(args.stdin_fd, args.code_timeout, clock=self.clock, wait=self.wait)
                if pasted is None:
                    raise LoginError("timed out waiting for the authorization code")
            except (LoginError, EOFError) as exc:
                self.painter.static([f"OAuth error: {exc}"])
                linger(args.stdin_fd, args.code_timeout, clock=self.clock, wait=self.wait)
                return EXIT_FAILED
            self.painter.static(["Finishing sign-in…"])
            try:
                answer = exchange_answer(self.auth_url, args.seed, pasted, self.context, self.urlopen)
            except ExchangeFailed as exc:
                # assumed like the measured failures of the real program (`FAILED_PREFIX`): the double's
                # own reason, never the refusal text or a text of the endpoint
                self.painter.static([f"{FAILED_PREFIX}{exc.reason}"])
                return EXIT_FAILED
            except LoginError:
                # the real program ends a refused code at once (2.1.355 and 2.1.330, measured without an account)
                self.painter.static([REFUSED])
                return EXIT_FAILED
        lookup = self.keychain_lookup()
        if lookup is not None and lookup not in KEYCHAIN_USABLE:
            self.painter.static(
                [
                    "Couldn't log in: Couldn't save your login. "
                    "If your Mac's keychain is locked, unlock it and log in again."
                ]
            )
            return EXIT_FAILED
        refused = lookup is None or self.keychain_write_refused()
        if refused and config_dir is not None:
            self.store(config_dir, answer)
        self.painter.static(["Login successful."])
        return EXIT_OK

    def keychain_lookup(self) -> int | None:
        """The read-only lookup through ``PATH``; None when the probe cannot run."""
        try:
            done = self.run(
                ["security", *KEYCHAIN_PROBE],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=BROWSER_TIMEOUT,
                check=False,
                env={"PATH": self.env.get("PATH", "")},
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return int(done.returncode)

    def keychain_write_refused(self) -> bool:
        """Probe ``security -i`` through ``PATH`` with empty input, so it never writes a keychain."""
        try:
            done = self.run(
                ["security", "-i"],
                input=b"",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=BROWSER_TIMEOUT,
                check=False,
                env={"PATH": self.env.get("PATH", "")},
            )
        except (OSError, subprocess.SubprocessError):
            return True
        return int(done.returncode) != 0

    def store(self, config_dir: Path, answer: Mapping[str, Any]) -> None:
        """The plaintext store of the real program and the account's address."""
        expires = int((time.time() + int(answer["expires_in"])) * 1000)
        oauth = {
            "accessToken": answer["access_token"],
            "refreshToken": answer.get("refresh_token"),
            "expiresAt": expires,
            "scopes": str(answer.get("scope", "")).split(),
            "subscriptionType": "max",
            "rateLimitTier": "default_claude_max_20x",
        }
        target = config_dir / ".credentials.json"
        target.write_text(json.dumps({"claudeAiOauth": oauth}), encoding="utf-8")
        target.chmod(0o600)
        account = answer.get("account")
        email = account.get("email_address") if isinstance(account, Mapping) else None
        if self.args.variant == "other-account":
            email = OTHER_ACCOUNT
        settings = {"double": "login_cli", "oauthAccount": {"emailAddress": email}}
        (config_dir / ".claude.json").write_text(json.dumps(settings) + "\n", encoding="utf-8")
