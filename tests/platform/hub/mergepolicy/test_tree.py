"""U-HUB-merge-tree: the tree of the conditions of the hub's merge (`agent_hub.mergepolicy.tree`) shows every rule the
hub knows, each with the state the stored decision used.

- A code of the assessment, auto-merge, the kept constraints or the executor without a place fails here, and so does one
  whose entry is missing in a tree or stays met while the code holds the merge.
- At most three levels and ten entries per level, whatever the number of checks and findings; a group is met only when
  everything below it is.
- Rules of another commit count for nothing, and what the decision left out is unknown, never met.
- Without fresh facts the entries show the hub's own rows and the stored view of the newest facts of the head with their
  time, never met; the tree takes over from the view what is read again and works none of it out (KONZEPT E-101).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.automerge import check_details
from agent_hub.automerge.conditions import CHECKS, HAND_OVER, OUTCOMES, REASONS, Conditions
from agent_hub.automerge.reads import READ_REASONS
from agent_hub.coordinator import machine, nextstep
from agent_hub.crypto.encoding import format_time
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import assess, constraints, tree
from agent_hub.mergepolicy.contract import BY_A_PERSON, Rule
from agent_hub.mergepolicy.kept import CURRENT, STATES
from agent_hub.merging.policy import REVIEW_PENDING
from agent_hub.merging.requests import BASE_ENDS, BASE_WAITS, REASON_TEXTS
from agent_hub.personacts.outcomes import REFUSALS
from agent_hub.release import exception, merge_word, review
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW

OTHER = "c" * 40
WORDS = {"checks": "success", "checks_without_ci": "success", "merge_method": "squash", "review1": "clean",
         "review2": "clean", "guard": "success", "migrations": "success", "release_gate": "success",
         "not_eligible": "tests"}  # fmt: skip
CODES = {
    *(code for code, _test in CHECKS),
    *REASONS,
    *OUTCOMES,
    *HAND_OVER,
    *assess.RULES,
    *assess.SOURCES,
    *assess.RELEASE_ORDER,
    *assess.MAIN_DIRECT_ORDER,
    *constraints.REASONS,
    *REASON_TEXTS,
    *decide.GATES,
    decide.CONTRADICTORY,
    decide.FAILED,
}
"""Every code that can hold a merge."""
OF_THE_LINK = ("approvals", "named_checks", "quiet_time")
"""The extra conditions of a link: the tree reads them from the links, the stored decision never asks for one (`HOLDS`
holds their cases)."""
OF_THE_ROW = ("closed", "draft", "not_mergeable")
"""The rules the reader's row of the pull request answers without a decision."""


BASES = {tree.FEATURE: "develop", tree.STAGING: "staging", tree.MAIN: "main", tree.DIRECT: "main"}


def rules_of(stage: str, **outcomes: tuple[str, str | None]) -> dict[str, Any]:
    codes = [*tree.STAGE_RULES[stage], *(("not_eligible", "not_admin") if stage == tree.FEATURE else ())]
    rules = [[code, *outcomes.get(code, ("pass", WORDS.get(code)))] for code in codes]
    return {"head": HEAD, "base": BASES[stage], "stage": stage, "authorization": "person_order", "rules": rules}


def source(stage: str = tree.FEATURE, **changes: Any) -> tree.Source:
    """A pull request whose every condition holds."""
    base = BASES[stage]
    kept = tuple((code, True) for code in (constraints.CRITERIA, constraints.PROTECTED, constraints.VERDICTS,
                                           constraints.DUTIES))  # fmt: skip
    facts = tuple((code, True) for code in (constraints.UNREAD, constraints.NOT_GREEN, constraints.APPROVALS))
    order = None if stage == tree.FEATURE else tree.Attempt(HEAD, "api", "queued", None, NOW)
    found = tree.Source(
        head_sha=HEAD, base=base, state="open", mergeable="clean", now=NOW, pull_read_at=NOW, rules=rules_of(stage),
        decided_head=HEAD, policy_current=True, facts_at=NOW, assessed_at=NOW, checks_read=True,
        checks=(check("tests"), check("lint")),
        reviews=(tree.Review(1, 0, NOW), tree.Review(2, 0, NOW)), kept=kept, facts=facts, green_asked=True,
        approvals_asked=1, approvals=1, head_at=NOW - timedelta(hours=1), account=True, attempt=order,
    )  # fmt: skip
    return replace(found, **changes)


def check(name: str, conclusion: str | None = "success", status: str = "completed", ident: int = 7) -> tree.Check:
    return tree.Check("check_run", name, "CI", status, conclusion, ident, NOW)


def answer(found: tree.Source) -> dict[str, Any]:
    return tree.answer(found, format_time)


def walk(nodes: list[dict[str, Any]], above: tuple[dict[str, Any], ...] = ()) -> Iterator[tuple[dict[str, Any], ...]]:
    """Every entry with the groups above it, from the first level on."""
    for node in nodes:
        yield (*above, node)
        yield from walk(node["children"], (*above, node))


def path_of(found: dict[str, Any], kind: str) -> tuple[dict[str, Any], ...]:
    paths = [path for path in walk(found["points"]) if path[-1]["kind"] == kind]
    assert paths, f"the tree has no entry {kind}"
    return paths[0]


def assert_shape(found: dict[str, Any]) -> None:
    for path in walk(found["points"]):
        node = path[-1]
        assert len(path) <= 3, node["kind"]
        assert len(node["children"]) <= tree.WIDTH, node["kind"]
        assert node["state"] in tree.STATES
        assert node["found"]["code"] in tree.FOUND, node["found"]
        keys = [child["key"] for child in node["children"]]
        assert len(keys) == len(set(keys))
        if node["children"]:
            done = all(child["state"] in tree.DONE for child in node["children"])
            assert done == (node["state"] in tree.DONE), node["kind"]
    assert len(found["points"]) <= tree.WIDTH


def test_every_code_that_can_hold_a_merge_has_a_place() -> None:
    assert sorted(CODES - set(tree.PLACES)) == [], "a rule of the hub has no place in the tree"


@pytest.mark.parametrize("stage", list(tree.STAGE_RULES))
def test_when_every_condition_holds_every_point_is_met(stage: str) -> None:
    found = answer(source(stage))
    assert_shape(found)
    assert [point["kind"] for point in found["points"] if point["state"] not in tree.DONE] == []
    assert found["done"] == len(found["points"])
    assert (found["stage"], found["judged"]) == (stage, True)


def test_every_place_is_an_entry_of_a_tree() -> None:
    kinds = {path[-1]["kind"] for stage in tree.STAGE_RULES for path in walk(answer(source(stage))["points"])}
    assert sorted(set(tree.PLACES.values()) - kinds) == []


@pytest.mark.parametrize(
    ("stage", "code"),
    [(stage, code) for stage, codes in tree.STAGE_RULES.items() for code in codes if code not in OF_THE_LINK],
)
def test_a_failing_rule_opens_its_entry_and_every_group_above(stage: str, code: str) -> None:
    changes: dict[str, Any] = {"rules": rules_of(stage, **{code: ("fail", None)})}
    if code == "closed":  # the row says it, as it says the draft
        changes["state"] = "closed"
    if code == "draft":
        changes["draft"] = True
    if code == "not_mergeable":
        changes["mergeable"] = "conflict"
    if code == "merge_blockers":
        changes["reviews"] = (tree.Review(1, 1, NOW, ((2, "money"),)), tree.Review(2, 0, NOW))
    if code == "merge_criteria":
        changes["decision_blockers"] = ("merge_criteria",)
    found = answer(source(stage, **changes))
    assert_shape(found)
    assert {node["state"] for node in path_of(found, tree.PLACES[code])} == {tree.OPEN}
    assert found["done"] == len(found["points"]) - 1


@pytest.mark.parametrize("state", STATES)
def test_the_kept_constraints_name_their_state(state: str) -> None:
    """The entry names why the hub keeps no current constraints of the workgroup (`agent_hub.mergepolicy.kept`)."""
    kept = tuple((code, code != constraints.CRITERIA or state == CURRENT) for code, _held in source().kept)
    entry = path_of(answer(source(kept_state=state, kept=kept)), "criteria_kept")[-1]
    assert entry["state"] == (tree.MET if state == CURRENT else tree.OPEN)
    assert entry["found"]["values"].get("state") == (None if state == CURRENT else state)


def test_a_rule_the_decision_could_not_judge_is_unknown_and_a_pending_one_runs() -> None:
    unknown = answer(source(rules=rules_of(tree.FEATURE, migrations=("unknown", None))))
    assert [node["state"] for node in path_of(unknown, "migrations")] == [tree.UNKNOWN] * 2
    running = answer(source(rules=rules_of(tree.FEATURE, checks=("fail", "pending"))))
    assert [node["state"] for node in path_of(running, "all_checks")] == [tree.RUNNING] * 2


@pytest.mark.parametrize(
    "changes",
    [
        {"rules": None},
        {"rules": {**rules_of(tree.FEATURE), "head": OTHER}},
        {"decided_head": OTHER},
        {"rules": {**rules_of(tree.FEATURE), "base": "main"}},
        {"rules": {key: value for key, value in rules_of(tree.FEATURE).items() if key != "base"}},
    ],
    ids=["not judged", "rules of another commit", "decision of another commit", "rules for another base",
         "rules that name no base"],
)  # fmt: skip
def test_without_rules_of_exactly_this_commit_nothing_that_rests_on_them_is_met(changes: dict[str, Any]) -> None:
    found = answer(source(**changes))
    assert_shape(found)
    assert found["judged"] is False
    assert found["done"] == 0, "whose pull request it is rests on the decision as well (`Tree.author`)"
    for code in tree.STAGE_RULES[tree.FEATURE]:
        if code not in ("merge_criteria", "merge_blockers", *OF_THE_ROW, *OF_THE_LINK):
            entry = path_of(found, tree.PLACES[code])[-1]
            assert (entry["state"], entry["found"]["code"]) == (tree.UNKNOWN, "never_read"), code
    for code in (*OF_THE_ROW, "merge_blockers"):
        assert path_of(found, tree.PLACES[code])[-1]["state"] == tree.MET, "the hub's own rows say it"
    assert (found["facts_built_at"], found["facts_outdated"]) == (None, False)


AGED = NOW - timedelta(minutes=20)
"""When the facts of `aged` were built."""


READ = NOW - timedelta(minutes=1)
"""When the background read the reviews of `aged` and `recorded`."""


def aged(
    stage: str = tree.FEATURE,
    *,
    shown: dict[str, Any] | None = None,
    words: tuple[str, str] = ("clean", "clean"),
    **changes: Any,
) -> tree.Source:
    """A pull request the hub decided without fresh facts, with the outcomes on the older facts of its head, which
    counted one approval and read the checks that are not newer, and with the reviews `words` of its records."""
    base = BASES[stage]
    unread = {**rules_of(stage), "rules": [["facts", "unknown", "x"]]}
    kept: dict[str, Any] = {"rules": unread, "decision_blockers": ("facts",)}
    of_facts = tuple((code, None) for code in (constraints.UNREAD, constraints.NOT_GREEN, constraints.APPROVALS))
    seen = tuple(one for one in changes.get("checks", ()) if one.read_at <= AGED)
    view = view_of({"approvals": 1, **(shown or rules_of(stage))}, base, seen)
    kept |= {"shown_rules": view, "shown_at": AGED, "facts": of_facts}
    return recorded(source(stage, **{**kept, **changes}), *words)


def recorded(found: tree.Source, first: str, second: str) -> tree.Source:
    """`found` with the entries of the reviews the background stores by the records of its head."""
    view = tree.view(found.rules or {}, found.base) if found.shown_rules is None else found.shown_rules
    entries = tree.reviewed(view, (first, second), format_time(READ), opened=found.state == "open")
    return replace(found, shown_rules=entries, shown_at=found.shown_at or found.facts_at, reviews_at=READ)


def view_of(outcomes: dict[str, Any], base: str = "develop", seen: tuple[tree.Check, ...] = ()) -> dict[str, Any]:
    """What the background stores of `outcomes` while the hub reads their facts again, as the route selects it; `seen`
    are the checks these facts read."""
    view = tree.refreshed(tree.view(outcomes, base, tree.excused(outcomes, seen)))
    return {key: value for key, value in view.items() if key != tree.BEFORE}


def viewed(found: tree.Source, seen: tuple[tree.Check, ...] | None = None, *, approvals: int = 1) -> tree.Source:
    """`found` with the view the background stores with a decision on fresh facts, which read the checks `seen` (else
    all of `found`) and counted `approvals`."""
    outcomes = {**(found.rules or {}), "approvals": approvals}
    excused = tree.excused(outcomes, found.checks if seen is None else seen)
    return replace(found, shown_rules=tree.view(outcomes, found.base, excused), shown_at=AGED)


@pytest.mark.parametrize("stage", list(tree.STAGE_RULES))
def test_facts_too_old_to_decide_on_are_shown_with_their_time_and_met_by_none(stage: str) -> None:
    """Red before: every rule of such a pull request was unknown although the hub had read it."""
    found = answer(aged(stage))
    assert_shape(found)
    assert {path[-1]["found"]["code"] for path in walk(found["points"])}.isdisjoint({"unread", "never_read"})
    method = path_of(found, "method")[-1]
    assert (method["state"], method["found"]["code"], method["refreshing"]) == (tree.RUNNING, "method_squash", True)
    assert method["read_at"] == format_time(AGED)
    assert (found["facts_built_at"], found["facts_outdated"]) == (format_time(AGED), True)
    for path in walk(found["points"]):
        assert not (path[-1]["refreshing"] and path[-1]["state"] in tree.DONE), path[-1]["kind"]
        assert not (path[-1]["refreshing"] and path[-1]["children"]), "the flag of a group would be a computation"
    fresh = path_of(found, "fresh_facts")[-1]
    assert (fresh["state"], fresh["found"]["code"]) == (tree.RUNNING, "facts_waiting")
    assert found["done"] == sum(point["state"] in tree.DONE for point in found["points"]) < len(found["points"])


@pytest.mark.parametrize("stage", list(tree.STAGE_RULES))
def test_the_facts_are_fresh_only_while_the_stored_view_does_not_say_otherwise(stage: str) -> None:
    """Review 2 of #4848: the ageing step marks the view and leaves the decision, which judged these facts while they
    were fresh. Red before: the card called the facts fresh beside rules it showed as being read again."""
    fresh = viewed(source(stage))
    before = path_of(answer(fresh), "fresh_facts")[-1]
    assert (before["state"], before["found"]["code"]) == (tree.MET, "facts_fresh")
    assert fresh.shown_rules is not None
    found = answer(replace(fresh, shown_rules=tree.refreshed(fresh.shown_rules)))
    path = path_of(found, "fresh_facts")
    assert [node["state"] for node in path] == [tree.RUNNING] * 2, "the point of the hub with it"
    assert path[-1]["found"]["code"] == "facts_waiting"


def test_what_the_hubs_own_rows_say_goes_before_aged_facts() -> None:
    shown = rules_of(tree.FEATURE, review1=("fail", "missing"), draft=("pass", None))
    found = answer(aged(shown=shown, draft=True, mergeable="conflict", reviews=(tree.Review(1, 0, NOW),)))
    states = {
        kind: (node["state"], node["found"]["code"], node["refreshing"])
        for kind in ("open", "no_draft", "no_conflict", "review1_given", "review1_blockers")
        for node in path_of(found, kind)[-1:]
    }
    assert states == {
        "open": (tree.MET, "open", False),
        "no_draft": (tree.OPEN, "draft", False),
        "no_conflict": (tree.OPEN, "conflict", False),
        "review1_given": (tree.MET, "review_clean", False),
        "review1_blockers": (tree.MET, "no_blockers", False),
    }


@pytest.mark.parametrize(
    ("words", "shown", "expected"),
    [
        (("missing", "missing"), ("fail", "missing"), [(tree.OPEN, "review_missing"), (tree.OPEN, "review_missing")]),
        (("defects", "missing"), ("not_applicable", "missing"),
         [(tree.OPEN, "review_blocked"), (tree.RUNNING, "review_follows")]),
        (("missing", "missing"), None, [(tree.OPEN, "review_missing"), (tree.UNKNOWN, "review_missing")]),
    ],
)  # fmt: skip
def test_the_reviews_of_a_head_without_fresh_facts_are_those_of_the_records(
    words: tuple[str, str], shown: tuple[str, str] | None, expected: list[tuple[str, str]]
) -> None:
    """Whether a missing Review 2 holds the merge is a setting only a rule knows."""
    of_facts = None if shown is None else rules_of(tree.FEATURE, review2=shown)
    found = aged(shown=of_facts, words=words, reviews=())
    if shown is None:  # the hub keeps nothing of the head but its records (`decide.view_of`)
        nothing = tree.view(tree.of_branches((), HEAD), "develop")
        found = replace(recorded(replace(found, shown_rules=nothing), *words), shown_at=None)
    given = [path_of(answer(found), f"review{run}_given")[-1] for run in (1, 2)]
    assert [(node["state"], node["found"]["code"]) for node in given] == expected
    assert given[0]["read_at"] == format_time(READ), "the time the background read the records"


@pytest.mark.parametrize("rule", ["pass", "fail", "not_applicable", "unknown"])
@pytest.mark.parametrize("second", ["clean", "defects", "missing"])
@pytest.mark.parametrize("first", ["clean", "defects", "missing"])
def test_the_background_combines_the_reviews_of_a_release_and_the_page_only_shows_them(
    first: str, second: str, rule: str
) -> None:
    """KONZEPT E-101. Red before: the request combined both reviews with the stored rule. A base that asks for no
    reviews, or whose rule nobody judged, keeps the answer of the rule."""
    view = tree.view(rules_of(tree.MAIN, release_reviews=(rule, None)), "main")
    stored = tree.reviewed(view, (first, second), format_time(READ))
    words = {first, second}
    worst = "defects" if "defects" in words else ("missing" if "missing" in words else "clean")
    combined = {"clean": [tree.MET, "review_clean"], "defects": [tree.OPEN, "review_blocked"],
                "missing": [tree.OPEN, "review_missing"]}[worst]  # fmt: skip
    asked = rule in ("pass", "fail")
    assert stored["reviews"].get("release_reviews") == (combined if asked else None)
    entry = path_of(answer(source(tree.MAIN, shown_rules=stored, shown_at=AGED, reviews_at=READ)), "release_reviews")
    by_rule = {"not_applicable": [tree.NOT_NEEDED, "reviews_not_asked"], "unknown": [tree.UNKNOWN, "unread"]}
    assert [entry[-1]["state"], entry[-1]["found"]["code"]] == (combined if asked else by_rule[rule])
    assert entry[-1]["read_at"] == format_time(READ if asked else AGED)
    # the page shows the stored words as they are: another entry than the rows give changes the answer, the rows do not
    told = {**stored, "reviews": {"release_reviews": [tree.OPEN, "review_blocked"]}}
    for reviews in ((), source().reviews):
        shown = source(tree.MAIN, shown_rules=told, shown_at=AGED, reviews_at=READ, reviews=reviews)
        assert path_of(answer(shown), "release_reviews")[-1]["found"]["code"] == "review_blocked"


def test_a_missing_review_without_a_judged_rule_leaves_its_blockers_unknown_by_the_stored_entry() -> None:
    nothing = source(
        rules=None, reviews=(), shown_rules=tree.view(tree.of_branches((), HEAD), "develop"), facts_at=None
    )
    found = answer(recorded(nothing, "missing", "clean"))
    first, second = (path_of(found, f"review{run}_blockers")[-1] for run in (1, 2))
    assert (first["state"], first["found"]["code"], first["read_at"]) == (
        tree.UNKNOWN, "review_missing", format_time(READ),
    )  # fmt: skip
    assert (second["state"], second["found"]["code"]) == (tree.UNKNOWN, "never_read")


@pytest.mark.parametrize(
    ("opened", "expected"), [(True, [tree.OPEN, "review_blocked"]), (False, [tree.NOT_NEEDED, "review_found"])]
)
def test_a_review_that_follows_holds_the_merge_only_while_the_pull_request_is_open(
    opened: bool, expected: list[str]
) -> None:
    view = tree.view(rules_of(tree.FEATURE, review2=("not_applicable", "missing")), "develop")
    assert "review2" not in tree.reviewed(view, ("clean", "missing"), "t", opened=opened)["reviews"], "the rule says it"
    for stored in (view, tree.refreshed(view)):
        found = tree.reviewed(stored, ("clean", "defects"), "t", opened=opened)
        assert found["reviews"] == {"review1": [tree.MET, "review_clean"], "review2": expected}
        assert (tree.before(found)["reviews"]["review2"], tree.before(found)["reviews_at"]) == (expected, "t")


OF_THE_REQUEST = {
    "criteria_kept", "base_free", "verdicts", "duties", "green_checks", "github_approvals", "extra_approvals",
    "extra_checks", "extra_quiet", "switch", "account", "not_set_off", "no_freeze", "fresh_facts", "same_commit",
    "same_policy", "base_idle", "last_attempt", "driver", "approval",
}  # fmt: skip
"""The entries on the workgroup's and the hub's own state, which the executor's check judges at the request: they say so
with its time, as before the stored view."""


@pytest.mark.parametrize("stage", list(tree.STAGE_RULES))
@pytest.mark.parametrize("form", ["fresh", "read again", "moved to another base", "ended"])
@pytest.mark.parametrize("words", [("clean", "clean"), ("missing", "defects")], ids=["clean", "open"])
def test_the_same_rows_give_the_same_answer_whenever_they_are_asked(
    stage: str, form: str, words: tuple[str, str]
) -> None:
    """KONZEPT E-101. Red before: the entries of the reviews carried the time of the request. No state, finding, order
    or count depends on it, and no time but that of the entries the request itself judges (`OF_THE_REQUEST`)."""
    given = aged(stage, words=words) if form == "read again" else recorded(viewed(source(stage)), *words)
    if form == "moved to another base":
        given = replace(given, base="other")
    if form == "ended":
        given = recorded(replace(given, state="merged"), *words)
    early, late = (answer(replace(given, now=NOW + timedelta(hours=hours))) for hours in (1, 30))
    stamped = set()
    for one, other in zip(walk(early["points"]), walk(late["points"]), strict=True):
        if one[-1]["read_at"] != other[-1]["read_at"]:
            stamped.add(one[-1]["kind"])
            one[-1]["read_at"] = other[-1]["read_at"] = None
    assert early == late
    assert stamped <= OF_THE_REQUEST


def test_a_failed_rule_of_aged_facts_stays_open_and_a_newer_red_check_is_shown() -> None:
    red = replace(check("tests", "failure"), read_at=NOW)
    old = replace(check("extra", "failure", ident=8), read_at=AGED)
    found = answer(aged(shown=rules_of(tree.FEATURE, pr_text=("fail", None)), checks=(red, old)))
    text = path_of(found, "text")[-1]
    assert (text["state"], text["found"]["code"], text["refreshing"]) == (tree.OPEN, "text_broken", True)
    assert named(found)["tests"]["state"] == tree.OPEN
    extra = named(found)["extra"]
    assert (extra["state"], extra["found"]["code"], extra["refreshing"]) == (tree.RUNNING, "check_ignored", True), (
        "only the rule that is read again excused it"
    )
    assert named(found)["tests"]["refreshing"] is False, "its row is newer than the facts"
    green = path_of(found, "green_checks")[-1]
    assert (green["state"], green["refreshing"]) == (tree.RUNNING, True)


@pytest.mark.parametrize(("word", "code"), [("success", "checks_green"), ("none", "checks_none")])
def test_the_green_checks_of_a_direct_change_of_main_are_those_of_its_own_rule(word: str, code: str) -> None:
    """Its rule passes without any check, the workgroup's constraint asks for green ones: the entry says that there are
    none, and only fresh facts judge it."""
    shown = rules_of(tree.DIRECT, checks_without_ci=("pass", word))
    green = path_of(answer(aged(tree.DIRECT, shown=shown)), "green_checks")[-1]
    assert (green["state"], green["found"]["code"], green["refreshing"]) == (tree.RUNNING, code, True)


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (viewed(source()), (tree.MET, "approvals_reached", False, AGED)),
        (viewed(source(approvals=5), approvals=0), (tree.OPEN, "approvals_short", False, AGED)),
        (aged(), (tree.RUNNING, "approvals_read", True, AGED)),
        (aged(shown={**rules_of(tree.FEATURE), "approvals": 0}), (tree.RUNNING, "approvals_read", True, AGED)),
        (aged(shown={**rules_of(tree.FEATURE), "approvals": None}), (tree.UNKNOWN, "unread", True, AGED)),
        (source(), (tree.UNKNOWN, "unread", False, NOW)),
        (source(rules=None), (tree.UNKNOWN, "never_read", False, None)),
        (viewed(source(state="merged")), (tree.MET, "approvals_reached", False, AGED)),
    ],
    ids=["fresh", "too few in the view", "aged", "aged and too few", "aged without a count", "no view", "never read",
         "merged"],
)  # fmt: skip
def test_the_approvals_a_link_asks_for_are_those_of_the_stored_view_with_its_time(
    found: tree.Source, expected: tuple[str, str, bool, Any]
) -> None:
    """Red before: approvals of the kept facts were met and read now, also without a view of the head. While the facts
    are read again the entry says how many they counted and does not judge them, not even as too few."""
    answered = answer(replace(found, conditions=Conditions(github_approvals=1)))
    assert_shape(answered)
    path = path_of(answered, "extra_approvals")
    node, (state, code, refreshing, at) = path[-1], expected
    assert (node["state"], node["found"]["code"], node["refreshing"]) == (state, code, refreshing)
    assert node["read_at"] == (None if at is None else format_time(at))
    assert (path[-2]["state"] in tree.DONE) is (state == tree.MET), "the group counts it as its entry says"


def test_while_the_facts_are_read_again_the_workgroups_checks_and_approvals_are_the_stored_entries() -> None:
    """KONZEPT E-101: the background stores both entries with the view; the executor's answer of now and the kept facts
    of now change nothing of them."""
    shown = {**rules_of(tree.FEATURE), "approvals": 3}
    stored = {code: (outcome, word) for code, outcome, word in view_of(shown)["rules"]}
    assert (stored[constraints.NOT_GREEN], stored[constraints.APPROVALS]) == (
        (tree.HELD, "success"), (tree.HELD, None),
    )  # fmt: skip
    for facts, approvals in ((source().facts, 7), (aged().facts, None)):
        found = answer(aged(shown=shown, facts=facts, approvals=approvals))
        green, given = (path_of(found, kind)[-1] for kind in ("green_checks", "github_approvals"))
        assert (green["state"], green["found"]["code"], green["refreshing"]) == (tree.RUNNING, "checks_green", True)
        assert (given["state"], given["refreshing"]) == (tree.RUNNING, True)
        assert given["found"] == {"code": "approvals_read", "values": {"count": 3, "needed": 1}}
        assert {green["read_at"], given["read_at"]} == {format_time(AGED)}
    assert constraints.NOT_GREEN not in {rule[0] for rule in tree.view(shown, "develop")["rules"]}


def test_the_checks_of_a_group_keep_the_mark_of_what_is_read_again() -> None:
    names = tuple((f"check {index:03}", False) for index in range(40))
    found = answer(aged(shown=rules_of(tree.FEATURE, checks=RUNNING), details=tree.Details(not_started=names)))
    assert_shape(found)
    entries = path_of(found, "checks")[-1]["children"]
    opened = [entry for entry in entries if entry["kind"] == "checks_open"]
    assert {entry["refreshing"] for entry in opened} == {False}, "a group carries no mark of its own"
    assert {check["refreshing"] for entry in opened for check in entry["children"]} == {True}


def test_outcomes_of_another_commit_are_never_shown() -> None:
    found = answer(aged(shown={**rules_of(tree.FEATURE), "head": OTHER}))
    assert path_of(found, "text")[-1]["found"]["code"] == "never_read"
    assert (found["facts_built_at"], found["facts_outdated"]) == (None, False)


def test_only_the_stored_view_says_what_is_read_again_and_never_the_time_of_the_facts() -> None:
    """KONZEPT E-101: the request compares no age. The job turns the view with its next pass (`decide.view_of`); until
    then the outcomes stand as they were stored, with the time of their facts."""
    old = NOW - timedelta(days=2)
    shown = tree.view(rules_of(tree.FEATURE), "develop")
    for found in (answer(source(facts_at=old)), answer(source(facts_at=old, shown_rules=shown, shown_at=old))):
        text = path_of(found, "text")[-1]
        assert (text["state"], text["refreshing"], text["read_at"]) == (tree.MET, False, format_time(old))
        assert (found["facts_built_at"], found["facts_outdated"]) == (format_time(old), False)


def test_a_view_without_its_flag_or_of_another_base_counts_for_nothing() -> None:
    """The hub before this form stored the outcomes alone: the decision's own rules count until its next pass."""
    bare = rules_of(tree.FEATURE, pr_text=("fail", None))
    for shown in (bare, tree.view(bare, "staging"), tree.view({**bare, "head": OTHER}, "develop")):
        found = answer(source(shown_rules=shown, shown_at=AGED))
        assert path_of(found, "text")[-1]["state"] == tree.MET
        assert found["facts_outdated"] is False


@pytest.mark.parametrize("form", ["fresh", "read again"])
@pytest.mark.parametrize(("stage", "base"), [(tree.FEATURE, "main"), (tree.FEATURE, "staging"), (tree.MAIN, "develop")])
def test_a_pull_request_moved_to_another_base_shows_nothing_of_the_decision_for_the_old_one(
    stage: str, base: str, form: str
) -> None:
    """Red before: the view was refused, but the rules and the stage of the same decision still counted, so a pull
    request moved from develop to main showed the path of a change and its rules as met. The head stays the same."""
    judged = recorded(viewed(source(stage)), "clean", "clean") if form == "fresh" else aged(stage)
    before = answer(judged)
    assert (before["stage"], before["judged"]) == (stage, True)
    found = answer(replace(judged, base=base, decision_blockers=("merge_criteria",)))
    assert_shape(found)
    assert (found["stage"], found["judged"]) == (tree.guessed(base), False), "the name of the new base alone"
    assert (found["facts_built_at"], found["facts_outdated"]) == (None, False)
    hidden = set(tree.STAGE_RULES[tree.guessed(base)]) - {*OF_THE_ROW, *OF_THE_LINK, "merge_blockers", "merge_criteria"}
    for code in hidden:
        entry = path_of(found, tree.PLACES[code])[-1]
        assert (entry["state"], entry["found"]["code"], entry["read_at"]) == (tree.UNKNOWN, "never_read", None), code
    assert path_of(found, "path")[-1]["state"] == tree.UNKNOWN
    assert path_of(found, "criteria_kept")[-1]["state"] == tree.MET, "the workgroup's own row, no gate of that decision"
    for code in OF_THE_ROW:
        assert path_of(found, tree.PLACES[code])[-1]["state"] == tree.MET, "the hub's own rows say it"


@pytest.mark.parametrize(("stage", "base"), [(tree.FEATURE, "main"), (tree.MAIN, "develop")])
def test_a_new_decision_on_the_facts_of_the_old_base_shows_nothing_of_them(stage: str, base: str) -> None:
    """Review 2 of #4664. Red before: the decision after the move names the new base while the facts it used were built
    for the old one, so its rules, its stage and their time showed as those of the new base. The background says so with
    a view that has no time (`evaluation.decide.view_of`)."""
    rules = {**rules_of(stage), "base": base}
    nothing = tree.view(tree.of_branches((), HEAD), base)
    found = answer(source(stage, base=base, rules=rules, shown_rules=nothing, shown_at=None))
    assert_shape(found)
    assert (found["stage"], found["facts_built_at"]) == (tree.guessed(base), None)
    hidden = set(tree.STAGE_RULES[tree.guessed(base)]) - {*OF_THE_ROW, *OF_THE_LINK, "merge_blockers", "merge_criteria"}
    for code in hidden:
        entry = path_of(found, tree.PLACES[code])[-1]
        assert (entry["state"], entry["found"]["code"], entry["read_at"]) == (tree.UNKNOWN, "never_read", None), code
    assert path_of(found, "path")[-1]["state"] == tree.UNKNOWN
    assert path_of(found, "fresh_facts")[-1]["state"] == tree.RUNNING, "the facts of the new base are still to come"


def test_a_decision_from_before_the_base_was_kept_counts_by_the_base_of_its_view() -> None:
    bare = {key: value for key, value in rules_of(tree.FEATURE).items() if key != "base"}
    given = source(rules=bare, shown_rules=tree.view(bare, "develop"), shown_at=AGED)
    assert answer(given)["judged"] is True
    assert answer(replace(given, base="main"))["judged"] is False
    assert answer(source(rules=bare, state="merged"))["judged"] is True, "nobody moves the base of one that ended"


def test_the_own_rows_win_over_a_decision_that_is_still_fresh() -> None:
    """Red before: a draft set back on the same head stayed met, and a review recorded since stayed missing, until the
    next decision."""
    rules = rules_of(tree.FEATURE, review1=("fail", "missing"))
    given = source(rules=rules, draft=True, reviews=(tree.Review(1, 0, NOW),))
    found = answer(recorded(given, "clean", "defects"))
    states = {kind: path_of(found, kind)[-1]["state"] for kind in ("no_draft", "review1_given", "review2_given")}
    assert states == {"no_draft": tree.OPEN, "review1_given": tree.MET, "review2_given": tree.OPEN}
    released = answer(recorded(source(tree.MAIN, draft=True), "defects", "clean"))
    assert path_of(released, "no_draft")[-1]["state"] == tree.OPEN
    assert path_of(released, "release_reviews")[-1]["found"]["code"] == "review_blocked"


@pytest.mark.parametrize(("outcome", "state"), [("pass", tree.MET), ("fail", tree.OPEN)])
def test_a_new_head_without_facts_shows_what_its_branches_answer_and_nothing_more(outcome: str, state: str) -> None:
    rules = tree.of_branches((Rule("release_head", outcome, "policy", "", ""),), HEAD)
    unread = {"head": HEAD, "stage": tree.MAIN, "authorization": None, "rules": [["facts", "unknown", "x"]]}
    found = answer(source(tree.MAIN, rules=unread, shown_rules=tree.view(rules, "main")))
    head = path_of(found, "release_head")[-1]
    assert (head["state"], head["refreshing"], head["read_at"]) == (state, False, None)
    assert path_of(found, "path")[-1]["state"] == tree.UNKNOWN, "the path stands in the trusted configuration"
    assert (found["facts_built_at"], found["facts_outdated"]) == (None, False)


def test_a_finished_pull_request_shows_its_last_outcomes_and_reads_nothing_again() -> None:
    """The route selects the form from before for a pull request that is not open (`conditions.PULL`)."""
    ended = tree.before(tree.refreshed(tree.view(rules_of(tree.FEATURE), "develop")))
    found = answer(aged(state="merged", shown_rules=ended))
    text = path_of(found, "text")[-1]
    assert (text["state"], text["refreshing"], found["facts_outdated"]) == (tree.MET, False, False)
    assert (found["state"], found["facts_built_at"]) == ("merged", format_time(AGED)), "the stored word of its end"


def test_a_view_stored_with_the_former_name_of_the_view_before_stays_readable() -> None:
    first = tree.view(rules_of(tree.FEATURE), "develop")
    again = tree.refreshed(first)
    former = {tree.BEFORE_FORMER if key == tree.BEFORE else key: value for key, value in again.items()}
    assert (tree.before(first), tree.before(again), tree.before(former)) == (first, first, first)
    noted = tree.reviewed(former, ("clean", "defects"), "t")
    assert tree.before(noted)["reviews"] == noted["reviews"] != {}
    assert tree.refreshed(former) == former, "what is read again already stays as it is stored"


HOLDS: list[tuple[str, dict[str, Any], str]] = [
    ("switch_off", {"switch_on": False}, tree.OPEN),
    ("no_merge_account", {"account": False}, tree.OPEN),
    ("opt_out", {"set_off": True}, tree.OPEN),
    ("frozen", {"frozen": True}, tree.OPEN),
    ("merge_request_running", {"base_busy": True}, tree.RUNNING),
    ("policy_changed", {"policy_current": False}, tree.RUNNING),
    ("assessment_unavailable", {"decision_blockers": ("assessment_unavailable",)}, tree.OPEN),
    ("assessment_failed", {"decision_blockers": ("assessment_failed",)}, tree.OPEN),
    ("decision_contradictory", {"decision_blockers": ("decision_contradictory",)}, tree.OPEN),
    ("executor_unavailable", {"executor_ready": False}, tree.OPEN),
    ("github_refused", {"attempt": tree.Attempt(HEAD, "auto_merge", "refused", "github_refused", NOW)}, tree.OPEN),
    ("not_found", {"attempt": tree.Attempt(HEAD, "auto_merge", "failed", "not_found", NOW)}, tree.OPEN),
    ("approvals", {"conditions": Conditions(github_approvals=2), "shown_rules": viewed(source()).shown_rules,
                   "shown_at": NOW}, tree.OPEN),
    ("named_checks", {"conditions": Conditions(checks=("tests",)), "named_state": "failure"}, tree.OPEN),
    ("quiet_time", {"conditions": Conditions(quiet_minutes=90)}, tree.RUNNING),
]  # fmt: skip


@pytest.mark.parametrize(("code", "changes", "state"), HOLDS, ids=[code for code, _changes, _state in HOLDS])
def test_what_holds_a_merge_beside_the_rules_opens_its_entry(code: str, changes: dict[str, Any], state: str) -> None:
    found = answer(source(**changes))
    assert_shape(found)
    assert {node["state"] for node in path_of(found, tree.PLACES[code])} == {state}
    assert found["done"] == len(found["points"]) - 1


@pytest.mark.parametrize("stage", [tree.STAGING, tree.MAIN])
@pytest.mark.parametrize("reason", sorted(review.FAILURES | REFUSALS | {review.UNANSWERED}))
def test_a_release_whose_approval_or_own_merge_failed_at_github_opens_its_last_attempt(stage: str, reason: str) -> None:
    found = answer(source(stage, attempt=tree.Attempt(HEAD, "release", "refused", reason, NOW)))
    assert_shape(found)
    assert {node["state"] for node in path_of(found, tree.PLACES[reason])} == {tree.OPEN}
    assert path_of(found, "last_attempt")[-1]["found"] == {"code": "attempt_failed", "values": {"reason": reason}}


@pytest.mark.parametrize(
    ("rule", "codes"),
    [
        ("checks", (exception.MISMATCH, exception.NOT_ADMIN, exception.RULES_UNREAD, exception.REQUIRED)),
        ("not_mergeable", (merge_word.UNCLEAR, merge_word.BLOCKED, merge_word.BEHIND, merge_word.REVIEW)),
    ],
)
def test_a_reason_of_a_release_beside_open_checks_has_its_place_where_its_rule_fails(
    rule: str, codes: tuple[str, ...]
) -> None:
    """The refusal names the reason in place of the rule (`release.exception.excepted`), so the entry of the reason is
    never met while the rule fails."""
    found = answer(source(tree.MAIN, rules=rules_of(tree.MAIN, **{rule: ("fail", None)})))
    assert_shape(found)
    for code in codes:
        assert not {node["state"] for node in path_of(found, tree.PLACES[code])} & tree.DONE, code


def test_a_protection_rule_the_hub_does_not_know_opens_the_last_attempt() -> None:
    refused = tree.Attempt(HEAD, "release", "refused", "rule_required_signatures", NOW)
    found = path_of(answer(source(tree.MAIN, attempt=refused)), "last_attempt")[-1]
    assert found["found"] == {"code": "attempt_failed", "values": {"reason": "rule_required_signatures"}}


@pytest.mark.parametrize(("reason", "state"), [("task_closed", tree.OPEN), ("link_conditions", tree.MET)])
def test_a_refused_handoff_opens_its_last_attempt_only_when_auto_merge_takes_the_pull_request_no_more(
    reason: str, state: str
) -> None:
    """A link with conditions of its own stays with auto-merge, whose own entries say what is missing."""
    refused = tree.Attempt(HEAD, "coordinator", "refused", reason, NOW)
    assert path_of(answer(source(attempt=refused)), "last_attempt")[-1]["state"] == state


def test_a_release_that_waits_for_its_github_approval_shows_the_wait_and_not_every_point_met() -> None:
    waits = tree.Attempt(HEAD, "release", "queued", REVIEW_PENDING, NOW)
    found = answer(source(tree.MAIN, attempt=waits))
    assert_shape(found)
    assert {node["state"] for node in path_of(found, tree.PLACES[REVIEW_PENDING])} == {tree.RUNNING}
    entry = path_of(found, "last_attempt")[-1]["found"]
    assert entry == {"code": "attempt_waits", "values": {"reason": REVIEW_PENDING}}
    assert found["done"] == len(found["points"]) - 1
    other = answer(source(tree.MAIN, attempt=replace(waits, head_sha=OTHER)))
    assert path_of(other, "last_attempt")[-1]["state"] == tree.MET, "a request of another commit says nothing"


def test_a_release_that_waits_for_its_facts_shows_the_wait_and_another_request_leaves_it_to_the_facts() -> None:
    waits = tree.Attempt(HEAD, "release", "queued", "facts_pending", NOW)
    found = path_of(answer(source(tree.MAIN, attempt=waits)), "last_attempt")
    assert {node["state"] for node in found} == {tree.RUNNING}
    assert found[-1]["found"] == {"code": "attempt_waits", "values": {"reason": "facts_pending"}}
    other = path_of(answer(source(attempt=replace(waits, origin="auto_merge"))), "last_attempt")
    assert other[-1]["state"] == tree.MET


@pytest.mark.parametrize("reason", sorted(BASE_WAITS | BASE_ENDS))
def test_what_the_base_holds_back_shows_its_one_reason(reason: str) -> None:
    """ADR-1660 section 4, "The base is taken in": a wait runs, an end is open, each with its reason at the entry."""
    waits = reason in BASE_WAITS
    attempt = tree.Attempt(HEAD, "auto_merge", "queued" if waits else "refused", reason, NOW)
    found = answer(source(attempt=attempt))
    assert_shape(found)
    entry = path_of(found, tree.PLACES[reason])[-1]
    code = "attempt_waits" if waits else "attempt_failed"
    assert (entry["state"], entry["found"]) == (
        tree.RUNNING if waits else tree.OPEN,
        {"code": code, "values": {"reason": reason}},
    )


@pytest.mark.parametrize("reason", ["superseded", "cancelled", None])
def test_a_cancelled_request_names_the_merge_that_took_its_place(reason: str | None) -> None:
    attempt = tree.Attempt(HEAD, "auto_merge", "cancelled", reason, NOW)
    entry = path_of(answer(source(attempt=attempt)), "last_attempt")[-1]
    assert entry["found"] == {"code": "attempt_failed", "values": {"reason": reason or "cancelled"}}


@pytest.mark.parametrize("code", constraints.REASONS)
def test_a_constraint_of_the_workgroup_that_does_not_hold_opens_its_entry(code: str) -> None:
    clean = source()
    known = code != constraints.UNREAD
    held = {code: False} if known else {code: False, constraints.NOT_GREEN: None}
    kept = tuple((name, held.get(name, holds)) for name, holds in clean.kept)
    facts = tuple((name, held.get(name, holds)) for name, holds in clean.facts)
    path = path_of(answer(replace(clean, kept=kept, facts=facts)), tree.PLACES[code])
    assert {node["state"] for node in path} == {tree.OPEN if known else tree.UNKNOWN}


def test_the_tree_knows_every_job_and_every_wait_of_the_coordinator() -> None:
    assert set(tree.DRIVER_JOBS) == set(machine.KINDS) - {machine.HAND_BACK}
    # the coordinator leads only a pull request that is linked in a core repository, so two read reasons never come
    assert set(tree.DRIVER_WAITS) == {*machine.WAITS, *READ_REASONS} - {"not_tied", "not_core"}
    assert tree.DRIVER_LATE == machine.LATE_CAUSES


@pytest.mark.parametrize(
    ("driver", "state", "code"),
    [
        (None, tree.NOT_NEEDED, "driver_none"),
        (tree.Driver("review_1"), tree.RUNNING, "driver_job_review_1"),
        (tree.Driver("review_1", "review_running"), tree.RUNNING, "driver_waits_review_running"),
        (tree.Driver("ask"), tree.RUNNING, "driver_job_ask"),
        (tree.Driver("ask", "person_asked"), tree.OPEN, "driver_waits_person_asked"),
        (tree.Driver("ask", "session_asked"), tree.RUNNING, "driver_waits_session_asked"),
        (tree.Driver("review_1", "review_waits_device"), tree.RUNNING, "driver_waits_review_waits_device"),
        (tree.Driver("review_1", "review_refused"), tree.RUNNING, "driver_waits_review_refused"),
        (tree.Driver(None, "person_wait"), tree.OPEN, "driver_waits_person_wait"),
        (tree.Driver(None, "person_merge"), tree.OPEN, "driver_waits_person_merge"),
        (tree.Driver(None, "earlier_open"), tree.RUNNING, "driver_waits_earlier_open"),
        (tree.Driver(None, "heavy_queue"), tree.RUNNING, "driver_waits_heavy_queue"),
        (tree.Driver(None, "base_red"), tree.RUNNING, "driver_waits_base_red"),
        (tree.Driver(None, "a_reason_of_a_newer_hub"), tree.RUNNING, "driver_waits"),
        (tree.Driver(), tree.NOT_NEEDED, "driver_idle"),
        (tree.Driver(None, "merge_unknown", "merge_unknown"), tree.OPEN, "driver_late_merge_unknown"),
        (tree.Driver("review_2", None, "light_missing"), tree.OPEN, "driver_late_light_missing"),
    ],
)
def test_the_point_of_the_hub_says_what_the_hub_does_or_waits_for(
    driver: tree.Driver | None, state: str, code: str
) -> None:
    rules = rules_of(tree.FEATURE, review1=("fail", "missing"))
    found = answer(source(rules=rules, driver=driver))
    assert_shape(found)
    entry = path_of(found, "driver")[-1]
    assert (entry["state"], entry["found"]["code"]) == (state, code)


@pytest.mark.parametrize("stage", list(tree.STAGE_RULES))
def test_a_wait_of_the_hub_never_holds_a_pull_request_that_is_finished(stage: str) -> None:
    found = answer(source(stage, driver=tree.Driver("ask", "person_asked")))
    assert_shape(found)
    entry = path_of(found, "driver")[-1]
    assert (entry["state"], entry["found"]["code"]) == (tree.NOT_NEEDED, "driver_waits_person_asked")
    assert found["done"] == len(found["points"])


def test_a_merge_order_of_a_person_lifts_the_kind_of_the_change() -> None:
    rules = rules_of(tree.FEATURE, not_eligible=("fail", "no_class"))
    assert path_of(answer(source(rules=rules)), "change_class")[-1]["state"] == tree.OPEN
    lifted = path_of(answer(source(rules=rules, ordered=True)), "change_class")[-1]
    assert (lifted["state"], lifted["found"]["code"]) == (tree.MET, "class_ordered")


def test_whose_pull_request_it_is_is_an_entry_an_admins_merge_order_lifts() -> None:
    """The owner's decision of 2026-12-26: the hub merges by itself only an admin's pull request."""
    own = path_of(answer(source()), "by_admin")[-1]
    assert (own["state"], own["found"]["code"]) == (tree.MET, "from_admin")
    rules = rules_of(tree.FEATURE, not_admin=("fail", None))
    held = path_of(answer(source(rules=rules)), "by_admin")[-1]
    assert (held["state"], held["found"]["code"]) == (tree.OPEN, "from_member")
    lifted = path_of(answer(source(rules=rules, ordered=True)), "by_admin")[-1]
    assert (lifted["state"], lifted["found"]["code"]) == (tree.MET, "ordered_by_admin")


def test_the_release_of_rules_documents_shows_at_the_author() -> None:
    """ADR-4767: a member's released rules pull request keeps the word `by_release` with `not_admin`, and the entry says
    that the release stands in for an admin's pull request, not that it comes from one."""
    rules = rules_of(tree.FEATURE, not_admin=("pass", tree.BY_RELEASE), not_eligible=("not_applicable", "no_class"))
    found = answer(source(rules=rules))
    assert_shape(found)
    author = path_of(found, "by_admin")[-1]
    assert (author["state"], author["found"]["code"]) == (tree.MET, "rules_released")
    assert path_of(found, "change_class")[-1]["state"] == tree.NOT_NEEDED


def test_an_owners_pull_request_shows_whose_it_is_at_its_author_and_its_protected_paths() -> None:
    """The owner's decision of 2026-12-28 (`agent_hub.automerge.owners`): the stored rules keep the word `by_owner` with
    `not_admin` and `protected_path`, and both entries show `from_owner`, met; a member's protected path stays open."""
    rules = rules_of(tree.FEATURE, not_admin=("pass", tree.BY_OWNER), protected_path=("pass", tree.BY_OWNER))
    found = answer(source(rules=rules))
    author = path_of(found, "by_admin")[-1]
    assert (author["state"], author["found"]["code"]) == (tree.MET, "from_owner")
    paths = path_of(found, "protected_paths")[-1]
    assert (paths["state"], paths["found"]["code"]) == (tree.MET, "from_owner")
    held = path_of(answer(source(rules=rules_of(tree.FEATURE, protected_path=("fail", None)))), "protected_paths")[-1]
    assert (held["state"], held["found"]["code"]) == (tree.OPEN, "paths_protected")


def test_a_blocker_is_an_entry_of_the_review_that_names_it_and_never_of_the_other() -> None:
    harms = tuple((place, "regression") for place in range(1, 13))
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, merge_blockers=("fail", None)),
            reviews=(tree.Review(1, 0, NOW), tree.Review(2, 12, NOW, harms)),
        )
    )
    assert_shape(found)
    assert path_of(found, "review1_blockers")[-1]["state"] == tree.MET
    named = path_of(found, "review2_blockers")[-1]
    assert (named["state"], named["found"]["values"]) == (tree.OPEN, {"count": 12})
    assert [child["kind"] for child in named["children"]] == ["blocker"] * 9 + ["more"]
    assert named["children"][-1]["found"]["values"] == {"count": 3}


@pytest.mark.parametrize(
    ("word", "blockers", "given", "named"),
    [("missing", None, "review_follows", "review_follows"), ("defects", 2, "review_found", "blockers_after")],
)
def test_a_review_that_follows_the_merge_needs_nothing_before_it_and_says_so(
    word: str, blockers: int | None, given: str, named: str
) -> None:
    second = () if blockers is None else (tree.Review(2, blockers, NOW),)
    rules = rules_of(tree.FEATURE, review2=("not_applicable", word))
    state = "open" if blockers is None else "merged"  # a blocker recorded after the merge is repaired in a follow-up
    found = answer(source(rules=rules, reviews=(tree.Review(1, 0, NOW), *second), state=state))
    assert_shape(found)
    for kind, code in (("review2_given", given), ("review2_blockers", named)):
        node = path_of(found, kind)[-1]
        assert (node["state"], node["found"]["code"]) == (tree.NOT_NEEDED, code)
    left = [point["kind"] for point in found["points"] if point["state"] not in tree.DONE]
    assert left == ([] if state == "open" else ["ready"]), "its own row says that it is no longer open"


@pytest.mark.parametrize("level", ["pull", "task"])
def test_an_admins_release_is_named_as_the_reason_with_who_set_it_and_when(level: str) -> None:
    """ADR-1153, amendment of 2026-12-30: the entry of the missing Review 2 names the release the decision was taken
    with, its level, its person and its time; one with defects is named as such, and without a rule that follows the
    release names nothing."""
    release = {"level": level, "set_by": "01a2c7b8-0000-7000-8000-000000000001", "set_at": format_time(NOW)}
    first, named = (tree.Review(1, 0, NOW),), {"by": release["set_by"], "at": release["set_at"]}

    def released(outcome: str, word: str) -> dict[str, Any]:
        return {**rules_of(tree.FEATURE, review2=(outcome, word)), "release": release}

    follows = released("not_applicable", "missing")
    found = answer(source(rules=follows, reviews=first))
    assert_shape(found)
    node = path_of(found, "review2_given")[-1]
    assert (node["state"], node["found"]) == (tree.NOT_NEEDED, {"code": f"review_released_{level}", "values": named})
    defects = released("not_applicable", "defects")
    held = answer(source(rules=defects, reviews=(*first, tree.Review(2, 1, NOW))))
    assert path_of(held, "review2_given")[-1]["found"]["code"] == "review_found"
    waits = answer(source(rules=released("fail", "missing"), reviews=first))
    node = path_of(waits, "review2_given")[-1]
    assert (node["state"], node["found"]["code"]) == (tree.OPEN, "review_missing")


def test_a_blocker_of_a_review_that_follows_is_open_while_the_pull_request_is() -> None:
    """Red before: "2 blockers, repaired after the merge", although a recorded blocker holds the merge (ADR-1153,
    amendment of 2026-12-27) - also while the decision is older than the record."""
    rules = rules_of(tree.FEATURE, review2=("not_applicable", "missing"))
    found = answer(source(rules=rules, reviews=(tree.Review(1, 0, NOW), tree.Review(2, 2, NOW))))
    assert_shape(found)
    node = path_of(found, "review2_blockers")[-1]
    assert (node["state"], node["found"]) == (tree.OPEN, {"code": "blockers", "values": {"count": 2}})


def test_a_class_that_holds_nothing_any_more_is_still_told() -> None:
    found = answer(source(rules=rules_of(tree.FEATURE, not_eligible=("not_applicable", "unknown_reason"))))
    node = path_of(found, tree.PLACES["not_eligible"])[-1]
    assert (node["state"], node["found"]["code"]) == (tree.NOT_NEEDED, "class_unproven")


def test_the_switch_that_leaves_the_blockers_out_leaves_their_entries_out() -> None:
    rules = rules_of(tree.FEATURE)
    rules["rules"] = [rule for rule in rules["rules"] if rule[0] != "merge_blockers"]
    kinds = {path[-1]["kind"] for path in walk(answer(source(rules=rules))["points"])}
    assert not kinds & {"review1_blockers", "review2_blockers"}


@pytest.mark.parametrize("count", [0, 9, 10, 40, 400])
def test_any_number_of_checks_fits_and_failed_and_running_ones_come_first(count: int) -> None:
    checks = [check(f"check {index:03}", ident=index + 1) for index in range(count)]
    if count:
        checks[-1] = replace(checks[-1], conclusion="failure")
    if count > 1:
        checks[-2] = replace(checks[-2], status="in_progress", conclusion=None)
    rules = rules_of(tree.FEATURE, checks=("fail", "failure"))
    found = answer(source(rules=rules, checks=tuple(checks)))
    assert_shape(found)
    entries = path_of(found, "checks")[-1]["children"]
    assert entries[0]["kind"] == "all_checks"
    states = [entry["state"] for entry in entries[1:]]
    if count:
        assert states[0] == tree.OPEN
    if 1 < count < tree.WIDTH:
        assert states[1] == tree.RUNNING
    if count == 40:
        assert [entry["kind"] for entry in entries[1:]] == [
            "checks_open", "checks_running", "checks_passed", "checks_passed", "checks_passed", "checks_passed",
        ]  # fmt: skip
        assert entries[-1]["found"]["values"] == {"done": 8, "total": 8, "from": 31, "to": 38, "of": 38}
    if count == 400:
        assert entries[-1]["found"] == {"code": "more", "values": {"count": 338}}


def test_the_point_of_the_checks_counts_the_checks_and_never_says_all_green_while_the_rule_is_not_met() -> None:
    red = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=("fail", "failure")),
            checks=(check("tests", "failure"), check("lint"), check("docs", "skipped")),
        )
    )
    assert path_of(red, "checks")[-1]["found"] == {"code": "checks_part", "values": {"done": 1, "total": 3}}
    missing = answer(source(rules=rules_of(tree.FEATURE, checks=("fail", "missing"))))
    assert path_of(missing, "checks")[-1]["found"]["code"] == "part", "a required check that never ran"


def test_a_review_links_to_its_record_only_when_there_is_one() -> None:
    found = answer(source(reviews=(tree.Review(1, 0, NOW),)))
    assert path_of(found, "review1_given")[-1]["link"] == {"kind": "review", "run": 1}
    assert path_of(found, "review2_given")[-1]["link"] is None


def test_a_check_of_both_commits_is_one_entry_with_the_worse_state_and_the_hubs_status_is_none() -> None:
    own = tree.Check("status", "agent/hub", "", "completed", "success", 3, NOW)
    light = tree.Check("status", "agent/light-checks", "", "pending", None, 4, NOW)
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=("fail", "failure")),
            checks=(check("tests"), check("tests", "timed_out", ident=8), own, light),
        )
    )
    entries = path_of(found, "checks")[-1]["children"]
    assert [(entry["name"], entry["found"]["code"]) for entry in entries[1:]] == [("tests", "check_timed_out")]
    assert entries[1]["link"] == {"kind": "run", "id": 8}


def test_a_check_the_passed_rule_does_not_count_needs_nothing() -> None:
    details = tree.Details()
    checks = (check("tests"), check("cancel", "failure", ident=8), check("extra", "neutral", ident=9))
    found = answer(viewed(source(checks=checks, details=details)))
    assert_shape(found)
    entries = {entry["name"]: entry for entry in path_of(found, "checks")[-1]["children"]}
    assert (entries["cancel"]["state"], entries["cancel"]["found"]["code"]) == (tree.NOT_NEEDED, "check_ignored")
    assert (entries["extra"]["state"], entries["extra"]["found"]["code"]) == (tree.NOT_NEEDED, "check_skipped")


def test_the_background_names_the_checks_the_passed_rule_excused_and_the_page_only_finds_them() -> None:
    """KONZEPT E-101. Red before: the request worked out from the times of the rows which checks the rule had read."""
    own = tree.Check("status", "agent/hub", "", "completed", "failure", 3, NOW)
    checks = (check("tests"), check("cancel", "failure", ident=8), check("extra", "neutral", ident=9), own)
    rules = rules_of(tree.FEATURE)
    kept = [
        ["check_run", 8, "completed", "failure", "not_applicable", "check_ignored"],
        ["check_run", 9, "completed", "neutral", "not_applicable", "check_skipped"],
    ]
    assert tree.excused(rules, checks) == kept
    assert tree.excused(rules_of(tree.FEATURE, checks=("fail", "failure")), checks) == []
    many = tuple(check(f"check {index}", "failure", ident=index + 1) for index in range(300))
    assert len(tree.excused(rules, many)) == 300, "a cut would show the rest as open although the rule passed"
    again = tree.refreshed(tree.view(rules, "develop", kept))
    assert [one[4] for one in again["excused"]] == [tree.UNASKED, "not_applicable"], "a skipped one is skipped anyway"
    assert again[tree.BEFORE]["excused"] == kept


@pytest.mark.parametrize(
    "changes",
    [{"github_id": 11}, {"conclusion": "timed_out"}, {"status": "in_progress", "conclusion": None}, None],
    ids=["another run", "another conclusion", "running again", "no view"],
)
def test_a_check_the_view_does_not_name_as_it_is_now_is_never_excused(changes: dict[str, Any] | None) -> None:
    red = check("cancel", "failure", ident=8)
    given = source(checks=(check("tests"), red), details=tree.Details())
    assert named(answer(viewed(given)))["cancel"]["state"] == tree.NOT_NEEDED
    now = given if changes is None else viewed(replace(given, checks=(check("tests"), replace(red, **changes))), (red,))
    found = named(answer(now))["cancel"]
    assert (found["state"], found["refreshing"]) == (
        tree.RUNNING if changes and "status" in changes else tree.OPEN, False,
    )  # fmt: skip


def named(found: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The single checks of a tree with fewer than ten, by name."""
    return {entry["name"]: entry for entry in path_of(found, "checks")[-1]["children"] if entry["name"]}


RUNNING = ("fail", "pending")


def test_a_running_check_says_since_when_how_long_it_usually_takes_and_links_to_its_run() -> None:
    since = NOW - timedelta(minutes=4, seconds=5)
    going = replace(check("tests", None, "in_progress", ident=11), started_at=since)
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=RUNNING),
            checks=(
                replace(going, usual_seconds=290.0),
                replace(going, name="first run", github_id=12),
                replace(going, name="waits", status="queued", github_id=13),
                check("no start known", None, "queued"),
            ),
            details=tree.Details(),
        )
    )
    assert_shape(found)
    checks = named(found)
    assert {entry["state"] for entry in checks.values()} == {tree.RUNNING}
    assert checks["tests"]["found"] == {"code": "check_running_usual", "values": {"minutes": 4, "usual": 5}}
    assert checks["tests"]["link"] == {"kind": "run", "id": 11}
    assert checks["first run"]["found"] == {"code": "check_running_since", "values": {"minutes": 4}}
    assert checks["waits"]["found"] == {"code": "check_queued_since", "values": {"minutes": 4}}
    assert checks["no start known"]["found"] == {"code": "check_queued", "values": {}}
    assert path_of(found, "all_checks")[-1]["found"]["code"] == "checks_pending"


def test_skipped_and_helper_jobs_are_no_checks_and_are_not_shown() -> None:
    found = answer(
        source(
            checks=(check("tests"), check("cancel older runs", "skipped"), check("nothing to run")),
            details=tree.Details(helpers=frozenset({"cancel older runs", "nothing to run"})),
        )
    )
    assert set(named(found)) == {"tests"}
    assert path_of(found, "checks")[-1]["found"] == {"code": "checks_part", "values": {"done": 1, "total": 1}}


@pytest.mark.parametrize(
    ("review1", "start", "reason"),
    [
        (("fail", "missing"), None, "not_started_review1"),
        (("fail", "defects"), "done", "not_started_review1"),
        (("pass", "clean"), None, "not_started_waits"),
        (("pass", "clean"), "recorded", "not_started_waits"),
        (("pass", "clean"), "stale", "not_started_waits"),
        (("pass", "clean"), "claimed", "not_started_sent"),
        (("pass", "clean"), "done", "not_started_sent"),
        (("pass", "clean"), "failed", "not_started_refused"),
        (("pass", "clean"), "refused:rights_denied", "not_started_refused"),
    ],
)
def test_a_check_that_never_started_is_open_and_says_why(
    review1: tuple[str, str], start: str | None, reason: str
) -> None:
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=RUNNING, review1=review1),
            checks=(check("lint"),),
            details=tree.Details(not_started=(("tests", False), ("report", True), ("lint", False))),
            start=start,
        )
    )
    assert_shape(found)
    checks = named(found)
    assert (checks["tests"]["state"], checks["tests"]["found"]["code"]) == (tree.OPEN, reason)
    assert (checks["report"]["state"], checks["report"]["found"]["code"]) == (tree.OPEN, "not_started_step")
    assert checks["lint"]["state"] == tree.MET, "it started after the facts were built"
    overall = path_of(found, "all_checks")[-1]
    assert (overall["state"], overall["found"]["code"]) == (tree.OPEN, "checks_not_started"), "nothing runs"


def test_a_test_run_the_change_ignores_and_may_not_is_an_open_check_with_its_reason() -> None:
    """ADR-3374: no check on GitHub is behind it, so the entry is all that says why the head is held."""
    rows = (("hub/pulls", "ignore_task_closed"), ("hub/tasks", "ignore_unnamed"), ("hub/new", "a later reason"))
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=("fail", "failure")),
            checks=(check("lint"),),
            details=tree.Details(ignores=rows),
        )
    )
    assert_shape(found)
    checks = named(found)
    assert {name: (checks[name]["state"], checks[name]["found"]["code"]) for name, _reason in rows} == {
        "hub/pulls": (tree.OPEN, "ignore_task_closed"),
        "hub/tasks": (tree.OPEN, "ignore_unnamed"),
        "hub/new": (tree.OPEN, "check_failed"),
    }
    assert checks["hub/pulls"]["link"] == {"kind": "files"}
    assert checks["lint"]["state"] == tree.MET


def test_what_the_hub_judged_itself_is_an_open_check_with_its_reason_beside_the_rows() -> None:
    """ADR-3826, amendment of 2026-12-28: no run of GitHub is behind the judged database change notice or an aggregate
    of the light checks that does not count; the build keeps each among the rows (`check_details.HELD`), and its
    reason is a word of the tree."""
    held = tuple((f"held {reason}", reason) for reason in sorted(check_details.HUB_REASONS))
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=("fail", "failure")),
            checks=(check("lint"),),
            details=tree.Details(ignores=held),
        )
    )
    assert_shape(found)
    checks = named(found)
    assert {name: (checks[name]["state"], checks[name]["found"]["code"]) for name, _reason in held} == {
        name: (tree.OPEN, reason) for name, reason in held
    }
    assert checks["lint"]["state"] == tree.MET
    # each leads where it can be repaired: the notice to the pull request's text, the aggregate to the checks
    links = {reason: checks[name]["link"] for name, reason in held}
    assert links == {
        check_details.NOTICE_MISSING: {"kind": "pull"},
        check_details.AGGREGATE_FOREIGN: {"kind": "checks"},
        check_details.AGGREGATE_EARLIER: {"kind": "checks"},
        check_details.AGGREGATE_UNREAD: {"kind": "checks"},
    }
    assert set(tree.HELD_LINKS) == check_details.HUB_REASONS


def held(blockers: tuple[str, ...], rules: dict[str, Any] | None = None, **changes: Any) -> dict[str, Any] | None:
    return tree.held(rules or rules_of(tree.FEATURE), blockers, base="develop", now=NOW, **changes)


def test_a_decision_without_a_blocker_holds_nothing() -> None:
    assert held(()) is None


@pytest.mark.parametrize("outcome", ["fail", "unknown"])
@pytest.mark.parametrize(
    ("stage", "code"),
    [(stage, code) for stage, codes in tree.STAGE_RULES.items() for code in codes if code not in OF_THE_LINK],
)
def test_the_hold_of_a_failing_rule_is_what_its_entry_of_the_tree_says(stage: str, code: str, outcome: str) -> None:
    """The stored hold (`tree.HOLD`) and the page of the merge conditions never name different things, also of a rule
    the facts of the head did not answer (`unknown`): the hub did read the head, so neither says it never did."""
    rules = rules_of(stage, **{code: (outcome, None)})
    base = {tree.FEATURE: "develop", tree.STAGING: "staging"}.get(stage, "main")
    found = tree.held(rules, (code,), base=base, now=NOW, facts_at=NOW, count=2)
    assert found is not None
    assert found["found"]["code"] != "never_read"
    if code == "merge_blockers":
        word = {"fail": "blockers", "unknown": "unread"}[outcome]
        assert found == {"kind": "review1_blockers", "found": {"code": word, "values": {"count": 2}}}
        return
    # the pull request's row, from which the tree reads these two
    rows: dict[str, dict[str, Any]] = {"closed": {"state": "closed"}, "draft": {"draft": True}}
    row = rows.get(code, {})
    shown = answer(source(stage, rules=rules, decision_blockers=(code,), mergeable=None, **row))
    entry = path_of(shown, tree.PLACES[code])[-1]
    assert found == {"kind": tree.PLACES[code], "found": entry["found"]}
    assert code not in rows or entry["found"]["code"] == code
    assert found["found"]["code"] in tree.FOUND
    assert entry["state"] not in tree.DONE


@pytest.mark.parametrize("code", sorted(BY_A_PERSON))
def test_the_hold_of_a_head_only_a_person_merges_names_the_person_as_the_next_actor(code: str) -> None:
    """Red before for `rules_release`: the page named the hub, which waits there for an admin's release."""
    found = held((code,), rules_of(tree.FEATURE, **{code: ("fail", None)}))
    assert found is not None
    assert found["found"]["code"] in nextstep.HELD_BY_PERSON


@pytest.mark.parametrize(("code", "word"), [("closed", "closed"), ("not_open", "closed"), ("draft", "draft")])
def test_the_hold_of_a_closed_or_draft_pull_request_names_it(code: str, word: str) -> None:
    """The tree answers these from the pull request's row; the stored hold said `unread` for them."""
    assert held((code,)) == {"kind": tree.PLACES[code], "found": {"code": word, "values": {}}}


@pytest.mark.parametrize("reason", sorted(check_details.HUB_REASONS))
def test_what_the_hub_holds_the_checks_for_itself_is_the_hold_and_not_the_word_of_the_rule(reason: str) -> None:
    """A head whose aggregate judged an earlier definition of the checks: every check is green on GitHub, and the
    stored hold says why the hub does not merge."""
    details = tree.Details(ignores=((f"held {reason}", reason),))
    rules = rules_of(tree.FEATURE, checks=("fail", "pending"))
    assert held(("checks",), rules, details=details) == {"kind": "all_checks", "found": {"code": reason, "values": {}}}
    pending = {"kind": "all_checks", "found": {"code": "checks_pending", "values": {}}}
    assert held(("checks",), rules) == pending


@pytest.mark.parametrize(
    ("blockers", "kind", "code"),
    [
        (("frozen", "checks"), "no_freeze", "frozen"),
        (("assessment_unavailable", "merge_criteria"), "assessor", "assessor_unavailable"),
        (("merge_criteria",), "criteria_kept", "criteria_missing"),
        (("decision_contradictory",), "assessor", "assessor_failed"),
        (("approvals",), "extra_approvals", "unread"),
        (("a code of a newer hub",), "assessor", "unread"),
    ],
)
def test_the_first_blocker_beside_the_rules_is_the_hold(blockers: tuple[str, ...], kind: str, code: str) -> None:
    """The gates of the hub come first; a code without an open entry of its own is never shown as met."""
    assert held(blockers) == {"kind": kind, "found": {"code": code, "values": {}}}


def test_missing_facts_are_the_hold_of_a_head_the_hub_reads_again() -> None:
    rules = {"head": HEAD, "stage": None, "authorization": None, "rules": [["facts", "unknown", "not_read_yet"]]}
    assert held(("facts",), rules) == {"kind": "fresh_facts", "found": {"code": "facts_waiting", "values": {}}}


def test_a_matrix_job_that_never_started_is_named_without_the_placeholder_of_its_value() -> None:
    names = ("tests (${{ matrix.shard }})", "tests (${{ matrix.system }})")
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=RUNNING),
            checks=(),
            details=tree.Details(not_started=tuple((name, False) for name in names)),
        )
    )
    shown = {path[-1]["key"] for path in walk(found["points"]) if path[-1]["name"] == "tests (…)"}
    assert len(shown) == len(names), "each keeps its own address"


def test_a_run_the_time_limit_stopped_says_so_and_is_no_failed_test() -> None:
    found = answer(
        source(
            rules=rules_of(tree.FEATURE, checks=("fail", "failure")),
            checks=(
                check("tests", "cancelled", ident=21),
                check("types", "cancelled", ident=22),
                check("lint", "failure"),
            ),
            details=tree.Details(time_limit=frozenset({21})),
        )
    )
    codes = {name: entry["found"]["code"] for name, entry in named(found).items()}
    assert codes == {"tests": "check_timed_out", "types": "check_cancelled", "lint": "check_failed"}


def test_nothing_the_pull_request_does_not_touch_is_needed_and_still_counts_as_met() -> None:
    found = answer(source(rules=rules_of(tree.FEATURE, migrations=("pass", "untouched"))))
    entry = path_of(found, "migrations")[-1]
    assert (entry["state"], entry["found"]["code"]) == (tree.NOT_NEEDED, "migrations_untouched")
    # the migrations, the protected paths, the two entries on rules documents (ADR-4767) and the class
    assert path_of(found, "files")[-1]["found"]["values"] == {"done": 5, "total": 5}


@pytest.mark.parametrize("stage", [tree.MAIN, tree.DIRECT])
def test_a_release_waits_for_the_word_of_a_person_for_exactly_this_commit(stage: str) -> None:
    for attempt in (None, tree.Attempt(OTHER, "api", "queued", None, NOW)):
        found = answer(source(stage, attempt=attempt))
        assert path_of(found, "approval")[-1]["state"] == tree.OPEN
    assert path_of(answer(source(stage)), "approval")[-1]["state"] == tree.MET


def test_a_release_into_staging_asks_for_no_approval() -> None:
    found = answer(source(tree.STAGING, attempt=None))
    assert "approval" not in {path[-1]["kind"] for path in walk(found["points"])}
    assert found["done"] == len(found["points"])


@pytest.mark.parametrize(
    ("read", "conclusion", "state", "code"),
    [
        (False, "failure", tree.OPEN, "check_failed"),
        (False, "success", tree.MET, "check_passed"),
        (True, "failure", tree.NOT_NEEDED, "check_ignored"),
        (True, "neutral", tree.NOT_NEEDED, "check_skipped"),
    ],
)
def test_checks_that_changed_after_the_decision_are_never_shown_as_met(
    read: bool, conclusion: str, state: str, code: str
) -> None:
    """Red on the old state: the decision had passed, a check turned red after it, and the tree called the checks
    fulfilled and the red one ignored until the next decision. A check the decision's facts already read (`read`) stays
    as the decision took it, whatever the time of its row."""
    one = replace(check("tests", conclusion), read_at=NOW + timedelta(seconds=1))
    given = source(outdated=True, checks=(one, check("lint")), details=tree.Details())
    found = answer(viewed(given, (one,) if read else ()))
    assert_shape(found)
    overall = path_of(found, "all_checks")[-1]
    assert (overall["state"], overall["found"]["code"]) == (tree.RUNNING, "facts_waiting")
    assert path_of(found, "checks")[-1]["state"] == (tree.OPEN if state == tree.OPEN else tree.RUNNING)
    entry = named(found)["tests"]
    assert (entry["state"], entry["found"]["code"]) == (state, code)
    fresh = path_of(found, "fresh_facts")[-1]
    assert (fresh["state"], fresh["found"]["code"]) == (tree.RUNNING, "facts_waiting")
    assert unmet(found) == {"review1", "checks", "files", "hub"}, "what rests on the checks, nothing else"


def unmet(found: dict[str, Any]) -> set[str]:
    return {point["kind"] for point in found["points"] if point["state"] not in tree.DONE}


@pytest.mark.parametrize(
    ("stage", "code", "kind"),
    [
        (tree.FEATURE, "guard", "verdict"),
        (tree.FEATURE, "migrations", "migrations"),
        (tree.STAGING, "release_gate", "release_gate"),
    ],
)
def test_a_passed_rule_on_a_check_waits_while_the_decision_is_outdated(stage: str, code: str, kind: str) -> None:
    """Red on the old state: a gate that turned red after the decision still read as passed in its own entry."""
    entry = path_of(answer(source(stage, outdated=True)), kind)[-1]
    assert (entry["state"], entry["found"]["code"]) == (tree.RUNNING, "facts_waiting")
    failed = path_of(answer(source(stage, outdated=True, rules=rules_of(stage, **{code: ("fail", "failure")}))), kind)
    assert failed[-1]["state"] == tree.OPEN


@pytest.mark.parametrize(
    ("stage", "code", "word", "kind"),
    [
        (tree.FEATURE, "guard", "by_reviews", "verdict"),
        (tree.FEATURE, "migrations", "untouched", "migrations"),
        (tree.STAGING, "release_gate", "none", "release_gate"),
    ],
)
def test_a_rule_that_asks_for_no_check_never_waits(stage: str, code: str, word: str, kind: str) -> None:
    rules = rules_of(stage, **{code: ("pass", word)})
    assert path_of(answer(source(stage, outdated=True, rules=rules)), kind)[-1]["state"] in tree.DONE


@pytest.mark.parametrize(
    ("mergeable", "state", "code"),
    [
        ("clean", tree.MET, "no_conflict"),
        ("conflict", tree.OPEN, "conflict"),
        (None, tree.RUNNING, "facts_waiting"),
    ],
)
def test_a_conflict_after_the_decision_is_shown_at_once(mergeable: str | None, state: str, code: str) -> None:
    """Red on the old state: a conflict the hub had already read stayed "no conflict" until the next decision."""
    entry = path_of(answer(source(outdated=True, mergeable=mergeable)), "no_conflict")[-1]
    assert (entry["state"], entry["found"]["code"]) == (state, code)
    assert path_of(answer(source(mergeable=mergeable)), "no_conflict")[-1]["state"] == tree.MET


def test_a_failing_rule_of_the_checks_stays_open_while_the_decision_is_outdated() -> None:
    found = answer(source(outdated=True, rules=rules_of(tree.FEATURE, checks=("fail", "failure"))))
    overall = path_of(found, "all_checks")[-1]
    assert (overall["state"], overall["found"]["code"]) == (tree.OPEN, "checks_failed")


def test_a_conflict_github_has_not_judged_is_unknown_and_never_open() -> None:
    rules = rules_of(tree.FEATURE, not_mergeable=("fail", None))
    entry = path_of(answer(source(rules=rules, mergeable="unknown")), "no_conflict")[-1]
    assert (entry["state"], entry["found"]["code"]) == (tree.UNKNOWN, "conflict_unjudged")


def test_the_verdict_of_a_repository_without_a_guard_is_the_reviews_themselves() -> None:
    entry = path_of(answer(source(rules=rules_of(tree.FEATURE, guard=("pass", "by_reviews")))), "verdict")[-1]
    assert (entry["state"], entry["found"]["code"]) == (tree.NOT_NEEDED, "verdict_by_reviews")
