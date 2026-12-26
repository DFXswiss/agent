"""U-HUB-release (contracts/changes/LISTS-RELEASE.md): the overview of a release with its lists in short, each with its
total, and the pages of one list. What a person confirms with the approval is never cut: every check that did not pass,
the release gate and every check GitHub requires.

Red on the old state: the hub refused every one of the parameters."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.release import exception, parts
from agent_hub.release.exception import Check, Found
from agent_hub.release.rules import Rules
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import pull
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    check,
    overview_row,
    pull_facts,
    red_checks,
    release_pull,
    scene_release,
)

OTHER = "1" * 40
PULLS = list(range(1900, 1875, -1))
HUB = [f"202612240930{n:02d}_name" for n in range(12)]
RUNNER = ["0001_a", "0002_b"]
SWITCHES = [f"switch_{n:02d}" for n in range(11)]


def read(checkpoints: Checkpoints, **params: Any) -> dict[str, Any]:
    browser = checkpoints.scene.writer.browser
    asked = {"repo": "DFXswiss/agent", "number": NUMBER, **params}
    status, body = error(browser.get(f"/v1/workgroups/{checkpoints.scene.wg}/release-overview", params=asked))
    assert status == 200, body
    return dict(body)


def filled(checkpoints: Checkpoints) -> None:
    """The release pull request with 25 pull requests of 1,200, 14 migrations, 11 switches and 15 checks that passed."""
    scene_release(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET contained = %s, contained_total = 1200, migrations = %s::jsonb, switches = %s"
        " WHERE number = %s",
        PULLS,
        json.dumps({"hub": HUB, "runner": RUNNER}),
        SWITCHES,
        NUMBER,
    )
    for n in range(15):
        check(checkpoints, f"job {n:02d}", "success", id=n + 1)


def pages(checkpoints: Checkpoints, part: str, limit: int) -> tuple[list[Any], list[Any]]:
    """The entries of every page of a list, and the total each page names."""
    found, totals, before = [], [], {}
    for _ in range(50):
        body = read(checkpoints, part=part, limit=str(limit), **before)
        assert set(body) == {"pull", "head", "base", "read_at", "part", part, "total", "next_before"}
        assert (body["pull"], body["head"], body["base"], body["part"]) == (NUMBER, HEAD, BASE, part)
        entries = body[part]
        if part == "migrations":
            assert [item["series"] for item in entries] == ["hub", "runner"]
            entries = [name for item in entries for name in item["names"]]
        assert len(entries) <= limit
        found += entries
        totals.append(body["total"])
        if body["next_before"] is None:
            return found, totals
        assert len(entries) == limit
        before = {"before": body["next_before"]}
    raise AssertionError("no last page")


def test_the_lists_in_short_name_their_totals(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    pull(checkpoints, PULLS[0])
    whole, body = read(checkpoints), read(checkpoints, limit="10")
    assert body["pulls"] == whole["pulls"][:10]
    assert body["pulls"][0]["title"] is not None
    assert body["pulls_total"] == whole["pulls_total"] == 1200
    assert body["migrations"] == [
        {"series": "hub", "names": HUB[:10], "total": 12},
        {"series": "runner", "names": [], "total": 2},
    ]
    assert (body["switches"], body["switches_total"]) == (SWITCHES[:10], 11)
    assert (body["checks"], body["checks_total"]) == (whole["checks"][:10], 15)
    same = ("pull", "head", "base", "read_at", "checks_state", "open", "exception", "lock")
    assert {name: body[name] for name in same} == {name: whole[name] for name in same}
    assert set(body) - set(whole) == {"switches_total", "checks_total"}


def test_without_a_parameter_the_answer_stays_whole(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    body = read(checkpoints)
    assert (len(body["pulls"]), len(body["switches"]), len(body["checks"])) == (25, 11, 15)
    assert body["migrations"] == [{"series": "hub", "names": HUB}, {"series": "runner", "names": RUNNER}]


@pytest.mark.parametrize("limit", [1, 4, 50])
def test_the_pages_hold_every_entry_once_in_the_order_of_the_overview(checkpoints: Checkpoints, limit: int) -> None:
    filled(checkpoints)
    red_checks(checkpoints)
    whole = read(checkpoints)
    assert pages(checkpoints, "pulls", limit) == (whole["pulls"], [1200] * -(-25 // limit))
    assert pages(checkpoints, "migrations", limit) == (HUB + RUNNER, [14] * -(-14 // limit))
    assert pages(checkpoints, "switches", limit) == (SWITCHES, [11] * -(-11 // limit))
    assert pages(checkpoints, "checks", limit) == (whole["checks"], [18] * -(-18 // limit))


def test_a_page_without_a_limit_holds_fifty(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    for n in range(51):
        check(checkpoints, f"job {n:02d}", "success", id=n + 1)
    body = read(checkpoints, part="checks")
    assert (len(body["checks"]), body["total"], body["next_before"] is None) == (50, 51, False)


def test_an_entry_that_goes_between_two_pages_hides_no_other(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    first = read(checkpoints, part="switches", limit="3")
    checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET switches = %s WHERE number = %s", SWITCHES[1:], NUMBER
    )
    rest = read(checkpoints, part="switches", limit="50", before=first["next_before"])
    assert rest["switches"] == SWITCHES[3:]


# --- what a person confirms ---


def test_no_check_that_did_not_pass_is_cut(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    for n in range(12):
        check(checkpoints, f"red {n:02d}", "failure", id=100 + n)
    check(checkpoints, "wait", None, status="queued", id=200)
    pull_facts(checkpoints, gate="failure", checks="failure", red_checks=True)
    whole, body = read(checkpoints), read(checkpoints, limit="1")
    assert body["open"] == whole["open"]
    assert set(body["open"]) <= {item["name"] for item in body["checks"]}
    assert body["checks"] == [item for item in whole["checks"] if item["state"] != "passed"]
    assert body["checks_total"] == len(whole["checks"])


def test_a_check_github_requires_is_never_cut(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    overview_row(checkpoints, required=("job 13", "job 14"))
    names = [item["name"] for item in read(checkpoints, limit="3")["checks"]]
    assert names == ["platform / job 00", "platform / job 13", "platform / job 14"]
    assert len(read(checkpoints, limit="1")["checks"]) == 2


def test_every_check_is_named_while_nobody_knows_what_github_requires(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET required = NULL, rules_read_at = NULL WHERE number = %s", NUMBER
    )
    body = read(checkpoints, limit="10")
    assert (len(body["checks"]), body["checks_total"]) == (15, 15)


def test_the_short_list_keeps_what_an_exception_names_and_the_release_gate() -> None:
    skipped = tuple(Check(f"skipped {n}", "skipped", n, f"skipped {n}") for n in range(1, 4))
    gate = Check("release gate", "passed", None, "release gate")
    passed = tuple(Check(f"z {n}", "passed", n, f"z {n}") for n in range(1, 4))
    rules = Rules((), datetime(2026, 12, 26, tzinfo=UTC))
    found = Found(HEAD, exception.RED, open=skipped, checks=(*skipped, gate, *passed), rules=rules)
    assert exception.shown(found, 1) == (*skipped, gate)
    assert exception.shown(found, 5) == (*skipped, gate, passed[0])
    assert exception.shown(found, 50) == found.checks


# --- nothing read, nothing asked ---


def test_a_pair_the_hub_has_not_read_names_no_total(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    release_pull(checkpoints, head=OTHER)
    short = read(checkpoints, limit="10")
    names = ("read_at", "pulls", "pulls_total", "migrations", "switches", "switches_total")
    assert [short[name] for name in names] == [None] * 6
    assert (short["checks"], short["checks_total"]) == ([], 0)
    for part in ("pulls", "migrations", "switches"):
        body = read(checkpoints, part=part)
        assert (body["head"], body[part], body["total"], body["next_before"]) == (OTHER, None, None, None)
    body = read(checkpoints, part="checks")
    assert (body["checks"], body["total"], body["next_before"]) == ([], 0, None)


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        ({"part": "files"}, ["/part"]),
        ({"before": "AAAA"}, ["/part"]),
        ({"part": "checks", "before": "*"}, ["/before"]),
        ({"limit": "0"}, None),
        ({"part": "checks", "limit": "201"}, None),
    ],
)
def test_a_malformed_parameter_is_refused(
    checkpoints: Checkpoints, params: dict[str, str], pointers: list[str] | None
) -> None:
    scene_release(checkpoints)
    asked = {"repo": "DFXswiss/agent", "number": NUMBER, **params}
    path = f"/v1/workgroups/{checkpoints.scene.wg}/release-overview"
    status, body = error(checkpoints.scene.writer.browser.get(path, params=asked, extensions=NOT_CONTRACT))
    assert (status, body["error"]) == (400, "request_invalid")
    assert pointers is None or body["detail"]["pointers"] == pointers


def test_a_page_asks_for_the_right_to_read_and_for_the_release(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    pull(checkpoints, 1829)
    path = f"/v1/workgroups/{checkpoints.scene.wg}/release-overview"
    asked = {"repo": "DFXswiss/agent", "number": NUMBER, "part": "pulls"}
    assert checkpoints.scene.stranger.browser.get(path, params=asked).status_code in (403, 404)
    assert checkpoints.scene.writer.browser.get(path, params={**asked, "number": 1829}).status_code == 404


def test_a_cursor_fits_the_contract_and_tells_long_names_apart() -> None:
    long = "ü" * 2100
    one, two = parts.key(4, long + "a"), parts.key(4, long + "b")
    assert one != two
    found, following = parts.page([(one, "a"), (two, "b")], parts.Asked(1))
    assert following is not None
    assert len(following) <= 256
    asked = parts.asked("checks", following, "1")
    assert asked is not None
    rest, end = parts.page([(one, "a"), (two, "b")], asked)
    assert (sorted(found + rest), end) == (["a", "b"], None)


def test_the_order_of_the_keys_is_that_of_the_names() -> None:
    names = ["a", "ab", "a b", "b", "ä", "Z", "a" * 149, "a" * 150]
    assert sorted(names) == sorted(names, key=lambda name: parts.key(0, name))
    assert parts.key(0, "z") < parts.key(1, "a")
