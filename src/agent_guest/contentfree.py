"""What a ``session.tool`` or ``session.file`` record may carry: what happened, never the content of a file.

Owner decision of 2026-12-12: "agent hub soll keine code kopieren speichern, das macht git". The hub stores no copy of
code or of file contents in any form, also not encrypted; the transcript in the session and git hold them. A record of
a tool call or a file change therefore carries metadata only (ADR-025 addendum of 2026-12-12, ADR-111 section 3,
03-api.md section 7.2). This module is the one definition of that rule. The guest builds its records with it
(``transcript``, ``hooks``) and reduces every such record once more before it is journaled (``journal.Journal.insert``);
the runner reduces every record it seals with it as well (``agent_runner.sessions.journal``), so a record of an older
guest image that still carries content loses it before it leaves the device, and the session goes on.

**session.file** keeps ``path``, ``op``, ``sha256`` and ``size`` (a deletion with ``null`` digest and size), and the
counts and paths of a summary (``files``, ``deleted``, ``bytes``, ``paths``, ``reason``). Every other key - the
``patch`` of an older guest above all - is left out.

**session.tool** keeps ``tool_use_id``, ``name``, ``is_error``, ``duration_ms`` and:

* ``input`` - the JSON text of the *facts* of the input, by an allow-list per tool (``FACTS``; ``PLATFORM_FACTS`` for
  the platform's own tools ``mcp__platform__<tool>``): only the keys named there, each value reduced by its key
  (``_value``): a path at most ``PATH_CHARS`` characters, a URL ``URL_CHARS``, a shell command only its program name
  (``program``: the first whitespace-separated word, at most ``PROGRAM_CHARS`` characters, and only when it is a plain
  word of ``PROGRAM_RE`` - else nothing; ``command_lines`` counts its lines), so no code of a command travels, also not
  a one-line script; any other text its first line at most ``TEXT_CHARS``; a number, a flag. A list is kept only
  under a key of ``LIST_KEYS`` (the domains of ``WebSearch``: at most ``LIST_ITEMS`` texts, each its first line); a
  command key keeps of a list at most the program name of its first item, every other key nothing - so no list of
  free text (a list of scripts under ``command``) travels.
  Content an input carries - ``content`` of ``Write``, ``old_string``/``new_string`` of ``Edit``, ``edits``,
  ``new_source``, ``todos``, a prompt, the ``params`` of an operation - is replaced by a count (``COUNTS``:
  ``content_lines``, ``old_lines``, ``new_lines``, ``edits``, ``source_lines``, ``todos``, ``questions``). A tool not
  on the list keeps no fact at all: an unknown tool stores no free content.
* ``input_summary`` - the first path, pattern, URL, query, type, description or command of the facts
  (``SUMMARY_KEYS``), at most ``SUMMARY_CHARS`` characters; empty without one.
* ``result_summary`` - never the output of a successful call (it is the file read, the lines found, the command's
  output): empty. For a failed call it keeps only what cannot quote output, a file or a page: a built-in file tool of
  ``ERROR_TEXT_TOOLS`` the first line of its error, at most ``ERROR_CHARS`` characters (Claude Code's own messages:
  "File does not exist.", "String to replace not found in file."); a shell command (``EXIT_TOOLS``) only
  ``Exit code <n>``, since its error is the command's output, or the fixed code ``refused`` (``REFUSED``) for a refusal
  of Claude Code itself (``<tool_use_error>...``, no command ran: its text may quote a hook's message, which may quote
  the command); a platform tool only its error code (``{"error": <code>, ...}`` of
  ``mcp/objects.json#/$defs/tool_error``; its message may quote a job's output or a page); ``interrupted`` for a call
  without result; nothing for every other tool (``Task``/``Agent``, ``WebFetch``, ``BashOutput``, unknown tools).
* ``result_lines`` - the number of lines of the whole result (never of a cut of it), a count instead of the text. A
  successful ``Write``/``Edit``, which the PostToolUse hook and the transcript can both record, counts its structured
  response in both (``response_lines``: the lines of its ``structuredPatch``), so both give the same count. The
  reduction of a record (``tool_body``) keeps a valid count and otherwise leaves the optional field out - a record of
  an older guest has none, and its result text (cut at 64 KiB, or the one-line JSON of a hook's response) cannot give
  a right one.
* ``refused_by_kernel`` - ``true`` when a failed call of a tool other than ``mcp__*`` names a refusal of the kernel
  (``KERNEL_REFUSALS``: ``EACCES``, ``EPERM`` or their texts) anywhere in its whole result, taken before the result
  text is dropped; left out otherwise. A fact, no text: the guest's metric ``sandbox_denials`` (KOR-60) counts it,
  since a failed shell command keeps no text a refusal could be found in. A record of an older guest gets it from its
  result text before that text is reduced.

Every kept text is valid UTF-8: a lone surrogate (which a transcript line can carry) becomes ``?`` (``_safe``), so the
journal can always encode a record and a batch with it is never lost.

The reduction is idempotent - a reduced record reduces to itself - so the guest, its journal and the runner can each
apply it. A count already in a record as a valid count is kept (a reduced record: its source is gone, already a count
- ``edits``, ``todos``, ``questions`` - or already cut to its program name - ``command``); otherwise it is taken from
the source. A count a raw input carries itself is thus kept as given: a number, never content.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

TOOL_KIND = "session.tool"
FILE_KIND = "session.file"
KINDS = frozenset({TOOL_KIND, FILE_KIND})
MARK = "content-free:1"
"""The ``ref`` of the header of a ``session.tool`` or ``session.file`` event the runner reduced with this module; the
hub refuses such an event without it (``client_outdated``, ``agent_hub.events.store``)."""
MAX_COUNT = 9007199254740991
PATH_CHARS = 4096
URL_CHARS = 2048
PROGRAM_CHARS = 64
PROGRAM_RE = re.compile(r"[A-Za-z0-9._/+-]+")
"""A plain program name (``git``, ``npm``, ``./scripts/ci.sh``, ``python3``); anything else of a command is dropped."""
TEXT_CHARS = 256
ERROR_CHARS = 200
SUMMARY_CHARS = 256
LIST_ITEMS = 20
INTERRUPTED = "interrupted"
"""The result of a call that ended without one (``transcript.INTERRUPTED``)."""
PLATFORM_PREFIX = "mcp__platform__"

FILE_KEYS = ("path", "op", "sha256", "size", "files", "deleted", "bytes", "paths", "reason")
"""The keys a ``session.file`` record keeps (each variant of ``guest/journal/record.json#/$defs/body_session_file``)."""
REFUSED_BY_KERNEL = "refused_by_kernel"
KERNEL_REFUSALS = re.compile(r"\bEACCES\b|\bEPERM\b|[Pp]ermission denied|[Oo]peration not permitted")
"""The texts with which the kernel's refusals (EACCES, EPERM) reach a tool result: Node's error codes and messages
(Read, Write, Edit, Glob, Grep of Claude Code) and the C library's strerror texts (a shell command's output). A text
match, so an error that merely quotes such a text counts too (KOR-60, decision D16)."""
MCP_PREFIX = "mcp__"
"""Tools of MCP servers answer from the runner or elsewhere, not from the session's own file system: never a refusal
of the session's kernel."""
TOOL_KEYS = ("tool_use_id", "name", "is_error", "duration_ms")
"""The keys of a ``session.tool`` record that are passed through as they are (no content)."""

PATH_KEYS = frozenset({"file_path", "notebook_path", "path", "cwd"})
URL_KEYS = frozenset({"url"})
COMMAND_KEYS = frozenset({"command"})
LIST_KEYS = frozenset({"allowed_domains", "blocked_domains"})
"""The only keys whose list is kept (each item its first line): domain names, no free text."""

FACTS: Mapping[str, tuple[str, ...]] = {
    "Read": ("file_path", "offset", "limit", "pages"),
    "Write": ("file_path",),
    "Edit": ("file_path", "replace_all"),
    "MultiEdit": ("file_path",),
    "NotebookEdit": ("notebook_path", "cell_id", "cell_type", "edit_mode"),
    "NotebookRead": ("notebook_path", "cell_id"),
    "Glob": ("pattern", "path"),
    "Grep": (
        "pattern",
        "path",
        "glob",
        "type",
        "output_mode",
        "-i",
        "-n",
        "-A",
        "-B",
        "-C",
        "context",
        "multiline",
        "head_limit",
        "offset",
    ),
    "LS": ("path",),
    "Bash": ("command", "description", "timeout", "run_in_background"),
    "BashOutput": ("bash_id",),
    "KillBash": ("shell_id",),
    "KillShell": ("shell_id",),
    "WebFetch": ("url",),
    "WebSearch": ("query", "allowed_domains", "blocked_domains"),
    "Task": ("description", "subagent_type"),
    "Agent": ("description", "subagent_type"),
    "TodoWrite": (),
    "AskUserQuestion": (),
    "ExitPlanMode": (),
    "Skill": ("skill",),
}
"""The input keys each tool keeps (module docstring); the counts of ``COUNTS`` come on top."""

PLATFORM_FACTS: Mapping[str, tuple[str, ...]] = {
    "request_operation": ("type",),
    "get_operation": ("operation_id", "wait_seconds"),
    "get_subagent_result": ("session_id", "wait_seconds"),
    "get_context": (),
    "get_notifications": (),
    "get_reference": ("operation", "topic"),
    "read_skill": ("offset",),
    "get_task": ("task_id",),
    "get_task_messages": ("task_id", "after", "limit"),
    "get_whiteboard": ("level", "task_id", "workgroup_id"),
    "get_usage": ("since", "until", "by", "limit", "before", "workgroup_id"),
    "get_metrics": ("entity_kind", "entity_id", "metric", "since", "until", "step", "workgroup_id"),
    "list_audit": ("since", "until", "action", "group_by", "task_id", "session_id", "limit", "before", "workgroup_id"),
    "list_members": ("scope", "workgroup_id"),
    "list_operations": ("limit",),
    "list_tasks": ("state", "limit", "before", "workgroup_id"),
    "list_workgroup_operations": (
        "since",
        "until",
        "type",
        "state",
        "group_by",
        "view",
        "limit",
        "before",
        "workgroup_id",
    ),
    "list_workgroups": (),
    "dfx_debug": ("table", "limit", "offset"),
    "workvm_exec": ("command", "cwd", "target", "wait_seconds", "timeout_seconds", "sync"),
    "workvm_output": ("job_id", "offset", "limit", "wait_seconds", "target"),
    "workvm_kill": ("job_id", "signal", "target"),
    "workvm_status": ("target",),
    "workvm_sync": ("direction", "path", "run_id", "target"),
    "workvm_browse": ("url", "action", "path", "wait_ms"),
    "browser_navigate": ("url", "history", "wait_until"),
    "browser_snapshot": (),
    "browser_click": ("target", "x", "y", "button", "double"),
    "browser_hover": ("target",),
    "browser_type": ("target", "clear", "submit"),
    "browser_select": ("target",),
    "browser_press": ("key",),
    "browser_scroll": ("target", "dy"),
    "browser_wait": ("url", "ms", "timeout_ms"),
    "browser_evaluate": (),
    "browser_upload": ("target",),
    "browser_dialog": ("action",),
    "browser_tabs": ("action", "index", "url"),
    "browser_download": ("target", "url", "path"),
    "browser_screenshot": ("path", "full_page"),
}
"""The input keys each platform tool (``mcp__platform__<tool>``) keeps; texts of a person or of a page (a typed text,
the parameters of an operation, a script, a question) are none of them."""

COUNTS: Mapping[str, Mapping[str, str]] = {
    "Write": {"content_lines": "content"},
    "Edit": {"old_lines": "old_string", "new_lines": "new_string"},
    "MultiEdit": {"edits": "edits"},
    "NotebookEdit": {"source_lines": "new_source"},
    "Bash": {"command_lines": "command"},
    "TodoWrite": {"todos": "todos"},
    "AskUserQuestion": {"questions": "questions"},
    f"{PLATFORM_PREFIX}workvm_exec": {"command_lines": "command"},
}
"""Per tool: a count key and the input key it counts (lines of a text, items of a list)."""

EXIT_TOOLS = frozenset({"Bash"})
"""Tools whose error is the output of a command: only its exit code is kept, or ``REFUSED`` for a refusal of Claude
Code itself (``TOOL_ERROR``), which comes before any command ran."""
REFUSED = "refused"
"""The ``result_summary`` of a refused shell command: a fixed code, since the refusal's text may quote a hook's message
and that may quote the command."""
ERROR_TEXT_TOOLS = frozenset(
    {
        "Read",
        "Write",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
        "NotebookRead",
        "Glob",
        "Grep",
        "LS",
        "KillBash",
        "KillShell",
        "TodoWrite",
        "AskUserQuestion",
        "ExitPlanMode",
        "Skill",
    }
)
"""Built-in tools whose error is a message of Claude Code itself (a missing file, a string not found), never the
content it read: the first line is kept. Every other tool keeps no error text, a platform tool its error code."""
TOOL_ERROR = "<tool_use_error>"
SUMMARY_KEYS = ("file_path", "notebook_path", "path", "pattern", "url", "query", "type", "description", "command")
_EXIT_RE = re.compile(r"Exit code (-?[0-9]{1,10})")
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""An error code of ``mcp/objects.json#/$defs/tool_error`` (and of every other closed code list of the platform)."""


def facts_of(name: str) -> tuple[str, ...] | None:
    """The input keys ``name`` keeps, None for a tool not on the list."""
    if name.startswith(PLATFORM_PREFIX):
        return PLATFORM_FACTS.get(name.removeprefix(PLATFORM_PREFIX))
    return FACTS.get(name)


def _safe(text: str) -> str:
    """``text`` as valid UTF-8: each lone surrogate becomes ``?`` (as ``transcript.cut`` does)."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _kept(value: object) -> object:
    """A value passed through as it is, its texts made valid UTF-8 (``_safe``)."""
    if isinstance(value, str):
        return _safe(value)
    if isinstance(value, list):
        return [_safe(item) if isinstance(item, str) else item for item in value]
    return value


def first_line(text: str, limit: int) -> str:
    """The first line of ``text``, at most ``limit`` characters, as valid UTF-8 (lone surrogates replaced)."""
    return _safe(text.split("\n", 1)[0].split("\r", 1)[0][:limit])


def lines(value: object) -> int:
    """Lines of a text without its trailing white space (0 for an empty one), items of a list, else 0."""
    if isinstance(value, str):
        text = value.rstrip()
        return text.count("\n") + 1 if text else 0
    if isinstance(value, list):
        return min(len(value), MAX_COUNT)
    return 0


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_COUNT


def program(command: str) -> str | None:
    """The program name of a shell command: its first whitespace-separated word, at most ``PROGRAM_CHARS`` characters,
    when that is a plain word of ``PROGRAM_RE``; else None (nothing of the command is kept)."""
    words = command.split(None, 1)
    word = words[0][:PROGRAM_CHARS] if words else ""
    return word if PROGRAM_RE.fullmatch(word) else None


def _text(key: str, value: str) -> str | None:
    if key in PATH_KEYS:
        return _safe(value[:PATH_CHARS])
    if key in URL_KEYS:
        return _safe(value[:URL_CHARS])
    if key in COMMAND_KEYS:
        return program(value)
    return first_line(value, TEXT_CHARS)


def _value(key: str, value: object) -> object | None:
    """The fact a kept key carries, None when its value is no fact (an object, a list outside ``LIST_KEYS``, a long
    list, a float)."""
    if isinstance(value, bool):
        return value
    if type(value) is int:
        return value if -MAX_COUNT <= value <= MAX_COUNT else None
    if isinstance(value, str):
        return _text(key, value)
    return _list(key, value) if isinstance(value, list) else None


def _list(key: str, value: list[Any]) -> object | None:
    """The fact of a list: under a command key the program name of its first item (never the further items), under a
    key of ``LIST_KEYS`` its short texts, else nothing."""
    if key in COMMAND_KEYS:
        first = value[0] if value else None
        return program(first) if isinstance(first, str) else None
    if key in LIST_KEYS and len(value) <= LIST_ITEMS and all(isinstance(item, str) for item in value):
        return [first_line(item, TEXT_CHARS) for item in value]
    return None


def input_facts(name: str, tool_input: object) -> dict[str, Any]:
    """The facts of a tool call's input (module docstring): the allow-listed keys and the counts."""
    keys = facts_of(name)
    if keys is None:
        return {}
    values = tool_input if isinstance(tool_input, dict) else {}
    facts: dict[str, Any] = {}
    for key in keys:
        if key in values:
            fact = _value(key, values[key])
            if fact is not None:
                facts[key] = fact
    for count, source in COUNTS.get(name, {}).items():
        if _count(values.get(count)):
            facts[count] = values[count]  # a reduced record: its source is gone or already cut (program name)
        elif source in values:
            facts[count] = lines(values[source])
    return facts


def input_summary(facts: Mapping[str, Any]) -> str:
    """The first summary key of the facts with a text (module docstring), else empty."""
    for key in SUMMARY_KEYS:
        value = facts.get(key)
        if isinstance(value, str) and value:
            return _safe(value[:SUMMARY_CHARS])
    return ""


def _parsed(text: object) -> object:
    if not isinstance(text, str):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):  # cut at 64 KiB by an older guest, or nested deeper than the parser takes
        return None


def error_text(name: str, result: str, is_error: bool) -> str:
    """The ``result_summary`` of a call (module docstring): empty unless it failed."""
    if not is_error:
        return ""
    if result == INTERRUPTED:
        return INTERRUPTED
    if name in EXIT_TOOLS:
        if result == REFUSED or result.startswith(TOOL_ERROR):  # Claude Code's own refusal: a fixed code, no text
            return REFUSED
        found = _EXIT_RE.match(result)
        return found.group(0) if found else ""
    if name.startswith(PLATFORM_PREFIX):
        return error_code(result)
    return first_line(result, ERROR_CHARS) if name in ERROR_TEXT_TOOLS else ""


def error_code(result: str) -> str:
    """The error code of a failed platform tool call (``{"error": <code>, "message": ...}``; the message may quote a
    job's output or a page and is never kept), or of a reduced record (the code alone); else empty."""
    if _CODE_RE.fullmatch(result):
        return result
    parsed = _parsed(result)
    code = parsed.get("error") if isinstance(parsed, dict) else None
    return code if isinstance(code, str) and _CODE_RE.fullmatch(code) else ""


def canonical(value: object) -> str:
    """Compact JSON with sorted keys (the form of ``input``)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def result_text(content: object) -> str:
    """The text of a tool result's content: a text as it is, the text blocks of a list joined by a line break (other
    blocks as ``[<type>]``), anything else as JSON."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, dict) and isinstance(block.get("type"), str):
                parts.append(f"[{block['type']}]")
        return "\n".join(parts)
    return "" if content is None else json.dumps(content, sort_keys=True, ensure_ascii=False)


def response_lines(response: object) -> int:
    """``result_lines`` of a successful ``Write``/``Edit`` from its structured response (the hook's ``tool_response``,
    the transcript's ``toolUseResult``): the lines of its ``structuredPatch`` (the changed lines, 0 for a new file);
    a response that is a text or a list of blocks counts the lines of that text. Never the lines of its JSON."""
    if isinstance(response, dict):
        patch = response.get("structuredPatch")
        hunks = patch if isinstance(patch, list) else []
        counts = [len(h["lines"]) for h in hunks if isinstance(h, dict) and isinstance(h.get("lines"), list)]
        return min(sum(counts), MAX_COUNT)
    if isinstance(response, (str, list)):
        return lines(result_text(response))
    return 0


def tool_record(
    tool_use_id: str,
    name: str,
    tool_input: object,
    result: str,
    *,
    is_error: bool,
    duration_ms: int,
    result_lines: int | None = None,
) -> dict[str, Any]:
    """The ``session.tool`` body of a call from its raw input and its whole result text; ``result_lines`` a count the
    caller took already (``response_lines``), else the lines of ``result``."""
    facts = input_facts(name, tool_input)
    record: dict[str, Any] = {
        "tool_use_id": _safe(tool_use_id),
        "name": _safe(name),
        "input_summary": input_summary(facts),
        "input": canonical(facts),
        "result_summary": error_text(name, result, is_error),
        "result_lines": result_lines if result_lines is not None and _count(result_lines) else lines(result),
        "is_error": is_error,
        "duration_ms": duration_ms,
    }
    if kernel_refusal(name, result, is_error):
        record[REFUSED_BY_KERNEL] = True
    return record


def kernel_refusal(name: str, result: str, is_error: bool) -> bool:
    """Whether a failed call of a tool other than ``mcp__*`` names a refusal of the kernel in ``result``
    (``KERNEL_REFUSALS``); its whole result, before the text is dropped."""
    if not is_error or name.startswith(MCP_PREFIX):
        return False
    return KERNEL_REFUSALS.search(result) is not None


def tool_body(body: Mapping[str, Any]) -> dict[str, Any]:
    """A ``session.tool`` body reduced (module docstring); a reduced body comes back unchanged. A key the body lacks
    stays missing, so a body that breaks its contract still breaks it; ``result_lines`` is kept only as a valid count
    and is never counted from ``result_summary`` (optional, left out otherwise)."""
    raw_name = body.get("name")
    name = raw_name if isinstance(raw_name, str) else ""
    result = body.get("result_summary")
    text = result if isinstance(result, str) else ""
    is_error = body.get("is_error") is True
    out = {key: _kept(body[key]) for key in TOOL_KEYS if key in body}
    facts = input_facts(name, _parsed(body.get("input")))
    if "input_summary" in body:
        out["input_summary"] = input_summary(facts)
    if "input" in body:
        out["input"] = canonical(facts)
    if "result_summary" in body:
        out["result_summary"] = error_text(name, text, is_error)
    known = body.get("result_lines")
    if _count(known):
        out["result_lines"] = known
    # Without a valid count (a record of an older guest) the field stays out: its result text may be cut at 64 KiB or
    # be the one-line JSON of a hook's response, so a count of it would be wrong.
    if body.get(REFUSED_BY_KERNEL) is True or kernel_refusal(name, text, is_error):
        # kept as reduced, or taken from an older guest's result text before that text is reduced
        out[REFUSED_BY_KERNEL] = True
    return out


def file_body(body: Mapping[str, Any]) -> dict[str, Any]:
    """A ``session.file`` body with the keys of ``FILE_KEYS`` only (no ``patch``), its texts valid UTF-8."""
    return {key: _kept(body[key]) for key in FILE_KEYS if key in body}


def record_body(kind: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
    """The body of a record of ``kind`` as it may be journaled and sealed: reduced for ``KINDS``, else as it is."""
    if kind == TOOL_KIND:
        return tool_body(body)
    if kind == FILE_KIND:
        return file_body(body)
    return body
