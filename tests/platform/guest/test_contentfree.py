"""U-GST-contentfree: what a ``session.tool`` or ``session.file`` record may carry (owner decision of 2026-12-12,
ADR-025 addendum; ``agent_guest/contentfree.py``): metadata, never the content of a file, a command's output or the
free input of an unknown tool. The guest's journal and the runner apply the same reduction (``record_body``)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_guest import contentfree as cf
from agent_guest.control import ControlContext

SECRET = "SECRET-LINE-OF-CODE"
WS = "/srv/sessions/01a1ee56-5e00-7003-8f1b-340691d99f03/work"


def record(
    name: str, tool_input: object, result: str = SECRET + "\nline 2", *, is_error: bool = False
) -> dict[str, Any]:
    """A record as an older guest journaled it: the input as JSON text and the result text."""
    return {
        "tool_use_id": "toolu_1",
        "name": name,
        "input_summary": json.dumps(tool_input)[:256],
        "input": json.dumps(tool_input),
        "result_summary": result,
        "is_error": is_error,
        "duration_ms": 5,
    }


# -- the tools a session uses most: no content survives -----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "tool_input", "facts"),
    [
        ("Read", {"file_path": f"{WS}/a.py", "offset": 10, "limit": 20}, {"file_path": f"{WS}/a.py", "offset": 10,
                                                                          "limit": 20}),
        ("Write", {"file_path": "a.py", "content": f"{SECRET}\nx = 1\n"}, {"file_path": "a.py", "content_lines": 2}),
        (
            "Edit",
            {"file_path": "a.py", "old_string": SECRET, "new_string": f"{SECRET}\n{SECRET}", "replace_all": True},
            {"file_path": "a.py", "replace_all": True, "old_lines": 1, "new_lines": 2},
        ),
        ("MultiEdit", {"file_path": "a.py", "edits": [{"old_string": SECRET, "new_string": "x"}] * 3},
         {"file_path": "a.py", "edits": 3}),
        ("NotebookEdit", {"notebook_path": "n.ipynb", "cell_id": "c1", "new_source": SECRET, "edit_mode": "replace"},
         {"notebook_path": "n.ipynb", "cell_id": "c1", "edit_mode": "replace", "source_lines": 1}),
        ("Grep", {"pattern": "def main", "path": "src", "output_mode": "content", "-n": True, "-C": 2},
         {"pattern": "def main", "path": "src", "output_mode": "content", "-n": True, "-C": 2}),
        ("Glob", {"pattern": "**/*.py"}, {"pattern": "**/*.py"}),
        (
            "Bash",
            {"command": f"cat > a.py <<'EOF'\n{SECRET}\nEOF", "description": "write the file", "timeout": 600000},
            {"command": "cat", "command_lines": 3, "description": "write the file", "timeout": 600000},
        ),
        ("TodoWrite", {"todos": [{"content": SECRET, "status": "pending"}]}, {"todos": 1}),
        ("Task", {"description": "review", "prompt": SECRET, "subagent_type": "general"},
         {"description": "review", "subagent_type": "general"}),
        ("WebFetch", {"url": "https://example.com/a", "prompt": SECRET}, {"url": "https://example.com/a"}),
        ("AskUserQuestion", {"questions": [{"question": SECRET}, {"question": SECRET}]}, {"questions": 2}),
        (
            "mcp__platform__request_operation",
            {"type": "github.commit", "params": {"message": SECRET}},
            {"type": "github.commit"},
        ),
        (
            "mcp__platform__workvm_exec",
            {"command": f"python - <<'EOF'\n{SECRET}\nEOF", "wait_seconds": 30, "stdin": SECRET},
            {"command": "python", "command_lines": 3, "wait_seconds": 30},
        ),
        ("mcp__platform__browser_type", {"target": "e3", "text": SECRET, "submit": True},
         {"target": "e3", "submit": True}),
        ("mcp__platform__browser_evaluate", {"expression": SECRET}, {}),
        ("mcp__other__tool", {"a": SECRET}, {}),
        ("NewTool", {"file_path": SECRET}, {}),
    ],
)  # fmt: skip
def test_each_tool_keeps_its_facts_and_no_content(name: str, tool_input: dict[str, Any], facts: dict[str, Any]) -> None:
    for body in (record(name, tool_input), cf.tool_record("toolu_1", name, tool_input, f"{SECRET}\nline 2",
                                                          is_error=False, duration_ms=5)):  # fmt: skip
        reduced = cf.tool_body(body)
        assert json.loads(reduced["input"]) == facts
        # the built record counts its whole result; an older record has no count, and none is made from its text
        assert (reduced["result_summary"], reduced.get("result_lines")) == ("", 2 if "result_lines" in body else None)
        assert SECRET not in json.dumps(reduced)
        assert cf.tool_body(reduced) == reduced  # idempotent: the guest's journal and the runner both reduce


def test_the_record_of_a_call_and_the_reduction_of_an_older_record_agree() -> None:
    tool_input = {"file_path": "a.py", "content": SECRET}
    built = cf.tool_record("toolu_9", "Write", tool_input, "File created", is_error=False, duration_ms=12)
    assert built == {
        "tool_use_id": "toolu_9",
        "name": "Write",
        "input_summary": "a.py",
        "input": '{"content_lines":1,"file_path":"a.py"}',
        "result_summary": "",
        "result_lines": 1,
        "is_error": False,
        "duration_ms": 12,
    }
    older = {**record("Write", tool_input, "File created"), "tool_use_id": "toolu_9", "duration_ms": 12}
    # the same facts; the older record has no count, so its reduction leaves the optional `result_lines` out
    assert cf.tool_body(older) == {key: value for key, value in built.items() if key != "result_lines"}


def test_every_reduced_record_matches_the_journal_contract(context: ControlContext) -> None:
    for name, tool_input in (("Read", {"file_path": "a"}), ("Bash", {"command": "ls"}), ("X", {})):
        for failed in (False, True):
            body = cf.tool_body(record(name, tool_input, "x" * 70000, is_error=failed))
            assert context.schemas.errors("guest/journal/session.tool.json", body) == []
    patch = {"path": "a.py", "op": "edit", "sha256": "0" * 64, "size": 1, "patch": f"+{SECRET}\n"}
    assert context.schemas.errors("guest/journal/session.file.json", patch) != []
    assert context.schemas.errors("guest/journal/session.file.json", cf.file_body(patch)) == []


# -- results ---------------------------------------------------------------------------------------------------------


def test_errors_keep_their_first_line_only_where_it_is_no_content() -> None:
    long = "File does not exist: " + "x" * 300 + f"\n{SECRET}"
    assert cf.error_text("Read", long, True) == long[: cf.ERROR_CHARS]
    assert cf.error_text("Read", long, False) == ""  # a successful call keeps no text at all
    assert cf.error_text("Bash", f"Exit code 2\n{SECRET}", True) == "Exit code 2"
    assert cf.error_text("Bash", f"{SECRET}\nExit code 2", True) == ""  # output first: nothing
    # a refusal of Claude Code itself keeps only a fixed code: a hook's message in it may quote the command
    refusal = f"<tool_use_error>PreToolUse:Bash hook error: blocked python -c '{SECRET}'</tool_use_error>\nmore"
    assert cf.error_text("Bash", refusal, True) == cf.REFUSED == "refused"
    assert cf.error_text("Bash", cf.REFUSED, True) == cf.REFUSED  # a reduced record reduces to itself
    assert cf.error_text("Grep", cf.INTERRUPTED, True) == cf.INTERRUPTED
    assert cf.error_text("Bash", cf.INTERRUPTED, True) == cf.INTERRUPTED
    # a platform tool keeps its error code only: its message may quote a job's output or a page
    for tool in ("workvm_output", "workvm_browse", "browser_snapshot", "workvm_exec", "get_task"):
        failed = json.dumps({"error": "params_invalid", "message": f"output: {SECRET}"})
        assert cf.error_text(f"mcp__platform__{tool}", failed, True) == "params_invalid"
        assert cf.error_text(f"mcp__platform__{tool}", "params_invalid", True) == "params_invalid"  # reduced
        assert cf.error_text(f"mcp__platform__{tool}", f"{SECRET} happened", True) == ""
    assert cf.error_code(json.dumps({"error": "Not A Code", "message": "x"})) == ""
    assert cf.error_code(json.dumps(["error"])) == ""
    # every tool but the built-in file tools keeps no error text: the subagent's answer, a fetched page, an output
    for tool in ("Task", "Agent", "WebFetch", "WebSearch", "BashOutput", "UnknownTool"):
        assert cf.error_text(tool, f"{SECRET}\nmore", True) == ""


def test_lines_count_texts_and_lists() -> None:
    assert [cf.lines(value) for value in ("", "  \n\t", "a", "a\nb\n\n", ["x", "y"], 7, None)] == [0, 0, 1, 2, 2, 0, 0]
    assert cf.first_line("a\r\nb", 10) == "a"
    assert cf.first_line("abcdef\nb", 3) == "abc"
    assert cf.first_line("a\ud800b", 10) == "a?b"  # valid UTF-8 for the journal


def test_every_kept_text_is_valid_utf8() -> None:
    """A lone surrogate (a transcript line can carry one) becomes ``?`` in a path, a URL, a summary and a passed-through
    text, so the journal can encode the record (it would raise UnicodeEncodeError and lose its whole batch)."""
    lone = "\ud800"
    built = cf.tool_record(f"t{lone}", f"Read{lone}", {}, "", is_error=False, duration_ms=1)
    assert (built["tool_use_id"], built["name"]) == ("t?", "Read?")
    read = cf.tool_record("t", "Read", {"file_path": f"a{lone}.py"}, "", is_error=False, duration_ms=1)
    assert (read["input_summary"], json.loads(read["input"])) == ("a?.py", {"file_path": "a?.py"})
    fetch = cf.tool_record("t", "WebFetch", {"url": f"https://x/{lone}"}, "", is_error=False, duration_ms=1)
    assert (fetch["input_summary"], json.loads(fetch["input"])) == ("https://x/?", {"url": "https://x/?"})
    assert cf.input_summary({"path": lone * 300}) == "?" * cf.SUMMARY_CHARS
    older = {**record("Read", {"file_path": "a"}), "tool_use_id": f"t{lone}"}
    assert cf.tool_body(older)["tool_use_id"] == "t?"
    summary = {"path": f"d{lone}", "op": "summary", "files": 2, "paths": [f"d{lone}/a", 3], "reason": "bulk"}
    assert cf.file_body(summary) == {**summary, "path": "d?", "paths": ["d?/a", 3]}
    for body in (built, read, fetch, cf.tool_body(older), cf.file_body(summary)):
        json.dumps(body, ensure_ascii=False).encode("utf-8")  # never raises


def test_a_kernel_refusal_is_kept_as_a_fact_before_the_text_goes() -> None:
    """KOR-60: a failed shell command keeps only its exit code, so the refusal is taken from the whole result."""
    output = f"{SECRET}\ncat: locked.txt: Permission denied\nExit code 1"
    built = cf.tool_record("t", "Bash", {"command": "cat locked.txt"}, output, is_error=True, duration_ms=1)
    assert (built["result_summary"], built[cf.REFUSED_BY_KERNEL]) == ("", True)
    assert cf.tool_body(built) == built  # kept by every further reduction
    # a record of an older guest: taken from its result text before that text is reduced
    raw = record("Bash", {"command": "cat x"}, "Exit code 1\nEPERM: operation not permitted", is_error=True)
    older = cf.tool_body(raw)
    assert (older["result_summary"], older[cf.REFUSED_BY_KERNEL]) == ("Exit code 1", True)
    assert SECRET not in json.dumps(built)
    for name, result, failed in (
        ("Bash", "Exit code 1\nno such file", True),  # another error
        ("Bash", "Permission denied", False),  # a success that quotes it
        ("mcp__platform__workvm_exec", '{"error": "unavailable", "message": "EACCES"}', True),  # not the session's
    ):
        assert cf.REFUSED_BY_KERNEL not in cf.tool_record("t", name, {}, result, is_error=failed, duration_ms=1)
        assert cf.REFUSED_BY_KERNEL not in cf.tool_body(record(name, {}, result, is_error=failed))
    assert cf.REFUSED_BY_KERNEL not in cf.tool_body({**record("Read", {}), cf.REFUSED_BY_KERNEL: "yes"})


def test_response_lines_count_the_patch_of_a_structured_response() -> None:
    patch = [{"lines": [" a", "-b", "+c"]}, {"lines": ["+d"]}, {"lines": "no list"}, "no hunk"]
    assert cf.response_lines({"structuredPatch": patch, "originalFile": "a\nb\nc\nd\n"}) == 4
    assert cf.response_lines({"type": "create", "content": "a\nb\n", "structuredPatch": []}) == 0
    assert cf.response_lines({"type": "create"}) == 0
    assert cf.response_lines("r\n" * 3) == 3
    assert cf.response_lines([{"type": "text", "text": "a\nb"}, {"type": "image"}]) == 3
    assert cf.response_lines(None) == 0
    assert cf.result_text({"k": 1}) == '{"k": 1}'


# -- values ----------------------------------------------------------------------------------------------------------


def test_each_kept_value_is_reduced_by_its_key() -> None:
    long = "p" * 5000
    tool_input = {
        "file_path": long,
        "url": "u" * 3000,
        "command": "c" * 300 + "\nsecond",
        "description": "d" * 300 + "\nsecond",
        "timeout": 2**60,  # beyond a JSON-safe integer: left out
        "run_in_background": False,
    }
    facts = cf.input_facts("Bash", tool_input)
    assert facts == {
        "command": "c" * cf.PROGRAM_CHARS,
        "command_lines": 2,
        "description": "d" * cf.TEXT_CHARS,
        "run_in_background": False,
    }
    assert cf.input_facts("Read", {"file_path": long})["file_path"] == "p" * cf.PATH_CHARS
    assert cf.input_facts("WebFetch", {"url": "u" * 3000})["url"] == "u" * cf.URL_CHARS
    domains = {"query": "q", "allowed_domains": ["a.example\nb"], "blocked_domains": ["x"] * 21}
    assert cf.input_facts("WebSearch", domains) == {"query": "q", "allowed_domains": ["a.example"]}
    odd = {"pattern": {"not": "text"}, "path": 1.5, "glob": ["a", 1], "-n": True, "offset": -3}
    assert cf.input_facts("Grep", odd) == {"-n": True, "offset": -3}


@pytest.mark.parametrize("tool", ["Bash", "mcp__platform__workvm_exec"])
def test_a_command_given_as_a_list_keeps_at_most_the_program_name(tool: str) -> None:
    script = [f"python -c '{SECRET}'", f"echo {SECRET}"]
    facts = cf.input_facts(tool, {"command": script})
    assert facts == {"command": "python", "command_lines": 2}  # the list's items are counted, never kept
    assert SECRET not in json.dumps(cf.tool_record("t", tool, {"command": script}, "", is_error=False, duration_ms=1))
    assert cf.input_facts(tool, {"command": ["A=1 make", "x"]}) == {"command_lines": 2}  # no plain program name
    assert cf.input_facts(tool, {"command": []}) == {"command_lines": 0}
    assert cf.input_facts(tool, {"command": [3, "git"]}) == {"command_lines": 2}


def test_a_list_is_kept_only_under_a_list_key() -> None:
    """Free text in a list - descriptions, patterns, paths, queries - is no fact: only the domains of WebSearch keep a
    list."""
    keys = (
        ("Bash", "description"),
        ("Grep", "pattern"),
        ("Read", "file_path"),
        ("WebSearch", "query"),
        ("WebFetch", "url"),
        ("Task", "description"),
        ("mcp__platform__browser_type", "target"),
    )
    for tool, key in keys:
        assert key not in cf.input_facts(tool, {key: [SECRET, "b"]})
    assert cf.input_facts("WebSearch", {"blocked_domains": ["a.example", "b.example"]}) == {
        "blocked_domains": ["a.example", "b.example"]
    }


@pytest.mark.parametrize(
    ("command", "kept"),
    [
        ("git status --short", "git"),
        ("./scripts/ci.sh --fast", "./scripts/ci.sh"),
        ("python3 -c 'import os; print(os.environ)'", "python3"),
        ("  npm\ttest", "npm"),
        (f"cat > a.py <<'EOF'\n{SECRET}\nEOF", "cat"),
        ("x" * 100 + " arg", "x" * 64),
        ("A=1 make", None),  # an assignment first: no plain program name, nothing kept
        ("echo $(cat secret.txt)", "echo"),
        ("$(cat secret.txt)", None),
        ("'quoted program' arg", None),
        ("", None),
        ("   ", None),
    ],
)
def test_a_command_keeps_only_its_program_name(command: str, kept: str | None) -> None:
    """Owner rule (2026-12-12): no code in any form - a command keeps its program name only, a plain word."""
    assert cf.program(command) == kept
    facts = cf.input_facts("Bash", {"command": command})
    assert facts.get("command") == kept
    assert facts["command_lines"] == cf.lines(command)
    assert cf.input_facts("Bash", facts) == facts  # idempotent


def test_counts_are_taken_from_the_source_or_kept_from_a_reduced_record() -> None:
    assert cf.input_facts("Write", {"content": "a\nb"}) == {"content_lines": 2}
    assert cf.input_facts("Write", {"content_lines": 7}) == {"content_lines": 7}
    # a valid count wins over its source: a reduced record keeps it (its source is cut or already a count)
    assert cf.input_facts("Write", {"content": "a\nb", "content_lines": 99}) == {"content_lines": 99}
    assert cf.input_facts("MultiEdit", {"edits": 3}) == {"edits": 3}
    reduced = cf.input_facts("Bash", {"command": "cat <<EOF", "command_lines": 4})
    assert reduced == {"command": "cat", "command_lines": 4}
    assert cf.input_facts("Write", {"content": "a\nb", "content_lines": "7"}) == {"content_lines": 2}
    assert cf.input_facts("Write", {"content_lines": "7"}) == {}
    assert cf.input_facts("Write", {"content_lines": True}) == {}
    assert cf.input_facts("Write", {"content_lines": -1}) == {}
    assert cf.input_facts("Write", "not an object") == {}
    assert cf.input_facts("Unknown", {"content": "x"}) == {}


def test_the_summary_is_the_first_summary_fact() -> None:
    assert cf.input_summary({"path": "src", "pattern": "x"}) == "src"
    assert cf.input_summary({"pattern": "", "type": "github.commit"}) == "github.commit"
    assert cf.input_summary({"command": "c" * 300}) == "c" * cf.SUMMARY_CHARS
    assert cf.input_summary({"offset": 3}) == ""
    assert cf.facts_of("mcp__platform__nope") is None
    assert cf.facts_of("mcp__platform__get_context") == ()
    assert cf.facts_of("Read") == ("file_path", "offset", "limit", "pages")


# -- whole bodies ----------------------------------------------------------------------------------------------------


def test_a_body_of_another_form_stays_of_its_form() -> None:
    """A key the body lacks stays missing and a value of another type is reduced to nothing, so a body that breaks the
    contract still breaks it (the journal's schema check and the runner's checks decide as before)."""
    partial = {"tool_use_id": "t", "name": 5, "result_summary": 3, "extra": SECRET}
    assert cf.tool_body(partial) == {"tool_use_id": "t", "name": 5, "result_summary": ""}
    assert cf.tool_body({"name": "Read"}) == {"name": "Read"}
    unparsable = {**record("Read", {}), "input": '{"file_path": "a.py", "content": "' + SECRET}  # cut at 64 KiB
    assert json.loads(cf.tool_body(unparsable)["input"]) == {}
    deep = {**record("Read", {}), "input": "[" * 100000}
    assert cf.tool_body(deep)["input"] == "{}"
    not_text = {**record("Read", {}), "input": {"file_path": "a.py"}}
    assert cf.tool_body(not_text)["input"] == "{}"
    counted = {**record("Read", {"file_path": "a"}), "result_lines": 12}
    assert cf.tool_body(counted)["result_lines"] == 12
    invalid = {**record("Read", {"file_path": "a"}), "result_lines": -1}
    assert "result_lines" not in cf.tool_body(invalid)  # no valid count: left out, never counted from the text
    cut_older = record("Read", {"file_path": "a"}, "line\n" * 13107)  # an older guest's result cut at 64 KiB
    assert "result_lines" not in cf.tool_body(cut_older)


def test_a_file_record_keeps_its_metadata_only() -> None:
    edit = {"path": "a.py", "op": "edit", "sha256": "0" * 64, "size": 3, "patch": f"+{SECRET}", "content": SECRET}
    assert cf.file_body(edit) == {"path": "a.py", "op": "edit", "sha256": "0" * 64, "size": 3}
    summary = {"path": "src", "op": "summary", "files": 2, "deleted": 0, "bytes": 2, "paths": ["a", "b"],
               "reason": "bulk", "patch": "+x"}  # fmt: skip
    assert "patch" not in cf.file_body(summary)
    assert cf.file_body(summary) == {key: value for key, value in summary.items() if key != "patch"}


def test_record_body_reduces_only_the_two_kinds() -> None:
    output = {"message_id": "m", "role": "assistant", "text": SECRET, "turn": 1}
    assert cf.record_body("session.output", output) is output
    assert "patch" not in cf.record_body("session.file", {"path": "a", "patch": "+x"})
    assert SECRET not in json.dumps(cf.record_body("session.tool", record("Read", {"file_path": "a"})))
    assert {cf.TOOL_KIND, cf.FILE_KIND} == cf.KINDS
    assert cf.canonical({"b": 1, "a": "ü"}) == '{"a":"ü","b":1}'


def test_the_journal_reduces_whatever_a_producer_hands_in(context: ControlContext) -> None:
    """`Journal.insert` is the guest's last guard: a record with content (an older producer, a mistake) is written
    reduced."""
    session = "01a1ee56-5e00-7003-8f1b-340691d99f03"
    context.journal.append("session.tool", record("Read", {"file_path": "a.py"}), session)
    context.journal.append("session.file", {"path": "a.py", "op": "write", "sha256": "0" * 64, "size": 1,
                                            "patch": f"+{SECRET}"}, session)  # fmt: skip
    context.journal.append("session.output", {"message_id": "m", "role": "assistant", "text": "ok", "turn": 1}, session)
    found, _ = context.journal.read(0, 10)
    assert [row["kind"] for row in found] == ["session.tool", "session.file", "session.output"]
    assert SECRET not in json.dumps(found)
    assert found[0]["body"]["input"] == '{"file_path":"a.py"}'
    assert set(found[1]["body"]) == {"path", "op", "sha256", "size"}
