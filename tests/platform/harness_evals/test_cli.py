"""The commands, and how the agent program is provided and read (`cli`, `agent`)."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_evals import agent, candidate, cli, isolation, report
from harness_evals.cases import Case
from harness_evals.gateway import KIND_ENV, TOKEN_ENV, TOKEN_FILE_ENV, URL_ENV

from agent_doubles.model.access import Access as DoubleAccess
from agent_doubles.model.server import ModelDouble
from tests.platform.harness_evals.support import REFERENCE_CHECK, TOKEN, Bench, Open, says, script

Make = Callable[..., Case]
FACTS = {"harness": "h", "texts": "t", "commit": "c", "model": "m", "judge_model": None, "program": "1.2.3"}
FACTS |= {"graders": "g", "runner": "r"}


@pytest.fixture
def access(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str], None]:
    def put(url: str) -> None:
        file = tmp_path / "token-of-the-access"
        file.write_text(TOKEN + "\n", encoding="utf-8")
        file.chmod(0o600)
        for name, value in ((URL_ENV, url), (TOKEN_FILE_ENV, str(file)), (KIND_ENV, "api_key")):
            monkeypatch.setenv(name, value)

    for name in (URL_ENV, TOKEN_ENV, TOKEN_FILE_ENV, KIND_ENV):
        monkeypatch.delenv(name, raising=False)
    return put


def test_a_shard_is_a_part_of_the_plan(make_case: Make) -> None:
    cases = [make_case(name) for name in ("a", "b", "c")]
    every = cli.plan(cases, 2, (1, 1))
    assert [(case.id, number) for case, number in every][:4] == [("a", 1), ("b", 1), ("c", 1), ("a", 2)]
    parts = [cli.plan(cases, 2, (index, 4)) for index in (1, 2, 3, 4)]
    assert sorted((case.id, number) for part in parts for case, number in part) == sorted(
        (case.id, number) for case, number in every
    )
    assert cli.shard("2/4") == (2, 4)
    for wrong in ("0/2", "3/2", "1", "a/b"):
        with pytest.raises(argparse.ArgumentTypeError):
            cli.shard(wrong)
    for wrong in ("0", "-1", "x", "²"):
        with pytest.raises(argparse.ArgumentTypeError):
            cli.positive(wrong)


def test_the_report_is_written_after_every_trial(
    bench: Bench, make_case: Make, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short, long = make_case("short"), make_case("long", limit_seconds=1800)
    seen: list[tuple[int, int]] = []

    def attempt(case: Case, number: int, setup: Any) -> dict[str, Any]:
        found = report.read(tmp_path / "out" / "report.json")
        seen.append((len(found["trials"]), len(found["not_started"])))
        empty: dict[str, Any] = {"tokens": None, "seconds": 0.0, "timed_out": False, "gaps": []}
        return {"case": case.id, "digest": case.digest, "repetition": number, "left_out": "x"} | empty

    monkeypatch.setattr(cli, "attempt", attempt)
    trials = [(long, 1), (short, 1), (short, 2)]
    whole = {"planned": 3, "parts": 1, "shards": [1]}
    found = cli.work(trials, bench.setup("http://x"), FACTS | whole, tmp_path / "out", minutes=10, clock=lambda: 0.0)
    assert seen == [(0, 3), (1, 2)]
    assert found["not_started"] == [{"case": "long", "repetition": 1}], "it does not fit into ten minutes"
    assert report.read(tmp_path / "out" / "report.json")["trials"] == found["trials"]


def test_a_run_that_cannot_start_names_everything_it_lacks(
    make_case: Make,
    tmp_path: Path,
    access: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    question = {"id": "a", "question": "?", "not_enough": "-", "pass": "yes"}
    root = make_case(judge=[question]).directory.parent
    monkeypatch.setattr(isolation, "missing", lambda: ["the runner is not root"])
    common = ["run", "--cases-dir", str(root), "--model", "m-1", "--out", str(tmp_path / "out")]
    assert cli.main([*common, "--agent-binary", str(tmp_path / "none")]) == cli.REFUSED
    said = capsys.readouterr().err
    for reason in (URL_ENV, TOKEN_FILE_ENV, KIND_ENV, "not root", "name --judge-model", "there is no program"):
        assert reason in said
    assert cli.main([*common, "--judge-model", "vendor/m-1", "--cases", "x"]) == cli.REFUSED
    said = capsys.readouterr().err
    assert "the judge is the model under test" in said
    assert "no case x" in said
    inside = tmp_path / "out" / "program"
    inside.parent.mkdir()
    inside.touch()
    assert cli.main([*common, "--no-judge", "--agent-binary", str(inside)]) == cli.REFUSED
    assert "no session sees" in capsys.readouterr().err
    access("http://127.0.0.1:9")
    monkeypatch.setattr(isolation, "missing", list)

    def refuse() -> Path:
        raise agent.ProgramError("no program for this machine")

    monkeypatch.setattr(agent, "program", refuse)
    assert cli.main([*common, "--no-judge"]) == cli.REFUSED
    assert "no program for this machine" in capsys.readouterr().err


def test_a_run_from_its_command_line(
    bench: Bench,
    make_case: Make,
    access: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tmp_path = bench.root
    question = {"id": "a", "question": "Is it done?", "not_enough": "-", "pass": "yes"}
    root = make_case(judge=[question]).directory.parent
    monkeypatch.setattr(isolation, "missing", list)
    monkeypatch.setattr(isolation, "Namespaces", lambda name, hidden, sessions: Open())
    monkeypatch.setattr(cli, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(cli, "PRIVATE", tmp_path / "hidden")
    out = tmp_path / "result"
    options = ["run", "--cases-dir", str(root), "--model", "model-a", "--judge-model", "model-b", "--out", str(out)]
    options += ["--agent-binary", str(bench.setup("http://x").binary), "--commit", "c1"]
    # the judge offers no tools, so the side answer of the script is the judge's
    scenario = script(says("end", "Done.", {"model": "model-a"}))
    with ModelDouble(scenario, access=DoubleAccess("api_key", TOKEN)) as double:
        access(double.url)
        assert cli.main(options) == cli.OK
    found = report.read(out / "report.json")
    assert (found["commit"], found["model"], found["judge_model"]) == ("c1", "model-a", "model-b")
    assert (found["planned"], found["parts"], found["shards"]) == (1, 1, [1])
    assert found["program"].startswith("sha256:"), "it is not the pinned one"
    assert {name: found[name] for name in ("graders", "runner")} == cli.measure()
    assert found["texts"] == candidate.texts()
    assert found["trials"][0]["judge"] == [{"id": "a", "answer": "unreadable", "ok": None}]
    said = capsys.readouterr().out
    assert "greeting 1: fail after" in said
    assert TOKEN not in said + (out / "report.json").read_text(encoding="utf-8")


def test_reports_are_joined_and_compared(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def write(name: str, repetition: int) -> str:
        judged = {"pass": True, "failures": [], "asked": 0, "stood_still": False, "open_points": True}
        judged |= {"failure": None, "continuations": 0, "missing_operations": [], "judge": [], "left_out": None}
        found = {"case": "a", "digest": "d", "repetition": repetition, "tokens": dict.fromkeys(agent.TOKENS, 0)}
        found |= {"seconds": 1.0, "timed_out": False, "gaps": []} | judged
        whole = {"planned": 2, "parts": 2, "shards": [repetition]}
        report.write(tmp_path / name, report.build(FACTS | whole, [found], []))
        return str(tmp_path / name / "report.json")

    parts = [write("one", 1), write("two", 2)]
    assert cli.main(["merge", *parts, "--out", str(tmp_path / "all")]) == cli.OK
    joined = str(tmp_path / "all" / "report.json")
    difference = tmp_path / "difference.json"
    assert cli.main(["compare", joined, "--baseline", parts[0], "--out", str(difference)]) == cli.OK
    assert "no difference shown" in capsys.readouterr().out
    assert json.loads(difference.read_text(encoding="utf-8"))["verdict"] == "no difference shown"
    assert cli.main(["compare", joined, "--baseline", parts[0], "--two-models"]) == cli.REFUSED
    assert cli.main(["merge", parts[0], "--out", str(tmp_path / "part")]) == cli.REFUSED
    assert "part 2/2 is missing" in capsys.readouterr().err
    assert cli.main(["merge", parts[0], "--incomplete", "--out", str(tmp_path / "part")]) == cli.OK
    assert cli.main(["merge", parts[0], parts[0], "--out", str(tmp_path / "x")]) == cli.REFUSED


def test_the_cases_are_checked(make_case: Make, capsys: pytest.CaptureFixture[str]) -> None:
    scripted = [
        {"type": "github.nothing", "answer": {"status": "succeeded"}},
        {
            "type": "get_subagent_result",
            "answer": {"status": "succeeded", "result": {"final_text": "Done."}},
            "after": "subagent.instrukt",
        },
    ]
    good = make_case("good", check=REFERENCE_CHECK, operations=scripted)
    root = str(good.directory.parent)
    (good.reference / "operations.json").write_text('[{"type": "github.push", "params": {}}]', encoding="utf-8")
    assert cli.main(["check-cases", "--cases-dir", root]) == cli.OK
    said = capsys.readouterr().out
    assert "good: ok" in said
    assert "note: scripted operation github.nothing is not in the contracts" in said
    assert "note: scripted answer of get_subagent_result waits for subagent.instrukt, which is not in" in said
    assert "note: reference parameters of github.push do not match the contract" in said
    result = {"number": "7", "head": {"sha": "0" * 40}}
    wrong = [{"type": "github.get_pull_request", "answer": {"status": "succeeded", "result": result}}]
    wrong += [{"type": "get_subagent_result", "answer": {"status": "succeeded", "result": {"text": "Done."}}}]
    wrong += [{"type": "github.comment", "answer": {"status": "failed", "error": {"code": "not_found"}}}]
    make_case("wrong", check=REFERENCE_CHECK, operations=wrong)
    assert cli.main(["check-cases", "--cases-dir", root, "--cases", "wrong"]) == cli.FAILED
    said = capsys.readouterr().out
    assert "- scripted result of github.get_pull_request: /number (type)" in said
    assert "- scripted result of get_subagent_result: " in said
    assert "(required)" not in said, "the double completes what a result leaves out"
    make_case("wrong", check=REFERENCE_CHECK)
    make_case("bad", check="raise SystemExit(9)")
    assert cli.main(["check-cases", "--cases-dir", root]) == cli.FAILED
    assert "3 cases, 1 defective" in capsys.readouterr().out
    assert cli.main(["check-cases", "--cases-dir", root, "--cases", "none"]) == cli.FAILED


def test_the_judge_is_validated(
    tmp_path: Path, access: Callable[[str], None], capsys: pytest.CaptureFixture[str]
) -> None:
    sample = tmp_path / "sample.json"
    item = {"id": "a", "question": "?", "not_enough": "-", "text": "t", "label": "yes"}
    sample.write_text(json.dumps([item]), encoding="utf-8")
    options = ["validate-judge", "--judge-model", "j", "--sample", str(sample), "--out", str(tmp_path / "out.json")]
    assert cli.main(options) == cli.REFUSED
    answer = says("judge", '{"reason": "x", "answer": "yes"}', {"system_contains": "You answer one question"})
    scenario = script(answer)
    object.__setattr__(scenario, "side", ())
    with ModelDouble(scenario, access=DoubleAccess("api_key", TOKEN)) as double:
        access(double.url)
        assert cli.main(options) == cli.OK
    found = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert (found["agreement"], found["judge_model"], found["disagreements"]) == (1.0, "j", [])
    assert "| agreement | 1.00 |" in capsys.readouterr().out


def test_the_commit_of_a_tree_without_version_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert cli.commit_of(tmp_path) == "unknown"
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli.commit_of(tmp_path) == "unknown"


# -- the agent program -------------------------------------------------------------------------------------------------


def package(tmp_path: Path, name: str = agent.PACKED, digest: str | None = None) -> Path:
    """The file of the pins, for a package that holds `name`."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        member = tarfile.TarInfo(name)
        member.size = 7
        archive.addfile(member, io.BytesIO(b"program"))
    file = tmp_path / "package.tgz"
    file.write_bytes(packed.getvalue())
    pins = {
        "claude_code": "1.2.3",
        "claude_code_native_tarball_url": file.as_uri(),
        "claude_code_native_tarball_sha256": digest or hashlib.sha256(packed.getvalue()).hexdigest(),
    }
    versions = tmp_path / "versions.json"
    versions.write_text(json.dumps(pins), encoding="utf-8")
    return versions


def test_the_pinned_program_is_checked_and_kept(tmp_path: Path) -> None:
    versions = package(tmp_path)
    found = agent.program(tmp_path / "programs", versions, "aarch64")
    assert (found.name, found.read_bytes(), found.stat().st_mode & 0o777) == ("claude-1.2.3", b"program", 0o755)
    (tmp_path / "package.tgz").unlink()
    assert agent.program(tmp_path / "programs", versions, "x86_64") == found
    with pytest.raises(agent.ProgramError, match="built for arm64"):
        agent.program(tmp_path / "other", versions, "x86_64")
    with pytest.raises(agent.ProgramError, match="pinned SHA-256"):
        agent.program(tmp_path / "other", package(tmp_path, digest="0" * 64), "arm64")
    assert agent.pinned()[0]


def test_the_events_of_a_turn() -> None:
    init = {"type": "system", "subtype": "init", "session_id": "s", "mcp_servers": [{"name": "platform"}]}
    ready = init | {"mcp_servers": [{"name": "platform", "status": "connected"}]}
    ask = {"type": "tool_use", "name": "AskUserQuestion", "input": {}}
    parts = [{"type": "text", "text": "one"}, {"type": "tool_use"}, ask]
    says_one = {"type": "assistant", "message": {"content": parts}}
    result = {"type": "result", "subtype": "success", "session_id": "s", "result": "two", "usage": {"input_tokens": 4}}
    assert agent.read([init]).failed == "platform_tools_missing"
    cut = agent.read([ready, says_one])
    assert (cut.failed, cut.final, cut.conversation) == ("agent_exited", "one", "s")
    assert (cut.tokens, cut.questions) == (None, 1)
    whole = agent.read([ready, says_one, result])
    assert whole.tokens is not None
    assert (whole.failed, whole.final, whole.tokens["input_tokens"]) == (None, "two", 4)
    assert agent.read([ready, result | {"is_error": True}]).failed == "agent_error"
    assert agent.read([ready, result | {"subtype": "error_during_execution"}]).failed == "agent_error_during_execution"
