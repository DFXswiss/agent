"""Pure git_act runner fakes. No Store / Postgres."""

from __future__ import annotations

import json
import time
from collections.abc import Collection
from datetime import datetime

import pytest

from agent_cli import git_act
from agent_cli.git_act import GitActError, measure_mergeable, push_branch
from agent_cli.runtime import Completed

pytestmark = pytest.mark.no_pg


@pytest.fixture(autouse=True)
def _no_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks the hub of the computer it runs on."""
    monkeypatch.setattr(git_act, "known_displays", lambda *_asked: git_act.Known())


CWD = "/tmp/repo"
SHA = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
ORIGIN = "https://github.com/owner/repo.git"
REPO = "owner/repo"
BRANCH = "feat-x"
VIEW_FIELDS = "mergeable,state,url,number,headRefOid,statusCheckRollup"
FORCE_FLAGS = ("--force", "--force-with-lease", "-f")
PUSH_ARGV = ["git", "-C", CWD, "push", "--", "origin", "HEAD:refs/heads/feat-x"]


def _config(argv: list[str]) -> Completed | None:
    if "config" not in argv or "--get" not in argv:
        return None
    key = argv[-1]
    if key == "branch.feat-x.remote":
        return Completed(0, "origin\n", "")
    if key == "branch.feat-x.merge":
        return Completed(0, "refs/heads/feat-x\n", "")
    return Completed(1, "", "")


def _apply_rules(url: str, rules: list[tuple[str, str]]) -> str:
    best: tuple[str, str] | None = None
    for base, old in rules:
        if url.startswith(old) and (best is None or len(old) > len(best[1])):
            best = (base, old)
    if best is None:
        return url
    return best[0] + url[len(best[1]) :]


def _origin_resolution(
    argv: list[str],
    *,
    url: str = ORIGIN,
    instead_of: list[tuple[str, str]] | None = None,
    push_instead_of: list[tuple[str, str]] | None = None,
) -> Completed | None:
    """Simulate git remote get-url (rewrites already applied, as real Git does)."""
    if argv[:3] != ["git", "-C", CWD]:
        return None
    if argv == ["git", "-C", CWD, "rev-parse", "--abbrev-ref", "HEAD"]:
        return Completed(0, BRANCH + "\n", "")
    if "remote" in argv and "get-url" in argv:
        effective = url
        effective = _apply_rules(effective, instead_of or [])
        if "--push" in argv:
            effective = _apply_rules(effective, push_instead_of or [])
        return Completed(0, effective + "\n", "")
    return None


def _assert_git_c(argv: list[str]) -> None:
    assert argv[:3] == ["git", "-C", CWD]
    for flag in FORCE_FLAGS:
        assert flag not in argv


def _mergeable_view_argv(selector: str = BRANCH, repo: str = REPO) -> list[str]:
    return ["gh", "pr", "view", selector, "--repo", repo]


def test_push_ahead_one_pushes_without_force() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        calls.append(list(argv))
        _assert_git_c(argv)
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, "", "")
        if "@{upstream}" in argv and "rev-list" not in argv:
            return Completed(0, "origin/feat-x\n", "")
        cfg = _config(argv)
        if cfg is not None:
            return cfg
        if "fetch" in argv:
            assert argv == ["git", "-C", CWD, "fetch", "--", "origin"]
            return Completed(0, "", "")
        if "rev-list" in argv:
            return Completed(0, "0\t1\n", "")
        if argv == PUSH_ARGV:
            return Completed(0, "", "")
        if argv == ["git", "-C", CWD, "rev-parse", "HEAD"]:
            return Completed(0, SHA + "\n", "")
        raise AssertionError(f"unexpected argv: {argv}")

    got = push_branch(cwd=CWD, runner=runner)
    assert got == SHA
    assert ["git", "-C", CWD, "fetch", "--", "origin"] in calls
    assert PUSH_ARGV in calls
    fetch_at = calls.index(["git", "-C", CWD, "fetch", "--", "origin"])
    push_at = calls.index(PUSH_ARGV)
    assert fetch_at < push_at
    for argv in calls:
        for flag in FORCE_FLAGS:
            assert flag not in argv


def test_push_ahead_zero_skips_push() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        calls.append(list(argv))
        _assert_git_c(argv)
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, "", "")
        if "@{upstream}" in argv and "rev-list" not in argv:
            return Completed(0, "origin/feat-x\n", "")
        cfg = _config(argv)
        if cfg is not None:
            return cfg
        if "fetch" in argv:
            return Completed(0, "", "")
        if "rev-list" in argv:
            return Completed(0, "0 0\n", "")
        if "push" in argv:
            raise AssertionError("must not push when ahead==0")
        if argv == ["git", "-C", CWD, "rev-parse", "HEAD"]:
            return Completed(0, "abc1234\n", "")
        raise AssertionError(f"unexpected argv: {argv}")

    assert push_branch(cwd=CWD, runner=runner) == "abc1234"
    assert not any("push" in a for a in calls)


def test_push_protected_branch_develop() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        calls.append(list(argv))
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "develop\n", "")
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError):
        push_branch(cwd=CWD, runner=runner)
    assert not any("push" in a for a in calls)


def test_push_dirty_porcelain() -> None:
    def runner(argv: list[str]) -> Completed:
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, " M file.py\n", "")
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="uncommitted changes"):
        push_branch(cwd=CWD, runner=runner)


def test_push_no_upstream() -> None:
    def runner(argv: list[str]) -> Completed:
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, "", "")
        if "@{upstream}" in argv:
            return Completed(1, "", "no upstream configured")
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="no upstream"):
        push_branch(cwd=CWD, runner=runner)


def test_push_behind_errors_no_push() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        calls.append(list(argv))
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, "", "")
        if "@{upstream}" in argv and "rev-list" not in argv:
            return Completed(0, "origin/feat-x\n", "")
        cfg = _config(argv)
        if cfg is not None:
            return cfg
        if "fetch" in argv:
            return Completed(0, "", "")
        if "rev-list" in argv:
            return Completed(0, "1\t0\n", "")
        if "push" in argv:
            raise AssertionError("must not push when behind")
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="branch is behind upstream"):
        push_branch(cwd=CWD, runner=runner)
    assert not any("push" in a for a in calls)


def test_push_upstream_origin_develop_refused() -> None:
    def runner(argv: list[str]) -> Completed:
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, "", "")
        if "@{upstream}" in argv and "rev-list" not in argv:
            return Completed(0, "origin/develop\n", "")
        if "config" in argv and "--get" in argv:
            key = argv[-1]
            if key == "branch.feat-x.remote":
                return Completed(0, "origin\n", "")
            if key == "branch.feat-x.merge":
                return Completed(0, "refs/heads/develop\n", "")
            return Completed(1, "", "")
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="protected branch"):
        push_branch(cwd=CWD, runner=runner)


def test_push_upstream_feat_main_not_protected() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        calls.append(list(argv))
        if "rev-parse" in argv and "--abbrev-ref" in argv and "HEAD" in argv:
            return Completed(0, "feat-x\n", "")
        if "--porcelain" in argv:
            return Completed(0, "", "")
        if "@{upstream}" in argv and "rev-list" not in argv:
            return Completed(0, "origin/feat/main\n", "")
        if "config" in argv and "--get" in argv:
            key = argv[-1]
            if key == "branch.feat-x.remote":
                return Completed(0, "origin\n", "")
            if key == "branch.feat-x.merge":
                return Completed(0, "refs/heads/feat/main\n", "")
            return Completed(1, "", "")
        if "fetch" in argv:
            return Completed(0, "", "")
        if "rev-list" in argv:
            return Completed(0, "0 0\n", "")
        if argv[-1] == "HEAD":
            return Completed(0, SHA + "\n", "")
        raise AssertionError(f"unexpected argv: {argv}")

    assert push_branch(cwd=CWD, runner=runner) == SHA
    assert not any(len(a) > 3 and a[3] == "push" for a in calls)


def test_mergeable_open_empty_checks() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            assert argv[argv.index("--repo") + 1] == REPO
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/1",
                        "number": 1,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        if argv[:4] == ["gh", "pr", "checks", "1"] and "--repo" in argv:
            assert argv[argv.index("--repo") + 1] == REPO
            return Completed(0, "[]", "")
        raise AssertionError(f"unexpected argv: {argv}")

    evidence = measure_mergeable(cwd=CWD, runner=runner)
    assert "mergeable" in evidence
    assert "checks=ok" in evidence
    assert "number=1" in evidence


def test_mergeable_all_success() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "open",
                        "url": "https://example.invalid/p/2",
                        "number": 2,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        if "checks" in argv:
            assert "--repo" in argv and argv[argv.index("--repo") + 1] == REPO
            return Completed(
                0,
                json.dumps(
                    [
                        {"name": "ci", "state": "SUCCESS"},
                        {"name": "lint", "state": "SUCCESS"},
                    ]
                ),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    evidence = measure_mergeable(cwd=CWD, runner=runner)
    assert "checks=ok" in evidence


def test_mergeable_conflicting() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "CONFLICTING",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/3",
                        "number": 3,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="CONFLICTING"):
        measure_mergeable(cwd=CWD, runner=runner)


def test_mergeable_check_failure() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/4",
                        "number": 4,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        if "checks" in argv:
            return Completed(
                0,
                json.dumps([{"name": "ci", "state": "FAILURE"}]),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="check ci is FAILURE"):
        measure_mergeable(cwd=CWD, runner=runner)


def test_mergeable_check_pending() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/5",
                        "number": 5,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        if "checks" in argv:
            return Completed(
                0,
                json.dumps([{"name": "ci", "state": "PENDING"}]),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="check ci is PENDING"):
        measure_mergeable(cwd=CWD, runner=runner)


def test_mergeable_check_skipped() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/6",
                        "number": 6,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        if "checks" in argv:
            return Completed(
                0,
                json.dumps([{"name": "ci", "state": "SKIPPED"}]),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="check ci is SKIPPED"):
        measure_mergeable(cwd=CWD, runner=runner)


def test_mergeable_head_mismatch() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/8",
                        "number": 8,
                        "headRefOid": SHA,
                        "statusCheckRollup": [],
                    }
                ),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="does not match"):
        measure_mergeable(cwd=CWD, runner=runner, expected_head="bbbbbbb")


def test_mergeable_missing_number() -> None:
    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv == [*_mergeable_view_argv(), "--json", VIEW_FIELDS]:
            return Completed(
                0,
                json.dumps(
                    {
                        "mergeable": "MERGEABLE",
                        "state": "OPEN",
                        "url": "https://example.invalid/p/7",
                    }
                ),
                "",
            )
        raise AssertionError(f"unexpected argv: {argv}")

    with pytest.raises(GitActError, match="missing number"):
        measure_mergeable(cwd=CWD, runner=runner)


def test_mergeable_rejects_credential_origin_without_leaking() -> None:
    secret = "super-secret-token"

    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(
            argv, url=f"https://x-access-token:{secret}@github.com/owner/repo.git"
        )
        if origin is not None:
            return origin
        raise AssertionError("gh must not run when origin is unsafe")

    with pytest.raises(GitActError, match="must not contain credentials") as excinfo:
        measure_mergeable(cwd=CWD, runner=runner)
    assert secret not in str(excinfo.value)


def test_mergeable_passes_explicit_repo_and_branch_for_container_context() -> None:
    """Regression: gh must receive --repo and a PR selector so docker-exec needs no cwd."""
    gh_calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        origin = _origin_resolution(argv)
        if origin is not None:
            return origin
        if argv[0] == "gh":
            gh_calls.append(list(argv))
            if "view" in argv:
                assert argv[1:4] == ["pr", "view", BRANCH]
                assert "--repo" in argv and argv[argv.index("--repo") + 1] == REPO
                return Completed(
                    0,
                    json.dumps(
                        {
                            "mergeable": "MERGEABLE",
                            "state": "OPEN",
                            "url": "https://example.invalid/p/9",
                            "number": 9,
                            "headRefOid": SHA,
                            "statusCheckRollup": [],
                        }
                    ),
                    "",
                )
            if "checks" in argv:
                assert "--repo" in argv and argv[argv.index("--repo") + 1] == REPO
                return Completed(0, "[]", "")
        raise AssertionError(f"unexpected argv: {argv}")

    evidence = measure_mergeable(cwd=CWD, runner=runner)
    assert "number=9" in evidence
    assert gh_calls
    for call in gh_calls:
        assert "--repo" in call
        assert call[call.index("--repo") + 1] == REPO
        assert "-C" not in call
        assert "--workdir" not in call


def test_mergeable_uses_explicit_task_pr_without_git() -> None:
    """Known task PR target (fork upstream) must not consult origin or cwd."""
    fork_target = "upstream/product"
    gh_calls: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        if argv and argv[0] == "git":
            raise AssertionError("explicit repo+number must not call git")
        if argv[0] == "gh":
            gh_calls.append(list(argv))
            if "view" in argv:
                assert argv[:6] == ["gh", "pr", "view", "42", "--repo", fork_target]
                return Completed(
                    0,
                    json.dumps(
                        {
                            "mergeable": "MERGEABLE",
                            "state": "OPEN",
                            "url": "https://example.invalid/p/42",
                            "number": 42,
                            "headRefOid": SHA,
                            "statusCheckRollup": [],
                        }
                    ),
                    "",
                )
            if "checks" in argv:
                assert argv[:4] == ["gh", "pr", "checks", "42"]
                assert argv[argv.index("--repo") + 1] == fork_target
                return Completed(0, "[]", "")
        raise AssertionError(f"unexpected argv: {argv}")

    evidence = measure_mergeable(
        cwd="/nonexistent/executor/cwd",
        runner=runner,
        repo=fork_target,
        number=42,
    )
    assert "number=42" in evidence
    assert gh_calls
    for call in gh_calls:
        assert call[call.index("--repo") + 1] == fork_target


RUN_URL = "https://github.com/owner/repo/actions/runs/901"
AT, LATER, UNSET = "2026-12-29T15:00:00Z", "2026-12-29T15:04:00Z", "0001-01-01T00:00:00Z"
SHOWN = {"name": "due tests", "state": "IN_PROGRESS", "workflow": "", "link": RUN_URL, "at": AT}
LIGHT = {**SHOWN, "name": "agent/light-checks", "state": "QUEUED", "link": "https://agent.example/pulls/9"}
PASSED = {"name": "test", "state": "SUCCESS", "workflow": "ci", "link": RUN_URL + "/job/1", "at": AT}


def _state(entry: dict) -> dict:
    """The state of an entry as ``gh`` gives it in the rollup; a check run that goes has no end."""
    ended = entry["state"] in {"SUCCESS", "FAILURE", "SKIPPED", "NEUTRAL", "CANCELLED"}
    return {
        "status": "COMPLETED" if ended else entry["state"],
        "conclusion": entry["state"] if ended else "",
        "startedAt": "2026-12-29T14:59:00Z" if ended else entry["at"],
        "completedAt": entry["at"] if ended else UNSET,
    }


def _gh_checks(entries: list[dict]) -> list[dict]:
    """What ``gh pr checks`` lists of ``entries``, oldest first: of a name, workflow and event only the newest one.
    It gives no time of a commit status."""
    newest = {(entry["name"], entry["workflow"], entry.get("event", "")): entry for entry in entries}
    return [
        {key: entry[key] for key in ("name", "state", "workflow", "link")}
        | {key: UNSET if entry.get("status") else _state(entry)[key] for key in ("startedAt", "completedAt")}
        for entry in newest.values()
    ]


def _gh_rollup(entries: list[dict]) -> list[dict]:
    """What ``gh pr view --json statusCheckRollup`` lists of them: every entry."""
    return [
        {
            "__typename": "StatusContext",
            "context": entry["name"],
            "state": entry["state"],
            "targetUrl": entry["link"],
            "startedAt": entry["at"],
        }
        if entry.get("status")
        else {
            "__typename": "CheckRun",
            "name": entry["name"],
            "workflowName": entry["workflow"],
            "detailsUrl": entry["link"],
            **_state(entry),
        }
        for entry in entries
    ]


def _shows(*entries: dict) -> frozenset:
    """The displays the hub knows: check runs of these entries' names, states and times."""
    return frozenset(
        ("check_run", entry["name"], *(_state(entry)[key].lower() for key in ("status", "conclusion")),
         datetime.fromisoformat(entry["at"]))
        for entry in entries
    )


def _measure(
    monkeypatch: pytest.MonkeyPatch, checks: list[dict], displays: Collection, unknown: str = ""
) -> tuple[str, int]:
    """The evidence, or the error, and how often the hub was asked for its displays."""
    asked: list[tuple[str, int, str]] = []
    reads: list[str] = []

    def known(repo: str, number: int, head: str, started: tuple[float, float]) -> git_act.Known:
        assert 0 <= time.monotonic() - started[0] < 60 and 0 <= time.time() - started[1] < 60
        asked.append((repo, number, head))
        return git_act.Known(displays, unknown=unknown)

    def runner(argv: list[str]) -> Completed:
        reads.append(" ".join(argv[:3]))
        if argv[:3] == ["gh", "pr", "checks"]:
            assert argv[-1] == "name,state,workflow,link,startedAt,completedAt"
            return Completed(0, json.dumps(_gh_checks(checks)), "")
        assert argv[-1] == VIEW_FIELDS
        view = {"mergeable": "MERGEABLE", "state": "OPEN", "number": 9, "headRefOid": SHA}
        return Completed(0, json.dumps(view | {"statusCheckRollup": _gh_rollup(checks)}), "")

    monkeypatch.setattr(git_act, "known_displays", known)
    try:
        found = measure_mergeable(cwd=CWD, runner=runner, repo=REPO, number=9)
    except GitActError as error:
        found = str(error)
    assert reads == ["gh pr view", "gh pr checks"]  # and no other read of GitHub (E-93)
    assert set(asked) <= {(REPO, 9, SHA)}
    return found, len(asked)


def test_the_hub_s_displays_are_no_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shown run and the state of the light checks repeat what other checks say (ADR-3794 point 4)."""
    ended = {**SHOWN, "state": "FAILURE", "at": LATER}
    for shown in (SHOWN, ended):
        assert _measure(monkeypatch, [PASSED, shown, LIGHT], _shows(shown, LIGHT)) == ("mergeable number=9 checks=ok", 1)
    assert _measure(monkeypatch, [PASSED], {}) == ("mergeable number=9 checks=ok", 0)


@pytest.mark.parametrize(
    ("check", "known"),
    [
        # a failed check of another App with a link to a run and no workflow: the hub does not name it
        ({**SHOWN, "name": "scan", "state": "FAILURE"}, _shows(SHOWN)),
        ({**LIGHT, "state": "FAILURE"}, {}),
        # a job of a workflow is no display, whatever the hub names
        ({**SHOWN, "workflow": "due-tests"}, _shows(SHOWN)),
        # the hub knows a display of this name from another time
        ({**SHOWN, "at": LATER}, _shows(SHOWN)),
    ],
)
def test_a_check_that_only_looks_like_a_display_still_counts(
    monkeypatch: pytest.MonkeyPatch, check: dict, known: Collection
) -> None:
    found, _asked = _measure(monkeypatch, [PASSED, check], known)
    assert found == f"check {check['name']} is {check['state']}"


def test_one_more_entry_of_a_display_s_name_is_a_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: ``gh pr checks`` lists only the newer one, so the second entry never showed."""
    failed = {**SHOWN, "state": "FAILURE", "at": LATER}
    assert len(_gh_checks([SHOWN, failed])) == 1
    # GitHub lists of the hub's App only the newest entry of a name, so one of two is a check, whatever the hub names
    for known in (_shows(SHOWN), _shows(failed), _shows(SHOWN, failed)):
        assert _measure(monkeypatch, [SHOWN, failed], known)[0] == "check due tests is IN_PROGRESS"
        assert _measure(monkeypatch, [failed, SHOWN], known)[0] == "check due tests is FAILURE"


def test_a_red_status_whose_delivery_is_late_never_hides_behind_displays(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub knows two displays of the name, GitHub lists the newer one and a red status the hub has not read yet.
    Red before: two entries and two known displays."""
    known = _shows(SHOWN, {**SHOWN, "at": LATER})
    shown, status = {**SHOWN, "at": LATER}, {**SHOWN, "state": "FAILURE", "status": True}
    assert _measure(monkeypatch, [PASSED, shown], known) == ("mergeable number=9 checks=ok", 1)
    assert _measure(monkeypatch, [PASSED, shown, status], known)[0] == "check due tests is FAILURE"


@pytest.mark.parametrize("newest", ["the display", "the check"])
def test_a_red_check_never_takes_the_place_of_a_passed_display(monkeypatch: pytest.MonkeyPatch, newest: str) -> None:
    """A red check of another App has the kind, the name and the end of a passed display, and the hub has not read it
    yet."""
    shown, red = {**SHOWN, "state": "SUCCESS"}, {**SHOWN, "state": "FAILURE", "link": "https://scan.example/1"}
    both = [red, shown] if newest == "the display" else [shown, red]
    assert _measure(monkeypatch, [PASSED, *both], _shows(shown)) == ("check due tests is FAILURE", 1)
    assert _measure(monkeypatch, [PASSED, *both], _shows(shown, red)) == ("check due tests is FAILURE", 1)
    # what passed asks the hub nothing (E-93)
    assert _measure(monkeypatch, [PASSED, shown], _shows(shown)) == ("mergeable number=9 checks=ok", 0)


def test_an_entry_that_came_after_the_rollup_is_a_check() -> None:
    """``gh pr checks`` is read last: what it alone has, no kind and no time prove a display."""

    def runner(argv: list[str]) -> Completed:
        rollup = _gh_rollup([PASSED])
        view = {"mergeable": "MERGEABLE", "state": "OPEN", "number": 9, "headRefOid": SHA, "statusCheckRollup": rollup}
        late = {**SHOWN, "state": "FAILURE"}
        return Completed(0, json.dumps(_gh_checks([PASSED, late]) if "checks" in argv else view), "")

    with pytest.raises(GitActError, match="check due tests is FAILURE"):
        measure_mergeable(cwd=CWD, runner=runner, repo=REPO, number=9)


def test_a_job_of_the_head_the_later_list_does_not_have_is_no_pass() -> None:
    """The branch moved between the two reads: the later list has nothing of the red job of the head it is asked about."""

    def runner(argv: list[str]) -> Completed:
        rollup = _gh_rollup([PASSED, {**PASSED, "name": "lint", "state": "FAILURE"}])
        view = {"mergeable": "MERGEABLE", "state": "OPEN", "number": 9, "headRefOid": SHA, "statusCheckRollup": rollup}
        return Completed(0, json.dumps(_gh_checks([PASSED]) if "checks" in argv else view), "")

    with pytest.raises(GitActError, match="check lint is missing in gh pr checks"):
        measure_mergeable(cwd=CWD, runner=runner, repo=REPO, number=9)


def _two_reads(rollup: list[dict], listed: list[dict]) -> str:
    """What the step says when ``gh pr checks`` lists ``listed`` after the rollup of the head."""

    def runner(argv: list[str]) -> Completed:
        view = {"mergeable": "MERGEABLE", "state": "OPEN", "number": 9, "headRefOid": SHA}
        return Completed(0, json.dumps(listed if "checks" in argv else view | {"statusCheckRollup": rollup}), "")

    try:
        return measure_mergeable(cwd=CWD, runner=runner, repo=REPO, number=9)
    except GitActError as error:
        return str(error)


def _job(start: str, state: str = "SUCCESS", event: str = "pull_request", name: str = "test", run: int = 1) -> dict:
    """A job of a workflow by its start (hours and minutes, empty: none yet), as both lists know it."""
    link = f"https://github.com/owner/repo/actions/runs/{run}/job/{run}"
    return {"name": name, "state": state, "event": event, "link": link,
            "startedAt": f"2026-12-29T{start}:00Z" if start else UNSET}


def _rollup_of(jobs: list[dict]) -> list[dict]:
    done = {"SUCCESS", "FAILURE", "CANCELLED", "SKIPPED"}
    return [
        {"__typename": "CheckRun", "name": job["name"], "workflowName": "ci", "detailsUrl": job["link"],
         "status": "COMPLETED" if job["state"] in done else job["state"],
         "conclusion": job["state"] if job["state"] in done else "",
         "startedAt": job["startedAt"], "completedAt": "2026-12-29T20:00:00Z" if job["state"] in done else UNSET}
        for job in jobs
    ]


def _listed_of(jobs: list[dict]) -> list[dict]:
    """As ``gh pr checks`` does it: the newest start first, and of a name, workflow and event only the first."""
    kept: dict[tuple[str, str], dict] = {}
    for job in sorted(jobs, key=lambda job: job["startedAt"], reverse=True):
        kept.setdefault((job["name"], job["event"]), job)
    return [
        {"name": job["name"], "state": job["state"], "workflow": "ci", "link": job["link"],
         "startedAt": job["startedAt"], "completedAt": UNSET}
        for job in kept.values()
    ]


@pytest.mark.parametrize(
    "jobs",
    [
        [_job("15:00", "FAILURE"), _job("15:09", run=2)],  # the workflow ran again
        [_job("15:09", run=2), _job("15:00", "CANCELLED")],  # whatever stands first
        [_job("15:00", "FAILURE"), _job("15:09")],  # a new attempt of the same run
        [_job("15:00", event="push"), _job("15:01", run=2)],  # two events on one head
        [_job("15:01", event="push"), _job("15:00", "CANCELLED", run=2), _job("15:07", run=3)],
        [_job("15:00", name=f"test ({n})") for n in range(3)],  # a matrix
        [_job("15:00", name="test (1)"), _job("15:00", "FAILURE", name="test (2)"), _job("15:09", name="test (2)")],
        [_job("15:00"), _job("15:00", run=2)],  # two runs that began within one second
        [_job("")],  # no start in either list
    ],
)
def test_a_normal_head_is_not_held_by_the_starts_of_its_jobs(jobs: list[dict]) -> None:
    """Two reads of one head: the later list never begins before the rollup."""
    assert _two_reads(_rollup_of(jobs), _listed_of(jobs)) == "mergeable number=9 checks=ok"


def test_a_skipped_job_says_what_it_said_before() -> None:
    """Only its state speaks, not its start."""
    jobs = [_job("15:00"), _job("15:00", "SKIPPED", name="deploy")]
    assert _two_reads(_rollup_of(jobs), _listed_of(jobs)) == "check deploy is SKIPPED"


def test_a_job_that_began_again_between_the_two_reads_is_judged_by_its_new_run() -> None:
    before = _rollup_of([_job("15:00", "FAILURE")])
    assert _two_reads(before, _listed_of([_job("15:00", "FAILURE"), _job("15:09")])) == "mergeable number=9 checks=ok"
    assert _two_reads(before, _listed_of([_job("15:09", "IN_PROGRESS")])) == "check test is IN_PROGRESS"


@pytest.mark.parametrize("later", [[_job("14:00")], [_job("14:00"), _job("14:59", event="push")], [_job("")]])
def test_a_later_list_whose_job_began_before_the_one_of_the_head_is_of_another_head(later: list[dict]) -> None:
    """The branch moved back between the two reads: its older green job must not answer for the red one."""
    for state in ("FAILURE", "SUCCESS"):
        found = _two_reads(_rollup_of([_job("15:00", state)]), _listed_of(later))
        assert found == "check test in gh pr checks is older than the one of the head"


def test_a_red_check_behind_a_newer_green_one_of_its_name_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two Apps may use one name. Red before: the green entry hid the red one."""
    red = {**SHOWN, "name": "scan", "state": "FAILURE"}
    green = {**red, "state": "SUCCESS"}
    assert _gh_checks([red, green])[0]["state"] == "SUCCESS"
    found, _asked = _measure(monkeypatch, [red, green], {})
    assert found == "check scan is FAILURE"
    # an older run of a workflow is replaced by its newer one, as ``gh`` and GitHub's page have it
    cut = {**PASSED, "state": "CANCELLED"}
    assert _measure(monkeypatch, [cut, PASSED], {}) == ("mergeable number=9 checks=ok", 0)
    found, _asked = _measure(monkeypatch, [PASSED, cut], {})
    assert found == "check test is CANCELLED"


@pytest.mark.parametrize(
    ("rollup", "error"),
    [
        ({}, "missing statusCheckRollup"),
        ({"statusCheckRollup": {}}, "not a JSON array"),
        ({"statusCheckRollup": ["x"]}, "not an object"),
        ({"statusCheckRollup": [{"status": "QUEUED"}]}, "missing name"),
        ({"statusCheckRollup": [{"context": "deploy", "state": "ERROR"}]}, "check deploy is ERROR"),
        ({"statusCheckRollup": None}, None),
    ],
)
def test_a_rollup_that_does_not_read_is_no_pass(rollup: dict, error: str | None) -> None:
    def runner(argv: list[str]) -> Completed:
        view = {"mergeable": "MERGEABLE", "state": "OPEN", "number": 9, "headRefOid": SHA} | rollup
        return Completed(0, "[]" if "checks" in argv else json.dumps(view), "")

    if error is None:
        assert "checks=ok" in measure_mergeable(cwd=CWD, runner=runner, repo=REPO, number=9)
        return
    with pytest.raises(GitActError, match=error):
        measure_mergeable(cwd=CWD, runner=runner, repo=REPO, number=9)


def test_without_the_hub_every_entry_is_a_check_and_the_reason_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    found, _asked = _measure(monkeypatch, [PASSED, SHOWN], {}, "the hub does not keep this repository")
    assert found == "check due tests is IN_PROGRESS (the hub does not keep this repository)"
