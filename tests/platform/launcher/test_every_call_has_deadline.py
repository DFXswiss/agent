"""L4 of ADR-2020: no process start and no network call of the launcher without a deadline.

The source holds exactly one process start (lima/run.go), which kills its process group at a timer; every HTTP
request is built with a context that carries a timeout in the same function; the HTTP client has a dialer with a
timeout and Go's own resolver; there is no package-level HTTP helper, no raw socket and no DNS call outside the dialer.
"""

from __future__ import annotations

import re

from agent_hub.launcher.orders import RESULT_GRACE_S
from tests.platform.launcher.source import go_files

NETWORK_HELPERS = (
    "http.Get(",
    "http.Post(",
    "http.Head(",
    "http.PostForm(",
    "http.DefaultClient",
    "http.DefaultTransport",
    "net.Dial(",
    "net.DialTimeout(",
    "net.LookupHost(",
    "net.LookupIP(",
    "net.ResolveTCPAddr(",
    "net.ResolveUDPAddr(",
    "tls.Dial(",
)


def functions(text: str) -> dict[str, str]:
    """The top-level functions of a Go file by name, each with its body (up to the next top-level declaration)."""
    parts = re.split(r"^(?=func )", text, flags=re.M)
    found: dict[str, str] = {}
    for part in parts:
        match = re.match(r"func (?:\([^)]*\)\s*)?(\w+)", part)
        if match:
            found[match.group(1)] = part
    return found


BUILDER_CALL = re.compile(r"\bc\.(\w+)\(ctx\b")
"""A call of a method of the client with the caller's context."""
DELEGATE = re.compile(r"^func [^{]*\{\s*return c\.(\w+)\(ctx, [^\n]*\)\s*\}\s*$")
"""A function whose whole body returns the call of another method with its own context (`request`)."""


def test_the_one_process_start_kills_its_group_at_a_timer() -> None:
    starts = {path: text for path, text in go_files().items() if "exec.Command" in text}
    assert list(starts) == ["internal/lima/run.go"]
    run = functions(starts["internal/lima/run.go"])["Run"]
    assert "Setpgid: true" in run
    assert "time.NewTimer(timeout)" in run
    assert "syscall.Kill(-group, syscall.SIGKILL)" in run
    assert "WaitDelay" in run
    assert "exec.CommandContext" not in run


def test_every_http_request_carries_a_timeout() -> None:
    """Every function that builds a request builds it with its context, and every function that has a request built -
    directly, or through a delegate that only passes its context on - first gives that context a timeout."""
    for path, text in go_files().items():
        bodies = functions(text)
        for name, body in bodies.items():
            assert "http.NewRequest(" not in body, (path, name)
        builders = {name for name, body in bodies.items() if "http.NewRequest" in body}
        for name in builders:
            assert "http.NewRequestWithContext(ctx" in bodies[name], (path, name)
        delegates: set[str] = set()
        for name, body in bodies.items():
            match = DELEGATE.match(body.strip())
            if match and match.group(1) in builders:
                delegates.add(name)
        builders |= delegates
        for name, body in bodies.items():
            called = set(BUILDER_CALL.findall(body)) & builders
            if called and name not in builders:
                assert "context.WithTimeout(ctx" in body, (path, name, called)
        if path == "internal/hub/client.go":
            # the client builds its requests in one place, behind which Call and Fetch set their deadlines
            assert builders == {"request", "requestTo"}, builders


def test_the_client_dials_with_a_timeout_and_go_s_own_resolver() -> None:
    client = go_files()["internal/hub/client.go"]
    new = functions(client)["New"]
    for needed in (
        "net.Resolver{PreferGo: true}",
        "Timeout: DialTimeout",
        "TLSHandshakeTimeout:",
        "ResponseHeaderTimeout:",
        "Proxy:                 nil",
        "http.ErrUseLastResponse",
    ):
        assert needed in new, needed


def test_no_network_helper_without_a_deadline() -> None:
    for path, text in go_files().items():
        for helper in NETWORK_HELPERS:
            assert helper not in text, (path, helper)


def test_every_order_and_step_has_its_deadline() -> None:
    agent = go_files()["internal/agent/agent.go"]
    assert "context.WithTimeout(ctx, OrderDeadline)" in functions(agent)["Execute"]
    calls = re.findall(r"a\.(?:Lima\.Run|first)\(ctx, step\(ctx, (\w+)\)", agent)
    assert sorted(set(calls)) == ["CreateDeadline", "DeleteDeadline", "StartDeadline", "StopDeadline"]
    # an order's first call passes its step's deadline on unchanged
    assert "a.Lima.Run(ctx, timeout, args...)" in functions(agent)["first"]
    assert "step(ctx, FetchDeadline)" in agent
    # the order's whole deadline lies within the hub's grace for a result (agent_hub.launcher.orders.RESULT_GRACE_S)
    order_deadline = re.search(r"OrderDeadline = (\d+) \* time.Second", agent)
    assert order_deadline
    assert int(order_deadline.group(1)) < RESULT_GRACE_S
