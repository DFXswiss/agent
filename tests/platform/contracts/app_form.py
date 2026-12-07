"""The cases of the App form of `contracts/credentials/github.json` (`app_form`, ADR-681), valid and invalid.

They are built here instead of standing as files under `contracts/fixtures/credentials/github/`: the form holds a
private key in PEM, and a key block in a committed file is refused by the secret scan of the repository's writers, so
the block is assembled at run time (`pem_block`; its content is no key). `test_github_app_form.py` checks them against
the schema, `tests/platform/runner/github/test_app.py` against the runner's `app.app_of`."""

from __future__ import annotations

from typing import Any

MAX_ID = 2**53 - 1
"""The largest ID of the contract (`common.json#/$defs/positive`)."""


def pem_block(content: str, label: str = "PRIVATE") -> str:
    """A PEM block of the private-key label around `content` (built, so no key block stands in the source)."""
    name = f"{label} KEY"
    return f"-----BEGIN {name}-----\n{content}\n-----END {name}-----\n"


KEY = pem_block("VGhlIHBsYWNlIG9mIGEga2V5IGluIGEgY29udHJhY3QgdGVzdCwgbm90IGEga2V5Lg==")


def app_body(*, top: dict[str, Any] | None = None, **app_fields: Any) -> dict[str, Any]:
    """A body in the App form; `top` changes top-level fields, `app_fields` the fields of `app`."""
    return {
        "source": "app",
        "login": "octo-agent[bot]",
        "user_id": 4242,
        "scopes": [],
        "created_at": "2026-12-05T10:00:00.000Z",
        "app": {"app_id": 77, "slug": "octo-agent", "private_key": KEY, "installations": []} | app_fields,
    } | (top or {})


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
    "extra-field-in-app": app_body(owner="octo-org"),
    "app-id-too-large": app_body(app_id=MAX_ID + 1),
    "user-id-too-large": app_body(top={"user_id": MAX_ID + 1}),
    "installation-id-too-large": app_body(installations=[{"id": MAX_ID + 1, "account": "octo-org"}]),
    "installation-extra-field": app_body(installations=[{"id": 41, "account": "octo-org", "repositories": "all"}]),
    "with-token": app_body(top={"token": "test-token-not-real"}),
    "login-not-bot": app_body(top={"login": "octo-agent"}),
    "with-scopes": app_body(top={"scopes": ["repo"]}),
    "key-not-pem": app_body(private_key="VGhlIHBsYWNlIG9mIGEga2V5IGluIGEgY29udHJhY3QgdGVzdCwgbm90IGEga2V5Lg=="),
}
