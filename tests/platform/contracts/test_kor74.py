"""Contract rules of KOR-74 (ADR-099): the mailbox body a `mailbox.check` request carries is the credential body."""

from __future__ import annotations

import json

from tests.platform.contracts.harness import CONTRACTS


def test_the_mailbox_of_a_check_request_is_the_credential_body() -> None:
    """Since ADR-904 stage S2c the request names the body itself instead of a copy that a test kept equal: the body
    has two closed forms (`oneOf`), which a copy could only repeat."""
    request = json.loads((CONTRACTS / "requests" / "mailbox.check.request.json").read_text(encoding="utf-8"))
    assert request["properties"]["mailbox"] == {"$ref": "../credentials/mailbox.json#/$defs/mailbox"}
    assert "$defs" not in request
    body = json.loads((CONTRACTS / "credentials" / "mailbox.json").read_text(encoding="utf-8"))
    assert body["oneOf"] == body["$defs"]["mailbox"]["oneOf"]
    forms = [body["$defs"][name] for name in ("password_form", "oauth_form")]
    assert [sorted(set(form["required"]) - {"imap_host", "imap_port", "imap_user", "email"}) for form in forms] == [
        ["imap_password"],
        ["oauth"],
    ]
    common = {"imap_host", "imap_port", "imap_user", "email", "name", "purpose", "use"}
    smtp = {"smtp_host", "smtp_port", "smtp_saves_sent"}  # ADR-904 stage S2a: its SMTP sign-in is the IMAP password
    assert [set(form["properties"]) - {"imap_password", "oauth"} for form in forms] == [common | smtp, common]
