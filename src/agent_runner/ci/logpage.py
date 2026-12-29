"""Opening one page of a CI log a device sealed for a reader (ADR-889, amendment of 2026-12-29; `ci.logreads` seals it).

Used by the session's device (`queries.cilog`) and by the agent tool (`agent_platform.cilog`), which hold the key and
the verified log of the organization themselves. A page is used only when every check holds, else `Unverified`:

1. the header is an event header (E1, E2) of the kind `ci.log` and names this organization, workgroup, task and read, so
   the log of another task never shows as this one's;
2. its author was at the header's `lh`, and is now, a device assigned to the workgroup and no platform device whose
   certification ended (`excluded`): only such a device runs its checks;
3. the signature verifies under that device's key and the ciphertext opens with the workgroup key of the header's epoch;
4. the body is a page of the asked job at the asked offset (`contracts/changes/CI-LOG.md`).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, cast

from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import check_header, open_event

KIND = "ci.log"
KEYS = frozenset({"job_id", "offset", "next_offset", "size", "missing", "text"})
TEXT_MAX = 40 * 1024
"""The most bytes of text a page holds (`ci.logs.PAGE_BYTES`)."""


class Unverified(Exception):
    """The answer is no page this reader may use."""


def header_of(sealed: Any, *, org: str, wg: str, task: str, read: str) -> dict[str, object]:
    """Step 1 (module docstring)."""
    try:
        header = check_header(sealed.get("header") if isinstance(sealed, Mapping) else None)
    except CryptoError:
        raise Unverified from None
    expected = {"org": org, "scope": "wg", "scope_id": wg, "wg": wg, "task": task, "kind": KIND, "ref": read}
    if any(header[name] != value for name, value in expected.items()):
        raise Unverified
    return header


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _fits(body: object, job: str, offset: int) -> bool:
    if not isinstance(body, dict) or set(body) != KEYS or body["job_id"] != job:
        return False
    at, following, size, text = body["offset"], body["next_offset"], body["size"], body["text"]
    return (
        all(_count(value) for value in (at, size, body["missing"]))
        and isinstance(text, str)
        and len(text.encode("utf-8")) <= TEXT_MAX
        # the page starts at the asked byte, at the next character after it, or at the end of a shorter log
        and (offset <= at <= offset + 3 or at == size < offset)
        and (following is None or (_count(following) and at < following < size))
    )


def open_page(
    log: Any,
    key: bytes | None,
    sealed: Any,
    header: Mapping[str, object],
    *,
    excluded: Collection[str],
    job: str,
    offset: int,
) -> dict[str, Any]:
    """Steps 2 to 4 (module docstring) with the reader's verified `log` (its head at or above the header's `lh`) and
    its workgroup `key` of the header's epoch."""
    lh, author, wg = cast(int, header["lh"]), str(header["author"]), str(header["scope_id"])
    if key is None or log is None or lh > log.head.seq or author in excluded:
        raise Unverified
    at = log.state_at(lh)
    if not at.assigned(author, wg) or not log.state.assigned(author, wg):
        raise Unverified
    try:
        body = parse_json(open_event(key, cast(Mapping[str, Any], sealed), b64u_decode(at.member(author).sig)))
    except (CryptoError, KeyError, TypeError, ValueError):
        raise Unverified from None
    if not _fits(body, job, offset):
        raise Unverified
    return cast(dict[str, Any], body)
