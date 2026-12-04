from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest

from agent_cli.hub import Hub
from agent_cli.main import main

pytestmark = pytest.mark.no_pg


class FakeStore:
    def __init__(self, *, paired: bool = True) -> None:
        self.values = {
            "hub_url": "https://hub.example" if paired else None,
            "device_token": "secret-device-token" if paired else None,
        }

    def meta(self, key: str):
        return self.values.get(key)

    def close(self) -> None:
        return None


def test_assign_success_prints_issue_without_token(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer secret-device-token"
        assert request.url.path == "/api/assignments"
        sent = json.loads(request.content)
        assert sent["repo"] == "Example/Project"
        assert sent["deviation"] == {"declared": False}
        return httpx.Response(
            201,
            json={
                "repo": "Example/Project",
                "number": 42,
                "url": "https://github.com/Example/Project/issues/42",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hub = Hub("https://hub.example", "secret-device-token", client=client)
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore())
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _store: hub)
    main([
        "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "Example/Project",
        "--title", "Fix widget", "--body", "Detailed mandate",
    ])
    captured = capsys.readouterr()
    assert captured.out == (
        "assigned Example/Project#42 https://github.com/Example/Project/issues/42\n"
    )
    assert "secret-device-token" not in captured.out + captured.err
    client.close()


def test_assign_body_file_reaches_assignment_api(monkeypatch, capsys, tmp_path):
    body_path = tmp_path / "mandate.md"
    body_path.write_text("Mandate from file\nwith details.\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/assignments"
        assert json.loads(request.content)["body"] == "Mandate from file\nwith details.\n"
        return httpx.Response(
            201,
            json={
                "repo": "Example/Project",
                "number": 43,
                "url": "https://github.com/Example/Project/issues/43",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hub = Hub("https://hub.example", "secret-device-token", client=client)
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore())
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _store: hub)

    main([
        "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "Example/Project",
        "--title", "Fix widget", "--body-file", str(body_path),
    ])

    assert "assigned Example/Project#43" in capsys.readouterr().out
    client.close()


def test_assign_unreadable_body_file_fails_before_store_or_http(monkeypatch, tmp_path):
    missing = tmp_path / "missing.md"
    monkeypatch.setattr(
        "agent_cli.main.open_store",
        lambda: (_ for _ in ()).throw(AssertionError("store/HTTP must not be reached")),
    )

    with pytest.raises(SystemExit, match="cannot read body file"):
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "Example/Project",
            "--title", "Fix widget", "--body-file", str(missing),
        ])


def test_assign_refuses_body_and_body_file_before_store_or_http(monkeypatch, tmp_path):
    body_path = tmp_path / "mandate.md"
    body_path.write_text("file body", encoding="utf-8")
    monkeypatch.setattr(
        "agent_cli.main.open_store",
        lambda: (_ for _ in ()).throw(AssertionError("store/HTTP must not be reached")),
    )

    with pytest.raises(SystemExit, match="exactly one of --body or --body-file"):
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "Example/Project",
            "--title", "Fix widget", "--body", "inline body",
            "--body-file", str(body_path),
        ])


def test_assign_failure_prints_detail_and_recovery_url_without_token(monkeypatch, capsys):
    token = "secret-device-token"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            502,
            json={
                "detail": (
                    f"assignee verification failed for Authorization: Bearer {token}; "
                    f"see https://hub.example/recover?token={token}\x1b[0m"
                ),
                "url": f"https://github.com/x/y/issues/9?device_token={token}",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hub = Hub("https://hub.example", "secret-device-token", client=client)
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore())
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _store: hub)
    with pytest.raises(SystemExit) as info:
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "x/y",
            "--title", "Fix", "--body", "Details",
        ])
    assert info.value.code == 1
    captured = capsys.readouterr()
    emitted = captured.out + captured.err
    assert "assignee verification failed" in captured.err
    assert "https://github.com/x/y/issues/9" in emitted
    assert "[redacted]" in emitted
    assert "\x1b" not in emitted
    assert token not in emitted
    client.close()


def test_assignment_failure_value_removes_echoed_bearer_and_control_chars() -> None:
    from agent_cli.hub_assign import AssignmentFailure, sanitized_assignment_text

    token = "secret-device-token"
    detail = sanitized_assignment_text(
        f"Bearer {token} at https://hub.example/retry?token={token}\x07\x1b[31m",
        token,
        limit=200,
    )
    url = sanitized_assignment_text(
        f"https://github.com/x/y/issues/9?token={token}", token, limit=200
    )
    failure = AssignmentFailure(detail, url)
    assert token not in failure.detail
    assert token not in str(failure.url)
    assert "\x07" not in failure.detail
    assert "\x1b" not in failure.detail
    assert "[redacted]" in failure.detail


def test_assignment_failure_removes_control_interleaved_bearer_before_sanitizing(
    nested_terminal_string_control: str,
) -> None:
    from agent_cli.hub_assign import sanitized_assignment_text

    token = "secret-device-token"
    emitted = sanitized_assignment_text(
        f"hub rejected secret-dev{nested_terminal_string_control}ice-token",
        token,
        limit=200,
    )

    assert token not in emitted
    assert "secret-dev" not in emitted
    assert "ice-token" not in emitted
    assert emitted == "hub rejected [redacted]"
    encoded = "".join(f"%{byte:02x}" for byte in token.encode("utf-8"))
    split_encoded = f"%{nested_terminal_string_control}{encoded[1:]}"
    assert sanitized_assignment_text(
        f"retry {split_encoded}",
        token,
        limit=200,
    ) == "retry [redacted]"
    assert sanitized_assignment_text(
        "retry Bearer%20secret-device-token",
        token,
        limit=200,
    ) == "retry [redacted]"


def test_assignment_sanitizer_uses_one_bearer_helper_for_both_passes(
    monkeypatch,
) -> None:
    import agent_cli.hub_assign as hub_assign

    calls: list[str] = []
    original = hub_assign._without_bearer

    def recording_without_bearer(text: str, token: str | None) -> str:
        calls.append(text)
        return original(text, token)

    monkeypatch.setattr(hub_assign, "_without_bearer", recording_without_bearer)

    emitted = hub_assign.sanitized_assignment_text(
        "retry Bearer secret-device-token",
        "secret-device-token",
        limit=200,
    )

    assert emitted == "retry [redacted]"
    assert len(calls) == 2


def test_assignment_failure_redacts_fully_and_mixed_percent_encoded_path_bearers() -> None:
    from agent_cli.hub_assign import sanitized_assignment_text

    token = "secret-device-token"
    fully_encoded = "".join(f"%{byte:02X}" for byte in token.encode("utf-8"))
    mixed_encoded = "s%65c%72et%2Ddevice%2dtoken"

    assert sanitized_assignment_text(
        f"/recover/{fully_encoded}", token, limit=200
    ) == "/recover/[redacted]"
    assert sanitized_assignment_text(
        f"/recover/{mixed_encoded}", token, limit=200
    ) == "/recover/[redacted]"


@pytest.mark.parametrize(
    "control_run",
    (
        "\x1b]\x07" * 65,
        "\x1b]\x07" * 1_000,
        "\x07" * 65,
        "\x1b]\x07\x07\x1b[31m\x1b7\x1bP\x1b\\" * 65,
    ),
    ids=("65-osc", "1000-osc", "65-c0", "mixed"),
)
@pytest.mark.parametrize("encoded", (False, True), ids=("exact", "percent-encoded"))
def test_assignment_failure_redacts_bearer_across_unbounded_control_runs(
    control_run: str, encoded: bool
) -> None:
    from agent_cli.hub_assign import sanitized_assignment_text

    token = "secret-device-token"
    representation = (
        "".join(f"%{byte:02X}" for byte in token.encode("utf-8"))
        if encoded
        else token
    )
    raw = f"retry {representation[:1]}{control_run}{representation[1:]}"

    assert sanitized_assignment_text(raw, token, limit=200) == "retry [redacted]"


def test_assign_failure_prints_fully_percent_encoded_recovery_path_without_bearer(
    monkeypatch, capsys
) -> None:
    token = "secret-device-token"
    encoded = "".join(f"%{byte:02x}" for byte in token.encode("utf-8"))

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            502,
            json={
                "detail": "assignment recovery required",
                "url": f"https://hub.example/recover/{encoded}",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hub = Hub("https://hub.example", token, client=client)
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore())
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _store: hub)

    with pytest.raises(SystemExit):
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "x/y",
            "--title", "Fix", "--body", "Details",
        ])

    emitted = capsys.readouterr().err
    assert emitted == (
        "assignment recovery required\n"
        "https://hub.example/recover/[redacted]\n"
    )
    assert token not in emitted
    assert encoded not in emitted
    client.close()


def test_assignment_failure_redacts_generic_token_before_terminal_sanitizing() -> None:
    from agent_cli.hub_assign import sanitized_assignment_text

    split_token = "github_\x1b[31pat_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
    emitted = sanitized_assignment_text(
        f"hub rejected {split_token}", None, limit=2000
    )

    assert emitted == "hub rejected [redacted]"


_ISSUE_URL = "https://github.com/Example/Project/issues/{number}"


@pytest.mark.parametrize(
    ("number", "url"),
    [
        (0, _ISSUE_URL.format(number=0)),
        (-1, _ISSUE_URL.format(number=1)),
        (42, ""),
        (42, "not-a-url"),
        (42, "http://github.com/Example/Project/issues/42"),
        (42, "https://github.com/x/y/issues/42"),
        (42, "https://github.com/Example/Project/issues/42?x=1"),
        (42, "https://github.com/Example/Project/issues/42/"),
        (42, "https://github.com/Example/Project/pull/42"),
        (43, _ISSUE_URL.format(number=42)),
        (True, _ISSUE_URL.format(number=42)),
    ],
)
def test_assign_rejects_invalid_success_assignment(monkeypatch, number, url):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json={"repo": "Example/Project", "number": number, "url": url}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hub = Hub("https://hub.example", "secret-device-token", client=client)
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore())
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _store: hub)
    with pytest.raises(SystemExit, match="invalid assignment response"):
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "Example/Project",
            "--title", "Fix widget", "--body", "Detailed mandate",
        ])
    client.close()


def test_assign_requires_no_deviation_before_store_or_http(monkeypatch):
    monkeypatch.setattr(
        "agent_cli.main.open_store",
        lambda: (_ for _ in ()).throw(AssertionError("store/HTTP must not be reached")),
    )

    with pytest.raises(
        SystemExit,
        match=r"assign requires --no-deviation \(deviations need an explicit grant on the issue\)",
    ):
        main([
            "assign", "--agent", "worker-bot", "--repo", "Example/Project",
            "--title", "Fix widget", "--body", "Detailed mandate",
        ])


def test_assign_unpaired_device_has_clear_error(monkeypatch):
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore(paired=False))
    with pytest.raises(SystemExit, match="device is not paired"):
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "x/y",
            "--title", "Fix", "--body", "Details",
        ])


@pytest.mark.parametrize(
    "argv,error",
    [
        (["--repo", "bad", "--title", "Fix", "--body", "Details"], "--agent is required"),
        (["--agent", "bot", "--repo", "bad", "--title", "Fix", "--body", "Details"], "Owner/Name"),
        (["--agent", "bot", "--repo", "x/y", "--title", "", "--body", "Details"], "--title is required"),
        (["--agent", "bot", "--repo", "x/y", "--title", "Fix", "--body", ""], "body must"),
        (["--agent", "bot", "--repo", "x/y", "--title", "T" * 257, "--body", "Details"], "title must"),
        (["--agent", "bot", "--repo", "x/y", "--title", "Fix", "--body", "B" * 60001], "body must"),
    ],
)
def test_assign_validates_before_http(monkeypatch, argv, error):
    monkeypatch.setattr(
        "agent_cli.main.open_store",
        lambda: (_ for _ in ()).throw(AssertionError("HTTP/store must not be reached")),
    )
    with pytest.raises(SystemExit, match=error):
        main(["assign", "--no-deviation", *argv])


def test_assign_refuses_a_malformed_success_response(monkeypatch, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"repo": "Example/Project", "number": "42"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hub = Hub("https://hub.example", "secret-device-token", client=client)
    monkeypatch.setattr("agent_cli.main.open_store", lambda: FakeStore())
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _store: hub)
    with pytest.raises(SystemExit, match="invalid assignment response"):
        main([
            "assign", "--no-deviation", "--agent", "worker-bot", "--repo", "Example/Project",
            "--title", "Fix widget", "--body", "Detailed mandate",
        ])
    client.close()


def test_pair_sends_a_new_challenge_instead_of_the_stored_one(monkeypatch, capsys):
    class PairStore:
        def __init__(self) -> None:
            self.values = {"device_id": "device-1", "pair_challenge": "expired-challenge"}

        def meta(self, key: str):
            return self.values.get(key)

        def set_meta(self, key: str, value: str) -> None:
            self.values[key] = value

        def device_id(self) -> str:
            return self.values["device_id"]

        def close(self) -> None:
            return None

    store = PairStore()
    prepared: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pair/prepare":
            challenge = json.loads(request.content)["challenge"]
            prepared.append(challenge)
            return httpx.Response(
                200,
                json={
                    "pair_url": f"https://hub.example/pair?challenge={challenge}",
                    "pair_code": "ABCD-EFGH",
                },
            )
        assert request.url.path == "/pair/wait"
        if request.url.params["challenge"] == "expired-challenge":
            return httpx.Response(410, json={"detail": "pairing challenge expired"})
        return httpx.Response(
            200, json={"status": "paired", "token": "device-token", "login": "worker-bot"}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("agent_cli.main.open_store", lambda: store)
    monkeypatch.setattr("agent_cli.main.Hub", lambda url: Hub(url, client=client))
    monkeypatch.setattr("agent_cli.main.webbrowser.open", lambda _url: True)
    main(["pair", "--hub", "https://hub.example", "--name", "worker-device", "--timeout", "5"])
    assert len(prepared) == 1
    assert prepared[0] != "expired-challenge"
    assert store.values["pair_challenge"] == prepared[0]
    assert store.values["device_token"] == "device-token"
    assert store.values["github_login"] == "worker-bot"
    out = capsys.readouterr().out
    assert out.startswith(
        f"pairing code: ABCD-EFGH (enter it on the pair page)\nhttps://hub.example/pair?challenge={prepared[0]}\n"
    )
    assert out.endswith("paired as worker-bot device=device-1\n")
    client.close()


class _PairStore:
    def __init__(self, **values: str) -> None:
        self.values = {"device_id": "device-1", **values}

    def meta(self, key: str):
        return self.values.get(key)

    def set_meta(self, key: str, value: str) -> None:
        self.values[key] = value

    def device_id(self) -> str:
        return self.values["device_id"]

    def close(self) -> None:
        return None


def _pair_hub(monkeypatch, store: _PairStore, waits: list[dict]) -> tuple[httpx.Client, list[float]]:
    """`agent pair` against a mocked hub: prepare answers with a code, each wait with the next entry of `waits`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pair/prepare":
            return httpx.Response(
                200, json={"pair_url": "https://hub.example/pair?challenge=x", "pair_code": "ABCD-EFGH"}
            )
        assert request.url.path == "/pair/wait"
        return httpx.Response(200, json=waits.pop(0))

    slept: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("agent_cli.main.open_store", lambda: store)
    monkeypatch.setattr("agent_cli.main.Hub", lambda url: Hub(url, client=client))
    monkeypatch.setattr("agent_cli.main.webbrowser.open", lambda _url: True)
    monkeypatch.setattr("agent_cli.main.time", SimpleNamespace(time=time.time, sleep=slept.append))
    return client, slept


def test_pair_polls_until_paired(monkeypatch, capsys):
    store = _PairStore()
    client, slept = _pair_hub(
        monkeypatch, store, [{"status": "pending"}, {"status": "paired", "token": "tok", "login": "alice"}]
    )
    main(["pair", "--hub", "https://hub.example", "--timeout", "30"])
    assert slept == [1]
    assert store.values["device_token"] == "tok"
    assert capsys.readouterr().out.endswith("paired as alice device=device-1\n")
    client.close()


@pytest.mark.parametrize(
    "paired", [{"status": "paired", "login": "alice"}, {"status": "paired", "token": "tok", "login": 7}]
)
def test_pair_stops_when_the_paired_answer_lacks_token_or_login(monkeypatch, paired):
    store = _PairStore()
    client, _slept = _pair_hub(monkeypatch, store, [paired])
    with pytest.raises(SystemExit, match="pair response missing token or login"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "30"])
    assert "device_token" not in store.values
    client.close()


def test_pair_times_out(monkeypatch):
    store = _PairStore()
    client, _slept = _pair_hub(monkeypatch, store, [])
    with pytest.raises(SystemExit, match="pairing timed out"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "0"])
    client.close()


def test_pair_refuses_bad_arguments_and_a_paired_device(monkeypatch):
    monkeypatch.delenv("AGENT_HUB", raising=False)
    with pytest.raises(SystemExit, match="pair needs --hub or AGENT_HUB"):
        main(["pair"])
    with pytest.raises(SystemExit, match="--timeout must be an integer"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "soon"])
    store = _PairStore(device_token="already")
    monkeypatch.setattr("agent_cli.main.open_store", lambda: store)
    with pytest.raises(SystemExit, match="this device is already paired"):
        main(["pair", "--hub", "https://hub.example"])


@pytest.mark.parametrize("answer", [{}, {"pair_code": ""}, {"pair_code": 7}])
def test_pair_stops_when_the_hub_returns_no_pair_code(monkeypatch, answer):
    store = _PairStore()
    opened: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/pair/prepare"
        return httpx.Response(200, json={"pair_url": "https://hub.example/pair?challenge=x", **answer})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("agent_cli.main.open_store", lambda: store)
    monkeypatch.setattr("agent_cli.main.Hub", lambda url: Hub(url, client=client))
    monkeypatch.setattr("agent_cli.main.webbrowser.open", opened.append)
    with pytest.raises(SystemExit, match="pair response missing pair_code"):
        main(["pair", "--hub", "https://hub.example", "--timeout", "5"])
    assert opened == []
    assert "device_token" not in store.values
    client.close()
