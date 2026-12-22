"""`scripts/measure_pr_process.py`: the figures of the pull request process from GitHub's answers and a platform
export. GitHub is a fake opener here (every answer form the script reads: a page, an object, 404, 422, an error and
the rate limit); no test reaches the network, and the fixtures hold no personal data."""

from __future__ import annotations

import email.message
import importlib.util
import io
import json
import runpy
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "measure_pr_process_under_test", ROOT / "scripts" / "measure_pr_process.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


m = load()

REPO = "example/repo"
A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def at(hours: float) -> str:
    return str(m.iso(T0 + timedelta(hours=hours)))


def url(path: str, **params: Any) -> str:
    query = f"?{urllib.parse.urlencode(sorted(params.items()))}" if params else ""
    return f"{m.API}{path}{query}"


def page(path: str, number: int = 1, **params: Any) -> str:
    return url(path, **params, per_page=m.PER_PAGE, page=number)


class Answer:
    def __init__(self, body: Any) -> None:
        self.body = body

    def __enter__(self) -> Answer:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.body).encode()


def http_error(code: int, headers: Mapping[str, str] | None = None) -> urllib.error.HTTPError:
    message = None
    if headers is not None:
        message = email.message.Message()
        for name, value in headers.items():
            message[name] = value
    return urllib.error.HTTPError("https://api.github.com/x", code, "error", message, io.BytesIO(b""))  # type: ignore[arg-type]


class Fake:
    """GitHub's answers by URL; a list answers in turn (an error first, then the body)."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = {key: list(value) if isinstance(value, tuple) else [value] for key, value in answers.items()}
        self.seen: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request) -> Answer:
        self.seen.append(request)
        queue = self.answers[request.full_url]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return Answer(answer)


def github(tmp_path: Path, answers: Mapping[str, Any], **extra: Any) -> tuple[Any, Fake, list[float]]:
    fake = Fake(answers)
    slept: list[float] = []
    gh = m.GitHub(tmp_path / "cache", opener=fake, sleep=slept.append, clock=lambda: 1000.0, **extra)
    return gh, fake, slept


def review_body(head: str, defects: int = 0, *, second: bool = False, files: tuple[str, ...] = ()) -> str:
    lanes = [{"id": "conformity-b"}, {"id": "logic-b"}] if second else [{"id": "conformity-a"}, {"id": "logic-a"}]
    visible = "EN:\nReview\n" + "".join(f"- `{name}:12` is wrong\n" for name in files)
    payload = json.dumps({"schema": "a38-review/v1", "head": head, "passes": 1, "defects": defects, "lanes": lanes})
    return f"{visible}{m.REVIEW_BEGIN}\n```json\n{payload}\n```\n{m.REVIEW_END}"


# --- times ---


def test_times() -> None:
    assert m.parse_time("2026-12-01") == T0
    assert m.parse_time("2026-12-01T00:00:00Z") == T0
    assert m.parse_time("2026-12-01T01:00:00+01:00") == T0
    assert m.iso(T0) == "2026-12-01T00:00:00Z"


# --- GitHub ---


def test_get_caches_and_sends_the_token(tmp_path: Path) -> None:
    gh, fake, _ = github(tmp_path, {url("/x", b=2, a=1): {"ok": True}}, token="t0ken")
    assert gh.get("/x", {"b": 2, "a": 1}) == {"ok": True}
    assert gh.get("/x", {"a": 1, "b": 2}) == {"ok": True}
    assert len(fake.seen) == 1
    assert gh.calls == 1
    assert fake.seen[0].get_header("Authorization") == "Bearer t0ken"


def test_get_without_token_and_params(tmp_path: Path) -> None:
    gh, fake, _ = github(tmp_path, {url("/y"): [1, 2]})
    assert gh.get("/y") == [1, 2]
    assert fake.seen[0].get_header("Authorization") is None


@pytest.mark.parametrize("code", [404, 422])
def test_get_missing_is_none_and_kept(tmp_path: Path, code: int) -> None:
    gh, fake, _ = github(tmp_path, {url("/gone"): http_error(code)})
    assert gh.get("/gone") is None
    assert gh.get("/gone") is None
    assert len(fake.seen) == 1


@pytest.mark.parametrize(
    "error",
    [http_error(500), http_error(403, {"X-RateLimit-Remaining": "5"}), http_error(403)],
)
def test_get_other_errors_raise(tmp_path: Path, error: urllib.error.HTTPError) -> None:
    gh, _, _ = github(tmp_path, {url("/bad"): error})
    with pytest.raises(urllib.error.HTTPError):
        gh.get("/bad")


def test_get_waits_for_retry_after(tmp_path: Path) -> None:
    gh, _, slept = github(tmp_path, {url("/r"): (http_error(429, {"Retry-After": "7"}), {"n": 1})})
    assert gh.get("/r") == {"n": 1}
    assert slept == [7.0]


def test_get_waits_for_the_reset(tmp_path: Path) -> None:
    limited = http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1100"})
    gh, _, slept = github(tmp_path, {url("/r"): (limited, {"n": 2})})
    assert gh.get("/r") == {"n": 2}
    assert slept == [101.0]


def test_get_reset_in_the_past_waits_a_second(tmp_path: Path) -> None:
    gh, _, slept = github(tmp_path, {url("/r"): (http_error(403, {"X-RateLimit-Remaining": "0"}), {"n": 3})})
    assert gh.get("/r") == {"n": 3}
    assert slept == [1.0]


def test_get_stops_at_a_long_limit(tmp_path: Path) -> None:
    gh, _, _ = github(tmp_path, {url("/r"): http_error(403, {"Retry-After": "5000"})})
    with pytest.raises(m.RateLimited, match="rate limit until 1970-01-01T01:40:00Z"):
        gh.get("/r")


def test_pages(tmp_path: Path) -> None:
    full = list(range(m.PER_PAGE))
    gh, _, _ = github(
        tmp_path,
        {
            page("/list", 1, q="v"): full,
            page("/list", 2, q="v"): [100],
            page("/obj"): {"items": [1, 2]},
            page("/none"): http_error(404),
            page("/nokey"): http_error(404),
        },
    )
    assert list(gh.pages("/list", {"q": "v"})) == [*full, 100]
    assert list(gh.pages("/obj", key="items")) == [1, 2]
    assert list(gh.pages("/none")) == []
    assert list(gh.pages("/nokey", key="items")) == []


# --- reviews ---


def test_parse_review() -> None:
    first = m.parse_review(review_body(A), T0)
    assert first == m.Review(run=1, head=A, defects=0, at=T0, files=())
    named = ("src/x.py", "src/x.py", "docs/y.md", "CONTRIBUTING.md", "Makefile", "task.mode_driver", "v1.2")
    second = m.parse_review(review_body(B, 2, second=True, files=named), T0)
    assert second is not None
    assert (second.run, second.defects) == (2, 2)
    assert second.files == ("src/x.py", "docs/y.md", "CONTRIBUTING.md", "Makefile")
    both = review_body(A).replace('{"id": "logic-a"}]', '{"id": "logic-a"}, {"id": "conformity-b"}, {"id": "logic-b"}]')
    four = m.parse_review(both, T0)
    assert four is not None
    assert four.run == 1  # a comment with both runs is no second run (docs/a38.md)


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "a plain comment",
        m.REVIEW_BEGIN + m.REVIEW_BEGIN + m.REVIEW_END,
        f"{m.REVIEW_BEGIN}\nno fence\n{m.REVIEW_END}",
        f"{m.REVIEW_BEGIN}\n```json\n{{}}\n```\n```json\n{{}}\n```\n{m.REVIEW_END}",
        f"{m.REVIEW_BEGIN}\n```json\n{{bad\n```\n{m.REVIEW_END}",
        f"{m.REVIEW_BEGIN}\n```json\n[1]\n```\n{m.REVIEW_END}",
        review_body("short"),
        review_body(A).replace('"defects": 0', '"defects": "0"'),
        review_body(A).replace('"lanes": [', '"lanes": 1, "x": ['),
    ],
)
def test_parse_review_refuses(body: str | None) -> None:
    assert m.parse_review(body, T0) is None


# --- own diffs ---


def test_normalised() -> None:
    assert m.normalised({"status": "added", "sha": "s1"}) == ("added:s1",)
    # GitHub's patch of a file starts at the hunk header: a line starting with `---` or `+++` is a changed line
    patch = "@@ -1,3 +1,3 @@\n context\n\n--- requires: x\n-old  line\n+new line\n+++plus"
    assert m.normalised({"patch": patch}) == ("---requires:x", "-oldline", "+newline", "+++plus")


def test_own_diff_and_patch_id() -> None:
    assert m.own_diff(None) is None
    small = m.own_diff({"files": [{"filename": "a.py", "patch": "+x", "additions": 1, "deletions": 2}]})
    same = m.own_diff({"files": [{"filename": "a.py", "patch": "@@ -9 +9 @@\n+x", "additions": 1, "deletions": 2}]})
    assert small is not None
    assert same is not None
    assert small.lines == 3
    assert small.complete
    assert small.patch_id == same.patch_id
    assert m.own_diff({"files": None}) == m.OwnDiff(lines=0, files={}, complete=True)
    many = [{"filename": f"f{n}", "patch": "+x"} for n in range(m.COMPARE_FILES_MAX)]
    big = m.own_diff({"files": many})
    assert big is not None
    assert big.patch_id is None


def test_interdiff() -> None:
    before = m.OwnDiff(lines=3, files={"a": ("+x", "+y"), "b": ("+z",), "c": ("+k",)}, complete=True)
    after = m.OwnDiff(lines=3, files={"a": ("+x", "+w"), "b": ("+z",), "d": ("+n",)}, complete=True)
    assert m.interdiff(before, after) == (4, ("a", "c", "d"))


# --- one pull request ---


def compare(*files: tuple[str, str], commits: list[Any] | None = None) -> dict[str, Any]:
    entries = [{"filename": name, "patch": patch, "additions": 1, "deletions": 0} for name, patch in files]
    return {"files": entries, "commits": commits or []}


def pull_answers() -> dict[str, Any]:
    """Heads A (reviewed first), B (later, a merge), C (the same tree as B), D (final, unreviewed, no compare)."""
    comments = [
        {"body": review_body(B, 1, second=True, files=("src/a.py", "src/z.py")), "created_at": at(5)},
        {"body": review_body(A), "created_at": at(2)},
        {"body": "thanks", "created_at": at(3)},
        {"body": review_body(B), "created_at": at(4)},
        {"body": review_body(C, 1), "created_at": at(6)},
    ]
    return {
        page(f"/repos/{REPO}/issues/7/comments"): comments,
        url(f"/repos/{REPO}/git/commits/{A}"): {"tree": {"sha": "t1"}},
        url(f"/repos/{REPO}/git/commits/{B}"): {"tree": {"sha": "t2"}},
        url(f"/repos/{REPO}/git/commits/{C}"): {"tree": {"sha": "t2"}},
        url(f"/repos/{REPO}/git/commits/{D}"): http_error(404),
        url(f"/repos/{REPO}/compare/develop...{A}"): compare(("src/a.py", "+one")),
        url(f"/repos/{REPO}/compare/develop...{B}"): compare(("src/a.py", "+two"), ("src/b.py", "+three")),
        url(f"/repos/{REPO}/compare/develop...{C}"): compare(("src/a.py", "+two"), ("src/b.py", "+three")),
        url(f"/repos/{REPO}/compare/develop...{D}"): http_error(404),
        url(f"/repos/{REPO}/compare/{A}...{B}"): compare(commits=[{"parents": [1]}, {"parents": [1, 2]}]),
        url(f"/repos/{REPO}/compare/{B}...{C}"): compare(commits=[{"parents": [1]}, {}]),
        url(f"/repos/{REPO}/compare/{C}...{D}"): http_error(404),
    }


PR = {
    "number": 7,
    "created_at": at(0),
    "merged_at": at(10),
    "head": {"sha": D},
    "base": {"ref": "develop"},
}


def test_collect_pull(tmp_path: Path) -> None:
    gh, _, _ = github(tmp_path, pull_answers())
    pull = m.collect_pull(gh, REPO, PR)
    assert pull.key == f"{REPO}#7"
    assert pull.merged == T0 + timedelta(hours=10)
    assert pull.first_review == T0 + timedelta(hours=2)
    a, b, c, d = pull.heads
    assert [head.sha for head in pull.heads] == [A, B, C, D]
    assert (a.tree, a.own_lines, a.contains_merge, a.interdiff_lines) == ("t1", 1, None, None)
    assert (b.contains_merge, b.interdiff_lines, b.interdiff_files) == (True, 3, ("src/a.py", "src/b.py"))
    assert (c.tree, c.patch_id, c.contains_merge, c.interdiff_lines) == ("t2", b.patch_id, False, 0)
    assert (d.tree, d.own_lines, d.patch_id, d.contains_merge, d.interdiff_lines) == (None, None, None, None, None)
    assert len(b.reviews) == 2


def test_collect_pull_keeps_the_final_head_last(tmp_path: Path) -> None:
    """The final head B got its first review at 5 h, the older head A its only review later, at 6 h."""
    answers = {
        page(f"/repos/{REPO}/issues/9/comments"): [
            {"body": review_body(B), "created_at": at(5)},
            {"body": review_body(A, second=True), "created_at": at(6)},
        ],
        url(f"/repos/{REPO}/git/commits/{A}"): {"tree": {"sha": "t1"}},
        url(f"/repos/{REPO}/git/commits/{B}"): {"tree": {"sha": "t2"}},
        url(f"/repos/{REPO}/compare/develop...{A}"): compare(("x", "+y")),
        url(f"/repos/{REPO}/compare/develop...{B}"): compare(("x", "+z")),
        url(f"/repos/{REPO}/compare/{A}...{B}"): compare(),
    }
    gh, _, _ = github(tmp_path, answers)
    pull = m.collect_pull(gh, REPO, {**PR, "number": 9, "head": {"sha": B}})
    assert [head.sha for head in pull.heads] == [A, B]
    assert [review.run for review in pull.heads[-1].reviews] == [1]


def test_collect_pull_without_merge_and_incomplete_diffs(tmp_path: Path) -> None:
    many = [(f"f{n}", "+x") for n in range(m.COMPARE_FILES_MAX)]
    answers = {
        page(f"/repos/{REPO}/issues/8/comments"): [{"body": review_body(A), "created_at": at(1)}],
        url(f"/repos/{REPO}/git/commits/{A}"): {"tree": {"sha": "t1"}},
        url(f"/repos/{REPO}/git/commits/{B}"): {"tree": {"sha": "t2"}},
        url(f"/repos/{REPO}/compare/develop...{A}"): compare(*many),
        url(f"/repos/{REPO}/compare/develop...{B}"): compare(("x", "+y")),
        url(f"/repos/{REPO}/compare/{A}...{B}"): compare(),
    }
    gh, _, _ = github(tmp_path, answers)
    pull = m.collect_pull(gh, REPO, {**PR, "number": 8, "merged_at": None, "head": {"sha": B}})
    assert pull.merged is None
    assert pull.heads[1].interdiff_lines is None
    assert pull.heads[1].contains_merge is False
    answers[url(f"/repos/{REPO}/compare/develop...{A}")] = compare(("x", "+y"))
    answers[url(f"/repos/{REPO}/compare/develop...{B}")] = compare(*many)
    gh, _, _ = github(tmp_path / "second", answers)
    assert m.collect_pull(gh, REPO, {**PR, "number": 8, "head": {"sha": B}}).heads[1].interdiff_lines is None


def test_list_pulls(tmp_path: Path) -> None:
    listing = [
        {"number": 3, "created_at": at(50)},
        {"number": 2, "created_at": at(10)},
        {"number": 1, "created_at": at(-1)},
    ]
    gh, _, _ = github(tmp_path, {page(f"/repos/{REPO}/pulls", state="all", sort="created", direction="desc"): listing})
    found = list(m.list_pulls(gh, REPO, T0, T0 + timedelta(hours=24)))
    assert [pr["number"] for pr in found] == [2]


def test_list_pulls_to_the_end(tmp_path: Path) -> None:
    listing = [{"number": 2, "created_at": at(10)}]
    gh, _, _ = github(tmp_path, {page(f"/repos/{REPO}/pulls", state="all", sort="created", direction="desc"): listing})
    assert len(list(m.list_pulls(gh, REPO, T0, T0 + timedelta(hours=24)))) == 1


# --- runs ---


RUNS = f"/repos/{REPO}/actions/runs"


def test_list_runs_halves_a_window_with_more_than_github_lists(tmp_path: Path) -> None:
    whole, first, second = (
        f"{at(0)}..2026-12-01T23:59:59Z",
        f"{at(0)}..2026-12-01T11:59:59Z",
        f"{at(12)}..2026-12-01T23:59:59Z",
    )
    gh, _, _ = github(
        tmp_path,
        {
            page(RUNS, created=whole): {"total_count": 1500, "workflow_runs": [{"id": 0}]},
            page(RUNS, created=first): {"total_count": 2, "workflow_runs": [{"id": 1}, {"id": 2}]},
            page(RUNS, created=second): {"total_count": 1, "workflow_runs": [{"id": 3}]},
        },
    )
    assert [run["id"] for run in m.list_runs(gh, REPO, T0, T0 + timedelta(days=1))] == [1, 2, 3]


def test_list_runs_stops_at_a_second_with_too_many_runs(tmp_path: Path) -> None:
    gh, _, _ = github(tmp_path, {page(RUNS, created=f"{at(0)}..{at(0)}"): {"total_count": 2000}})
    with pytest.raises(m.TooManyRuns, match="2000 runs created at 2026-12-01T00:00:00Z"):
        list(m.list_runs(gh, REPO, T0, T0 + timedelta(seconds=1)))


def test_list_runs_without_an_answer(tmp_path: Path) -> None:
    gh, _, _ = github(tmp_path, {page(RUNS, created=f"{at(0)}..{at(0)}"): http_error(404)})
    assert list(m.list_runs(gh, REPO, T0, T0 + timedelta(seconds=1))) == []


def job(conclusion: str, first: str, seconds: float | None = 10, *, setup: bool = True) -> dict[str, Any]:
    steps = [{"name": "Set up job", "conclusion": "success"}] if setup else []
    steps += [{"name": "check head", "conclusion": first}, {"name": "test", "conclusion": "skipped"}]
    found: dict[str, Any] = {"conclusion": conclusion, "steps": steps, "started_at": at(0)}
    if seconds is not None:
        found["completed_at"] = m.iso(T0 + timedelta(seconds=seconds))
    return found


def test_first_step_failure() -> None:
    assert m.first_step_failure([job("failure", "failure")])
    assert m.first_step_failure([job("failure", "failure", setup=False)])
    assert not m.first_step_failure([job("success", "success")])
    assert not m.first_step_failure([{"conclusion": "failure", "steps": None}])
    assert not m.first_step_failure([job("failure", "success")])
    assert not m.first_step_failure([job("failure", "failure", 300)])
    assert not m.first_step_failure([job("failure", "failure", None)])
    assert not m.first_step_failure([])


def run(
    number: int, name: str, event: str, head: str, conclusion: str, *, attempt: int = 1, **extra: Any
) -> dict[str, Any]:
    return {
        "id": number,
        "name": name,
        "event": event,
        "head_sha": head,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "created_at": at(number),
        "status": "completed",
        **extra,
    }


E = "e" * 40


def runs_answers() -> dict[str, Any]:
    runs = [
        run(1, "check", "workflow_dispatch", A, "failure", head_branch="f1"),  # stale
        # attempt 1 failed (a flake: attempt 3 turned green), attempt 2 unreadable
        run(2, "check", "workflow_dispatch", B, "success", attempt=3, head_branch="f2", run_started_at=at(20)),
        run(3, "check", "workflow_dispatch", C, "failure", head_branch="f3"),  # real
        run(4, "check", "push", D, "failure", head_branch="develop"),
        run(5, "check", "push", D, "success", head_branch="develop"),
        run(6, "check", "push", D, "success", head_branch="feature"),
        run(7, "check", "push", D, "success", head_branch="develop", status="in_progress"),
        run(8, "other", "workflow_dispatch", A, "failure", head_branch="f1"),
        run(9, "check", "schedule", A, "failure"),
        run(10, "check", "pull_request", C, "cancelled", head_branch="f3"),
        # run 11 fails, the newer run 12 fails, then a re-run of 11 turns green: both failures are flakes
        run(11, "check", "workflow_dispatch", E, "success", attempt=2, head_branch="f4", run_started_at=at(13)),
        run(12, "check", "workflow_dispatch", E, "failure", head_branch="f4"),
        run(14, "check", "workflow_dispatch", D, "failure", head_branch="develop"),
        run(15, "check", "workflow_dispatch", D, "failure", head_branch="staging"),
    ]
    return {
        page(RUNS, created=f"{at(0)}..2026-12-01T23:59:59Z"): {"total_count": len(runs), "workflow_runs": runs},
        page(f"{RUNS}/8/attempts/1/jobs"): {"jobs": []},
        url(f"{RUNS}/2/attempts/1"): {"conclusion": "failure", "run_started_at": at(2)},
        url(f"{RUNS}/2/attempts/2"): http_error(404),
        url(f"{RUNS}/11/attempts/1"): {"conclusion": "failure", "run_started_at": at(11)},
        page(f"{RUNS}/1/attempts/1/jobs"): {"jobs": [job("failure", "failure")]},
        page(f"{RUNS}/2/attempts/1/jobs"): {"jobs": [job("failure", "success")]},
        page(f"{RUNS}/3/attempts/1/jobs"): {"jobs": [job("failure", "success")]},
        page(f"{RUNS}/11/attempts/1/jobs"): {"jobs": []},
        page(f"{RUNS}/12/attempts/1/jobs"): {"jobs": []},
    }


def test_collect_runs(tmp_path: Path) -> None:
    gh, _, _ = github(tmp_path, runs_answers())
    attempts, pushes = m.collect_runs(gh, REPO, T0, T0 + timedelta(days=1), base="develop", light=frozenset({"check"}))
    assert [(a.head, a.kind) for a in attempts] == [(A, "stale"), (B, "flake"), (C, "real"), (E, "flake"), (E, "flake")]
    assert [a.created for a in attempts] == [T0 + timedelta(hours=hours) for hours in (1, 2, 3, 11, 12)]
    assert [(p.conclusion, p.workflow) for p in pushes] == [("failure", "check"), ("success", "check")]
    every, _ = m.collect_runs(gh, REPO, T0, T0 + timedelta(days=1), base="develop", light=frozenset())
    assert len(every) == 6
    trunk, _ = m.collect_runs(gh, REPO, T0, T0 + timedelta(days=1), base="trunk", light=frozenset({"check"}))
    assert [(a.head, a.kind) for a in trunk if a.head == D] == []


def test_run_attempts_default_attempt(tmp_path: Path) -> None:
    gh, _, _ = github(tmp_path, {})
    assert m.run_attempts(gh, REPO, {"id": 1, "conclusion": "success", "created_at": at(0)}) == [("success", T0, [])]


def test_classify() -> None:
    assert m.classify(True, T0, []) == "stale"
    assert m.classify(False, T0, [T0 - timedelta(hours=1)]) == "real"
    assert m.classify(False, T0, [T0 + timedelta(hours=1)]) == "flake"


# --- platform export ---


def export(tmp_path: Path, data: Any) -> Path:
    path = tmp_path / "platform.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


TASK_MODE, TASK_PLAIN, TASK_AUDIT = "task-mode", "task-plain", "task-audit"


def platform_data() -> dict[str, Any]:
    return {
        "links": {
            "links": [
                {"repo": "Example/Repo", "number": 7, "task_id": TASK_MODE},
                {"repo": REPO, "number": 8, "task_id": TASK_PLAIN},
                {"repo": REPO, "number": 9, "task_id": TASK_AUDIT},
                {"repo": REPO, "number": None, "task_id": "x"},
                {"repo": "", "number": 1, "task_id": "x"},
            ]
        },
        "modes": {TASK_MODE: ["coordinator", "test"], TASK_PLAIN: ["auto_merge"]},
        "audit": [
            {
                "action": "task.mode_driver",
                "task_id": TASK_AUDIT,
                "at": at(30),
                "details": {"mode": "coordinator", "step": "review_1"},
            },
            {
                "action": "task.mode_driver",
                "task_id": TASK_MODE,
                "created_at": at(1),
                "detail": {"mode": "coordinator", "step": "checks"},
            },
            {
                "action": "task.mode_driver",
                "task_id": TASK_PLAIN,
                "created": at(2),
                "data": {"mode": "test", "step": "x"},
            },
            {"action": "task.mode_driver", "at": at(2), "details": {"mode": "coordinator", "step": "orphan"}},
            {"action": "hub.carry_over", "task_id": TASK_MODE, "time": at(40)},
            {"action": "no.time", "task_id": TASK_MODE},
            "not a row",
        ],
        "operations": [
            {
                "type": "github.merge_base",
                "state": "failed",
                "error_code": "conflict",
                "task_id": TASK_MODE,
                "at": at(1),
            },
            {
                "type": "github.merge_base",
                "state": "failed",
                "error": {"code": "workspace_dirty"},
                "task_id": TASK_PLAIN,
                "at": at(30),
            },
            {"type": "github.merge_base", "state": "rejected", "error": "params_invalid", "at": at(31)},
            {"type": "github.merge_base", "state": "succeeded", "code": None, "task_id": TASK_PLAIN, "at": at(32)},
            {"type": "github.push", "state": "succeeded", "at": at(33)},
            7,
        ],
    }


def test_load_platform(tmp_path: Path) -> None:
    assert m.load_platform(None) == m.Platform()
    found = m.load_platform(export(tmp_path, platform_data()))
    assert found.present
    assert found.tasks == {f"{REPO}#7": TASK_MODE, f"{REPO}#8": TASK_PLAIN, f"{REPO}#9": TASK_AUDIT}
    assert found.coordinator == {TASK_MODE, TASK_AUDIT}
    assert len(found.audit) == 6
    assert len(found.operations) == 5
    plain = m.load_platform(export(tmp_path, {"links": [{"repo": REPO, "number": 1, "task_id": "t"}]}))
    assert plain.tasks == {f"{REPO}#1": "t"}
    assert m.load_platform(export(tmp_path, {})) == m.Platform(present=True)


def test_mode_of(tmp_path: Path) -> None:
    found = m.load_platform(export(tmp_path, platform_data()))
    assert m.mode_of(found, "EXAMPLE/repo#7") == "mode"
    assert m.mode_of(found, f"{REPO}#8") == "no_mode"
    assert m.mode_of(found, f"{REPO}#99") is None


def test_row_helpers() -> None:
    assert m.row_time({}) is None
    assert m.row_time({"at": 5, "time": at(0)}) == T0
    assert m.row_details({"details": "x"}) == {}
    assert m.error_code({}) == "none"
    assert m.error_code({"error": {"code": "c"}}) == "c"
    assert m.error_code({"error": "e"}) == "e"
    assert m.error_code({"code": "k"}) == "k"


# --- figures ---


def head(sha: str, *reviews: Any, **values: Any) -> Any:
    return m.Head(sha, list(reviews), **values)


def review(run_number: int, defects: int, hours: float, files: tuple[str, ...] = ()) -> Any:
    return m.Review(run_number, A, defects, T0 + timedelta(hours=hours), files)


def test_lead_time() -> None:
    reviewed = m.Pull(REPO, 1, T0, T0 + timedelta(hours=10), [head(A, review(1, 0, 4))])
    late = m.Pull(REPO, 2, T0, T0 + timedelta(hours=2), [head(A, review(1, 0, 5))])
    early = m.Pull(REPO, 3, T0, T0 + timedelta(hours=4), [head(A, review(1, 0, -1))])
    plain = m.Pull(REPO, 4, T0, None, [head(A)])
    assert m.lead_time([reviewed, late, early, plain]) == {
        "merged": 3,
        "median_hours": 4.0,
        "after_first_review_share": 0.625,
    }
    assert m.lead_time([plain]) == {"merged": 0, "median_hours": None, "after_first_review_share": None}
    instant = m.Pull(REPO, 5, T0, T0, [head(A)])
    assert m.lead_time([instant])["after_first_review_share"] is None


def test_unchanged_own_diff_and_base_merges() -> None:
    heads = [
        head(A, tree="t1", patch_id="p1"),
        head(B, review(1, 1, 1), tree="t1", patch_id="p1", contains_merge=True),
        head(C, review(1, 0, 2), tree="t2", patch_id="p1", contains_merge=False),
        head(D, tree="t3", patch_id="p9"),
        head("e" * 40, tree=None, patch_id=None, contains_merge=True),
        head("f" * 40, review(1, 2, 3), tree=None, patch_id=None),
    ]
    pulls = [m.Pull(REPO, 1, T0, None, heads)]
    assert m.unchanged_own_diff(pulls) == {
        "later_heads": 5,
        "same_tree": 1,
        "same_patch_id": 1,
        "unchanged_share": 0.4,
        "unchanged_with_findings": 1,
    }
    assert m.base_merges(pulls) == {"later_heads_known": 3, "with_base_merge": 2, "share": 0.6667}
    assert m.unchanged_own_diff([])["unchanged_share"] is None


def test_interdiffs() -> None:
    heads = [
        head(A, own_lines=100),
        head(
            B,
            review(2, 2, 1, ("src/a.py", "src/z.py")),
            review(1, 0, 1),
            own_lines=200,
            interdiff_lines=10,
            interdiff_files=("src/a.py",),
        ),
        head(C, review(2, 1, 2, ("src/q.py",)), own_lines=None, interdiff_lines=30, interdiff_files=None),
        head(D, review(2, 1, 3, ("src/q.py",))),
    ]
    found = m.interdiffs([m.Pull(REPO, 1, T0, None, heads)])
    assert found == {
        "later_heads": 2,
        "median_interdiff_lines": 20.0,
        "median_own_diff_lines": 200.0,
        "ratio_of_medians": 0.1,
        "review2_blocking_defects": 3,
        "review2_named_files": 3,
        "review2_named_files_outside_interdiff": 2,
    }
    assert m.interdiffs([])["ratio_of_medians"] is None
    zero = [head(A), head(B, own_lines=0, interdiff_lines=0)]
    assert m.interdiffs([m.Pull(REPO, 1, T0, None, zero)])["ratio_of_medians"] is None


def attempt(sha: str, kind: str, hours: float = 1) -> Any:
    return m.Attempt(REPO, "check", sha, T0 + timedelta(hours=hours), kind)


def test_light_failures_and_red_after_review1() -> None:
    attempts = [attempt(A, "stale"), attempt(B, "real"), attempt(B, "flake"), attempt(C, "real")]
    assert m.light_failures(attempts) == {
        "failed": 4,
        "stale": 1,
        "flake": 1,
        "real": 2,
        "stale_share": 0.25,
        "flake_share": 0.25,
        "real_share": 0.5,
    }
    assert m.light_failures([])["real_share"] is None
    later = [attempt(B, "real", 3), attempt(B, "flake", 2), attempt(B, "real", 1.5), attempt(A, "real", 5)]
    heads = [head(A, review(1, 1, 1)), head(B, review(1, 0, 4), review(1, 0, 2)), head(C, review(2, 0, 3))]
    # on B the clean Review 1 came at 2 h: the attempt that started at 1.5 h was red before it
    assert m.red_after_review1([m.Pull(REPO, 1, T0, None, heads)], [*attempts, *later]) == {"rounds": 2, "real": 1}


def test_guard() -> None:
    pulls = [
        m.Pull(REPO, 1, T0, T0, [head(A, review(2, 1, 1)), head(B, review(2, 0, 2), review(2, 1, 3))]),
        m.Pull(REPO, 2, T0, T0, [head(A, review(2, 0, 1))]),
        m.Pull(REPO, 3, T0, T0, [head(A, review(1, 0, 1))]),
        m.Pull(REPO, 4, T0, None, [head(A, review(2, 1, 1))]),
    ]
    assert m.guard(pulls) == {"merged_with_review2": 2, "review2_defects": 1, "rate": 0.5}


def test_merge_queue() -> None:
    def push(hours: float, conclusion: str, workflow: str = "check") -> Any:
        return m.PushRun(REPO, workflow, T0 + timedelta(hours=hours), conclusion)

    pushes = [
        push(3, "success"),
        push(1, "failure"),
        push(2, "timed_out"),
        push(4, "failure"),
        push(4.5, "cancelled"),  # replaced by the next run: no result, the repair at 5 h still counts
        push(4.7, "skipped"),
        push(5, "success"),
        push(5, "success", "x"),
        push(6, "startup_failure", "x"),
        push(7, "neutral", "x"),
    ]
    pulls = [m.Pull(REPO, 1, T0, T0, [head(A)]), m.Pull(REPO, 2, T0, None, [head(A)])]
    assert m.merge_queue(pulls, pushes) == {
        "base_red_push_runs": 4,
        "base_repairs": 2,
        "merged": 1,
        "repair_share": 2.0,
    }
    assert m.merge_queue([], [])["repair_share"] is None


def test_platform_figures(tmp_path: Path) -> None:
    found = m.load_platform(export(tmp_path, platform_data()))
    assert m.merge_base_operations(found.operations) == {
        "operations": 4,
        "by_state_and_code": {
            "failed:conflict": 1,
            "failed:workspace_dirty": 1,
            "rejected:params_invalid": 1,
            "succeeded:none": 1,
        },
    }
    assert m.audit_steps(found.audit, {"item2_carry_over": "hub.carry_over", "item1": "none.yet"}) == {
        "mode_driver_steps": {"checks": 1, "orphan": 1, "review_1": 1},
        "mode_driver_reasons": {},
        "hooks": {"item1": 0, "item2_carry_over": 1},
    }
    reasons = [
        {"action": "task.mode_driver", "details": {"mode": "coordinator", "step": "start", "reason": "not_read_yet"}},
        {"action": "task.mode_driver", "details": {"mode": "coordinator", "step": "start", "reason": "read_failed"}},
        {"action": "task.mode_driver", "details": {"mode": "coordinator", "step": "start", "reason": "not_read_yet"}},
        {"action": "task.mode_driver", "details": {"mode": "coordinator", "step": "observe"}},
    ]
    entered = [  # the hub writes the entry into `checks` and the reason of its wait as two rows (ADR-1417 addendum)
        {"action": "task.mode_driver", "details": {"mode": "coordinator", "step": "checks"}},
        {
            "action": "task.mode_driver",
            "details": {"mode": "coordinator", "step": "checks", "reason": "checks_pending"},
        },
    ]
    assert m.audit_steps(entered, {})["mode_driver_steps"] == {"checks": 1}  # the entry still counts as the step
    assert m.audit_steps(reasons, {}) == {  # a reason of `start` is no step of its own (ADR-1417 section 2)
        "mode_driver_steps": {"observe": 1},
        "mode_driver_reasons": {"not_read_yet": 2, "read_failed": 1},
        "hooks": {},
    }


# --- groups, the table and the command ---


def sample(tmp_path: Path, platform: bool = True) -> Any:
    pulls = [
        m.Pull(REPO, 7, T0, T0 + timedelta(hours=3), [head(A, review(1, 0, 1)), head(B, review(2, 0, 2))]),
        m.Pull(REPO, 8, T0 + timedelta(hours=30), None, [head(C, review(1, 0, 31))]),
        m.Pull(REPO, 50, T0, None, [head(D)]),
    ]
    attempts = [attempt(A, "real", 2), attempt(C, "stale", 32), attempt("e" * 40, "real", 33)]
    pushes = [m.PushRun(REPO, "check", T0, "failure"), m.PushRun(REPO, "check", T0 + timedelta(hours=30), "success")]
    found = m.load_platform(export(tmp_path, platform_data())) if platform else m.Platform()
    return m.Data(pulls, attempts, pushes, found)


def test_measure_with_the_split(tmp_path: Path) -> None:
    result = m.measure(sample(tmp_path), T0 + timedelta(hours=24), {"item2": "hub.carry_over"})
    assert list(result) == ["all", "before", "after", "mode", "no_mode", "after_mode", "after_no_mode"]
    assert result["all"]["lead_time"]["merged"] == 1
    assert result["before"]["light_failures"]["failed"] == 1
    assert result["after"]["light_failures"]["failed"] == 2
    assert result["mode"]["light_failures"]["failed"] == 1
    assert result["no_mode"]["light_failures"]["failed"] == 1
    assert "merge_queue" not in result["mode"]
    assert result["after"]["merge_queue"]["base_repairs"] == 0
    assert result["all"]["merge_queue"]["base_repairs"] == 1
    assert result["mode"]["merge_base_operations"]["operations"] == 1
    assert result["no_mode"]["merge_base_operations"]["operations"] == 2
    assert result["after_mode"]["coordinator_records"] == {
        "mode_driver_steps": {"review_1": 1},
        "mode_driver_reasons": {},
        "hooks": {"item2": 1},
    }
    assert result["all"]["coordinator_records"]["mode_driver_steps"] == {"checks": 1, "orphan": 1, "review_1": 1}
    text = m.table(result)
    assert text.splitlines()[0].split() == ["figure", *result]
    assert any(line.startswith("merge_queue.base_repairs") and line.split()[4] == "-" for line in text.splitlines())


def test_measure_without_platform(tmp_path: Path) -> None:
    result = m.measure(sample(tmp_path, platform=False), T0 + timedelta(hours=24), {})
    assert list(result) == ["all", "before", "after"]
    assert "merge_base_operations" not in result["all"]


def test_hook_actions() -> None:
    assert m.hook_actions(["a=b.c", "d=e"]) == {"a": "b.c", "d": "e"}
    for bad in ("nothing", "=x", "x="):
        with pytest.raises(SystemExit, match="NAME=ACTION"):
            m.hook_actions([bad])


def command_answers() -> dict[str, Any]:
    listing = [{**PR, "created_at": at(1)}, {**PR, "number": 6, "created_at": at(0.5)}]
    answers = {
        page(f"/repos/{REPO}/pulls", state="all", sort="created", direction="desc"): listing,
        **pull_answers(),
        **runs_answers(),
    }
    return answers


def test_main_writes_json_and_the_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    gh, _, _ = github(tmp_path, command_answers())
    out = tmp_path / "out.json"
    argv = [
        "--since",
        "2026-12-01",
        "--until",
        "2026-12-02",
        "--repo",
        REPO,
        "--max-pulls",
        "1",
        "--light-workflow",
        "check",
        "--platform",
        str(export(tmp_path, platform_data())),
        "--out",
        str(out),
        "--hook-action",
        "item2=hub.carry_over",
    ]
    assert m.main(argv, gh) == 0
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["period"] == {"since": at(0), "until": at(24), "cut": at(12)}
    assert document["pull_requests"] == 1
    assert document["split"] == m.SPLIT_SOURCE
    assert document["groups"]["mode"]["lead_time"]["merged"] == 1
    assert document["groups"]["all"]["light_failures"]["failed"] == 5
    assert "figure" in capsys.readouterr().err


def test_main_prints_json_without_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    gh, _, _ = github(tmp_path, command_answers())
    argv = [
        "--since",
        "2026-12-01",
        "--until",
        "2026-12-02",
        "--cut",
        "2026-12-01T06:00:00Z",
        "--repo",
        REPO,
        "--no-runs",
        "--max-pulls",
        "1",
    ]
    assert m.main(argv, gh) == 0
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["pull_requests"] == 1
    assert document["split"] is None
    assert document["repos"] == [REPO]


def test_main_stops_at_the_rate_limit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    listing = page(f"/repos/{REPO}/pulls", state="all", sort="created", direction="desc")
    gh, _, _ = github(tmp_path, {listing: http_error(429, {"Retry-After": "99999"})})
    assert m.main(["--since", "2026-12-01", "--until", "2026-12-02", "--repo", REPO], gh) == 2
    assert "start again with the same arguments" in capsys.readouterr().err


def test_main_stops_at_too_many_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    listing = page(f"/repos/{REPO}/pulls", state="all", sort="created", direction="desc")
    window = page(RUNS, created=f"{at(0)}..{at(0)}")
    gh, _, _ = github(tmp_path, {listing: [], window: {"total_count": 5000}})
    argv = ["--since", "2026-12-01T00:00:00Z", "--until", "2026-12-01T00:00:01Z", "--repo", REPO]
    assert m.main(argv, gh) == 2
    assert "measure without the runs (--no-runs)" in capsys.readouterr().err


def test_main_default_repos_and_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Any] = []

    def collect(gh: Any, args: Any, since: datetime, until: datetime) -> Any:
        made.append((gh, args.repo))
        return [], [], []

    monkeypatch.setattr(m, "collect", collect)
    monkeypatch.setenv("GITHUB_TOKEN", "")
    out = tmp_path / "o.json"
    assert (
        m.main(["--since", "2026-12-01", "--until", "2026-12-02", "--cache", str(tmp_path / "c"), "--out", str(out)])
        == 0
    )
    assert made[0][0].token is None
    assert made[0][0].cache == tmp_path / "c"
    assert json.loads(out.read_text(encoding="utf-8"))["repos"] == list(m.DEFAULT_REPOS)


def test_runs_as_a_script(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["measure_pr_process.py", "--help"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(ROOT / "scripts" / "measure_pr_process.py"), run_name="__main__")
    assert stopped.value.code == 0
    assert "--platform" in capsys.readouterr().out


def test_collect_default_repos(tmp_path: Path) -> None:
    answers: dict[str, Any] = {
        page(f"/repos/{name}/pulls", state="all", sort="created", direction="desc"): [] for name in m.DEFAULT_REPOS
    }
    gh, _, _ = github(tmp_path, answers)
    args = m.arguments(["--since", "2026-12-01", "--until", "2026-12-02", "--no-runs"])
    assert m.collect(gh, args, T0, T0 + timedelta(days=1)) == ([], [], [])
