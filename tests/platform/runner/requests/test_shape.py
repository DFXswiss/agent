"""The code check of a `claude.login` response body (`agent_runner.requests.shape`) agrees with the contract
`contracts/requests/claude.login.response.json`: every valid fixture passes, every invalid one is refused, and the
edges of every field are held as the contract holds them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.requests import shape

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
FIXTURES = CONTRACTS / "fixtures" / "requests" / "claude.login.response"


def _contract(rel: str) -> Any:
    return json.loads((CONTRACTS / rel).read_text(encoding="utf-8"))


def test_the_lists_and_limits_are_the_contracts() -> None:
    """The code copies the contract's enums and limits (the daemon reads no contract file); this test - which reads
    them - keeps both equal, like `tests/platform/tool/test_devicereq.py` does for the agent tool."""
    steps = {
        variant["properties"]["step"]["const"]: variant
        for variant in _contract("requests/claude.login.response.json")["oneOf"]
    }
    authorize, progress, verify, done = steps["authorize"], steps["progress"], steps["verify"], steps["done"]
    assert frozenset(_contract("requests/objects.json")["$defs"]["failure_code"]["enum"]) == shape.CODES
    assert steps["failed"]["properties"]["code"] == {"$ref": "objects.json#/$defs/failure_code"}
    assert frozenset(authorize["properties"]["reason"]["enum"]) == shape.REASONS
    assert frozenset(progress["properties"]["stage"]["enum"]) == shape.STAGES
    assert (verify["properties"]["frame"]["minimum"], verify["properties"]["frame"]["maximum"]) == (1, shape.FRAMES)
    url, email = authorize["properties"]["url"], done["properties"]["email"]
    assert (url["pattern"], url["maxLength"]) == (f"^({shape.URL_RE.pattern})$", shape.URL_CHARS)
    assert (email["pattern"], email["maxLength"]) == (f"^{shape.EMAIL_RE.pattern}$", shape.EMAIL_CHARS)
    assert authorize["properties"]["automation"]["const"] == "failed"


def _fixtures(kind: str) -> list[Path]:
    found = sorted((FIXTURES / kind).glob("*.json"))
    assert found, kind
    return found


@pytest.mark.parametrize("path", _fixtures("valid"), ids=lambda path: path.stem)
def test_every_valid_fixture_passes(path: Path) -> None:
    assert shape.login_response(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("path", _fixtures("invalid"), ids=lambda path: path.stem)
def test_every_invalid_fixture_is_refused(path: Path) -> None:
    assert not shape.login_response(json.loads(path.read_text(encoding="utf-8")))


URL = "https://claude.ai/oauth/authorize"


@pytest.mark.parametrize(
    ("body", "ok"),
    [
        ({"step": "authorize", "url": URL, "automation": "failed", "reason": "mail_timeout"}, True),
        ({"step": "authorize", "url": "http://localhost:8080/x"}, True),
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
def test_the_edges_of_every_step(body: dict[str, Any], ok: bool) -> None:
    assert shape.login_response(body) is ok
