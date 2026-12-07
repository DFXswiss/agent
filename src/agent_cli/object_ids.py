"""Git object ids of SHA-1 and SHA-256 repositories.

A repository created with ``git init --object-format=sha256`` names every
commit, tree and blob with 64 lower-case hex digits; a SHA-1 repository with
40. GitHub answers both forms. A full object id is exactly one of the two
lengths: 41 to 63 digits are no object id.

- ``FULL``: the pattern of a full lower-case object id (no anchors), with the
  64-digit form first, so a search finds a whole 64-digit id and never only its
  first 40 digits.
- ``FULL_RE``: exactly a full lower-case object id.
- ``FULL_ANY_CASE_RE``: exactly a full object id in either case (callers
  normalise it to lower case).
- ``SHORT_RE``: an abbreviated or full lower-case id of 7 to 64 digits.
- ``find_full(text)``: every full lower-case object id in ``text``, in order.
- ``blob_id(data, like)``: the blob id of ``data`` in the object format of the
  id ``like`` (SHA-256 for 64 digits, else SHA-1).
"""

from __future__ import annotations

import hashlib
import re

SHA1_HEX = 40
SHA256_HEX = 64
FULL = r"(?:[0-9a-f]{64}|[0-9a-f]{40})"
FULL_RE = re.compile(rf"^{FULL}$")
FULL_ANY_CASE_RE = re.compile(r"^(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{40})$")
SHORT_RE = re.compile(r"^[0-9a-f]{7,64}$")
_FIND_RE = re.compile(FULL)


def find_full(text: str) -> list[str]:
    """Every full lower-case object id in ``text`` (module docstring)."""
    return _FIND_RE.findall(text)


def blob_id(data: bytes, like: str) -> str:
    """The git blob id of ``data`` in the object format of the id ``like``."""
    header = b"blob " + str(len(data)).encode("ascii") + b"\0"
    if len(like) == SHA256_HEX:
        return hashlib.sha256(header + data).hexdigest()
    return hashlib.sha1(header + data).hexdigest()
