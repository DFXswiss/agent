"""The mission every orchestrator of a user shares (11-agent-access.md section 8.4).

A user may run several orchestrators: local ones, which use this tool, and one hosted by the platform, which uses it
too. All of them work from the same four documents, each one credential record of the user, sealed under the user's `CK`
(`contracts/credentials/orchestrator_*.json`, 04-crypto.md section 4.4), so the hub stores ciphertext only:

- `mission`: the mission text;
- `repositories`: the repositories the orchestrators look after, `owner/name`;
- `instructions`: the user's standing instructions in the user's own words, each with its date;
- `state`: what an orchestrator keeps for the next pass, session or orchestrator (handover, nudges, open questions).

The repository holds no user's content: `mission_default.md` is a general mission that names nobody, shown while a user
has stored none.

- `mission show`: each document with its version, author and time. One that does not open is `unverifiable` with its
  code and never hides the others.
- `mission set`: replaces a document. The call names the version and the record it is based on (`--base-version`,
  `--base-record`); on any other it is refused with the present ones, also when another orchestrator writes at the same
  time, so nobody's text is lost. The record counts too: a document created after a deletion starts at version 1 again,
  and the hub never takes the ID of a deleted record for it.
- `mission repositories add|remove` and `mission instructions add`: change the stored list. On a write of somebody else
  meanwhile they read it again and make the same change there. A stored list that does not open is never replaced.
- `mission history`: who wrote which version when, from the account's audit; the hub never knows the content. It
  lists the stored record alone, so no version from before a deletion.

The hub refuses the documents to an agent that acts as a session of a task (`orchestrator_only`) and gives them to no
device.
"""

from __future__ import annotations

import argparse
import functools
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import MAX_STDIN, Context, Tree, read_whole
from agent_platform.credentials import Guard, closed_code, put_record, read_record, valid_body
from agent_platform.errors import PlatformError
from agent_platform.resign import Resigner
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7

MAX_BODY_BYTES = 65520
"""The largest body of a record: the 64 KiB of `contracts/common.json` `credential_record` without the 16 bytes of the
authentication tag."""
TOO_LONG = {"reason": "mission_size", "max_bytes": MAX_BODY_BYTES}
"""The refusal of an input longer than `MAX_STDIN` characters: nothing of it is stored."""
HISTORY_PAGE = 50
ACTION = "credential.put"
ORCHESTRATOR_ONLY = "orchestrator_only"
SET_EXAMPLE = (
    "agent-platform mission set --doc state --file state.md --base-version 3"
    " --base-record 0193002d-0000-7000-8000-0000000000a1"
)


@dataclass(frozen=True)
class Document:
    """One document of the mission: its credential kind and the one field of its body."""

    kind: str
    field: str


DOCUMENTS = {
    "mission": Document("orchestrator_mission", "text"),
    "repositories": Document("orchestrator_repositories", "repositories"),
    "instructions": Document("orchestrator_instructions", "instructions"),
    "state": Document("orchestrator_state", "text"),
}


def default_mission() -> str:
    """The general mission the repository ships."""
    return resources.files("agent_platform").joinpath("mission_default.md").read_text(encoding="utf-8").rstrip()


def _default(name: str) -> Any:
    if name == "mission":
        return default_mission()
    return "" if name == "state" else []


def _header(record: object) -> dict[str, Any]:
    header = record.get("header") if isinstance(record, dict) else None
    return header if isinstance(header, dict) else {}


def _version(record: object) -> int:
    """The version of the stored record, 0 without one."""
    version = _header(record).get("version", 0)
    return version if isinstance(version, int) else 0


def _record_id(record: object) -> object:
    """The ID of the stored record, None without one."""
    return _header(record).get("id")


def _writer(account: Account, author: object) -> dict[str, object]:
    who = "user" if author == account.user_id else "this_agent" if author == account.agent_id else "agent"
    return {"id": author, "who": who}


def show_document(account: Account, name: str) -> dict[str, Any]:
    """The document as `mission show` prints it: `status` `default` (nothing stored, version 0), `stored`, or
    `unverifiable` with `code` and without content (the codes of `rules show`)."""
    document = DOCUMENTS[name]
    record, body = read_record(account, document.kind)
    if record is None:
        nobody = {"record": None, "written_at": None, "author": None}
        return {"doc": name, "status": "default", "version": 0, **nobody, document.field: _default(name)}
    header = _header(record)
    found = {
        "doc": name,
        "status": "stored",
        "version": _version(record),
        "record": _record_id(record),
        "written_at": header.get("ts"),
        "author": _writer(account, header.get("author")),
    }
    if body is not None and valid_body(document.kind, body):
        return {**found, document.field: body[document.field]}
    code = closed_code(account, document.kind, record, body)
    hint = Resigner(account).hint(record) if code == "author_not_writer" else {}
    return {**found, "status": "unverifiable", "code": code, document.field: None, **hint}


def show(account: Account, name: str | None) -> dict[str, Any]:
    return {"documents": [show_document(account, found) for found in ([name] if name else DOCUMENTS)]}


# --- writing ---


def _invalid(reason: str, **fields: object) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason, **fields)


def _check(kind: str, body: dict[str, Any]) -> None:
    """The body fits its contract (`mission_invalid`) and one record (`mission_size`)."""
    if not valid_body(kind, body):
        raise _invalid("mission_invalid")
    try:
        size = len(body_json(body))
    except CryptoError:  # a text that is no Unicode text
        raise _invalid("mission_invalid") from None
    if size > MAX_BODY_BYTES:
        raise _invalid("mission_size", bytes=size, max_bytes=MAX_BODY_BYTES)


def parse_content(name: str, raw: str) -> Any:
    """The content of `mission set`: a text without its trailing white space, one repository per line, or the JSON list
    of instructions `mission show` prints."""
    if name == "repositories":
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if name != "instructions":
        return raw.rstrip()
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise _invalid("mission_invalid") from None


def _write(account: Account, name: str, body: dict[str, Any], guard: Guard) -> dict[str, Any]:
    """Store `body` when `guard` allows it; the answer names the version and the record the next write is based on
    (`record` None when nothing is stored and nothing was written). Both guards judge a record created again after a
    deletion (`judges_record`): `replace` checks its base again, `change` makes its edit on what is stored then."""
    new_id = uuid7()
    held: list[object] = []

    def judged(asked: Mapping[str, Any], record: object, stored: Mapping[str, Any] | None) -> dict[str, Any] | None:
        kept = guard(asked, record, stored)
        held[:] = [new_id if record is None and kept is None else _record_id(record)]
        return kept

    answer = put_record(account, DOCUMENTS[name].kind, body, judged, new_id=new_id, judges_record=True)
    return {"doc": name, **answer, "record": held[0]}


def replace(account: Account, name: str, raw: str, base: int | None, base_record: str | None) -> dict[str, Any]:
    """Replace the document when `base` is its present version and `base_record` its record; without them only when
    nothing is stored. The hub holds the same two against the stored record as it writes."""
    document = DOCUMENTS[name]
    body = {document.field: parse_content(name, raw)}
    _check(document.kind, body)

    def guard(_body: object, record: object, _stored: object) -> None:
        version, held = _version(record), _record_id(record)
        present = {"doc": name, "version": version, "record": held}
        if record is not None and (base is None or base_record is None):
            raise _invalid("mission_base_missing", **present)
        if (base or 0, base_record) != (version, held):
            raise _invalid("mission_base_stale", **present)

    return _write(account, name, body, guard)


def change(account: Account, name: str, edit: Callable[[list[Any]], list[Any]]) -> dict[str, Any]:
    """Store `edit` of the stored list; nothing is written when it changes nothing. After a write of somebody else
    meanwhile the guard runs again on that version (`put_record`)."""
    document = DOCUMENTS[name]
    body: dict[str, Any] = {}

    def guard(_body: object, record: object, stored: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if record is not None and (stored is None or not valid_body(document.kind, stored)):
            raise unverified("record_unreadable")
        before = [] if stored is None else stored[document.field]
        body[document.field] = edit(before)
        if body[document.field] == before:
            return {"stored": False, "version": _version(record)}
        _check(document.kind, body)
        return None

    return _write(account, name, body, guard)


def add_repositories(account: Account, names: list[str]) -> dict[str, Any]:
    def edit(stored: list[str]) -> list[str]:
        found = {name.lower(): name for name in [*names, *stored]}  # the stored spelling of a repository stays
        return list({name.lower(): found[name.lower()] for name in [*stored, *names]}.values())

    return change(account, "repositories", edit)


def remove_repositories(account: Account, names: list[str]) -> dict[str, Any]:
    gone = {name.lower() for name in names}
    return change(account, "repositories", lambda stored: [name for name in stored if name.lower() not in gone])


def add_instruction(account: Account, text: str, date: str | None) -> dict[str, Any]:
    """Append the instruction with its date (today in UTC by default); the same words of the same day are kept once."""
    entry = {"text": text.rstrip(), "date": date or datetime.now(UTC).date().isoformat()}
    return change(account, "instructions", lambda stored: stored if entry in stored else [*stored, entry])


# --- history ---


def _versions(account: Account, name: str, before: str | None) -> tuple[list[dict[str, Any]], str | None]:
    record, _body = read_record(account, DOCUMENTS[name].kind)
    if record is None:
        return [], None
    record_id = _header(record).get("id")
    if not isinstance(record_id, str) or not is_uuid7(record_id):
        raise unverified("response_invalid")
    if _header(record).get("kind") != DOCUMENTS[name].kind:
        raise unverified("header_invalid")
    query = {"credential": record_id, "limit": str(HISTORY_PAGE), **({"before": before} if before else {})}
    answer = account.call("GET", f"/v1/me/audit?{urlencode(query)}")
    rows, following = answer.get("rows"), answer.get("next_before")
    if not isinstance(rows, list) or not (following is None or isinstance(following, str)):
        raise unverified("response_invalid")
    found = []
    for row in rows:
        detail = row.get("detail") if isinstance(row, dict) else None
        if not isinstance(detail, dict) or row.get("action") != ACTION or row.get("target_id") != record_id:
            raise unverified("response_invalid")
        author = row.get("agent_id") or row.get("actor_id")
        entry = {"doc": name, "version": detail.get("version"), "at": row.get("at"), "author": _writer(account, author)}
        found.append(entry)
    return found, following


def history(account: Account, name: str | None, before: str | None) -> dict[str, Any]:
    """The versions of the documents, newest first within each; `next_before` names the cursor of each document that has
    older ones."""
    if before is not None and name is None:
        raise PlatformError("invalid_argument")
    versions: list[dict[str, Any]] = []
    cursors: dict[str, str] = {}
    for found in [name] if name else DOCUMENTS:
        page, following = _versions(account, found, before)
        versions += page
        if following is not None:
            cursors[found] = following
    return {"versions": versions, "next_before": cursors}


# --- commands ---


def _text(args: argparse.Namespace, context: Context) -> str:
    return context.read_stdin(MAX_STDIN, **TOO_LONG) if args.text == "-" else str(args.text)


def _content(args: argparse.Namespace, context: Context) -> str:
    if args.file is None:
        return _text(args, context)
    try:
        with open(args.file, encoding="utf-8") as handle:
            return read_whole(handle, MAX_STDIN, **TOO_LONG)
    except (OSError, ValueError):
        raise _invalid("mission_file") from None


Work = Callable[[Account, argparse.Namespace, Context], dict[str, Any]]


def _told(work: Work) -> Work:
    """`work`, whose refusal for the session of a task names its reason, so the answer's `next` says whose the mission
    is."""

    @functools.wraps(work)
    def run(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
        try:
            return work(account, args, context)
        except PlatformError as error:
            if error.fields.get("hub_error") == "forbidden" and error.detail.get("reason") == ORCHESTRATOR_ONLY:
                error.fields["reason"] = ORCHESTRATOR_ONLY
            raise

    return run


@_told
def _show(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return show(account, args.doc)


@_told
def _set(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return replace(account, args.doc, _content(args, context), args.base_version, args.base_record)


@_told
def _add_repositories(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return add_repositories(account, args.repo)


@_told
def _remove_repositories(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return remove_repositories(account, args.repo)


@_told
def _add_instruction(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return add_instruction(account, _text(args, context), args.date)


@_told
def _history(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return history(account, args.doc, args.before)


def register(tree: Tree) -> None:
    group = tree.group("mission", "the mission every orchestrator of the user shares, local and hosted")
    shown = tree.command(
        group,
        "show",
        _show,
        "the shared mission of the user's orchestrators: mission text, repositories, standing instructions and state",
        example="agent-platform mission show",
        words="auftrag mission orchestrator repositories daueranweisungen stand übergabe lesen read state handover",
        then=SET_EXAMPLE,
    )
    shown.add_argument("--doc", choices=list(DOCUMENTS), help="only this document")
    shown.add_argument("--json", action="store_true", help="accepted; the answer is always one JSON object")
    changed = tree.command(
        group,
        "set",
        _set,
        "replace one document of the shared mission, based on the version you read",
        writes=True,
        example=SET_EXAMPLE,
        words="auftrag mission festlegen ändern speichern stand übergabe set replace save write state handover",
        then="agent-platform mission show --doc state",
    )
    changed.add_argument("--doc", required=True, choices=list(DOCUMENTS))
    content = changed.add_mutually_exclusive_group(required=True)
    content.add_argument(
        "--text", help="the content, or - for stdin: a text, one repository per line, or the JSON list of instructions"
    )
    content.add_argument("--file", help="the content from this UTF-8 file")
    changed.add_argument(
        "--base-version", type=int, help="the `version` `mission show` printed; needed once the document is stored"
    )
    changed.add_argument("--base-record", help="the `record` `mission show` printed; needed with it")
    repositories = tree.group("repositories", "the repositories the orchestrators look after", parent=group)
    for name, work, purpose, words in (
        ("add", _add_repositories, "add repositories to the shared mission", "hinzufügen aufnehmen add"),
        ("remove", _remove_repositories, "remove repositories from the shared mission", "entfernen remove"),
    ):
        listed = tree.command(
            repositories,
            name,
            work,
            purpose,
            writes=True,
            example=f"agent-platform mission repositories {name} --repo example-org/example-repo",
            words=f"auftrag mission orchestrator repository liste {words}",
            then="agent-platform mission show --doc repositories",
        )
        listed.add_argument("--repo", required=True, action="append", help="owner/name (repeatable)")
    instructions = tree.group("instructions", "the user's standing instructions to the orchestrators", parent=group)
    added = tree.command(
        instructions,
        "add",
        _add_instruction,
        "add a standing instruction to the shared mission, in the user's own words",
        writes=True,
        example='agent-platform mission instructions add --text "Ask one question at a time." --date 2026-12-26',
        words="daueranweisung anweisung regel orchestrator hinzufügen wortlaut standing instruction order add",
        then="agent-platform mission show --doc instructions",
    )
    added.add_argument("--text", required=True, help="the user's own words (at most 4000 characters), or - for stdin")
    added.add_argument("--date", help="the day the user said it, YYYY-MM-DD (default: today in UTC)")
    past = tree.command(
        group,
        "history",
        _history,
        "who wrote which version of the shared mission when",
        example="agent-platform mission history --doc state",
        words="auftrag mission versionen verlauf wer wann geändert history versions audit author",
        trim="first",
    )
    past.add_argument("--doc", choices=list(DOCUMENTS), help="only this document")
    past.add_argument("--before", help="with --doc: the cursor of `next_before`, for older versions")
