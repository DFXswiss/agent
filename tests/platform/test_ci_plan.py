"""`scripts/ci_plan.py`: the outputs of a CI workflow's `plan` job - a pull request tests what its change touches
(`affected_tests.plan`), every other event everything."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from xml.etree import ElementTree

import pytest
import yaml
from coverage import CoverageData

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up
    spec.loader.exec_module(module)
    return module


PLAN = _load("ci_plan")
SLOW = _load("slow_statements")
SHARDS = PLAN.affected_tests.whole_suite_shards(REPO_ROOT)
FULL: dict[str, Any] = {
    "targets": ["tests/platform"],
    "shards": SHARDS,
    "cover": [],
    "guest_linux": True,
}


def test_everything_runs_outside_a_pull_request(tmp_path: Path) -> None:
    assert PLAN.changed_paths({"EVENT": "push"}, tmp_path) is None
    assert PLAN.changed_paths({"EVENT": "pull_request"}, tmp_path) is None  # no target branch
    assert PLAN.changed_paths({"EVENT": "pull_request", "BASE_REF": "develop"}, tmp_path) is None  # no checkout
    assert PLAN.outputs(FULL, True, tmp_path) == {
        "targets": "tests/platform",
        "shards": str(SHARDS),
        "shard_list": json.dumps(list(range(1, SHARDS + 1))),
        "cover": "",
        "guest_linux": "true",
        "timing_count": "0",  # a tree without a test marked `timing`
        "timing_parts": "[]",
        "realhub_count": "0",  # and without tests/platform/tool/realhub
        "realhub_parts": "[]",
    }


def test_the_timing_parts_name_the_files_of_their_tests(tmp_path: Path) -> None:
    """`timing_parts` is the matrix of the job `timing`: per part its number and its test files (only those with a test
    marked `timing`), `timing_count` how many parts there are."""
    (tmp_path / "tests/platform/hub").mkdir(parents=True)
    (tmp_path / "tests/platform/hub/test_fast.py").write_text("@pytest.mark.timing\ndef test_a(): ...\n")
    (tmp_path / "tests/platform/test_plain.py").write_text("def test_b(): ...\n")
    found = PLAN.outputs({**FULL, "shards": 1}, True, tmp_path)
    assert (found["timing_count"], json.loads(found["timing_parts"])) == (
        "1",
        [{"part": 1, "targets": "tests/platform/hub/test_fast.py"}],
    )


def test_the_realhub_parts_name_their_files_and_the_shards_leave_them_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`realhub_parts` is the matrix of the job `realhub`: the test files of `tests/platform/tool/realhub`, dealt out by
    their measured seconds within `REALHUB_SECONDS`, `realhub_count` how many parts there are; the shards' count leaves
    those files out. A file above the bound (which no file of this repository may be) is named in the log of `plan`."""
    bound = PLAN.affected_tests.REALHUB_SECONDS
    tests = PLAN.affected_tests
    assert bound == tests.SHARD_SECONDS * tests.REALHUB_WORKERS / tests.SHARD_WORKERS == 180
    root = tmp_path / "tests/platform"
    (root / "tool/realhub").mkdir(parents=True)
    files = {"tool/realhub/test_a.py": 100, "tool/realhub/test_b.py": 70, "tool/realhub/test_c.py": bound + 1}
    for name in files:
        (root / name).write_text("def test_x(): ...\n")
    (root / "test_top.py").write_text("def test_y(): ...\n")
    PLAN.affected_tests.SHARD_PLUGIN.write_seconds(root / "shard_seconds", {**files, "test_top.py": 5})
    push = {"EVENT": "push", "BASE_REF": ""}
    assert PLAN.main(["platform"], push, tmp_path) == 0
    out, err = capsys.readouterr()
    found = dict(line.split("=", 1) for line in out.splitlines())
    assert found["shards"] == "1"  # the 351 worker-seconds of the realhub files count for no shard
    assert found["realhub_count"] == "2"
    assert json.loads(found["realhub_parts"]) == [
        {"part": 1, "targets": "tests/platform/tool/realhub/test_c.py"},
        {"part": 2, "targets": "tests/platform/tool/realhub/test_a.py tests/platform/tool/realhub/test_b.py"},
    ]
    assert err == (
        f"tests/platform/tool/realhub/test_c.py holds {bound + 1:g} measured worker-seconds, more than the {bound:g}"
        " one part of the job realhub may hold: its part exceeds the bound and may run out of its 9 minutes; split it"
        " (test_affected_tests.py fails for such a file of this repository)\n"
    )
    # the whole suite's shard count, too, counts only the shards' files
    assert PLAN.affected_tests.whole_suite_shards(tmp_path) == 1
    assert PLAN.affected_tests.realhub_parts(tmp_path, ["tests/platform/test_top.py"]) == []


def test_a_pull_request_gets_its_selection(tmp_path: Path) -> None:
    (tmp_path / "src/agent_guest").mkdir(parents=True)
    (tmp_path / "src/agent_guest/attach.py").write_text("")
    plan = {
        "targets": ["tests/platform/guest", "tests/platform/test_x.py"],
        "shards": 2,
        "cover": ["src/agent_guest/attach.py", "src/agent_guest/gone.py"],
        "guest_linux": False,
    }
    assert PLAN.outputs(plan, False, tmp_path) == {
        "targets": "tests/platform/guest tests/platform/test_x.py",
        "shards": "2",
        "shard_list": "[1, 2]",
        "cover": "*/src/agent_guest/attach.py",  # a deleted module has nothing to gate
        "guest_linux": "false",
        "timing_count": "0",
        "timing_parts": "[]",
        "realhub_count": "0",
        "realhub_parts": "[]",
    }
    nothing = {**plan, "cover": []}
    assert PLAN.outputs(nothing, False, tmp_path)["cover"] == "none"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_the_command_reads_the_change_against_the_target_branch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path
    (root / "tests/platform").mkdir(parents=True)
    (root / "tests/platform/test_top.py").write_text("")
    _git(root, "init", "-q", "-b", "develop")
    _git(root, "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a")
    _git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    (root / "web").mkdir()
    (root / "web/x.ts").write_text("")
    _git(root, "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b")
    env = {"EVENT": "pull_request", "BASE_REF": "develop"}
    assert PLAN.changed_paths(env, root) == ["web/x.ts"]
    # a change the platform tests do not read: the top-level tests in one shard, nothing to gate, no guest tests
    assert PLAN.main(["platform"], env, root) == 0
    assert capsys.readouterr().out == (
        "targets=tests/platform/test_top.py\nshards=1\nshard_list=[1]\ncover=none\nguest_linux=false\n"
        "timing_count=0\ntiming_parts=[]\nrealhub_count=0\nrealhub_parts=[]\n"
    )
    # every event but a pull request (a manual run, ADR-854) runs every suite in full, with the whole gate
    push = {"EVENT": "push", "BASE_REF": ""}
    assert PLAN.main(["platform"], push, root) == 0
    assert capsys.readouterr().out == (
        "targets=tests/platform\nshards=1\nshard_list=[1]\ncover=\nguest_linux=true\ntiming_count=0\ntiming_parts=[]\n"
        "realhub_count=0\nrealhub_parts=[]\n"
    )
    # the whole suite in as many shards as its measured seconds need (scripts/affected_tests.py, SHARD_SECONDS),
    # computed on every run: test files a shard cannot hold any more raise the count without a change of the scripts
    more = int(PLAN.affected_tests.SHARD_SECONDS // PLAN.affected_tests.SHARD_PLUGIN.DEFAULT_SECONDS) + 1
    for index in range(more):
        (root / f"tests/platform/test_new_{index}.py").write_text("")
    assert PLAN.main(["platform"], push, root) == 0
    assert "shards=2\nshard_list=[1, 2]\n" in capsys.readouterr().out
    for index in range(more):
        (root / f"tests/platform/test_new_{index}.py").unlink()
    # a test file above the limit runs in pieces of its tests in two shards (PYTEST_SHARD_SPLIT), and the log of `plan`
    # names it
    table = {"files": {"test_top.py": PLAN.affected_tests.SHARD_SECONDS + 1}}
    shard_table = root / "tests/platform" / PLAN.affected_tests.SHARD_TABLE
    PLAN.affected_tests.SHARD_PLUGIN.write_seconds(shard_table, table["files"])
    assert PLAN.main(["platform"], push, root) == 0
    out, err = capsys.readouterr()
    assert "shards=2\n" in out
    top = PLAN.affected_tests.SHARD_SECONDS + 1
    assert err.startswith(f"tests/platform/test_top.py holds {top:g} measured worker-seconds")
    assert "its tests run in 2 pieces" in err
    shutil.rmtree(shard_table)
    # a pull request the selection cannot narrow runs everything, with the whole coverage gate
    (root / "pyproject.toml").write_text("")
    _git(root, "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "c")
    assert PLAN.main(["platform"], env, root) == 0
    assert "cover=\n" in capsys.readouterr().out
    assert PLAN.main(["web"], env, root) == 2  # the web client chooses by the path filter of its workflow
    assert PLAN.main(["nonsense"], env, root) == 2
    assert PLAN.main([], env, root) == 2
    assert PLAN.main(["measured", "extra"], env, root) == 2


def test_the_plan_fails_for_a_test_file_without_measured_seconds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test file the shard table lacks, or a file with a test marked `timing` the timing table lacks, would be dealt
    out at the plugin's default of 12 s (run 49758868584: part 2 of `timing` and shard 7 ran out of their 9 minutes):
    the plan names each with its table and fails."""
    root = tmp_path / "tests/platform"
    (root / "hub").mkdir(parents=True)
    (root / "test_known.py").write_text("def test_a(): ...\n")
    (root / "test_new.py").write_text("def test_b(): ...\n")
    (root / "hub/test_slow.py").write_text("@pytest.mark.timing\ndef test_c(): ...\n")
    shards = {"files": {"test_known.py": 3, "hub/test_slow.py": 40}}
    write = PLAN.affected_tests.SHARD_PLUGIN.write_seconds
    write(root / "shard_seconds", shards["files"])
    (root / "timing_seconds").mkdir()  # a table without an entry
    push = {"EVENT": "push", "BASE_REF": ""}
    assert PLAN.main(["platform"], push, tmp_path) == 1
    out, err = capsys.readouterr()
    assert out == ""  # no matrix from a guessed figure
    tail = ": no measured seconds; add its entry before the plan deals it out"
    assert err.splitlines() == [
        f"tests/platform/test_new.py (shard_seconds){tail}",
        f"tests/platform/hub/test_slow.py (timing_seconds){tail}",
    ]
    # with both entries the plan deals every file out by its measured seconds
    write(root / "shard_seconds", {"test_new.py": 2})
    write(root / "timing_seconds", {"hub/test_slow.py": 30})
    assert PLAN.main(["platform"], push, tmp_path) == 0
    assert "timing_count=1\n" in capsys.readouterr().out


def test_a_storage_comparison_runs_the_named_files_on_both_storages_and_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = tmp_path / "tests/platform"
    (tests / "hub").mkdir(parents=True)
    (tests / "tool/realhub").mkdir(parents=True)
    for name in ("hub/test_a.py", "hub/test_b.py"):
        (tests / name).write_text("@pytest.mark.timing\ndef test_x(): ...\n")
    for name in ("hub/test_plain.py", "hub/test_other.py", "tool/realhub/test_served.py"):
        (tests / name).write_text("def test_y(): ...\n")
    a, b, plain, other, served = (
        f"tests/platform/{name}"
        for name in (
            "hub/test_a.py",
            "hub/test_b.py",
            "hub/test_plain.py",
            "hub/test_other.py",
            "tool/realhub/test_served.py",
        )
    )

    def planned(files: str) -> dict[str, str]:
        env = {"EVENT": "workflow_dispatch", "BASE_REF": "", "STORAGE_COMPARISON": files}
        assert PLAN.main(["platform"], env, tmp_path) == 0
        out, err = capsys.readouterr()
        assert err == ""
        return dict(line.split("=", 1) for line in out.splitlines())

    def pair(group: str, targets: str) -> list[dict[str, str]]:
        return [
            {"part": f"{group}-disk", "targets": targets, "pgdata": "/mnt/pgdata"},
            {"part": f"{group}-tmpfs", "targets": targets, "pgdata": "/dev/shm/pgdata"},
        ]

    found = planned(f" {b} {plain}  {served} {a} {other} {b} ")
    assert set(found) == set(PLAN.outputs(FULL, True, tmp_path))  # every output the workflow reads
    # a timing file has parts of its own; the files of a shard run together, as do those of the job `realhub`
    assert json.loads(found["timing_parts"]) == [*pair("1", b), *pair("2", a)]
    assert json.loads(found["realhub_parts"]) == [*pair("realhub", served), *pair("shard", f"{plain} {other}")]
    assert (found["timing_count"], found["realhub_count"]) == ("4", "4")
    assert (found["shards"], found["shard_list"], found["guest_linux"]) == ("0", "[]", "false")
    alone = planned(a)
    assert (alone["timing_count"], alone["realhub_count"], alone["realhub_parts"]) == ("2", "0", "[]")
    # an unknown file, a directory and an option of pytest are refused, before anything is planned
    for wrong in ("tests/platform/hub/test_no.py", "tests/platform/hub", "--maxfail=1"):
        env = {"EVENT": "workflow_dispatch", "BASE_REF": "", "STORAGE_COMPARISON": f"{a} {wrong}"}
        assert PLAN.main(["platform"], env, tmp_path) == 1
        out, err = capsys.readouterr()
        assert (out, err) == ("", f"{wrong!r}: no test file of tests/platform\n")
    # blanks alone: the workflow gives the run a comparison's title and no status, so it must not run the whole suite
    refused = "the storage comparison names no test file, only blanks; leave it empty for the whole suite\n"
    for blank in (" ", " \t\n "):
        env = {"EVENT": "workflow_dispatch", "BASE_REF": "", "STORAGE_COMPARISON": blank}
        assert PLAN.main(["platform"], env, tmp_path) == 1
        out, err = capsys.readouterr()
        assert (out, err) == ("", refused)


def test_only_a_storage_comparison_moves_the_test_database_from_its_tmpfs() -> None:
    """The workflow's side: every other run keeps the test database in the container's tmpfs (#2117), no caller can
    set the input, and a comparison never passes as the suite, because `combine` fails without the shards."""
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/platform-runner.yml").read_text(encoding="utf-8"))
    on, jobs = workflow[True], workflow["jobs"]  # YAML 1.1 reads the key `on` as True
    given = on["workflow_dispatch"]["inputs"]["storage_comparison"]
    assert (given["required"], given["default"]) == (False, "")
    assert "storage_comparison" not in on["workflow_call"]["inputs"]
    [plan] = [step for step in jobs["plan"]["steps"] if step.get("id") == "plan"]
    assert plan["env"]["STORAGE_COMPARISON"] == "${{ inputs.storage_comparison }}"
    data = "/var/lib/postgresql/data"
    services = {name: jobs[name]["services"]["postgres"] for name in ("runner", "realhub", "timing")}
    assert [name for name, service in services.items() if "volumes" in service] == []
    first = {name: service["options"].split("--health-cmd")[0].strip() for name, service in services.items()}

    def named(size: str) -> str:
        tmpfs = f"--tmpfs {data}:rw,mode=0700,size={size}"
        return f"${{{{ matrix.pgdata && format('--volume {{0}}:{data}', matrix.pgdata) || '{tmpfs}' }}}}"

    assert first == {"runner": f"--tmpfs {data}:rw,mode=0700,size=6g", "realhub": named("6g"), "timing": named("10g")}
    whole = PLAN.outputs(FULL, True, REPO_ROOT)
    assert "pgdata" not in whole["timing_parts"] + whole["realhub_parts"]
    assert jobs["runner"]["if"] == "${{ needs.plan.outputs.shards != '0' }}"
    assert "needs.runner.result != 'success'" in jobs["combine"]["steps"][0]["if"]
    assert jobs["combine"]["steps"][0]["run"].rstrip().endswith("exit 1")
    # both jobs end a compared part with the server's time beside each slow statement, and only a compared part
    printed = [
        [step for step in jobs[name]["steps"] if "slow_statements.py" in str(step.get("run"))]
        for name in ("runner", "realhub", "timing")
    ]
    assert printed[0] == []
    assert len(printed[1]) == 1
    assert printed[1] == printed[2]
    assert printed[1][0]["if"] == "${{ always() && matrix.pgdata }}"
    assert printed[1][0]["run"].rstrip().endswith("python scripts/slow_statements.py results.xml postgres.log")


def _slow_line(ms: str, sql: str, ended: str | None, gc: str = "0.0ms/0", tail: str = "") -> str:
    line = f'hub.statement owner="GET /v1/x" ms={ms} statement=0123456789ab sql={json.dumps(sql)}'
    if ended is None:
        return line
    pressure = "cpu_some_avg10=0.2% io_some_avg10=20.0% io_full_avg10=16.2%"
    return f"{line} [hub none; test none; machine {pressure} load1=1.00; process gc={gc} ended={ended}{tail}]"


def test_each_slow_statement_of_the_hub_stands_beside_the_server_s_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`scripts/slow_statements.py`: only a statement with a `hub.statement` line counts; the same text on the server
    counts for it only when it ended while the hub timed it, and once."""
    long = "INSERT INTO hub.audit (id, org_id, action, at) VALUES (%s, %(org)s, 'x', 5) RETURNING id, at"
    shown = SLOW.timing._shape(long).text
    assert len(shown) == SLOW.timing.SQL_SHOWN < len(long)
    commit = _slow_line("364.5", "COMMIT", "13:59:10.400")
    failures = [
        commit,
        _slow_line("150.0", "COMMIT", "13:59:10.401"),
        _slow_line("251.7", shown, "13:59:11.300"),
        _slow_line("185.9", "RESET ALL; SET ROLE NONE", "13:59:12.000", gc="180.2ms/1"),
        _slow_line("120.0", "SELECT ?", "00:00:00.050"),
        _slow_line("130.0", "COMMIT", None),
    ]
    text = "\n".join(f"  {line}" for line in failures)
    report = ElementTree.Element("testsuites")
    case = ElementTree.SubElement(ElementTree.SubElement(report, "testsuite"), "testcase", name="test_a")
    ElementTree.SubElement(case, "failure", message=text).text = text
    ElementTree.SubElement(case, "error", message=text).text = f"  {commit}"  # the same line again
    seeded = _slow_line("255.4", "INSERT INTO seed SELECT ?", "13:59:20.000")
    kept = ElementTree.SubElement(ElementTree.SubElement(case, "properties"), "property")
    kept.attrib = {"name": "slow_fixture_statement", "value": f"fixture desk: {seeded}"}
    results, log = tmp_path / "results.xml", tmp_path / "postgres.log"
    ElementTree.ElementTree(report).write(results, encoding="utf-8")
    day = "2026-12-23"
    log.write_text(
        "\n".join(
            [
                "PostgreSQL init process complete; ready for start up.",
                f"{day} 13:59:10.399 UTC [77] LOG:  duration: 360.100 ms  statement: COMMIT",
                f"{day} 13:59:10.350 UTC [78] LOG:  duration: 70.000 ms  statement: COMMIT",
                f"{day} 13:59:11.100 UTC [77] LOG:  duration: 60.000 ms  parse <unnamed>: INSERT INTO hub.audit"
                " (id, org_id, action, at) VALUES ($1, $2, 'x', 5) RETURNING id, at",
                f"{day} 13:59:11.299 UTC [77] LOG:  duration: 190.500 ms  execute <unnamed>: INSERT INTO hub.audit",
                "\t(id, org_id, action, at) VALUES ($1, $2, 'x', 5) RETURNING id, at",
                f"{day} 13:59:11.299 UTC [77] DETAIL:  Parameters: $1 = '1', $2 = '2'",
                # the tests' own SQL and a COMMIT no line of the hub names
                f"{day} 13:59:11.900 UTC [90] LOG:  duration: 4737.700 ms  statement: INSERT INTO seed SELECT 1",
                f"{day} 13:59:30.000 UTC [77] LOG:  duration: 300.000 ms  statement: COMMIT",
                f"{day} 13:59:20.000 UTC [77] LOG:  duration: 255.000 ms  statement: INSERT INTO seed SELECT 9",
                f"{day} 23:59:59.990 UTC [77] LOG:  duration: 55.000 ms  statement: SELECT 1",
                f"{day} 23:59:59.990 UTC [77] LOG:  checkpoint starting: time",
            ]
        ),
        encoding="utf-8",
    )
    assert SLOW.main([str(results), str(log)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(" cpu_some", 1)[0].split(" pressure=", 1)[0] for line in lines[:-2]] == [
        "hub=120.0ms server=55.0ms",  # over midnight
        "hub=364.5ms server=360.1ms",
        "hub=150.0ms server=70.0ms",  # the other connection's, never the first one's again
        "hub=251.7ms server=250.5ms",  # parse and execute
        "hub=185.9ms server=under 50ms",
        "hub=255.4ms server=255.0ms",
        "hub=130.0ms server=n/a",
    ]
    assert " io_full_avg10=16.2% gc=180.2ms/1 ended=" in lines[4]
    assert lines[-2] == (
        "7 hub.statement line(s) over 100 ms; at the server 3 of them over 100 ms, 2 from 50 to 100 ms, 1 under 50 ms,"
        " 1 not comparable"
    )
    assert lines[-1] == "not counted: 2 statement(s) of 50 ms or more at the server beside no such line"
    # a part that ran out of time left no report; a wrong call is no comparison
    assert SLOW.main([str(tmp_path / "none.xml"), str(log)]) == 0
    assert "the tests did not end" in capsys.readouterr().out
    assert SLOW.main([]) == 2


def test_what_the_server_log_cannot_name_is_not_compared(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The hub's fixed names that are no text of the server, and an `executemany`, whose rows the server logs one by
    one: `n/a`, never `under 50ms` and never the time of a single row."""
    names = ("PIPELINE WAIT", "SAVEPOINT", "RELEASE", "ROLLBACK TO SAVEPOINT", "OTHER COMMAND")
    assert set(names) < SLOW.NOT_SERVER_TEXT
    assert not SLOW.NOT_SERVER_TEXT & {"BEGIN", "COMMIT", "ROLLBACK"}
    lines = [_slow_line("150.0", name, "13:59:10.400") for name in names]
    lines.append(_slow_line("300.0", "INSERT INTO t VALUES (%s)", "13:59:11.000", tail=" executemany"))
    lines.append(_slow_line("120.0", "BEGIN", "13:59:12.000"))
    report = ElementTree.Element("testsuites")
    ElementTree.SubElement(report, "failure").text = "\n".join(lines)
    results, log = tmp_path / "results.xml", tmp_path / "postgres.log"
    ElementTree.ElementTree(report).write(results, encoding="utf-8")
    log.write_text(
        '2026-12-23 13:59:10.399 UTC [77] LOG:  duration: 149.000 ms  statement: SAVEPOINT "_pg3_1"\n'
        "2026-12-23 13:59:10.950 UTC [77] LOG:  duration: 60.000 ms  execute <unnamed>: INSERT INTO t VALUES ($1)\n"
        "2026-12-23 13:59:11.999 UTC [77] LOG:  duration: 119.000 ms  statement: BEGIN ISOLATION LEVEL SERIALIZABLE\n",
        encoding="utf-8",
    )
    assert SLOW.main([str(results), str(log)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split(" cpu_some", 1)[0] for line in out[:-2]] == [
        *["hub=150.0ms server=n/a"] * 5,
        "hub=300.0ms server=n/a",
        "hub=120.0ms server=119.0ms",
    ]
    assert out[-2].endswith("at the server 1 of them over 100 ms, 0 from 50 to 100 ms, 0 under 50 ms, 6 not comparable")
    assert out[-1] == "not counted: 2 statement(s) of 50 ms or more at the server beside no such line"


def test_the_committed_tables_name_every_test_file_of_the_plan() -> None:
    """Every test file of `tests/platform` has its measured worker-seconds, every file with a test marked `timing` its
    measured seconds: the whole suite's plan deals nothing out on a guessed figure."""
    assert PLAN.affected_tests.unmeasured(REPO_ROOT, [PLAN.affected_tests.TESTS]) == []


def test_the_timing_table_names_only_files_with_a_test_marked_timing() -> None:
    """A removed or renamed file, or one whose last test marked `timing` lost the mark, leaves `timing_seconds/` with
    it (its file there), as a stale file of `shard_seconds/` fails `test_pytest_shard.py::test_the_committed_table`."""
    script = PLAN.affected_tests
    table = script.SHARD_PLUGIN.load_seconds(REPO_ROOT / script.TESTS / script.TIMING_TABLE)
    stale = sorted(set(table) - set(script.timing_files(REPO_ROOT, [script.TESTS])))
    assert stale == [], f"remove their files from {script.TESTS}/{script.TIMING_TABLE} (or rename them)"


def _coverage_of(root: Path, *modules: str) -> None:
    """Combined coverage data at `root/.coverage` that measured `modules` (paths below `root`), and nothing else."""
    data = CoverageData(basename=str(root / ".coverage"))
    data.add_lines({str(root / module): {1} for module in modules})
    data.write()


COVER = "*/src/agent_hub/a.py,*/src/agent_hub/b.py"


def test_the_gate_fails_for_a_changed_module_the_run_did_not_measure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _coverage_of(tmp_path, "src/agent_hub/a.py")
    assert PLAN.main(["measured"], {"COVER": COVER}, tmp_path) == 1
    assert capsys.readouterr().err == "changed module without coverage data in this run: src/agent_hub/b.py\n"
    _coverage_of(tmp_path, "src/agent_hub/a.py", "src/agent_hub/b.py")
    assert PLAN.main(["measured"], {"COVER": COVER}, tmp_path) == 0
    # the whole gate (a push, a change the selection cannot narrow) and a change of no module need no such check
    for cover in ("", "none"):
        assert PLAN.main(["measured"], {"COVER": cover}, tmp_path) == 0
    assert PLAN.main(["measured"], {}, tmp_path) == 0
    # no coverage data at all: every changed module is missing, never "nothing to report"
    assert PLAN.main(["measured"], {"COVER": COVER}, tmp_path / "nothing") == 1
    assert capsys.readouterr().err.count("changed module without coverage data") == 2


def test_a_measured_file_matches_by_its_path_below_any_root() -> None:
    assert PLAN.unmeasured(COVER, ["src/agent_hub/a.py", "C:\\w\\agent\\src\\agent_hub\\b.py"]) == []
    # a file whose name only ends like the module is another file
    assert PLAN.unmeasured(COVER, ["/w/src/agent_hub/a.py", "/w/src/agent_hub/xb.py"]) == ["src/agent_hub/b.py"]


def test_the_report_alone_would_drop_an_unmeasured_module_from_the_gate(tmp_path: Path) -> None:
    """Why `measured` runs before the report: `coverage report --include` passes 100 % over a changed module that no
    test of the run loaded, because its data does not name it."""
    package = tmp_path / "src/sample"  # not an installed package's name, which would be imported instead
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "a.py").write_text("A = 1\n")
    (package / "b.py").write_text("B = 1\nC = 2\n")
    (tmp_path / "run.py").write_text("import sys\nsys.path.insert(0, 'src')\nimport sample.a\n")
    cover = "*/src/sample/a.py,*/src/sample/b.py"
    # a clean coverage of its own: no variable of the run that measures this test (data file, subprocess patch)
    env = {name: value for name, value in os.environ.items() if not name.startswith("COVERAGE")}

    def coverage(*args: str) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, "-m", "coverage", *args]
        return subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, check=False)

    assert coverage("run", "run.py").returncode == 0
    report = coverage("report", f"--include={cover}", "--fail-under=100")
    assert report.returncode == 0, report.stdout + report.stderr  # b.py is not in the report at all
    assert "a.py" in report.stdout
    assert "b.py" not in report.stdout
    assert PLAN.main(["measured"], {"COVER": cover}, tmp_path) == 1
