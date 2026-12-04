"""`agent pair` on the real local store (PostgreSQL); only the hub is mocked."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agent_cli.hub import Hub
from agent_cli.main import main
from agent_cli.store import Store

PAIR_URL = "https://hub.example/pair?challenge="


@pytest.fixture
def agent_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg_dsn: str) -> Path:
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_PG_DSN", pg_dsn)
    monkeypatch.delenv("AGENT_HUB", raising=False)
    return tmp_path


def _meta(home: Path, *keys: str) -> dict[str, str | None]:
    store = Store(home)
    try:
        return {key: store.meta(key) for key in keys}
    finally:
        store.close()


def _mock_hub(
    monkeypatch: pytest.MonkeyPatch, prepared: dict | httpx.Response, waits: list[dict | httpx.Response]
) -> SimpleNamespace:
    """The hub answers prepare with `prepared` (a refusal when it is an `httpx.Response`) and each wait with the next
    entry of `waits` (likewise)."""
    seen = SimpleNamespace(prepares=[], waits=[], opened=[], slept=[])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pair/prepare":
            body = json.loads(request.content)
            seen.prepares.append(body)
            if isinstance(prepared, httpx.Response):
                return prepared
            return httpx.Response(200, json={"pair_url": PAIR_URL + body["challenge"], **prepared})
        assert request.url.path == "/pair/wait"
        seen.waits.append(dict(request.url.params))
        answer = waits.pop(0)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("agent_cli.main.Hub", lambda url: Hub(url, client=client))
    monkeypatch.setattr("agent_cli.main.webbrowser.open", seen.opened.append)
    monkeypatch.setattr("agent_cli.main.time", SimpleNamespace(time=time.time, sleep=seen.slept.append))
    return seen


def test_pair_prints_the_code_polls_and_stores_the_token(agent_home, monkeypatch, capsys):
    seen = _mock_hub(
        monkeypatch,
        {"pair_code": "ABCD-EFGH"},
        [{"status": "pending"}, {"status": "paired", "token": "device-token", "login": "alice"}],
    )
    main(["pair", "--hub", "https://hub.example/", "--name", "laptop", "--timeout", "30"])

    meta = _meta(agent_home, "device_id", "pair_challenge", "device_token", "github_login", "hub_url")
    challenge = meta["pair_challenge"]
    assert seen.prepares == [{"device_id": meta["device_id"], "challenge": challenge, "device_name": "laptop"}]
    assert seen.opened == [PAIR_URL + challenge]
    assert seen.slept == [1]
    assert seen.waits == [{"device_id": meta["device_id"], "challenge": challenge}] * 2
    assert meta["device_token"] == "device-token"
    assert meta["github_login"] == "alice"
    assert meta["hub_url"] == "https://hub.example"
    assert capsys.readouterr().out == (
        "pairing code: ABCD-EFGH (enter it on the pair page)\n"
        f"{PAIR_URL}{challenge}\n"
        f"paired as alice device={meta['device_id']}\n"
    )


@pytest.mark.parametrize("prepared", [{}, {"pair_code": ""}, {"pair_code": 7}])
def test_pair_stops_when_the_hub_returns_no_pair_code(agent_home, monkeypatch, prepared):
    seen = _mock_hub(monkeypatch, prepared, [])
    with pytest.raises(SystemExit, match="pair response missing pair_code"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "30"])
    assert seen.opened == []
    assert seen.waits == []
    assert _meta(agent_home, "device_token")["device_token"] is None


@pytest.mark.parametrize(
    "paired", [{"status": "paired", "login": "alice"}, {"status": "paired", "token": "device-token", "login": 7}]
)
def test_pair_stops_when_the_paired_answer_lacks_token_or_login(agent_home, monkeypatch, paired):
    _mock_hub(monkeypatch, {"pair_code": "ABCD-EFGH"}, [paired])
    with pytest.raises(SystemExit, match="pair response missing token or login"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "30"])
    assert _meta(agent_home, "device_token")["device_token"] is None


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (400, "device fields are too long"),
        (409, "device is already paired"),
        (409, "challenge is already in use"),
        (429, "too many pending pairing challenges"),
    ],
)
def test_pair_stops_when_the_hub_refuses_the_prepare(agent_home, monkeypatch, status, detail):
    seen = _mock_hub(monkeypatch, httpx.Response(status, json={"detail": detail}), [])
    with pytest.raises(SystemExit, match=f"hub POST /pair/prepare → HTTP {status}: {detail}"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "30"])
    assert len(seen.prepares) == 1
    assert seen.opened == []
    assert seen.waits == []
    assert _meta(agent_home, "device_token")["device_token"] is None


@pytest.mark.parametrize(("status", "detail"), [(404, "unknown pairing challenge"), (410, "pairing challenge expired")])
def test_pair_stops_when_the_hub_refuses_the_wait(agent_home, monkeypatch, status, detail):
    seen = _mock_hub(
        monkeypatch,
        {"pair_code": "ABCD-EFGH"},
        [{"status": "pending"}, httpx.Response(status, json={"detail": detail})],
    )
    with pytest.raises(SystemExit, match=f"hub GET /pair/wait → HTTP {status}: {detail}"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "30"])
    assert len(seen.waits) == 2
    assert _meta(agent_home, "device_token")["device_token"] is None


def test_pair_times_out(agent_home, monkeypatch):
    seen = _mock_hub(monkeypatch, {"pair_code": "ABCD-EFGH"}, [])
    with pytest.raises(SystemExit, match="pairing timed out"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "0"])
    assert seen.waits == []
    assert _meta(agent_home, "device_token")["device_token"] is None


def test_pair_refuses_bad_arguments_and_a_paired_device(agent_home, monkeypatch):
    seen = _mock_hub(monkeypatch, {"pair_code": "ABCD-EFGH"}, [])
    with pytest.raises(SystemExit, match="pair needs --hub or AGENT_HUB"):
        main(["pair"])
    with pytest.raises(SystemExit, match="--timeout must be an integer"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "soon"])
    store = Store(agent_home)
    try:
        store.set_meta("device_token", "already")
    finally:
        store.close()
    monkeypatch.setenv("AGENT_HUB", "https://hub.example")
    with pytest.raises(SystemExit, match="this device is already paired"):
        main(["pair"])
    assert seen.prepares == []
