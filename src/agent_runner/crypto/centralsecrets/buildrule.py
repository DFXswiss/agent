"""Copied from src/agent_hub/central/buildrule.py.

Build rules: the operator's root-signed rules of the image builds of branch heads (ADR-538 section 4c, step P4,
question Q3; 04-crypto.md section 4.15i).

A build rule names no secret, so it is no central secret: it is stored in clear at the hub, which schedules the builds
(rule E-88, ADR-1316 P11b), and signed by the platform root, so neither the hub nor anyone else can name what is built
or where it is pushed. A **build rule item** is one version of one rule:

- fields `{created_at, id, label, removed, rule, version}`: `id` a UUIDv7 of the rule (the same for every version),
  `label` the operator's name of it (`LABEL_RE`, one rule per label), `version` from 1, `created_at` a time of
  04-crypto.md section 1; `removed` is true exactly for the version that ends the rule (ADR-538 section 4c point 1),
  whose `rule` is null, and false for every other version, whose `rule` is
  `{task, repo, branch, app, registry, image, tag, cpus, timeout_seconds, max_bytes}` (`RULE_NAMES`; `task` the
  repository's fixed task, a UUIDv7, which the build VM belongs to and is billed to);
- `sig` = Ed25519 of the platform root over `P‖"build-rule-sig\0"‖canonical(fields)`.

`rule_refusal` is the one check of a rule's content: the operator CLI applies it before it signs, the hub before it
stores, and the central executor (the copy of this module) before it carries out a build the hub ordered for it. It
refuses a rule on a production branch or a name that may resolve to one (`BRANCH_PRODUCTION`), a channel tag `latest` or
of the form of a commit SHA (`TAG_RESERVED`), cores that are no size of the package catalogue (`SIZE_INVALID`; the
caller passes the sizes, `vm_size.ALL_SIZES` of its side) and every other field out of form (`RULE_INVALID`).
`conflict` is the check across the rules: one image and tag once, one image built from one repository only, and one
branch of a repository named once.

**Two kinds of rule** (ADR-538 section 4c, amendment of pull request #1632). A rule without the field `kind` is a
**branch rule**: it builds the repository's root `Dockerfile` at every head of its branch and moves its channel tag
`tag`, as described above; it is unchanged and stays the default. A rule with `kind` `external` is an **external
image rule**: it builds an image of a third party's source from a recipe kept in the rule's repository, pinned and
immutable. Its fields (`EXTERNAL_NAMES`) are those of a branch rule without `tag`, plus:

- `path` - the recipe directory in the repository (`PATH_RE`; it holds `Dockerfile` and `build.conf`);
- `sources` - the allowlist of the source repositories' git URLs (`SOURCE_RE`, `https` only, no credential, no query,
  at most `MAX_SOURCES`, each once): the `REPO` of `build.conf` must be one of them;
- `fail_on` - the lowest severity of a finding of the vulnerability scan that refuses the image (`SEVERITIES`; the CLI's
  default `critical`);
- `credentials` - where the executor reads the rule's credentials (`CREDENTIAL_NAMES`): `source` `socket`, the only
  source, the secrets socket of the executor's own device (`agent_runner.central.credsocket`, DFX's per-device
  mechanism: one age file per value for exactly one recipient, the attested YubiKey of that device); `app_id` and
  `token_host`, the numeric ID of the build App and the host of the registry's token service (no secret); and the
  names of the four values on that socket (`SOCKET_NAME_RE`, each different): `registry_token`, `registry_username`,
  `signing_key` (the key the image's digest is signed with) and `app_key` (the build App's private key).

An external rule's credentials are never central secrets of the hub: the hub holds no value of them, not even sealed
(the operator's credentials policy), and the executor never takes one from its
central records instead of the socket. A branch rule keeps its `registry_token` and `github_app` central secrets.

An external rule writes no channel tag: its tags are the immutable revision tags `<TAG>-<sha8>-r<REVISION>` of its
`build.conf` (`agent_runner.central.external`), never `latest` and never written again with another digest. Across the
rules, an image is built by one kind only: an external rule's image is named by no other rule, and two external rules
of one repository and branch name different recipe directories.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.crypto.encoding import P, b64u_encode, canonical
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

LABEL_SIG = b"build-rule-sig\x00"
FIELD_NAMES = frozenset({"created_at", "id", "label", "removed", "rule", "version"})
ITEM_NAMES = FIELD_NAMES | {"sig"}
LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
MAX_VERSION = 2**31 - 1
RULE_NAMES = frozenset(
    {"task", "repo", "branch", "app", "registry", "image", "tag", "cpus", "timeout_seconds", "max_bytes"}
)
TIMEOUT_DEFAULT = 3600
TIMEOUT_RANGE = (60, 5280)
"""The time limit of a build in seconds, within the bounds of a check's `timeout_seconds`: at most the work time of the
build's VM, 90 minutes from its allocation less 60 s for the output and 60 s for the deletion
(`agent_hub.sessions.run_lifetime.TIMEOUT_MAX_SECONDS`, ADR-1849); a larger one is `build_rule_invalid`, never cut."""
MAX_BYTES_DEFAULT = 8 * 1024**3
MAX_BYTES_RANGE = (1024**2, 64 * 1024**3)
"""The bound of a build's image archive in bytes."""
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9][A-Za-z0-9._-]{0,99}){0,9}$")
"""A branch of a build rule: segments of letters, digits, `.`, `_` and `-` that start with a letter or digit."""
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
"""The slug of the App a rule's tarball is read with (the name of its `github_app` central secret)."""
HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
"""The registry host of a rule (the name of its `registry_token` central secret)."""
IMAGE_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*$")
"""An image repository `<namespace>/<name>` (at most `MAX_IMAGE` characters)."""
MAX_IMAGE = 255
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
COMMIT_TAG_RE = re.compile(r"^(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})$")
"""A tag of the form of a commit SHA (SHA-1 or SHA-256): the commit tags of the builds, never a channel tag."""
RESERVED_TAGS = frozenset({"latest"})
"""Channel tags no build rule names (compared case-insensitively): production may follow `latest`."""
PRODUCTION = frozenset({"main", "master"})
"""The branches of production, never built (compared case-insensitively)."""
REF_FORMS = frozenset({"refs", "heads", "tags", "remotes"})
"""First segments of a name that resolves as a ref rather than as the plain branch name (`refs/heads/main`,
`heads/main`), never a build rule's branch (compared case-insensitively)."""
SYMBOLIC_RE = re.compile(r"^(?:[a-z]+_)*head$")
"""Symbolic refs (`HEAD`, `FETCH_HEAD`, `ORIG_HEAD`, ...; `HEAD` names the default branch, which is production), never
a build rule's branch (compared case-insensitively)."""
RULE_INVALID, BRANCH_PRODUCTION, TAG_RESERVED, SIZE_INVALID, CONFLICT = (
    "build_rule_invalid",
    "build_branch_production",
    "build_tag_reserved",
    "vm_size_invalid",
    "build_rule_conflict",
)
"""The codes of `rule_refusal` and `conflict`."""
EXTERNAL = "external"
"""The `kind` of an external image rule (module docstring); a rule without `kind` is a branch rule."""
EXTERNAL_NAMES = (RULE_NAMES - {"tag"}) | {"kind", "path", "sources", "fail_on", "credentials"}
SOCKET = "socket"
"""The one `source` of an external rule's `credentials`: the secrets socket of the executor's own device."""
SOCKET_VALUES = ("registry_token", "registry_username", "signing_key", "app_key")
"""The values an external rule reads from the socket, each by the name `credentials` gives it."""
CREDENTIAL_NAMES = frozenset({"source", "app_id", "token_host", *SOCKET_VALUES})
SOCKET_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
"""The name of a value on the secrets socket (the `NAME` of a `NAME=value` line its `serve.sh` writes)."""
MAX_APP_ID = 2**53 - 1
PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9][A-Za-z0-9._-]{0,99}){0,9}$")
"""The recipe directory of an external rule: segments that start with a letter or digit, never `..`."""
SOURCE_RE = re.compile(
    r"^https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
    r"(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,99}){2,5}$"
)
"""A source repository's git URL of an external rule: `https`, a host without port or credential, two to five path
segments that start with a letter or digit, no query and no fragment."""
MAX_SOURCES = 16
SEVERITIES = ("low", "medium", "high", "critical")
"""The severities of a scan's finding, lowest first; `fail_on` names one of them."""
FAIL_ON_DEFAULT = "critical"


def kind_of(rule: Mapping[str, Any]) -> str:
    """`external` for an external image rule, `branch` for every other rule (module docstring)."""
    return EXTERNAL if rule.get("kind") == EXTERNAL else "branch"


def _matches(value: object, *patterns: re.Pattern[str]) -> bool:
    return isinstance(value, str) and all(pattern.fullmatch(value) is not None for pattern in patterns)


def _integer_in(value: object, bounds: tuple[int, int]) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and bounds[0] <= value <= bounds[1]


def _branch_refusal(branch: object) -> str | None:
    if not _matches(branch, BRANCH_RE) or ".." in str(branch) or str(branch).endswith((".", ".lock")):
        return RULE_INVALID
    folded = str(branch).casefold()
    if folded in PRODUCTION or folded.split("/")[0] in REF_FORMS or SYMBOLIC_RE.fullmatch(folded) is not None:
        return BRANCH_PRODUCTION
    return None


def _tag_refusal(tag: object) -> str | None:
    if not _matches(tag, TAG_RE):
        return RULE_INVALID
    if str(tag).casefold() in RESERVED_TAGS or COMMIT_TAG_RE.fullmatch(str(tag)) is not None:
        return TAG_RESERVED
    return None


def _fields_fit(data: Mapping[str, Any]) -> bool:
    """The task, the repository, the image, the App's slug, the registry host and the bounds of a rule have their
    form."""
    repo, image, task = data["repo"], data["image"], data["task"]
    return (
        isinstance(task, str)
        and is_uuid7(task)
        and _matches(repo, REPO_RE)
        and str(repo).split("/")[1] not in (".", "..")
        and _matches(image, IMAGE_RE)
        and len(str(image)) <= MAX_IMAGE
        and _matches(data["app"], NAME_RE)
        and _matches(data["registry"], NAME_RE, HOST_RE)
        and _integer_in(data["timeout_seconds"], TIMEOUT_RANGE)
        and _integer_in(data["max_bytes"], MAX_BYTES_RANGE)
    )


def _credentials_fit(credentials: object) -> bool:
    """An external rule's `credentials` (module docstring): the socket of the executor's device, the App's ID, the
    token service's host and four different value names."""
    if not isinstance(credentials, Mapping) or set(credentials) != CREDENTIAL_NAMES:
        return False
    data = cast(Mapping[str, Any], credentials)
    names = [data[value] for value in SOCKET_VALUES]
    return (
        data["source"] == SOCKET
        and _integer_in(data["app_id"], (1, MAX_APP_ID))
        and _matches(data["token_host"], HOST_RE)
        and all(_matches(name, SOCKET_NAME_RE) for name in names)
        and len(set(names)) == len(names)
    )


def _external_fit(data: Mapping[str, Any]) -> bool:
    """The fields only an external rule has (module docstring): the recipe directory, the sources, the severity and
    where its credentials are read."""
    path, sources = data["path"], data["sources"]
    return (
        _matches(path, PATH_RE)
        and ".." not in str(path)
        and isinstance(sources, list)
        and 1 <= len(sources) <= MAX_SOURCES
        and all(_matches(source, SOURCE_RE) and ".." not in str(source) for source in sources)
        and len(set(sources)) == len(sources)
        and data["fail_on"] in SEVERITIES
        and _credentials_fit(data["credentials"])
    )


def rule_refusal(rule: object, sizes: Collection[int]) -> str | None:
    """The code a rule is refused with (module docstring), None for a rule that may be built; `sizes` are the cores of
    the package catalogue."""
    if not isinstance(rule, Mapping):
        return RULE_INVALID
    data = cast(Mapping[str, Any], rule)
    external = "kind" in data
    if set(data) != (EXTERNAL_NAMES if external else RULE_NAMES) or (external and data["kind"] != EXTERNAL):
        return RULE_INVALID
    found = _branch_refusal(data["branch"]) or (None if external else _tag_refusal(data["tag"]))
    if found is None and (not _fields_fit(data) or (external and not _external_fit(data))):
        found = RULE_INVALID
    cpus = data["cpus"]
    if found is None and (isinstance(cpus, bool) or not isinstance(cpus, int) or cpus not in sizes):
        found = SIZE_INVALID
    return found


def _clashes(rule: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Two rules in force that may not stand together (`conflict`)."""
    same_repo = str(other["repo"]).casefold() == str(rule["repo"]).casefold()
    same_branch = bool(same_repo and other["branch"] == rule["branch"])
    kinds = (kind_of(rule), kind_of(other))
    if other["image"] == rule["image"] and (
        not same_repo or kinds != ("branch", "branch") or other["tag"] == rule["tag"]
    ):  # one image from one repository, of one kind; a branch rule's image and tag once, an external image once
        return True
    if kinds == ("branch", "branch"):
        return same_branch
    return bool(same_branch and kinds == (EXTERNAL, EXTERNAL) and other["path"] == rule["path"])


def conflict(rule: Mapping[str, Any], others: Iterable[Mapping[str, Any]]) -> str | None:
    """`CONFLICT` when one of the other rules in force names the same image and tag, the same image from another
    repository or of another kind, the same branch of the same repository (two branch rules), or the same recipe
    directory of the same branch (two external rules; module docstring); None otherwise."""
    return CONFLICT if any(_clashes(rule, other) for other in others) else None


def check_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a build rule item in their form (the content of `rule` is `rule_refusal`'s); `header_invalid`
    otherwise."""
    if set(fields) != FIELD_NAMES:
        fail("header_invalid")
    if not _matches(fields["label"], LABEL_RE) or not _integer_in(fields["version"], (1, MAX_VERSION)):
        fail("header_invalid")
    if not isinstance(fields["id"], str) or not is_uuid7(fields["id"]) or not _matches(fields["created_at"], TIME_RE):
        fail("header_invalid")
    removed, rule = fields["removed"], fields["rule"]
    if not isinstance(removed, bool) or (rule is None) != removed:
        fail("header_invalid")
    if rule is not None and not isinstance(rule, Mapping):
        fail("header_invalid")
    return dict(fields)


def signature_text(fields: Mapping[str, Any]) -> bytes:
    return P + LABEL_SIG + canonical(check_fields(fields))


def sign(root: Ed25519PrivateKey, fields: Mapping[str, Any]) -> dict[str, Any]:
    """The root-signed item of one version of a rule (module docstring)."""
    return {**check_fields(fields), "sig": b64u_encode(ed25519_sign(root, signature_text(fields)))}


def verify(root_public: bytes, item: object) -> dict[str, Any]:
    """The checked item: its form and the root's signature (`header_invalid`, `signature_invalid`)."""
    if not isinstance(item, Mapping) or set(item) != ITEM_NAMES or not isinstance(item["sig"], str):
        fail("header_invalid")
    data = cast(Mapping[str, Any], item)
    fields = check_fields({name: data[name] for name in FIELD_NAMES})
    ed25519_verify_b64u(root_public, data["sig"], signature_text(fields))
    return dict(data)
