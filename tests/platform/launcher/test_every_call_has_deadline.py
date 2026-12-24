"""L4 of ADR-2020: no process start and no network call of the launcher without a deadline.

The source holds exactly one process start (lima/run.go), whose deadline begins before its admission and holds through
its start and its record, which kills its process group at that deadline and waits for its end within a bound,
which confirms the group gone within a bound before its place of the budget is given back, and none after its
context ended; every HTTP request is built with a context that carries a timeout in the same function; the HTTP
client has a dialer with a timeout and Go's own resolver; there is no package-level HTTP helper, no raw socket and no
DNS call outside the dialer.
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
"""The call's deadline, which must begin before its admission and its start."""
ADMISSION = "release, err := r.Budget.Wait(ctx)"
"""The admission of the call by the spawn budget, within the call's deadline."""
LAUNCHED = "go r.launch(ctx, command, release, started, recorded, done, settled)"
"""The call's way beside Run - its start, its record, the wait for its leader and the settle of its group."""
LAUNCH = re.compile(
    r"\tif err := begin\(command\); err != nil \{\n"
    r"(?:[ \t]*\n)*"
    r"\t\trelease\(\)\n"
    r"\t\tclose\(settled\)\n"
    r"\t\tstarted <- begun\{err: err\}\n"
    r"\t\treturn\n"
    r"\t\}\n"
    r"\tgroup := command\.Process\.Pid\n"
    r"\tstarted <- begun\{group: group\}\n"
    r"\tif ctx\.Err\(\) != nil \{\n"
    r"(?:[ \t]*\n)*"
    r"\t\t_ = endGroup\(group\)\n"
    r"\t\}\n"
    r"(?:[ \t]*\n)*"
    r"\trecord, recordErr := r\.record\(group\)\n"
    r"\trecorded <- recordErr\n"
    r"\tif recordErr != nil \|\| ctx\.Err\(\) != nil \{\n"
    r"\t\t_ = endGroup\(group\)\n"
    r"\t\}\n"
    r"\terr := command\.Wait\(\)\n"
    r"\tgone := settle\(group, record\)\n"
    r"\tif gone \{\n"
    r"\t\trelease\(\)\n"
    r"\t\tclose\(settled\)\n"
    r"\t\}\n"
    r"\tdone <- finished\{err: err, gone: gone\}\n"
)
"""launch hands the start over before it reads the deadline, ends the group itself when the deadline passed by the
hand-over - before the record, which may stall - and when the record failed or the deadline passed by then, and gives
the place of the budget back - and marks the call settled - only once its group is confirmed gone; the place of a group
whose end is not established stays taken. The comments of the source are gone, their lines stay empty."""
BEGIN = re.compile(r"^\tbegin\s+= \(\*exec\.Cmd\)\.Start$", re.M)
"""begin, the start of the call's command, is the standard library's start itself (the tests replace it)."""
STALLED = (
    re.compile(
        r"\tcase !known:\n(?:[ \t]*\n)*\t\tr\.expired\(\)\n"
        r"\t\treturn output\.String\(\), settledOr\(errStalled, settled\)\n"
    ),
    re.compile(
        r"\tcase <-ctx\.Done\(\):\n(?:[ \t]*\n)*\t\t_ = endGroup\(group\)\n\t\tr\.expired\(\)\n"
        r"\t\treturn output\.String\(\), settledOr\(errStalled, settled\)\n"
    ),
)
"""A start or a record that outlasts the deadline fails the call at it: a start Run gave up on is ended by launch, and
the group of a record that stalls is killed at once; either is Unsettled until launch confirmed its group gone."""
DEADLINE_BRANCH = re.compile(
    r"\tselect \{\n"
    r"\tcase end := <-done:\n"
    r"\t\treturn r\.outcome\(ctx, end, output, settled\)\n"
    r"\tcase <-ctx\.Done\(\):\n"
    r"\t\}\n"
    r"(?:[ \t]*\n)*"
    r"\t_ = endGroup\(group\)\n"
    r"\tr\.expired\(\)\n"
    r"\tend, ended := awaitEnd\(done\)\n"
    r"\treturn output\.String\(\), settledOr\(deadlineError\(end, ended\), settled\)\n"
)
"""The deadline of a call: a leader that ended is the call's outcome (OUTCOME), and when the context (the call's own
deadline within its order's) ends first, the whole group is killed and its end awaited within a bound (awaitEnd)."""
OUTCOME = re.compile(
    r"\tif ctx\.Err\(\) == nil \{\n"
    r"(?:[ \t]*\n)*"
    r"\t\ttext, err := r\.ended\(end\.err, output\)\n"
    r"\t\tif err == nil && !end\.gone \{\n"
    r"\t\t\terr = ErrLingered\n"
    r"\t\t\}\n"
    r"\t\treturn text, settledOr\(err, settled\)\n"
    r"\t\}\n"
    r"(?:[ \t]*\n)*"
    r"\tr\.expired\(\)\n"
    r"\treturn output\.String\(\), settledOr\(deadlineError\(end, true\), settled\)\n"
)
"""The outcome of a call whose leader ended: within the deadline the call's result - a failure (ErrLingered) when its
group was not confirmed gone -, after it a deadline failure."""
RUN = "internal/lima/run.go"


def bound_divergences(bodies: dict[str, str]) -> list[str]:
    """Every bounded wait of lima/run.go that lost its bound or its kill: awaitStart, awaitEnd, settle's probe of the
    group and endGroup's kill."""
    found: list[str] = []
    if "timer := time.NewTimer(endLimit)" not in bodies.get("awaitStart", ""):
        found.append("awaitStart waits for a start without a bound")
    if "timer := time.NewTimer(2 * endLimit)" not in bodies.get("awaitEnd", ""):
        found.append("awaitEnd waits for the end without a bound")
    settle = bodies.get("settle", "")
    for needed in ("_ = endGroup(group)", "errors.Is(signal(-group, 0), syscall.ESRCH)", "time.Now().Before(limit)"):
        if needed not in settle:
            found.append(f"settle lacks {needed}")
    if "signal(-group, syscall.SIGKILL)" not in bodies.get("endGroup", ""):
        found.append("endGroup does not kill the group")
    return found


def start_divergences(files: dict[str, str]) -> list[str]:
    """Every way the Go sources (by path, without comments) leave L4's one process start: a start anywhere but in
    `launch` of the command `Run` of lima/run.go builds once, a start of that call without its own process group, the
    bound wait of its pipes or the command it names, a deadline that begins after the admission or the launch, a call
    admitted after its context ended, a launch that reads the deadline before it handed the start over or gives the
    budget's place back before the settle, a stalled start or record that does not fail the call, a deadline branch
    that does not kill the group or waits without a bound, a late leader taken for a result, and a bounded wait that
    lost its bound."""
    found: list[str] = []
    sites = [(path, match.start()) for path, text in files.items() for match in START.finditer(text)]
    if len(sites) != 1 or sites[0][0] != RUN:
        found.append(f"the starts of a program are {sites}, not one in {RUN}")
    bodies = functions(files.get(RUN, ""))
    run = bodies.get("Run", "")
    if len(START.findall(run)) != 1 or "command := exec.Command(r.Limactl, args...)" not in run:
        found.append("Run does not build the limactl command exactly once by exec.Command")
    for needed in ("Setpgid: true", "command.WaitDelay = WaitDelay", "case errors.Is(err, spawn.ErrEnded):"):
        if needed not in run:
            found.append(f"Run lacks {needed}")
    if not 0 <= run.find(DEADLINE) < run.find(ADMISSION) < run.find(LAUNCHED):
        found.append("the call's deadline does not begin before its admission and its launch")
    launch = bodies.get("launch", "")
    if not LAUNCH.search(launch) or launch.count("begin(command)") != 1:
        found.append("launch does not hand the start over, end a group past its deadline and settle before release")
    if not BEGIN.search(files.get(RUN, "")):
        found.append("begin is not the standard library's start of a command")
    starts = [
        (path, name) for path, text in files.items() for name, body in functions(text).items() if "begin(" in body
    ]
    if starts != [(RUN, "launch")]:
        found.append(f"the calls of begin are {starts}, not one in launch")
    if not all(branch.search(run) for branch in STALLED):
        found.append("a start or a record that outlasts the deadline does not fail the call")
    if not DEADLINE_BRANCH.search(run) or run.count("<-done") != 1:
        found.append("the deadline branch of Run does not kill the group, or waits without a bound")
    if not OUTCOME.search(bodies.get("outcome", "")):
        found.append("a late leader is taken for a result, or a group that lives on for a success")
    return found + bound_divergences(bodies)


def test_the_one_process_start_kills_its_group_at_its_deadline() -> None:
    assert start_divergences(go_files()) == []


ALTERATIONS = {
    "a second start in Run": (
        "\tcommand := exec.Command(r.Limactl, args...)\n",
        "\tcommand := exec.Command(r.Limactl, args...)\n\t_ = exec.Command(r.Limactl).Run()\n",
    ),
    "a deadline without its kill": (
        "\t_ = endGroup(group)\n\tr.expired()\n\tend, ended := awaitEnd(done)\n",
        "\tr.expired()\n\tend, ended := awaitEnd(done)\n",
    ),
    "a wait without a bound": ("\tend, ended := awaitEnd(done)\n", "\t<-done\n\tend, ended := awaitEnd(done)\n"),
    "a deadline after the admission": (
        "\t" + DEADLINE + "\n\tdefer cancel()\n\t" + ADMISSION + "\n",
        "\t" + ADMISSION + "\n\t" + DEADLINE + "\n\tdefer cancel()\n",
    ),
    "a call after its context ended": ("\tcase errors.Is(err, spawn.ErrEnded):\n", "\tcase false:\n"),
    "a start without its group": ("Setpgid: true", "Setpgid: false"),
    "a stalled record without its kill": (
        "\t\t_ = endGroup(group)\n\t\tr.expired()\n\t\treturn output.String(), settledOr(errStalled, settled)\n",
        "\t\tr.expired()\n\t\treturn output.String(), settledOr(errStalled, settled)\n",
    ),
    "a stalled start taken for a failed one": ("\tcase !known:\n", "\tcase false:\n"),
    "a launch that does not end a group past its deadline": (
        "if recordErr != nil || ctx.Err() != nil {",
        "if recordErr != nil {",
    ),
    "a late start ended only after its record": (
        "\tstarted <- begun{group: group}\n\tif ctx.Err() != nil {\n",
        "\tstarted <- begun{group: group}\n\tif false {\n",
    ),
    "a second start in launch": (
        "\tgroup := command.Process.Pid\n",
        "\tgroup := command.Process.Pid\n\t_ = begin(command)\n",
    ),
    "a start that is not the standard library's": ("= (*exec.Cmd).Start", "= (*exec.Cmd).Run"),
    "a place given back before the settle": (
        "\tgone := settle(group, record)\n\tif gone {\n\t\trelease()\n",
        "\trelease()\n\tgone := settle(group, record)\n\tif gone {\n",
    ),
    "a place given back for a group not confirmed gone": (
        "\tif gone {\n\t\trelease()\n\t\tclose(settled)\n\t}\n",
        "\trelease()\n\tif gone {\n\t\tclose(settled)\n\t}\n",
    ),
    "a group that lives on taken for a success": ("\t\t\terr = ErrLingered\n", ""),
    "a late leader taken for a result": (
        "\tr.expired()\n\treturn output.String(), settledOr(deadlineError(end, true), settled)\n",
        "\treturn r.ended(end.err, output)\n",
    ),
    "a leader's end not taken by its outcome": (
        "\t\treturn r.outcome(ctx, end, output, settled)\n",
        "\t\treturn output.String(), nil\n",
    ),
    "a settle without its probe": ("errors.Is(signal(-group, 0), syscall.ESRCH)", "true"),
    "an end awaited without a bound": ("time.NewTimer(2 * endLimit)", "time.NewTimer(1 << 62)"),
    "a start awaited without a bound": ("timer := time.NewTimer(endLimit)", "timer := time.NewTimer(1 << 62)"),
    "a group that is never killed": ("signal(-group, syscall.SIGKILL); err != nil", "error(nil); err != nil"),
}
"""Each alteration of lima/run.go the start guard must find: the text it replaces, found once, and its replacement."""


def test_the_start_guard_finds_each_divergence() -> None:
    """The guard is a function of the source text: a further start in run.go, in Run or in another file, and each
    alteration of ALTERATIONS fail it."""
    files = go_files()
    run = files[RUN]
    altered = {
        "one more in run.go": {**files, RUN: run + '\nfunc other() {\n\t_ = exec.Command("x").Run()\n}\n'},
        "a start in another file": {**files, "internal/host/other.go": "func x() { os.StartProcess(p, nil, nil) }\n"},
    }
    for name, (part, replacement) in ALTERATIONS.items():
        assert run.count(part) == 1, (name, part)
        altered[name] = {**files, RUN: run.replace(part, replacement)}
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
