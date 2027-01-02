"""Every example of the lookup runs against the real hub (KOR-67, owner rules E-26 and E-19): what `search` and
`<command> --help` promise is what the tool and the hub accept.

Each command's `example` (`commands.Doc`, the text `search` shows) is run as written, with the identifiers of a
prepared account put in for its placeholders (`<org_id>`, `<wg_id>` …; an identifier this account has none of becomes
a well-formed unknown one), the optional parts `[…]` included, each alternative `a|b` run once and a `--wait` cut
to one second (as the `--timeout` of `task wait` and the default wait of the commands of `SHORT_WAIT`). Allowed are
success or a refusal on the merits with a `next` step; never `invalid_argument` (the tool refuses its own example),
`request_invalid` (the hub refuses what the tool sent) or `internal` (a crash). `recover` gets the recovery code of
an agent alone registered for it. The examples that cannot run here
stand in `EXCEPTIONS` with their reason; every entry names a command that exists, and the commands that change or
end the account run last (`LAST`); the ones that take the account's only organization run for an agent alone
(`ALONE`). An example that renames what later examples name is undone right after it
(`RESTORE`). The commands of `LIVE_SESSION` get a live session of the account for `<session_id>`, the ones of `OWN_FORM`
a value of their own form for the placeholder it names, the ones of `OWN_STDIN` a text of their own form on stdin and
the ones of `OWN_FILE` the file they name. The hub's limit of an agent is lifted, so no example is only
refused with `429 rate_limited`. The examples run in `PARTS` tests, each on a hub and account of its own, a group of
commands whole in one part (`parts`).
"""

from __future__ import annotations

import itertools
import re
import shlex
import time
import warnings
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.events import paging
from agent_hub.http import limits
from agent_platform import cli, coordinatorfigures, creds, lookup
from agent_runner.crypto.ids import uuid7
from tests.platform.tool.conftest import Tool, make_tool

from .support import RealHub, run_ok
from .test_alone import platform_invitation

# Commands whose example does not run in this suite, with the reason and where it is covered instead.
EXCEPTIONS = {
    "pair": "opens the user's browser and waits for the passkey (test_realhub: pairing on this and another computer)",
    "register": "opens the user's browser for the passkey of a new account (test_register, E2E-49)",
    "agents confirm": "needs the link and code of a remote pairing in progress (test_realhub, E2E-50)",
    "device add": "installs the execution service on this computer with administrator rights (E2E-56, own-device.md)",
    "device remove": "removes the execution service from this computer (E2E-56, own-device.md)",
    "claude service install": "installs a login item of this computer (test_claude)",
    "claude service remove": "removes the login item of this computer (test_claude)",
    "claude watch": "runs until it is stopped (test_claude)",
    "window log": "follows the task live until its window closes (test_window, test_window_realhub)",
    "claude login": "starts the Claude Code login, which a person approves in the browser (test_claude)",
    "claude setup-token": "starts `claude setup-token`, which a person approves in the browser (test_claude)",
    "community serve": "a server on stdin and stdout for a chat program (test_community)",
    "mcp": "a server on stdin and stdout for a chat program (test_mcp, test_realhub_mcp)",
    "install-connector": "writes the connector into the chat program's configuration of this computer (test_mcp)",
    "passkey add": "opens the user's browser for the new passkey (test_security)",
    "mailbox signin": "opens the user's browser for the sign-in at the mail provider and waits for its answer "
    "(test_mailsignin)",
    "workflow save": "reads the admin's workflow file of this computer (test_workflows_realhub)",
    "board save": "its `--columns` is a JSON list, whose brackets this suite reads as an optional part of the example "
    "(test_boards_realhub: a board saved with its columns, changed and archived)",
    "sprint save": "a new sprint needs a stored Scrum board, which the prepared account has none of: the hub refuses "
    "the unknown `<board_id>` at `/board_id` (test_sprints_realhub: sprints saved, planned, started and completed)",
    "task move": "names a status of a workflow of its own, which no topic of the prepared account uses: under the "
    "built-in default workflow every status name is unknown (test_workflows_realhub)",
    "host on": "serves the laptop bridge until it is switched off (test_hostbridge_realhub)",
    "vault telegram": "signs in at Telegram on this computer with the app's ID, the phone number and the code Telegram "
    "sends (test_vault_telegram)",
    "github connect": "would take the token of the GitHub CLI logged in on the computer of the test (test_devicereq)",
    "subscriptions add-many": "reads the user's file of subscriptions and mailboxes (test_subscriptions_parallel)",
    "mission set": "reads the document from a file of this computer (test_mission)",
    "task ci-rerun": "names a run of the platform's own CI, which the prepared account's task has none of: the tool "
    "refuses the unknown `<run>` itself (test_ci_start)",
    "optimize adopt": "takes the answer of a process analysis task, which this account has none of (test_optimize)",
    "telegram-prompt": "the guest's own command in the hosted orchestrator's session VM, its input from the guest and "
    "its hub requests through the relay (test_telegram_prompt, guest orchestrator test_telegram)",
}
# Commands whose example runs for an agent alone, with its one organization and workgroup put in: without `--org` and
# `--wg` the window commands and the milestone commands that name a milestone take the account's only organization
# (ADR-1049), and the account of the other examples is in several.
ALONE = (
    *("window install", "window new"),
    *("milestone show", "milestone edit", "milestone close", "milestone link-pr", "milestone unlink-pr"),
    *("milestone link-task", "milestone unlink-task", "milestone item add", "milestone item done"),
    "milestone item remove",
)
# Commands that change the account for the ones after them: run in this order at the end.
LAST = ("task view delete", "task close", "wg archive", "member remove", "org leave", "agents revoke", "recover")
# Commands whose example changes what the examples after it name: the example that puts it back, run right after it.
RESTORE = {
    "task view rename": 'agent-platform task view rename --org <org_id> --view "Security list" --name Security',
}
# Commands whose example waits for a device for its default `--wait` (`mac restore` 60 s for its answer, `browser open`
# 600 s until the sandbox's session has one), which the device double never gives: the wait is cut to one second, as a
# written `--wait` is (the wait itself is not under test).
SHORT_WAIT = ("mac restore", "browser open")
# The seconds after which an example is reported as slow (`SlowExample`), never failed (docs/a38.md): none needs more
# than about two, so a longer one waits for something this suite never gives, and a few of these would use up the time
# limit of their part. Measured, not read from the commands: a wait may be a default, an option of another name or fixed
# in the code.
LONGEST_EXAMPLE = 30.0
# Commands whose `<session_id>` is the live session of the account (`live_session`), not a well-formed unknown one:
# the hub refuses an unknown agent of a booking as `request_invalid` (`agent_hub.macbooking.routes`). The other
# examples keep an unknown session, which they refuse on the merits.
LIVE_SESSION = ("wg mac-booking",)
# Commands whose placeholder has a form of its own, unlike the ID of the same name in the other examples: the value put
# in for it there, well-formed and unknown.
CURSOR = paging.encode_cursor(datetime(2026, 12, 1, tzinfo=UTC), str(uuid7()))  # the hub's own form of a position
OWN_FORM = {
    "deploy sign": {"<request_id>": "a" * 64},  # the SHA-256 of a deploy request
    "workflow-run rerun": {"<run_id>": "4242"},  # a run of GitHub Actions
    "measure stop": {"<run_id>": str(uuid7())},
    "monitor list": {"<next_before>": CURSOR},
    "community mutes": {"<next_before>": CURSOR},
}
# Commands whose redirected file has a form of its own, unlike a prompt: its text, put in for `STDIN_TEXT`.
OWN_STDIN = {"browser run": '[{"do": "navigate", "url": "https://example.com"}]'}
# Commands whose example reads a file of this computer by its name: the test writes it and puts its path in.
OWN_FILE = {"browser upload": "report.pdf"}
REFUSED = {"invalid_argument", "internal"}
# `rate_limited`: the example did not run (the test lifts the agent's limit, so it never is a refusal on the merits)
HUB_REFUSED = {"request_invalid", "invalid_argument", "internal", "rate_limited"}
PLACEHOLDER = re.compile(r"<[^<>]*>|\$[A-Z][A-Z_]*|…|https://agent\.dfx\.swiss")
STDIN_TEXT = "An example text kor67."
# The examples run in this many parts, each a test of its own on a hub and account of its own, so no part comes near
# the time limit of a test (`timeout` of tests/platform/pytest.ini); all of them in one test took about 100 s.
PARTS = 4


def commands() -> dict[str, str]:
    """Every command with its example, in the order of the tree."""
    return {entry.command: entry.doc.example for entry in lookup.entries(cli.build_parser())}


def parts() -> list[list[str]]:
    """The commands that run, in `PARTS` parts: each group of commands (the first word) whole in one part, the
    largest groups first into the part with the fewest examples so far; in a part the commands in the order of the
    tree, the ones of `LAST` at its end in their order."""
    found = commands()
    groups: dict[str, list[str]] = {}
    for name in found:
        if name not in EXCEPTIONS:
            groups.setdefault(name.split()[0], []).append(name)
    size = {group: sum(len(variants(found[name])) for name in names) for group, names in groups.items()}
    held: list[set[str]] = [set() for _ in range(PARTS)]
    for group in sorted(groups, key=lambda group: (-size[group], group)):
        min(held, key=lambda part: (sum(size[name] for name in part), held.index(part))).add(group)
    made = []
    for part in held:
        names = [name for group in groups if group in part for name in groups[group]]
        made.append([name for name in names if name not in LAST] + [name for name in LAST if name in names])
    return made


# A choice in an example: `[--before X | --after Y]` or `open|closed` (words joined by `|`, not inside `<…>`).
CHOICE = re.compile(r"\[([^\[\]]*\s\|\s[^\[\]]*)\]|(?<![<\w-])[\w-]+(?:\|[\w-]+)+(?![\w>])")


def variants(example: str) -> list[str]:
    """The example with its optional parts, once with each alternative of its choices (the n-th run takes the n-th
    alternative of every choice, or its last). A repeatable argument (`<owner/name>...`, `[--tag X ...]`) runs once."""
    text = re.sub(r"(?:\s|(?<=>))\.\.\.(?=\]|\s|$)", "", example)
    choices = [
        (match.group(1) or match.group(0)).split(" | " if match.group(1) else "|") for match in CHOICE.finditer(text)
    ]
    parts = CHOICE.split(text)[::2] if choices else [text]
    width = max((len(found) for found in choices), default=1)
    made = []
    for index in range(width):
        picked = [found[min(index, len(found) - 1)] for found in choices]
        joined = "".join(itertools.chain.from_iterable(zip(parts, [*picked, ""], strict=True)))
        made.append(re.sub(r"\[([^\[\]]*)\]", r"\1", joined))
    return made


def split(example: str, values: dict[str, str]) -> tuple[list[str], str]:
    """The arguments after `agent-platform` and the text on stdin, with the placeholders put in."""

    def put(match: re.Match[str]) -> str:
        return values.get(match.group(0), str(uuid7()))

    # the piped text is taken before the placeholders are put in: a value may hold quotes (a JSON object)
    stdin = ""
    piped = re.match(r"printf '%s' (\"[^\"]*\"|\S+) \| (.*)", example)
    if piped:
        stdin, example = PLACEHOLDER.sub(put, shlex.split(piped.group(1))[0]), piped.group(2)
    # the wait itself is not under test (`--wait`, and `--timeout` of `task wait`)
    text = re.sub(r"--(wait|timeout) \d+", r"--\1 1", PLACEHOLDER.sub(put, example))
    redirected = re.search(r"\s+<\s+\S+$", text)
    if redirected:
        stdin, text = stdin or STDIN_TEXT, text[: redirected.start()]
    words = shlex.split(text)
    assert words[0] == "agent-platform", example
    return words[1:], stdin


def acceptable(code: int, document: dict[str, Any]) -> bool:
    if document.get("ok") is True:
        return code == 0
    return (
        document.get("error") not in REFUSED
        and document.get("hub_error") not in HUB_REFUSED
        and bool(document.get("next"))
    )


class SlowExample(UserWarning):
    """An example that took longer than `LONGEST_EXAMPLE`: reported with the test, not failed."""


def judged(
    tool: Tool, example: str, argv: list[str], stdin: str, clock: Callable[[], float] = time.monotonic
) -> list[str]:
    """Run an example: what is wrong with its answer, nothing when it is `acceptable`. One that takes longer than
    `LONGEST_EXAMPLE` is reported as `SlowExample`; one the time limit of the test stops is named in that failure."""
    started = clock()
    try:
        code, document = tool.run(*argv, stdin=stdin)
    except BaseException as error:
        error.add_note(f"The example that ran: {example}")
        raise
    seconds = clock() - started
    if seconds > LONGEST_EXAMPLE:
        warnings.warn(SlowExample(f"{example} took {seconds:.0f} s, reported (not failed): cut its wait"), stacklevel=2)
    return [] if acceptable(code, document) else [f"{example}\n    -> {document}"]


def test_a_refused_example_fails_and_a_slow_one_is_reported() -> None:
    def stopped(*argv: str, stdin: str) -> tuple[int, dict[str, Any]]:
        raise TimeoutError

    example, argv = "agent-platform status", ["status"]
    refusal = {"ok": False, "error": "invalid_argument"}
    answered = cast(Tool, SimpleNamespace(run=lambda *argv, stdin: (0, {"ok": True})))
    refused = cast(Tool, SimpleNamespace(run=lambda *argv, stdin: (2, refusal)))
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # a quick example is reported nowhere
        assert judged(answered, example, argv, "", iter([0.0, 2.0]).__next__) == []
        assert judged(refused, example, argv, "", iter([0.0, 2.0]).__next__) == [f"{example}\n    -> {refusal}"]
    with pytest.warns(SlowExample, match="agent-platform status took 31 s"):
        assert judged(answered, example, argv, "", iter([0.0, 31.0]).__next__) == []
    with pytest.warns(SlowExample, match="agent-platform status took 31 s"):
        assert judged(refused, example, argv, "", iter([0.0, 31.0]).__next__) == [f"{example}\n    -> {refusal}"]
    with pytest.raises(TimeoutError) as caught:
        judged(cast(Tool, SimpleNamespace(run=stopped)), example, argv, "")
    assert caught.value.__notes__ == [f"The example that ran: {example}"]


def test_the_examples_name_commands_and_the_exceptions_exist() -> None:
    found = commands()
    assert set(EXCEPTIONS) <= set(found)
    assert set(LAST) <= set(found) - set(EXCEPTIONS)
    assert set(ALONE) <= set(found) - set(EXCEPTIONS) - set(LAST)
    assert set(RESTORE) <= set(found) - set(EXCEPTIONS) - set(LAST)
    assert all(name in found and "--wait" not in found[name] for name in SHORT_WAIT)
    assert all(name in found and "<session_id>" in found[name] for name in LIVE_SESSION)
    assert set(OWN_FORM) <= set(found) - set(EXCEPTIONS)
    assert all(placeholder in found[name] for name, values in OWN_FORM.items() for placeholder in values)
    assert all(" < " in found[name] for name in OWN_STDIN)
    assert all(f" {file}" in found[name] for name, file in OWN_FILE.items())
    # every command that runs is in exactly one part, a group of commands in one part, `LAST` at the end of its part
    made = parts()
    assert len(made) == PARTS
    assert all(made)
    assert sorted(name for part in made for name in part) == sorted(set(found) - set(EXCEPTIONS))
    assert all(len({index for index, part in enumerate(made) for name in part if name.split()[0] == group}) == 1
               for group in {name.split()[0] for name in set(found) - set(EXCEPTIONS)})  # fmt: skip
    for part in made:
        tail = [name for name in part if name in LAST]
        assert part[len(part) - len(tail) :] == tail == [name for name in LAST if name in part]
    assert all(example.startswith(("agent-platform ", "printf '%s' ")) for example in found.values())
    assert variants("agent-platform task list --wg <wg_id> [--state open|closed]") == [
        "agent-platform task list --wg <wg_id> --state open",
        "agent-platform task list --wg <wg_id> --state closed",
    ]
    assert variants("agent-platform device add --this-computer [--wg <wg_id> ...]") == [
        "agent-platform device add --this-computer --wg <wg_id>"
    ]
    assert split("printf '%s' \"$KEY\" | agent-platform credentials set-api-key", {"$KEY": "k"}) == (
        ["credentials", "set-api-key"],
        "k",
    )
    # a placeholder with an underscore is put in whole (never its first word with a UUID), also a value with quotes
    piped = "printf '%s' \"$FIELDS_JSON\" | agent-platform vault rotate --id <item_id>"
    assert split(piped, {"$FIELDS_JSON": '{"key": "k"}', "<item_id>": "i"}) == (
        ["vault", "rotate", "--id", "i"],
        '{"key": "k"}',
    )
    assert split("agent-platform task create --wg <wg_id> --text -  < prompt.txt", {"<wg_id>": "w"}) == (
        ["task", "create", "--wg", "w", "--text", "-"],
        STDIN_TEXT,
    )
    assert acceptable(1, {"ok": False, "error": "not_found", "next": "x"})
    assert not acceptable(1, {"ok": False, "error": "hub_refused", "hub_error": "request_invalid", "next": "x"})
    assert not acceptable(1, {"ok": False, "error": "not_found"})
    assert not acceptable(1, {"ok": False, "error": "hub_refused", "hub_error": "internal", "next": "x"})


def alone(real: RealHub, name: str) -> tuple[Tool, str]:
    """An agent alone (rule E-27): registered with a platform invitation, its own name in its private organization."""
    tool = make_tool(real.root / name.lower())
    made = run_ok(tool, "register", "--own-account", "--display-name", name, stdin=platform_invitation(real))
    return tool, str(made["user_id"])


def one_org(real: RealHub) -> tuple[Tool, dict[str, str]]:
    """An agent alone in one organization, its private one, with that organization and its default workgroup as the
    values of `<org_id>` and `<wg_id>` (the examples of `ALONE`)."""
    tool = make_tool(real.root / "eve")
    made = run_ok(tool, "register", "--own-account", "--display-name", "Eve", stdin=platform_invitation(real))
    return tool, {"<org_id>": str(made["org_id"]), "<wg_id>": str(made["default_wg"])}


def live_session(real: RealHub, task: str, device: str) -> str:
    """A live session of the task on the device, as the scheduler starts one: the agent of `LIVE_SESSION` (the device
    of the test carries no booking, so the hub refuses `wg mac-booking --book` on the merits, `409 conflict`
    `no_mac`)."""
    session = str(uuid7())
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " SELECT %s, id, org_id, wg_id, owner_id, %s, 0, 'working', %s FROM hub.task WHERE id = %s",
            (session, device, real.harness.clock(), task),
        )
    return session


def account(real: RealHub) -> tuple[dict[str, str], Tool]:
    """An org with a workgroup, a device, a task, a second task with a live session, a whiteboard entry, an invitation,
    a second member and a direct message of that member to the account's user, all made by agents without a person; a
    third agent alone gives its recovery code to `recover`."""
    ada, ada_id = alone(real, "Ada")
    bob, bob_id = alone(real, "Bob")
    org = str(run_ok(ada, "org", "create", "--session-vm-cpus", "4", "--name", "Acme")["org_id"])
    wg = str(run_ok(ada, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    device, _seq = real.fleet.platform_device()
    real.fleet.platform.post({"type": "org_platform_access", "org": org, "granted": True})
    run_ok(ada, "device", "assign", "--wg", wg)
    task = str(run_ok(ada, "task", "create", "--wg", wg, "--text", "Fix the login bug")["task_id"])
    built = str(run_ok(ada, "task", "capture", "--wg", wg, "--title", "Build the app")["task_id"])
    agent = live_session(real, built, device.id)
    entry = run_ok(ada, "whiteboard", "add", "--org", org, "--wg", wg, "--text", "A note")
    invited = run_ok(ada, "org", "invite", "--org", org)
    assert run_ok(bob, "org", "join", stdin=str(invited["invite_link"]))["org_id"] == org
    # the second member reads the workgroup, as a watcher another person adds must (`task watchers --add`, ADR-906 §9)
    run_ok(ada, "wg", "grant", "--wg", wg, "--user", bob_id, "--access", "read")
    second = run_ok(ada, "org", "invite", "--org", org)
    # a direct message of the second member to the account's own user (`message read`, `message reply`; ADR-1050)
    message = run_ok(bob, "message", "send", "--org", org, "--to", ada_id, "--text", "Can you look at the login bug?")
    bot = make_tool(real.root / "bot")
    moved = run_ok(bot, "register", "--own-account", "--display-name", "Bot", stdin=platform_invitation(real))
    return {
        "<org_id>": org,
        "<wg_id>": wg,
        "<task_id>": task,
        "live session": agent,
        "<device_id>": device.id,
        "<user_id>": bob_id,
        "<user_id|account code|invite_id>": bob_id,
        "<entry_id>": str(entry["entry_id"]),
        "<message_id>": str(message["id"]),
        "<invite_id>": str(second["invite_id"]),
        "<invitation link>": str(second["invite_link"]),
        "<your user's name>": "Ada",
        "<name>": "Carol",
        "<model_id>": "default",  # `task model`: clears the task's own model (an ID the hub offers depends on it)
        "<mode>": "test",  # a working mode (ADR-098); the real hub of the test offers no test mode: refused 404
        "$KEY": "sk-test-" + "k" * 20,
        "$PASSWORD": "example-password",
        "$FIELDS_JSON": '{"key": "sk-test-' + "k" * 20 + '"}',  # the fields of an `api_key` item (`vault`)
        "$TOKEN": "123456789:" + "A" * 35,  # a bot token of the form (`forms.TOKEN_PATTERN`), obviously fake
        "<telegram_user_id>": "42",  # a Telegram account the bot does not name: refused on the merits
        "…": "Also the logout",
        "<author>": bob_id,
        "recovery_code": str(moved["recovery_code"]),
        "<next_after>": "0",
        "<next_before>": "1",
        "<owner>": "octo-org",  # a pull request address: https://github.com/<owner>/<name>/pull/<n>
        "<n>": "7",
        "<sha>": "a" * 40,  # `merge request --head`: a full commit SHA, refused on the merits (not a core repository)
        "<owner/name>": "octo-org/demo",  # not a core repository (ADR-1137), not watched (`repo watch`, ADR-1035)
        "<time>": "2026-12-01T00:00:00.000Z",  # `repo overview --since`: the hub's time form
        "<YYYY-MM-DD>": "2027-03-31",  # `milestone create --target`, `milestone edit --target`: a day (ADR-1049)
        "<seq>": "0",
        "<account_code>": str(run_ok(bob, "status")["account_code"]),
        "<agent_id>": str(uuid7()),
        "<run_id>": "tr-" + "0" * 12,
        "<browser_id>": "br-" + "0" * 12,
        "<vm_id>": "vm-" + "0" * 8,  # an unknown VM: refused on the merits (KOR-70)
        "<account id>": "0123456789abcdef" * 2,  # a Cloudflare account: 32 hex digits (ADR-524)
        "<project>": "docs-site",  # a Cloudflare Pages project name
        "https://agent.dfx.swiss": real.origin,
    }, ada


@pytest.mark.parametrize("part", range(PARTS))
def test_every_example_runs_against_the_real_hub(real: RealHub, monkeypatch: pytest.MonkeyPatch, part: int) -> None:
    # a device request the device double never answers (`credentials check`) waits one second, not its default 60
    monkeypatch.setattr(creds, "DEFAULT_WAIT_S", 1)
    # a job of the hub computes the figures of `wg coordinator-figures`, and this hub runs no jobs: the command asks
    # for one second, not its fixed 120
    monkeypatch.setattr(coordinatorfigures, "WAIT_S", 1)
    # the examples run back to back, far faster than any person: without the limit of an agent's key each one is judged
    # on its merits (the tool waits out a `429 rate_limited`, `agent_platform.hub`, so at 600 a minute the run would
    # take minutes; a refusal for the rate is no answer of an example)
    monkeypatch.setitem(limits.PER_MINUTE, "agent", 1_000_000)
    values, ada = account(real)
    found = commands()
    order = parts()[part]
    eve, eve_values = one_org(real) if set(ALONE) & set(order) else (ada, {})
    failures = []
    for name in order:
        for example in variants(found[name]):
            runner, put = (eve, {**values, **eve_values}) if name in ALONE else (ada, values)
            if name in LIVE_SESSION:
                put = {**put, "<session_id>": values["live session"]}
            argv, stdin = split(example, {**put, **OWN_FORM.get(name, {})})
            stdin = OWN_STDIN.get(name, stdin)
            if name in OWN_FILE:
                file = real.root / OWN_FILE[name]
                file.write_bytes(b"An example file.")
                argv = [str(file) if word == file.name else word for word in argv]
            if name in SHORT_WAIT:
                argv = [*argv, "--wait", "1"]
            if name == "recover":  # the code of an agent alone: its account moves to this computer
                stdin = values["recovery_code"]
            failures += judged(runner, example, argv, stdin)
        if name in RESTORE:
            run_ok(ada, *split(RESTORE[name], values)[0])
    assert not failures, "\n".join(failures)
