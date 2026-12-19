"""The versioned identity of the one GitHub App of DFX Agent and its operations (ADR-1759 sections 1 and 3).

`dfx_app.json` next to this module is the only place that names the App the hub acts as for DFX: its ID (6080269),
slug (`dfx-agent`) and owner, the account its installation must belong to, the names of the approval check that only
the approval role may write (`approval_names`, ADR-871), the one public origin of the production hub that alone may
hold real DFX access (`production_origin`, ADR-1759 section 0: DEV, STG and every local hub never do), and every
operation the hub may mint a token for with its role and its exact permissions. No setting of the environment names or
widens any of it; the environment holds only the installation's ID and where the hub's own key comes from
(`agent_hub.config`, `AGENT_HUB_DFX_APP_*`).

`load` refuses every form error and every breach of the least-privilege rules (`IdentityInvalid`):

- a permission outside `PERMISSIONS` (no administration, members, secrets, variables or organization permission ever),
  a level other than `read` or `write`, and an operation without `metadata: read`;
- a reader that writes;
- `checks: write` outside the role `approval`: no writer or coordinator can create the check run `agent/approval`
  (approval forgery, ADR-871);
- a writer that writes more than `WRITER_WRITES` (contents, pull requests and, for a merge that changes workflows,
  workflows), and a writer operation that is not `protected` or a protected operation of another role: every ref
  update of the hub is a merge of the merge executor, which pins the head itself; a client of the provider carries its
  own authorization (`provider.Authorization`), and the executor's writer, which takes a token of exactly its scope
  instead (`tokens.HubTokens`, ADR-1759 section 4), sends the pinned head as GitHub's expected head SHA;
- a `production_origin` that is not one `https://` origin without path.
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
SCHEMA = "dfx-app/v1"
MAX_FILE_BYTES = 64 * 1024
ROLES = ("reader", "writer", "coordinator", "approval")
LEVELS = {"read": 1, "write": 2}
PERMISSIONS = frozenset(
    {"metadata", "contents", "pull_requests", "checks", "statuses", "actions", "workflows", "issues"}
)
"""The repository permissions an operation may ask for; every other one (administration, members, secrets, variables,
environments, hooks and every organization permission) is refused."""
WRITER_WRITES = frozenset({"contents", "pull_requests", "workflows"})
APPROVAL_ONLY = "checks"
"""The permission whose `write` only the role `approval` holds (approval forgery, module docstring)."""
_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:[._][a-z0-9]+)*")
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,33}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_CHECK_RE = re.compile(r"[ -~]{1,100}")
_ORIGIN_RE = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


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
    """The App, the installation's account, the approval names and the operations of `dfx_app.json`."""

    app_id: int
    slug: str
    owner: str
    account: str
    approval_names: frozenset[str]
    operations: Mapping[str, Operation]
    production_origin: str = ""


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
    if APPROVAL_ONLY in writes and role != "approval":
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
        frozenset({"schema", "app", "installation_account", "production_origin", "approval_names", "operations"}),
    )
    if top["schema"] != SCHEMA:
        raise IdentityInvalid(f"schema must be {SCHEMA}")
    app = _keys(top["app"], "app", frozenset({"id", "slug", "owner"}))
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
        owner=_text(app["owner"], "app.owner", _LOGIN_RE),
        account=_text(top["installation_account"], "installation_account", _LOGIN_RE),
        approval_names=frozenset(_text(name, "approval_names", _CHECK_RE) for name in names),
        operations=MappingProxyType({name: _operation(name, value) for name, value in sorted(operations.items())}),
        production_origin=_text(top["production_origin"], "production_origin", _ORIGIN_RE),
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
