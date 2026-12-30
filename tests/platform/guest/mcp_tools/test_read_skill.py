"""The platform tool `read_skill` (03-api.md section 8.1, ADR-433 section 4): a session reads the organization's skills
on demand - the list, a `SKILL.md`, another file of a skill, in pages that join back to the exact text. The control
process answers from the installed set; an unknown skill, an unknown path and a path outside the skill get one and
the same refusal, which names no path of the machine; a read is journaled without the skill's name. Every single read of
the largest file of the largest set stays within the maximum through the MCP server.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_guest import mcp as mcp_core
from agent_guest import profiles, sessions, skills
from agent_guest.api_routes import mcp as mcp_routes
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.codex_runtime import enabled_tools
from agent_guest.control import ControlContext
from agent_guest.mcp import ToolCall, ToolError, load_tools
from agent_guest.mcp_tools import read_skill
from agent_guest.sandbox import settings
from agent_guest.schema import SchemaSet
from agent_guest.server import ApiHttpServer
from agent_guest.state import Session
from agent_hub.http import maximum
from agent_hub.profiles import model as hub_profiles
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.mcp.conftest import McpClient
from tests.platform.guest.mcp_tools.conftest import OTHER_SESSION_TOKEN

SKILL_MD = "---\nname: review\ndescription: How we review.\n---\n\nRead `notes/list.md`.\n"
LIMIT_MS = maximum.DEFAULT_MS

Install = Callable[[dict[str, dict[str, bytes]]], Path]


def md(name: str, description: str = "What it is for.", body: str = "") -> bytes:
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}".encode()


def long_paths(char: str) -> list[str]:
    """63 file paths of nearly the longest length, folders of at most 248 bytes."""
    return ["/".join([f"{i:02d}", *[char * 62] * 4]) for i in range(63)]


def _encoded(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, session: Session, api_server: ApiHttpServer) -> Install:
    """Installs a set for the session as the session manager does; the read limit is out of the way."""
    paths = sessions.Paths(sessions_root=str(tmp_path / "srv"))
    monkeypatch.setattr(sessions, "paths_of", lambda _context: paths)
    mcp_routes.server_for(api_server.context).limiter = mcp_core.ReadLimiter(burst=100_000)
    base = Path(paths.session_dir(session.id))
    (base / "home").mkdir(parents=True)

    def work(found: dict[str, dict[str, bytes]]) -> Path:
        skill_set = [
            {"name": name, "files": [{"path": path, "content_b64u": _encoded(data)} for path, data in files.items()]}
            for name, files in found.items()
        ]
        skills.install(str(base), skill_set)
        return base

    return work


def answer(result: dict[str, Any]) -> Any:
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def refused(result: dict[str, Any]) -> Any:
    assert result["isError"] is True
    return json.loads(result["content"][0]["text"])


def records(context: ControlContext, kind: str) -> list[dict[str, Any]]:
    found, _ = context.journal.read(0, 1000)
    return [record["body"] for record in found if record["kind"] == kind]


def whole(mcp: McpClient, arguments: dict[str, Any]) -> tuple[str, int]:
    """The text of every page joined, and the number of pages."""
    text, pages = "", 0
    offset: int | None = 0
    while offset is not None:
        page = answer(mcp.tool("read_skill", {**arguments, "offset": offset}))
        assert 1 <= len(page["text"]) <= skills.PAGE_CHARS
        assert skills.encoded(page) <= skills.PAGE_BYTES
        text, offset, pages = text + page["text"], page["next_offset"], pages + 1
    return text, pages


def test_a_session_lists_reads_a_skill_and_a_file_it_names(
    mcp: McpClient, install: Install, context: ControlContext, schemas: SchemaSet
) -> None:
    install({"review": {"SKILL.md": SKILL_MD.encode(), "notes/list.md": b"- tests\n"}, "b": {"SKILL.md": md("b")}})
    listed = answer(mcp.tool("read_skill", {}))
    assert listed == {
        "skills": [
            {"name": "review", "description": "How we review."},
            {"name": "b", "description": "What it is for."},
        ],
        "next_offset": None,
    }
    body = answer(mcp.tool("read_skill", {"skill": "review"}))
    files = ["SKILL.md", "notes/list.md"]
    assert body == {
        "skill": "review",
        "path": "SKILL.md",
        "text": SKILL_MD,
        "next_offset": None,
        "files": files,
        "next_files_offset": None,
    }
    named = answer(mcp.tool("read_skill", {"skill": "review", "path": "notes/list.md"}))
    assert named == {"skill": "review", "path": "notes/list.md", "text": "- tests\n", "next_offset": None}
    for value in (listed, body, named):
        assert schemas.errors("mcp/tools/read_skill.output.json", value) == []
    # journaled like the guest's other read: the tool and a count, never the skill or its text
    assert records(context, "platform.read") == [{"tool": "read_skill", "result_count": count} for count in (2, 1, 1)]


def test_a_session_without_skills_gets_an_empty_list(mcp: McpClient, install: Install, context: ControlContext) -> None:
    install({})
    assert answer(mcp.tool("read_skill", {})) == {"skills": [], "next_offset": None}
    assert refused(mcp.tool("read_skill", {"skill": "review"}))["error"] == "not_found"
    assert records(context, "platform.read") == [{"tool": "read_skill", "result_count": 0}]


@pytest.mark.parametrize(
    "unit",
    ["Line with words.\n", "\u00e4\u20ac\U0001f600", "\x01", '"\\', "x"],
    ids=["text", "wide", "control", "escaped", "long-line"],
)
def test_a_long_file_comes_in_pages_that_join_back_to_the_exact_text(
    mcp: McpClient, install: Install, unit: str
) -> None:
    text = (unit * 90_000)[: 90_000 // len(unit.encode())]
    install({"review": {"SKILL.md": md("review", body=text), "long.md": text.encode()}})
    joined, pages = whole(mcp, {"skill": "review", "path": "long.md"})
    assert joined == text
    assert pages >= 2 or len(text) <= skills.PAGE_CHARS
    assert whole(mcp, {"skill": "review"})[0] == md("review", body=text).decode()
    # an offset at and beyond the end is an empty last page
    for offset in (len(text), len(text) + 5):
        page = answer(mcp.tool("read_skill", {"skill": "review", "path": "long.md", "offset": offset}))
        assert (page["text"], page["next_offset"]) == ("", None)
    assert "files" not in answer(mcp.tool("read_skill", {"skill": "review", "offset": 5}))


def test_an_empty_file_and_a_list_of_more_than_one_answer(mcp: McpClient, install: Install) -> None:
    install({"review": {"SKILL.md": SKILL_MD.encode(), "empty.md": b""}})
    page = answer(mcp.tool("read_skill", {"skill": "review", "path": "empty.md"}))
    assert (page["text"], page["next_offset"]) == ("", None)
    install({f"s{i:02d}": {"SKILL.md": md(f"s{i:02d}", "\U0001f600" * 230)} for i in range(60)})
    names: list[str] = []
    pages = 0
    offset: int | None = 0
    while offset is not None:
        found = answer(mcp.tool("read_skill", {"offset": offset}))
        assert skills.encoded(found) <= skills.PAGE_BYTES
        names, offset, pages = names + [entry["name"] for entry in found["skills"]], found["next_offset"], pages + 1
    assert names == [f"s{i:02d}" for i in range(60)]
    assert pages > 1


def test_every_unknown_name_gets_the_same_refusal_without_a_path_of_the_machine(
    mcp: McpClient, install: Install, context: ControlContext, tmp_path: Path, schemas: SchemaSet
) -> None:
    base = install({"review": {"SKILL.md": SKILL_MD.encode(), "a/b.md": b"b"}, "b": {"SKILL.md": md("b")}})
    (base / "secret.md").write_text("secret", encoding="utf-8")
    asked: list[dict[str, Any]] = [
        {"skill": "nothing"},
        {"skill": ""},
        {"skill": "../skills/review"},
        {"skill": "index.json"},
        {"skill": "review", "path": "nothing.md"},
        {"skill": "review", "path": ""},
        {"skill": "review", "path": "a"},
        {"skill": "review", "path": "a/../SKILL.md"},
        {"skill": "review", "path": "../b/SKILL.md"},
        {"skill": "review", "path": "../index.json"},
        {"skill": "review", "path": "../../secret.md"},
        {"skill": "review", "path": str(base / "secret.md")},
        {"skill": "review", "path": "SKILL.md\x00"},
        # no valid text: api.sock cannot carry a lone surrogate
        {"skill": "\ud800"},
        {"skill": "review\udfff", "path": "SKILL.md"},
        {"skill": "review", "path": "\ud800.md"},
        {"skill": "nothing", "files_offset": 0},
        {"skill": "\ud800", "files_offset": 0},
    ]
    code, message = read_skill.NOT_FOUND
    for arguments in asked:
        found = refused(mcp.tool("read_skill", arguments))
        assert found == {"error": code, "message": message}, arguments
        assert schemas.errors("mcp/tool-error.json", found) == []
    assert str(tmp_path) not in message
    assert records(context, "platform.refused") == [{"code": "not_found", "tool": "read_skill"}] * len(asked)
    assert records(context, "platform.read") == []


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\n\x00\xff",
        "Gr\u00fcezi\n".encode("latin-1"),
        b"\xff" * skills.RAW_BYTES,
        b"\xff" * (skills.RAW_BYTES + 1),
        b"text " * 8000 + b"\xc3",
        bytes(range(256)) * (skills.MAX_FILE_BYTES // 256),
    ],
    ids=["png", "latin-1", "one-page", "one-byte-more", "cut-character", "largest"],
)
def test_a_file_that_is_not_utf_8_comes_as_base64_pages_that_rebuild_it_exactly(
    mcp: McpClient, install: Install, context: ControlContext, schemas: SchemaSet, data: bytes
) -> None:
    """Review 2 of #2945: a session can read every file of a skill."""
    install({"review": {"SKILL.md": SKILL_MD.encode(), "logo.png": data}})
    text, rebuilt, pages = "", b"", 0
    offset: int | None = 0
    while offset is not None:
        assert offset == len(rebuilt)  # offsets count bytes of the file
        page = answer(mcp.tool("read_skill", {"skill": "review", "path": "logo.png", "offset": offset}))
        assert schemas.errors("mcp/tools/read_skill.output.json", page) == []
        assert page["encoding"] == "base64"
        assert len(page["text"]) <= skills.PAGE_CHARS
        assert skills.encoded(page) <= skills.PAGE_BYTES
        rebuilt += base64.b64decode(page["text"], validate=True)
        text, offset, pages = text + page["text"], page["next_offset"], pages + 1
    assert rebuilt == data
    assert text == base64.b64encode(data).decode("ascii")
    assert pages == -(-len(data) // skills.RAW_BYTES)
    # any byte is a valid offset, one at or beyond the end an empty last page
    odd = answer(mcp.tool("read_skill", {"skill": "review", "path": "logo.png", "offset": 1}))
    assert base64.b64decode(odd["text"]) == data[1 : 1 + skills.RAW_BYTES]
    end = answer(mcp.tool("read_skill", {"skill": "review", "path": "logo.png", "offset": len(data)}))
    assert (end["text"], end["next_offset"], end["encoding"]) == ("", None, "base64")
    assert "encoding" not in answer(mcp.tool("read_skill", {"skill": "review"}))
    assert records(context, "platform.refused") == []


def test_the_file_list_of_a_skill_goes_on_at_files_offset(
    mcp: McpClient, install: Install, context: ControlContext, schemas: SchemaSet
) -> None:
    """Review 2 of #2945: the first answer for a skill names as many files as fit and says where the rest follows."""
    named = long_paths("\U0001f600")
    install({"review": {"SKILL.md": SKILL_MD.encode(), **dict.fromkeys(named, b"x")}})
    first = answer(mcp.tool("read_skill", {"skill": "review"}))
    assert first["text"] == SKILL_MD
    assert schemas.errors("mcp/tools/read_skill.output.json", first) == []
    listed, offset = list(first["files"]), first["next_files_offset"]
    counts = [1]
    while offset is not None:
        found = answer(mcp.tool("read_skill", {"skill": "review", "files_offset": offset}))
        assert set(found) == {"skill", "files", "next_files_offset"}
        assert schemas.errors("mcp/tools/read_skill.output.json", found) == []
        assert skills.encoded(found) <= skills.PAGE_BYTES
        listed, offset = listed + found["files"], found["next_files_offset"]
        counts.append(len(found["files"]))
    assert listed == sorted(["SKILL.md", *named])
    assert len(counts) > 2
    assert records(context, "platform.read") == [{"tool": "read_skill", "result_count": count} for count in counts]
    assert answer(mcp.tool("read_skill", {"skill": "review", "path": listed[-2]}))["text"] == "x"


def test_arguments_that_do_not_go_together_are_refused_with_the_reason(
    mcp: McpClient, install: Install, context: ControlContext
) -> None:
    install({"review": {"SKILL.md": SKILL_MD.encode()}})
    found = refused(mcp.tool("read_skill", {"path": "SKILL.md"}))
    assert (found["error"], found["message"]) == ("params_invalid", read_skill.PATH_ALONE)
    alone: list[dict[str, Any]] = [
        {"files_offset": 0},
        {"skill": "review", "path": "SKILL.md", "files_offset": 0},
        {"skill": "review", "offset": 0, "files_offset": 0},
    ]
    for arguments in alone:
        found = refused(mcp.tool("read_skill", arguments))
        assert (found["error"], found["message"]) == ("params_invalid", read_skill.FILES_OFFSET_ALONE)
    outside: list[dict[str, Any]] = [{"offset": -1}, *({"skill": "review", "files_offset": n} for n in (-1, 65))]
    for arguments in outside:
        assert refused(mcp.tool("read_skill", arguments))["error"] == "params_invalid"
    assert records(context, "platform.refused") == [{"code": "params_invalid", "tool": "read_skill"}] * 7


def test_a_session_reads_only_its_own_set(mcp: McpClient, install: Install, other_session: Session) -> None:
    install({"review": {"SKILL.md": SKILL_MD.encode()}})
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_skill", "arguments": {}}}
    reply = mcp.post(json.dumps(call).encode(), token=OTHER_SESSION_TOKEN).json()["result"]
    assert answer(reply) == {"skills": [], "next_offset": None}


def test_the_op_checks_its_arguments(api_client: ApiClient, install: Install) -> None:
    install({})
    good: dict[str, Any] = {"session_id": SESSION_ID, "skill": None, "path": None, "offset": 0, "files_offset": None}
    assert api_client.call("skill.read", good) == {"result": {"skills": [], "next_offset": None}}
    changes: list[dict[str, Any]] = [
        {"session_id": 5},
        {"skill": 5},
        {"path": 5},
        {"offset": -1},
        {"offset": True},
        {"files_offset": -1},
        {"files_offset": True},
        {"files_offset": "0"},
        {"more": 1},
    ]
    for change in changes:
        with pytest.raises(ApiSockError) as caught:
            api_client.call("skill.read", {**good, **change})
        assert caught.value.code == "request_invalid"
    with pytest.raises(ApiSockError) as caught:
        api_client.call("skill.read", {**good, "session_id": "01a1ee56-5e00-7003-8f1b-340691d99f99"})
    assert caught.value.code == "not_found"


def test_without_the_control_process_the_tool_is_unavailable() -> None:
    class Down:
        def call(self, *_args: object) -> dict[str, Any]:
            raise ApiSockError("unavailable")

    with pytest.raises(ToolError) as caught:
        load_tools()["read_skill"].handler(ToolCall("read_skill", "s", {}, Down(), None))  # type: ignore[arg-type]
    assert caught.value.code == "unavailable"


def test_every_rights_profile_and_every_program_is_offered_the_tool(mcp: McpClient, session: Session) -> None:
    """The first program through its managed settings and `--disallowedTools`, the second through `enabled_tools`, the
    third through the list of the MCP server itself."""
    assert "mcp__platform__read_skill" in settings.build_settings()["permissions"]["allow"]
    named = [{"name": name, "operations": [], "reads": "task"} for name in (*hub_profiles.BUILTIN, "own")]
    assert len(named) > 5
    for profile in (None, *named):
        assert "mcp__platform__read_skill" not in profiles.disallowed_tools(profile), profile
        assert "read_skill" in enabled_tools(profile), profile
    listed = [tool["name"] for tool in mcp.call("tools/list").json()["result"]["tools"]]
    assert "read_skill" in listed


@pytest.mark.timing
def test_every_read_of_the_largest_file_of_the_largest_set_stays_within_the_maximum(
    mcp: McpClient, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    """The maximum of each call: 64 skills of 64 files with long, deep paths, 1 MiB together,
    with one file of 256 KiB whose characters take the most work to cut into pages; every page and every other read,
    each on its own. Then the same with a skill whose file list needs pages and one of 256 KiB that is not UTF-8."""
    slow = "\x01\U0001f600"
    largest = (slow * (skills.MAX_FILE_BYTES // len(slow.encode()))).encode()
    largest += b"x" * (skills.MAX_FILE_BYTES - len(largest))
    size = (skills.MAX_SET_BYTES - len(largest)) // (64 * 64) - 8
    deep = "/".join(["d" * 9] * 24)
    found: dict[str, dict[str, bytes]] = {}
    for number in range(64):
        name = f"s{number:02d}-" + "n" * 59
        files = {f"{deep}/{i:02d}".ljust(250, "p") + ".md": b"y" * size for i in range(62)}
        found[name] = {"SKILL.md": md(name, "d" * 100), **files, "zz.md": b"z"}
    name, last = next(iter(found)), f"{deep}/00".ljust(250, "p") + ".md"
    found[name][last] = largest
    assert {len(files) for files in found.values()} == {64}
    install(found)
    others: list[dict[str, Any]] = [{}, {"skill": name}, {"skill": list(found)[-1], "path": "zz.md"}]
    worst = {"list, SKILL.md and a small file": 0.0, "largest file": 0.0, "file list": 0.0, "base64": 0.0}

    def timed(kind: str, arguments: dict[str, Any]) -> Any:
        started = time.perf_counter()
        result = mcp.tool("read_skill", arguments)
        worst[kind] = max(worst[kind], (time.perf_counter() - started) * 1000)
        return answer(result)

    for arguments in others * 10:
        timed("list, SKILL.md and a small file", arguments)
    text, pages = "", 0
    offset: int | None = 0
    while offset is not None:
        page = timed("largest file", {"skill": name, "path": last, "offset": offset})
        text, offset, pages = text + page["text"], page["next_offset"], pages + 1
    assert text.encode() == largest
    binary = b"\xff" * skills.MAX_FILE_BYTES
    found[name] = {"SKILL.md": md(name, "d" * 100), **dict.fromkeys(long_paths("\U0001f600"), b"x")}
    second = list(found)[1]
    found[second] = {"SKILL.md": md(second, "d" * 100), "logo.png": binary}
    install(found)
    for _ in range(10):
        page = timed("file list", {"skill": name})
        while (at := page["next_files_offset"]) is not None:
            page = timed("file list", {"skill": name, "files_offset": at})
    rebuilt, offset = b"", 0
    while offset is not None:
        page = timed("base64", {"skill": second, "path": "logo.png", "offset": offset})
        rebuilt, offset = rebuilt + base64.b64decode(page["text"]), page["next_offset"]
    assert rebuilt == binary
    with capsys.disabled():
        shown = ", ".join(f"{kind} {value:.1f} ms" for kind, value in worst.items())
        print(f"\nread_skill, slowest single call through the MCP server ({pages} pages): {shown}")
    assert max(worst.values()) <= LIMIT_MS, worst
