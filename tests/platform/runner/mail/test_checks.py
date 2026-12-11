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
        ("mail.send", {**SEND, "cc": "bob@example.org"}, "/params/cc"),
        ("mail.send", {**SEND, "subject": "a\r\nBcc: eve@example.com"}, "/params/subject"),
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
