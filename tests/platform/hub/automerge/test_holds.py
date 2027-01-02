"""U-HUB-automerge (ADR-695, addendum of 2026-12-25; `agent_hub.automerge.holds`): a wait for a person the hub
keeps (`agent_hub.personwaits`) and an earlier pull request the line `Merge order` names hold the hub's Ready and its
merge, name their reason and end by themselves.

Red on the old state: the hub took such a finished draft out of draft and merged it."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import conditions, holds, hubdecide, hubfacts, selfmerge, store
from agent_hub.merging import policy
from agent_hub.operations import readying
from agent_hub.prflow import facts as prflow_facts
from agent_hub.prflow import store as pull_store
from tests.platform.hub import person_waits
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts, full, merge_item, shown
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.automerge.test_selfmerge import OTHER, pull_of, switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.measured import measured
from tests.platform.hub.orgs.support import new_id

REPO = "DFXswiss/agent"
EARLIER = NUMBER - 1
TEXT = """EN: Invented change.

## Production impact

- Running processes: none - no process changes here.

## Depends on

- Companion PRs: after #90, which is no order
- PRs touching the same files or functions: #91 first
- Merge order: {}

<details>

Merge order: after #92
</details>
"""


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.WAITING.clear()
    before = selfmerge._BOUND[0]
    yield
    selfmerge._BOUND[0] = before
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The heads whose Ready the hub recorded (`readying.ordered`)."""
    heads: list[str] = []

    def ordered(_connection: Any, _repo: Any, _number: int, head: str, **_options: Any) -> str:
        heads.append(head)
        return readying.RECORDED

    monkeypatch.setattr(readying, "ordered", ordered)
    return heads


@pytest.mark.parametrize(
    ("line", "numbers"),
    [
        ("after #12", [12]),
        ("#12 first", [12]),
        ("After #12, then this one.", [12]),
        ("merge #12 first, since this one needs its table", [12]),
        ("after #14, #12 and #13", [12, 13, 14]),
        ("#12 and #13 first", [12, 13]),
        ("after #12; #13 first", [12, 13]),
        ("after agent#12", [12]),
        ("after DFXswiss/agent#12", [12]),
        ("after dfxswiss/AGENT#12", [12]),
        ("after https://github.com/DFXswiss/agent/pull/12", [12]),
        ("after [#12](https://github.com/DFXswiss/agent/pull/12)", [12]),
        ("[the table](https://github.com/DFXswiss/agent/pull/9) first", []),
        ("after PR #12", [12]),
        ("after pull request #12", [12]),
        ("after PRs #12 and #13", [12, 13]),
        ("PR #12 first", [12]),
        # a pull request of another repository, the own number and a line that names no order
        ("after [#12](https://github.com/DFXswiss/api/pull/12)", []),
        ("after [PR #12](https://github.com/DFXswiss/api/pull/12)", []),
        ("after [PR #12](https://github.com/DFXswiss/agent/pull/12)", [12]),
        ("before or after #12", []),
        ("before/after #12", []),
        ("after `#12`", []),  # inline code inside an answer is no text of the line
        ("`after #12`", [12]),  # an answer that is inline code as a whole is read (`rules.text`)
        ("not necessarily after #12", []),
        ("after DFXswiss/api#12", []),
        ("after api#12", []),
        ("after https://github.com/DFXswiss/api/pull/12", []),
        (f"after #{NUMBER}", []),
        ("none - no order with #12", []),
        ("none - it does not come after #12", []),
        ("any order, not after #12", []),
        ("never after #12", []),
        ("it does not come after #12", []),
        ("not #12 first", []),
        ("not after #12, after #13", [13]),
        ("after #12, not #13 first", [12]),
        ("this one comes\n  after #12", [12]),  # GitHub shows a wrapped item as one answer
        ("after #12,\n  #13", [12, 13]),
        ("none, it stands on its own\n- PRs beside it: after #12", []),
        ("before #12", []),
        ("any, nothing it needs is still unmerged; DFXswiss/agent#12 comes after it.", []),
        ("none left; #12 is merged and taken in", []),
        ("after a person's confirmation; no open pull request has to come first", []),
        ("after DFXswiss/agent#12; until then this stays a draft without a review", [12]),
        ("this one, then #12", []),
        ("<!-- e.g. merge #123 first -->", []),
    ],
)
def test_the_line_merge_order_names_the_earlier_pull_requests(line: str, numbers: list[int]) -> None:
    assert holds.after_pulls(TEXT.format(line), REPO, NUMBER) == numbers


@pytest.mark.parametrize(
    "part",
    [
        ", and#1",
        ", and #1",
        ", #1",
        " and#1",
        " + #1",
        "&#1",
        " #1",
        " first #1",
        " ",
        " PR",
        "a/",
        "and#1, ",
        "after ",
        "\n  #1,",
    ],
)
def test_no_line_takes_the_hubs_process_long(part: str) -> None:
    """Red before: `, and#1` had two readings, so 20 of them took a second and each further one twice as long. In a
    process of its own, which ends at its limit instead of holding the test run: a reading that doubles with each part
    never ends within it. The time of the reading is printed and judged by no test (ADR-3753)."""
    code = (
        "import sys, time\nfrom agent_hub.automerge import holds\n"
        "body = '## Depends on\\n\\n- Merge order: #1' + sys.argv[1] * (3000 // len(sys.argv[1])) + '\\n'\n"
        "started = time.perf_counter()\nholds.after_pulls(body, 'DFXswiss/agent', 7)\n"
        "print(time.perf_counter() - started)"
    )
    done = subprocess.run([sys.executable, "-c", code, part], capture_output=True, text=True, timeout=30, check=True)
    measured("holds.after_pulls", float(done.stdout), f"with {part!r}")  # row `WORK holds.after_pulls`


@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("none, it stands alone", {}),
        ("after #12", {REPO: [12]}),
        ("after Other#3, #12 and someone/else#4", {REPO: [12], "dfxswiss/other": [3], "someone/else": [4]}),
        ("before other#3", {}),
    ],
)
def test_every_earlier_pull_request_is_named_with_its_repository(line: str, named: dict[str, list[int]]) -> None:
    assert holds.named_first(TEXT.format(line), REPO, NUMBER) == named


def test_only_the_visible_line_of_the_section_names_an_order() -> None:
    assert holds.after_pulls(None, REPO, NUMBER) == []
    assert holds.after_pulls("Merge order: after #12", REPO, NUMBER) == []  # no section
    assert holds.after_pulls("EN: x\n\n## Depends on\n\n- Merge order: after #12\n", REPO, NUMBER) == [12]
    assert holds.after_pulls("EN: x\n\n<details>\n\n## Depends on\n\n- Merge order: after #12\n", REPO, NUMBER) == []
    many = ", ".join(f"#{number}" for number in range(100, 200))
    assert len(holds.after_pulls(TEXT.format(f"after {many}"), REPO, NUMBER)) == holds.NUMBERS_MAX


@pytest.mark.parametrize("login", ["dev-one", None])
def test_a_wait_the_hub_keeps_holds_until_a_person_ends_it(checkpoints: Checkpoints, login: str | None) -> None:
    switched(checkpoints, facts())
    assert held_now(checkpoints) == (False, False)
    person_waits.wait(checkpoints.outbox.desk, login=login, number=NUMBER)
    assert held_now(checkpoints) == (True, False)
    person_waits.end(checkpoints.outbox.desk, number=NUMBER)
    assert held_now(checkpoints) == (False, False)


def test_a_label_on_github_holds_nothing(checkpoints: Checkpoints) -> None:
    """The hub reads no label `waits-for:<login>` any more, whoever sets one."""
    switched(checkpoints, facts())
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET labels = '{waits-for:dev-one}'")
    assert held_now(checkpoints) == (False, False)


def after(checkpoints: Checkpoints, *numbers: int) -> None:
    """The kept facts name these earlier pull requests (`hubfacts.build`)."""
    named = "[" + ", ".join(str(number) for number in numbers) + "]"
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('after_pulls', %s::jsonb)"
        " WHERE number = %s",
        named,
        NUMBER,
    )


def earlier(checkpoints: Checkpoints, state: str = "open") -> None:
    """The earlier pull request of the same repository, as the reader keeps it."""
    desk = checkpoints.outbox.desk
    if desk.rows("SELECT 1 FROM hub.core_pull WHERE number = %s", EARLIER):
        desk.execute("UPDATE hub.core_pull SET state = %s WHERE number = %s", state, EARLIER)
        return
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, %s, 'Earlier change', author, false, %s, base, 'earlier', %s, now(), now(), class, counted,"
        " merge_ready, release, now(), written_by FROM hub.core_pull WHERE number = %s",
        new_id(),
        EARLIER,
        state,
        "e" * 40,
        NUMBER,
    )


def held_now(checkpoints: Checkpoints) -> tuple[bool, bool]:
    """The wait and the earlier pull request as a deciding statement reads them (`holds.FACTS`)."""
    repo, number = pull_of(checkpoints)
    [(found,)] = checkpoints.outbox.desk.rows(
        "SELECT " + holds.FACTS + " FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id"
        " AND f.number = p.number WHERE p.repo_id = %s AND p.number = %s",
        str(repo),
        number,
    )
    return holds.held(found)[:2]


def again(checkpoints: Checkpoints) -> int:
    """The hub's next look at the pull request, after what it remembers of the last one (`hubdecide.WAITING`)."""
    hubdecide.WAITING.clear()
    return hub_pass(checkpoints)


@pytest.mark.parametrize("hold", holds.NAMES)
def test_a_held_draft_stays_a_draft_until_the_hold_ends(
    checkpoints: Checkpoints, recorded: list[str], hold: str
) -> None:
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    set_hold(checkpoints, hold)
    assert again(checkpoints) == 0
    assert recorded == []
    end_hold(checkpoints, hold)
    again(checkpoints)
    assert len(recorded) == 1


@pytest.mark.parametrize("hold", holds.NAMES)
def test_a_held_pull_request_is_merged_only_once_the_hold_ends(checkpoints: Checkpoints, hold: str) -> None:
    switched(checkpoints, facts(**UNCLASSED))
    set_hold(checkpoints, hold)
    assert again(checkpoints) == 0
    assert requests(checkpoints) == 0
    end_hold(checkpoints, hold)
    assert again(checkpoints) == 1
    assert requests(checkpoints) == 1


def set_hold(checkpoints: Checkpoints, hold: str) -> None:
    if hold == holds.WAITS_FOR:
        person_waits.wait(checkpoints.outbox.desk, number=NUMBER)
        return
    if hold == holds.NO_CHANGE_YET:
        count_files(checkpoints, 0)
        return
    after(checkpoints, EARLIER)
    earlier(checkpoints)


def end_hold(checkpoints: Checkpoints, hold: str) -> None:
    if hold == holds.WAITS_FOR:
        person_waits.end(checkpoints.outbox.desk, number=NUMBER)
        return
    if hold == holds.NO_CHANGE_YET:
        count_files(checkpoints, 1)
        return
    earlier(checkpoints, "merged")


def count_files(checkpoints: Checkpoints, count: int, head: str | None = None) -> None:
    """The reader's count of the changed files, of the current head or of `head`."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET changed_files = %s, changed_files_head = COALESCE(%s, head_sha) WHERE number = %s",
        count,
        head,
        NUMBER,
    )


def test_only_a_count_of_the_head_or_its_build_says_that_nothing_changed(checkpoints: Checkpoints) -> None:
    """ADR-695, addendum of 2026-12-29: a count of an earlier head says nothing, the build's own word holds alone."""
    switched(checkpoints, facts())
    count_files(checkpoints, 0, "c" * 40)
    assert assessed(checkpoints).waits is None
    count_files(checkpoints, 0)
    found = assessed(checkpoints)
    assert (found.waits, found.unchanged, found.merge_allowed) == (holds.NO_CHANGE_YET, True, False)
    count_files(checkpoints, 0, "c" * 40)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || '{\"no_change_yet\": true}' WHERE number = %s", NUMBER
    )
    found = assessed(checkpoints)
    assert (found.waits, found.unchanged, found.merge_allowed) == (holds.NO_CHANGE_YET, True, False)


def test_a_closed_earlier_pull_request_holds_nothing_and_a_reopened_one_holds_again(checkpoints: Checkpoints) -> None:
    """The decision of the addendum: a closed, unmerged pull request may never be merged, so it holds nothing."""
    switched(checkpoints, facts())
    after(checkpoints, EARLIER, 4040)
    assert held_now(checkpoints) == (False, False)  # numbers the hub keeps no pull request of
    for state, holding in (("open", True), ("closed", False), ("open", True), ("merged", False)):
        earlier(checkpoints, state)
        assert held_now(checkpoints) == (False, holding), state


def test_facts_of_an_earlier_build_name_no_earlier_pull_request(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts())
    earlier(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET facts = facts - 'after_pulls'")
    assert held_now(checkpoints) == (False, False)


@pytest.mark.parametrize("hold", holds.NAMES)
def test_only_a_standing_hold_changes_the_key_of_the_facts(hold: str) -> None:
    """Red on the first state of the change: every key changed with the release, so a refused attempt went again."""
    none = dict.fromkeys(holds.NAMES, False)
    assert key_of(none) == key_of({}) == key_of({**none, holds.AFTER_PULLS: [EARLIER]})
    assert key_of({**none, hold: True}) != key_of({})


def test_the_version_of_the_text_check_changes_no_key_of_the_facts() -> None:
    """A new version of the check says nothing of the pull request, so no attempt is ordered again for it (ADR-702)."""
    versions = (hubfacts.TEXT_VERSION, "a later version")
    assert {key_of({hubfacts.TEXT_CHECK: version}) for version in versions} == {key_of({})}


def key_of(held: dict[str, Any]) -> str:
    kept = hubfacts.Kept(UUID(new_id()), NUMBER, "a" * 40, {**facts(), **held}, True, ())
    return hubfacts.facts_of(kept, conditions.Conditions()).facts_key


@pytest.mark.parametrize("hold", holds.NAMES)
def test_a_persons_merge_order_lifts_no_hold_and_the_card_names_it(checkpoints: Checkpoints, hold: str) -> None:
    """The device's report decides the same; the link shows the reason, also of a held draft."""
    switched(checkpoints, facts(**UNCLASSED), on=False, repo=OTHER)
    [(task,)] = checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.core_pull_task WHERE number = %s", NUMBER)
    assert order(checkpoints, person_id=owner(checkpoints, task), repo=OTHER)[0] == 200
    set_hold(checkpoints, hold)
    assert again(checkpoints) == 0
    for draft in (False, True):
        found = facts(**UNCLASSED, draft=draft) | {"after_pulls": [EARLIER]}
        [answer] = full(checkpoints, merge_item(found))
        assert (answer["state"], answer["reason"], answer["attempt"]) == (store.WAITING, hold, None)
        assert answer["tell"] is None  # what a person or another pull request holds is no work of the task
        assert shown(checkpoints)["reason"] == hold


@pytest.mark.parametrize("hold", holds.NAMES)
def test_the_assessment_of_a_ready_names_the_hold(checkpoints: Checkpoints, hold: str) -> None:
    """Check H3e and the hub's own Ready read the same facts (`prflow.facts.FactsAssessor`)."""
    no_draft_hold = {hubfacts.READY_HOLD: {"state": "none", "holder": None, "else": "none"}}
    switched(checkpoints, facts(draft=True, **no_draft_hold))
    set_hold(checkpoints, hold)
    assert assessed(checkpoints).waits == hold
    assert not assessed(checkpoints).ready_allowed
    assert readying.refusal_of(assessed(checkpoints)) == hold
    end_hold(checkpoints, hold)
    assert assessed(checkpoints).waits is None


def assessed(checkpoints: Checkpoints) -> Any:
    repo, number = pull_of(checkpoints)
    # the assessor takes facts that are fresh by the database's own time and read after the reader's newest change
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts f SET built_at = now(), source_read_at = GREATEST(now(), (SELECT p.changed_at"
        " FROM hub.core_pull p WHERE p.repo_id = f.repo_id AND p.number = f.number))"
    )
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        pull = pull_store.read_pull(connection, UUID(str(repo)), number)
        assert pull is not None
        found = prflow_facts.FactsAssessor(records=False).assess(connection, pull)
    assert found is not None
    return found
