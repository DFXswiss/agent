"""`pair` (11-agent-access.md sections 5.1, 8.1, 8.2): the pairing at the hub, the loopback listener and its
attacks, the claim and the stored state."""

from __future__ import annotations

import http.client
import json
import secrets
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_platform import pairing
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_encode

from .conftest import (
    Tool,
    browser_confirms,
    fragment,
    opened_redirect,
    pair_user,
    post_form,
    start_pair,
    stderr_naming,
    wait_for,
)
from .hubfake import HubFake


def test_pair_stores_state_and_keychain_item(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(display_name="Grace")
    result = pair_user(tool, hub, user)
    assert result["user_id"] == user.id
    assert result["display_name"] == "Grace"
    assert result["hub"] == hub.origin
    assert result["link"].startswith(f"{hub.origin}/connect#p={result['agent_id']}&f=")
    assert stat.S_IMODE(tool.home.stat().st_mode) == 0o700
    state_file = tool.home / "state.json"
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    state = json.loads(state_file.read_text())
    assert state["key_store"] == "keychain"
    assert state["platform_root_key"] == hub.root_text
    assert not (tool.home / "agent.key").exists()
    assert (tool.keychain / f"agent-platform__{result['agent_id']}").exists()
    assert hub.agents[result["agent_id"]].state == "active"
    # the handover secret r never reached the hub; only the claim did
    secret = state["secret"]
    assert all(secret.encode() not in body for body in hub.bodies)
    # the private key never appears on a command line of the security program
    key_text = (tool.keychain / f"agent-platform__{result['agent_id']}").read_text()
    assert key_text not in tool.security_log.read_text()


def test_pair_hands_the_browser_a_private_redirect_file_never_the_link(
    tool: Tool, hub: HubFake, capsys: pytest.CaptureFixture[str]
) -> None:
    """The link names the pairing and the listener's port: the browser's argument is only the redirect file's URI
    (`0600`), which forwards to the link and is removed when the wait ends. Stderr names the file (never the link) and
    `--no-browser` for a browser that shows an error page (a sandboxed one cannot read the state directory) or none."""
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    redirect, url = opened_redirect(tool)
    [argument] = tool.opened()
    assert fragment(url) == link
    assert link["v"] == "4"  # the newest certificate form this tool reads (ADR-5003)
    assert argument == redirect.as_uri()
    assert redirect.parent == tool.home
    assert link["p"] not in argument
    assert f"c={link['c']}" not in argument
    assert "/connect#" not in argument
    err = stderr_naming(capsys, redirect)
    assert "shows an error page or no page, run pair --no-browser" in err
    assert "sandboxed browser" in err
    assert link["p"] not in err
    assert "/connect#" not in err
    assert post_form(int(link["c"]), browser_confirms(hub, user, link))[0] == 303
    result = run.join()
    assert result["ok"] is True, result
    assert result["link"] == url
    assert not redirect.exists()


def test_pair_without_keychain_keeps_the_key_file(tool: Tool, hub: HubFake) -> None:
    (tool.root / "bin" / "security.fail").write_text("")
    pair_user(tool, hub, hub.add_user())
    state = json.loads((tool.home / "state.json").read_text())
    assert state["key_store"] == "file"
    assert stat.S_IMODE((tool.home / "agent.key").stat().st_mode) == 0o600
    (tool.root / "bin" / "security.fail").unlink()
    assert tool.run("status")[0] == 0


def journal(tool: Tool) -> list[dict[str, object]]:
    """The lines of `replacements.jsonl` (ADR-082 section 9.14)."""
    path = tool.home / "replacements.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_pair_again_is_refused_unless_replaced_on_purpose_with_a_reason(tool: Tool, hub: HubFake) -> None:
    """ADR-082 section 9.14: a second `pair` on a paired computer never replaces its agent silently."""
    user = hub.add_user()
    first = pair_user(tool, hub, user)
    pairings, state = len(hub.bodies), (tool.home / "state.json").read_text()
    refused = tool.run("pair", "--hub", hub.origin, "--name", "Claude Code")[1]
    assert (refused["error"], refused["agent_id"]) == ("already_paired", first["agent_id"])
    assert "--replace" in refused["next"]
    # nothing reached the hub and nothing changed here
    assert (len(hub.bodies), (tool.home / "state.json").read_text()) == (pairings, state)
    assert hub.agents[first["agent_id"]].state == "active"
    for extra in (
        ["--replace"],
        ["--reason", "new keychain"],
        ["--replace", "--reason", ""],
        ["--replace", "--reason", "two\nlines"],
        ["--replace", "--reason", "x" * (pairing.REASON_MAX + 1)],
        # each fits on its own, but the reason in front of the message makes the request's message too long
        ["--replace", "--reason", "r" * 150, "--message", "m" * 400],
    ):
        wrong = tool.run("pair", "--hub", hub.origin, *extra)[1]
        assert (wrong["error"], wrong["reason"]) == ("invalid_argument", "replace_reason"), extra
        assert "--reason" in wrong["next"]
    # on purpose: the page shows the reason before the personal message, the journal keeps it
    run, link = start_pair(tool, hub, "--replace", "--reason", "new keychain", "--message", "hi")
    assert link["t"] == "Replaces the agent paired on this computer: new keychain | hi"
    assert post_form(int(link["c"]), browser_confirms(hub, user, link))[0] == 303
    second = run.join()
    assert second["ok"] is True, second
    assert not (tool.keychain / f"agent-platform__{first['agent_id']}").exists()
    assert json.loads((tool.home / "state.json").read_text())["agent_id"] == second["agent_id"]
    [line] = journal(tool)
    assert {key: line[key] for key in ("replaced", "agent_id", "reason")} == {
        "replaced": first["agent_id"],
        "agent_id": second["agent_id"],
        "reason": "new keychain",
    }
    assert stat.S_IMODE((tool.home / "replacements.jsonl").stat().st_mode) == 0o600
    # a damaged state is still a pairing of this computer: refused without an agent ID, replaced on purpose
    (tool.home / "state.json").write_text("{not json")
    damaged = tool.run("pair", "--hub", hub.origin)[1]
    assert damaged["error"] == "already_paired"
    assert "agent_id" not in damaged
    third = pair_user(tool, hub, user, "--replace", "--reason", "state damaged")
    assert json.loads((tool.home / "state.json").read_text())["agent_id"] == third["agent_id"]
    # journaled as well, with the reason; the damaged state named no agent
    last = journal(tool)[-1]
    assert (last["replaced"], last["agent_id"], last["reason"]) == (None, third["agent_id"], "state damaged")


def test_reason_rules_and_the_message_of_a_replacement() -> None:
    assert pairing.valid_reason("a" * pairing.REASON_MAX)
    assert not pairing.valid_reason("tab\there")
    assert not pairing.valid_reason("del\x7f")
    assert pairing.with_reason(None, None) is None
    assert pairing.with_reason("hi", None) == "hi"
    assert pairing.with_reason(None, "why") == "Replaces the agent paired on this computer: why"


def test_no_browser_prints_the_link(tool: Tool, hub: HubFake, capsys: pytest.CaptureFixture[str]) -> None:
    user = hub.add_user()
    seen: list[int] = []

    def fake_listen(pair: pairing.Pairing, ready: Callable[[int], None], timeout: float | None = None) -> None:
        ready(4242)
        seen.append(1)
        raise PlatformError("pairing_timeout")

    original = pairing.listen
    pairing.listen = fake_listen  # type: ignore[assignment]
    try:
        code, document = tool.run("pair", "--hub", hub.origin, "--no-browser")
    finally:
        pairing.listen = original
    assert code == 1
    assert document["error"] == "pairing_timeout"
    assert "/connect#p=" in capsys.readouterr().err
    assert tool.opened() == []
    assert user.id not in json.dumps(document)


def test_pair_puts_the_message_into_the_link(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    text = "Hallo <b>Ada</b> \u2013 siehe https://example.com"
    run, link = start_pair(tool, hub, "--message", f" {text} ")
    assert link["t"] == text
    assert post_form(int(link["c"]), browser_confirms(hub, user, link))[0] == 303
    result = run.join()
    assert result["ok"] is True, result
    assert "&t=" in result["link"]
    # the message travels in the fragment only, never to the hub
    assert all(b"siehe" not in body for body in hub.bodies)


@pytest.mark.parametrize(
    "variant",
    ["get", "host", "foreign", "short_r", "type", "path", "dup", "empty", "bad_k", "bad_u", "extra", "binary"],
)
def test_bad_requests_do_not_end_the_wait(tool: Tool, hub: HubFake, variant: str) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    port = int(link["c"])
    fields = browser_confirms(hub, user, link)
    bad: dict[str, str] | str = dict(fields)
    kwargs: dict[str, str] = {}
    if variant == "get":
        kwargs["method"] = "GET"
    elif variant == "host":
        kwargs["host"] = f"localhost:{port}"
    elif variant == "foreign":
        bad = {**fields, "p": "01a1ee56-5e00-7242-9e24-f87629ad2977"}
    elif variant == "short_r":
        bad = {**fields, "r": b64u_encode(b"x" * 16)}
    elif variant == "type":
        kwargs["content_type"] = "text/plain"
    elif variant == "path":
        kwargs["path"] = "/agent-pairing?x=1"
    elif variant == "dup":
        bad = "p=" + fields["p"] + "&p=" + fields["p"] + "&r=" + fields["r"] + "&k=" + fields["k"]
    elif variant == "empty":
        bad = ""
    elif variant == "bad_k":
        bad = {**fields, "k": "!!"}
    elif variant == "bad_u":
        bad = {**fields, "u": "not-a-uuid"}
    elif variant == "extra":
        bad = {**fields, "z": "1"}
    else:
        bad = "p=%ff%fe"
    status, headers = post_form(port, bad, **kwargs)
    assert status == 404
    assert not any(name.lower().startswith("access-control") for name in headers)
    assert headers.get("Content-Length") == "0"
    assert run.thread.is_alive()
    status, _ = post_form(port, fields)
    assert status == 303
    assert run.join()["ok"] is True


def test_bad_content_length_is_refused(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    port = int(link["c"])
    for length in ("x", "99999"):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.putrequest("POST", "/agent-pairing", skip_host=True)
        connection.putheader("Host", f"127.0.0.1:{port}")
        connection.putheader("Content-Type", "application/x-www-form-urlencoded")
        connection.putheader("Content-Length", length)
        connection.endheaders()
        assert connection.getresponse().status == 404
        connection.close()
    assert post_form(port, browser_confirms(hub, user, link))[0] == 303
    assert run.join()["ok"] is True


def test_wrong_secret_is_refused_by_the_hub_and_the_wait_goes_on(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    wrong = {**fields, "r": b64u_encode(secrets.token_bytes(32))}
    assert post_form(int(link["c"]), wrong)[0] == 404
    assert hub.agents[link["p"]].misses == 1
    assert post_form(int(link["c"]), fields)[0] == 303
    assert run.join()["ok"] is True


def test_handover_without_user_fails(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    del fields["u"]
    status, headers = post_form(int(link["c"]), fields)
    assert status == 303
    assert headers["Location"] == f"{hub.origin}/settings?agent=failed"
    result = run.join()
    assert result["error"] == "pairing_failed"
    assert result["reason"] == "user_id_missing"
    assert not (tool.home / "state.json").exists()


def test_substituted_bundle_fails(tool: Tool, hub: HubFake) -> None:
    user, other = hub.add_user(), hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    # a hub that put an identity of its choosing into the row cannot seal it under k (it lacks r)
    row = hub.agents[link["p"]]
    row.bundle_ct = agent_crypto.seal_identity(row.kem, secrets.token_bytes(32), row.id, user.id, other.identity)
    headers = post_form(int(link["c"]), fields)[1]
    assert headers["Location"].endswith("?agent=failed")
    result = run.join()
    assert (result["error"], result["reason"]) == ("pairing_failed", "identity_mismatch")
    assert not (tool.home / "state.json").exists()


def test_me_must_match_the_identity(tool: Tool, hub: HubFake) -> None:
    user, other = hub.add_user(), hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    hub.hooks[("GET", "/v1/me")] = lambda body, request: (
        200,
        {"user_id": user.id, "identity": other.identity.public()},
    )
    assert post_form(int(link["c"]), fields)[1]["Location"].endswith("?agent=failed")
    assert run.join()["error"] == "pairing_failed"


def test_claim_answer_for_another_agent_fails(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    original = hub.r_claim

    def claim(request: object, body: object) -> tuple[int, object]:
        status, answer = original(request, body)  # type: ignore[arg-type]
        return status, {**answer, "agent_id": "01a1ee56-5e00-7242-9e24-f87629ad2977"}

    hub.override("r_claim", claim)
    assert post_form(int(link["c"]), fields)[1]["Location"].endswith("?agent=failed")
    assert run.join()["error"] == "pairing_failed"


def test_me_refused_after_the_claim(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    hub.hooks[("GET", "/v1/me")] = lambda body, request: (503, {"error": "unavailable"})
    assert post_form(int(link["c"]), fields)[1]["Location"].endswith("?agent=failed")
    result = run.join()
    assert result["error"] == "hub_refused"


def test_platform_root_mismatch_fails(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    fields = {**browser_confirms(hub, user, link), "k": b64u_encode(secrets.token_bytes(32))}
    assert post_form(int(link["c"]), fields)[1]["Location"].endswith("?agent=failed")
    assert run.join()["reason"] == "platform_root_mismatch"


def test_claim_refused_otherwise_ends_the_pairing(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    run, link = start_pair(tool, hub)
    fields = browser_confirms(hub, user, link)
    hub.hooks[("POST", "/v1/agent/claim")] = lambda body, request: (404, {"error": "pairing_unknown"})
    assert post_form(int(link["c"]), fields)[1]["Location"].endswith("?agent=failed")
    assert run.join()["hub_error"] == "pairing_unknown"


def test_timeout(tool: Tool, hub: HubFake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pairing, "PAIRING_TIMEOUT_S", 0.3)
    monkeypatch.setattr(pairing, "POLL_S", 0.05)
    code, document = tool.run("pair", "--hub", hub.origin)
    assert (code, document["error"]) == (1, "pairing_timeout")
    assert "ssh -L" in document["next"]
    # the redirect file the browser was given is gone when the wait ends without a pairing as well
    [opened] = wait_for(tool.opened)
    assert opened.startswith("file://")
    assert list(tool.home.glob("pair-*.html")) == []


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["--hub", "ftp://x"], "invalid_argument"),
        (["--hub", "http://127.0.0.1:1", "--name", " padded"], "invalid_argument"),
        (["--hub", "http://127.0.0.1:1", "--message", "a\u202eb"], "invalid_argument"),
        (["--hub", "http://127.0.0.1:1", "--message", "x" * 501], "invalid_argument"),
        (["--hub", "http://127.0.0.1:1", "--message", "  "], "invalid_argument"),
        (["--hub", "http://127.0.0.1:1"], "hub_unreachable"),
    ],
)
def test_pair_argument_and_network_errors(tool: Tool, argv: list[str], error: str) -> None:
    assert tool.run("pair", *argv)[1]["error"] == error


@pytest.mark.parametrize("config", [{"hub_key": {"id": "x", "public_key": "!"}}, {}])
def test_config_without_hub_key(tool: Tool, hub: HubFake, config: dict[str, object]) -> None:
    hub.hooks[("GET", "/v1/config")] = lambda body, request: (200, config)
    assert tool.run("pair", "--hub", hub.origin)[1]["reason"] == "response_invalid"


def test_pairing_answer_must_name_the_pairing(tool: Tool, hub: HubFake) -> None:
    hub.hooks[("POST", "/v1/agent-pairings")] = lambda body, request: (200, {"pairing_id": "other"})
    assert tool.run("pair", "--hub", hub.origin)[1]["reason"] == "response_invalid"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ((429, {"error": "rate_limited"}), {"error": "hub_refused", "hub_error": "rate_limited", "status": 429}),
        ((500, {"error": "Traceback: secret"}), {"error": "hub_refused", "reason": "response_invalid"}),
        ((200, ["not", "an", "object"]), {"error": "hub_refused", "reason": "response_invalid"}),
    ],
)
def test_anonymous_refusals(tool: Tool, hub: HubFake, answer: tuple[int, object], expected: dict[str, object]) -> None:
    hub.hooks[("POST", "/v1/agent-pairings")] = lambda body, request: answer
    document = tool.run("pair", "--hub", hub.origin)[1]
    assert {key: document.get(key) for key in expected} == expected
    assert "secret" not in json.dumps(document)


def test_open_browser_failure_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pairing.open_browser({"AGENT_PLATFORM_BROWSER": str(tmp_path / "missing")}, "http://127.0.0.1:1/connect#x")
    assert "could not be started" in capsys.readouterr().err


def test_default_browser() -> None:
    assert pairing.default_browser("darwin") == "open"
    assert pairing.default_browser("linux") == "xdg-open"


def test_parse_form() -> None:
    pairing_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    r, k = b64u_encode(b"r" * 32), b64u_encode(b"k" * 32)
    assert pairing.parse_form(f"p={pairing_id}&r={r}&k={k}".encode(), pairing_id) == pairing.Handover(
        b"r" * 32, k, None
    )
    assert pairing.parse_form(b"\xff", pairing_id) is None
    assert pairing.parse_form(b"p", pairing_id) is None


def test_a_pairing_with_a_reason_remembers_the_agent_stored_when_it_started(tmp_path: Path) -> None:
    """`Pairing.replacing` (ADR-082 section 9.14): the only agent the pairing may later journal as replaced."""
    home = Home(tmp_path / "h", "/nonexistent", False)
    assert pairing.Pairing(home, "http://127.0.0.1:1", "n", "h", reason="new key").replacing is None
    home.save({"agent_id": "a1", "key_store": "file"})
    assert pairing.Pairing(home, "http://127.0.0.1:1", "n", "h").replacing is None
    assert pairing.Pairing(home, "http://127.0.0.1:1", "n", "h", reason="new key").replacing == "a1"


def test_redirect_path_is_random_and_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The redirect file of one wait: a fresh random name in the state directory, with a `file://` URI also for a
    relative state directory."""
    monkeypatch.chdir(tmp_path)
    home = Home(Path("relative-home"), "/nonexistent", False)
    first, second = pairing.redirect_path(home, "pair"), pairing.redirect_path(home, "pair")
    assert first.is_absolute()
    assert first.parent == tmp_path / "relative-home"
    assert first.name.startswith("pair-")
    assert first.suffix == ".html"
    assert first != second
    assert first.as_uri() == f"file://{tmp_path}/relative-home/{first.name}"


def test_listener_binds_loopback_only(tmp_path: Path) -> None:
    home = Home(tmp_path / "h", "/nonexistent", False)
    pair = pairing.Pairing(home, "http://127.0.0.1:1", "n", "h")
    ports: list[int] = []

    def ready(port: int) -> None:
        ports.append(port)

    with pytest.raises(PlatformError) as stopped:
        pairing.listen(pair, ready, timeout=0.0)
    assert stopped.value.code == "pairing_timeout"
    assert ports
    assert ports[0] > 0


def test_an_idle_connection_never_holds_the_pairing_past_its_deadline(tmp_path: Path) -> None:
    """A connection that sends nothing gets at most the time left (`pairing.serve_loopback`); before, the listener's
    `handle_request` blocked on it without a bound and the pairing never timed out."""
    home = Home(tmp_path / "h", "/nonexistent", False)
    pair = pairing.Pairing(home, "http://127.0.0.1:1", "n", "h")
    idle: list[socket.socket] = []

    def ready(port: int) -> None:
        idle.append(socket.create_connection(("127.0.0.1", port)))

    started = time.monotonic()
    with pytest.raises(PlatformError) as stopped:
        pairing.listen(pair, ready, timeout=1.0)
    assert stopped.value.code == "pairing_timeout"
    assert time.monotonic() - started < 5
    idle[0].close()
