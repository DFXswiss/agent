"""The checks of a repository: `.agent/ci.json` on the base branch of a pull request (spec 16 section 18.1 step 3);
the checks run on the head's code, and the merge gate requires each of them (step 7).

```json
{"checks": [
  {"name": "lint", "kind": "light", "command": "make lint", "size": "standard", "timeout_seconds": 1800},
  {"name": "unit", "kind": "heavy", "command": "pip install -e . && pytest", "cwd": "service", "timeout_seconds": 3600}
]}
```

- `name`: 1-40 of `[a-z0-9_-]`, unique, not `ci` or `approval` (`RESERVED`); the commit status context is
  `agent/<name>`.
- `command`: 1-4096 characters, run with `bash -lc` as root in a fresh VM, in `/workspace/<cwd>` (the repository at
  the head of the pull request; `cwd` a relative path without `..`, default the root).
- `size`: `standard`, `large` or `xlarge` (default: the repository's size of the configuration).
- `timeout_seconds`: 60-21600 (default 3600), measured on the host.
- `kind`: `light` or `heavy` (default `heavy`, the safe choice; the CI start rule of ADR-889). Light is format, lint,
  types, build and unit tests without a service, database, browser or Docker build, normally under about five
  minutes; everything else is heavy. The controller starts a head's light checks by itself while its pull request is
  not a draft or carries the label `ci`, once the head's Review 1 comment exists (ADR-902); it never starts a heavy
  check by itself - only the manual command of a person
  (`/agent-ci run <head sha> [<name> ...]`, `controller.COMMAND`). The merge gate requires every light check and the
  heavy checks that ran for the head.

At most `MAX_CHECKS` checks. `parse` raises `DefinitionError(<pointer>)` for a document that does not fit; nothing runs
then and the status says so. `.github/workflows/` is never read.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from agent_runner.ci.repos import SIZES

PATH = ".agent/ci.json"
MAX_CHECKS = 20
MAX_BYTES = 65536
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
CWD = re.compile(r"[A-Za-z0-9._/-]{1,255}")
COMMAND_MAX = 4096
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 3600, 60, 21600
RESERVED = frozenset({"ci", "approval"})
"""Names no check takes: `agent/ci` is the aggregate of a head's checks (`aggregate.CONTEXT`); `agent/approval` is the
approval gate's verdict, posted through the same App (ADR-871 section 2): a check of the pull request's code must never
report under that name."""
LIGHT, HEAVY = "light", "heavy"
KINDS = (LIGHT, HEAVY)
"""The kinds of a check (module docstring); a check without `kind` is `HEAVY` (ADR-889)."""


class DefinitionError(Exception):
    def __init__(self, pointer: str) -> None:
        super().__init__(f"{PATH} invalid at {pointer or '/'}")
        self.pointer = pointer


@dataclass(frozen=True)
class Check:
    name: str
    command: str
    size: str
    timeout_seconds: int
    cwd: str = "."
    kind: str = HEAVY

    @property
    def context(self) -> str:
        """The commit status context."""
        return f"agent/{self.name}"

    @property
    def heavy(self) -> bool:
        """Only a person's manual command starts the check (ADR-889)."""
        return self.kind != LIGHT


def _check(data: object, pointer: str, default_size: str) -> Check:
    if not isinstance(data, dict) or set(data) - {"name", "command", "size", "timeout_seconds", "cwd", "kind"}:
        raise DefinitionError(pointer)
    name, command = data.get("name"), data.get("command")
    if not isinstance(name, str) or NAME.fullmatch(name) is None or name in RESERVED:
        raise DefinitionError(f"{pointer}/name")
    if not isinstance(command, str) or not 0 < len(command) <= COMMAND_MAX or "\x00" in command:
        raise DefinitionError(f"{pointer}/command")
    size = data.get("size", default_size)
    if size not in SIZES:
        raise DefinitionError(f"{pointer}/size")
    timeout = data.get("timeout_seconds", TIMEOUT_DEFAULT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not TIMEOUT_MIN <= timeout <= TIMEOUT_MAX:
        raise DefinitionError(f"{pointer}/timeout_seconds")
    cwd = data.get("cwd", ".")
    if not isinstance(cwd, str) or CWD.fullmatch(cwd) is None or cwd.startswith("/") or ".." in cwd.split("/"):
        raise DefinitionError(f"{pointer}/cwd")
    kind = data.get("kind", HEAVY)
    if kind not in KINDS:
        raise DefinitionError(f"{pointer}/kind")
    return Check(name, command, str(size), timeout, cwd, str(kind))


def version_of(raw: bytes | None) -> str:
    """A short digest of a definition document (None: the base has none). The controller puts it into the key of each
    check and in front of each check's status description (`stamped`); the merge gate counts a status only with the
    digest of the definition it reads on the base (spec 16 section 18.1 steps 6 and 7)."""
    return hashlib.sha256(raw or b"").hexdigest()[:12]


def stamped(version: str, description: str) -> str:
    """A status description of a check, or of `agent/ci`, under the definition of `version`."""
    return f"[{version}] {description}"


STAMP = re.compile(r"\[([0-9a-f]{12})\] ")


def version_in(description: str) -> str | None:
    """The digest in front of a status description (`stamped`), None without one."""
    found = STAMP.match(description)
    return None if found is None else found.group(1)


def parse(raw: bytes, default_size: str = "standard") -> tuple[Check, ...]:
    """The checks of the document `raw` (module docstring)."""
    if len(raw) > MAX_BYTES:
        raise DefinitionError("")
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise DefinitionError("") from None
    checks = data.get("checks") if isinstance(data, dict) else None
    if not isinstance(checks, list) or not 0 < len(checks) <= MAX_CHECKS:
        raise DefinitionError("/checks")
    found = tuple(_check(item, f"/checks/{index}", default_size) for index, item in enumerate(checks))
    for index, check in enumerate(found):
        if any(other.name == check.name for other in found[:index]):
            raise DefinitionError(f"/checks/{index}/name")
    return found
