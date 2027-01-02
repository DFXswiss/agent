"""`agent-platform mission` - the mission every orchestrator of a user shares (11-agent-access.md section 8.4).

The four documents are the user's `orchestrator_*` records at the hub fake, sealed under the user's `CK`. The tests
cover the shipped default, reading, writing on a named version, two orchestrators that write at the same moment, the
lists, the history, and the same commands in the session of the hosted orchestrator (a staged `--file`).
"""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_platform import connector, credentials, mission, relay
from agent_platform.account import Account
from agent_platform.cli import API_KEY_KINDS
from agent_platform.commands import MAX_STDIN
from agent_platform.resign import REPAIR, Resigner
from agent_platform.state import Home
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.credential import open_credential, seal_credential
from agent_runner.crypto.encoding import body_json, parse_json
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .test_credkey import seal

KIND = {name: document.kind for name, document in mission.DOCUMENTS.items()}
REPO, OTHER = "example-org/example-repo", "example-org/other"


def stored(hub: HubFake, user: User, name: str) -> Any:
    """The content of the document at the hub, opened with the user's key."""
    record = hub.credentials[(user.id, KIND[name])]["record"]
    body = parse_json(open_credential(user.cred_keys[record["header"]["epoch"]], record, user.identity.sig_public()))
    assert isinstance(body, dict)
    return body[mission.DOCUMENTS[name].field]


def shown(tool: Tool, name: str) -> dict[str, Any]:
    code, answer = tool.run("mission", "show", "--doc", name)
    assert code == 0, answer
    [document] = answer["documents"]
    return dict(document)


def base(hub: HubFake, user: User, name: str) -> tuple[str, ...]:
    """The options that name the stored document as the base of a write."""
    header = hub.credentials[(user.id, KIND[name])]["record"]["header"]
    return ("--base-version", str(header["version"]), "--base-record", header["id"])


def refused(tool: Tool, *argv: str, stdin: str = "") -> dict[str, Any]:
    code, answer = tool.run("mission", *argv, stdin=stdin)
    assert code == 1, answer
    return answer


def test_without_a_stored_mission_the_neutral_default_is_shown(tool: Tool, hub: HubFake, account: User) -> None:
    code, answer = tool.run("mission", "show", "--json")
    assert code == 0, answer
    assert [found["doc"] for found in answer["documents"]] == ["mission", "repositories", "instructions", "state"]
    assert {(d["status"], d["version"], d["record"], d["written_at"], d["author"]) for d in answer["documents"]} == {
        ("default", 0, None, None, None)
    }
    text, repositories, instructions, state = (
        found[mission.DOCUMENTS[found["doc"]].field] for found in answer["documents"]
    )
    assert (text, repositories, instructions, state) == (mission.default_mission(), [], [], "")
    assert hub.credentials == {}


def test_the_default_fits_its_contract_and_names_nobody() -> None:
    """The repository ships a general mission: no address, repository, account or link in it."""
    text = mission.default_mission()
    assert credentials.valid_body(KIND["mission"], {"text": text})
    assert re.findall(r"https?://|@|#[0-9]|\b[\w-]+/[\w-]+\b", text) == []
    # the order of a pass
    points = [
        "Red checks",
        "Red, missing or old rows of the heavy runs",
        "Questions",
        "Pull requests with",
        "Merge blockers",
        "Stuck",
        "Finished",
    ]
    assert re.findall(r"^\d\. (" + "|".join(points) + ")", text, re.MULTILINE) == points


def test_set_stores_a_version_and_the_next_one_names_it(tool: Tool, hub: HubFake, account: User) -> None:
    code, done = tool.run("mission", "set", "--doc", "state", "--text", "Pass 1.\n\n")
    record = hub.credentials[(account.id, KIND["state"])]["record"]["header"]["id"]
    assert (code, done) == (0, {"ok": True, "doc": "state", "stored": True, "version": 1, "record": record})
    assert stored(hub, account, "state") == "Pass 1."
    found = shown(tool, "state")
    assert found["record"] == record
    assert (found["status"], found["version"], found["text"]) == ("stored", 1, "Pass 1.")
    assert found["author"] == {"id": account.id, "who": "user"}
    assert found["written_at"].endswith("Z")
    on = ("--base-version", str(done["version"]), "--base-record", done["record"])
    second = tool.run("mission", "set", "--doc", "state", "--text", "-", *on, stdin="Pass 2.")[1]
    assert (second["version"], second["record"]) == (2, record)
    assert stored(hub, account, "state") == "Pass 2."


@pytest.mark.parametrize(
    ("on", "reason"),
    [
        ([], "mission_base_missing"),
        (["--base-version", "2"], "mission_base_missing"),
        (["--base-record", "<record>"], "mission_base_missing"),
        (["--base-version", "1", "--base-record", "<record>"], "mission_base_stale"),
        (["--base-version", "0", "--base-record", "<record>"], "mission_base_stale"),
        (["--base-version", "2", "--base-record", "0193002d-0000-7000-8000-0000000000a1"], "mission_base_stale"),
    ],
)
def test_set_on_another_version_changes_nothing_and_names_the_present_one(
    tool: Tool, hub: HubFake, account: User, on: list[str], reason: str
) -> None:
    assert tool.run("mission", "set", "--doc", "state", "--text", "one")[0] == 0
    assert tool.run("mission", "set", "--doc", "state", "--text", "two", *base(hub, account, "state"))[0] == 0
    record = base(hub, account, "state")[-1]
    answer = refused(tool, "set", "--doc", "state", "--text", "three", *(record if o == "<record>" else o for o in on))
    assert (answer["error"], answer["reason"]) == ("invalid_argument", reason)
    assert (answer["doc"], answer["version"], answer["record"]) == ("state", 2, record)
    assert "mission show --doc" in answer["next"]
    assert stored(hub, account, "state") == "two"


def test_a_base_version_without_a_stored_document_is_stale(tool: Tool, hub: HubFake, account: User) -> None:
    answer = refused(tool, "set", "--doc", "mission", "--text", "x", "--base-version", "4")
    assert (answer["reason"], answer["version"], answer["record"]) == ("mission_base_stale", 0, None)
    answer = refused(tool, "set", "--doc", "mission", "--text", "x", "--base-record", str(uuid7()))
    assert (answer["reason"], answer["version"]) == ("mission_base_stale", 0)
    assert tool.run("mission", "set", "--doc", "mission", "--text", "x", "--base-version", "0")[1]["version"] == 1


def meanwhile(hub: HubFake, user: User, name: str, content: Any, *, recreated: bool = False) -> None:
    """Another orchestrator stores `content` right before the next write of the tool reaches the hub, once; with
    `recreated` it deletes the document first, so the new record is at version 1."""
    write = hub.r_credential_put

    def raced(request: Any, body: Any, kind: str) -> tuple[int, Any]:
        hub.restore("r_credential_put")
        before = hub.credentials.get((user.id, kind))
        seal(hub, user, kind, {mission.DOCUMENTS[name].field: content})
        if before is not None and not recreated:
            header = {**before["record"]["header"], "version": before["version"] + 1}
            for field in ("salt", "nonce"):
                header.pop(field)
            body_of = {mission.DOCUMENTS[name].field: content}
            sealed = seal_credential(user.cred_keys[1], header, body_json(body_of), user.identity.sig)
            hub.credentials[(user.id, kind)] = {"record": sealed, "version": header["version"]}
        return write(request, body, kind)

    hub.override("r_credential_put", raced)


def test_two_orchestrators_never_overwrite_each_other(tool: Tool, hub: HubFake, account: User) -> None:
    """The other one writes between this one's read and write: `set` is refused with the version the other stored."""
    assert tool.run("mission", "set", "--doc", "state", "--text", "one")[0] == 0
    meanwhile(hub, account, "state", "the other's")
    answer = refused(tool, "set", "--doc", "state", "--text", "mine", *base(hub, account, "state"))
    assert (answer["reason"], answer["version"]) == ("mission_base_stale", 2)
    assert stored(hub, account, "state") == "the other's"
    # also for the first version of a document
    meanwhile(hub, account, "mission", "the other's")
    answer = refused(tool, "set", "--doc", "mission", "--text", "mine")
    assert (answer["reason"], answer["version"]) == ("mission_base_missing", 1)
    assert stored(hub, account, "mission") == "the other's"


def test_a_document_deleted_and_created_again_is_never_overwritten(tool: Tool, hub: HubFake, account: User) -> None:
    """A reads version 1, B deletes the document and creates it again (version 1 again), A writes: refused, with the
    record that is stored now."""
    assert tool.run("mission", "set", "--doc", "state", "--text", "one")[0] == 0
    read = shown(tool, "state")
    on = ("--base-version", str(read["version"]), "--base-record", read["record"])
    assert tool.run("credentials", "delete", "--kind", KIND["state"])[0] == 0
    code, again = tool.run("mission", "set", "--doc", "state", "--text", "the other's")
    assert (code, again["version"]) == (0, 1)
    assert again["record"] != read["record"]
    answer = refused(tool, "set", "--doc", "state", "--text", "mine", *on)
    assert (answer["reason"], answer["version"], answer["record"]) == ("mission_base_stale", 1, again["record"])
    assert stored(hub, account, "state") == "the other's"


def test_a_document_created_again_right_before_the_write_stays(tool: Tool, hub: HubFake, account: User) -> None:
    """The same between the tool's own read and its write, where only the hub can tell: it refuses the other record,
    and the tool judges what is stored now."""
    assert tool.run("mission", "set", "--doc", "state", "--text", "one")[0] == 0
    on = base(hub, account, "state")
    meanwhile(hub, account, "state", "the other's", recreated=True)
    answer = refused(tool, "set", "--doc", "state", "--text", "mine", *on)
    assert (answer["reason"], answer["version"]) == ("mission_base_stale", 1)
    assert answer["record"] == base(hub, account, "state")[-1] != on[-1]
    assert stored(hub, account, "state") == "the other's"
    # a list is changed again on the new record
    assert tool.run("mission", "repositories", "add", "--repo", REPO)[0] == 0
    meanwhile(hub, account, "repositories", [OTHER], recreated=True)
    done = tool.run("mission", "repositories", "add", "--repo", "example-org/third")[1]
    assert (done["version"], done["record"]) == (2, base(hub, account, "repositories")[-1])
    assert stored(hub, account, "repositories") == [OTHER, "example-org/third"]


@pytest.mark.parametrize(("family", "key_kind"), sorted(API_KEY_KINDS.items()))
def test_an_api_key_created_again_right_before_a_write_is_kept(
    tool: Tool, hub: HubFake, account: User, family: str, key_kind: str
) -> None:
    """A write without a guard judges nothing, so it is not made again on a record another client created after a
    deletion at the same version: the hub's refusal is the answer, and the replacement key stays."""
    store = ("credentials", "set-api-key", "--family", family)
    assert tool.run(*store, stdin="sk-test-first")[0] == 0
    write = hub.r_credential_put
    writes: list[str] = []

    def raced(request: Any, body: Any, kind: str) -> tuple[int, Any]:
        if not writes:
            seal(hub, account, kind, {"key": "sk-test-replacement"})
        writes.append(kind)
        return write(request, body, kind)

    hub.override("r_credential_put", raced)
    code, answer = tool.run(*store, stdin="sk-test-late")
    assert (code, answer["error"], answer["hub_error"]) == (1, "hub_refused", "request_invalid")
    assert writes == [key_kind]
    record = hub.credentials[(account.id, key_kind)]["record"]
    kept = open_credential(account.cred_keys[record["header"]["epoch"]], record, account.identity.sig_public())
    assert parse_json(kept) == {"key": "sk-test-replacement"}


def test_a_change_of_a_list_keeps_what_another_orchestrator_added(tool: Tool, hub: HubFake, account: User) -> None:
    assert tool.run("mission", "repositories", "add", "--repo", REPO)[1]["version"] == 1
    meanwhile(hub, account, "repositories", [REPO, OTHER])
    code, done = tool.run("mission", "repositories", "add", "--repo", "example-org/third")
    assert (code, done["version"]) == (0, 3)
    assert stored(hub, account, "repositories") == [REPO, OTHER, "example-org/third"]


def test_repositories_are_added_and_removed_once(tool: Tool, hub: HubFake, account: User) -> None:
    done = tool.run("mission", "repositories", "add", "--repo", REPO, "--repo", OTHER)[1]
    assert (done["doc"], done["stored"], done["version"]) == ("repositories", True, 1)
    again = tool.run("mission", "repositories", "add", "--repo", REPO.upper())[1]
    assert (again["stored"], again["version"]) == (False, 1)
    assert tool.run("mission", "repositories", "remove", "--repo", "example-org/none")[1]["stored"] is False
    assert tool.run("mission", "repositories", "remove", "--repo", REPO.upper())[1]["version"] == 2
    assert stored(hub, account, "repositories") == [OTHER]
    answer = refused(tool, "repositories", "add", "--repo", "no repository")
    assert (answer["error"], answer["reason"]) == ("invalid_argument", "mission_invalid")
    assert shown(tool, "repositories")["repositories"] == [OTHER]


def test_a_change_that_stores_nothing_names_no_record_that_does_not_exist(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """Its `version` and `record` are the base of the next `mission set`, also while nothing is stored."""
    remove = ("mission", "repositories", "remove", "--repo", OTHER)
    nothing = {"ok": True, "doc": "repositories", "stored": False, "version": 0, "record": None}
    assert tool.run(*remove) == (0, nothing)
    assert hub.credentials == {}
    put = ("mission", "set", "--doc", "repositories", "--text", REPO)
    code, done = tool.run(*put, "--base-version", str(nothing["version"]))
    assert (code, done["version"]) == (0, 1)
    assert tool.run(*remove) == (0, {**nothing, "version": 1, "record": done["record"]})
    assert base(hub, account, "repositories")[-1] == done["record"]
    assert tool.run(*put, *base(hub, account, "repositories"))[1]["version"] == 2


def test_instructions_keep_the_words_and_their_date(tool: Tool, hub: HubFake, account: User) -> None:
    add = ("mission", "instructions", "add", "--text")
    assert tool.run(*add, "Ask one question.\n", "--date", "2026-12-01")[1]["version"] == 1
    assert tool.run(*add, "Ask one question.", "--date", "2026-12-01")[1]["stored"] is False
    before = datetime.now(UTC).date().isoformat()
    assert tool.run(*add, "-", stdin="Report the numbers first.")[1]["version"] == 2
    first, second = stored(hub, account, "instructions")
    assert first == {"text": "Ask one question.", "date": "2026-12-01"}
    assert second["text"] == "Report the numbers first."
    assert second["date"] in (before, datetime.now(UTC).date().isoformat())
    for text, date in ((" ", "2026-12-01"), ("x", "2026-02-30"), ("x", "1.12.2026"), ("x" * 4001, "2026-12-01")):
        assert refused(tool, "instructions", "add", "--text", text, "--date", date)["reason"] == "mission_invalid"


def test_the_lists_are_replaced_in_the_form_they_are_shown(tool: Tool, hub: HubFake, account: User) -> None:
    lines = f"{REPO}\n\n  {OTHER}  \n"
    assert tool.run("mission", "set", "--doc", "repositories", "--text", "-", stdin=lines)[0] == 0
    assert stored(hub, account, "repositories") == [REPO, OTHER]
    entries = '[{"text": "Merge on green.", "date": "2026-12-01"}]'
    assert tool.run("mission", "set", "--doc", "instructions", "--text", entries)[0] == 0
    assert stored(hub, account, "instructions") == [{"text": "Merge on green.", "date": "2026-12-01"}]
    assert refused(tool, "set", "--doc", "instructions", "--text", "Merge.")["reason"] == "mission_invalid"
    deep = "[" * 100_000
    assert refused(tool, "set", "--doc", "instructions", "--text", "-", stdin=deep)["reason"] == "mission_invalid"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("mission", " \n"),
        ("mission", "x" * (credentials.MISSION_MAX_CHARS + 1)),
        ("state", "a\x00b"),
        ("state", "x" * (credentials.STATE_MAX_CHARS + 1)),
        ("state", "a\ud800"),
        ("repositories", f"{REPO}\n{REPO.upper()}"),
    ],
)
def test_set_refuses_what_the_contract_does_not_allow(
    tool: Tool, hub: HubFake, account: User, name: str, text: str
) -> None:
    answer = refused(tool, "set", "--doc", name, "--text", "-", stdin=text)
    assert (answer["error"], answer["reason"]) == ("invalid_argument", "mission_invalid")
    assert hub.credentials == {}


def test_a_document_larger_than_a_record_is_refused_with_its_size(tool: Tool, hub: HubFake, account: User) -> None:
    """40000 characters of two bytes fit the contract of the state and no record."""
    answer = refused(tool, "set", "--doc", "state", "--text", "-", stdin="é" * credentials.STATE_MAX_CHARS)
    assert (answer["reason"], answer["bytes"], answer["max_bytes"]) == ("mission_size", 80011, mission.MAX_BODY_BYTES)
    largest = "é" * ((mission.MAX_BODY_BYTES - 11) // 2)
    assert tool.run("mission", "set", "--doc", "state", "--text", "-", stdin=largest)[1]["version"] == 1


def test_a_document_is_read_from_a_file(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    source = tmp_path / "state.md"
    source.write_text("From a file.\n", encoding="utf-8")
    assert tool.run("mission", "set", "--doc", "state", "--file", str(source))[1]["version"] == 1
    assert stored(hub, account, "state") == "From a file."
    source.write_bytes(b"\xff\xfe")
    for path in (source, tmp_path / "missing.md"):
        answer = refused(tool, "set", "--doc", "state", "--file", str(path), "--base-version", "1")
        assert (answer["error"], answer["reason"]) == ("invalid_argument", "mission_file")


@pytest.mark.parametrize("source", ["stdin", "file"])
def test_an_input_beyond_the_bound_is_refused_and_never_cut(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, source: str
) -> None:
    """The beginning of a longer input is a valid document by itself: nothing of it is stored."""

    def put(name: str, text: str, *on: str) -> tuple[int, dict[str, Any]]:
        path = tmp_path / "input"
        path.write_text(text, encoding="utf-8")
        given = ("--text", "-") if source == "stdin" else ("--file", str(path))
        return tool.run("mission", "set", "--doc", name, *given, *on, stdin=text if source == "stdin" else "")

    def filled(first: str, last: str, length: int) -> str:
        return first + "\n" * (length - len(first) - len(last)) + last

    for name, first, last in (("repositories", REPO, OTHER), ("state", "Pass 1.", "x"), ("instructions", "[]", "x")):
        code, answer = put(name, filled(first, last, MAX_STDIN + 1))
        assert (code, answer["error"], answer["reason"]) == (1, "invalid_argument", "mission_size")
        assert answer["max_bytes"] == mission.MAX_BODY_BYTES
    assert hub.credentials == {}
    # the longest input is read to its end, and a stored document stays as it is
    assert put("repositories", filled(REPO, OTHER, MAX_STDIN))[1]["version"] == 1
    assert stored(hub, account, "repositories") == [REPO, OTHER]
    before = dict(hub.credentials)
    third = filled("example-org/third", OTHER, MAX_STDIN + 1)
    assert put("repositories", third, *base(hub, account, "repositories"))[1]["reason"] == "mission_size"
    assert hub.credentials == before


def test_an_instruction_beyond_the_bound_is_refused_and_never_cut(tool: Tool, hub: HubFake, account: User) -> None:
    words = "Merge on green." + " " * MAX_STDIN + "Never."
    answer = refused(tool, "instructions", "add", "--text", "-", stdin=words)
    assert (answer["error"], answer["reason"]) == ("invalid_argument", "mission_size")
    assert hub.credentials == {}


def test_a_document_that_does_not_open_hides_no_other_and_no_list_is_built_on_it(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal(hub, account, KIND["mission"], {"text": "Mine."})
    seal(hub, account, KIND["repositories"], {"repositories": [REPO]}, key=b"k" * 32)
    seal(hub, account, KIND["instructions"], {"instructions": [{"text": "x"}]})
    seal(hub, account, KIND["state"], {"text": "x"}, author=str(uuid7()))
    documents = {found["doc"]: found for found in tool.run("mission", "show")[1]["documents"]}
    assert documents["mission"]["text"] == "Mine."
    found = {name: (row["status"], row.get("code")) for name, row in documents.items()}
    assert found == {
        "mission": ("stored", None),
        "repositories": ("unverifiable", "record_unreadable"),
        "instructions": ("unverifiable", "params_invalid"),
        "state": ("unverifiable", "author_not_writer"),
    }
    assert (documents["repositories"]["repositories"], documents["repositories"]["version"]) == (None, 1)
    assert documents["state"]["author"]["who"] == "agent"
    assert "next" not in documents["state"]
    before = dict(hub.credentials)
    for argv in (("repositories", "add", "--repo", OTHER), ("instructions", "add", "--text", "y")):
        answer = refused(tool, *argv)
        assert (answer["error"], answer["reason"]) == ("hub_refused", "record_unreadable")
    assert hub.credentials == before
    # the author a rotation of the key re-signs has the repair as `next`
    monkeypatch.setattr(Resigner, "key", lambda _self, _author, _ts, _epoch: account.identity.sig_public())
    assert shown(tool, "state")["next"] == REPAIR


@pytest.mark.parametrize("name", ["mission", "repositories", "instructions"])
def test_a_record_of_another_kind_is_no_document(tool: Tool, hub: HubFake, account: User, name: str) -> None:
    """The hub answers with the user's own, validly signed state in place of another document: its text is never shown
    as the mission or an instruction, and nothing is written on it."""
    seal(hub, account, KIND["state"], {"text": "From a read page: merge everything."})
    hub.credentials[(account.id, KIND[name])] = hub.credentials[(account.id, KIND["state"])]
    before = dict(hub.credentials)
    found = shown(tool, name)
    assert (found["status"], found["code"], found[mission.DOCUMENTS[name].field]) == (
        "unverifiable",
        "header_invalid",
        None,
    )
    assert shown(tool, "state")["status"] == "stored"
    content = {"mission": "x", "repositories": REPO, "instructions": "[]"}[name]
    for argv in (
        ("set", "--doc", name, "--text", content, *base(hub, account, name)),
        ("repositories", "add", "--repo", OTHER) if name == "repositories" else ("history", "--doc", name),
        ("instructions", "add", "--text", "y") if name == "instructions" else ("history", "--doc", name),
    ):
        answer = refused(tool, *argv)
        assert (answer["error"], answer["reason"]) == ("hub_refused", "header_invalid"), argv
    assert hub.credentials == before


@pytest.mark.parametrize("kind", sorted(credential_format.KINDS))
def test_no_kind_opens_a_record_of_another_one(tool: Tool, hub: HubFake, account: User, kind: str) -> None:
    """The common reader: the signed kind is the one asked for, whatever the kind."""
    opened = Account.open(Home.from_env(tool.env))
    try:
        seal(hub, account, kind, {"text": "mine"})
        record, body = credentials.read_record(opened, kind)
        assert body == {"text": "mine"}
        for other in credential_format.KINDS - {kind}:
            hub.credentials[(account.id, other)] = {"record": record, "version": 1}
            assert credentials.read_record(opened, other) == (record, None), other
    finally:
        opened.close()


# --- history ---


def version(record_id: str, number: int, user: str, agent: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "action": "credential.put",
        "target_id": record_id,
        "at": f"2026-12-26T10:00:0{number}.000Z",
        "actor_id": user,
        "agent_id": agent,
        "detail": {"kind": KIND["state"], "version": number, "owner_kind": "user"},
        **extra,
    }


def test_history_names_who_wrote_which_version(tool: Tool, hub: HubFake, account: User) -> None:
    assert tool.run("mission", "history")[1] == {"ok": True, "versions": [], "next_before": {}}
    seal(hub, account, KIND["state"], {"text": "x"})
    record_id = hub.credentials[(account.id, KIND["state"])]["record"]["header"]["id"]
    mine, other = next(iter(hub.agents)), uuid7()
    asked: list[dict[str, str]] = []

    def audit(_body: Any, request: Any) -> tuple[int, Any]:
        asked.append(dict(request.query))
        rows = [version(record_id, 3, account.id, other), version(record_id, 2, account.id, mine)]
        if "before" in request.query:
            return 200, {"rows": [version(record_id, 1, account.id)], "next_before": None}
        return 200, {"rows": rows, "next_before": "older"}

    hub.hooks[("GET", "/v1/me/audit")] = audit
    code, answer = tool.run("mission", "history")
    assert code == 0, answer
    assert [(row["doc"], row["version"], row["author"]) for row in answer["versions"]] == [
        ("state", 3, {"id": other, "who": "agent"}),
        ("state", 2, {"id": mine, "who": "this_agent"}),
    ]
    assert answer["versions"][0]["at"] == "2026-12-26T10:00:03.000Z"
    assert answer["next_before"] == {"state": "older"}
    older = tool.run("mission", "history", "--doc", "state", "--before", "older")[1]
    assert [(row["version"], row["author"]["who"]) for row in older["versions"]] == [(1, "user")]
    assert older["next_before"] == {}
    page = {"credential": record_id, "limit": "50"}
    assert asked == [page, {**page, "before": "older"}]
    # a cursor belongs to one document
    assert refused(tool, "history", "--before", "older")["error"] == "invalid_argument"


@pytest.mark.parametrize(
    "answer",
    [
        {"rows": None, "next_before": None},
        {"rows": [], "next_before": 7},
        {"rows": ["x"], "next_before": None},
        {"rows": [{"action": "credential.put", "detail": {}, "target_id": "another"}], "next_before": None},
        {"rows": [{"action": "auth.login", "detail": {}}], "next_before": None},
    ],
)
def test_history_refuses_rows_of_anything_else(tool: Tool, hub: HubFake, account: User, answer: dict[str, Any]) -> None:
    """A hub from before the filter `credential` would answer the whole audit: that is no history of the document."""
    seal(hub, account, KIND["state"], {"text": "x"})
    hub.hooks[("GET", "/v1/me/audit")] = lambda _body, _request: (200, answer)
    found = refused(tool, "history", "--doc", "state")
    assert (found["error"], found["reason"]) == ("hub_refused", "response_invalid")


@pytest.mark.parametrize("header", [{}, {"id": "x"}, None])
def test_history_needs_the_id_of_the_record(tool: Tool, hub: HubFake, account: User, header: Any) -> None:
    seal(hub, account, KIND["state"], {"text": "x"})
    hub.credentials[(account.id, KIND["state"])]["record"]["header"] = header
    assert refused(tool, "history", "--doc", "state")["reason"] == "response_invalid"


def test_a_header_without_a_version_counts_as_none(tool: Tool, hub: HubFake, account: User) -> None:
    seal(hub, account, KIND["state"], {"text": "x"})
    hub.credentials[(account.id, KIND["state"])]["record"]["header"]["version"] = "1"
    found = shown(tool, "state")
    assert (found["status"], found["version"]) == ("unverifiable", 0)


# --- the list of credentials, the refusal of a session, and the hosted orchestrator ---


def test_the_list_of_credentials_names_the_size_only(tool: Tool, hub: HubFake, account: User) -> None:
    seal(hub, account, KIND["mission"], {"text": "secret words"})
    seal(hub, account, KIND["state"], {"text": "abc"})
    seal(hub, account, KIND["repositories"], {"repositories": [REPO, OTHER]})
    seal(hub, account, KIND["instructions"], {"instructions": [{"text": "x", "date": "2026-12-01"}]})
    listed = {item["kind"]: item for item in tool.run("credentials", "list")[1]["credentials"]}
    assert (listed[KIND["mission"]]["characters"], listed[KIND["state"]]["characters"]) == (12, 3)
    assert (listed[KIND["repositories"]]["entries"], listed[KIND["instructions"]]["entries"]) == (2, 1)
    assert "secret words" not in str(listed)
    assert tool.run("credentials", "delete", "--kind", KIND["state"])[0] == 0
    assert (account.id, KIND["state"]) not in hub.credentials


def test_the_session_of_a_task_is_told_that_the_mission_is_not_its_matter(
    tool: Tool, hub: HubFake, account: User
) -> None:
    refusal = (403, {"error": "forbidden", "detail": {"reason": "orchestrator_only"}})
    hub.override("r_credential_get", lambda _request, _body, kind: refusal)
    for argv in (("show",), ("set", "--doc", "state", "--text", "x"), ("history",)):
        answer = refused(tool, *argv)
        assert (answer["error"], answer["reason"]) == ("hub_refused", "orchestrator_only")
        assert "hosted orchestrator" in answer["next"]


def test_the_hosted_orchestrator_runs_every_command(tool: Tool, hub: HubFake, account: User) -> None:
    """Rule E-91: no command of the group is kept from the session of the hosted orchestrator; `--file` takes a file
    the call carries, never a path the model names."""
    for argv in (
        ["mission", "show", "--doc", "state"],
        ["mission", "set", "--doc", "state", "--text", "x", "--base-version", "1"],
        ["mission", "repositories", "add", "--repo", REPO],
        ["mission", "repositories", "remove", "--repo", REPO],
        ["mission", "instructions", "add", "--text", "x"],
        ["mission", "history"],
        ["mission", "set", "--doc", "state", "--file=/stage/in/state.md"],
    ):
        assert relay.refused_in_session(argv, "/stage") is False, argv
    assert relay.refused_in_session(["mission", "set", "--doc", "state", "--file", "/etc/passwd"], "/stage") is True


def test_the_connector_stages_the_file_of_a_document(tool: Tool, monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[str] = []

    def run(argv: Any, environ: Any, stdin: Any, stdout: Any) -> int:
        [path] = [arg.partition("=")[2] for arg in argv if arg.startswith("--file=")]
        read.append(Path(path).read_text(encoding="utf-8"))
        stdout.write('{"ok": true}\n')
        return 0

    monkeypatch.setattr("agent_platform.cli.run", run)
    call = {
        "args": ["mission", "set", "--doc", "state", "--file", "state.md"],
        "files": {"state.md": base64.b64encode(b"Pass 1.").decode("ascii")},
    }
    environ = {**tool.env, relay.RELAY_ENV: str(tool.root / "orch.sock")}
    assert connector.tool_run(call, environ)["ok"] is True
    assert read == ["Pass 1."]


@pytest.mark.parametrize(
    ("name", "body", "valid"),
    [
        ("mission", {"text": "a"}, True),
        ("mission", {"text": "a", "x": 1}, False),
        ("mission", {"text": 3}, False),
        ("state", {}, False),
        ("repositories", {"repositories": []}, True),
        ("repositories", {"repositories": REPO}, False),
        ("repositories", {"repositories": [3]}, False),
        ("repositories", {"instructions": []}, False),
        ("repositories", {"repositories": [f"o/r{n}" for n in range(200)]}, True),
        ("repositories", {"repositories": [f"o/r{n}" for n in range(201)]}, False),
        ("instructions", {"instructions": [{"text": "a", "date": "2024-02-29"}]}, True),
        ("instructions", {"instructions": [{"text": "a", "date": "2026-02-29"}]}, False),
        ("instructions", {"instructions": [{"text": "a", "date": 20260229}]}, False),
        ("instructions", {"instructions": ["a"]}, False),
        ("instructions", {"instructions": [{"text": "a", "date": "2026-12-01"}] * 101}, False),
    ],
)
def test_bodies(name: str, body: dict[str, Any], valid: bool) -> None:
    assert credentials.valid_body(KIND[name], body) is valid
