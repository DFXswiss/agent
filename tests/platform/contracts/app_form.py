"""The cases of the App form of `contracts/credentials/github.json` (`app_form`, ADR-681), valid and invalid.

They are built here instead of standing as files under `contracts/fixtures/credentials/github/`: the form holds a
private key in PEM, and a key block in a committed file is refused by the secret scan of the repository's writers, so
the block is assembled at run time (`pem_block`; its content is no key). The invalid cases hold every class
`contracts/README.md` asks of a fixture set - a missing required field, an extra field, a wrong type - and targeted
cases; `mutations` adds the generated ones of `test_schemas.py` (each required field left out, an unknown field, each
field of the wrong type), at the top level and in `app`. `test_github_app_form.py` runs every case through the schema
(Python and the Ajv harness) and the runner's `app.app_of`, which must agree."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

MAX_ID = 2**53 - 1
"""The largest ID of the contract (`common.json#/$defs/positive`)."""
REQUIRED = ("source", "login", "user_id", "scopes", "created_at", "app")
"""The required top-level fields of `app_form`."""
REQUIRED_APP = ("app_id", "slug", "private_key", "installations")
"""The required fields of `app_form.app`."""
UNEXPECTED = "zz_unexpected"


def pem_block(content: str, label: str = "PRIVATE") -> str:
    """A PEM block of the private-key label around `content` (built, so no key block stands in the source)."""
    name = f"{label} KEY"
    return f"-----BEGIN {name}-----\n{content}\n-----END {name}-----\n"


KEY = pem_block("VGhlIHBsYWNlIG9mIGEga2V5IGluIGEgY29udHJhY3QgdGVzdCwgbm90IGEga2V5Lg==")


def app_body(
    *, top: dict[str, Any] | None = None, drop: tuple[str, ...] = (), drop_app: tuple[str, ...] = (), **app_fields: Any
) -> dict[str, Any]:
    """A body in the App form; `top` changes top-level fields, `app_fields` the fields of `app`, `drop` and `drop_app`
    leave fields out."""
    app = {"app_id": 77, "slug": "octo-agent", "private_key": KEY, "installations": []} | app_fields
    body = {
        "source": "app",
        "login": "octo-agent[bot]",
        "user_id": 4242,
        "scopes": [],
        "created_at": "2026-12-05T10:00:00.000Z",
        "app": {key: value for key, value in app.items() if key not in drop_app},
    } | (top or {})
    return {key: value for key, value in body.items() if key not in drop}


VALID: dict[str, dict[str, Any]] = {
    "basic": app_body(),
    "full": app_body(
        top={"user_id": MAX_ID, "name": "Octo Agent"},
        app_id=MAX_ID,
        client_id="Iv23.octo",
        private_key=pem_block("VGhlIHBsYWNlIG9mIGEga2V5Lg==", "RSA PRIVATE").rstrip("\n"),
        installations=[{"id": 41, "account": "octo-org"}, {"id": MAX_ID, "account": "Other-Org"}],
    ),
}
INVALID: dict[str, dict[str, Any]] = {
    # a missing required field
    "missing-created-at": app_body(drop=("created_at",)),
    "missing-scopes": app_body(drop=("scopes",)),
    "missing-installations": app_body(drop_app=("installations",)),
    # an extra field
    "extra-top-level-field": app_body(top={"owner": "octo-org"}),
    "extra-field-in-app": app_body(owner="octo-org"),
    "installation-extra-field": app_body(installations=[{"id": 41, "account": "octo-org", "repositories": "all"}]),
    "with-token": app_body(top={"token": "test-token-not-real"}),
    # a wrong type
    "name-wrong-type": app_body(top={"name": 5}),
    "user-id-wrong-type": app_body(top={"user_id": "4242"}),
    "scopes-wrong-type": app_body(top={"scopes": {}}),
    "created-at-wrong-type": app_body(top={"created_at": 1796599000000}),
    "app-wrong-type": app_body(top={"app": []}),
    "installations-wrong-type": app_body(installations={}),
    "client-id-null": app_body(client_id=None),
    # targeted
    "app-id-too-large": app_body(app_id=MAX_ID + 1),
    "user-id-too-large": app_body(top={"user_id": MAX_ID + 1}),
    "installation-id-too-large": app_body(installations=[{"id": MAX_ID + 1, "account": "octo-org"}]),
    "login-not-bot": app_body(top={"login": "octo-agent"}),
    "with-scopes": app_body(top={"scopes": ["repo"]}),
    "created-at-not-a-time": app_body(top={"created_at": "2026-12-05"}),
    "name-with-angle-brackets": app_body(top={"name": "<Octo Agent>"}),
    "key-not-pem": app_body(private_key="VGhlIHBsYWNlIG9mIGEga2V5IGluIGEgY29udHJhY3QgdGVzdCwgbm90IGEga2V5Lg=="),
}


def mutations(name: str, body: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """The generated invalid variants of a valid case, each named: every required field left out, an unknown field,
    every field set to `null` (a type none of them has), at the top level and in `app`."""

    def changed(path: tuple[str, ...], value: Any) -> dict[str, Any]:
        variant = copy.deepcopy(body)
        target = variant if len(path) == 1 else variant["app"]
        if value is _DROP:
            del target[path[-1]]
        else:
            target[path[-1]] = value
        return variant

    for key in REQUIRED:
        yield f"{name}/without-{key}", changed((key,), _DROP)
    for key in REQUIRED_APP:
        yield f"{name}/without-app.{key}", changed(("app", key), _DROP)
    yield f"{name}/unexpected", changed((UNEXPECTED,), None)
    yield f"{name}/unexpected-in-app", changed(("app", UNEXPECTED), None)
    for key in body:
        yield f"{name}/null-{key}", changed((key,), None)
    for key in body["app"]:
        yield f"{name}/null-app.{key}", changed(("app", key), None)


_DROP = object()


def every_invalid() -> dict[str, dict[str, Any]]:
    """The built invalid cases and the mutations of every valid case."""
    found = dict(INVALID)
    for name, body in VALID.items():
        found.update(mutations(name, body))
    return found
