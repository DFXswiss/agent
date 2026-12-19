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
  repository's fixed task, a UUIDv7, which the build VM belongs to and is billed to), optionally with the fields of
  `OPTIONAL_NAMES` (ADR-865 amendment of 2026-12-18): `context`, the build context directory in the repository
  (absent: the repository's root); `dockerfile`, the Dockerfile's path in the context (absent: `Dockerfile`);
  `version_file` with `version_key`, both or neither, a `KEY=value` file in the context whose key names a version tag
  (`version_tag`); `paths`, repository paths: a head that provably changed no file under them since the commit the
  channel tag names is left unbuilt while that image has the rule's build inputs, every other head is judged as
  without the filter. A rule without them builds exactly as before;
- `sig` = Ed25519 of the platform root over `P‖"build-rule-sig\0"‖canonical(fields)`.

`rule_refusal` is the one check of a rule's content: the operator CLI applies it before it signs, the hub before it
stores, and the central executor (the copy of this module) before it carries out a build the hub ordered for it. It
refuses a rule on a production branch or a name that may resolve to one (`BRANCH_PRODUCTION`), a channel tag `latest` or
of the form of a commit SHA (`TAG_RESERVED`), cores that are no size of the package catalogue (`SIZE_INVALID`; the
caller passes the sizes, `vm_size.ALL_SIZES` of its side) and every other field out of form (`RULE_INVALID`), also a
path of an optional field that is absolute, has an empty, `.` or `..` segment, a segment that starts with `-` or
another character than letters, digits, `.`, `_` and `-` (`path_fits`), so no path leaves the repository or reads as
an option.
`conflict` is the check across the rules: one image and tag once, one image built from one repository only, and one
branch of a repository named once.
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
OPTIONAL_NAMES = frozenset({"context", "dockerfile", "version_file", "version_key", "paths"})
"""The optional fields of a rule (module docstring); a rule without them builds as before."""
SEGMENT_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]{0,99}$")
"""One segment of a path of an optional field, never starting with `-` (a command would read it as an option); `.`
and `..` are refused apart (`path_fits`)."""
MAX_SEGMENTS = 16
MAX_PATH = 255
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
"""The key of a rule's `version_key`."""
MAX_PATHS = 32
"""The most entries of a rule's `paths`."""
TIMEOUT_DEFAULT = 3600
TIMEOUT_RANGE = (60, 21600)
"""The time limit of a build in seconds, within the bounds of a check's `timeout_seconds`."""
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


def path_fits(value: object) -> bool:
    """A relative path inside the repository: at most `MAX_SEGMENTS` segments of `SEGMENT_RE` joined by `/`, none of
    them `.` or `..`, at most `MAX_PATH` characters; so no absolute path, no empty segment (a leading, trailing or
    double `/`), no backslash and no escape from the repository."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_PATH:
        return False
    segments = value.split("/")
    return len(segments) <= MAX_SEGMENTS and all(
        SEGMENT_RE.fullmatch(segment) is not None and segment not in (".", "..") for segment in segments
    )


def _options_fit(data: Mapping[str, Any]) -> bool:
    """The optional fields a rule names have their form (module docstring)."""
    for name in ("context", "dockerfile", "version_file"):
        if name in data and not path_fits(data[name]):
            return False
    if ("version_file" in data) != ("version_key" in data):
        return False
    if "version_key" in data and not _matches(data["version_key"], KEY_RE):
        return False
    if "paths" in data:
        paths = data["paths"]
        if not isinstance(paths, list) or not 0 < len(paths) <= MAX_PATHS or len(set(map(str, paths))) != len(paths):
            return False
        if not all(path_fits(path) for path in paths):
            return False
    return True


def version_tag(text: str, key: str) -> str | None:
    """The version tag a rule's `version_file` names under `version_key` (module docstring): the file holds lines
    `KEY=value` (blank lines and lines starting with `#` are skipped); the key must stand on exactly one line with a
    value, which is taken as written (no quotes, no expansion), and of a value of the form of an image reference
    `<repository>:<tag>` (for example `IMAGE=example/server:1.2.3-a2732768`) only its tag. The tag must have the form of
    a tag and be no reserved tag and none of the form of a commit SHA; None otherwise."""
    values = [
        line.split("=", 1)[1]
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#") and line.split("=", 1)[0] == key and "=" in line
    ]
    if len(values) != 1:
        return None
    value = values[0].rstrip("\r")
    if "@" not in value and ":" in value:
        value = value.rsplit(":", 1)[1]
    return value if _tag_refusal(value) is None else None


def rule_refusal(rule: object, sizes: Collection[int]) -> str | None:
    """The code a rule is refused with (module docstring), None for a rule that may be built; `sizes` are the cores of
    the package catalogue."""
    if not isinstance(rule, Mapping) or not RULE_NAMES <= set(rule) <= RULE_NAMES | OPTIONAL_NAMES:
        return RULE_INVALID
    data = cast(Mapping[str, Any], rule)
    found = _branch_refusal(data["branch"]) or _tag_refusal(data["tag"])
    if found is None and not (_fields_fit(data) and _options_fit(data)):
        found = RULE_INVALID
    cpus = data["cpus"]
    if found is None and (isinstance(cpus, bool) or not isinstance(cpus, int) or cpus not in sizes):
        found = SIZE_INVALID
    return found


def conflict(rule: Mapping[str, Any], others: Iterable[Mapping[str, Any]]) -> str | None:
    """`CONFLICT` when one of the other rules in force names the same image and tag, the same image from another
    repository, or the same branch of the same repository (module docstring); None otherwise."""
    for other in others:
        same_repo = other["repo"].casefold() == rule["repo"].casefold()
        same_image = other["image"] == rule["image"]
        if (same_image and (other["tag"] == rule["tag"] or not same_repo)) or (
            same_repo and other["branch"] == rule["branch"]
        ):
            return CONFLICT
    return None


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
