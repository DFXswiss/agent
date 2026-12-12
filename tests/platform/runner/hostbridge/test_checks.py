"""U-RUN-hostbridge-checks (ADR-904 stage S4a): the formal checks of `host.exec` and `host.file`
(`operations.checks`, step 1): the parameter schemas of `contracts/ops/host.*.params.json` and the rule between the
fields of `host.file` (a write names its content, a read none). The laptop bridge checks the paths again; the hub
decides the use."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model.selection import load_catalog
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.settings import DEFAULTS
from agent_runner.sessions.records import LocalSession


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


def test_host_operations_pass_unchanged() -> None:
    full = {"command": "sort", "cwd": "~/work", "timeout_seconds": 600, "stdin": "b\na\n", "wait_seconds": 300}
    assert _check("host.exec", full) == full
    assert _check("host.exec", {"command": "ls"}) == {"command": "ls"}
    assert _check("host.exec", {"command": "ls", "cwd": "/"}) == {"command": "ls", "cwd": "/"}
    write = {"action": "write", "path": "/tmp/x", "content": "AAEC", "encoding": "base64", "wait_seconds": 0}
    assert _check("host.file", write) == write
    assert _check("host.file", {"action": "read", "path": "~/a"}) == {"action": "read", "path": "~/a"}


@pytest.mark.parametrize(
    ("op_type", "params", "pointer"),
    [
        ("host.exec", {"command": ""}, "/params/command"),
        ("host.exec", {"command": "a\x00b"}, "/params/command"),
        ("host.exec", {"command": "x" * 8193}, "/params/command"),
        ("host.exec", {"command": "ls", "cwd": "Documents"}, "/params/cwd"),
        ("host.exec", {"command": "ls", "cwd": "~"}, "/params/cwd"),
        ("host.exec", {"command": "ls", "cwd": "/a\nb"}, "/params/cwd"),
        ("host.exec", {"command": "ls", "timeout_seconds": 0}, "/params/timeout_seconds"),
        ("host.exec", {"command": "ls", "timeout_seconds": 601}, "/params/timeout_seconds"),
        ("host.exec", {"command": "ls", "timeout_seconds": True}, "/params/timeout_seconds"),
        ("host.exec", {"command": "ls", "stdin": "x" * 65537}, "/params/stdin"),
        ("host.exec", {"command": "ls", "wait_seconds": 301}, "/params/wait_seconds"),
        ("host.exec", {"command": "ls", "env": {}}, "/params/env"),
        ("host.exec", {}, "/params/command"),
        ("host.file", {"action": "delete", "path": "/x"}, "/params/action"),
        ("host.file", {"action": "read", "path": "x"}, "/params/path"),
        ("host.file", {"action": "write", "path": "/x", "content": "a", "encoding": "latin1"}, "/params/encoding"),
        ("host.file", {"action": "write", "path": "/x", "content": "x" * 174765}, "/params/content"),
        ("host.file", {"action": "read"}, "/params/path"),
    ],
)
def test_a_parameter_outside_the_contract_is_refused(op_type: str, params: dict[str, Any], pointer: str) -> None:
    assert pointer in (_pointers(op_type, params) or [])


def test_the_operations_of_stage_s4b_pass_unchanged() -> None:
    """ADR-904 stage S4b: `host.applescript` and `host.browser.*` (the laptop checks every field again)."""
    for op_type, params in (
        ("host.applescript", {"script": "beep\nbeep", "timeout_seconds": 600, "wait_seconds": 300}),
        ("host.browser.navigate", {"url": "https://example.com/a?b=c", "wait_until": "domcontentloaded"}),
        ("host.browser.navigate", {"url": "http://localhost:8080/", "snapshot": False, "wait_seconds": 0}),
        ("host.browser.snapshot", {}),
        ("host.browser.click", {"target": "e12", "snapshot": True}),
        ("host.browser.click", {"target": "button[type=submit] > span"}),
        ("host.browser.type", {"target": "e3", "text": "hello\nworld", "clear": False, "submit": True}),
        ("host.browser.evaluate", {"expression": "document.title"}),
        ("host.browser.screenshot", {"full_page": True, "snapshot": False, "wait_seconds": 30}),
    ):
        assert _check(op_type, params) == params, op_type


@pytest.mark.parametrize(
    ("op_type", "params", "pointer"),
    [
        ("host.applescript", {}, "/params/script"),
        ("host.applescript", {"script": ""}, "/params/script"),
        ("host.applescript", {"script": "x" * 8193}, "/params/script"),
        ("host.applescript", {"script": "beep", "timeout_seconds": 0}, "/params/timeout_seconds"),
        ("host.applescript", {"script": "beep", "cwd": "~/"}, "/params/cwd"),
        ("host.browser.navigate", {"url": "file:///etc/passwd"}, "/params/url"),
        ("host.browser.navigate", {"url": "https://a b"}, "/params/url"),
        ("host.browser.navigate", {"url": "https://example.com/", "wait_until": "idle"}, "/params/wait_until"),
        ("host.browser.navigate", {"url": "https://example.com/", "snapshot": "no"}, "/params/snapshot"),
        ("host.browser.snapshot", {"full_page": True}, "/params/full_page"),
        ("host.browser.click", {}, "/params/target"),
        ("host.browser.click", {"target": "e1\n"}, "/params/target"),
        ("host.browser.click", {"target": "x" * 257}, "/params/target"),
        ("host.browser.type", {"target": "e1"}, "/params/text"),
        ("host.browser.type", {"target": "e1", "text": "x" * 2001}, "/params/text"),
        ("host.browser.type", {"target": "e1", "text": "a", "submit": 1}, "/params/submit"),
        ("host.browser.evaluate", {"expression": ""}, "/params/expression"),
        ("host.browser.screenshot", {"full_page": "yes"}, "/params/full_page"),
        ("host.browser.screenshot", {"wait_seconds": 301}, "/params/wait_seconds"),
    ],
)
def test_a_parameter_of_stage_s4b_outside_the_contract_is_refused(
    op_type: str, params: dict[str, Any], pointer: str
) -> None:
    assert pointer in (_pointers(op_type, params) or [])


def test_a_write_names_its_content_and_a_read_none() -> None:
    assert _pointers("host.file", {"action": "write", "path": "/x"}) == ["/params/content"]
    assert _pointers("host.file", {"action": "read", "path": "/x", "content": ""}) == ["/params/content"]
