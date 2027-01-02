"""The page of a sign-in, as the caller of the tool takes it (ADR-4749 section 4, D15; 11-agent-access.md section 8.4).

A device that signs an account in answers a step with the address of the provider's page and, where the provider shows
one, a code to enter there (`github connect`: `device_code`; `claude login`, `program login`, `subscriptions add` and
`subscriptions login`: `authorize`). A person at the tool's terminal gets that page opened in the browser of the
computer. An agent has no use for a browser the tool starts and a line on the terminal: it asks for the page and
finishes it with its own means, and every answer says what the sign-in waits for.

- `--show-page`: the answer carries `address` and, where there is one, `code`, both named in `secret_fields`.
- `--out FILE`: address and code are written to FILE (JSON `{address, code?}`, mode 0600, never through a link) and
  the answer names only the file; in a session FILE is a path the MCP server staged for the call
  (`relay.STAGED_OUTPUTS`). A FILE that cannot be written is refused before the sign-in is sent (`writable`); one that
  cannot be written once the page is there is `page_not_written`, which names the `request_id` of the running sign-in.
- Neither option on a person's computer: the page opens in the browser as before (only when the sign-in starts).
- Neither option in a session (`relay.relay_path`): no browser is started and the answer carries neither address nor
  code; `next` names the command that answers them.

With either option, and in a session, the tool starts no browser and writes nothing to standard error, and the answer
carries address and code in no other field and in no text (`next`): they are standard output or the file the caller
asked for, nothing else. `waiting_for` then names what every step that has not ended waits for (`WAITING`), so no step
is answered with silence; a sign-in that ended answers `done`, or fails with the device's code
(`device_request_failed`).

What the provider's page asks of the account's owner (a signed-in session there, a second factor, a check for humans)
is the provider's and stays (ADR-4749 section 6): the tool hands the page over and answers how the sign-in ended; it
answers no check for humans.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_platform import relay
from agent_platform.devicereq import show_in_browser
from agent_platform.errors import PlatformError

PAGE_STEPS = ("device_code", "authorize")
"""The steps that carry the page of a sign-in."""
PAGE_FIELDS = ("url", "verification_uri", "user_code")
"""The fields of such a step that hold the page: taken out of every answer of the agent's form."""
WAITING: Mapping[str, str] = {
    "waiting": "the device's first answer",
    "progress": "the device, which works on the sign-in",
    "device_code": "the account's owner, who enters the code at the page's address",
    "authorize": "the account's owner, who signs in at the page's address",
    "verify": "a person's answer to the provider's check for humans",
    "needs_human": "a person's answer to the provider's check for humans",
}
"""What a step that has not ended waits for (`waiting_for` of the answer)."""


@dataclass(frozen=True)
class Ask:
    """How the caller asked for the page: in the answer (`show`), in a file (`out`) or not at all."""

    show: bool = False
    out: str | None = None


NOT_ASKED = Ask()
"""The caller asked for no page: a person's computer opens it in the browser, a session gets none."""


def options(sub: Any) -> None:
    sub.add_argument(
        "--show-page",
        action="store_true",
        help="answer the page's address and code as fields (`secret_fields`) instead of opening a browser",
    )
    sub.add_argument(
        "--out", help="write the page's address and code to this file (JSON, mode 0600) instead of opening a browser"
    )


def ask(args: Any) -> Ask:
    """The options of `options` as given, before anything is sent: both at once, or a file of `--out` that cannot be
    written (`writable`), are `invalid_argument` (`page`)."""
    show, out = getattr(args, "show_page", False) is True, getattr(args, "out", None)
    if show and out is not None:
        raise PlatformError("invalid_argument", reason="page")
    if out is not None:
        if not isinstance(out, str) or not out:
            raise PlatformError("invalid_argument", reason="page")
        writable(out)
    return Ask(show, out)


def writable(path: str) -> None:
    """Whether `write` can write `path`, tried before the sign-in is sent: a file that is there is opened for writing
    and left as it is, one that is not is made and removed again. A path that cannot be written so (no directory, no
    right, a link, a directory) is `invalid_argument` (`page`): nothing was sent."""
    try:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            os.close(os.open(path, os.O_WRONLY | os.O_NOFOLLOW))
            return
        os.close(descriptor)
        os.unlink(path)
    except OSError:
        raise PlatformError("invalid_argument", reason="page") from None


def write(path: str, page: Mapping[str, str], request_id: object = None) -> None:
    """The page in a file only its owner reads. `ask` tried the path before the sign-in was sent; one that cannot be
    written now all the same is `page_not_written`, which says that the sign-in runs and names its `request_id`."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)  # also a file that was there with another mode
            handle.write(json.dumps(dict(page)) + "\n")
    except OSError:
        named = {"request_id": request_id} if isinstance(request_id, str) else {}
        raise PlatformError("invalid_argument", reason="page_not_written", **named) from None


def shown(
    asked: Ask,
    environ: Any,
    result: dict[str, Any],
    *,
    what: Callable[[str | None], str],
    then: str,
    again: str,
    opens: bool,
) -> dict[str, Any]:
    """The answer of a step of a sign-in in the caller's form (module docstring). `what(code)` is the line a person
    reads at the terminal, `then` what follows once the page is finished, `again` the command that answers this step
    once more; `opens`: the sign-in starts now (a person's browser opens only then)."""
    step = result.get("step")
    address, code = result.get("verification_uri", result.get("url")), result.get("user_code")
    paged = step in PAGE_STEPS and isinstance(address, str) and (code is None or isinstance(code, str))
    if asked == NOT_ASKED and relay.relay_path() is None:  # a person's computer: the answer of before
        if paged and opens:
            show_in_browser(environ, str(address), what(code))
        return result
    if step in WAITING:
        result = {**result, "waiting_for": WAITING[str(step)]}
    if not paged:
        return result  # no page in this answer: nothing to hand over
    page = {"address": str(address)} if code is None else {"address": str(address), "code": str(code)}
    plain = {name: value for name, value in result.items() if name not in PAGE_FIELDS}
    named = "`address`" if code is None else "`address` and `code`"
    if asked.out is not None:
        write(asked.out, page, result.get("request_id"))
        plain["page"] = {"path": asked.out, "fields": sorted(page)}
        plain["next"] = f"finish the page with {named} of the file; {then}"
    elif asked.show:
        plain.update(page)
        plain["secret_fields"] = sorted(page)
        plain["next"] = f"finish the page with {named} of this answer; {then}"
    else:
        plain["next"] = (
            f"the page is given out only when asked for: `{again} --show-page` answers {named}, `--out FILE` writes "
            f"them to a file; {then}"
        )
    return plain
