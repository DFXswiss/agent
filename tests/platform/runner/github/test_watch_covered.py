"""U-RUN-github (ADR-2032, the hub's switch `pr_outcomes_book`): what the conflict watch keeps of a link whose outcome
the hub covers (`agent_runner.github.watch`, step 12: `_hub_pull`, `_keep_covered`, `covered_outcome`, `covered_pull`,
`keep_covered_of`, `uncovered`), the wait of the outcome round's first pass for the watch's first assignment
(`agent_runner.contexts.outcomes.after_first_assignment`), and the review facts of a covered merge
(`agent_runner.contexts.obligations.read` with the head and base the hub named).

Red on the old state: the watch kept no coverage, so the outcome round read a close, an outdated row and every merge
that left the assignment at GitHub, read the merged pull request again for its review facts, and read it once more for
every repeated `read_reviews`.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.contexts import obligations, outcomes
from agent_runner.github import approval_policy, review_records, review_rule, watch
from agent_runner.github.quota import ResponseCache

from .test_records_places import CLEAN_RUN, published, record
from .test_review_rule import A38 as A38_BASE
from .test_review_rule import PullGitHub, serve

REPO, NUMBER = "octo-org/hello", 1
KEY = ("0193002d-0000-7000-8000-000000000010", 1, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE")
OTHER = ("0193002d-0000-7000-8000-000000000010", 1, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAI")
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
UNTIL = NOW + timedelta(seconds=60)
UNTIL_TEXT = "2026-12-23T10:01:00.000Z"
ENDED = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
ENDED_TEXT = "2026-12-23T09:00:00.000Z"
HEAD = "a" * 40


def pull(state: str = "clean", **extra: Any) -> dict[str, Any]:
    """The `pull` of an assignment item as the hub names it."""
    return {
        "repo": REPO,
        "number": NUMBER,
        "state": state,
        "head": "feature",
        "head_sha": HEAD,
        "base": "main",
        "base_sha": None,
        "text_due": False,
        "text_mark": "c" * 64,
        **extra,
    }


def parsed(state: str = "clean", **extra: Any) -> watch.HubPull:
    found = watch._hub_pull(pull(state, **extra), REPO, NUMBER)
    assert found is not None
    return found


def link(hub: watch.HubPull | None, key: tuple[str, int, str] = KEY) -> watch.Link:
    wg_id, epoch, tag = key
    return watch.Link(wg_id, epoch, tag, "task", "session", REPO, NUMBER, None, b"k", b"m", core=True, hub=hub)


def covered(state: str, ended: datetime | None = None, until: datetime | None = UNTIL) -> watch.Covered:
    return watch.Covered(state, ended, until, HEAD, "main")


class Counted(PullGitHub):
    """`PullGitHub` that names every path it was asked, the merged pull request included."""

    cache_key = "key"

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []
        self.cache = ResponseCache()  # what the device keeps of missing files (`absent`)

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.asked.append(path)
        return await super().request(method, path, **kwargs)


# -- what the watch keeps ---------------------------------------------------------------------------------------------


def test_the_hubs_coverage_is_parsed_only_where_the_hub_names_it() -> None:
    older = parsed()
    assert (older.covered, older.covered_ended_at) == (False, None)  # an older hub or the switch off: as before
    named = parsed("closed", covered=True, covered_ended_at=ENDED_TEXT)
    assert (named.covered, named.covered_ended_at, named.served_until) == (True, ENDED, None)
    merged = parsed("merged", covered=True, covered_ended_at=ENDED_TEXT, ended_at=ENDED_TEXT, served_until=UNTIL_TEXT)
    assert (merged.covered, merged.covered_ended_at, merged.ended_at) == (True, ENDED, ENDED)
    # an open state never carries an end, whatever the field says; `covered` is only ever true
    opened = parsed(covered=True, covered_ended_at=ENDED_TEXT, served_until=UNTIL_TEXT)
    assert (opened.covered, opened.covered_ended_at, opened.served_until) == (True, None, UNTIL)
    assert parsed("merged", covered="yes", covered_ended_at=ENDED_TEXT).covered is False
    assert parsed("merged", covered=True, covered_ended_at="soon").covered_ended_at is None


def test_a_covered_link_ends_once_a_current_assignment_no_longer_covers_it() -> None:
    """Red on the old state: a covered open link that left the assignment kept its entry, so the outcome round read it
    nowhere while the hub's watch no longer asked any device for it."""
    context = SimpleNamespace()
    kept = watch.memory(context)
    assert not kept.assigned.is_set()
    watch._keep_covered(kept, [link(parsed())])
    assert (kept.covered, kept.assigned.is_set()) == ({}, True)  # nothing covered: the first assignment is signalled
    assert kept.uncovered == {}  # a link never covered ends no coverage
    clean = link(parsed(covered=True, covered_ended_at=None, served_until=UNTIL_TEXT))
    watch._keep_covered(kept, [clean])
    assert kept.covered == {KEY: covered("clean")}
    # the link left the assignment: the hub books its end without this watch's report, so the round reads it again
    watch._keep_covered(kept, [])
    assert (kept.covered, watch.uncovered(context, KEY)) == ({}, watch.UNASSIGNED)
    assert watch.uncovered(context, KEY) is None  # told once
    watch._keep_covered(kept, [clean])
    watch._keep_covered(kept, [link(parsed(covered=True, served_until=UNTIL_TEXT), OTHER)])  # another link instead
    assert (list(kept.covered), kept.uncovered) == ([OTHER], {KEY: watch.UNASSIGNED})
    watch._keep_covered(kept, [clean])  # covered again: why it ended no longer holds
    assert (list(kept.covered), kept.uncovered) == ([KEY], {OTHER: watch.UNASSIGNED})
    kept.uncovered.clear()
    # still assigned, no state of the hub's reader: the hub books nothing for it and takes the device's report again,
    # so the round reads it as before
    watch._keep_covered(kept, [link(None)])
    assert (kept.covered, kept.uncovered) == ({}, {KEY: watch.UNSERVED})
    watch._keep_covered(kept, [link(parsed("closed", covered=True, covered_ended_at=ENDED_TEXT))])
    watch._keep_covered(kept, [link(None)])  # a close is no merge: read as before too
    assert kept.covered == {}
    watch._keep_covered(kept, [link(parsed("merged", covered=True, covered_ended_at=ENDED_TEXT))])
    kept.uncovered.clear()
    watch._keep_covered(kept, [link(None)])  # a merge stays: it is final
    watch._keep_covered(kept, [])  # also when it leaves the assignment
    assert (kept.covered, kept.uncovered) == ({KEY: covered("merged", ENDED, None)}, {})
    watch._keep_covered(kept, [link(parsed("merged"))])  # named without `covered`: the switch is off
    assert (kept.covered, kept.uncovered) == ({}, {KEY: watch.UNCOVERED})
    watch._keep_covered(kept, [link(parsed("merged"))])  # nothing covered: nothing ends again
    assert kept.uncovered == {KEY: watch.UNCOVERED}


def test_a_hub_that_cannot_be_asked_ends_no_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    context = SimpleNamespace()
    kept = watch.memory(context)
    kept.covered[KEY] = covered("clean")

    async def unasked(deliverer: Any) -> None:
        return None

    monkeypatch.setattr(watch, "assignment", unasked)
    assert asyncio.run(watch.run_once(SimpleNamespace(env=SimpleNamespace(context=context)))) == 0
    assert (kept.covered, kept.uncovered, kept.assigned.is_set()) == ({KEY: covered("clean")}, {}, False)


@pytest.mark.parametrize(
    ("entry", "now", "expected"),
    [
        (None, NOW, None),  # not covered: the round reads as before
        (covered("merged", ENDED, None), NOW + timedelta(days=1), ("merged", ENDED)),  # final, whatever the time
        (covered("closed", ENDED), UNTIL, ("closed", ENDED)),  # a close only until the hub's time
        (covered("closed", ENDED, None), NOW, (None, None)),  # an outdated close never counts as ended
        (covered("closed", ENDED), UNTIL + timedelta(seconds=1), (None, None)),
        (covered("merged"), NOW, (None, None)),  # an end without GitHub's time is nothing current
        (covered("closed"), NOW, (None, None)),
        (covered("clean"), UNTIL, ("open", None)),
        (covered("conflict"), UNTIL + timedelta(seconds=1), (None, None)),  # past the hub's time
        (covered("checking", until=None), NOW, (None, None)),
    ],
)
def test_the_outcome_round_takes_only_what_the_hub_names(
    entry: watch.Covered | None, now: datetime, expected: tuple[str | None, datetime | None] | None
) -> None:
    context = SimpleNamespace()
    if entry is not None:
        watch.memory(context).covered[KEY] = entry
    assert watch.covered_outcome(context, KEY, now) == expected
    assert watch.covered_outcome(context, OTHER, now) is None


def test_only_a_covered_merge_names_its_head_and_base_and_the_round_drops_what_it_no_longer_works_on() -> None:
    context = SimpleNamespace()
    watch.memory(context).covered.update({KEY: covered("merged", ENDED), OTHER: covered("clean")})
    watch.memory(context).uncovered.update({KEY: watch.UNSERVED, OTHER: watch.UNASSIGNED})
    assert (watch.covered_pull(context, KEY), watch.covered_pull(context, OTHER)) == ((HEAD, "main"), None)
    watch.keep_covered_of(context, {KEY})
    assert (list(watch.memory(context).covered), list(watch.memory(context).uncovered)) == ([KEY], [KEY])


def test_the_first_round_waits_for_the_first_assignment_at_most_one_round() -> None:
    async def body() -> None:
        context = SimpleNamespace()
        env: Any = SimpleNamespace(sessions=SimpleNamespace(context=context))
        stopping = asyncio.Event()
        started = asyncio.get_running_loop().time()
        await outcomes.after_first_assignment(env, stopping, 0.05)  # no assignment: at most `wait`
        assert asyncio.get_running_loop().time() - started >= 0.04
        watch._keep_covered(watch.memory(context), [])
        await asyncio.wait_for(outcomes.after_first_assignment(env, stopping, 60.0), 1.0)  # assigned: at once
        stopping.set()
        await asyncio.wait_for(outcomes.after_first_assignment(env, stopping, 60.0), 1.0)  # stopping: at once

    asyncio.run(body())


# -- the review facts of a covered merge ------------------------------------------------------------------------------


def test_the_review_facts_of_a_covered_merge_read_no_pull_request_and_once_per_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The records decide: the head and base are those the hub named, the two words the hub's records - the pull
    request is never read at GitHub, and only the rule of the base is read, once; a repeated `read_reviews` of the same
    head reads nothing at GitHub. A new head the hub names reads the rule of its base again."""
    serve(tmp_path, monkeypatch, {"main": A38_BASE})
    monkeypatch.setattr(review_records, "PUBLISHED", [False])
    later = "b" * 40
    answers = {HEAD: record(NUMBER, review1=CLEAN_RUN, review2=CLEAN_RUN), later: record(NUMBER, head=later)}
    hub = published(monkeypatch, answers, switch=True)

    def no_comments(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a comment was read")

    monkeypatch.setattr(review_rule, "read_sync", no_comments)
    env: Any = SimpleNamespace(sessions=SimpleNamespace(context=object()))
    client = Counted()
    for _turn in range(2):
        obligations.remember(env, "op", {"read_reviews": True})
        asyncio.run(obligations.read(env, "op", cast(Any, client), REPO, NUMBER, pulled=(HEAD, "main")))
    found = obligations.kept(env)
    assert found.facts["op"] == {"review1": "ok", "review2": "clean"}
    assert (found.owed["op"].head, found.owed["op"].base, "op" in found.recorded) == (HEAD, "main", True)
    # the rule of the base alone: the repository and its override, once for the head
    assert client.asked == [f"/repos/{REPO}", f"/repos/{REPO}/contents/{approval_policy.OVERRIDE_PATH}"]
    assert len(hub.calls) == 2  # the hub's records are asked at every read: they change while an obligation waits
    # a new head the hub names in a later round reads the rule of its base again, still no pull request
    obligations.new_round(env)
    obligations.remember(env, "op", {"read_reviews": True})
    asyncio.run(obligations.read(env, "op", cast(Any, client), REPO, NUMBER, pulled=(later, "main")))
    assert (len(client.asked), obligations.kept(env).owed["op"].head) == (4, later)
    assert not any(path.endswith(f"/pulls/{NUMBER}") for path in client.asked)


def test_the_review_facts_of_a_link_the_hub_does_not_cover_read_the_pull_request_once_per_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the hub's head and base the pull request is read at GitHub as before - but once: a repeated
    `read_reviews` reads only the comments again, which the hub asks for while an obligation waits for them."""
    serve(tmp_path, monkeypatch, {"main": A38_BASE})
    monkeypatch.setattr(review_records, "PUBLISHED", [False])
    comments: list[str] = []

    def read_sync(_api: Any, repo: str, number: int, head: str, **_kwargs: Any) -> review_rule.Reviews:
        comments.append(head)
        return review_rule.Reviews("ok", "missing")

    monkeypatch.setattr(review_rule, "read_sync", read_sync)
    env: Any = SimpleNamespace()  # no runner context: the comments decide
    client = Counted()
    for _turn in range(2):
        obligations.remember(env, "op", {"read_reviews": True})
        asyncio.run(obligations.read(env, "op", cast(Any, client), REPO, NUMBER))
    assert sum(1 for path in client.asked if path.endswith(f"/pulls/{NUMBER}")) == 1
    assert (comments, obligations.kept(env).facts["op"]) == ([HEAD, HEAD], {"review1": "ok", "review2": "missing"})
