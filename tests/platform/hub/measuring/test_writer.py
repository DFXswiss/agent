"""The commit and the pull request of a measuring run (`agent_hub.measuring.writer`) at a stand-in for GitHub."""

from __future__ import annotations

import pytest

from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.dfx_app.results import BRANCH
from agent_hub.measuring import writer
from agent_hub.measuring.store import Change
from tests.platform.hub.measuring.support import CORE, TESTS, TIMES, GitHub

HEAD = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
TIME_HEAD = "endpoint,duration_ms,measured_at,ignored_until\n"
RUNS = HEAD + "a,fail\nb,pass\n"
FILES = {TESTS: RUNS, TIMES: TIME_HEAD + "x\n", "README.md": "of develop"}
A = Change("test-results", "a", "a,fail", "a,pass")
B = Change("test-results", "b", "b,pass", "b,fail")


def text(outcome: writer.Outcome) -> tuple[str, str]:
    left = {name: getattr(outcome, name) for name in ("refused", "unreadable", "gone", "moved")}
    out = "".join(f", {name}: {[one.entry for one in changes]}" for name, changes in left.items() if changes)
    return "a title", f"newer: {sorted(entry for entries in outcome.newer.values() for entry in entries)}{out}"


def write(github: GitHub, *changes: Change) -> writer.Written:
    """One pass of a run; the stand-in keeps the commit of the last pass, as the hub does with the run."""
    repository = github.repository("org", CORE)
    proposal = writer.Proposal("Enter the results.", text, github.own, github.keep)
    return repository.write(repository.standing(), {TESTS: changes}, proposal)


def refusal(github: GitHub, *changes: Change) -> str:
    with pytest.raises(writer.NotWritten) as raised:
        write(github, *changes)
    return raised.value.code


def test_the_first_run_writes_one_commit_on_develop_and_opens_the_pull_request() -> None:
    github = GitHub(FILES)
    written = write(github, A)
    assert written == writer.Written(github.refs[BRANCH], 7, "newer: []")
    assert github.branch().files == {**FILES, TESTS: HEAD + "a,pass\nb,pass\n"}
    assert github.branch().parents == (github.refs["develop"],)
    [pull] = github.pulls
    assert (pull["title"], pull["body"], pull["draft"]) == ("a title", "newer: []", False)


def test_the_next_run_brings_the_same_pull_request_up_to_date_with_develop_and_never_by_force() -> None:
    github = GitHub(FILES)
    first = write(github, A).commit
    moved = github.develop({**FILES, TESTS: RUNS + "c,pass\n", "README.md": "moved on"})
    written = write(github, A, B)
    assert (written.number, len(github.pulls)) == (7, 1)
    assert github.branch().parents == (first, moved)
    assert github.branch().files == {**FILES, TESTS: HEAD + "a,pass\nb,fail\nc,pass\n", "README.md": "moved on"}


def test_a_row_renewed_on_develop_meanwhile_stays_and_is_named() -> None:
    github = GitHub({**FILES, TESTS: HEAD + "a,pass by hand\nb,pass\n"})
    write(github, A, B)
    assert github.branch().files[TESTS] == HEAD + "a,pass by hand\nb,fail\n"
    assert github.pulls[0]["body"] == "newer: ['a']"


def test_a_row_only_an_entry_has_gets_a_line_where_the_list_has_entries() -> None:
    new = Change(A.list, "c", "c,0,0,", "c,1,2,pass")
    folder = TESTS.removesuffix(".csv")
    entered = {**FILES, f"{folder}/README.md": "What these files are."}
    for files, lines in ((entered, RUNS + "c,1,2,pass\n"), (FILES, RUNS), ({**FILES, folder: "a file"}, RUNS)):
        github = GitHub(files)
        write(github, B, new)
        assert github.branch().files[TESTS] == lines.replace("b,pass", "b,fail")


def test_a_run_of_both_lists_sends_at_most_the_requests_of_the_inventory() -> None:
    """At most 12 (`docs/platform/github-request-inventory/hub.md`, H-113), with the folders of the entries as well."""
    folders = {f"{path.removesuffix('.csv')}/README.md": "What these files are." for path in (TESTS, TIMES)}
    github = GitHub({**FILES, **folders})
    slow = Change("response-times", "x", "x", "x,120")
    for tests in ([A], [A, B]):
        github.asked.clear()
        repository = github.repository("org", CORE)
        proposal = writer.Proposal("Enter the results.", text, github.own, github.keep)
        repository.write(repository.standing(), {TESTS: tests, TIMES: [slow]}, proposal)
    assert github.branch().files[TIMES] == TIME_HEAD + "x,120\n"
    assert len(github.asked) == 12, github.asked


def test_a_list_develop_does_not_have_is_named() -> None:
    beside = TESTS.replace("test-results.csv", "other.csv")
    assert refusal(GitHub({beside: RUNS}), A) == "list_missing"
    assert refusal(GitHub({"README.md": "of develop"}), A) == "list_http_404"
    assert refusal(GitHub({TESTS.rpartition("/")[0]: "a file in place of the directory"}), A) == "list_missing"


def test_a_list_that_is_no_text_is_named_before_anything_is_written() -> None:
    github = GitHub({**FILES, TESTS: RUNS + "\udcff"})
    assert refusal(github, A) == "list_unreadable"
    assert github.writes == []


def test_whatever_somebody_put_on_the_branch_never_reaches_the_pull_request() -> None:
    github = GitHub(FILES)
    write(github, A)
    github.refs[BRANCH] = github._commit({**FILES, "evil.py": "code"}, (github.refs[BRANCH],), "not of the hub")
    write(github, A)
    assert github.branch().files == {**FILES, TESTS: HEAD + "a,pass\nb,pass\n"}


def test_a_commit_that_looks_like_the_one_of_the_run_gets_a_commit_of_the_run() -> None:
    """The same files, parents and message prove nothing: only the ID the hub kept does."""
    github = GitHub(FILES)
    develop = github.refs["develop"]
    github.refs[BRANCH] = other = github._commit(
        {**FILES, TESTS: HEAD + "a,pass\nb,pass\n"}, (develop,), "Enter the results."
    )
    written = write(github, A).commit
    assert (written != other, github.branch().parents) == (True, (other, develop))
    assert write(github, A).commit == written


def test_a_commit_of_the_run_on_an_older_develop_gets_another_one() -> None:
    github = GitHub(FILES)
    first = write(github, A).commit
    moved = github.develop(FILES)
    assert write(github, A).commit != first
    assert github.branch().parents == (first, moved)


def test_the_hub_keeps_the_commit_and_its_text_before_the_branch_moves_to_it() -> None:
    github = GitHub(FILES)
    github.refused["POST git/refs"] = 502
    assert refusal(github, A) == "branch_http_502"
    assert (github.own in github.commits, github.text, BRANCH in github.refs) == (True, "newer: []", False)


def test_the_hub_keeps_the_commit_its_client_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    """What `record` hands over is kept, never an ID the writer names beside it."""
    github = GitHub(FILES)
    monkeypatch.setattr(github, "record", lambda commit, keep: keep(f"checked {commit}"))
    written = write(github, A)
    assert (github.own, github.text) == (f"checked {written.commit}", "newer: []")


@pytest.mark.parametrize("moved", [False, True])
def test_a_refresh_that_broke_off_is_finished_without_a_read(moved: bool) -> None:
    """Whether the branch is at the kept commit already or not."""
    github = GitHub(FILES)
    first = write(github, A).commit
    github.develop({**FILES, TESTS: HEAD + "a,pass by hand\nb,pass\n"})
    github.refused["PATCH pulls/7" if moved else f"PATCH git/refs/heads/{BRANCH}"] = 502
    assert refusal(github, A, B).endswith("_http_502")
    assert github.own is not None
    assert (github.refs[BRANCH] == github.own, github.own == first) == (moved, False)
    github.asked.clear()
    github.repository("org", CORE).finish(7, github.own, "a title", github.text)
    assert github.asked == [f"PATCH git/refs/heads/{BRANCH}", "PATCH pulls/7"]
    assert (github.refs[BRANCH], github.pulls[0]["body"]) == (github.own, "newer: ['a']")


def test_a_refresh_is_not_finished_onto_a_commit_of_somebody_else() -> None:
    github = GitHub(FILES)
    own = write(github, A).commit
    github.refs[BRANCH] = other = github._commit(FILES, (own,), "somebody")
    with pytest.raises(writer.NotWritten) as raised:
        github.repository("org", CORE).finish(7, own, "a title", "another text")
    assert (raised.value.code, github.refs[BRANCH]) == ("branch_http_422", other)
    assert github.pulls[0]["body"] == "newer: []"


def test_a_refresh_the_hub_did_not_record_is_not_finished() -> None:
    github = GitHub(FILES)
    first = write(github, A).commit
    write(github, A, B)
    github.asked.clear()
    with pytest.raises(DfxAppError) as raised:
        github.repository("org", CORE).finish(7, first, "a title", "another text")
    assert (raised.value.code, github.asked) == ("recovery_refused", [])


@pytest.mark.parametrize("step", ["POST git/trees", "POST git/commits", "POST git/refs", "POST pulls"])
def test_a_pass_that_broke_off_is_taken_up_without_a_second_commit_or_pull_request(step: str) -> None:
    github = GitHub(FILES)
    github.refused[step] = 502
    assert refusal(github, A).endswith("_http_502")
    written = write(github, A)
    assert (written.commit, len(github.pulls)) == (github.refs[BRANCH], 1)
    assert github.writes.count("POST git/refs") == 1
    assert github.branch().parents == (github.refs["develop"],)


def test_a_commit_github_did_not_verify_never_reaches_the_branch() -> None:
    github = GitHub(FILES, verified=False)
    assert refusal(github, A) == "commit_unverified"
    assert (BRANCH in github.refs, github.pulls) == (False, [])


def test_a_run_whose_rows_are_all_newer_on_develop_writes_nothing() -> None:
    github = GitHub({**FILES, TESTS: HEAD + "a,pass by hand\n"})
    assert refusal(github, A) == writer.NOTHING_CHANGED
    assert github.writes == []


def test_a_line_the_list_does_not_take_is_named_apart_and_alone_writes_nothing() -> None:
    wide = Change(A.list, "a", "a,fail", "a,1,2,3,pass,,more")
    github = GitHub({**FILES, TESTS: RUNS.replace("b,pass", "b,pass by hand") + "c,pass\n"})
    assert refusal(github, wide, B) == writer.NOTHING_CHANGED
    assert github.writes == []
    write(github, wide, B, Change(A.list, "c", "c,pass", "c,fail"))
    assert github.pulls[0]["body"] == "newer: ['b'], refused: ['a']"


def test_a_row_a_line_nobody_can_read_holds_back_is_named_apart_and_alone_writes_nothing() -> None:
    held = HEAD + '"a,fail\nb,pass\n'
    github = GitHub({**FILES, TESTS: held})
    assert refusal(github, A) == writer.NOTHING_CHANGED
    assert github.writes == []
    write(github, A, B)
    assert github.branch().files[TESTS] == held.replace("b,pass", "b,fail")
    assert github.pulls[0]["body"] == "newer: [], unreadable: ['a']"


def test_a_row_that_left_the_list_is_named_apart_and_alone_writes_nothing() -> None:
    left = HEAD + "b,pass\n"
    github = GitHub({**FILES, TESTS: left})
    assert refusal(github, A) == writer.NOTHING_CHANGED
    assert github.writes == []
    write(github, A, B)
    assert github.branch().files[TESTS] == left.replace("b,pass", "b,fail")
    assert github.pulls[0]["body"] == "newer: [], gone: ['a']"


def test_a_row_whose_ignore_nobody_can_judge_is_named_apart_and_alone_writes_nothing() -> None:
    """The list has entries the hub did not read yet, as no reading of it is handed over here."""
    was, becomes = ("a,2026-12-20T01:00:00Z,1,2,fail,", "a,2026-12-27T01:00:00Z,1,2,fail,2027-01-10T00:00:00Z")
    held = f"{HEAD}{was}\nb,pass\n"
    github = GitHub({**FILES, TESTS: held, f"{TESTS.removesuffix('.csv')}/README.md": "What these files are."})
    ignored = Change(A.list, "a", was, becomes)
    assert refusal(github, ignored) == writer.NOTHING_CHANGED
    assert github.writes == []
    write(github, ignored, B)
    assert github.branch().files[TESTS] == held.replace("b,pass", "b,fail")
    assert github.pulls[0]["body"] == "newer: [], moved: ['a']"


def test_a_repository_without_develop_or_with_an_unreadable_answer_is_named() -> None:
    github = GitHub(FILES)
    del github.refs["develop"]
    assert refusal(github, A) == "no_develop"
    github = GitHub(FILES)
    github.refused["GET pulls"] = 403
    assert refusal(github, A) == "pull_http_403"


class Scope:
    def __init__(self, *, known: bool = True, permits: bool = True) -> None:
        self.known = known
        self._permits = permits

    def permits(self, _org: str, _repo: str) -> bool:
        return self._permits


@pytest.mark.parametrize(
    ("scope", "code"),
    [
        (None, "scope_unknown"),
        (Scope(known=False), "scope_unknown"),
        (Scope(permits=False), "not_permitted"),
    ],
)
def test_the_hub_writes_only_where_the_installation_reaches(scope: Scope | None, code: str) -> None:
    held = writer.ResultWriter(source=object, scope=lambda: scope)  # type: ignore[arg-type, return-value]
    with pytest.raises(writer.NotWritten) as raised:
        held.repository("org", CORE)
    assert raised.value.code == code


def test_a_client_the_provider_refuses_is_named_by_its_code() -> None:
    class Refusing:
        def role(self, _name: str) -> Refusing:
            return self

        def client(self, *_args: str, **_named: str) -> None:
            raise DfxAppError("permission_missing")

    held = writer.ResultWriter(source=Refusing, scope=Scope)  # type: ignore[arg-type]
    with pytest.raises(writer.NotWritten) as raised:
        held.repository("org", CORE)
    assert raised.value.code == "permission_missing"


def test_without_the_apps_credentials_nothing_is_written() -> None:
    """As on development and staging: no real credential goes there (ADR-1759 section 0)."""
    held = writer.ResultWriter(source=lambda: None, scope=lambda: None)
    with pytest.raises(writer.NotWritten) as raised:
        held.repository("org", CORE)
    assert raised.value.code
