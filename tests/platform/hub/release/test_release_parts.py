"""U-HUB-release (contracts/changes/LISTS-RELEASE.md): the overview of a release with its lists in short, each with its
total, and the pages of one list. The short list of the checks begins with those that did not pass and never exceeds
`limit`; the page of the checks says whole what a person confirms with the approval, and the hub decides over all of
them.

Red on the old state: the hub refused every one of the parameters."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.release import exception, parts
from agent_hub.release.exception import Check, Found
from agent_hub.release.rules import Rules
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import pull
from tests.platform.hub.personacts.support import worked_out
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    Device,
    check,
    overview_row,
    red_checks,
    release_pull,
    scene_release,
)
from tests.platform.hub.release.test_release_exception import Release

OTHER = "1" * 40
PULLS = list(range(1900, 1875, -1))
HUB = [f"202612240930{n:02d}_name" for n in range(12)]
RUNNER = ["0001_a", "0002_b"]
SWITCHES = [f"switch_{n:02d}" for n in range(11)]
CONFIRMED = ("checks_state", "open", "exception", "lock", "own")
COUNTS = ("checks_total", "checks_not_passed", "open_total")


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
    found, totals = [], []
    before: dict[str, str] = {}
    for _ in range(50):
        body = read(checkpoints, part=part, limit=str(limit), **before)
        confirmed = CONFIRMED if part == "checks" else ()
        assert set(body) == {"pull", "head", "base", "read_at", "part", part, "total", "next_before", *confirmed}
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
    assert body["migrations_total"] == 14
    assert (body["switches"], body["switches_total"]) == (SWITCHES[:10], 11)
    assert body["checks"] == whole["checks"][:10]
    assert [body[name] for name in COUNTS] == [15, 0, 0]
    same = ("pull", "head", "base", "read_at", *CONFIRMED)
    own = {**whole["own"], "conditions_total": 0}  # `test_release_own` has an offer with conditions
    assert {name: body[name] for name in same} == {name: whole[name] for name in same} | {"own": own}
    assert set(body) - set(whole) == {"migrations_total", "switches_total", *COUNTS}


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


def test_the_hub_decides_over_every_check_and_the_short_list_has_ten(checkpoints: Checkpoints) -> None:
    """14 checks did not pass: the short list has 10 of them, an exception that names only these is refused, and the
    page of the checks names all 14, with which the approval passes."""
    release = Release(checkpoints)
    for n in range(12):
        check(checkpoints, f"red {n:02d}", "failure", id=100 + n)
    whole, short = read(checkpoints), read(checkpoints, limit="10")
    assert len(whole["open"]) == 14
    assert [item["state"] for item in short["checks"]] == ["failed"] * 10
    assert [item["name"] for item in short["checks"]] == short["open"] == whole["open"][:10]
    assert [short[name] for name in COUNTS] == [15, 14, 14]
    assert (short["checks_state"], short["lock"]) == (whole["checks_state"], whole["lock"]) == ("red", "checks_red")
    assert short["exception"] == {"reason": None, "checks": [], "checks_total": 0}
    assert release.reason(release.give()) == "checks_red"
    assert release.reason(release.give(exception=short["open"])) == exception.MISMATCH
    page = read(checkpoints, part="checks", limit="10")
    assert {name: page[name] for name in CONFIRMED} == {name: whole[name] for name in CONFIRMED}
    status, body = release.give(exception=page["open"])
    assert status == 200, body
    assert [item["name"] for item in release.stored()[0][4]] == whole["open"]


def test_the_names_github_requires_are_short_too_and_whole_on_the_page(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    names = [f"red {n:02d}" for n in range(12)]
    for n, name in enumerate(names):
        check(checkpoints, name, "failure", id=100 + n)
    overview_row(checkpoints, required=tuple(names))
    required = [f"platform / {name}" for name in names]
    held = read(checkpoints, limit="10")["exception"]
    assert held == {"reason": exception.REQUIRED, "checks": required[:10], "checks_total": 12}
    page = read(checkpoints, part="checks", limit="1")
    assert page["exception"] == {"reason": exception.REQUIRED, "checks": required}
    assert release.reason(release.give(exception=page["open"])) == exception.REQUIRED


def test_a_check_that_waits_counts_as_not_passed(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    red_checks(checkpoints)
    check(checkpoints, "wait", None, status="queued", id=200)
    check(checkpoints, "docs", "skipped", id=201)
    body = read(checkpoints, limit="10")
    assert [item["state"] for item in body["checks"]] == ["failed", "failed", "running", "skipped", *["passed"] * 6]
    assert [body[name] for name in COUNTS] == [20, 3, 3]


def test_the_checks_github_requires_come_before_the_other_passed_ones(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    overview_row(checkpoints, required=("job 13", "job 14"))
    names = [item["name"] for item in read(checkpoints, limit="3")["checks"]]
    assert names == ["platform / job 13", "platform / job 14", "platform / job 00"]
    assert len(read(checkpoints, limit="1")["checks"]) == 1


def test_the_short_list_stays_short_while_nobody_knows_what_github_requires(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET required = NULL, rules_read_at = NULL WHERE number = %s", NUMBER
    )
    body = read(checkpoints, limit="10")
    assert (len(body["checks"]), body["checks_total"]) == (10, 15)


def test_the_order_of_the_short_list() -> None:
    skipped = tuple(Check(f"skipped {n}", "skipped", n, f"skipped {n}") for n in range(1, 4))
    passed = tuple(Check(f"a {n}", "passed", n, f"a {n}") for n in range(1, 4))
    gate = Check("release gate", "passed", None, "release gate")
    rules = Rules(("a 3",), datetime(2026, 12, 26, tzinfo=UTC))
    found = Found(HEAD, exception.RED, open=skipped, checks=(*skipped, *passed, gate), rules=rules)
    order = (*skipped, passed[2], gate, *passed[:2])
    assert [exception.shown(found, limit) for limit in (1, 5, 50)] == [order[:1], order[:5], order]
    failed = Check("z", "failed", 9, "z")
    red = Found(HEAD, exception.RED, open=(failed,), checks=(failed, *found.checks), rules=rules)
    assert exception.shown(red, 3) == (failed, passed[2], gate)
    assert (exception.not_passed(red.checks), exception.not_passed(found.checks)) == (1, 0)


# --- nothing read, nothing asked ---


def test_a_pair_the_hub_has_not_read_names_no_total(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    release_pull(checkpoints, head=OTHER)
    short = read(checkpoints, limit="10")
    names = ("read_at", "pulls", "pulls_total", "migrations", "migrations_total", "switches", "switches_total")
    assert [short[name] for name in names] == [None] * 7
    assert (short["checks"], short["checks_total"]) == ([], 0)
    for part in ("pulls", "migrations", "switches"):
        body = read(checkpoints, part=part)
        assert (body["head"], body[part], body["total"], body["next_before"]) == (OTHER, None, None, None)
    body = read(checkpoints, part="checks")
    assert (body["checks"], body["total"], body["next_before"]) == ([], 0, None)


def test_a_closed_release_names_no_check_and_still_what_it_brought(checkpoints: Checkpoints) -> None:
    filled(checkpoints)
    release_pull(checkpoints, state="closed")
    Device(checkpoints.outbox.desk, UUID(str(checkpoints.scene.wg)))  # the offers are those of a deploy target
    worked_out(checkpoints.outbox.hub)
    right = {"account_id": None, "role": None, "read_at": None, "reason": "account_unknown"}
    own: dict[str, Any] = {"act": "rollout", "refusal": "not_merged", "conditions": [], "right": right, "node_id": None}
    confirmed: dict[str, Any] = {
        "checks_state": "unread",
        "open": [],
        "exception": None,
        "lock": "not_open",
        "own": own,
    }
    short = read(checkpoints, limit="10")
    # closed without a merge: nothing the asking person could give, neither the merge nor its rollout
    confirmed["own"] = {**own, "right": short["own"]["right"]}
    counted = {**confirmed["own"], "conditions_total": 0}
    assert {name: short[name] for name in CONFIRMED} == {**confirmed, "own": counted}
    assert [short["checks"], *(short[name] for name in COUNTS)] == [[], 0, 0, 0]
    assert (len(short["pulls"]), short["pulls_total"], short["migrations_total"]) == (10, 1200, 14)
    page = read(checkpoints, part="checks", limit="10")
    assert {name: page[name] for name in CONFIRMED} == confirmed
    assert (page["head"], page["checks"], page["total"], page["next_before"]) == (HEAD, [], 0, None)


@pytest.mark.parametrize("params", [{}, {"limit": "10"}, {"part": "checks"}], ids=str)
def test_the_checks_are_those_of_the_head_the_answer_names(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, params: dict[str, str]
) -> None:
    """The head moves between the answer's statements. Red without the snapshot: the old head with the new one's
    checks and lock."""
    filled(checkpoints)
    original = exception.read

    def late(*args: Any, **options: Any) -> Found | None:
        monkeypatch.setattr(exception, "read", original)
        release_pull(checkpoints, head=OTHER)
        return original(*args, **options)

    monkeypatch.setattr(exception, "read", late)
    old, new = read(checkpoints, **params), read(checkpoints, **params)
    shown = int(params.get("limit", 15))  # a list with a limit is cut to it
    assert (old["head"], len(old["checks"]), old["checks_state"]) == (HEAD, shown, exception.GREEN)
    assert (new["head"], new["checks"]) == (OTHER, [])


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        ({"part": "files"}, ["/part"]),
        ({"before": "AAAA"}, ["/part"]),
        ({"part": "checks", "before": "*"}, ["/before"]),
        ({"part": "checks", "before": "AAAA"}, ["/before"]),  # names no entry
        ({"part": "checks", "before": "A" * (parts.CURSOR_MAX + 4)}, ["/before"]),  # well formed but too long
        ({"part": ""}, ["/part"]),
        ({"part": "checks", "before": ""}, ["/before"]),
        ({"limit": ""}, None),
        ({"part": "checks", "limit": ""}, None),
        ({"limit": "0"}, None),
        ({"part": "checks", "limit": "201"}, None),
        ({"limit": "1" * 4301}, None),  # Python refuses to convert it: once a 500
    ],
    ids=lambda value: str(value)[:60],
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


def walked(items: list[tuple[bytes, str]], limit: int) -> list[list[str]]:
    """The names of every page, each cursor read as the hub reads it."""
    found, asked = [], parts.Asked(limit)
    while True:
        names, following = parts.page(items, asked)
        found.append(names)
        if following is None:
            return found
        assert len(following) <= parts.CURSOR_MAX
        following_page = parts.asked("checks", following, str(limit))
        assert following_page is not None
        asked = following_page


@pytest.mark.parametrize("limit", [1, 2, 5])
def test_long_names_alike_at_the_start_come_in_the_order_of_the_whole_names(limit: int) -> None:
    """Red with the hash in the key: names alike in their first 150 bytes were ordered by it."""
    start = "ü" * 75
    names = [start, *(f"{start}{'x' * 1900}{n:02d}" for n in range(8)), start + "y", "ü" * 76]
    items = [(parts.key(4, name), name) for name in reversed(names)]
    found = walked(items, limit)
    assert [name for page in found for name in page] == sorted(names)
    assert {len(page) for page in found[:-1]} <= {limit}


def test_a_long_name_that_is_gone_leaves_no_other_out() -> None:
    names = [f"{'a' * 150}{n}" for n in range(4)]
    items = [(parts.key(4, name), name) for name in names]
    _first, following = parts.page(items, parts.Asked(2))
    asked = parts.asked("checks", following, "50")
    assert asked is not None
    assert parts.page(items, asked) == (names[2:], None)
    # the entry of the cursor went: the names it cannot be told from come once more
    assert parts.page([items[0], *items[2:]], asked) == ([names[0], *names[2:]], None)


def test_the_order_of_the_keys_is_that_of_the_names() -> None:
    names = ["a", "ab", "a b", "b", "ä", "Z", "a" * 149, "a" * 150, "a" * 151]
    assert sorted(names) == sorted(names, key=lambda name: parts.key(0, name))
    assert parts.key(0, "z") < parts.key(1, "a")
