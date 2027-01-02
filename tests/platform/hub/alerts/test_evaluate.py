"""U-HUB-alerts, the evaluation (ADR-4754): every firing and every silent case of the operator's rule tests gives the
same alerts in the hub; a violation is pending before its `for`; a counter that restarts loses nothing; a rule without
its input is `no_data` and never in order; a gap in the evaluations proves nothing."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_hub.alerts import evaluate, inputs, rules
from agent_hub.alerts.figures import TIMESTAMP, Figures, grouped, increase, labels_of, parse, quantile
from agent_hub.http import maximum, timing
from agent_hub.mirror import server
from agent_hub.storage import textfile
from tests.platform.hub.alerts.support import EPOCH, Hub, cases, expand, replay, rule, rule_tests

CASES = cases()
VOLUME = "agent-hub-data-volume-warning"
CRITICAL = "agent-hub-data-volume-critical"
LATE = "agent-hub-pull-facts-late"
HOOK = "agent-hub-github-hook-unhealthy"
WAITS = "agent-hub-github-quota-wait"


def one(value: float) -> dict[tuple[tuple[str, str], ...], float]:
    return {(): value}


@pytest.mark.parametrize("case", list(CASES))
def test_a_case_of_the_operators_tests_gives_the_same_alerts(case: str) -> None:
    index, name = CASES[case]
    looks = [look for look in rule_tests()[index]["alert_rule_test"] if look["alertname"] == name]
    minutes = {int(look["eval_time"].removesuffix("m")): look["exp_alerts"] for look in looks}
    found = replay(index, rule(name), set(minutes))
    for minute, alerts in minutes.items():
        expected = [
            labels_of({key: text for key, text in alert["exp_labels"].items() if key not in ("severity", "component")})
            for alert in alerts
        ]
        assert sorted(map(labels_of, found[minute])) == sorted(expected), minute
        assert all(alert["exp_labels"]["severity"] == rule(name).severity for alert in alerts)


def test_the_short_form_of_the_samples() -> None:
    assert expand("1x2 0+15x2 _x2 _ 4-1x1 7") == [1, 1, 1, 0, 15, 30, None, None, None, 4, 3, 7]


# --- states -----------------------------------------------------------------------------------------------------------


def test_a_violation_is_pending_until_its_for_and_then_fires_since_that_moment() -> None:
    hub = Hub(rule(VOLUME))
    hub.measure(0, {rules.USED: one(0.4)})
    assert (hub.row.state, hub.row.listed, hub.row.value, hub.row.rank) == ("ok", True, 0.4, 4)
    for minute in range(1, 11):
        hub.measure(minute, {rules.USED: one(0.85)})
        [series] = [row for row in hub.rows.values() if row.labels != evaluate.RULE_ROW]
        assert (series.state, series.since, series.rank) == ("pending", EPOCH + timedelta(minutes=1), 2)
        assert (hub.row.state, hub.row.listed) == ("pending", False)
    for minute in (11, 12):
        hub.measure(minute, {rules.USED: one(0.85)})
        [series] = [row for row in hub.rows.values() if row.labels != evaluate.RULE_ROW]
        assert (series.state, series.since, series.rank) == ("firing", EPOCH + timedelta(minutes=11), 1)
    hub.measure(13, {rules.USED: one(0.8)})  # the threshold itself is in order
    assert list(hub.rows) == [(VOLUME, evaluate.RULE_ROW)]
    assert (hub.row.state, hub.row.listed, hub.row.since) == ("ok", True, EPOCH + timedelta(minutes=13))


def test_a_violation_that_ends_before_its_for_starts_anew_later() -> None:
    hub = Hub(rule(VOLUME))
    for minute in range(16):
        hub.measure(minute, {rules.USED: one(0.4 if minute == 8 else 0.85)})
    assert hub.row.state == "pending"


def test_the_place_of_a_row_follows_its_state_and_severity() -> None:
    assert [evaluate.rank("firing", "critical"), evaluate.rank("firing", "warning")] == [0, 1]
    assert [evaluate.rank(state, "critical") for state in ("pending", "no_data", "ok")] == [2, 3, 4]


def test_a_rule_without_its_input_is_no_data_and_never_in_order() -> None:
    now = EPOCH + timedelta(days=2)
    empty = Figures(now.timestamp(), frozenset(), {})
    for figures in (None, empty):
        rows = evaluate.evaluate(rules.RULES, rules.Inputs(figures, {}, rules.Devices()), {}, now)
        assert [row.rule for row in rows] == [item.id for item in rules.RULES]
        assert {(row.state, row.listed, row.value, row.rank) for row in rows} == {("no_data", True, None, 3)}
        reasons = {row.rule: row.reason for row in rows}
        expected = rules.FIGURES_OLD if figures is None else rules.NO_SERIES
        for item in rules.RULES:
            if item.missing is not None:
                assert reasons[item.id] == item.missing
            elif item.id.startswith("agent-hub-"):
                assert reasons[item.id] == expected, item.id
            else:
                assert reasons[item.id] == rules.NO_SERIES, item.id


@pytest.mark.parametrize(
    ("name", "metric"),
    [
        (WAITS, rules.QUOTA_WAITS),
        ("agent-hub-pulls-read-failing", rules.READ_FAILURES),
        ("agent-hub-github-deliveries-lost", rules.GAPS_CLOSED),
        ("agent-hub-github-handoff-failed", rules.HANDOFFS),
    ],
)
def test_a_counter_needs_a_second_measurement_before_its_rule_is_in_order(name: str, metric: str) -> None:
    labels = labels_of({"lane": "write", "closed_by": "expired", "event": "push"})
    hub = Hub(rule(name))
    hub.measure(0, {metric: {labels: 5}})
    assert (hub.row.state, hub.row.reason) == ("no_data", rules.NO_HISTORY)
    hub.measure(1, {metric: {labels: 5}})
    assert (hub.row.state, hub.row.reason) == ("ok", None)


def test_the_growth_of_a_day_is_no_data_until_a_day_is_kept() -> None:
    hub = Hub(rule("agent-hub-database-growth"))
    hub.measure(0, {rules.DATABASE: one(1)})
    hub.measure(1439, {rules.DATABASE: one(1)})
    assert (hub.row.state, hub.row.reason) == ("no_data", rules.NO_HISTORY)
    hub.measure(1440, {rules.DATABASE: one(1)})
    assert (hub.row.state, hub.row.value) == ("ok", 0)
    hub.measure(2000, {rules.DATABASE: one(1)})  # no value of the day before: the hub was away then
    assert (hub.row.state, hub.row.reason) == ("no_data", rules.NO_HISTORY)


def test_that_no_mirror_process_ran_is_known_after_a_day() -> None:
    none, runs = ({labels_of({"holder": "mirror"}): value} for value in (0.0, 1.0))
    hub = Hub(rule("agent-hub-mirror-process-gone"))
    hub.measure(0, {rules.MIRROR_DUTY: none})
    assert (hub.row.state, hub.row.reason) == ("no_data", rules.NO_HISTORY)
    hub.measure(1440, {rules.MIRROR_DUTY: none})
    assert (hub.row.state, hub.row.value) == ("ok", 0)
    hub.measure(1441, {rules.MIRROR_DUTY: runs})
    assert (hub.row.state, hub.row.value) == ("ok", 0)
    hub.measure(1442, {rules.MIRROR_DUTY: none})
    assert (hub.row.state, hub.row.value) == ("pending", 1)


@pytest.mark.parametrize("metric", sorted(rules.SPLIT))
def test_a_counter_without_the_part_of_the_mirror_process_has_no_data(metric: str) -> None:
    now = EPOCH + timedelta(minutes=2)
    own = 'closed_by="expired",outcome="refused",code="timeout",hook="app"'
    text = f'{metric}{{{own}}} 0\nagent_hub_mirror_duty{{holder="mirror"}} 1\n{TIMESTAMP} {now.timestamp()}\n'
    figures = parse(text, rules.WANTED)
    assert figures is not None

    def mirror(age: float) -> str:
        at = now.timestamp() - age
        return f'{metric}{{process="mirror",{own}}} 7\n{inputs.MIRROR_TIMESTAMP} {at}\n'

    for missing in ("", mirror(inputs.FRESH_SECONDS + 1)):
        assert inputs.with_mirror(figures, missing, now).incomplete == rules.SPLIT
    found = inputs.with_mirror(figures, mirror(inputs.FRESH_SECONDS), now)
    assert found.incomplete == frozenset()
    assert sorted(found.of(metric).values()) == [0, 7]
    # where the hub runs the jobs itself the file stands still or is not there
    alone = replace(figures, series={**figures.series, rules.MIRROR_DUTY: {inputs.MIRROR_RUNS: 0.0}})
    assert inputs.with_mirror(alone, "", now) == alone
    assert sorted(inputs.with_mirror(alone, mirror(9000), now).of(metric).values()) == [0, 7]
    names = {
        rules.READ_FAILURES: ["agent-hub-pulls-read-failing"],
        rules.GAPS_CLOSED: ["agent-hub-github-deliveries-lost"],
        rules.REDELIVERIES: ["agent-hub-github-redelivery-refused", "agent-hub-github-redelivery-failing"],
    }
    for name in names[metric]:
        hub = Hub(rule(name))
        hub.judge(now, rules.Inputs(inputs.with_mirror(figures, "", now), {}, rules.Devices()))
        assert (hub.row.state, hub.row.reason) == ("no_data", rules.FIGURES_OLD)


def test_the_file_of_the_mirror_process_is_read_by_its_name(tmp_path: Path) -> None:
    assert (server.FILE_NAME, inputs.mirror_text(None), inputs.mirror_text(tmp_path)) == (inputs.MIRROR_FILE, "", "")
    body = server.render(12.5, frozenset({"app"}), timing.TIMINGS.snapshot())
    textfile.write_atomic(tmp_path, body, name=server.FILE_NAME)
    assert "text" not in textfile.LATEST  # the hub's own figures are another text
    found = parse(inputs.mirror_text(tmp_path), rules.SPLIT, inputs.MIRROR_TIMESTAMP)
    assert found is not None
    assert found.at == 12.5
    assert set(found.series) == rules.SPLIT
    # the hub's own text and that file make the figures of a pass
    now = EPOCH + timedelta(seconds=60)
    textfile.LATEST["text"] = f'{rules.MIRROR_DUTY}{{holder="mirror"}} 1\n{TIMESTAMP} 60\n'
    both = inputs.fresh(now, tmp_path)
    assert both is not None
    assert (both.at, both.incomplete, set(both.series)) == (60, frozenset(), {rules.MIRROR_DUTY, *rules.SPLIT})
    alone = inputs.fresh(now, None)
    assert alone is not None
    assert alone.incomplete == rules.SPLIT
    assert inputs.fresh(now + timedelta(seconds=inputs.FRESH_SECONDS + 1), tmp_path) is None


def test_the_stored_deliveries_need_the_free_bytes() -> None:
    hub = Hub(rule("agent-hub-github-deliveries-fill-disk"))
    hub.measure(0, {rules.DELIVERY_BYTES: one(1)})
    assert (hub.row.state, hub.row.reason) == ("no_data", rules.NO_SERIES)


def test_a_metric_that_names_only_what_is_wrong_is_in_order_without_a_series() -> None:
    hub = Hub(rule("agent-hub-device-start-failing"))
    hub.measure(0, {rules.START_FAILURES: {}})
    assert (hub.row.state, hub.row.value) == ("ok", None)


def test_a_firing_rule_whose_input_ends_is_no_data_and_waits_again() -> None:
    hub = Hub(rule(CRITICAL))
    for minute in range(6):
        hub.measure(minute, {rules.USED: one(0.95)})
    assert (hub.row.state, hub.row.value) == ("firing", 0.95)
    rows = hub.judge(EPOCH + timedelta(minutes=6), rules.Inputs(None, {}, rules.Devices()))
    assert {(row.state, row.reason) for row in rows} == {("no_data", rules.FIGURES_OLD)}
    assert [row.listed for row in rows if row.labels != evaluate.RULE_ROW] == [False]
    hub.measure(7, {rules.USED: one(0.95)})
    assert hub.row.state == "pending"


def test_a_gap_in_the_evaluations_starts_a_pending_violation_anew_and_keeps_a_firing_one() -> None:
    hub = Hub(rule(CRITICAL))
    hub.measure(0, {rules.USED: one(0.95)})
    hub.measure(10, {rules.USED: one(0.95)})  # nobody looked for ten minutes
    assert (hub.row.state, hub.row.value) == ("pending", 0.95)
    for minute in range(11, 16):
        hub.measure(minute, {rules.USED: one(0.95)})
    assert (hub.row.state, hub.row.value) == ("firing", 0.95)
    hub.measure(40, {rules.USED: one(0.95)})
    [series] = [row for row in hub.rows.values() if row.labels != evaluate.RULE_ROW]
    assert (series.state, series.since) == ("firing", EPOCH + timedelta(minutes=15))


def test_an_evaluation_ends_by_itself() -> None:
    hub = Hub(rule(LATE))
    hub.measure(3, {rules.FACTS_WAIT: one(1)})
    assert hub.row.stale_at - hub.row.evaluated_at == timedelta(seconds=evaluate.STALE_SECONDS)


def test_a_rule_lists_its_worst_series_and_says_that_there_are_more() -> None:
    hub = Hub(rule("agent-hub-github-hook-silent"))
    count = evaluate.SERIES_MAX + 5
    silent = {labels_of({"owner": f"org-{index:02}"}): 1801.0 + index for index in range(count)}
    hub.measure(0, {rules.SILENT: silent})
    listed = [row for row in hub.rows.values() if row.labels != evaluate.RULE_ROW]
    assert sorted(row.value or 0 for row in listed) == [1801.0 + index for index in range(5, count)]
    assert (hub.row.state, hub.row.listed, hub.row.reason) == ("firing", True, rules.MORE_SERIES)
    # those already listed stay, whatever becomes worse
    hub.measure(1, {rules.SILENT: {labels: 5000.0 - value for labels, value in silent.items()}})
    kept = {row.labels for row in hub.rows.values() if row.labels != evaluate.RULE_ROW}
    assert kept == {row.labels for row in listed}
    few = dict(list(silent.items())[:2])
    hub.measure(2, {rules.SILENT: few})
    assert len(hub.rows) == 3
    assert (hub.row.listed, hub.row.reason) == (False, None)


def test_a_rule_that_left_the_catalogue_leaves_the_list() -> None:
    hub = Hub(rule(LATE))
    hub.measure(0, {rules.FACTS_WAIT: one(1)})
    before = dict(hub.rows)
    rows = evaluate.evaluate([], rules.Inputs(None, {}, rules.Devices()), before, EPOCH + timedelta(minutes=1))
    assert [(row.rule, row.listed) for row in rows] == [(LATE, False)]
    assert evaluate.changed(before, rows)


def test_only_a_new_state_a_reason_or_a_place_in_the_list_is_a_change() -> None:
    hub = Hub(rule(LATE))
    steps = [(1, True), (2, False), (200, True), (300, False), (5, True), (5, False), (None, True), (None, False)]
    for minute, (value, expected) in enumerate(steps):
        before = dict(hub.rows)
        now = EPOCH + timedelta(minutes=minute)
        named = {} if value is None else {rules.FACTS_WAIT: one(value)}
        rows = hub.judge(now, rules.Inputs(Figures(now.timestamp(), frozenset(), named), {}, rules.Devices()))
        assert evaluate.changed(before, rows) is expected, (minute, value)


# --- arithmetic -------------------------------------------------------------------------------------------------------


def test_a_counter_that_restarts_with_its_process_still_counts() -> None:
    samples = [(0.0, 7.0), (60.0, 9.0), (120.0, 1.0), (180.0, 4.0)]
    # 2 before the restart, 1 with it and 3 after it
    assert increase(samples, 180, 181) == pytest.approx(6 * (180 + 1) / 180)
    assert increase([(0.0, 5.0)], 60, 600) is None
    assert increase([(0.0, 5.0), (60.0, 5.0)], 60, 600) == 0
    hub = Hub(rule(WAITS))
    lane = labels_of({"identity": "installation:1", "resource": "core", "lane": "write"})
    for minute, value in enumerate((3, 3, 1)):  # the hub restarted and one wait came since
        hub.measure(minute, {rules.QUOTA_WAITS: {lane: value}})
    assert hub.firing() == [dict(lane)]


def test_the_growth_reaches_as_far_into_the_window_as_the_samples_do() -> None:
    steady = [(float(at), at / 6) for at in range(600, 1260, 60)]
    assert increase(steady, 1200, 600) == pytest.approx(100)  # one sample every minute, the window full
    # a window the samples do not fill is extended by half a distance on each side only
    assert increase(steady, 1200, 6000) == pytest.approx(105)
    assert increase(steady[:3], 1200, 1200) == pytest.approx(30)
    # a counter that began at zero has not grown before
    assert increase([(60.0, 0.0), (120.0, 10.0)], 120, 100) == pytest.approx(10)


def test_the_percentile_is_linear_within_its_bucket() -> None:
    assert quantile(0.95, [(0.1, 0), (0.25, 10), (math.inf, 10)]) == pytest.approx(0.2425)
    assert quantile(0.95, [(0.1, 1), (math.inf, 10)]) == 0.1
    assert quantile(0.95, [(0.1, 0), (math.inf, 0)]) is None
    assert quantile(0.95, [(0.1, 5), (0.2, 5)]) is None
    assert quantile(0.95, [(math.inf, 5)]) is None


def test_a_route_without_a_read_in_the_window_has_no_percentile() -> None:
    hub = Hub(rule("agent-hub-pulls-read-slow"))
    buckets = {labels_of({"route": "summary", "le": bound}): 3.0 for bound in ("0.1", "+Inf")}
    for minute in range(2):
        hub.measure(minute, {rules.BUCKETS: buckets})
    assert (hub.row.state, hub.row.value) == ("ok", None)


def test_the_text_of_the_figures_is_read_as_it_is_written() -> None:
    text = (
        "# HELP a_total What it counts.\n# TYPE a_total counter\n"
        'a_total{route="/v1/x y",sql="say \\"a\\" \\\\ b\\nc"} 3\na_total 1.5e3\nother{x="1"} 9\n'
        "# TYPE agent_hub_textfile_timestamp_seconds gauge\nagent_hub_textfile_timestamp_seconds 12.5\n"
    )
    found = parse(text, {"a_total"})
    assert found is not None
    assert found.at == 12.5
    assert set(found.named) == {"a_total", "agent_hub_textfile_timestamp_seconds"}
    assert found.series == {"a_total": {labels_of({"route": "/v1/x y", "sql": 'say "a" \\ b\nc'}): 3, (): 1500}}
    assert found.of("missing") == {}
    assert parse("a_total 1\n", {"a_total"}) is None
    assert parse("", {"a_total"}) is None


def test_series_are_grouped_by_their_labels() -> None:
    series = {labels_of({"a": "1", "b": str(index)}): float(index) for index in range(4)}
    assert grouped(series, ("a",)) == {(("a", "1"),): 3}
    assert grouped(series, (), "min") == {(): 0}
    assert grouped(series, (), "sum") == {(): 6}


def kept_of(metric: str, series: dict[str, dict[tuple[tuple[str, str], ...], float]]) -> dict[str, float]:
    """What is kept of `metric` from one measurement of `series`, by the first label value of each series."""
    [kept] = [kept for kept in rules.KEPT if kept.metric == metric]
    figures = Figures(0.0, frozenset(series), series)
    return {labels[0][1]: value for labels, value in kept.values(figures).items()}


def test_only_the_longest_durations_over_their_maximum_are_kept_with_it() -> None:
    limit = maximum.DEFAULT_SECONDS
    many = {labels_of({"route": f"/v1/{index:03}"}): limit + index / 1000 for index in range(400)}
    measured = {rules.REQUESTS: many, rules.REQUEST_LIMITS: dict.fromkeys(many, limit)}
    picked = kept_of(rules.REQUESTS, measured)
    assert len(picked) == rules.OVER_KEPT
    assert min(picked.values()) == pytest.approx(limit + 0.2)
    assert kept_of(rules.REQUEST_LIMITS, measured) == dict.fromkeys(picked, limit)
    # each series by its own maximum: one within a higher one is not kept, one over a lower one is, and a duration of
    # exactly its maximum or without one is within it
    routes = {"held": (2 * limit, 3 * limit), "low": (limit / 2, limit / 4), "bound": (limit, limit)}
    durations = {labels_of({"route": route}): seconds for route, (seconds, _) in routes.items()}
    maxima = {labels_of({"route": route}): most for route, (_, most) in routes.items()}
    unsaid = {**durations, labels_of({"route": "unsaid"}): 9 * limit}
    both = {rules.REQUESTS: unsaid, rules.REQUEST_LIMITS: maxima}
    assert kept_of(rules.REQUESTS, both) == {"low": limit / 2}
    assert kept_of(rules.REQUEST_LIMITS, both) == {"low": limit / 4}
    owners = {labels_of({"owner": owner, "statement": "s"}): 2 * limit for owner in ("GET /v1/x", "job a.b")}
    statements = {rules.STATEMENTS: owners, rules.STATEMENT_LIMITS: dict.fromkeys(owners, limit)}
    assert kept_of(rules.STATEMENTS, statements) == {"GET /v1/x": 2 * limit}
    assert kept_of(rules.STATEMENT_LIMITS, statements) == {"GET /v1/x": limit}


def test_a_request_is_judged_by_the_largest_maximum_of_its_window() -> None:
    hub = Hub(rule("agent-hub-request-over-budget"))
    labels = labels_of({"method": "GET", "route": "/v1/x", "kind": "plain"})
    limit = maximum.DEFAULT_SECONDS
    hub.measure(0, {rules.REQUESTS: {labels: 2 * limit}, rules.REQUEST_LIMITS: {labels: limit}})
    assert hub.firing() == [dict(labels)]
    assert (hub.row.state, hub.row.value) == ("firing", 2 * limit)
    # a quiet minute later the request is still the longest of its 15 minutes
    hub.measure(1, {rules.REQUESTS: {labels: limit / 10}, rules.REQUEST_LIMITS: {labels: limit}})
    assert hub.firing() == [dict(labels)]
    # its endpoint got a higher maximum since: the request is within the largest one of the window
    hub.measure(2, {rules.REQUESTS: {labels: limit / 10}, rules.REQUEST_LIMITS: {labels: 3 * limit}})
    assert (hub.firing(), hub.row.state, hub.row.value) == ([], "ok", None)


def test_a_statement_whose_text_is_not_known_any_more_is_left_out() -> None:
    hub = Hub(rule("agent-hub-statement-over-budget"))
    labels = labels_of({"owner": "GET /v1/x", "statement": "0123456789ab"})
    limit = maximum.DEFAULT_SECONDS
    over = {rules.STATEMENTS: {labels: 2 * limit}, rules.STATEMENT_LIMITS: {labels: limit}}
    hub.measure(0, {**over, rules.STATEMENT_INFO: {}})
    assert hub.row.state == "ok"
    hub.measure(1, {**over, rules.STATEMENT_INFO: {labels_of({"statement": "0123456789ab", "sql": "SELECT ?"}): 1}})
    assert hub.firing() == [{**dict(labels), "sql": "SELECT ?"}]
