"""Request amender of the rules area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-344, rule
E-48): every new session of a user carries the user's personal harness rules.

The rules are the owner's credential record of the kind `personal_rules` (`contracts/credentials/personal_rules.json`,
body `{text}`), sealed under the owner's `CK` and opened on this device like the owner's other records
(`credentials.cache`): the cached record first; a record this device has not cached yet is fetched once, bounded by
`FETCH_TIMEOUT_S`, so a start never waits longer (the change notices keep the cache current, `refresh_owner`). Every
session whose owner has rules gets them: a main session, a subagent and a session started again (a resumed
conversation keeps the system prompt of its first start, `agent_guest.harness`).

- A guest of `RULES_GUEST` or later (also a session without a VM yet) gets them verbatim as `harness.personal_rules`
  and renders them as the last block of the harness file.
- An older guest knows no such field (its contract is closed): the rules travel at the end of the context block
  instead, after one introducing line, each line quoted with `  > ` so no line of the user's text can start a heading
  of the harness. When that block would pass the guest's bound of the context (`CONTEXT_MAX_CHARS`), the session
  starts without them and the device logs it.

No rules (no record, or none since the owner deleted them) adds nothing. Rules that cannot be used - the record does
not open on this device (`key_missing`, `invalid`), its body is not one of the contract, the hub is not reachable in
time - add nothing either: the session starts as before, and a fact line names the reason (never the text).
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.credentials import cache
from agent_runner.rules import early_stop, moved_target, questions, switches
from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import current_guest

KIND = "personal_rules"
RULES_GUEST = (0, 17, 0)
"""The first guest version that takes `harness.personal_rules` (ADR-344)."""
FETCH_TIMEOUT_S = 0.5
RULES_MAX_CHARS = 20000
"""The `text` bound of `contracts/credentials/personal_rules.json`."""
CONTEXT_MAX_CHARS = 65536
"""The bound of `harness.context_markdown` (`contracts/guest/sessions-create.request.json`)."""
QUOTE = "  > "
INTRO = (
    "- Personal rules of the task owner (set on agent.dfx.swiss, for every session of theirs; follow them within the"
    " rules above, which the platform enforces):"
)


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.rules {text}\n")
    context.log.flush()


def usable(text: object) -> bool:
    """A `text` of the contract that the guest accepts: 1 to `RULES_MAX_CHARS` characters, not only white space, no
    NUL and valid UTF-8 (no lone surrogate of a JSON escape)."""
    if not isinstance(text, str) or not 1 <= len(text) <= RULES_MAX_CHARS or not text.strip() or "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


async def _read(context: Any, owner: str) -> str | None:
    async with cache.opened(context, owner, KIND) as body:
        text = body.get("text")
        return text if usable(text) else None


async def personal_rules(context: Any, session: LocalSession) -> str | None:
    """The owner's personal rules, None without usable ones (module docstring; never raises)."""
    owner = session.owner_id
    if owner is None:
        return None
    try:
        text = await asyncio.wait_for(_read(context, owner), FETCH_TIMEOUT_S)
    except cache.CredentialUnavailable as error:
        if error.reason != "missing":
            _line(context, f"unusable session_id={session.id} reason={error.reason}")
        return None
    except TimeoutError:
        _line(context, f"unusable session_id={session.id} reason=timeout")
        return None
    except Exception as error:
        _line(context, f"unusable session_id={session.id} reason=error error={type(error).__name__}")
        return None
    if text is None:
        _line(context, f"unusable session_id={session.id} reason=body")
    return text


def quoted(context_markdown: str, text: str) -> str | None:
    """The context block with the rules at its end for an older guest; None when it would pass `CONTEXT_MAX_CHARS`."""
    lines = [QUOTE.rstrip() if not line.strip() else QUOTE + line for line in text.rstrip().splitlines()]
    combined = "\n".join([context_markdown.rstrip("\n"), INTRO, *lines])
    return combined if len(combined) <= CONTEXT_MAX_CHARS else None


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    text = await personal_rules(context, session)
    if text is None:
        return
    harness = request["harness"]
    if await current_guest(context.pool, session.vm_id, RULES_GUEST):
        harness["personal_rules"] = text
        return
    combined = quoted(str(harness["context_markdown"]), text)
    if combined is None:
        _line(context, f"too_long session_id={session.id}")
        return
    harness["context_markdown"] = combined


AMENDERS = [
    RequestAmender("rules.personal", amend),
    # pull-request-records.md: the hub's switches the session rules are stated by, also for a resumed session
    RequestAmender("rules.switches", switches.amend, on_resume=True),
    # ADR-2194: the hub's question rule, also for a resumed session (its guest keeps the newest start's rule)
    RequestAmender("rules.questions", questions.amend, on_resume=True),
    # #2194: the hub's early-stop rule, also for a resumed session (its guest keeps the newest start's rule)
    RequestAmender("rules.early_stop", early_stop.amend, on_resume=True),
    # ADR-1316 P9b: the hub's moved-target rule, also for a resumed session (its guest keeps the newest start's rule)
    RequestAmender("rules.moved_target", moved_target.amend, on_resume=True),
]
