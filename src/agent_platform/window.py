"""The window of a cloud task (KONZEPT E-51, ADR-484; 11-agent-access.md section 8.4): a program on the desktop asks for
a text, which becomes a normal task of agent.dfx.swiss and its first prompt; a tmux window on the person's computer then
shows the task's text log from its beginning and live, and sends further prompts.

The task is an ordinary platform task: it is created with `tasks.task_create` (`POST /v1/tasks` with the sealed
`task.meta` and `prompt`, as `task create` and the browser do), placed by the hub, and runs in a work VM with the
platform harness. Every prompt of the window is `tasks.task_prompt` (`POST /v1/tasks/{task}/prompts`, as the browser's
composer), every line it shows comes from `tasks.task_follow` (the task's text log, E-46) and `tasks.task_answer`.
On the computer nothing runs but the window, and only while it is open: no Claude Code, no model access, no runner, no
VM, no service, nothing as root, no device. The window sends nothing when it closes, so closing it, sleep, a lost
network or a switched-off computer never stop, pause or change the session.

- `window install [--org ORG] [--wg WG]`: puts `DFX Cloud Task.command` on the desktop - a double click opens Terminal,
  which runs `agent-platform window new --wg <wg>`. The workgroup is chosen once as for `local install`
  (`local.choose_workgroup`); without tmux it runs `brew install tmux` (no Homebrew: `tmux_missing`). Nothing else.
- `window new [--wg WG] [--text TEXT|-]`: asks for the text in the terminal (Enter sends, a line ending in `\\` goes
  on in the next line) unless `--text` gives it, creates the task with it and opens its window. After a lost answer
  of the hub, Enter looks the task up under its ID and sends it again only when the hub does not know it.
- `window open TASK`: the window of any task the person may read, also one not created here and on another computer;
  in a terminal this terminal becomes its tmux client (one attached `new-session` creates it, or it attaches to the
  running one), otherwise a Terminal window opens that does, and without Terminal the command is named. Closing the
  Terminal window ends the window (`destroy-unattached`), not the task; a client that cannot attach creates nothing.
- `window list`: the windows on this computer.
- `window log TASK` / `window input TASK`: the two panes of a window (`open` starts them), the text log and the prompt
  line. Both say in plain words what the person needs to know: the hub not reachable (and again reachable), the task
  waiting for a place to run with its reason, starting, a start that is stuck, working, waiting for an answer,
  finished its turn, failed, closed; a prompt that was not sent stays and is sent again with Enter on an empty line,
  and a new text that replaces it says so.

The windows live on their own tmux server, `window` in the private directory of the local sessions
(`localhost.socket_path`, 0700), named `w-<task_id>`. Nothing of the screen is read or recorded (E-46): the panes print
text they read from the hub, and the text the person writes goes to the hub as a prompt.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform import local as localcmd
from agent_platform import localhost, tasks
from agent_platform.account import Account
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.diagnose import REASONS, start_stuck, task_next
from agent_platform.errors import PlatformError
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import is_uuid7, uuid7

COMMAND_FILE = "DFX Cloud Task.command"
COMMAND_TEXT = (
    "#!/bin/sh\n# DFX Cloud Task: every double click asks for a text and starts a new task on agent.dfx.swiss that runs"
    " there; this window only shows and prompts it (KONZEPT E-51, ADR-484)\n"
    "exec {program} window new --wg {wg}\n"
)
PURPOSE = "new tasks of the DFX Cloud Task program"
"""What the organization is chosen for (`local.choose_workgroup`), when the account has several."""
SOCKET_NAME = "window"
PREFIX = "w-"
INPUT_ROWS = "6"
FOLLOW_WAIT_S = 10
"""How long one read of the text log waits for news: the situation line is read again after each read, so a change of
the task's state shows within this time (the 60 s default of `task follow` serves one call of an agent instead)."""
RETRY_S = tasks.FOLLOW_POLL_S
"""How often the text log asks the hub again while it does not answer: the poll interval of `task follow`."""
HUB = "agent.dfx.swiss"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
ASK_FIRST = "> "
ASK_MORE = "  "
HEADER = (
    "Task {task} on agent.dfx.swiss. The session runs there, not on this computer: closing this window does not stop"
    " it.\n\n"
)
HELP = (
    "Write a prompt and press Enter to send it to the task's session on agent.dfx.swiss; end a line with \\ to go on"
    " in the next line. /approve or /decline [comment] answer an approval, /help shows this. Closing this window"
    " does not stop the task: open it again with `agent-platform window open {task}`.\n"
)


def window_name(task: str) -> str:
    """`w-<task>` for a task ID (`invalid_argument` for anything else)."""
    if not is_uuid7(task):
        raise PlatformError("invalid_argument")
    return PREFIX + task


def clean(text: str) -> str:
    """A text of the hub as the terminal may show it: no control characters but line break and tab (an escape
    sequence in a session's output must not act on the person's terminal)."""
    return _CONTROL.sub("", text)


def _socket(local: localcmd.Local) -> Path:
    """The windows' tmux server, beside the local sessions' one in the same private directory."""
    return local.socket().parent / SOCKET_NAME


def _tmux(local: localcmd.Local, binary: str, socket: Path, *args: str) -> Any:
    return local.run(
        [binary, "-S", str(socket), *args], capture_output=True, text=True, check=False, env=dict(local.environ)
    )


def read_text(local: localcmd.Local) -> str:
    """One text from the terminal: Enter ends it, a line ending in `\\` goes on in the next line; '' for an empty line.
    EOFError when the input ended."""
    lines: list[str] = []
    while True:
        line = local.ask(ASK_MORE if lines else ASK_FIRST)
        if not line.endswith("\\"):
            return "\n".join([*lines, line])
        lines.append(line[:-1])


def problem(error: PlatformError) -> str:
    """What a failed call to the hub means, in words of the closed lists only."""
    if error.code == "hub_unreachable":
        return f"{HUB} is not reachable (network or hub)."
    shown = error.to_json()  # the next step for the code and, where one is written, for its reason
    hub_error = shown.get("hub_error") or shown.get("reason")
    named = f" ({hub_error})" if isinstance(hub_error, str) else ""
    return f"{HUB} refused it: {error.code}{named}. {shown['next']}"


# --- the program on the desktop ---


def window_install(account: Account, local: localcmd.Local, org: str | None, wg: str | None) -> dict[str, Any]:
    """The desktop program for new cloud tasks of the chosen workgroup, with tmux when it is missing (module
    docstring)."""
    found_org, chosen = localcmd.choose_workgroup(account, local, org, wg, PURPOSE)
    steps: list[str] = []
    if localhost.tmux_binary(local.exists, local.which) is None:
        brew = localcmd._brew(local)
        if brew is None:
            raise PlatformError("tmux_missing", reason="no_homebrew")
        if local.run([brew, "install", "tmux"], check=False).returncode != 0:
            raise PlatformError("tmux_missing", reason="brew_failed")
        steps.append("tmux")
    path = local.home / "Desktop" / COMMAND_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = COMMAND_TEXT.format(program=shlex.quote(local.program), wg=chosen)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        steps.append("icon")
    path.chmod(0o755)
    return {"program": str(path), "org_id": found_org, "wg_id": chosen, "done": steps}


def window_new(account: Account, local: localcmd.Local, wg: str | None, text: str | None) -> dict[str, Any]:
    """A new task whose text and first prompt is the person's text, then its window (module docstring)."""
    _org, chosen = localcmd.choose_workgroup(account, local, None, wg, PURPOSE)
    created = _create(account, local, chosen, _ask(local) if text is None else text)
    task = created["task_id"]
    local.say(f"Task created: {created['title']} ({task}). It runs on {HUB}; this window only shows and prompts it.\n")
    return {**created, **window_open(account, local, task)}


def _ask(local: localcmd.Local) -> str:
    """The text of a new task, asked in the terminal until it is not blank; `invalid_argument` when the input ends."""
    local.say(f"What should the new task on {HUB} do? (Enter sends; end a line with \\ to go on)\n")
    try:
        while not (text := read_text(local)).strip():
            pass
    except EOFError:
        raise PlatformError("invalid_argument", reason="text") from None
    return text


def _create(account: Account, local: localcmd.Local, wg: str, text: str) -> dict[str, Any]:
    """`task_create` with one task ID; after a lost answer (`hub_unreachable`, in a terminal) the person presses Enter
    and the task is looked up under that ID first: found, it is the task; only `not_found` sends it again (a second
    sealing under a known ID would be refused as `id_conflict`); any other answer is said and asked again."""
    task = uuid7()
    while True:
        try:
            return tasks.task_create(account, wg, text, task=task)
        except PlatformError as error:
            local.say(f"Creating the task did not finish: {problem(error)}\n")
            if error.code != "hub_unreachable" or not local.isatty():
                raise
        while True:
            local.ask("Press Enter to try again (Ctrl-C gives up): ")
            try:
                tasks.task_answer(account, task)
            except PlatformError as error:
                if error.fields.get("hub_error") == "not_found":
                    break  # the hub does not know the task: send it again
                local.say(f"Whether the task was created is not known yet: {problem(error)}\n")
                continue
            return {"task_id": task, "wg_id": wg, "title": tasks.derive_title(text)}


# --- the window ---


def window_open(account: Account, local: localcmd.Local, task: str) -> dict[str, Any]:
    """Opens the window of `task` (module docstring); the task must be one the person may read."""
    name = window_name(task)
    tasks.task_answer(account, task)
    if not local.isatty():
        command = shlex.join([local.program, "window", "open", task])
        if not local.exists(localcmd.OSASCRIPT):
            # no terminal and no Terminal app (not a Mac): the task is there, the window opens with this command
            return {"task_id": task, "window": name, "opened": "none", "open": command}
        script = f'tell application "Terminal" to do script {json.dumps(command)}'
        local.run([localcmd.OSASCRIPT, "-e", script, "-e", 'tell application "Terminal" to activate'], check=False)
        return {"task_id": task, "window": name, "opened": "terminal"}
    binary = local.tmux()
    socket = _socket(local)
    target = localhost.target(name)
    chain = [binary, "-S", str(socket)]
    if _tmux(local, binary, socket, "has-session", "-t", f"={name}").returncode == 0:
        chain += ["attach-session", "-t", f"={name}"]
    else:
        # created attached, in one chain: a client that cannot attach creates nothing
        chain += ["new-session", "-s", name, "--", local.program, "window", "log", task]
        chain += [";", "split-window", "-v", "-l", INPUT_ROWS, "-t", target, "--"]
        chain += [local.program, "window", "input", task]
        # a pane that ended keeps its last words on the screen (never silently)
        chain += [";", "set-option", "-t", target, "remain-on-exit", "on"]
        chain += [";", "set-option", "-t", target, localhost.STATE_OPTION, f"{HUB} task {task[:8]}"]
    # set while attached: closing the Terminal window ends the window and its panes, never the task
    local.execv(binary, [*chain, ";", "set-option", "-t", target, "destroy-unattached", "on"])
    return {"task_id": task, "window": name, "opened": "attached"}


def window_list(local: localcmd.Local) -> dict[str, Any]:
    """The windows of this computer: task and attached terminals."""
    binary = local.tmux()
    done = _tmux(local, binary, _socket(local), "list-sessions", "-F", "#{session_name} #{session_attached}")
    windows = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        name, _space, attached = line.partition(" ")
        task = name.removeprefix(PREFIX)
        if name != task and is_uuid7(task) and attached.isdigit():
            windows.append({"task_id": task, "attached": int(attached)})
    return {"windows": windows}


# --- the text log (pane `window log`) ---


@dataclass
class View:
    """What the text log of one task needs to show its events: the reader's user, the members' names and the types
    of the operations seen so far."""

    account: Account
    org: str
    names: dict[str, str] | None = None
    operations: dict[str, str] = field(default_factory=dict)

    def who(self, author: str) -> str:
        if author == self.account.user_id:
            return "You"
        if self.names is None:
            try:
                self.names = self.account.names(self.org).members
            except PlatformError:
                self.names = {}
        return clean(self.names.get(author) or f"member {author[:8]}")


def _line(when: str, text: str) -> str:
    return f"[{when}] {clean(text)}\n"


def render(view: View, event: dict[str, Any]) -> str:
    """One event of the text log as the window shows it; '' for one it leaves out (hook records)."""
    kind, when = event["kind"], str(event.get("ts", ""))[11:19]
    if event.get("locked"):
        return _line(when, f"(a {kind} this computer cannot open: the workgroup key is missing here)")
    if kind in BLOCKS:
        return BLOCKS[kind](view, when, event)
    return _line(when, LINES[kind](view, event["body"])) if kind in LINES else ""


def _prompt(view: View, when: str, event: dict[str, Any]) -> str:
    body = event["body"]
    files = len(body.get("attachments") or [])
    attached = f" ({files} file(s) attached, see the browser)" if files else ""
    return f"\n{_line(when, view.who(event['author']) + ' wrote' + attached + ':')}{clean(body['text'])}\n\n"


def _output(view: View, when: str, event: dict[str, Any]) -> str:
    return f"{_line(when, 'Claude:')}{clean(str(event['body'].get('text', '')))}\n\n"


def _params(view: View, when: str, event: dict[str, Any]) -> str:
    """An operation the session requested; a question to a person (`human.question`, `human.approval`) in full."""
    body = event["body"]
    kind = str(body.get("type"))
    view.operations[str(body.get("operation_id"))] = kind
    params = body.get("params")
    question = params.get("question") if isinstance(params, dict) else None
    if isinstance(question, str):
        return f"{_line(when, '? ' + kind + ' - the session asks a person:')}{clean(question)}\n\n"
    return _line(when, "  operation " + kind)


BLOCKS: dict[str, Callable[[View, str, dict[str, Any]], str]] = {
    "prompt": _prompt,
    "session.output": _output,
    "operation.params": _params,
}
"""The kinds shown as a block of their own (who wrote, Claude's answer, a question to a person)."""


def _tool(view: View, body: dict[str, Any]) -> str:
    first = str(body.get("result_summary", "")).split("\n")[0][:200]
    failed = f" - FAILED: {first}" if body.get("is_error") else ""
    return f"  {body.get('name')} {body.get('input_summary', '')}{failed}"


def _result(view: View, body: dict[str, Any]) -> str:
    failed = body.get("error")
    code = f" ({failed.get('code')})" if isinstance(failed, dict) and failed.get("code") else ""
    return f"  operation {view.operations.get(str(body.get('operation_id')), '')} {body.get('status')}{code}"


def _status(view: View, body: dict[str, Any]) -> str:
    if body.get("state") == "waiting":
        return f"! an operation waits for {body.get('waiting_for')}: see the task in the browser"
    reason = f" ({body.get('reason')})" if body.get("reason") else ""
    return f"{'!' if body.get('state') == 'failed' else ' '} session {body.get('state')}{reason}"


def _fields(prefix: str, *names: str) -> Callable[[View, dict[str, Any]], str]:
    return lambda _view, body: " ".join([prefix, *(str(body.get(name, "")) for name in names)])


LINES: dict[str, Callable[[View, dict[str, Any]], str]] = {
    "session.tool": _tool,
    "operation.result": _result,
    "session.status": _status,
    "session.file": _fields("  file", "op", "path"),
    "session.error": _fields("! the session reported an error:", "code"),
    "workvm.run": _fields("  work VM", "kind", "state", "command"),
    "workvm.state": _fields("  work VM", "state", "workvm_id"),
}
"""The kinds shown as one line each; the hook records (`session.hook`) are left out."""


STATES = {
    "closed": "The task is closed. A prompt written below opens it again.",
    "idle": "The session finished its turn and waits for the next prompt.",
    "starting": "The session is starting in its work VM.",
}
WORKS = "The session works."
WAITS = "The session waits for an answer of a person: write it below (/approve or /decline for an approval)."


def situation(answer: dict[str, Any]) -> str:
    """The task's situation in one plain sentence (state, its reason and the next step); a closed task is closed even
    when a question was left open, any other one that waits for a person says so."""
    row = answer["task"]
    state = row.get("state")
    if state == "scheduling":
        return f"The task waits for a place to run ({tasks.waiting_reason(row)}): {task_next(row)}"
    if state == "failed":
        reason = row.get("state_reason") or "no reason given"
        return f"The session failed ({reason}): {task_next(row)} A prompt written below starts it again."
    if state != "closed" and tasks.agent_state(row, answer.get("attention")) == "waiting":
        return WAITS
    if start_stuck(answer, datetime.now(UTC)):
        return f"The session's start is stuck: {REASONS['session_start_stuck']}"
    return STATES.get(str(state), WORKS)


def window_log(account: Account, local: localcmd.Local, task: str, rounds: int | None = None) -> dict[str, Any]:
    """The text log of `task` from its beginning and live, with its situation and the hub's reachability in words;
    `rounds` ends it after so many reads (tests), else it runs until the window closes."""
    window_name(task)
    local.say(HEADER.format(task=task))
    view: View | None = None
    after, shown, count = 0, "", 0
    while rounds is None or count < rounds:
        count += 1
        try:
            found = tasks.task_follow(account, task, after, FOLLOW_WAIT_S if after else 0)
            answer = tasks.task_answer(account, task)
            view = view or View(account, find_org(account, str(answer["task"]["wg_id"])))
        except PlatformError as error:
            line = f"== {problem(error)} The session goes on there; this window tries again every {RETRY_S:.0f} s."
            if line != shown:
                local.say(f"{line} ({time.strftime('%H:%M:%S', time.localtime(local.now()))})\n")
                shown = line
            local.sleep(RETRY_S)
            continue
        for event in found["events"]:
            local.say(render(view, event))
        after = found["next_after"]
        line = f"== {situation(answer)}"
        if line != shown:
            local.say(f"{line}\n")
            shown = line
    return {"task_id": task, "rounds": count, "next_after": after}


# --- the prompt line (pane `window input`) ---


KEPT = "press Enter on an empty line to send it again, or write a new text instead."
QUEUED = (
    "The session takes it after the prompts that wait before it, as every prompt"
    " (agent-platform task queue --task {task} lists them)."
)


def _prompt_text(text: str) -> str | None:
    """The prompt of a line: an answer for /approve and /decline, None for /help, else the text itself."""
    word, _space, rest = text.strip().partition(" ")
    if word in ("/approve", "/decline"):
        return tasks.answer_text(word[1:], rest or None)
    return None if word == "/help" else text


def window_input(account: Account, local: localcmd.Local, task: str) -> dict[str, Any]:
    """Reads prompts until the input ends and sends each to the task (module docstring)."""
    window_name(task)
    local.say(HELP.format(task=task))
    pending: str | None = None
    sent = 0
    while True:
        try:
            text = read_text(local)
        except EOFError:
            if not local.isatty():
                return {"task_id": task, "sent": sent}
            local.say("Ctrl-D does not close this window; close the Terminal window (the task goes on).\n")
            continue
        if not text.strip():
            if pending is None:
                continue
            text = pending
        prompt = _prompt_text(text)
        if prompt is None:
            local.say(HELP.format(task=task))
            continue
        if pending is not None and pending != text:
            local.say("The text that was not sent is replaced by this one.\n")
        try:
            done = tasks.task_prompt(account, task, prompt)
        except PlatformError as error:
            pending = text
            local.say(f"NOT sent: {problem(error)} Your text is kept: {KEPT}\n")
            continue
        pending = None
        sent += 1
        local.say(f"Sent. {QUEUED.format(task=task)} (event {done.get('scope_seq')} of the workgroup's log)\n")


# --- command line ---


def _install(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_install(account, localcmd.local_for(context.environ), args.org, args.wg)


def _new(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    text = None if args.text is None else text_argument(args, context)
    return window_new(account, localcmd.local_for(context.environ), args.wg, text)


def _open(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_open(account, localcmd.local_for(context.environ), args.task)


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_list(localcmd.local_for(context.environ))


def _log(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_log(account, localcmd.local_for(context.environ), args.task)


def _input(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return window_input(account, localcmd.local_for(context.environ), args.task)


WORDS = "fenster window cloud programm program schreibtisch desktop"


def register(tree: Tree) -> None:
    group = tree.group("window", "a cloud task in a tmux window of this computer (KONZEPT E-51, ADR-484)")
    sub = tree.command(
        group,
        "install",
        _install,
        "put the DFX Cloud Task program on the desktop: it asks for a text and starts a task that runs on the platform",
        writes=True,
        example="agent-platform window install",
        words="schreibtischprogramm desktopprogramm installieren install icon " + WORDS,
        then="a double click on DFX Cloud Task",
    )
    sub.add_argument("--org", help="the organization (default: the only one, else asked)")
    sub.add_argument("--wg", help="the workgroup of the tasks (default: the organization's default workgroup)")
    sub = tree.command(
        group,
        "new",
        _new,
        "a new task from a text (its title and first prompt) that runs on the platform, shown in a tmux window",
        writes=True,
        example='agent-platform window new --text "Fix the login bug."',
        words="cloudtask cloudaufgabe neu text " + WORDS,
        then="agent-platform window open <task_id>",
    )
    sub.add_argument("--wg", help="the workgroup (default: the default workgroup of the only organization)")
    sub.add_argument("--text", help="the text (- reads it from stdin; without it the terminal asks)")
    sub = tree.command(
        group,
        "open",
        _open,
        "open the tmux window of a task again (any task you may read, also from another computer)",
        example="agent-platform window open <task_id>",
        words="wiederöffnen reopen öffnen open wieder " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
    tree.command(
        group,
        "list",
        _list,
        "list the task windows open on this computer",
        example="agent-platform window list",
        words="fensterliste windows liste list " + WORDS,
    )
    sub = tree.command(
        group,
        "log",
        _log,
        "the text log of a task, live and from its beginning (the upper pane of a window)",
        example="agent-platform window log <task_id>",
        words="textprotokoll textlog verlauf history live " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
    sub = tree.command(
        group,
        "input",
        _input,
        "write prompts to a task line by line (the lower pane of a window)",
        writes=True,
        example="agent-platform window input <task_id>",
        words="eingabezeile promptzeile prompts eingeben " + WORDS,
    )
    sub.add_argument("task", help="the task ID")
