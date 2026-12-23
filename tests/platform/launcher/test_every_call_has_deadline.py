"""L4 of ADR-2020: no process start and no network call of the launcher without a deadline.

The source holds exactly one process start (lima/run.go), whose deadline begins before the start and which kills its
process group at that deadline and waits for its end within a bound, and none after its context ended; every HTTP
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


START = re.compile(r"\b(?:exec\.Command(?:Context)?|os\.StartProcess|syscall\.(?:ForkExec|StartProcess|Exec))\(")
"""Every way of Go's standard library to start a program."""
DEADLINE = "ctx, cancel := context.WithTimeout(ctx, timeout)"
"""The call's deadline, which must begin before its start."""
DEADLINE_BRANCH = re.compile(
    r"\tselect \{\n"
    r"\tcase err := <-done:\n"
    r"(?:[ \t]*\n)*"
    r"\t\tsettle\(group, record\)\n"
    r"\t\treturn r\.ended\(err, output\)\n"
    r"\tcase <-ctx\.Done\(\):\n"
    r"\t\}\n"
    r"(?:[ \t]*\n)*"
    r"\tended := stop\(group, record, done\)\n"
)
"""The deadline of a call: when its context (its own deadline within its order's) ends first, the statement after the
wait ends the whole group through stop; a leader that ended leaves nothing of its group (settle). The comments of the
source are gone, their lines stay empty."""
STOP = re.compile(
    r"\t_ = endGroup\(group\)\n"
    r"\ttimer := time\.NewTimer\(endLimit\)\n"
    r"\tdefer timer\.Stop\(\)\n"
    r"\tselect \{\n"
    r"\tcase <-done:\n"
    r"\t\tsettle\(group, record\)\n"
    r"\t\treturn true\n"
    r"\tcase <-timer\.C:\n"
    r"\t\treturn false\n"
    r"\t\}\n"
)
"""stop kills the group first and then waits for its leader at most endLimit."""
RUN = "internal/lima/run.go"


def start_divergences(files: dict[str, str]) -> list[str]:
    """Every way the Go sources (by path, without comments) leave L4's one process start: a start anywhere but once in
    `Run` of lima/run.go, a start of that call without its own process group, the bound wait of its pipes or the
    command it names, a deadline that begins after the start, a call admitted after its context ended, a deadline branch
    that does not end the group through stop, a wait for the call's end without a bound, and a stop that does not kill
    the group before its bounded wait."""
    found: list[str] = []
    sites = [(path, match.start()) for path, text in files.items() for match in START.finditer(text)]
    if len(sites) != 1 or sites[0][0] != RUN:
        found.append(f"the starts of a program are {sites}, not one in {RUN}")
    bodies = functions(files.get(RUN, ""))
    run = bodies.get("Run", "")
    if len(START.findall(run)) != 1 or "command := exec.Command(r.Limactl, args...)" not in run:
        found.append("Run does not start limactl exactly once by exec.Command")
    for needed in ("Setpgid: true", "command.WaitDelay = WaitDelay", "case errors.Is(err, spawn.ErrEnded):"):
        if needed not in run:
            found.append(f"Run lacks {needed}")
    if not 0 <= run.find(DEADLINE) < run.find("command.Start()"):
        found.append("the call's deadline does not begin before its start")
    if not DEADLINE_BRANCH.search(run) or run.count("<-done") != 1:
        found.append("the deadline branch of Run does not end the group through stop, or waits without a bound")
    if not STOP.search(bodies.get("stop", "")) or "signal(-group, syscall.SIGKILL)" not in bodies.get("endGroup", ""):
        found.append("stop does not kill the group before its bounded wait")
    return found


def test_the_one_process_start_kills_its_group_at_its_deadline() -> None:
    assert start_divergences(go_files()) == []


def test_the_start_guard_finds_each_divergence() -> None:
    """The guard is a function of the source text: a second start elsewhere in run.go or in Run itself, a start in
    another file, a stop without its kill, a wait without a bound, a deadline that begins after the start and a call
    admitted after its context ended each fail it - the stop without its kill although endGroup still holds the kill."""
    files = go_files()
    run = files[RUN]
    start = "\tcommand := exec.Command(r.Limactl, args...)\n"
    kill = "\t_ = endGroup(group)\n\ttimer := time.NewTimer(endLimit)\n"
    stop = "\tended := stop(group, record, done)\n"
    deadline = "\t" + DEADLINE + "\n"
    ended = "\tcase errors.Is(err, spawn.ErrEnded):\n"
    leader = "\tgroup := command.Process.Pid\n"
    for part in (start, kill, stop, deadline, ended, leader):
        assert run.count(part) == 1, part
    altered = {
        "one more in run.go": {**files, RUN: run + '\nfunc other() {\n\t_ = exec.Command("x").Run()\n}\n'},
        "a second start in Run": {**files, RUN: run.replace(start, start + "\t_ = exec.Command(r.Limactl).Run()\n")},
        "a start in another file": {**files, "internal/host/other.go": "func x() { os.StartProcess(p, nil, nil) }\n"},
        "a stop without its kill": {**files, RUN: run.replace(kill, "\ttimer := time.NewTimer(endLimit)\n")},
        "a wait without a bound": {**files, RUN: run.replace(stop, "\t<-done\n" + stop)},
        "a deadline after the start": {**files, RUN: run.replace(deadline, "").replace(leader, leader + deadline)},
        "a call after its context ended": {**files, RUN: run.replace(ended, "\tcase false:\n")},
        "a start without its group": {**files, RUN: run.replace("Setpgid: true", "Setpgid: false")},
    }
    assert "signal(-group, syscall.SIGKILL)" in altered["a stop without its kill"][RUN]
    for name, sources in altered.items():
        assert start_divergences(sources), name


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
