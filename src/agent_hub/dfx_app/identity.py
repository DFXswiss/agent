"""The versioned identity of the one GitHub App of DFX Agent and its operations (ADR-1759 sections 1 and 3).

`dfx_app.json` next to this module names the App the hub acts as: its ID (6080269) and slug (`dfx-agent`), the names
of the approval check that only the approval role may write (`approval_names`, ADR-871), and every operation the hub
may mint a token for with its role and its exact permissions (the least-privilege catalogue). It names no
organization, account, repository or host: which organization the App acts for and which repositories it reaches are
never decisions of this file (ADR-1759 section 1, the owner's rule of 2026-12-19) - the organization's company record
that holds the App (`binding`) and the installation's selection of repositories on GitHub decide them. No setting of
the environment widens an operation; the environment holds only the organization's ID, the installation's ID and where
the hub's own key comes from (`agent_hub.config`, `AGENT_HUB_DFX_APP_*`).

`load` refuses every form error and every breach of the least-privilege rules (`IdentityInvalid`):

- a permission outside `PERMISSIONS` (no members, secrets, variables or organization permission ever), a level other
  than `read` or `write`, and an operation without `metadata: read`;
- `administration` outside the one operation `actions.settings` (`SETTINGS`) of the role `reader`, which holds it at read
  and nothing else (`SETTINGS_PERMISSIONS`) and sends no GraphQL: it reads whether GitHub Actions is on in a repository
  and the provider sends it nowhere else (`provider.READS`; ADR-1759 section 3, amended on 2027-01-02);
- a reader that writes;
- `checks: write` outside the role `approval`, but for the two operations `run.display` (`DISPLAY`) and `ci.checks`
  (`CI_CHECKS`) of the role `coordinator`, which hold nothing else (`DISPLAY_PERMISSIONS`) and send no GraphQL: no other
  operation can create a check run at all, and these never `agent/approval` (approval forgery, ADR-871). The provider
  sends for `run.display` only the bodies `agent_hub.dfx_app.display.refusal` lets through, so no name read as a verdict
  (ADR-3794), and for `ci.checks` only those of `agent_hub.dfx_app.ci_checks.refusal`, so no name but `agent/ci` and
  `agent/<check>` of the CI controller (ADR-4550);
- a writer that writes more than `WRITER_WRITES` (contents, pull requests and, for a merge that changes workflows,
  workflows), and a writer operation that is not `protected` or a protected operation of another role: every ref
  update of the hub is a merge of the merge executor, which pins the head itself; a client of the provider carries its
  own authorization (`provider.Authorization`), and the executor's writer, which takes a token of exactly its scope
  instead (`tokens.HubTokens`, ADR-1759 section 4), sends the pinned head as GitHub's expected head SHA;
- any key beyond these: an owner, an account, a repository list or an origin is never part of the file.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

PATH = Path(__file__).with_name("dfx_app.json")
SCHEMA = "dfx-app/v2"
MAX_FILE_BYTES = 64 * 1024
ROLES = ("reader", "writer", "coordinator", "approval")
LEVELS = {"read": 1, "write": 2}
PERMISSIONS = frozenset(
    {"metadata", "contents", "pull_requests", "checks", "statuses", "actions", "workflows", "issues", "administration"}
)
"""The repository permissions an operation may ask for; every other one (members, secrets, variables, environments, hooks
and every organization permission) is refused, and `administration` for every operation but `SETTINGS`."""
ADMINISTRATION = "administration"
SETTINGS = "actions.settings"
"""The one operation that holds `administration`, at read: whether GitHub Actions is on in a repository."""
SETTINGS_PERMISSIONS: Mapping[str, str] = MappingProxyType({"administration": "read", "metadata": "read"})
WRITER_WRITES = frozenset({"contents", "pull_requests", "workflows"})
APPROVAL_ONLY = "checks"
"""The permission whose `write` only the role `approval` and the operations `CHECK_WRITERS` hold (module docstring)."""
DISPLAY = "run.display"
"""The one operation that writes the check runs that only show a run on the page of a pull request (ADR-3794)."""
CI_CHECKS = "ci.checks"
"""The one operation that writes the check runs of the hub's CI controller (ADR-4550)."""
CHECK_WRITERS: Mapping[str, str] = MappingProxyType({DISPLAY: "ADR-3794", CI_CHECKS: "ADR-4550"})
"""The operations of the role `coordinator` that write check runs, each with the decision that allows it."""
DISPLAY_PERMISSIONS: Mapping[str, str] = MappingProxyType({"checks": "write", "metadata": "read"})
_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:[._][a-z0-9]+)*")
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,33}")
_CHECK_RE = re.compile(r"[ -~]{1,100}")


class IdentityInvalid(ValueError):
    """`dfx_app.json` is out of form or breaks a least-privilege rule; the message names the place and the rule."""


@dataclass(frozen=True)
class Operation:
    """One operation the hub may mint a token for: its role, its exact permissions, whether it may send GraphQL and
    whether it is a protected ref update that needs an `Authorization`."""

    name: str
    role: str
    permissions: Mapping[str, str]
    graphql: bool = False
    protected: bool = False


@dataclass(frozen=True)
class Identity:
    """The App, the approval names and the operations of `dfx_app.json`."""

    app_id: int
    slug: str
    approval_names: frozenset[str]
    operations: Mapping[str, Operation]


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise IdentityInvalid(f"the key {key!r} is repeated")
        found[key] = value
    return found


def _keys(
    value: object, where: str, required: frozenset[str], optional: frozenset[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(value, dict) or not required <= set(value) <= required | optional:
        raise IdentityInvalid(f"{where} must be an object with the keys {', '.join(sorted(required | optional))}")
    return value


def _text(value: object, where: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise IdentityInvalid(f"{where} has the wrong form")
    return value


def _permissions(value: object, where: str) -> Mapping[str, str]:
    if not isinstance(value, dict) or not value:
        raise IdentityInvalid(f"{where}.permissions must be a non-empty object")
    for name, level in value.items():
        if name not in PERMISSIONS:
            raise IdentityInvalid(f"{where}.permissions names {name!r}, which no operation may hold")
        if level not in LEVELS:
            raise IdentityInvalid(f"{where}.permissions.{name} must be read or write")
    if value.get("metadata") != "read":
        raise IdentityInvalid(f"{where}.permissions must hold metadata: read")
    return MappingProxyType(dict(sorted(value.items())))


def _operation(name: str, value: object) -> Operation:
    where = f"operations.{name}"
    if _NAME_RE.fullmatch(name) is None:
        raise IdentityInvalid(f"{where}: the name has the wrong form")
    found = _keys(value, where, frozenset({"role", "permissions"}), frozenset({"graphql", "protected"}))
    role = found["role"]
    if role not in ROLES:
        raise IdentityInvalid(f"{where}.role must be one of {', '.join(ROLES)}")
    for flag in ("graphql", "protected"):
        if flag in found and not isinstance(found[flag], bool):
            raise IdentityInvalid(f"{where}.{flag} must be true or false")
    permissions = _permissions(found["permissions"], where)
    writes = frozenset(key for key, level in permissions.items() if level == "write")
    protected = bool(found.get("protected", False))
    if role == "reader" and writes:
        raise IdentityInvalid(f"{where}: a reader never writes")
    settings = role == "reader" and not found.get("graphql", False) and permissions == SETTINGS_PERMISSIONS
    if (name == SETTINGS or ADMINISTRATION in permissions) and not (name == SETTINGS and settings):
        raise IdentityInvalid(f"{where}: only the reader's {SETTINGS} holds administration, at read and alone")
    decision = CHECK_WRITERS.get(name)
    alone = role == "coordinator" and not found.get("graphql", False) and permissions == DISPLAY_PERMISSIONS
    if decision is not None and not alone:
        raise IdentityInvalid(f"{where}: it is a coordinator's, writes checks and holds nothing else ({decision})")
    if APPROVAL_ONLY in writes and role != "approval" and decision is None:
        raise IdentityInvalid(f"{where}: only the role approval writes checks (approval forgery, ADR-871)")
    if role == "writer" and not writes <= WRITER_WRITES:
        raise IdentityInvalid(f"{where}: a writer writes only {', '.join(sorted(WRITER_WRITES))}")
    if (role == "writer") != protected:
        raise IdentityInvalid(f"{where}: every writer operation and only a writer operation is protected")
    return Operation(name, role, permissions, bool(found.get("graphql", False)), protected)


def parse(document: object) -> Identity:
    """Validate a decoded `dfx_app.json` (module docstring)."""
    top = _keys(
        document,
        "the file",
        frozenset({"schema", "app", "approval_names", "operations"}),
    )
    if top["schema"] != SCHEMA:
        raise IdentityInvalid(f"schema must be {SCHEMA}")
    app = _keys(top["app"], "app", frozenset({"id", "slug"}))
    if type(app["id"]) is not int or app["id"] <= 0:
        raise IdentityInvalid("app.id must be a positive integer")
    names = top["approval_names"]
    if not isinstance(names, list) or not names:
        raise IdentityInvalid("approval_names must be a non-empty list")
    operations = top["operations"]
    if not isinstance(operations, dict) or not operations:
        raise IdentityInvalid("operations must be a non-empty object")
    return Identity(
        app_id=app["id"],
        slug=_text(app["slug"], "app.slug", _SLUG_RE),
        approval_names=frozenset(_text(name, "approval_names", _CHECK_RE) for name in names),
        operations=MappingProxyType({name: _operation(name, value) for name, value in sorted(operations.items())}),
    )


def load(path: Path = PATH) -> Identity:
    """Read and validate the file (strict JSON: no repeated key, at most 64 KiB)."""
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise IdentityInvalid("the file is larger than 64 KiB")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise IdentityInvalid("the file is no UTF-8 JSON") from None
    return parse(document)
