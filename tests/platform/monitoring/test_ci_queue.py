"""ADR-817 section 5: the exporter of the GitHub Actions queue (`agent_monitoring.actions_queue`) against a mocked
GitHub, and the alert file `alerting/ci-queue.yaml`: its rules convert for promtool, read only metrics that the exporter
and the CI controller write, and its promtool test file checks every rule."""

from __future__ import annotations

import io
import json
import re
import stat
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from agent_monitoring import actions_queue, assets, rules

from agent_runner.ci.controller import Metrics

NOW = 1_796_760_000.0
AT = "2026-12-08T18:00:00Z"


def run(path: Any, created: Any = AT) -> dict[str, Any]:
    return {"path": path, "created_at": created, "head_branch": "secret-branch", "display_title": "a title"}


class GitHub:
    """`GET /repos/{repo}/actions/runs` per repository, state and page; anything else fails."""

    def __init__(self) -> None:
        self.pages: dict[tuple[str, str, int], Any] = {}
        self.asked: list[str] = []

    def fetch(self, path: str) -> Any:
        self.asked.append(path)
        found = re.fullmatch(r"/repos/([^/]+/[^/]+)/actions/runs\?status=(\w+)&per_page=100&page=(\d+)", path)
        assert found, path
        key = (found.group(1), found.group(2), int(found.group(3)))
        if key not in self.pages:
            raise actions_queue.ReadFailed(path)
        return self.pages[key]


def page(total: int, items: list[Any]) -> dict[str, Any]:
    return {"total_count": total, "workflow_runs": items}


def lines_of(text: list[str]) -> dict[str, str]:
    return {line.rsplit(" ", 1)[0]: line.rsplit(" ", 1)[1] for line in text if not line.startswith("#")}


def test_the_queue_of_each_repository_by_workflow_and_state() -> None:
    github = GitHub()
    github.pages[("o/agent", "queued", 1)] = page(
        3,
        [
            run(".github/workflows/test.yml", "2026-12-07T19:12:10Z"),
            run(".github/workflows/test.yml"),
            "not a run",
        ],
    )
    github.pages[("o/agent", "queued", 2)] = page(3, [run(".github/workflows/platform-web.yml", "not a time")])
    github.pages[("o/agent", "in_progress", 1)] = page(1, [run(".github/workflows/a38-guard.yml", None)])
    github.pages[("o/other", "queued", 1)] = page(0, [])
    github.pages[("o/other", "in_progress", 1)] = page(5, [run(None), run("../bad name.yml")])
    github.pages[("o/other", "in_progress", 2)] = page(5, [])  # GitHub's count ran ahead of its list
    found = lines_of(actions_queue.measure(github.fetch, ["o/agent", "o/other", "o/gone"], NOW))
    assert found == {
        'agent_ci_github_actions_runs{repo="o/agent",workflow="a38-guard.yml",status="in_progress"}': "1",
        'agent_ci_github_actions_runs{repo="o/agent",workflow="platform-web.yml",status="queued"}': "1",
        'agent_ci_github_actions_runs{repo="o/agent",workflow="test.yml",status="queued"}': "2",
        'agent_ci_github_actions_runs{repo="o/other",workflow="unknown",status="in_progress"}': "2",
        'agent_ci_github_actions_oldest_queued_seconds{repo="o/agent",workflow="a38-guard.yml"}': "0.0",
        'agent_ci_github_actions_oldest_queued_seconds{repo="o/agent",workflow="platform-web.yml"}': "0.0",
        'agent_ci_github_actions_oldest_queued_seconds{repo="o/agent",workflow="test.yml"}': str(
            round(NOW - datetime(2026, 12, 7, 19, 12, 10, tzinfo=UTC).timestamp(), 3)
        ),
        'agent_ci_github_actions_oldest_queued_seconds{repo="o/other",workflow="unknown"}': "0.0",
        'agent_ci_github_actions_read_ok{repo="o/agent"}': "1",
        'agent_ci_github_actions_read_ok{repo="o/other"}': "1",
        'agent_ci_github_actions_read_ok{repo="o/gone"}': "0",
        "agent_ci_github_actions_textfile_timestamp_seconds": str(NOW),
    }
    # an empty page ends the list; nothing of a run but its workflow is written
    assert "/repos/o/other/actions/runs?status=in_progress&per_page=100&page=3" not in github.asked
    text = "\n".join(actions_queue.measure(github.fetch, ["o/agent"], NOW))
    assert "secret-branch" not in text
    assert "a title" not in text


def test_a_re_run_waits_from_its_own_attempt_not_from_the_first_push() -> None:
    """A run held for Review 1 is re-run hours after its creation (ADR-692): GitHub keeps `created_at` and resets
    `run_started_at`, so the wait counts from the latter; a run without it falls back to `created_at`."""
    github = GitHub()
    rerun = run(".github/workflows/test.yml", "2026-12-08T10:00:00Z") | {
        "run_attempt": 2,
        "run_started_at": "2026-12-08T18:10:00Z",
    }
    unreadable = run(".github/workflows/platform-web.yml", "2026-12-08T18:00:00Z") | {"run_started_at": "soon"}
    github.pages[("o/agent", "queued", 1)] = page(2, [rerun, unreadable])
    github.pages[("o/agent", "in_progress", 1)] = page(0, [])
    found = lines_of(actions_queue.measure(github.fetch, ["o/agent"], NOW))
    started = datetime(2026, 12, 8, 18, 10, tzinfo=UTC).timestamp()
    assert found['agent_ci_github_actions_oldest_queued_seconds{repo="o/agent",workflow="test.yml"}'] == str(
        round(NOW - started, 3)
    )
    created = datetime(2026, 12, 8, 18, 0, tzinfo=UTC).timestamp()
    assert found['agent_ci_github_actions_oldest_queued_seconds{repo="o/agent",workflow="platform-web.yml"}'] == str(
        round(NOW - created, 3)
    )


def test_at_most_pages_are_read_and_a_page_that_is_no_list_fails_the_repository() -> None:
    github = GitHub()
    for number in range(1, actions_queue.PAGES + 2):
        github.pages[("o/agent", "queued", number)] = page(1000, [run(".github/workflows/test.yml")] * 100)
    assert len(actions_queue.runs(github.fetch, "o/agent", "queued")) == 100 * actions_queue.PAGES
    bads: list[Any] = [[], {"workflow_runs": [], "total_count": "1"}, {"workflow_runs": None, "total_count": 1}]
    for bad in bads:
        github.pages[("o/bad", "queued", 1)] = bad
        with pytest.raises(actions_queue.ReadFailed, match="not a list of runs"):
            actions_queue.runs(github.fetch, "o/bad", "queued")


class Answer(io.BytesIO):
    def __enter__(self) -> Answer:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def test_the_reads_go_to_github_with_the_token_when_there_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def urlopen(request: Any, timeout: float) -> Answer:
        seen.append((request.full_url, dict(request.header_items()), timeout))
        return Answer(json.dumps({"total_count": 0, "workflow_runs": []}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert actions_queue.fetch_json("t0k")("/x") == {"total_count": 0, "workflow_runs": []}
    assert actions_queue.fetch_json(None)("/y") == {"total_count": 0, "workflow_runs": []}
    (url, headers, timeout), (_url, plain, _timeout) = seen
    assert (url, timeout) == ("https://api.github.com/x", 30)
    assert headers["Authorization"] == "Bearer t0k"
    assert "Authorization" not in plain

    def failing(request: Any, timeout: float) -> Answer:
        raise urllib.error.HTTPError(request.full_url, 403, "rate limit", None, None)  # type: ignore[arg-type]

    monkeypatch.setattr(urllib.request, "urlopen", failing)
    with pytest.raises(actions_queue.ReadFailed, match="/z"):
        actions_queue.fetch_json(None)("/z")


def test_the_file_is_written_atomically_and_readable_by_node_exporter(tmp_path: Path) -> None:
    path = actions_queue.write(tmp_path, ["a 1", "b 2"])
    assert path == tmp_path / actions_queue.FILE
    assert path.read_text(encoding="utf-8") == "a 1\nb 2\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert [item.name for item in tmp_path.iterdir()] == [actions_queue.FILE]


def test_the_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    github = GitHub()
    github.pages[("o/agent", "queued", 1)] = page(0, [])
    github.pages[("o/agent", "in_progress", 1)] = page(0, [])
    assert actions_queue.main(["--repo", "o/agent", "--dir", str(tmp_path)], github.fetch, lambda: NOW) == 0
    assert "agent_ci_github_actions_read_ok" in (tmp_path / actions_queue.FILE).read_text(encoding="utf-8")
    assert capsys.readouterr().out == f"actions_queue: wrote {tmp_path / actions_queue.FILE}\n"
    assert actions_queue.main(["--repo", "not a repo", "--dir", str(tmp_path)], github.fetch) == 2
    assert "not OWNER/NAME: not a repo" in capsys.readouterr().err
    missing = tmp_path / "missing"
    assert actions_queue.main(["--repo", "o/agent", "--dir", str(missing)], github.fetch, lambda: NOW) == 1
    token = tmp_path / "token"
    assert actions_queue.main(["--repo", "o/agent", "--dir", str(tmp_path), "--token-file", str(token)]) == 1
    assert "actions_queue: " in capsys.readouterr().err


def test_without_a_fetch_the_command_reads_github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    made: list[str | None] = []

    def fetch_json(token: str | None) -> Callable[[str], Any]:
        made.append(token)
        return lambda _path: page(0, [])

    monkeypatch.setattr(actions_queue, "fetch_json", fetch_json)
    token = tmp_path / "token"
    token.write_text("t0k\n", encoding="utf-8")
    assert actions_queue.main(["--repo", "o/agent", "--dir", str(tmp_path), "--token-file", str(token)]) == 0
    assert actions_queue.main(["--repo", "o/agent", "--dir", str(tmp_path)]) == 0
    assert made == ["t0k", None]


# --- the alert file -------------------------------------------------------------------------------------------------

UIDS = (
    "ci-github-actions-queue-wait",
    "ci-platform-checks-wait",
    "ci-github-actions-exporter-stale",
    "ci-github-actions-read-failed",
    "ci-controller-stale",
    "ci-controller-polls-failing",
)


def alert_doc() -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load(assets.CI_ALERT_FILE.read_text(encoding="utf-8"))
    return doc


def test_the_rules_have_the_shape_of_the_infrastructure_and_convert_for_promtool() -> None:
    doc = alert_doc()
    (group,) = doc["groups"]
    assert (group["name"], group["folder"], group["interval"]) == ("ci-queue", assets.ALERT_FOLDER, "1m")
    assert tuple(rule["uid"] for rule in group["rules"]) == UIDS
    for rule in group["rules"]:
        assert (rule["noDataState"], rule["execErrState"]) == ("OK", "OK")
        # a stopped controller leaves held heads behind: critical, like the runner's own absence
        severity = "critical" if rule["uid"] == "ci-controller-stale" else "warning"
        assert rule["labels"] == {"severity": severity, "component": "ci"}
    converted = {rule["alert"]: rule for rule in rules.convert(doc)["groups"][0]["rules"]}
    assert converted["ci-github-actions-queue-wait"]["expr"] == (
        "(max by (repo) (agent_ci_github_actions_oldest_queued_seconds)) > 900"
    )
    assert converted["ci-github-actions-read-failed"]["expr"].endswith(" < 1")
    assert assets.PLACEHOLDER not in assets.CI_ALERT_FILE.read_text(encoding="utf-8")


def test_every_metric_of_the_rules_is_written_by_the_exporter_or_the_controller() -> None:
    exported = "\n".join(
        actions_queue.measure(lambda _path: page(1, [run(".github/workflows/test.yml")]), ["o/a"], NOW)
    )
    written = set(re.findall(r"^(agent_ci_[a-z_]+)", exported + "\n" + Metrics().render([], NOW), re.MULTILINE))
    expressions = " ".join(rule["expr"] for rule in rules.convert(alert_doc())["groups"][0]["rules"])
    used = set(re.findall(r"\b(agent_ci_[a-z_]+)\b", expressions))
    assert used == {
        "agent_ci_github_actions_oldest_queued_seconds",
        "agent_ci_oldest_room_wait_seconds",
        "agent_ci_github_actions_textfile_timestamp_seconds",
        "agent_ci_github_actions_read_ok",
        "agent_ci_poll_age_seconds",
    }
    assert used <= written
    # the stopped controller is seen by node_exporter's own mtime of its file, the one metric not of this repository
    assert 'node_textfile_mtime_seconds{file=~".*agent_ci\\\\.prom"}' in expressions


def test_the_promtool_test_file_checks_every_rule_before_and_at_the_end_of_its_window() -> None:
    doc = yaml.safe_load((assets.ASSETS / "alerting" / "ci-queue.test.yaml").read_text(encoding="utf-8"))
    assert doc["rule_files"] == ["ci-queue.rules.yaml"]
    windows = {rule["uid"]: rule["for"] for rule in alert_doc()["groups"][0]["rules"]}
    checked: dict[str, list[bool]] = {uid: [] for uid in UIDS}
    for case in doc["tests"]:
        for item in case["alert_rule_test"]:
            checked[item["alertname"]].append(bool(item["exp_alerts"]))
    for uid, results in checked.items():
        assert False in results, uid  # silent before the window ends
        assert True in results, uid  # firing at its end
        assert windows[uid] in ("5m", "15m")
