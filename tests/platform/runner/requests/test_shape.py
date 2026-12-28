"""The code check of a `claude.login` and of a `program.login` response body (`agent_runner.requests.shape`) agrees with
its contract `contracts/requests/<kind>.response.json`: every valid fixture passes, every invalid one is refused, and
the edges of every field are held as the contract holds them."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from agent_runner.requests import shape

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
Check = Callable[[Mapping[str, object]], bool]
CHECKS: dict[str, Check] = {"claude.login": shape.login_response, "program.login": shape.program_response}
both = pytest.mark.parametrize("kind", CHECKS)


def _contract(rel: str) -> Any:
    return json.loads((CONTRACTS / rel).read_text(encoding="utf-8"))


@both
def test_the_lists_and_limits_are_the_contracts(kind: str) -> None:
    """The code copies the contract's enums and limits (the daemon reads no contract file); this test - which reads
    them - keeps both equal, like `tests/platform/tool/test_devicereq.py` does for the agent tool."""
    steps = {
        variant["properties"]["step"]["const"]: variant
        for variant in _contract(f"requests/{kind}.response.json")["oneOf"]
    }
    authorize, progress, verify, done = steps["authorize"], steps["progress"], steps["verify"], steps["done"]
    assert frozenset(_contract("requests/objects.json")["$defs"]["failure_code"]["enum"]) == shape.CODES
    assert steps["failed"]["properties"]["code"] == {"$ref": "objects.json#/$defs/failure_code"}
    first = kind == "claude.login"
    assert frozenset(authorize["properties"]["reason"]["enum"]) == (shape.REASONS if first else shape.PROGRAM_REASONS)
    assert frozenset(progress["properties"]["stage"]["enum"]) == shape.STAGES
    assert (verify["properties"]["frame"]["minimum"], verify["properties"]["frame"]["maximum"]) == (1, shape.FRAMES)
    url, email = authorize["properties"]["url"], done["properties"]["email"]
    assert (url["pattern"], url["maxLength"]) == (
        f"^({shape.URL_RE.pattern})$" if first else f"^{shape.HTTPS_RE.pattern}$",
        shape.URL_CHARS,
    )
    assert (email["pattern"], email["maxLength"]) == (f"^{shape.EMAIL_RE.pattern}$", shape.EMAIL_CHARS)
    assert authorize["properties"]["automation"]["const"] == "failed"


def _fixtures(group: str) -> list[Any]:
    found = []
    for kind, check in CHECKS.items():
        paths = sorted((CONTRACTS / "fixtures" / "requests" / f"{kind}.response" / group).glob("*.json"))
        assert paths, (kind, group)
        found += [pytest.param(check, path, id=f"{kind}-{path.stem}") for path in paths]
    return found


@pytest.mark.parametrize(("check", "path"), _fixtures("valid"))
def test_every_valid_fixture_passes(check: Check, path: Path) -> None:
    assert check(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(("check", "path"), _fixtures("invalid"))
def test_every_invalid_fixture_is_refused(check: Check, path: Path) -> None:
    assert not check(json.loads(path.read_text(encoding="utf-8")))


URL = "https://claude.ai/oauth/authorize"


@pytest.mark.parametrize(
    ("body", "first", "second"),
    [
        ({"url": "http://localhost:8080/x"}, True, False),  # the loopback address of the first program's doubles
        ({"url": URL, "user_code": "ABCD-EFGHJ"}, False, True),
        ({"url": URL, "user_code": "a b"}, False, False),
        ({"url": URL, "user_code": "A" * 33}, False, False),
        ({"url": URL, "automation": "failed", "reason": "device_code_off"}, False, True),
        ({"url": URL, "automation": "failed", "reason": "mail_timeout"}, True, True),
    ],
)
def test_only_the_one_time_code_sets_the_two_logins_apart(body: dict[str, Any], first: bool, second: bool) -> None:
    answer = {"step": "authorize", **body}
    assert (shape.login_response(answer), shape.program_response(answer)) == (first, second)


@both
@pytest.mark.parametrize(
    ("body", "ok"),
    [
        ({"step": "authorize", "url": URL, "automation": "failed", "reason": "mail_timeout"}, True),
        ({"step": "authorize", "url": "https://" + "a" * 2041}, False),  # over the pattern and the length
        ({"step": "authorize", "url": URL, "automation": "ok"}, False),
        ({"step": "authorize", "url": URL, "reason": ["human_check"]}, False),
        ({"step": "authorize", "url": 7}, False),
        ({"step": "progress", "stage": "authorized"}, True),
        ({"step": "progress", "stage": {"x": 1}}, False),
        ({"step": "progress"}, False),
        ({"step": "verify", "frame": 100}, True),
        ({"step": "verify", "frame": 0}, False),
        ({"step": "verify", "frame": 101}, False),
        ({"step": "verify", "frame": True}, False),
        ({"step": "verify", "frame": "1"}, False),
        ({"step": "verify"}, False),
        ({"step": "needs_human", "vnc_available": False}, True),
        ({"step": "needs_human", "vnc_available": 1}, False),
        ({"step": "done", "email": "a@b.example"}, True),
        ({"step": "done", "email": "not an address"}, False),
        ({"step": "done", "email": "a" * 64 + "@" + ("b" * 63 + ".") * 3 + "c" * 63}, False),  # over 254 characters
        ({"step": "done", "token": "x"}, False),
        ({"step": "failed", "code": "timeout"}, True),
        ({"step": "failed", "code": ["timeout"]}, False),
        ({"step": "failed"}, False),
        ({"step": "other"}, False),
        ({}, False),
    ],
)
def test_the_edges_of_every_step(kind: str, body: dict[str, Any], ok: bool) -> None:
    assert CHECKS[kind](body) is ok
