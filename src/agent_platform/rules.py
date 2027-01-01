"""The user's personal harness rules (ADR-344, rule E-48; 11-agent-access.md section 8.4, twin of the web's settings
section "Personal rules").

The rules are one `personal_rules` record of the user (`contracts/credentials/personal_rules.json`, body `{text}`),
sealed under the user's `CK` like every own record (`agent_platform.credentials`): the hub stores ciphertext only. The
runner loads them into every new session of the user on the platform; this module brings them to the Claude Code
sessions this computer starts itself.

- `rules show`: `status` (`none`, `stored`), the stored text and its version. A record that does not open, or whose
  body is not one of the contract, is `unverifiable` with its code and no text; the text is never guessed.
- `rules set`: the text from stdin (trailing white space of the last line removed), checked like the contract, stored
  as the user (`PUT /v1/me/credentials/personal_rules`, one retry after `version_conflict`), then written to the local
  file (below).
- `rules clear`: `DELETE /v1/me/credentials/personal_rules` (`404` counts as done), then the local file is removed.
- `rules sync`: the local file follows the stored rules: written when there are rules, removed when there are none or
  they do not open. `claude watch` (the background service) runs it every round, so a Claude Code session this
  computer starts reads the current rules.

The local file is `rules/agent-dfx-swiss.md` in the Claude Code configuration directory (`$CLAUDE_CONFIG_DIR`, else
`~/.claude`): Claude Code reads every Markdown file of `~/.claude/rules/` as personal instructions at the start of
each session, in every project. Only this one file is ever written or removed, never `CLAUDE.md` or another rule of the
user; it starts with `HEADING` and a note that the platform manages it.
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_platform import claude, refusals
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.credentials import closed_code, put_record, read_record, valid_body
from agent_platform.creds import credentials_delete
from agent_platform.errors import PlatformError
from agent_platform.resign import Resigner

KIND = "personal_rules"
FILE_NAME = "agent-dfx-swiss.md"
HEADING = "# Personal rules from agent.dfx.swiss"
NOTE = (
    "<!-- Managed by agent-platform: your personal rules from agent.dfx.swiss. Change them there or with"
    " `agent-platform rules set`; edits here are replaced. -->"
)
FATAL = frozenset({"agent_revoked", "not_paired", "state_damaged"})


def rules_file(environ: Mapping[str, str]) -> Path:
    """`rules/agent-dfx-swiss.md` in the Claude Code configuration directory (the one of the credentials file)."""
    return claude.credentials_file(environ).parent / "rules" / FILE_NAME


def file_text(text: str) -> str:
    """The content of the local file for the rules `text`."""
    return f"{HEADING}\n\n{NOTE}\n\n{text.rstrip()}\n"


def stored(account: Account) -> dict[str, Any]:
    """`{status, text, version}` of the stored rules: `none` (no record), `stored`, or `unverifiable` with `code`
    (`author_not_writer`: an author other than the user or this agent wrote it, with `next` when the re-sign of
    ADR-082 section 9.14 repairs it; `record_unreadable`: the record does not open; `params_invalid`: its body is not
    one of the contract; `header_invalid`: the hub answered with a record of another kind) and no text."""
    record, body = read_record(account, KIND)
    if record is None:
        return {"status": "none", "text": None, "version": None}
    header = record.get("header")
    version = header.get("version") if isinstance(header, dict) else None
    if body is None or not valid_body(KIND, body):
        code = closed_code(account, KIND, record, body)
        hint = Resigner(account).hint(record) if code == "author_not_writer" else {}
        return {"status": "unverifiable", "code": code, "text": None, "version": version, **hint}
    return {"status": "stored", "text": body["text"], "version": version}


def write_local(environ: Mapping[str, str], text: str | None) -> dict[str, Any]:
    """Write the local file for `text` (atomically, mode 0600), or remove it for None."""
    path = rules_file(environ)
    if text is None:
        existed = path.exists()
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return {"path": str(path), "written": False, "removed": existed}
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".agent-dfx-swiss-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(file_text(text))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return {"path": str(path), "written": True, "removed": False}


def set_rules(account: Account, environ: Mapping[str, str], text: str) -> dict[str, Any]:
    """Store `text` (trailing white space removed) and write the local file."""
    body = {"text": text.rstrip()}
    if not valid_body(KIND, body):
        raise PlatformError("invalid_argument", reason="rules_invalid")
    result = put_record(account, KIND, body)
    return {**result, "local": write_local(environ, body["text"])}


def clear(account: Account, environ: Mapping[str, str]) -> dict[str, Any]:
    """Delete the stored rules, then the local file, which goes as well when the hub holds no rules any more."""
    try:
        credentials_delete(account, KIND)
    except PlatformError as error:
        if error.code != "not_found":
            raise
        refusals.settled(error)  # there are no rules to delete, which is what was asked for
    return {"deleted": True, "local": write_local(environ, None)}


def sync(account: Account, environ: Mapping[str, str]) -> dict[str, Any]:
    """Bring the local file in line with the stored rules (module docstring): rules that do not open are not
    written."""
    found = stored(account)
    summary = {key: value for key, value in found.items() if key != "text"}
    return {**summary, "local": write_local(environ, found["text"])}


def refresh(account: Account, environ: Mapping[str, str]) -> None:
    """`sync` as one step of `claude watch`: a failure is reported on stderr (code only) and the round goes on; a lost
    pairing ends the loop."""
    try:
        sync(account, environ)
    except PlatformError as error:
        if error.code in FATAL:
            raise
        print(f"agent-platform: rules sync failed: {error.code}", file=sys.stderr)
    except OSError as error:
        print(f"agent-platform: rules sync failed: {type(error).__name__}", file=sys.stderr)


# --- commands ---


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return stored(account)


def _set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_rules(account, context.environ, context.read_stdin())


def _clear(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return clear(account, context.environ)


def _sync(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return sync(account, context.environ)


def register(tree: Tree) -> None:
    group = tree.group("rules", "the personal harness rules of the user (every new session reads them)")
    tree.command(
        group,
        "show",
        _show,
        "the personal rules every new session of the user reads",
        example="agent-platform rules show",
        words="persönliche regeln anweisungen harness claude.md immer kontext personal rules instructions always",
        then="agent-platform rules set < rules.md",
    )
    tree.command(
        group,
        "set",
        _set,
        "store the personal rules (Markdown on stdin, at most 20000 characters)",
        writes=True,
        example="agent-platform rules set < rules.md",
        words="regeln festlegen ändern bearbeiten speichern anweisungen set edit change save rules instructions",
        then="agent-platform rules show",
    )
    tree.command(
        group,
        "clear",
        _clear,
        "remove the personal rules",
        writes=True,
        example="agent-platform rules clear",
        words="regeln löschen entfernen leeren remove delete clear rules",
    )
    tree.command(
        group,
        "sync",
        _sync,
        "write the personal rules for the Claude Code sessions of this computer (~/.claude/rules)",
        example="agent-platform rules sync",
        words="lokal regeln abgleichen claude code rechner datei local sync file computer",
    )
