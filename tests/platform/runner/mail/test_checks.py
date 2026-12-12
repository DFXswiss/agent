"""U-RUN-mail-checks (ADR-904 stage S2a): the formal checks of `mail.draft`, `mail.send` and `mail.label`
(`operations.checks`, step 1) - the parameter schemas of `contracts/ops/mail.*.params.json` and the rules between the
fields (`mail.rules`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model.selection import load_catalog
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.settings import DEFAULTS
from agent_runner.sessions.records import LocalSession

SEND = {"mailbox": "office", "to": ["alice@example.com"], "subject": "Notes", "body": "Hello\nthere"}


def _check(op_type: str, params: dict[str, Any]) -> dict[str, Any]:
    request = checks.CheckRequest(
        op_type=op_type,
        params=params,
        session=cast(LocalSession, SimpleNamespace(model_access=None)),
        settings=DEFAULTS,
        catalog=load_catalog(None),
        connected=False,
        task_commits=frozenset(),
    )
    return checks.check(request)


def _pointers(op_type: str, params: dict[str, Any]) -> list[str] | None:
    with pytest.raises(CheckFailed) as refused:
        _check(op_type, params)
    assert refused.value.code == "params_invalid"
    return refused.value.pointers


def test_valid_writing_operations_pass_unchanged() -> None:
    full = {**SEND, "cc": ["bob@example.org"], "bcc": ["carol+x@example.net"]}
    assert _check("mail.send", full) == full
    assert _check("mail.draft", {"mailbox": "office"}) == {"mailbox": "office"}
    longest = "a" * 64 + "@" + ".".join(["b" * 63] * 3)  # 64 + 1 + 191 = 256 characters: too long
    exact = "a" * 62 + "@" + ".".join(["b" * 63] * 3)  # 254 characters: the longest allowed
    assert len(exact) == 254
    assert len(longest) == 256
    assert _check("mail.send", {**SEND, "to": [exact]})["to"] == [exact]
    # `=` and `?` alone stay atext; only their pair `=?` is refused
    odd = ["a=b@example.com", "a?b@example.com", "a?=b@example.com", "first.last+x@example.com"]
    assert _check("mail.send", {**SEND, "to": odd})["to"] == odd
    assert _check("mail.send", {**SEND, "subject": "Grüße \u00e9 \u2027"})["subject"] == "Grüße \u00e9 \u2027"
    assert _check("mail.draft", {**full, "to": []}) == {**full, "to": []}
    label = {"mailbox": "office", "id": "spam:3", "add": ["seen", "$label1"], "remove": ["flagged"], "move": "trash"}
    assert _check("mail.label", label) == label


@pytest.mark.parametrize(
    ("op_type", "params", "pointer"),
    [
        ("mail.send", {**SEND, "to": []}, "/params/to"),
        ("mail.send", {**SEND, "to": ["Alice <alice@example.com>"]}, "/params/to"),
        ("mail.send", {**SEND, "to": ["a,b@example.com"]}, "/params/to"),
        ("mail.send", {**SEND, "to": ["alice@example.com", "alice@example.com"]}, "/params/to"),
        # an RFC 2047 encoded word, which a header parser would decode into another address (Review 2 of #967)
        ("mail.send", {**SEND, "to": ["=?utf-8?q?evil=40attacker.org=2C_?=@example.com"]}, "/params/to"),
        ("mail.send", {**SEND, "cc": ["a=?b@example.com"]}, "/params/cc"),
        ("mail.draft", {"mailbox": "office", "bcc": ["x=?utf-8?b?QQ==?=@example.com"]}, "/params/bcc"),
        # a local part that is no dot-atom: a header refuses it
        ("mail.send", {**SEND, "to": ["a..b@example.com"]}, "/params/to"),
        ("mail.send", {**SEND, "to": [".a@example.com"]}, "/params/to"),
        ("mail.send", {**SEND, "to": ["a.@example.com"]}, "/params/to"),
        ("mail.send", {**SEND, "cc": "bob@example.org"}, "/params/cc"),
        ("mail.send", {**SEND, "subject": "a\r\nBcc: eve@example.com"}, "/params/subject"),
        # every character that ends a line for a mail header (str.splitlines), not only the C0 controls
        ("mail.send", {**SEND, "subject": "a\u0085Bcc: eve@example.com"}, "/params/subject"),
        ("mail.send", {**SEND, "subject": "a\u2028b"}, "/params/subject"),
        ("mail.draft", {"mailbox": "office", "subject": "a\u2029b"}, "/params/subject"),
        # text UTF-8 cannot encode (a lone surrogate, which JSON can carry) in the subject or the body
        ("mail.send", {**SEND, "subject": "a\ud800b"}, "/params/subject"),
        ("mail.send", {**SEND, "body": "Hello \udfff"}, "/params/body"),
        ("mail.draft", {"mailbox": "office", "body": "\ud83d"}, "/params/body"),
        # an address of 255 characters and more, as the contract's maxLength 254
        ("mail.send", {**SEND, "to": ["a" * 64 + "@" + ".".join(["b" * 63] * 3) + ".cc"]}, "/params/to"),
        ("mail.send", {**SEND, "to": ["a" * 64 + "@" + ".".join(["b" * 63] * 4)]}, "/params/to"),
        ("mail.send", {**SEND, "body": "x" * 65537}, "/params/body"),
        ("mail.send", {**SEND, "attachments": ["a.pdf"]}, "/params/attachments"),
        ("mail.draft", {"to": ["alice@example.com"]}, "/params/mailbox"),
        ("mail.label", {"mailbox": "office", "id": "sent:1", "add": ["seen"]}, "/params/id"),
        ("mail.label", {"mailbox": "office", "id": "inbox:1", "add": ["\\Deleted"]}, "/params/add"),
        ("mail.label", {"mailbox": "office", "id": "inbox:1", "move": "drafts"}, "/params/move"),
    ],
)
def test_a_field_outside_its_schema_is_refused(op_type: str, params: dict[str, Any], pointer: str) -> None:
    assert pointer in (_pointers(op_type, params) or [])


def test_the_rules_between_the_fields_are_checked() -> None:
    many = {**SEND, "to": [f"a{n}@example.com" for n in range(30)], "cc": [f"b{n}@example.com" for n in range(21)]}
    assert _pointers("mail.send", many) == ["/to"]
    assert _pointers("mail.draft", {**many, "mailbox": "office"}) == ["/to"]
    assert _pointers("mail.label", {"mailbox": "office", "id": "inbox:1"}) == ["/add"]
