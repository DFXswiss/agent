"""Copied from src/agent_hub/central/secretformat.py.

Central secrets: the operator's secrets sealed to the central executors (rule E-62, ADR-538 sections 1, 2 and 5,
step P3; 04-crypto.md section 4.15e).

Before step P5 "sealed to the central executor" means sealed to the device key of every certified central executor,
one recipient entry each (ADR-538 section 1). A **central secret** is one version of one secret of the operator for
one recipient:

- fields `{created_at, device, id, kind, name, version}`: `kind` one of `KINDS` (`platform_model_key`: the platform
  key of DFX access; `platform_management_key`: the management key of the DFX key issuer; `operator_subscription`: a
  token of the operator's pool, `name` its label), `id` a UUIDv7 of the secret (the same for every version and
  recipient), `version` from 1, `device` the recipient central executor;
- `sealed` = the single-shot HPKE seal (04-crypto.md section 1) of the body JSON to the recipient's device `kem`
  (from the verified platform log), `info = P‖"central-secret\0"‖canonical(fields)`; the body is `{secret}` (null:
  the secret was removed) with, for `operator_subscription`, `owner` (the operator's account the pool record belongs
  to) and optionally `expires_at`;
- `sig` = Ed25519 of the platform root over `P‖"central-secret-sig\0"‖canonical({...fields, sealed})`: the operator
  authors every central secret; a recipient and the hub take none the root did not sign.

The image builds of the CI controller's loop (ADR-538 section 4c point 1, step P4, question Q3) add three kinds, each
named by the operator (`NAME_RE`), with a body of its own (`BODIES`):

- `registry_token`, named by the registry host (`HOST_RE`, for Docker Hub `registry-1.docker.io`): `{secret, username,
  token_host}` - the token with read and write on the images of the build rules, the account it belongs to and the
  host of the registry's token service;
- `github_app`, named by the App's slug: `{secret, app_id}` - a private key of the GitHub App in PEM form (`pem`) and
  the App's numeric ID;
- `build_rule`, named by a label: `{rule}` - `{repo, branch, app, registry, image, tag, cpus}` (`rule_refusal`), or
  null once the rule is removed.

`rule_refusal` is the one check of a build rule: the operator CLI applies it before it seals and the central executor
when it opens (the copy of this module), so neither takes a rule on a production branch or a name that may resolve to
one (`BRANCH_PRODUCTION`), a channel tag `latest` or of the form of a commit SHA (`TAG_RESERVED`), or cores that are
no size of the package catalogue (`SIZE_INVALID`; the caller passes the sizes, `vm_size.ALL_SIZES` of its side).

The operator CLI seals (`seal`, `agent-hub platform secret`); the hub only verifies (`verify`) and stores; the central
executor opens (`agent_runner.relay.secrets`). The runner devices of the platform receive none (ADR-538 section 5:
never the platform key of ADR-470).
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

LABEL = b"central-secret\x00"
LABEL_SIG = b"central-secret-sig\x00"
REGISTRY_TOKEN, GITHUB_APP, BUILD_RULE = "registry_token", "github_app", "build_rule"
KINDS = {
    "platform_model_key": "platform",
    "platform_management_key": "management",
    "operator_subscription": None,
    REGISTRY_TOKEN: None,
    GITHUB_APP: None,
    BUILD_RULE: None,
}
"""The kinds and their fixed name (None: the operator names it, `NAME_RE` - the label of the pool entry, the registry
host, the App's slug or the label of the build rule)."""
BODIES = {
    "platform_model_key": frozenset({"secret"}),
    "platform_management_key": frozenset({"secret"}),
    "operator_subscription": frozenset({"secret", "owner", "expires_at"}),
    REGISTRY_TOKEN: frozenset({"secret", "username", "token_host"}),
    GITHUB_APP: frozenset({"secret", "app_id"}),
    BUILD_RULE: frozenset({"rule"}),
}
"""The names a body of each kind may hold (module docstring)."""
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
FIELD_NAMES = frozenset({"created_at", "device", "id", "kind", "name", "version"})
ITEM_NAMES = FIELD_NAMES | {"sealed", "sig"}
MAX_VERSION = 2**31 - 1
HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
"""A host of a registry or of its token service (the form of `agent_runner.ci.repos.HOST`)."""
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,254}$")
"""The account a registry token belongs to (the form `agent-ci registry set` took)."""
MAX_APP_ID = 2**53 - 1
"""The largest numeric ID of a GitHub App the body takes (an integer JSON carries exactly)."""
PEM_RE = re.compile(r"^-----BEGIN [A-Z ]{1,40}-----\n(?:[A-Za-z0-9+/=]{1,76}\n){1,60}-----END [A-Z ]{1,40}-----$")
"""A private key in PEM form, lines ended by `\\n` (`pem`): what GitHub generates for an App (an RSA key of 4096 bits
takes 51 lines, so the sealed body stays within the 6144 bytes `hub.central_secret` takes)."""
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
"""A token of a `registry_token` body: printable characters without blank."""
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9][A-Za-z0-9._-]{0,99}){0,9}$")
"""A branch of a build rule: segments of letters, digits, `.`, `_` and `-` that start with a letter or digit."""
IMAGE_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*$")
"""An image repository `<namespace>/<name>` of a build rule (at most `MAX_IMAGE` characters)."""
MAX_IMAGE = 255
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
COMMIT_TAG_RE = re.compile(r"^(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})$")
"""A tag of the form of a commit SHA (SHA-1 or SHA-256): the commit tags the executor writes, never a channel tag."""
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
RULE_NAMES = frozenset({"repo", "branch", "app", "registry", "image", "tag", "cpus"})
RULE_INVALID, BRANCH_PRODUCTION, TAG_RESERVED, SIZE_INVALID = (
    "build_rule_invalid",
    "build_branch_production",
    "build_tag_reserved",
    "vm_size_invalid",
)
"""The codes of `rule_refusal`."""
BODY_INVALID = "body_invalid"
"""The code of a body of `build_body_refusal` that is no body of its kind."""


def _branch_refusal(branch: object) -> str | None:
    if not isinstance(branch, str) or BRANCH_RE.fullmatch(branch) is None:
        return RULE_INVALID
    if ".." in branch or branch.endswith((".", ".lock")):
        return RULE_INVALID
    folded = branch.casefold()
    if folded in PRODUCTION or folded.split("/")[0] in REF_FORMS or SYMBOLIC_RE.fullmatch(folded) is not None:
        return BRANCH_PRODUCTION
    return None


def _tag_refusal(tag: object) -> str | None:
    if not isinstance(tag, str) or TAG_RE.fullmatch(tag) is None:
        return RULE_INVALID
    if tag.casefold() in RESERVED_TAGS or COMMIT_TAG_RE.fullmatch(tag) is not None:
        return TAG_RESERVED
    return None


def _matches(value: object, *patterns: re.Pattern[str]) -> bool:
    return isinstance(value, str) and all(pattern.fullmatch(value) is not None for pattern in patterns)


def _names_fit(data: Mapping[str, Any]) -> bool:
    """The repository, the image, the App's slug and the registry host of a rule have their form."""
    repo, image = data["repo"], data["image"]
    return (
        _matches(repo, REPO_RE)
        and str(repo).split("/")[1] not in (".", "..")
        and _matches(image, IMAGE_RE)
        and len(str(image)) <= MAX_IMAGE
        and _matches(data["app"], NAME_RE)
        and _matches(data["registry"], NAME_RE, HOST_RE)
    )


def rule_refusal(rule: object, sizes: Collection[int]) -> str | None:
    """The code a build rule is refused with (module docstring), None for a rule that may be built; `sizes` are the
    cores of the package catalogue."""
    if not isinstance(rule, Mapping) or set(rule) != RULE_NAMES:
        return RULE_INVALID
    data = cast(Mapping[str, Any], rule)
    found = _branch_refusal(data["branch"]) or _tag_refusal(data["tag"])
    if found is None and not _names_fit(data):
        found = RULE_INVALID
    cpus = data["cpus"]
    if found is None and (isinstance(cpus, bool) or not isinstance(cpus, int) or cpus not in sizes):
        found = SIZE_INVALID
    return found


def pem(text: str) -> str | None:
    """`text` as the private key of a `github_app` body - PEM lines ended by `\\n`, surrounding blank space and `\\r`
    dropped - or None when it is no such key."""
    lines = [line.strip() for line in text.strip().replace("\r\n", "\n").split("\n")]
    found = "\n".join(lines)
    return found if PEM_RE.fullmatch(found) is not None else None


def _secret_refusal(kind: str, data: Mapping[str, Any]) -> str | None:
    """`registry_token` and `github_app`: the form of the body; a removed secret (`secret` null) holds nothing else."""
    fits: bool
    secret = data["secret"]
    if secret is None:
        fits = set(data) == {"secret"}
    elif set(data) != BODIES[kind]:
        fits = False
    elif kind == GITHUB_APP:
        app_id = data["app_id"]
        number = isinstance(app_id, int) and not isinstance(app_id, bool) and 1 <= app_id <= MAX_APP_ID
        fits = number and isinstance(secret, str) and pem(secret) == secret
    else:
        fits = (
            _matches(secret, TOKEN_RE)
            and _matches(data["username"], USERNAME_RE)
            and _matches(data["token_host"], HOST_RE)
        )
    return None if fits else BODY_INVALID


def build_body_refusal(kind: str, body: object, sizes: Collection[int]) -> str | None:
    """The code the body of a `registry_token`, `github_app` or `build_rule` secret is refused with (module
    docstring), None for a body that may be sealed or taken; `sizes` as for `rule_refusal`."""
    if not isinstance(body, Mapping) or kind not in (REGISTRY_TOKEN, GITHUB_APP, BUILD_RULE):
        return BODY_INVALID
    data = cast(Mapping[str, Any], body)
    if kind == BUILD_RULE:
        if set(data) != BODIES[BUILD_RULE]:
            return BODY_INVALID
        return None if data["rule"] is None else rule_refusal(data["rule"], sizes)
    return _secret_refusal(kind, data) if "secret" in data else BODY_INVALID


def check_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a central secret in their form; `header_invalid` otherwise."""
    if set(fields) != FIELD_NAMES:
        fail("header_invalid")
    kind, name, version = fields["kind"], fields["name"], fields["version"]
    if kind not in KINDS or not isinstance(name, str) or not NAME_RE.fullmatch(name):
        fail("header_invalid")
    if KINDS[kind] is not None and name != KINDS[kind]:
        fail("header_invalid")
    if kind == REGISTRY_TOKEN and HOST_RE.fullmatch(name) is None:
        fail("header_invalid")
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= MAX_VERSION:
        fail("header_invalid")
    for key in ("id", "device"):
        if not isinstance(fields[key], str) or not is_uuid7(fields[key]):
            fail("header_invalid")
    if not isinstance(fields["created_at"], str) or not TIME_RE.fullmatch(fields["created_at"]):
        fail("header_invalid")
    return dict(fields)


def info(fields: Mapping[str, Any]) -> bytes:
    return P + LABEL + canonical(check_fields(fields))


def signature_text(fields: Mapping[str, Any], sealed: str) -> bytes:
    return P + LABEL_SIG + canonical({**check_fields(fields), "sealed": sealed})


def seal(
    root: Ed25519PrivateKey,
    fields: Mapping[str, Any],
    kem: bytes,
    body: Mapping[str, Any],
    ephemeral: X25519PrivateKey | None = None,
) -> dict[str, Any]:
    """One central secret for the recipient whose device `kem` is given (module docstring)."""
    plaintext = json.dumps(dict(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    sealed = b64u_encode(hpke.seal(kem, info(fields), plaintext, ephemeral))
    sig = b64u_encode(ed25519_sign(root, signature_text(fields, sealed)))
    return {**check_fields(fields), "sealed": sealed, "sig": sig}


def verify(root_public: bytes, item: object) -> dict[str, Any]:
    """The checked item: its form and the root's signature (`header_invalid`, `signature_invalid`)."""
    if not isinstance(item, Mapping) or set(item) != ITEM_NAMES:
        fail("header_invalid")
    data = cast(Mapping[str, Any], item)
    fields = check_fields({name: data[name] for name in FIELD_NAMES})
    if not isinstance(data["sealed"], str) or not isinstance(data["sig"], str):
        fail("header_invalid")
    b64u_decode(data["sealed"])
    ed25519_verify_b64u(root_public, data["sig"], signature_text(fields, data["sealed"]))
    return dict(data)
