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


def test_a_write_names_its_content_and_a_read_none() -> None:
    assert _pointers("host.file", {"action": "write", "path": "/x"}) == ["/params/content"]
    assert _pointers("host.file", {"action": "read", "path": "/x", "content": ""}) == ["/params/content"]
