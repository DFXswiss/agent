"""U-RUN-vault-checks (ADR-904 stage S1b): the formal checks of `web.request` (`operations.checks`, step 1): the
parameter schema of `contracts/ops/web.request.params.json` and the rules between its fields (`vaultuse.web.check`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.model.selection import load_catalog
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.settings import DEFAULTS
from agent_runner.sessions.records import LocalSession

ITEM = "0193002d-0000-7000-8000-0000000000c3"
URL = "https://api.example.com/v1/accounts"


def _check(params: dict[str, Any]) -> dict[str, Any]:
    request = checks.CheckRequest(
        op_type="web.request",
        params=params,
        session=cast(LocalSession, SimpleNamespace(model_access=None)),
        settings=DEFAULTS,
        catalog=load_catalog(None),
        connected=False,
        task_commits=frozenset(),
    )
    return checks.check(request)


def _pointers(params: dict[str, Any]) -> list[str] | None:
    with pytest.raises(CheckFailed) as refused:
        _check(params)
    assert refused.value.code == "params_invalid"
    return refused.value.pointers


def test_a_web_request_passes_unchanged() -> None:
    params = {
        "item": ITEM,
        "url": URL + "?page=2",
        "method": "PATCH",
        "place": "header",
        "headers": {"Accept": "application/json"},
        "body": "{}",
        "timeout_seconds": 60,
    }
    assert _check(params) == params
    assert _check({"item": ITEM, "url": URL}) == {"item": ITEM, "url": URL}


@pytest.mark.parametrize(
    ("change", "pointer"),
    [
        ({"item": "not-an-id"}, "/params/item"),
        ({"url": ""}, "/params/url"),
        ({"method": "TRACE"}, "/params/method"),
        ({"place": "cookie"}, "/params/place"),
        ({"name": "X-Api-Key"}, "/params/name"),  # the owner names the header or parameter, never the session
        ({"prefix": "Token "}, "/params/prefix"),
        ({"headers": {"A": "line\nbreak"}}, "/params/headers"),
        ({"body": 5}, "/params/body"),
        ({"timeout_seconds": 0}, "/params/timeout_seconds"),
        ({"timeout_seconds": True}, "/params/timeout_seconds"),
        ({"secret": "x"}, "/params/secret"),
    ],
)
def test_the_schema(change: dict[str, Any], pointer: str) -> None:
    assert _pointers({"item": ITEM, "url": URL, **change}) == [pointer]


def test_the_rules_between_the_fields_follow_the_schema() -> None:
    assert _pointers({"item": ITEM, "url": "http://api.example.com/"}) == ["/params/url"]
    assert _pointers({"item": ITEM, "url": URL, "body": "x"}) == ["/params/body"]
    assert _pointers({"item": ITEM, "url": URL, "headers": {"Content-Length": "1"}}) == ["/params/headers"]
    assert _pointers({"item": ITEM, "url": URL, "headers": {"accept-encoding": "br"}}) == ["/params/headers"]
    assert _pointers({"url": URL}) == ["/params/item"]
