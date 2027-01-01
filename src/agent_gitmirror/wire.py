"""The body of `POST git-upload-pack`: one request of Git's protocol version 2, read strictly before `git` sees it.

`wants(body)` accepts `command=fetch` alone and returns the wanted SHAs. `ls-refs` is refused like every other command:
refs are resolved at GitHub, so a stale mirror can lack a commit and never name a wrong one. Every argument must be one
of those a fetch by SHA needs (`ARGUMENTS`); a wanted ref, a sparse filter or anything unknown is refused as well.
"""

from __future__ import annotations

import re

LONGEST = 65520
"""The longest pkt-line Git sends."""
WANTS = 64
"""The most commits one request may want."""
FLUSH, DELIM = 0, 1
HEX4 = re.compile(rb"[0-9a-f]{4}")
OID = r"(?:[0-9a-f]{64}|[0-9a-f]{40})"
CAPABILITIES = re.compile(r"command=fetch|agent=[!-~]{1,200}|object-format=(?:sha1|sha256)")
WANT = re.compile(rf"want ({OID})")
ARGUMENTS = re.compile(
    rf"(?:want|have|shallow) {OID}"
    r"|done|thin-pack|no-progress|include-tag|ofs-delta|deepen-relative"
    r"|deepen [1-9][0-9]{0,8}"
    r"|filter (?:blob:none|blob:limit=[0-9]{1,12}[kmg]?|tree:[0-9]{1,9})"
)


class RequestInvalid(Exception):
    """The body is no fetch request the mirror serves."""


def wants(body: bytes) -> list[str]:
    """The SHAs the fetch request `body` wants, each once, in their order (module docstring)."""
    capabilities, arguments = _sections(body)
    if any(CAPABILITIES.fullmatch(line) is None for line in capabilities) or capabilities.count("command=fetch") != 1:
        raise RequestInvalid("command")
    if any(ARGUMENTS.fullmatch(line) is None for line in arguments):
        raise RequestInvalid("argument")
    found = list(dict.fromkeys(match.group(1) for match in map(WANT.fullmatch, arguments) if match is not None))
    if not 1 <= len(found) <= WANTS:
        raise RequestInvalid("wants")
    formats = {"sha1" if len(sha) == 40 else "sha256" for sha in found}
    # without the capability the format is SHA-1, as git reads such a request
    named = {line.partition("=")[2] for line in capabilities if line.startswith("object-format=")} or {"sha1"}
    if formats != named:
        raise RequestInvalid("object format")
    return found


def _sections(body: bytes) -> tuple[list[str], list[str]]:
    """The lines before and after the delimiter; exactly one flush packet ends the request."""
    before: list[str] = []
    after: list[str] = []
    lines, at = before, 0
    while True:
        head = body[at : at + 4]
        if HEX4.fullmatch(head) is None:
            raise RequestInvalid("length")
        length = int(head, 16)
        if length == FLUSH:
            if at + 4 != len(body) or lines is before:
                raise RequestInvalid("end")
            return before, after
        if length == DELIM and lines is before:
            lines, at = after, at + 4
            continue
        if not 4 < length <= LONGEST or at + length > len(body):
            raise RequestInvalid("length")
        try:
            lines.append(body[at + 4 : at + length].removesuffix(b"\n").decode("ascii"))
        except UnicodeDecodeError:
            raise RequestInvalid("text") from None
        at += length
