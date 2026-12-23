"""L4 of ADR-2020: no process start and no network call of the launcher without a deadline.

The source holds exactly one process start (lima/run.go), which kills its process group at a timer; every HTTP
request is built with a context that carries a timeout in the same function; the HTTP client has a dialer with a
timeout and Go's own resolver; there is no package-level HTTP helper, no raw socket and no DNS call outside the dialer.
"""

from __future__ import annotations

import re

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
    found = {}
    for part in parts:
        match = re.match(r"func (?:\([^)]*\)\s*)?(\w+)", part)
        if match:
            found[match.group(1)] = part
    return found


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
    for path, text in go_files().items():
        for name, body in functions(text).items():
            if "c.request(" in body or "c.requestTo(" in body or "http.NewRequest" in body:
                if name in ("request", "requestTo"):
                    assert "http.NewRequestWithContext(ctx" in body, path
                    continue
                assert "context.WithTimeout(ctx" in body, (path, name)
            assert "http.NewRequest(" not in body, (path, name)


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
    calls = re.findall(r"a\.Lima\.Run\(ctx, step\(ctx, (\w+)\)", agent)
    assert sorted(set(calls)) == ["CreateDeadline", "DeleteDeadline", "StartDeadline", "StopDeadline"]
    assert "step(ctx, FetchDeadline)" in agent
    # the order's whole deadline lies within the hub's grace for a result (agent_hub.launcher.orders.RESULT_GRACE_S)
    assert int(re.search(r"OrderDeadline = (\d+) \* time.Second", agent).group(1)) < 900  # type: ignore[union-attr]
