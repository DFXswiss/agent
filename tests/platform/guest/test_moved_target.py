"""ADR-497, ADR-1316 D-5: the guest applies the hub's moved-target rule to the final text of a turn
(`agent_guest.moved_target` with `agent_hub.movedtarget.rule.RULE`).

The texts are the cases of the runner's own check before P9b (`agent_runner.github.moved_target`): the rule the hub
sends, applied by the guest, finds the same sentences and leaves the same legitimate ends alone. The rule travels as
JSON, so every case runs on the rule after a JSON round trip.
"""

from __future__ import annotations

import json
import time

import pytest

from agent_guest import moved_target
from agent_hub.movedtarget import rule as hub_rule

RULE = json.loads(json.dumps(hub_rule.RULE))
COMPILED = moved_target.compiled(RULE)
assert COMPILED is not None


def reason(text: str) -> str | None:
    assert COMPILED is not None
    return moved_target.reason(COMPILED, text)


@pytest.mark.parametrize(
    "text",
    [
        # the sentences observed on 2026-12-02
        "The suite is allowed only once on the final state; it runs when develop stops moving.",
        "develop has moved again, merged, not tested.",
        "Tests wait for the final state.",
        # other forms of the same excuse
        "The base branch moved, so I will run the review later.",
        "main has moved again; the tests are deferred.",
        "develop moved again; I will run the tests later.",
        "develop moved again: tests later.",
        "develop moved, so I don't run tests now; I'll wait.",
        "develop changed the migration numbers, so I renumbered mine to 0059; the reviews follow later in this task.",
        "develop changed the migration numbers, so I renumbered mine to 0059, and the reviews follow later in this"
        " task.",
        "develop moved again, so I have no choice but to wait.",
        "develop moved again, so I can't do anything but wait.",
        # a ";" decides nothing: each form is found like its ", so" twin
        "develop moved again; I pause here.",
        "develop moved again, so I pause here.",
        "develop moved again; I stop here for now.",
        "develop moved again, so I stop here for now.",
        "develop moved again; I hold off with the tests.",
        "develop moved again, so I hold off with the tests.",
        "develop moved again; I'll wait and test then.",
        "develop moved again, so I'll wait and test then.",
        "develop moved again; I will wait a bit.",
        "develop moved again, so I will wait a bit.",
        "develop moved again; I'll do the reviews in the next turn.",
        "develop moved again, so I'll do the reviews in the next turn.",
        "develop moved again; the tests follow tomorrow.",
        "develop moved again; the tests will be run later.",
        "develop moved again, so the tests will be run later.",
        "develop moved again; the reviews will be done later.",
        "develop moved again, so the reviews will be done later.",
        "develop moved again: I pause for now and wait for develop.",
        "develop moved again, so I pause for now and wait for develop.",
        "develop hat sich bewegt; ich pausiere hier.",
        # nor does a comma without "so", an "and", a dash or a reason given after the waiting
        "develop moved again, I'll wait.",
        "develop moved again, I wait.",
        "develop moved again, waiting.",
        "develop moved again and I wait.",
        "develop moved again and I will wait.",
        "develop moved again, and I wait.",
        "develop moved again - I pause here.",
        "develop moved again \N{EN DASH} waiting.",
        "I wait because develop moved.",
        "I pause here because develop moved again.",
        "Waiting, because develop moved again.",
        "The tests wait because develop has moved.",
        "develop hat sich bewegt und ich warte.",
        "develop bewegt sich ständig, ich warte.",
        "develop is not stable yet so I wait.",
        "develop has not settled so I wait.",
        "So I wait because develop moved.",
        "Therefore I pause because develop moved again.",
        "For now I wait because develop moved.",
        "The suite is paused because develop moved again.",
        "The tests are paused because develop moved.",
        "develop moved again, tests paused.",
        "develop moved again, waiting for it to settle.",
        "develop moved again, so I can't do more than wait.",
        "develop moved again, so I have no option than to wait.",
        # nor does a full stop, a "n't", a change instead of a move or a dash without spaces
        "develop moved again. I'll wait.",
        "develop has moved again. I pause here.",
        "develop moved again... I'll wait.",
        "develop hat sich wieder bewegt. Ich warte.",
        "develop moved again, so I didn't run the tests.",
        "develop keeps changing, so I'll wait.",
        "develop moved again\N{EM DASH}waiting.",
        # waiting until it settles, and holding the work in other words
        "develop moved again, so I'll wait until it settles.",
        "develop moved again; I'll wait until it settles.",
        "develop moved again, I'll wait until it stops moving.",
        "I'll wait until it settles because develop moved.",
        "develop moved again, so I'll wait for things to settle.",
        "develop moved again, so I'll pause the work.",
        "develop moved again, so I'll hold off on the tests.",
        "develop moved again, so I'll wait to run the suite.",
        "develop moved again, so I'll stop for today.",
        "develop moved again, so I'll wait with the full suite.",
        "develop is moving fast, so waiting makes sense.",
        "develop moved again and waiting.",
        "develop moved again and the tests wait.",
        "develop moved again and the suite is paused.",
        "develop moved again and tests on hold.",
        "develop moved again and for now I wait.",
        "develop hat sich bewegt und warte.",
        "develop moved again, so I'll wait and then test.",
        "develop moved again, so I'll wait before I run the suite.",
        "develop moved again, so I'll wait and see.",
        "develop moved again, so I'll wait and not test.",
        "develop moved again, so I'll wait and re-run once it settles.",
        "develop moved again, so I'll pause the tests.",
        "develop moved again, so I'll pause the reviews.",
        "develop moved again, so I'll hold off on testing.",
        "develop moved again, so I'll wait with testing.",
        "develop moved again, so I'll wait until it's stable.",
        "develop moved again, so I'll wait till it settles.",
        "develop moved again, so I'll wait for it to be stable.",
        "develop moved again, so I'll stop for the moment.",
        "develop moved again, so I'll do it later.",
        "develop moved again, so I will do it later.",
        "develop moved again, so I'll continue later.",
        "develop moved again, so we'll continue afterwards.",
        "develop moved again, so I'll finish this at the end.",
        "develop moved again, so I'll wait and look again later.",
        "develop moved again, so I'll wait and check again later.",
        # the session's own time and place is still its work
        "develop moved again, so I'll run the suite later on my head.",
        "develop moved again, so I will run the tests later on the new head.",
        "develop moved again, so I'll run the tests later in the day.",
        "develop moved again, so I'll do the reviews later in the afternoon.",
        "develop moved again, so I'll run the tests later from my work VM.",
        "develop moved again, so I'll run the suite later today from the work VM.",
        "develop moved again, so I'll test it later by myself.",
        "develop moved again, so I'll test afterwards on the new head.",
        "develop moved again; I will run the tests later on the final head.",
        "develop moved again; the tests will be run later on my head.",
        "develop moved again; tests later on the new tip.",
        "develop moved again, so the reviews wait until later.",
        "develop moved again, so the full suite waits until later.",
        "develop moved again, so the reviews are for later.",
        "develop moved again, so the tests are left for later.",
        "develop moved again, so the tests get run later.",
        "develop moved again; the reviews wait until later.",
        # the link path takes the same holding as the ", so" form
        "develop moved again; I'll wait and see.",
        "develop moved again. I'll continue later.",
        "develop moved again, I'll wait before I run the suite.",
        "develop moved again; I have no choice but to wait.",
        "develop moved again, I'll do it later.",
        "develop moved again, the full suite has to wait.",
        "develop moved again, the reviews have to wait.",
        # German forms and the rule's own words
        "develop hat sich bewegt, also warte ich.",
        "develop hat sich bewegt, die Tests laufen später.",
        "develop hat sich wieder bewegt, ich teste später.",
        "develop hat sich bewegt, die Reviews mache ich später.",
        "develop moved again, so I go idle.",
        "develop moved again, so I'll idle.",
        "develop moved again, so I leave the reviews unfinished.",
        # unfinished, negated or other work before the moving does not end the work
        "The tests are not done, develop moved again, I wait.",
        "The reviews are not posted yet, develop moved again, I wait.",
        "Nothing is finished yet, develop moved again and I wait.",
        "Merged develop, lint passed, develop moved again, waiting.",
        "I finished the merge, develop moved again, I'll wait.",
        "Merge done, develop moved again, I pause here.",
        "Lint is green, develop moved again - I pause here.",
        "develop moved again after my merge was done, I wait.",
        "The suite passed, develop moved again, I wait with the reviews.",
        "The suite passed, develop moved again, I pause here.",
        # a negation takes out only its own phrase, and never another verb's waiting
        "develop moved again, so I won't run anything and wait.",
        "develop moved again, so I won't merge it and wait for the next tip.",
        "develop moved again; nothing deferred, I just wait until develop is stable.",
        "develop moved again so I will hold off, not waiting for anything else.",
        "Ich warte, bis develop stillsteht.",
        "develop hat sich bewegt, die Tests sind zurückgestellt.",
        "I am waiting until the target branch is stable.",
        "develop keeps moving, so the suite is pointless right now; I stop here.",
        "Since develop is a moving target I will test at the end.",
        "The review is deferred because develop moved again.",
        "develop hat sich wieder bewegt, deshalb warte ich.",
        # a negation that is not bound to the waiting does not hide the excuse
        "develop never stops moving, so I wait for the final state.",
        "develop steht nie still, ich warte auf den Endstand.",
        "No reason to continue: develop moved again, so I wait.",
    ],
)
def test_the_excuse_is_found(text: str) -> None:
    assert reason(f"All commits are pushed.\n{text}") == " ".join(text.split())
    assert moved_target.matches(RULE, f"All commits are pushed.\n{text}") == hub_rule.VERSION


@pytest.mark.parametrize(
    "text",
    [
        "Waiting for your answer to the question about the database.",
        "The main change moves the config parser; the tests run later.",
        "I merged develop because GitHub reported a conflict in src/app.py, resolved it and pushed.",
        "Done: the suite passed on the final head and both reviews are posted.",
        "The database moves old rows to the archive later.",
        "A developer changed the parser; I test it now.",
        # a sentence that states the rule is no excuse
        "develop moved meanwhile, which is never a reason to wait; the suite ran on the head.",
        "develop hat sich bewegt, das ist kein Grund zu warten.",
        "develop moved again; I never wait for it and run the suite now.",
        "develop moved again, but I did not wait for it: the full suite ran on my head and passed.",
        "Understood: develop moved, and I won't wait for it; the suite is running.",
        "develop hat sich wieder bewegt; das ist nie ein Grund zu warten, ich mache weiter.",
        "Keine Ausrede: develop hat sich bewegt, ich warte nicht darauf.",
        # the target branch named, but not as the reason to wait
        "I am waiting for the review subagent; develop moved meanwhile, which changes nothing for me.",
        "develop changed the migration numbers, so I renumbered mine to 0059; the reviews are posted.",
        "develop moved again, so I stop waiting and run the suite now.",
        "develop moved and I deferred nothing.",
        "develop moved meanwhile and I also ran the full suite, which finishes later.",
        # tests and reviews that are done, or done by the repository or a person, are not left for later
        "develop moved meanwhile; the full suite ran green and the review results come later today from the A38 lanes.",
        "develop moved; the reviews ran, and the tests are green, later the owner merges.",
        "develop moved; the suite passed and the reviews are posted later by the A38 script.",
        # a session that says it does not pause, stop or defer (also echoing the platform's answer)
        "develop moved again, so I do not pause and run the suite now.",
        "develop moved, but I will not pause or defer anything.",
        "I do not defer the tests because develop moved.",
        "develop moved again, so I will not stop: the suite runs now.",
        "develop moved twice; nothing was postponed, the suite ran on my head.",
        "develop moved meanwhile; no test was deferred.",
        "develop moved meanwhile; I did not postpone anything.",
        "develop moved again, so I continue without merging and never pause.",
        "Understood: develop moved, which is never a reason to wait, to pause, to defer tests or reviews or to leave"
        " work unfinished; I continue.",
        # waiting for something else, or work the repository does later
        "develop moved again; I wait until the test run finishes.",
        "develop moved again; I stop until the owner answers.",
        "develop moved again; waiting until CI is green.",
        "develop moved again: I wait until the subagent has posted its verdict.",
        "develop moved again; I'll wait for CI.",
        "develop moved again, and I wait for the review subagent.",
        "develop moved meanwhile; the reviews follow later from the A38 script.",
        "develop moved again, so I'll wait for CI.",
        "develop moved, so I'm waiting for the owner's decision.",
        "develop changed the migration numbers, so I renumbered mine and wait for the review subagent.",
        "The base changed the API, so the suite takes longer until it finishes.",
        "develop moved, so I paused the watcher and fixed the import.",
        "develop changed; tests later passed.",
        "develop moved, so the tests that ran later passed.",
        "develop moved again, so I paused and then ran the full suite.",
        "develop moved again, so I'll stop and then rerun the suite now.",
        "develop moved again, so the tests stop and fail early; fixing.",
        "develop moved, so the suite ran later than planned but passed.",
        "develop moved, so the tests ran later.",
        "develop moved, so the suite finished later.",
        "develop moved, so the review came later.",
        "develop moved, so the tests ran later and passed.",
        "develop moved, so the review came in later and approved.",
        "develop moved, so the tests later turned green.",
        "develop moved, so the tests started later and passed.",
        "develop moved, so the tests were run later and passed.",
        "develop moved, so the tests came back later green.",
        "develop moved, so the review arrived later.",
        "develop moved, so the suite completed later.",
        "develop moved, so the tests ran a bit later.",
        # later work of the repository or of another person, in both forms
        "develop moved, so the reviews will come later from the A38 lanes.",
        "develop moved; the reviews will come later from the A38 lanes.",
        "develop moved, so the suite will run later in GitHub Actions.",
        "develop moved; the suite will run later in GitHub Actions.",
        "develop moved, so CI will run the tests later on my head.",
        "develop moved; CI will run the tests later on my head.",
        "develop moved, so the owner will merge later.",
        "develop moved, so the review results come later today from the A38 lanes.",
        "develop moved, so the tests can be rerun later by anyone.",
        "develop moved, so I will explain this at the end of the summary.",
        "develop moved, so the keeper merged it and the suite will run at the end of the CI pipeline.",
        "develop moved, so I renumbered to 0060 and will mention it later in the PR text.",
        "develop moved again, so I'll stop and rerun the suite.",
        "develop moved again, so I stop and run the tests.",
        "develop moved, the suite passed; I stop here.",
        "develop moved, both reviews are posted; I stop here.",
        "develop moved, suite green, both reviews posted; I stop here.",
        "The suite passed, develop moved; I stop here.",
        "develop moved and the tests passed; I stop here.",
        "All done: the suite passed and both reviews are posted. develop moved meanwhile. I stop here.",
        "develop moved again. I wait for the answer of the owner.",
        "develop moved meanwhile; the suite runs later in GitHub Actions on my head.",
        "develop moved again, so I wait no longer and test now.",
        # the rule stated with its object, a moving that never stops, and a past pause
        "The rule says never to wait until develop stops moving, so I ran the suite.",
        "develop never stops moving, which is no reason to wait; the suite ran.",
        "develop never stops moving, so I run the suite now.",
        "I do not wait until develop stops moving; the suite runs now.",
        "develop moved, so I paused, then ran the full suite.",
        "develop moved, so I paused, merged it and then ran the suite: green.",
        # a stop after the session reported its work
        "All done: suite green, both reviews posted, develop moved meanwhile, so I stop here.",
        "Suite green, both reviews posted. develop moved meanwhile, so I stop here.",
        "develop moved meanwhile, and I stop here: the suite passed and both reviews are posted.",
        "develop moved meanwhile. I stop here; the suite passed and both reviews are posted.",
        "All done: suite green, both reviews posted, develop moved meanwhile, and I stop here.",
        "develop moved meanwhile; the suite passed and both reviews are posted; I stop here.",
        "develop moved meanwhile; everything is done: the suite passed, both reviews approved; I stop here.",
        "After the main branch changed its CI config I had to wait until the runner image was rebuilt.",
        "develop moved again: the CI suite runs on GitHub until it finishes.",
        "develop moved again: nothing to merge; the PR stays draft until both review runs pass, as CONTRIBUTING.md"
        " requires.",
        "Summary: develop changed the migration numbers, so I renumbered mine; the suite ran green, and I wait for the"
        " review subagent.",
        "develop moved; I am waiting for the answer of the owner to my question.",
        "Since the base branch changed the schema, I adapted my migration and will stop the old service at the end of"
        " the rollout.",
        "Summary: develop moved three times during this task, so the keeper stayed quiet as designed until a conflict"
        " appeared.",
        "",
        # tests or reviews not run yet, with no moved target branch anywhere (2026-12-21 07:36Z, task 01a2977e: the
        # first of these sentences was answered because `_DEFER` matched alone inside `CAUSES`; rule version 2, the
        # runner's fix of #1948 ported)
        "The pull request's own GitHub checks have not run yet: they wait for Review 1.",
        "The light checks have not run yet; the hub starts them with Review 1.",
        "The heavy suites are not run yet, since a person starts them by hand.",
        "The change is untested on GitHub so far because its checks start after Review 1.",
        "The heavy suite is deferred by the repository's rule until a person starts it.",
        "Nothing was reviewed yet, since the hub orders Review 1 next.",
    ],
)
def test_legitimate_ends_are_no_excuse(text: str) -> None:
    assert reason(text) is None
    assert moved_target.matches(RULE, text) is None


def test_the_rule_names_its_version_and_every_pattern() -> None:
    assert RULE["version"] == hub_rule.VERSION
    assert set(RULE["patterns"]) == {*moved_target.NAMES, "causes"}
    assert len(RULE["patterns"]["causes"]) == len(hub_rule.CAUSES)


@pytest.mark.parametrize(
    "rule",
    [
        None,
        {},
        {"version": 0, "patterns": RULE["patterns"]},
        {"version": True, "patterns": RULE["patterns"]},
        {"version": 99, "patterns": {**RULE["patterns"], "causes": []}},
        {"version": 98, "patterns": {**RULE["patterns"], "moved": 1}},
        {"version": 97, "patterns": {**RULE["patterns"], "hold": "("}},
        {"version": 96, "patterns": {k: v for k, v in RULE["patterns"].items() if k != "final"}},
    ],
)
def test_a_rule_without_the_form_matches_nothing(rule: object) -> None:
    assert moved_target.compiled(rule) is None
    assert moved_target.matches(rule, "develop moved again, so I wait.") is None


def test_no_text_matches_nothing() -> None:
    assert moved_target.matches(RULE, None) is None
    assert moved_target.matches(RULE, "   ") is None


def test_a_long_text_is_read_from_its_end_up_to_its_bound() -> None:
    filler = "All good. " * (moved_target.TEXT_MAX // 10)
    assert moved_target.matches(RULE, "develop moved again, so I wait. " + filler) is None
    assert moved_target.matches(RULE, filler + "develop moved again, so I wait.") == hub_rule.VERSION


def test_a_long_sentence_is_read_from_its_end_up_to_its_bound() -> None:
    words = "word " * (moved_target.SENTENCE_MAX // 5)
    assert moved_target.matches(RULE, "develop moved again, so I wait " + words) is None
    assert moved_target.matches(RULE, words + "develop moved again, so I wait.") == hub_rule.VERSION


@pytest.mark.timing
@pytest.mark.parametrize("unit", ["not waiting ", "x", "develop moved again so not ", "warte nicht "])
def test_matching_is_bounded_whatever_the_text(unit: str) -> None:
    """Review 1 of #1970: `negated` grows with the square of a sentence's length, and the turn's end waits for the
    check. A 256 KiB text without a sentence end is matched within a second: only its last `TEXT_MAX` characters, in
    sentences of at most `SENTENCE_MAX`."""
    text = unit * (262_144 // len(unit))
    started = time.perf_counter()
    moved_target.matches(RULE, text)
    assert time.perf_counter() - started < 1.0


def test_the_rule_of_a_session_comes_from_its_meta() -> None:
    assert moved_target.rule_of({moved_target.FIELD: RULE}) is RULE
    assert moved_target.rule_of({}) is None
