"""U-RUN-github (pull request records, switch `records_decide`): the device reads the review facts of a head from the
hub (`agent_runner.github.review_records`) and applies the answer; the facts of the label `ci` take Review 1 from
the hub's record while the records decide (`label_ci.read_facts`). Both states of the switch, each with a head without
a record, a record of an earlier head and a hub out of reach: with the switch off nothing is read from the hub and the
comments decide as before; with it on a failed read counts no review."""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import label_ci, review_records
from agent_runner.sync.http import HubRefusal, HubTransportError

from .test_label_ci import review

REPO = "octo-org/hello"
HEAD = "a" * 40
EARLIER = "b" * 40
AT = "2026-12-23T10:00:00.000Z"
CLEAN = {"at": AT, "defects": 0, "model": None, "counts": True, "clean": True}
NO_RECORD = {
    "records": True,
    "head_sha": HEAD,
    "pull": {"number": 1, "head_sha": HEAD},
    "review1": None,
    "review2": None,
}
"""The hub's answer for a head without a record (also the current head when the record names an earlier one)."""
CONTEXT = SimpleNamespace(identity=None)


class Hub:
    """The device's hub client (`sync.runtime(context).client`): the answer per asked head, or an error to raise."""

    def __init__(self, answers: Mapping[str, Any] | Exception) -> None:
        self.answers = answers
        self.calls: list[str] = []

    async def request(self, method: str, target: str, _body: Any = None) -> Any:
        self.calls.append(f"{method} {target}")
        if isinstance(self.answers, Exception):
            raise self.answers
        head = target.partition("?")[0].rsplit("/", 1)[1]
        return self.answers[head]


@pytest.fixture(autouse=True)
def switch_off() -> Iterator[None]:
    """Every test starts with the switch as a hub with it off publishes it."""
    review_records.PUBLISHED[0] = False
    yield
    review_records.PUBLISHED[0] = False
    review_records.ASKS[0] = False
    review_records.NAMES_BASE[0] = False


def use(monkeypatch: pytest.MonkeyPatch, answers: Mapping[str, Any] | Exception, *, switch: bool, api: int = 14) -> Hub:
    hub = Hub(answers)
    monkeypatch.setattr(review_records, "runtime", lambda _context: SimpleNamespace(client=hub))
    review_records.publish({"limits": {"api": api, "records_decide": switch}})
    return hub


def read(head: str = HEAD, number: int | None = 1) -> review_records.Reviews:
    return asyncio.run(review_records.read(CONTEXT, REPO, head, number))


# -- the switch -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("desired", "on"),
    [
        ({"limits": {"records_decide": True}}, True),
        ({"limits": {"records_decide": False}}, False),
        ({"limits": {"records_decide": "true"}}, False),
        ({"limits": {"api": 12}}, False),  # an older hub names none
        ({"limits": None}, False),
        (None, False),
    ],
)
def test_the_switch_is_on_only_when_the_device_state_names_it_true(desired: Any, on: bool) -> None:
    review_records.publish(desired)
    assert review_records.published() is on


@pytest.mark.parametrize(
    "answers",
    [
        {HEAD: NO_RECORD, EARLIER: NO_RECORD},
        {HEAD: NO_RECORD, EARLIER: {**NO_RECORD, "head_sha": EARLIER, "review1": CLEAN}},
        HubTransportError("unreachable"),
    ],
)
def test_with_the_switch_off_nothing_is_read_and_the_comments_decide(
    monkeypatch: pytest.MonkeyPatch, answers: Any
) -> None:
    """A head without a record, a record of an earlier head and a hub out of reach: the hub is not asked."""
    hub = use(monkeypatch, answers, switch=False)
    assert read() == review_records.COMMENTS
    assert read(EARLIER) == review_records.COMMENTS
    assert hub.calls == []


# -- the switch on ----------------------------------------------------------------------------------------------------


def test_the_hub_names_the_review_facts_of_the_head(monkeypatch: pytest.MonkeyPatch) -> None:
    second = {"at": AT, "defects": 1, "model": "model-two", "counts": True, "clean": False}
    reviewed = {**NO_RECORD, "review1": CLEAN, "review2": second}
    hub = use(monkeypatch, {HEAD: reviewed}, switch=True)
    found = read()
    assert hub.calls == [f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1"]
    assert (found.records, found.unread, found.pull, found.current) == (True, None, 1, HEAD)
    assert found.review1 == review_records.Run(at=AT, defects=0, model=None, counts=True, clean=True)
    assert (found.clean(1), found.clean(2)) == (True, False)
    read(number=None)
    assert hub.calls[-1] == f"GET /v1/device/core-reviews/{REPO}/{HEAD}"


def test_a_head_without_a_record_and_a_record_of_an_earlier_head_count_no_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earlier = {**NO_RECORD, "head_sha": EARLIER, "review1": CLEAN}
    use(monkeypatch, {HEAD: NO_RECORD, EARLIER: earlier}, switch=True)
    assert (read().records, read().clean(1)) == (True, False)
    assert read(EARLIER).clean(1) is True  # the record counts for its own head only
    no_pull = {"records": True, "head_sha": HEAD, "pull": None, "review1": None, "review2": None}
    use(monkeypatch, {HEAD: no_pull}, switch=True)
    assert (read(number=None).pull, read(number=None).clean(1)) == (None, False)


@pytest.mark.parametrize("reason", ["switch", "not_core"])
def test_the_hub_lets_the_comments_decide(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    use(monkeypatch, {HEAD: {"records": False, "reason": reason}}, switch=True)
    assert read() == review_records.COMMENTS


@pytest.mark.parametrize(
    ("answers", "why"),
    [
        (HubTransportError("unreachable"), review_records.UNREACHABLE),
        (HubRefusal(503, "unavailable"), review_records.REFUSED.format(code="unavailable")),
        (HubRefusal(404, "not_found"), review_records.REFUSED.format(code="not_found")),
        ({HEAD: {"records": False, "reason": "other"}}, review_records.BROKEN),
        ({HEAD: {**NO_RECORD, "head_sha": EARLIER}}, review_records.BROKEN),  # the answer of another head
        ({HEAD: {**NO_RECORD, "review1": {**CLEAN, "defects": -1}}}, review_records.BROKEN),
        ({HEAD: {**NO_RECORD, "review1": {**CLEAN, "at": "yesterday"}}}, review_records.BROKEN),
        ({HEAD: {**NO_RECORD, "review2": {**CLEAN, "model": "a b"}}}, review_records.BROKEN),
        ({HEAD: {**NO_RECORD, "review1": {**CLEAN, "clean": 1}}}, review_records.BROKEN),
        ({HEAD: {**NO_RECORD, "pull": {"number": 0, "head_sha": HEAD}}}, review_records.BROKEN),
        ({HEAD: [NO_RECORD]}, review_records.BROKEN),
    ],
)
def test_a_failed_read_counts_no_review_while_the_switch_is_on(
    monkeypatch: pytest.MonkeyPatch, answers: Any, why: str
) -> None:
    use(monkeypatch, answers, switch=True)
    found = read()
    assert (found.records, found.unread, found.clean(1), found.clean(2)) == (True, why, False, False)


MISSING_MODEL = {key: value for key, value in CLEAN.items() if key != "model"}


@pytest.mark.parametrize(
    "answer",
    [
        {"records": False, "reason": "switch", "pull": None},  # `reason-with-pull`: no decision for the comments
        {"records": False, "reason": ["switch"]},  # a reason of another type: no exception
        {"records": False},
        {"records": "false", "reason": "switch"},
        {**NO_RECORD, "review1": MISSING_MODEL},  # a run without its required `model`
        {**NO_RECORD, "review1": {**CLEAN, "extra": 1}},
        {**NO_RECORD, "extra": 1},
        {**NO_RECORD, "pull": {"number": 1, "head_sha": HEAD, "extra": 1}},
        {**NO_RECORD, "review2": {**CLEAN, "counts": False}},  # clean without counting
        {**NO_RECORD, "review2": {**CLEAN, "defects": 2}},  # clean with merge blockers
        {**NO_RECORD, "review2": {**CLEAN, "clean": False}},  # counts and no blocker, yet not clean
        {**NO_RECORD, "review1": {**CLEAN, "counts": False, "clean": False}},  # the hub always counts Review 1
        {**NO_RECORD, "review1": {**CLEAN, "defects": True}},
        {**NO_RECORD, "review1": {**CLEAN, "defects": 2**31}},
        {**NO_RECORD, "review1": {**CLEAN, "counts": 1}},
        {**NO_RECORD, "review1": {**CLEAN, "model": 5}},
        {**NO_RECORD, "review1": {**CLEAN, "at": "2026-99-99T99:99:99.000Z"}},  # no such time (`contracts/common.json`)
        {**NO_RECORD, "review1": {**CLEAN, "at": "2026-13-01T10:00:00.000Z"}},
        {**NO_RECORD, "review1": {**CLEAN, "at": "2026-12-32T10:00:00.000Z"}},
        {**NO_RECORD, "review2": {**CLEAN, "at": "2026-12-00T10:00:00.000Z"}},
        {**NO_RECORD, "review2": {**CLEAN, "at": "2026-12-23T24:00:00.000Z"}},
        {**NO_RECORD, "review2": {**CLEAN, "at": "2026-12-23T10:60:00.000Z"}},
        {**NO_RECORD, "review2": {**CLEAN, "at": "2026-12-23T10:00:60.000Z"}},
        {**NO_RECORD, "pull": {"number": 2, "head_sha": HEAD}},  # another pull request than the asked one
        {**NO_RECORD, "pull": {"number": True, "head_sha": HEAD}},
        {**NO_RECORD, "pull": {"number": 1, "head_sha": "aaaa"}},
        {**NO_RECORD, "pull": None, "review1": CLEAN},  # a run without a pull request
        {**NO_RECORD, "records": 1},
        {key: value for key, value in NO_RECORD.items() if key != "review2"},
        "records",
        None,
    ],
)
def test_an_answer_outside_the_contract_or_the_request_counts_no_review(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    """Every key and type of the answer is checked against the contract and the request: an answer that does not
    hold is `BROKEN` - never the comments, never an exception."""
    use(monkeypatch, {HEAD: answer}, switch=True)
    found = read()
    assert (found.records, found.unread, found.clean(1), found.clean(2)) == (True, review_records.BROKEN, False, False)


def test_the_time_is_read_by_the_contracts_own_pattern() -> None:
    """The runner copies the contract's patterns (it reads no contract at run time); this keeps the copy equal to
    `contracts/common.json#/$defs/time`."""
    common = json.loads((FIXTURES.parents[2] / "common.json").read_text(encoding="utf-8"))
    assert review_records.TIME_RE.pattern == common["$defs"]["time"]["pattern"]


def test_a_time_at_the_edges_of_its_ranges_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    for at in ("2026-01-01T00:00:00.000Z", "2026-12-31T23:59:59.999Z"):
        use(monkeypatch, {HEAD: {**NO_RECORD, "review1": {**CLEAN, "at": at}}}, switch=True)
        found = read()
        assert (found.unread, found.clean(1)) == (None, True)


def test_a_read_without_a_number_takes_only_the_pull_request_whose_current_head_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a number the hub answers for the pull request whose current head the asked one is
    (`contracts/api/device-core-reviews.response.json`): a pull request whose current head is another is `BROKEN`;
    an earlier head is read by its number."""
    moved = {**NO_RECORD, "review1": CLEAN, "pull": {"number": 1, "head_sha": EARLIER}}
    hub = use(monkeypatch, {HEAD: moved}, switch=True)
    found = read(number=None)
    assert (found.unread, found.clean(1)) == (review_records.BROKEN, False)
    found = read(number=1)
    assert (found.unread, found.current, found.clean(1)) == (None, EARLIER, True)
    assert [call.partition("?")[2] for call in hub.calls] == ["", "number=1"]
    use(monkeypatch, {HEAD: NO_RECORD}, switch=True)
    found = read(number=None)
    assert (found.unread, found.pull, found.current) == (None, 1, HEAD)


def test_whether_review_2_follows_is_asked_only_of_a_hub_that_answers_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1153, amendment of 2026-12-26: a hub of `limits.api` 16 is asked with `follows=1` about a named pull request
    and its answer must hold `review2_follows`; an older hub is not asked, and Review 2 holds as before."""
    after = {**NO_RECORD, "review1": CLEAN, "review2_follows": True}
    hub = use(monkeypatch, {HEAD: after}, switch=True, api=review_records.FOLLOWS_API)
    found = read()
    assert (found.unread, found.follows, found.clean(1)) == (None, True, True)
    assert hub.calls == [f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1&follows=1"]
    use(monkeypatch, {HEAD: {**after, "review2_follows": False}}, switch=True, api=review_records.FOLLOWS_API)
    assert (read().unread, read().follows) == (None, False)
    # asked, but not answered or answered outside the contract: nothing counts
    for answer in (NO_RECORD, {**after, "review2_follows": "true"}, {**after, "pull": None, "review1": None}):
        use(monkeypatch, {HEAD: answer}, switch=True, api=review_records.FOLLOWS_API)
        assert (read().unread, read().follows) == (review_records.BROKEN, None)
    # said of a head that is not the current one, it contradicts itself; an earlier head is read as before
    moved = {**after, "pull": {"number": 1, "head_sha": EARLIER}}
    use(monkeypatch, {HEAD: moved}, switch=True, api=review_records.FOLLOWS_API)
    assert (read().unread, read().follows) == (review_records.BROKEN, None)
    use(monkeypatch, {HEAD: {**moved, "review2_follows": False}}, switch=True, api=review_records.FOLLOWS_API)
    assert (read().unread, read().follows, read().clean(1)) == (None, False, True)
    # without a number and of an older hub the field is neither asked nor admitted
    hub = use(monkeypatch, {HEAD: NO_RECORD}, switch=True, api=review_records.FOLLOWS_API)
    assert (read(number=None).unread, read(number=None).follows) == (None, None)
    assert hub.calls[0] == f"GET /v1/device/core-reviews/{REPO}/{HEAD}"
    hub = use(monkeypatch, {HEAD: after}, switch=True)
    assert (read().unread, read().follows) == (review_records.BROKEN, None)
    assert hub.calls[0] == f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1"


def test_the_base_is_named_only_to_a_hub_that_compares_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hub of `limits.api` 18 is told the base GitHub names, with every sign of it quoted; an older one refuses the
    query and is asked as before, and a place that names no base asks without it."""
    after = {**NO_RECORD, "review2_follows": True}
    asked = f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1&follows=1"

    def calls(api: int, base: str | None) -> list[str]:
        hub = use(monkeypatch, {HEAD: after}, switch=True, api=api)
        found = asyncio.run(review_records.read(CONTEXT, REPO, HEAD, 1, base))
        assert (found.unread, found.follows) == (None, True)
        return hub.calls

    assert calls(review_records.BASE_API, "develop") == [f"{asked}&base=develop"]
    assert calls(review_records.BASE_API, "fix/a&b=c+d") == [f"{asked}&base=fix%2Fa%26b%3Dc%2Bd"]
    assert calls(review_records.BASE_API, None) == [asked]
    assert calls(review_records.BASE_API - 1, "develop") == [asked]


def test_a_number_out_of_range_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = use(monkeypatch, {HEAD: NO_RECORD}, switch=True)
    for number in (0, -1, 2**31, True):
        assert read(number=number).unread == review_records.BROKEN
    assert hub.calls == []


FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "fixtures" / "api" / "device-core-reviews.response"


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*/*.json")), ids=lambda path: f"{path.parent.name}-{path.stem}")
def test_the_device_reads_exactly_the_answers_the_contract_admits(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """The contract's fixtures: a valid answer is read as a decision (the pull request it names asked), an invalid one
    is `BROKEN`. An answer with `review2_follows` is the one to a device that asked for it."""
    answer = json.loads(path.read_text(encoding="utf-8"))
    api = review_records.FOLLOWS_API if "review2_follows" in answer else 14
    use(monkeypatch, {HEAD: answer}, switch=True, api=api)
    pull = answer.get("pull")
    found = read(number=pull["number"] if isinstance(pull, dict) else None)
    assert (found.unread is None) is (path.parent.name == "valid")
    if path.parent.name == "valid" and isinstance(pull, dict):
        assert read(number=pull["number"] + 1).unread == review_records.BROKEN  # the answer of another pull request


@pytest.mark.parametrize(
    ("why", "code"),
    [
        (review_records.UNREACHABLE, "unreachable"),
        (review_records.BROKEN, "broken"),
        (review_records.NO_HUB, "no_hub"),
        (review_records.REFUSED.format(code="not_found"), "refused"),
    ],
)
def test_the_reason_of_a_failed_read_has_a_short_code(why: str, code: str) -> None:
    assert review_records.unread_code(why) == code


def test_a_device_without_a_hub_connection_holds_while_the_switch_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review_records, "runtime", lambda _context: None)
    review_records.publish({"limits": {"records_decide": True}})
    assert read().unread == review_records.NO_HUB


# -- the start of a device: the switch not yet known ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answers", "records", "unread"),
    [
        ({HEAD: {"records": False, "reason": "switch"}}, False, None),  # the hub's switch is off
        ({HEAD: NO_RECORD}, True, None),  # the hub's switch is on: no comment counts, also before the device state
        ({HEAD: {**NO_RECORD, "review1": CLEAN}}, True, None),
        (HubTransportError("unreachable"), True, review_records.UNREACHABLE),
        (HubRefusal(404, "not_found"), True, review_records.REFUSED.format(code="not_found")),
    ],
)
def test_before_the_first_device_state_the_hub_decides(
    monkeypatch: pytest.MonkeyPatch, answers: Any, records: bool, unread: str | None
) -> None:
    """No window in which the comments decide while the hub's switch is on: a device that has not read its device
    state since its start asks the hub, and a failed read holds."""
    hub = use(monkeypatch, answers, switch=False)
    review_records.PUBLISHED[0] = None
    assert review_records.published() is None
    found = read()
    assert (found.records, found.unread) == (records, unread)
    assert hub.calls == [f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1"]


def test_a_device_that_is_not_enrolled_reads_the_comments_before_its_first_device_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a hub no switch can be on for the device."""
    monkeypatch.setattr(review_records, "runtime", lambda _context: None)
    review_records.PUBLISHED[0] = None
    assert read() == review_records.COMMENTS


# -- the facts of the label ci ----------------------------------------------------------------------------------------


class GitHub:
    """The GitHub client of the pre-check: the comments of the pull request (a clean Review 1 comment of the head)."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    async def items(self, path: str, max_pages: int) -> list[dict[str, Any]]:
        self.paths.append(path)
        return [review(kind="Bot", login="dfx-agent[bot]")]


PULL = {"labels": [], "head": {"sha": HEAD}}


def facts(github: GitHub) -> label_ci.Facts:
    reviews = functools.partial(review_records.read, CONTEXT)
    client: Any = github
    return asyncio.run(label_ci.read_facts(client, REPO, 1, "github.update_pull_request", pull=PULL, reviews=reviews))


@pytest.mark.parametrize(
    "answers", [{HEAD: NO_RECORD}, {HEAD: {**NO_RECORD, "review1": CLEAN}}, HubTransportError("unreachable")]
)
def test_with_the_switch_off_the_comments_name_review_1(monkeypatch: pytest.MonkeyPatch, answers: Any) -> None:
    hub, github = use(monkeypatch, answers, switch=False), GitHub()
    found = facts(github)
    assert (found.review1, found.records, hub.calls) == (True, False, [])
    assert github.paths == [f"/repos/{REPO}/issues/1/comments"]


@pytest.mark.parametrize(
    ("answers", "review1"),
    [
        ({HEAD: NO_RECORD}, False),  # no record of the head: the clean comment counts for nothing
        ({HEAD: {**NO_RECORD, "review1": {**CLEAN, "defects": 1, "clean": False}}}, False),
        ({HEAD: {**NO_RECORD, "review1": CLEAN}}, True),
    ],
)
def test_with_the_switch_on_the_record_names_review_1(
    monkeypatch: pytest.MonkeyPatch, answers: Any, review1: bool
) -> None:
    use(monkeypatch, answers, switch=True)
    github = GitHub()
    found = facts(github)
    assert (found.review1, found.records, found.unread, github.paths) == (review1, True, None, [])
    assert found.registration() == {"requested": True, "present": False, "review1": review1, "person": False}


@pytest.mark.parametrize("switch", [True, False], ids=["records", "comments"])
def test_a_present_ci_keeps_the_hubs_decision_whether_the_records_decide(
    monkeypatch: pytest.MonkeyPatch, switch: bool
) -> None:
    """Review 2 of #2440: while `ci` is already present the label may stay, whatever a Review 1 says, but the hub is
    still asked whether the records decide (`label_ci._present`), so an update whose own read no longer finds `ci`
    sends no gate start while they do (`pull_update.records_decided`); no comment is read either way."""
    hub, github = use(monkeypatch, {HEAD: NO_RECORD}, switch=switch), GitHub()
    reviews = functools.partial(review_records.read, CONTEXT)
    present = {"labels": [{"name": " CI "}], "head": {"sha": HEAD}}
    client: Any = github
    reading = label_ci.read_facts(client, REPO, 1, "github.update_pull_request", pull=present, reviews=reviews)
    found = asyncio.run(reading)
    assert found.registration() == {"requested": True, "present": True, "review1": None, "person": False}
    assert (found.records, found.unread, github.paths) == (switch, None, [])
    assert found.detail().get("records") is (True if switch else None)
    assert hub.calls == ([f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1"] if switch else [])


def test_a_record_of_an_earlier_head_names_no_review_1_of_the_current_head(monkeypatch: pytest.MonkeyPatch) -> None:
    earlier = {**NO_RECORD, "head_sha": EARLIER, "review1": CLEAN}
    use(monkeypatch, {HEAD: NO_RECORD, EARLIER: earlier}, switch=True)
    found = facts(GitHub())
    assert found.review1 is False
    text = label_ci.message("github.update_pull_request", found.registration(), found.detail(), REPO, 1)
    assert "counts no defect-free Review 1 record of the current head aaaaaaaaaaaa" in text
    assert text.endswith(label_ci.RECORDS_RULE)
    assert len(text) <= 1024
    assert text.isascii()


def test_an_unreachable_hub_leaves_review_1_unknown_while_the_switch_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's check H3a refuses an unknown `review1` (fail closed), and the message names the failed read."""
    use(monkeypatch, HubTransportError("unreachable"), switch=True)
    github = GitHub()
    found = facts(github)
    assert (found.review1, found.records, found.unread, github.paths) == (None, True, review_records.UNREACHABLE, [])
    assert found.detail() == {
        "head": HEAD,
        "reviewed": None,
        "unwritable": False,
        "records": True,
        "unread": review_records.UNREACHABLE,
    }
    text = label_ci.message("github.update_pull_request", found.registration(), found.detail(), REPO, 1)
    assert review_records.UNREACHABLE in text
    assert "could not be read at GitHub" not in text


def test_the_detail_of_the_comments_is_unchanged() -> None:
    found = label_ci.Facts(requested=True, present=False, review1=False, head=HEAD, reviewed=())
    assert found.detail() == {"head": HEAD, "reviewed": [], "unwritable": False}
