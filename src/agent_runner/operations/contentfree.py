"""What the hub stores of an operation: its metadata, never file contents (owner decision of 2026-12-12; ADR-111
addendum 2026-12-12; 03-api.md section 10 "Stored forms").

The owner's decision, verbatim: "agent hub soll keine code kopieren speichern, das macht git". The hub stores no copy
of code or of a file's content in any form - also not sealed - and keeps only what it needs to show what happened.
Every event the runner writes leaves the device for the hub's tables, so the content of an operation stays out of
them:

- `params(op_type, params)` is the body of the `operation.params` event (`register.build`): the parameters with every
  content field replaced by its size and SHA-256 (`CONTENT_PARAMS`) and a command reduced to its program name
  (`program`, with the whole command's size, SHA-256 and line count);
- `result(op_type, result)` is the `result` of the `operation.result` event (`pipeline._finish`): the result with
  every content field replaced by its size and SHA-256 (`CONTENT_RESULTS`), the patches of `github.get_pull_request`
  and the log excerpts of `github.get_job_logs` left out;
- `program(command)` is what a `test.run`, `workvm.run` or `operation.params` keeps of a command: the program name
  only - its first whitespace-separated word, at most `PROGRAM_KEPT` characters and only when it is a plain word, else
  nothing - because already a command's first line can be code (owner decision of 2026-12-12); `run_command` adds the
  whole command's size, SHA-256 and line count for a run event.

The session still gets everything: its answer is the whole result, given to the session's pending MCP call by the
device that ran the operation (`pipeline._deliver`) and kept only in the device's store, sealed with the task's key
(`records`) - never in an event. The size and the SHA-256 tell what the session got and let a person compare it with
git. Every function returns a new value and keeps unknown or malformed fields out rather than in: a value that is not
a text where text is expected is left out.

Not file contents, and so kept: texts a person or a session writes for a reader - the body of a pull request, an
issue, a comment or a review, a commit message, a prompt of a subagent, the text of a mail, a Telegram message or a
`person.request` - and the queries of `loki.query` and `telegram.find`. The scripts and inputs of a command
(`host.exec`, `test.run`, `workvm.request`), contents written or read (`host.file`, `web.request`), patches, log
excerpts and outputs are file contents; so are, of the laptop bridge's stage S4b (ADR-904), an AppleScript and its
output (`host.applescript`), the expression and the typed text of `host.browser.evaluate` and `host.browser.type`, and
the snapshot, evaluated value and picture of a page (`host.browser.*`), which keep their sizes or SHA-256 only.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from typing import Any

PROGRAM_KEPT = 64
"""Characters of a command's first word that are kept (`program`)."""
PLAIN_WORD = re.compile(r"[A-Za-z0-9._/+-]+")
"""A program name that is no code: letters, digits and `. _ / + -` only."""


def digest(text: str) -> str:
    """The SHA-256 of `text` in UTF-8, as 64 lowercase hex digits (a lone surrogate counts as its replacement)."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def size(text: str) -> int:
    """The size of `text` in UTF-8 bytes."""
    return len(text.encode("utf-8", "replace"))


def program(command: str) -> str:
    """What is kept of a command: its first whitespace-separated word, cut to `PROGRAM_KEPT` characters, only when it
    is a plain word (`PLAIN_WORD`) - else nothing (`""`). Already a command's first line can be code (`python3 -c`,
    `echo '...' >> f.py`, `sed -i`, `printf`), so nothing after the program name is kept."""
    words = command.split(None, 1)
    first = words[0][:PROGRAM_KEPT] if words else ""
    return first if PLAIN_WORD.fullmatch(first) else ""


def lines(text: str) -> int:
    """The number of lines of `text` (0 for an empty text)."""
    return len(text.splitlines())


def run_command(command: str) -> dict[str, Any]:
    """What a run event (`test.run`, `workvm.run` of a work VM or a Mac) keeps of its command: the program name
    (`program`, `""` when the first word is no plain word - the event's `command` is required) with the whole
    command's size, SHA-256 and line count."""
    return {
        "command": program(command),
        "command_bytes": size(command),
        "command_sha256": digest(command),
        "command_lines": lines(command),
    }


def _measured(found: dict[str, Any], name: str, value: Any) -> None:
    """`<name>_bytes` and `<name>_sha256` of a text into `found`; nothing for anything else."""
    if isinstance(value, str):
        found[f"{name}_bytes"] = size(value)
        found[f"{name}_sha256"] = digest(value)


def _without(source: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    """`source` without the content fields `names`, each replaced by its size and SHA-256 (`_measured`)."""
    found = {key: value for key, value in source.items() if key not in names}
    for name in names:
        if name in source:
            _measured(found, name, source[name])
    return found


def _command(source: Mapping[str, Any]) -> dict[str, Any]:
    """`source` with its `command` reduced to its program name (`program`, left out when that is no plain word), the
    whole command's size, SHA-256 and line count beside it."""
    found = dict(source)
    command = source.get("command")
    if "command" in source:
        del found["command"]
    if isinstance(command, str):
        name = program(command)
        if name:
            found["command"] = name
        _measured(found, "command", command)
        found["command_lines"] = lines(command)
    return found


def _host_exec_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _without(_command(params), ("stdin",))


def _host_file_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _without(params, ("content",))


def _test_run_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _command(params)


def _web_request_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _without(params, ("body",))


def _host_applescript_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _without(params, ("script",))


def _host_browser_type_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _without(params, ("text",))


def _host_browser_evaluate_params(params: Mapping[str, Any]) -> dict[str, Any]:
    return _without(params, ("expression",))


CONTENT_PARAMS: Mapping[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "host.exec": _host_exec_params,
    "host.file": _host_file_params,
    "host.applescript": _host_applescript_params,
    "host.browser.type": _host_browser_type_params,
    "host.browser.evaluate": _host_browser_evaluate_params,
    "test.run": _test_run_params,
    "workvm.request": _test_run_params,
    "web.request": _web_request_params,
}
"""The types whose parameters carry content, with the function that keeps their metadata."""


def params(op_type: str, given: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters as the `operation.params` event stores them (module docstring)."""
    keep = CONTENT_PARAMS.get(op_type)
    return dict(given) if keep is None else keep(given)


def _pull_request(result: Mapping[str, Any]) -> dict[str, Any]:
    found = dict(result)
    files = result.get("files")
    if isinstance(files, list):
        found["files"] = [
            {key: value for key, value in entry.items() if key != "patch"} if isinstance(entry, Mapping) else entry
            for entry in files
        ]
        if any(isinstance(entry, Mapping) and "patch" in entry for entry in files):
            found["truncated"] = True  # the patches were left out: a result answered from it says so (`answer`)
    return found


def _job(job: Any) -> Any:
    if not isinstance(job, Mapping):
        return job
    found = {key: value for key, value in job.items() if key != "excerpts"}
    excerpts = job.get("excerpts")
    if isinstance(excerpts, list):
        found["excerpt_count"] = len(excerpts)
    return found


def _job_logs(result: Mapping[str, Any]) -> dict[str, Any]:
    found = dict(result)
    jobs = result.get("jobs")
    if isinstance(jobs, list):
        found["jobs"] = [_job(job) for job in jobs]
    return found


def _host_exec_result(result: Mapping[str, Any]) -> dict[str, Any]:
    found = {key: value for key, value in result.items() if key not in ("stdout", "stderr")}
    for name in ("stdout", "stderr"):
        value = result.get(name)
        if isinstance(value, str):
            found[f"{name}_sha256"] = digest(value)
    return found


def _host_file_result(result: Mapping[str, Any]) -> dict[str, Any]:
    found = {key: value for key, value in result.items() if key != "content"}
    content = result.get("content")
    if isinstance(content, str):
        found["content_sha256"] = digest(content)
    return found


def _web_request_result(result: Mapping[str, Any]) -> dict[str, Any]:
    found = {key: value for key, value in result.items() if key != "body"}
    body = result.get("body")
    if isinstance(body, str):
        found["body_sha256"] = digest(body)
    return found


FILE_LISTS = ("entries", "missing")
"""The lists of paths and hashes of a run's result files (`workvm.resultfiles.body`), never stored at the hub."""


def _test_run_result(result: Mapping[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in result.items() if key != "tail"}
    if isinstance(kept.get("files"), Mapping):  # the result files (ADR-2488): counts, no path and no hash
        kept["files"] = _without(kept["files"], FILE_LISTS)
    return kept


def _host_browser_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """`host.browser.*` (ADR-904 stage S4b): the page's address, title and flags; the SHA-256 of the snapshot, the
    evaluated value and the picture the session got instead of them (the page's content)."""
    found = {key: value for key, value in result.items() if key not in ("snapshot", "value", "image")}
    for name in ("snapshot", "value"):
        value = result.get(name)
        if isinstance(value, str):
            found[f"{name}_sha256"] = digest(value)
    image = result.get("image")
    if isinstance(image, Mapping) and isinstance(image.get("data"), str):
        found["image_format"] = image.get("format")
        found["image_sha256"] = digest(image["data"])
    return found


BROWSER_TYPES = (
    "host.browser.navigate",
    "host.browser.snapshot",
    "host.browser.click",
    "host.browser.type",
    "host.browser.evaluate",
    "host.browser.screenshot",
)
"""The operations of the owner's Chrome through the laptop bridge (ADR-904 stage S4b)."""


CONTENT_RESULTS: Mapping[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "github.get_pull_request": _pull_request,
    "github.get_job_logs": _job_logs,
    "host.exec": _host_exec_result,
    "host.applescript": _host_exec_result,
    **dict.fromkeys(BROWSER_TYPES, _host_browser_result),
    "host.file": _host_file_result,
    "web.request": _web_request_result,
    "test.run": _test_run_result,
}
"""The types whose results carry content, with the function that keeps their metadata."""


def result(op_type: str, given: Mapping[str, Any]) -> dict[str, Any]:
    """The result as the `operation.result` event stores it (module docstring)."""
    keep = CONTENT_RESULTS.get(op_type)
    return dict(given) if keep is None else keep(given)


ELSEWHERE = (
    "The output is not kept by the platform hub, and this result came from the device that ran the operation; the"
    " run's log holds the output when one was kept."
)
"""The `tail` of a `test.run` answered from a stored result (`answer`)."""
_DIGESTS = (
    "stdout_sha256",
    "stderr_sha256",
    "content_sha256",
    "body_sha256",
    "snapshot_sha256",
    "value_sha256",
    "image_format",
    "image_sha256",
)


def _answered_job(job: Any) -> Any:
    """A job of a stored `github.get_job_logs` result in the result contract: no excerpts, marked `cut`."""
    if not isinstance(job, Mapping) or "excerpts" in job:
        return job
    found = {key: value for key, value in job.items() if key != "excerpt_count"}
    found.update(excerpts=[], cut=True)
    return found


def _answered_page(found: Mapping[str, Any], out: dict[str, Any]) -> None:
    """A stored `host.browser.*` result in the result contract (`result_host_browser`): a snapshot or a value left out
    is empty, the picture is left out, and the page is marked `truncated`; one without a snapshot has it null."""
    left_out = any(name in found for name in ("snapshot_sha256", "value_sha256", "image_sha256"))
    if "snapshot_sha256" in found:
        out["snapshot"] = ""
    out.setdefault("snapshot", None)
    if "value_sha256" in found:
        out["value"] = ""
    if left_out:
        out["truncated"] = True


def answer(op_type: str, found: Mapping[str, Any]) -> dict[str, Any]:
    """A result for the session's answer from a result another device stored (the original of a duplicate; no run is
    handed to another device since the ADR-631 addendum of 2026-12-12): the stored form of `result` turned back into
    the type's result contract - the digests left out and every missing content marked: an output or a body empty
    and `truncated`, a `test.run`'s tail `ELSEWHERE`, a job's excerpts empty and `cut`, a pull request whose patches
    were left out `truncated` (the stored form sets it, `_pull_request`), a `host.file` read's content empty while
    `bytes` keeps the size that was read - the contract of `result_host_file` has no other marker, and a guest checks
    its answers against that contract (`contract_changes/HOST-BRIDGE.json`), so a non-empty file with an empty content
    is that marker. A whole result (written before 2026-12-12) stays as it is."""
    out = {key: value for key, value in found.items() if key not in _DIGESTS}
    if op_type == "test.run" and "tail" not in out:
        out["tail"] = ELSEWHERE
        if isinstance(out.get("files"), Mapping):  # the counts tell that the lists were longer
            out["files"] = {**{name: [] for name in FILE_LISTS}, **out["files"]}
    elif op_type == "github.get_job_logs" and isinstance(out.get("jobs"), list):
        out["jobs"] = [_answered_job(job) for job in out["jobs"]]
    elif op_type in ("host.exec", "host.applescript") and "stdout" not in out:
        out.update(stdout="", stderr="", truncated=True)
    elif op_type in BROWSER_TYPES:
        _answered_page(found, out)
    elif op_type == "web.request" and "body" not in out:
        out.update(body="", truncated=True)
    elif op_type == "host.file" and "content_sha256" in found and "content" not in out:
        out["content"] = ""
    return out
