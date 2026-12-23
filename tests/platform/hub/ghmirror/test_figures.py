"""What an operator sees of the mirror (ADR-2032 S3a, `agent_hub.ghmirror.figures`): the projector's position, its
lag, its outcomes by name, the open reasons and the comparison's differences, in the hub's textfile only while the
switch `github_mirror` is on."""

from __future__ import annotations

import dataclasses
import json
from datetime import timedelta
from pathlib import Path

import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.config import HubConfig
from agent_hub.features import GITHUB_MIRROR, Switches
from agent_hub.ghmirror import figures, projector, totals
from agent_hub.scheduler import settings
from agent_hub.storage import textfile
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import (
    Connection,
    Sent,
    deliver,
    double,
    pull,
    retotal,
    stored,
    stored_body,
)

NOW = FIXED_NOW


def test_the_figures_name_the_position_the_lag_the_outcomes_the_reasons_and_the_differences(
    writer: Connection,
) -> None:
    empty = figures.measure(writer, NOW)
    assert empty == figures.Figures(0, 0, 0.0, (), (), (), (), ())
    one_way = Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000))
    other = Sent("pull_request", gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000))
    stored_body(writer, "pull_request", b"not json", NOW)
    deliver(writer, [one_way, other, Sent("check_run", gh.event_payload("check_run", double()))], NOW)
    stored(writer, one_way, NOW + timedelta(seconds=10))
    writer.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since) VALUES"
        " (gen_random_uuid(), 'pull', 'mirror_behind', '{draft}', now()), (gen_random_uuid(), 'pull', 'equal', '{}',"
        " now())"
    )
    writer.execute(
        "INSERT INTO hub.gh_count (day, outcome, name, count) VALUES (%s, 'pull', 'mirror_behind', 1)", (NOW.date(),)
    )
    retotal(writer)  # the comparison's rows seeded directly: their totals as its COUNT would have moved them
    found = figures.measure(writer, NOW + timedelta(seconds=40))
    assert (found.position, found.behind, found.lag_seconds) == (4, 1, 30.0)
    assert found.deliveries == (  # the failures first, the skipped events last
        ("unreadable", "pull_request", 1),
        ("projected", "pull_request", 2),
        ("skipped", "check_run", 1),
    )
    assert found.ties == (("gh_pull", 1),)
    assert found.reasons == (("pull", "tie", 1),)  # the unreadable delivery is a recorded event, not an open reason
    assert found.differences == (("pull", "mirror_behind", 1),)
    assert found.found == (("pull", "mirror_behind", 1),)
    shown = found.as_dict()
    assert shown["behind"] == 1
    assert shown["ties"] == [{"table": "gh_pull", "count": 1}]
    assert shown["differences_found"] == [{"subject": "pull", "cause": "mirror_behind", "count": 1}]
    lines = figures.lines(found)
    assert "agent_hub_github_mirror_lag_seconds 30.0" in lines
    assert 'agent_hub_github_mirror_deliveries_total{outcome="skipped",name="check_run"} 1' in lines
    assert 'agent_hub_github_mirror_reasons_open{kind="pull",cause="tie"} 1' in lines
    assert 'agent_hub_github_mirror_differences{subject="pull",cause="mirror_behind"} 1' in lines
    assert 'agent_hub_github_mirror_differences_total{subject="pull",cause="mirror_behind"} 1' in lines
    assert 'agent_hub_github_mirror_ties_total{table="gh_pull"} 1' in lines
    assert figures.lines(None) == []


def test_the_figures_never_go_below_zero_and_count_only_open_reasons(writer: Connection) -> None:
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    found = figures.measure(writer, NOW - timedelta(seconds=5))  # a delivery received after the measurement's time
    assert (found.behind, found.lag_seconds) == (1, 0.0)
    writer.execute("UPDATE hub.gh_position SET seq = 7 WHERE name = 'projector'")  # past the newest stored delivery
    assert (figures.measure(writer, NOW).position, figures.measure(writer, NOW).behind) == (7, 0)
    writer.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, cause, seq, opened_at, closed_at, closed_seq) VALUES"
        " (gen_random_uuid(), 'pull', 1, 'tie', 1, now(), now(), 2), (gen_random_uuid(), 'pull', 2, 'tie', 1, now(),"
        " NULL, NULL)"
    )
    retotal(writer)
    assert figures.measure(writer, NOW).reasons == (("pull", "tie", 1),)


@pytest.mark.parametrize(
    ("counted", "truncated"), [(figures.MAX_DELIVERIES, False), (figures.MAX_DELIVERIES + 1, True)]
)
def test_the_operator_page_shows_at_most_max_deliveries_outcomes_by_name(counted: int, truncated: bool) -> None:
    """A skipped delivery is counted by the name of any event GitHub sends, so the operator page cuts the outcomes by
    name and says so; the textfile names every one."""
    found = figures.Figures(0, 0, 0.0, tuple(("skipped", f"event_{n:03d}", 1) for n in range(counted)), (), (), (), ())
    shown = found.as_dict()
    assert len(shown["deliveries"]) == min(counted, figures.MAX_DELIVERIES)
    assert shown["deliveries"][0] == {"outcome": "skipped", "name": "event_000", "count": 1}
    assert shown["deliveries_truncated"] is truncated
    named = [line for line in figures.lines(found) if line.startswith("agent_hub_github_mirror_deliveries_total")]
    assert len(named) == counted  # the textfile names every one


def test_the_cut_takes_the_tail_of_the_skipped_names_and_never_a_failure(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 5 of the second review's fourth pass: the outcomes are named failed, unreadable, projected, skipped, so
    the cut of the operator page takes the skipped names' tail; a failure named after them by the alphabet stays."""
    monkeypatch.setattr(totals, "NAMES_MAX", figures.MAX_DELIVERIES + 10)  # more skipped names than the page shows
    for number in range(figures.MAX_DELIVERIES + 5):
        projector.count(writer, "skipped", f"event_{number:03d}", NOW)
    projector.count(writer, "skipped", "aa", NOW)  # before every other skipped name by the alphabet, though shorter
    for outcome, name in (("unreadable", "push"), ("failed", "pull_request"), ("projected", "issue_comment")):
        projector.count(writer, outcome, name, NOW)
    found = figures.measure(writer, NOW)
    assert [item[0] for item in found.deliveries[:3]] == ["failed", "unreadable", "projected"]
    assert found.deliveries[3] == ("skipped", "aa", 1)  # within an outcome by name
    shown = found.as_dict()
    assert shown["deliveries_truncated"] is True
    assert [item["outcome"] for item in shown["deliveries"][:3]] == ["failed", "unreadable", "projected"]
    assert shown["deliveries"][3]["name"] == "aa"
    assert shown["deliveries"][-1] == {"outcome": "skipped", "name": "event_095", "count": 1}
    assert len(shown["deliveries"]) == figures.MAX_DELIVERIES


def test_the_cut_is_the_contract_s_bound() -> None:
    """The route's contract bounds the outcomes by name with the same number (`GET /v1/platform/github-mirror`)."""
    contract = json.loads((CONTRACTS / "api" / "platform-github-mirror.response.json").read_text(encoding="utf-8"))
    mirror = contract["properties"]["mirror"]["properties"]
    assert mirror["deliveries"]["maxItems"] == figures.MAX_DELIVERIES == 100
    assert mirror["rebuild"]["enum"] == list(figures.REBUILD_STATES)
    assert mirror["deliveries"]["items"]["properties"]["outcome"]["enum"] == list(figures.DELIVERY_OUTCOMES)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("rebuild_requested_at = NULL, clearing = false, clear_table = NULL, cleared_through = NULL", "none"),
        ("rebuild_requested_at = now()", "requested"),
        ("clearing = true, clear_table = 'gh_pull', cleared_through = 0, replay_until = 3", "clearing"),
        ("replay_until = 3", "replaying"),
        ("rebuild_requested_at = now(), replay_until = 3", "requested"),
        ("rebuild_requested_at = now(), clearing = true, clear_table = 'gh_pull', cleared_through = 0", "clearing"),
    ],
)
def test_the_figures_name_the_state_of_a_rebuild(writer: Connection, state: str, expected: str) -> None:
    writer.execute(f"UPDATE hub.gh_position SET {state} WHERE name = 'projector'")
    found = figures.measure(writer, NOW)
    assert (found.rebuild, found.as_dict()["rebuild"]) == (expected, expected)
    gauge = [line for line in figures.lines(found) if line.startswith("agent_hub_github_mirror_rebuild{")]
    assert gauge == [
        f'agent_hub_github_mirror_rebuild{{state="{name}"}} {int(name == expected)}' for name in figures.REBUILD_STATES
    ]


def test_the_textfile_names_the_mirror_only_while_its_switch_is_on(
    writer: Connection, hub_config: HubConfig, tmp_path: Path
) -> None:
    settings.unbind()
    assert figures.measured(writer, NOW) is None
    try:
        for on in (False, True):
            features = Switches("local", frozenset({GITHUB_MIRROR}) if on else frozenset())
            settings.bind(dataclasses.replace(hub_config, features=features))
            target = textfile.write(writer, tmp_path, NOW.timestamp())
            text = target.read_text(encoding="utf-8")
            assert ("agent_hub_github_mirror_position 0" in text) is on
    finally:
        settings.unbind()
