"""The checks of a repository as the hub's CI controller runs them: `.agent/ci.json` of a base branch (spec 16 section
18.1 step 3). Which document fits says the merge gate's own reading (`automerge.rules.gate.definition_of`), so the
controller never runs a check the gate does not know. Only the light checks of the document count here: no heavy check
runs in the CI, by itself or on an order (the owner's decision of 2026-12-30)."""

from __future__ import annotations

import base64
import binascii
import json
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from threading import Lock
from typing import Any

from agent_hub import vm_size
from agent_hub.automerge.rules import gate
from agent_hub.dfx_app import ci_checks
from agent_hub.measuring.writer import Access, NotWritten

ROLE, OPERATION = "reader", "measuring.source"
"""The provider's operation that reads one file, the download link of a commit or the merge base of a head
(`mergebase`), and nothing else."""
KEPT = 200
"""The most definitions this process keeps, one per commit of a base branch."""


@dataclass(frozen=True)
class Check:
    name: str
    command: str
    cwd: str
    cpus: int
    timeout_seconds: int


@dataclass(frozen=True)
class Definition:
    """`digest` stands in front of every status written under this definition, as the merge gate reads it. `checks` are
    its light checks. `invalid` says why the document does not fit; then there are none."""

    digest: str
    checks: tuple[Check, ...] = ()
    invalid: str | None = None

    def named(self, name: str) -> Check | None:
        return next((check for check in self.checks if check.name == name), None)


def _check(data: Mapping[str, Any]) -> Check:
    size = data.get("size")
    return Check(
        name=str(data["name"]),
        command=str(data["command"]),
        cwd=str(data.get("cwd", ".")),
        cpus=int(data["cpus"]) if size is None else vm_size.OLD_NAMES[str(size)],
        timeout_seconds=min(int(data.get("timeout_seconds", gate.TIMEOUT_DEFAULT)), gate.TIMEOUT_MAX),
    )


def parse(raw: bytes) -> Definition:
    digest = gate.version_of(raw)
    try:
        gate.definition_of(raw)
    except gate.DefinitionError as error:
        return Definition(digest, invalid=f"{gate.PATH} invalid at /{error}")
    light = [item for item in json.loads(raw)["checks"] if item.get("kind", gate.HEAVY) == gate.LIGHT]
    if any(f"agent/{item['name']}" in ci_checks.OTHERS for item in light):
        return Definition(digest, invalid=f"{gate.PATH} invalid at /name")  # another writer of the hub reports it
    return Definition(digest, tuple(_check(item) for item in light))


class Definitions(Access):
    """The definitions by repository and commit of the base; a commit never changes, so each is read once."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._kept: OrderedDict[tuple[str, str], Definition | None] = OrderedDict()
        self._lock = Lock()

    def at(self, org: str, repo: str, commit: str) -> Definition | None:
        """None for a base without the file; `NotWritten` or `DfxAppError` when GitHub does not answer."""
        with self._lock:
            if (repo, commit) in self._kept:
                return self._kept[repo, commit]
        found = self._read(org, repo, commit)
        with self._lock:
            self._kept[repo, commit] = found
            while len(self._kept) > KEPT:
                self._kept.popitem(last=False)
        return found

    def _read(self, org: str, repo: str, commit: str) -> Definition | None:
        client = self.client(org, repo, ROLE, OPERATION)
        answer = client.request("GET", f"/repos/{repo}/contents/{gate.PATH}", params={"ref": commit})
        if answer.status == 404:
            return None
        if answer.status != 200 or not isinstance(answer.data, dict):
            raise NotWritten(f"definition_http_{answer.status}")
        try:
            return parse(base64.b64decode(answer.data["content"]))
        except (KeyError, TypeError, binascii.Error) as error:
            raise NotWritten("definition_unreadable") from error


READER: list[Any] = [Definitions()]
"""The job's reader (tests set a double)."""
