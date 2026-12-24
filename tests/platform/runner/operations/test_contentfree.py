"""The stored forms of operations: no file contents in what reaches the hub (`agent_runner.operations.contentfree`,
owner decision of 2026-12-12, 03-api.md section 10 "Stored forms")."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from agent_runner.operations import contentfree
from tests.platform.contracts.harness import CONTRACTS, ID_BASE, Contracts, StrictValidator, load_json

SECRET = "def secret():\n    return 'file content'\n"
"""A file's content: it must never appear in a stored form."""
LOADED = Contracts.load()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Contract:
    """`contracts/ops/objects.json#/$defs/<name>`."""

    def __init__(self, name: str) -> None:
        schema = {"$ref": f"{ID_BASE}ops/objects.json#/$defs/{name}"}
        self.validator = StrictValidator(schema, registry=LOADED.registry)

    def check(self, instance: Any) -> None:
        self.validator.validate(instance)


def contract(name: str) -> Contract:
    return Contract(name)


# -- commands ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "kept"),
    [
        ("pytest -q", "pytest"),
        ("  /usr/bin/python3.12 -m pytest", "/usr/bin/python3.12"),
        ("cat > a.py <<'EOF'\nprint(1)\nEOF", "cat"),
        ("make\r\nsecond", "make"),
        ("python3 -c 'print(1)'", "python3"),
        ("x" * 65 + " -q", "x" * 64),
        ("x" * 64, "x" * 64),
        ("FOO=1 make", ""),  # an assignment is no plain word
        ("echo$(cat f) x", ""),
        ("'quoted' a", ""),
        ("", ""),
        ("   \n  ", ""),
    ],
)
def test_a_command_keeps_only_its_program_name(command: str, kept: str) -> None:
    """Owner decision of 2026-12-12: already a first line can be code, so only the first word stays, and only when it
    is a plain word of at most 64 characters."""
    assert contentfree.program(command) == kept
    assert len(contentfree.program(command)) <= contentfree.PROGRAM_KEPT


def test_a_run_event_keeps_the_program_name_and_the_measures_of_its_command() -> None:
    command = "cat > a.py <<'EOF'\n" + SECRET + "EOF"
    assert contentfree.run_command(command) == {
        "command": "cat",
        "command_bytes": len(command.encode()),
        "command_sha256": sha(command),
        "command_lines": 4,
    }
    # a first word that is code itself: the event's required `command` is empty, the measures stay
    assert contentfree.run_command("'x' >> f.py") == {
        "command": "",
        "command_bytes": 11,
        "command_sha256": sha("'x' >> f.py"),
        "command_lines": 1,
    }


def test_lines_count_the_lines_of_a_text() -> None:
    counted = [contentfree.lines(text) for text in ("", "a", "a\nb\n", "a\r\nb")]
    assert counted == [0, 1, 2, 2]


def test_digest_and_size_count_utf8() -> None:
    assert contentfree.digest("ä") == sha("ä")
    assert contentfree.size("ä") == 2
    assert contentfree.size("\ud800") == 1  # a lone surrogate counts as its replacement


# -- parameters -------------------------------------------------------------------------------------------------------


def test_host_exec_params_keep_the_program_name_and_the_measures() -> None:
    command = "cat > a.py <<'EOF'\n" + SECRET + "EOF"
    found = contentfree.params(
        "host.exec", {"command": command, "cwd": "~/", "stdin": SECRET, "timeout_seconds": 5, "wait_seconds": 0}
    )
    assert found == {
        "command": "cat",
        "command_bytes": len(command.encode()),
        "command_sha256": sha(command),
        "command_lines": len(command.splitlines()),
        "cwd": "~/",
        "stdin_bytes": len(SECRET.encode()),
        "stdin_sha256": sha(SECRET),
        "timeout_seconds": 5,
        "wait_seconds": 0,
    }
    contract("stored_params_host_exec").check(found)
    assert "file content" not in json.dumps(found)


def test_host_file_params_keep_the_measures_of_the_content() -> None:
    found = contentfree.params("host.file", {"action": "write", "path": "~/a.py", "content": SECRET})
    assert found == {
        "action": "write",
        "path": "~/a.py",
        "content_bytes": len(SECRET.encode()),
        "content_sha256": sha(SECRET),
    }
    contract("stored_params_host_file").check(found)
    assert contentfree.params("host.file", {"action": "read", "path": "~/a.py"}) == {"action": "read", "path": "~/a.py"}


def test_test_run_and_web_request_params() -> None:
    found = contentfree.params("test.run", {"kind": "unit", "command": "pytest -q\n" + SECRET})
    assert found == {
        "kind": "unit",
        "command": "pytest",
        "command_bytes": len(("pytest -q\n" + SECRET).encode()),
        "command_sha256": sha("pytest -q\n" + SECRET),
        "command_lines": 3,
    }
    contract("stored_params_test_run").check(found)
    # a first word that is code itself: the command is left out, its measures stay
    code = "printf 'x' >> f.py"
    assert contentfree.params("test.run", {"kind": "unit", "command": "'" + code + "'"}) == {
        "kind": "unit",
        "command_bytes": len(code) + 2,
        "command_sha256": sha("'" + code + "'"),
        "command_lines": 1,
    }
    item = "0193002d-0000-7000-8000-0000000000c3"
    web = contentfree.params(
        "web.request", {"item": item, "url": "https://a.example/f", "method": "PUT", "body": SECRET}
    )
    assert web == {
        "item": item,
        "url": "https://a.example/f",
        "method": "PUT",
        "body_bytes": len(SECRET.encode()),
        "body_sha256": sha(SECRET),
    }
    contract("stored_params_web_request").check(web)


def test_workvm_request_params_keep_the_program_name_of_the_script() -> None:
    """`workvm.request` names the script whose resource declaration sizes the VM: a script is content."""
    command = "cat > ci.sh <<'EOF'\n# agent-resources: cpus=8 memory=16GiB\n" + SECRET + "EOF"
    found = contentfree.params("workvm.request", {"command": command, "cwd": "/workspace", "size": "large"})
    assert found == {
        "command": "cat",
        "command_bytes": len(command.encode()),
        "command_sha256": sha(command),
        "command_lines": len(command.splitlines()),
        "cwd": "/workspace",
        "size": "large",
    }
    contract("stored_params_workvm_request").check(found)
    assert "file content" not in json.dumps(found)
    assert contentfree.params("workvm.request", {"scope": "session"}) == {"scope": "session"}


def test_malformed_content_fields_are_left_out_and_other_types_kept() -> None:
    # a request the guest refused may name anything: a value that is no text is left out, never kept
    assert contentfree.params("host.exec", {"command": 5, "stdin": ["x"]}) == {}
    assert contentfree.params("host.exec", {"cwd": "~/"}) == {"cwd": "~/"}
    given = {"repo": "o/r", "number": 1}
    assert contentfree.params("github.get_pull_request", given) == given
    assert contentfree.params("github.get_pull_request", given) is not given


# -- results ----------------------------------------------------------------------------------------------------------


def test_host_exec_result_keeps_sizes_and_digests_only() -> None:
    whole = {
        "exit_code": 0,
        "stdout": SECRET,
        "stderr": "",
        "stdout_bytes": 40,
        "stderr_bytes": 0,
        "truncated": False,
        "timed_out": False,
        "duration_ms": 3,
    }
    found = contentfree.result("host.exec", whole)
    assert found == {
        "exit_code": 0,
        "stdout_bytes": 40,
        "stderr_bytes": 0,
        "truncated": False,
        "timed_out": False,
        "duration_ms": 3,
        "stdout_sha256": sha(SECRET),
        "stderr_sha256": sha(""),
    }
    contract("stored_result_host_exec").check(found)
    assert contentfree.result("host.exec", {"stdout": None}) == {}


def test_host_file_result_keeps_the_digest_of_the_content_read() -> None:
    found = contentfree.result(
        "host.file", {"action": "read", "path": "~/a.py", "bytes": 5, "content": SECRET, "encoding": "utf8"}
    )
    assert found == {"action": "read", "path": "~/a.py", "bytes": 5, "encoding": "utf8", "content_sha256": sha(SECRET)}
    contract("stored_result_host_file").check(found)
    written = {"action": "write", "path": "~/a.py", "bytes": 5}
    assert contentfree.result("host.file", written) == written


def test_web_request_result_keeps_the_digest_of_the_body() -> None:
    whole = {"status": 200, "headers": [], "body": SECRET, "body_bytes": 40, "truncated": False, "masked": 0}
    found = contentfree.result("web.request", whole)
    assert found == {
        "status": 200,
        "headers": [],
        "body_bytes": 40,
        "truncated": False,
        "masked": 0,
        "body_sha256": sha(SECRET),
    }
    contract("stored_result_web_request").check(found)
    assert contentfree.result("web.request", {"status": 204}) == {"status": 204}


def test_pull_request_files_lose_their_patches() -> None:
    files: list[Any] = [
        {"path": "a.py", "status": "modified", "additions": 1, "deletions": 0, "patch": "@@\n+" + SECRET},
        "not a file",
    ]
    found = contentfree.result("github.get_pull_request", {"number": 1, "files": files, "body": "the description"})
    assert found == {
        "number": 1,
        "files": [{"path": "a.py", "status": "modified", "additions": 1, "deletions": 0}, "not a file"],
        "body": "the description",
        "truncated": True,  # the patches were left out
    }
    assert "file content" not in json.dumps(found)
    assert contentfree.result("github.get_pull_request", {"number": 1, "files": None}) == {"number": 1, "files": None}
    # files without patches (binary, or a brief read): nothing left out, nothing marked
    plain = {"number": 1, "files": [{"path": "a.png", "status": "added", "additions": 0, "deletions": 0}]}
    assert contentfree.result("github.get_pull_request", {**plain, "truncated": False}) == {**plain, "truncated": False}
    # an answer from the stored form says that patches are missing
    answered = contentfree.answer("github.get_pull_request", found)
    assert (answered["truncated"], answered["files"][0]) == (
        True,
        {"path": "a.py", "status": "modified", "additions": 1, "deletions": 0},
    )


def test_job_logs_lose_their_excerpts_and_keep_their_count() -> None:
    job = {"id": 7, "steps": [], "log": "read", "excerpts": [{"line": 3, "text": SECRET}], "cut": False}
    found = contentfree.result(
        "github.get_job_logs", {"head_sha": "a" * 40, "jobs": [job, {"id": 8, "excerpts": 1}, 3]}
    )
    assert found["jobs"] == [
        {"id": 7, "steps": [], "log": "read", "cut": False, "excerpt_count": 1},
        {"id": 8},
        3,
    ]
    assert "file content" not in json.dumps(found)
    assert contentfree.result("github.get_job_logs", {"jobs": "x"}) == {"jobs": "x"}


def test_test_run_result_loses_its_tail_and_other_types_stay() -> None:
    assert contentfree.result("test.run", {"run_id": "tr-0123456789ab", "tail": SECRET}) == {
        "run_id": "tr-0123456789ab"
    }
    given = {"sha": "a" * 40}
    assert contentfree.result("github.commit", given) == given


def test_a_test_run_result_with_its_lifetime_is_stored_with_it() -> None:
    """ADR-1849: a run the VM's lifetime ended keeps `lifetime` and the reason `lifetime` in its stored form, which
    fits the event contract; the tail goes as for every run."""
    result = {
        "run_id": "tr-0123456789ab",
        "state": "timed_out",
        "exit_code": None,
        "duration_ms": 5_280_000,
        "ready_ms": 1200,
        "summary": None,
        "log": {"bytes": 14, "kept": "nowhere"},
        "tail": SECRET,
        "reason": "lifetime",
        "lifetime": {
            "limit_seconds": 5400,
            "deadline_at": "2026-12-21T10:30:00.000Z",
            "reached": True,
            "cleanup": "deleted",
        },
    }
    stored = contentfree.result("test.run", result)
    assert stored == {key: value for key, value in result.items() if key != "tail"}
    contract("stored_result_test_run").check(stored)
    contract("stored_result").check(stored)


def test_every_stored_result_fits_the_event_contract() -> None:
    """Each type's stored form of a contract fixture of its whole result is a valid `stored_result` and carries none
    of the fixture's content (the fixtures of `contracts/fixtures/ops/<type>.result/valid`)."""
    validator = contract("stored_result")
    for op_type in contentfree.CONTENT_RESULTS:
        folder = CONTRACTS / "fixtures" / "ops" / f"{op_type}.result" / "valid"
        for path in sorted(folder.glob("*.json")):
            found = contentfree.result(op_type, load_json(path))
            validator.check(found)
            for name in ("stdout", "stderr", "content", "body", "tail", "patch", "excerpts"):
                if op_type != "github.get_pull_request" or name != "body":
                    assert f'"{name}"' not in json.dumps(found), (path, name)


# -- answers from a stored result -------------------------------------------------------------------------------------


def test_an_answer_from_a_stored_result_fits_the_type_contract() -> None:
    tail = contentfree.answer("test.run", {"run_id": "tr-0123456789ab"})
    assert tail == {"run_id": "tr-0123456789ab", "tail": contentfree.ELSEWHERE}
    assert contentfree.answer("test.run", {"tail": "kept"}) == {"tail": "kept"}
    logs = contentfree.answer(
        "github.get_job_logs", {"jobs": [{"id": 7, "excerpt_count": 2, "cut": False}, {"id": 8, "excerpts": []}, 3]}
    )
    assert logs == {"jobs": [{"id": 7, "excerpts": [], "cut": True}, {"id": 8, "excerpts": []}, 3]}
    assert contentfree.answer("github.get_job_logs", {"jobs": None}) == {"jobs": None}
    exec_answer = contentfree.answer("host.exec", {"exit_code": 0, "stdout_sha256": "a", "stderr_sha256": "b"})
    assert exec_answer == {"exit_code": 0, "stdout": "", "stderr": "", "truncated": True}
    assert contentfree.answer("host.exec", {"stdout": "x", "stderr": ""}) == {"stdout": "x", "stderr": ""}
    web = contentfree.answer("web.request", {"status": 200, "body_sha256": "a"})
    assert web == {"status": 200, "body": "", "truncated": True}
    assert contentfree.answer("web.request", {"body": "x"}) == {"body": "x"}
    # a read answered from its stored form: the content is empty while `bytes` keeps the size that was read
    read = contentfree.answer("host.file", {"action": "read", "path": "~/a", "bytes": 5, "content_sha256": "a"})
    assert read == {"action": "read", "path": "~/a", "bytes": 5, "content": ""}
    assert contentfree.answer("host.file", {"action": "read", "content": "x"}) == {"action": "read", "content": "x"}
    written = {"action": "write", "path": "~/a", "bytes": 5}
    assert contentfree.answer("host.file", written) == written


def test_answers_from_stored_fixtures_fit_the_result_contract() -> None:
    """A result answered from another device's stored form passes the session's result contract."""
    for op_type in contentfree.CONTENT_RESULTS:
        folder = CONTRACTS / "fixtures" / "ops" / f"{op_type}.result" / "valid"
        validator = contract("result_" + op_type.replace(".", "_"))
        for path in sorted(folder.glob("*.json")):
            validator.check(contentfree.answer(op_type, contentfree.result(op_type, load_json(path))))


# -- the laptop bridge's stage S4b (ADR-904) --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("op_type", "whole", "content"),
    [
        ("host.applescript", {"script": SECRET, "timeout_seconds": 5, "wait_seconds": 30}, "script"),
        ("host.browser.evaluate", {"expression": SECRET, "snapshot": False}, "expression"),
        ("host.browser.type", {"target": "e1", "text": SECRET, "submit": True}, "text"),
    ],
)
def test_the_scripts_and_texts_of_the_laptop_bridge_are_stored_as_size_and_sha256(
    op_type: str, whole: dict[str, Any], content: str
) -> None:
    """An AppleScript, a JavaScript expression and a typed text are code or content: the `operation.params` event keeps
    their size and SHA-256 only (owner decision of 2026-12-12; ADR-904 stage S4b), and the stored form is in the
    contract next to the whole parameters."""
    found = contentfree.params(op_type, whole)
    assert SECRET not in json.dumps(found)
    assert found == {
        **{key: value for key, value in whole.items() if key != content},
        f"{content}_bytes": len(SECRET.encode()),
        f"{content}_sha256": sha(SECRET),
    }
    contract("stored_params_" + op_type.replace(".", "_")).check(found)
    contract("params_" + op_type.replace(".", "_")).check(whole)


def test_the_other_browser_operations_keep_their_parameters() -> None:
    for op_type, whole in (
        ("host.browser.navigate", {"url": "https://example.com/", "wait_until": "load"}),
        ("host.browser.click", {"target": "e3"}),
        ("host.browser.snapshot", {}),
        ("host.browser.screenshot", {"full_page": True}),
    ):
        assert contentfree.params(op_type, whole) == whole


def test_a_page_is_stored_without_its_content_and_answered_marked() -> None:
    """`host.browser.*`: the snapshot, the evaluated value and the picture are the page's content - the result event
    keeps their SHA-256 (`stored_result_host_browser`); a result answered from it is in `result_host_browser` with an
    empty snapshot and value, no picture and `truncated`. An AppleScript's output is stored like `host.exec`'s."""
    whole: dict[str, Any] = {
        "ok": True,
        "url": "https://mail.example/",
        "title": "Inbox",
        "snapshot": '- link "' + SECRET + '" [ref=e1]',
        "truncated": False,
        "value": json.dumps(SECRET),
        "image": {"format": "png", "data": "iVBORw0KGgo="},
    }
    found = contentfree.result("host.browser.evaluate", whole)
    assert SECRET not in json.dumps(found)
    assert found == {
        "ok": True,
        "url": "https://mail.example/",
        "title": "Inbox",
        "truncated": False,
        "snapshot_sha256": sha(whole["snapshot"]),
        "value_sha256": sha(whole["value"]),
        "image_format": "png",
        "image_sha256": sha("iVBORw0KGgo="),
    }
    contract("stored_result_host_browser").check(found)
    contract("stored_result").check(found)
    answered = contentfree.answer("host.browser.evaluate", found)
    assert answered == {
        "ok": True,
        "url": "https://mail.example/",
        "title": "Inbox",
        "truncated": True,
        "snapshot": "",
        "value": "",
    }
    contract("result_host_browser").check(answered)
    # a page without a snapshot, a value or a picture keeps what it has; odd parts are left out
    plain = {"ok": False, "error": "no element", "url": "", "title": "", "snapshot": None, "truncated": False}
    assert contentfree.result("host.browser.click", plain) == {
        key: value for key, value in plain.items() if key != "snapshot"
    }
    assert contentfree.answer("host.browser.click", contentfree.result("host.browser.click", plain)) == plain
    odd = {**plain, "value": 5, "image": {"format": "png"}}
    assert "image_sha256" not in contentfree.result("host.browser.screenshot", odd)
    assert contentfree.result("host.browser.screenshot", {**plain, "image": "x"}) == contentfree.result(
        "host.browser.screenshot", plain
    )
    output = {"exit_code": 0, "stdout": SECRET, "stderr": "", "truncated": False, "timed_out": False}
    stored = contentfree.result("host.applescript", {**output, "duration_ms": 3, "stdout_bytes": 40, "stderr_bytes": 0})
    assert SECRET not in json.dumps(stored)
    assert contentfree.answer("host.applescript", stored)["stdout"] == ""


def test_the_result_files_of_a_run_are_stored_as_counts() -> None:
    """ADR-2488: the hub keeps counts, no path and no hash; an answer from the stored form names both lists empty."""
    entry = {"path": "out/a", "bytes": 1, "sha256": "0" * 64}
    counts = {"count": 1, "bytes": 1, "missing_count": 1, "reason": None, "kept_until": "2026-12-25T09:30:00.000Z"}
    given = {"run_id": "tr-0123456789ab", "present": False, "count": 0, "missing_count": 0, "reason": None}
    result = {
        "run_id": "tr-0123456789ac",
        "state": "passed",
        "exit_code": 0,
        "duration_ms": 1,
        "ready_ms": 1,
        "summary": None,
        "log": None,
        "tail": "out/a",
        "reason": None,
        "files": {**counts, "entries": [entry], "missing": ["gone"]},
        "files_from": [given],
    }
    contract("result_test_run").check(result)
    stored = contentfree.result("test.run", result)
    contract("stored_result_test_run").check(stored)
    assert (stored["files"], stored["files_from"]) == (counts, [given])
    answered = contentfree.answer("test.run", stored)
    contract("result_test_run").check(answered)
    assert (answered["files"]["entries"], answered["files"]["missing"]) == ([], [])
