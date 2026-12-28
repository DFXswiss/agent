"""The checks of a repository: `.agent/ci.json` on the base branch of a pull request (spec 16 section 18.1 step 3);
the checks run on the head's code, and the merge gate requires each of them (step 7).

```json
{"checks": [
  {"name": "lint", "kind": "light", "command": "make lint", "cpus": 4, "timeout_seconds": 1800},
  {"name": "unit", "kind": "heavy", "command": "pip install -e . && pytest", "cwd": "service", "cpus": 8}
]}
```

- `name`: 1-40 of `[a-z0-9_-]`, unique, not `ci` or `approval` (`RESERVED`); the commit status context is
  `agent/<name>`.
- `command`: 1-4096 characters, run with `bash -lc` as root in a fresh VM, in `/workspace/<cwd>` (the repository at
  the head of the pull request; `cwd` a relative path without `..`, default the root).
- `cpus` (required, owner rule of 2026-12-14): the CPU cores of the check's VM, a size of the table of the class of the
  device that runs it (`agent_runner.vm_size`, `contracts/vm/packages.json`), which also gives its RAM and disk. There
  is no default, neither here nor in the controller's configuration. The controller and the merge gate take a size of
  any class (they run on no particular device: 16 is a size of M5); the runner that starts the check refuses a size
  its class does not offer (`ci.area.cpus_in`). A check without `cpus` or with a value that is no size of any class
  makes the document invalid with the code `vm_size_invalid` (`DefinitionError.code`, its message
  `DefinitionError.message` as `vm_size` words it). During the transition (ADR-1085 D10) a check may still name a
  former size `size` (`standard`, `large`, `xlarge`) instead: it is read by the `legacy_names` of the device's class
  (on M6 xlarge is 12 cores, on M5 16; the controller hands the name to the runner, `Check.size`) and the controller
  logs a deprecation notice for it (`deprecated`, `ci.definition_deprecated`); `size` next to `cpus`, or another name,
  is `vm_size_invalid`.
- `timeout_seconds`: 60-5280 (default 3600), measured on the host. 5280 is the work time of the check's VM: 90 minutes
  from its allocation less 60 s for the output and 60 s for the deletion (ADR-1849). A value up to 21600, the maximum
  before that limit (`TIMEOUT_FORMER_MAX`), is read as 5280 (`Check.former_timeout`) and the controller logs a
  deprecation notice for it: the definition is read on the base branch, so refusing it there would also stop the pull
  request that corrects it. A larger value was never valid and makes the document invalid with a status that names the
  limit (`TIMEOUT_TOO_LONG`).
- `kind`: `light` or `heavy` (default `heavy`, the safe choice; the CI start rule of ADR-889). Light is format, lint,
  types, build and unit tests without a service, database, browser or Docker build, normally under about five
  minutes; everything else is heavy. The controller starts a head's light checks by itself while its pull request is
  not a draft or carries the label `ci`, once the head's Review 1 comment exists (ADR-902); it starts a heavy check
  only on the manual command of a person (`/agent-ci run <head sha> [<name> ...]`, `controller.COMMAND`), except on
  the head of a release pull request `staging` -> `main`, where it starts every heavy check by itself, once per head
  (ADR-1929, `controller.RELEASE_HEAVY`). The merge gate requires every light check and the
  heavy checks that ran for the head.

A rule that becomes stricter keeps reading what was valid before it, as `size` and `timeout_seconds` do: a base branch
may still hold it, and only a pull request into that branch can correct it (ADR-1849, addendum of 2026-12-27).

At most `MAX_CHECKS` checks. `parse` raises `DefinitionError(<pointer>)` for a document that does not fit; nothing runs
then and the status says so. `.github/workflows/` is never read.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from agent_runner import vm_size
from agent_runner.ci.repos import CpusInvalid, cpus_of, names_gone

PATH = ".agent/ci.json"
MAX_CHECKS = 20
MAX_BYTES = 65536
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
CWD = re.compile(r"[A-Za-z0-9._/-]{1,255}")
COMMAND_MAX = 4096
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 3600, 60, 5280
TIMEOUT_TOO_LONG = "timeout_seconds above 5280, the work time of a CI VM (ADR-1849)"
"""The reason of a definition whose check asks for more than `TIMEOUT_FORMER_MAX` (its status keeps 140 characters)."""
TIMEOUT_FORMER_MAX = 21600
"""The most a check could ask for before the addendum of 2026-12-24 to ADR-1849: read as `TIMEOUT_MAX`, with a notice
(`deprecated`)."""
RESERVED = frozenset({"ci", "approval"})
"""Names no check takes: `agent/ci` is the aggregate of a head's checks (`aggregate.CONTEXT`); `agent/approval` is the
approval gate's verdict, posted through the same App (ADR-871 section 2): a check of the pull request's code must never
report under that name."""
LIGHT, HEAVY = "light", "heavy"
KINDS = (LIGHT, HEAVY)
"""The kinds of a check (module docstring); a check without `kind` is `HEAVY` (ADR-889)."""


class DefinitionError(Exception):
    """A document that does not fit (module docstring). `str()` is what the commit status of the definition says: the
    pointer and, for a refused VM size, the code and the short reason (a status keeps 140 characters); `message` is the
    whole refusal of `vm_size` for the log."""

    def __init__(self, pointer: str, refused: CpusInvalid | None = None, reason: str | None = None) -> None:
        text = f"{PATH} invalid at {pointer or '/'}"
        if refused is not None:
            text = f"{text}: {refused.code}, {refused.reason}"
        elif reason is not None:
            text = f"{text}: {reason}"
        super().__init__(text)
        self.pointer = pointer
        self.code = None if refused is None else refused.code
        self.message = None if refused is None else refused.message


@dataclass(frozen=True)
class Check:
    name: str
    command: str
    cpus: int
    """The CPU cores of the check's VM (module docstring)."""
    timeout_seconds: int
    cwd: str = "."
    kind: str = HEAVY
    size: str | None = None
    """The former size name the check names instead of `cpus` during the transition (`deprecated`): the controller
    hands the name to the runner, which reads it by the `legacy_names` of its device's class; `cpus` is its reading in
    the class sold."""
    former_timeout: int | None = None
    """The `timeout_seconds` above `TIMEOUT_MAX` the check names, valid before that limit (`deprecated`);
    `timeout_seconds` is then `TIMEOUT_MAX`."""

    @property
    def context(self) -> str:
        """The commit status context."""
        return f"agent/{self.name}"

    @property
    def heavy(self) -> bool:
        """Only a person's manual command starts the check (ADR-889)."""
        return self.kind != LIGHT


def _cpus(data: dict[str, Any], pointer: str, vm_class: str | None) -> int:
    """The `cpus` of a check (module docstring): no default; a size of any class for `vm_class` None (the controller and
    the merge gate, which run on no particular device: the runner that starts the check refuses a size its class does
    not offer, `ci.area.cpus_in`). During the transition a former `size` alone is read by the `legacy_names` of the
    class (the class sold for None; the runner reads the name again by its own class) and `deprecated` names it; next
    to `cpus` it is refused."""
    if "size" in data:
        if "cpus" in data or not isinstance(data["size"], str):
            raise DefinitionError(f"{pointer}/size", names_gone(data["size"]))
        try:
            return vm_size.from_old_name(data["size"], vm_class or vm_size.DEFAULT_CLASS)
        except CpusInvalid as refused:
            raise DefinitionError(f"{pointer}/size", refused) from None
    try:
        return cpus_of(data.get("cpus"), vm_class)
    except CpusInvalid as refused:
        raise DefinitionError(f"{pointer}/cpus", refused) from None


def _check(data: object, pointer: str, vm_class: str | None = None) -> Check:
    if not isinstance(data, dict) or set(data) - {"name", "command", "cpus", "size", "timeout_seconds", "cwd", "kind"}:
        raise DefinitionError(pointer)
    name, command = data.get("name"), data.get("command")
    if not isinstance(name, str) or NAME.fullmatch(name) is None or name in RESERVED:
        raise DefinitionError(f"{pointer}/name")
    if not isinstance(command, str) or not 0 < len(command) <= COMMAND_MAX or "\x00" in command:
        raise DefinitionError(f"{pointer}/command")
    cpus = _cpus(data, pointer, vm_class)
    timeout = data.get("timeout_seconds", TIMEOUT_DEFAULT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < TIMEOUT_MIN:
        raise DefinitionError(f"{pointer}/timeout_seconds")
    if timeout > TIMEOUT_FORMER_MAX:
        raise DefinitionError(f"{pointer}/timeout_seconds", reason=TIMEOUT_TOO_LONG)
    cwd = data.get("cwd", ".")
    if not isinstance(cwd, str) or CWD.fullmatch(cwd) is None or cwd.startswith("/") or ".." in cwd.split("/"):
        raise DefinitionError(f"{pointer}/cwd")
    kind = data.get("kind", HEAVY)
    if kind not in KINDS:
        raise DefinitionError(f"{pointer}/kind")
    former = timeout if timeout > TIMEOUT_MAX else None
    return Check(name, command, cpus, min(timeout, TIMEOUT_MAX), cwd, str(kind), data.get("size"), former)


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


def _items(raw: bytes) -> list[Any]:
    if len(raw) > MAX_BYTES:
        raise DefinitionError("")
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise DefinitionError("") from None
    checks = data.get("checks") if isinstance(data, dict) else None
    if not isinstance(checks, list) or not 0 < len(checks) <= MAX_CHECKS:
        raise DefinitionError("/checks")
    return checks


def deprecated(checks: tuple[Check, ...]) -> tuple[str, ...]:
    """The deprecation notices of the checks (module docstring): one for each check that names a former size instead of
    `cpus`, which the runner reads by the `legacy_names` of its device's class, then one for each check that asks for a
    `timeout_seconds` above `TIMEOUT_MAX`."""
    sizes = tuple(
        f"{PATH}: check {check.name} names the former size {check.size}; size names are deprecated, name cpus"
        for check in checks
        if check.size is not None
    )
    return sizes + tuple(
        f"{PATH}: check {check.name} asks for timeout_seconds {check.former_timeout}, read as {TIMEOUT_MAX}, the work"
        " time of a CI VM (ADR-1849)"
        for check in checks
        if check.former_timeout is not None
    )


def parse(raw: bytes, vm_class: str | None = None) -> tuple[Check, ...]:
    """The checks of the document `raw` (module docstring): `cpus` a size of `vm_class`'s table, of any class for None
    - the controller (`ci.controller`) and the merge gate (`github.merge.required_checks`) read the definition so,
    because the device that runs a check is not theirs to know; a former size is read by the class (`_cpus`)."""
    checks = _items(raw)
    found = tuple(_check(item, f"/checks/{index}", vm_class) for index, item in enumerate(checks))
    for index, check in enumerate(found):
        if any(other.name == check.name for other in found[:index]):
            raise DefinitionError(f"/checks/{index}/name")
    return found
