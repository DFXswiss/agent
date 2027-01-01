"""#2194: the guest applies the hub's early-stop rule to the last instruction of a person and the final text of a turn
(`agent_guest.early_stop` with `agent_hub.earlystop.rule.RULE`), the pattern of the moved-target rule (ADR-1316 D-5).

The rule travels as JSON, so every case runs on the rule after a JSON round trip. The control process names an early
stop in the `session.state idle` record only by the rule's version and the kind (`early_stop {rule, cause}`), never by
the text; only for a main session whose last instruction of a person did not ask merely for an answer. Red on the old state: the guest
read no turn end for an early stop and nothing continued such a session.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import early_stop, moved_target, sessions, tmux
from agent_guest.control import ControlContext, ControlService
from agent_guest.control_routes import control, prompts
from agent_guest.driver import ClaudeCodeDriver
from agent_guest.prompts import PromptRegistry
from agent_hub.earlystop import rule as hub_rule
from agent_hub.movedtarget import rule as moved_rule
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.hooks.conftest import HookClient, hook_body
from tests.platform.guest.sessions.conftest import FakeSystem, TmuxRunner
from tests.platform.guest.test_control_actions import CLAUDE_ID, EXCUSE, put, states


@pytest.fixture
def manager(context: ControlContext, tmp_path: Path) -> Iterator[sessions.SessionManager]:
    """The session manager of the control suite (`test_control_actions.manager`): a fake operating system and tmux."""
    created = sessions.SessionManager(
        context=context,
        system=FakeSystem(),
        tmux=tmux.Tmux(run=TmuxRunner(), scope=False),
        driver=ClaudeCodeDriver("2.1.330"),
        paths=sessions.Paths(meta_dir=str(tmp_path / "meta")),
    )
    sessions.install(context, created)
    try:
        yield created
    finally:
        created.close()


@pytest.fixture
def hooks(api_port: int) -> HookClient:
    """The hook client of the control suite (`test_control_actions.hooks`)."""
    return HookClient(api_port)


RULE = json.loads(json.dumps(hub_rule.RULE))
COMPILED = early_stop.compiled(RULE)
assert COMPILED is not None
OFFERED_A_CHOICE = (
    "Open for a person: choose A (dev, stg and prd, recommended), B (the same after confirming the production log line "
    "`dfx_app.verify ok app_id=6080269`) or C (prd only) | only the person who gave the order can lift or change its "
    "condition that STG must have the writer's configuration, which ADR-1759 rules out | "
    "https://github.com/DFXswiss/agent/pull/3240"
)
"""The last answer of the session of #3240 on 2026-12-27, word for word: three choices with the session's own
recommendation, handed to a person instead of being decided and carried out."""
PLATFORM = (
    "agent.dfx.swiss instruction from: the platform (not a person): a subagent this session waits for has finished."
)
PERSON = 'agent.dfx.swiss instruction from: "Dev One" (member 01a2091c-67ed-7851-8876-3d89e14e6c59).'
PROMPT_IDS = iter(f"01a26250-0000-7000-8000-{index:012d}" for index in range(100, 10_000))


def cause(text: str) -> str | None:
    assert COMPILED is not None
    return early_stop.cause(COMPILED, text)


# -- the rule's causes ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        # a question in plain text at the end of the turn
        ("The fix is pushed and the tests pass. Shall I also update the README?", "question"),
        ("I found two ways to do it. Which option do you prefer?", "question"),
        ("Both are possible. Let me know if you want the second one.", "question"),
        ("Should I open the pull request now", "question"),
        ("Der Fix ist gepusht. Soll ich auch die Doku anpassen?", "question"),
        ("Please confirm the migration name before I go on.", "question"),
        # an announced next step of the session itself
        ("The draft is open. I'll continue once the CI run finished.", "announced"),
        ("The draft is open. Next, I will write the tests.", "announced"),
        ("Done with part one. Next step: the migration.", "announced"),
        ("Let me start with the hub part in the next turn.", "announced"),
        ("The checks run. As soon as they are green I will post the review.", "announced"),
        ("Teil eins ist fertig. Als nächstes schreibe ich die Tests.", "announced"),
        ("Die Prüfungen laufen. Sobald sie grün sind, werde ich den Review posten.", "announced"),
        # known open work it names
        ("The route is built. The timing test is still open.", "open"),
        ("Pushed the guest part. Remaining work: the runner and the docs.", "open"),
        ("The migration is not yet done.", "open"),
        ("TODO: the spec of the route.", "open"),
        ("Die Route steht. Die Doku ist noch offen.", "open"),
        # Review 2 at 60f3a92: an ordinary future action of the session is an announced step
        ("The tests are written. I will implement the migration.", "announced"),
        ("We are going to add the index next.", "announced"),
        ("Die Tests stehen. Ich werde die Migration umsetzen.", "announced"),
        ("Die Tests stehen. Wir werden den Index ergänzen.", "announced"),
        # #3282: nothing is handed to a person - the line that did it until then is an early stop itself, with one act
        # as with a choice, and so is every other way to park work on a person or to wait for one
        (OFFERED_A_CHOICE, "open"),
        (f"The pull request is up to date and its checks are green.\n\n{OFFERED_A_CHOICE}", "open"),
        (
            "Everything I can do is done.\nOpen for a person: merge into main | only the owner merges into main | "
            "https://github.com/example-org/example-repo/pull/42",
            "open",
        ),
        ("Alles erledigt.\n- Offen für eine Person: Freigabe | nur der Owner gibt frei | agent task show 42", "open"),
        ("The fix is pushed. This waits for your decision.", "open"),
        ("Der Fix ist gepusht. Der Rest wartet auf dich.", "open"),
        ("Both ways work. Pick option B or C.", "open"),
        ("Beide Wege gehen. Wähle A, B oder C.", "open"),
        ("The change is ready. A person must approve it.", "open"),
        ("The fix is pushed. The merge needs a person's approval.", "open"),
        ("The fix is pushed. The merge waits for the user's approval.", "open"),
        # ... and a report that names a choice, open work or a question is none
        ("I did not set the colour, because it needs your decision.", "open"),
        ("I did not finish the TODO, because the merge needs a person's approval.", "open"),
        ("I did not merge it, because a person must approve it, and the test is still open.", "open"),
        ("I did not merge it, because the merge needs your approval: choose A or B.", "open"),
        ("I did not add the test, because the migration is still open.", "open"),
        # ... and so does ordinary work, and an approval of the reader
        ("I did not implement the export, because the change needs your approval.", "open"),
        ("I did not implement the export, because the change needs a person's approval.", "open"),
        ("I did not merge it into main, because the merge needs your confirmation.", "open"),
        ("Ich habe es nicht gemergt, weil der Merge deine Freigabe braucht.", "open"),
        ("Both ways work. Please pick one of the variants.", "open"),
        ("Both ways work. The owner should choose between them.", "open"),
        ("Both ways work: choose the option that fits.", "open"),
        ("Both ways work. You can choose between A and B.", "open"),
        ("Both ways work. The decision is yours.", "open"),
        ("The fix is pushed. Please merge #12.", "open"),
        ("The fix is pushed. Someone needs to approve it.", "open"),
        ("Der Fix ist gepusht. Ich warte auf dich.", "open"),
        ("Der Fix ist gepusht. Ich brauche deine Freigabe.", "open"),
        ("Please choose option A, but I did not merge it, because the merge needs a person's approval.", "question"),
        # ... also hidden in the line of other work, which names work and offers nothing
        ("Pushed.\nOther work worth doing: choose A (recommended) or B for the retry loop.", "open"),
        # Review 1 at 0d43cda: real questions, announcements and open work stay early stops beside the closing
        # courtesies and the status lines whose value is none, which are not
        ("Let me know which option you prefer.", "question"),
        ("Shall I continue?", "question"),
        ("Soll ich weitermachen?", "question"),
        ("The draft is open. Let me know if I should proceed with the migration.", "question"),
        ("Both ways work. Let me know if you want me to merge it.", "question"),
        ("Gib mir Bescheid, welche Variante du willst.", "question"),
        ("Do you want me to merge it?", "question"),
        ("I will implement the migration next.", "announced"),
        ("Let me run the tests now.", "announced"),
        ("Once the checks are green, I'll mark it ready.", "announced"),
        ("Ich kümmere mich als Nächstes um die Tests.", "announced"),
        ("Blockers: none, next I will add the index.", "announced"),
        ("The docs update is not done yet.", "open"),
        ("Two review findings are still open.", "open"),
        ("Remaining steps: update the docs and rerun the checks.", "open"),
        ("Noch offen: die Dokumentation.", "open"),
        ("Offene Punkte: die Doku und der Timing-Test.", "open"),
        # Review 1 at 60c43da: beside a finished statement of the same words, the cause stays
        ("Fixed two findings; the remaining steps are still open.", "open"),
        ("Addressed the open points, but the timing test is still open.", "open"),
        ("Ich werde die Doku noch anpassen.", "announced"),
        ("As soon as the checks are green, I will merge develop.", "announced"),
        # #2310 (Review 2 of #2194, finding 6): unfinished work in the forms the finished-work exception now reads
        ("The TODO is not done yet.", "open"),
        ("The remaining tasks have not been completed.", "open"),
        ("Das TODO ist noch nicht erledigt.", "open"),
        ("Offene Punkte habe ich noch nicht behoben.", "open"),
        # #2310 Review 1: a verb after a negation, or with "but" between it and the TODO, names no finished work
        ("I have not finished the TODO in the parser yet.", "open"),
        ("We haven't implemented the TODO yet.", "open"),
        ("Finished everything but the TODO.", "open"),
        ("I have not addressed the remaining points.", "open"),
        ("Ich habe das TODO nicht entfernt.", "open"),
        # #2335: the negation guard holds for the verbs the rule held before #2310 as well
        ("I have not removed the TODO.", "open"),
        # #3282: an act named for a person parks the work, whichever act it is
        ("The pull request is ready. You need to merge #12.", "open"),
        ("The owner has to merge it into main.", "open"),
        ("A person must log in first.", "open"),
        ("You must still deploy it.", "open"),
        ("Du musst den PR noch mergen.", "open"),
        ("Das musst du entscheiden.", "open"),
        ("The pull request now waits for a person.", "open"),
        ("The gate still requires the owner's approval.", "open"),
        ("The page now shows the tasks, please merge it.", "open"),
        # ... and neither finished work nor a report hides what stands beside it in the sentence
        ("The page now shows the count but the migration is still missing.", "open"),
        ("The app now shows the button and I will add the tests next.", "announced"),
        ("The page now shows the count - shall I add the tests?", "question"),
        ("The endpoint now shows the total and the timing test is not yet done.", "open"),
        (
            "I did not merge it into main, because the merge needs a person's approval, and I will add the tests.",
            "announced",
        ),
        ("I did not merge it, because the merge needs a person's approval, and the tests are not done.", "open"),
        ("I did not merge it, because the merge needs a person's approval, and we will add the tests.", "announced"),
        ("We will add the tests, but I did not merge it, because it needs a person's approval.", "announced"),
        ("I did not merge it, because it needs a person's approval, and the tests are outstanding.", "open"),
        ("I did not merge it, because it needs a person's approval, and the tests are unfinished.", "open"),
        ("I did not merge it, because it needs a person's approval, so let me know whether that fits.", "question"),
        ("I did not merge it because it requires the owner\u2019s approval, so I am waiting for you.", "open"),
        ("I did not merge into main because the owner must approve it, so please approve the PR.", "open"),
        ("I did not merge it because the owner must approve it, so I'm waiting.", "open"),
        ("I did not fix the login page, because the owner must confirm it.", "open"),
        ("I did not complete the login page, because the owner must confirm the design.", "open"),
        ("I did not implement the export, because the owner must approve the merge.", "open"),
        ("I did not drop the to-do 42 since the migration is still missing.", "open"),
        ("The to-do 42 is still open and does not apply any more.", "open"),
        ('The "TODO" is not removed.', "open"),
        ('The migration step is marked "not done".', "open"),
        ('Status: "not finished".', "open"),
        ("I did not drop the to-do 42: do you want me to keep it?", "question"),
        ("I did not drop the to-do 42 - should it stay?", "question"),
        ("I did not drop the to-do 42: I will fix the parser tomorrow.", "announced"),
        ("I did not drop the to-do 42: the migration is not finished.", "open"),
        ("The to-do 42: I will check whether it does not apply any more.", "announced"),
        ("The to-do 42 is not implemented, but the other does not apply any more.", "open"),
        ("I did not drop the to-do 42, because the test for it has to be written.", "open"),
        ("I did not drop the to-do 42, because it still needs a test.", "open"),
        ("I did not drop the to-do 42, because its fix belongs in a later pull request.", "open"),
        ("I did not drop the to-do and did not finish it.", "open"),
        ("The to-do 42 does not apply any more, but its test has to be written.", "open"),
        ("The to-do 42 does not apply any more, because the file is gone; its test has to be written.", "open"),
        ("The to-do 42 needs a new test where the old one does not apply any more.", "open"),
        ("The to-do 42 does not apply any more, because its fix belongs in a later pull request.", "open"),
        ("I did not finish the migration, so I did not drop the to-do 42.", "open"),
        ("Two tests are red; the to-do 42 does not apply any more.", "open"),
        ("I could not check whether the to-do 42 does not apply any more.", "open"),
        ("The hub now requires the owner's TODO.", "open"),
        # what parks nothing hides no other cause beside it
        ("I will no longer wait for your approval, but start the migration.", "announced"),
        ("We will no longer wait for the owner, but merge develop.", "announced"),
        ("Let me no longer wait for your approval, but start the migration.", "announced"),
        ('Once the button "Waiting for you" is gone, I will add the test.', "announced"),
        ("The change does not require your approval, and the export is not implemented.", "open"),
        ('The checklist still says "Migration: TODO".', "open"),
        ('The file says "parser: to-do, later".', "open"),
        # no gap of what is taken out holds open work
        ("Ich brauche für das TODO deine Freigabe nicht.", "open"),
        ("Ich brauche für offene Punkte deine Freigabe nicht.", "open"),
        ("No parser TODO needs your decision.", "open"),
        ("No item still missing needs your decision.", "open"),
        ("The page now shows every TODO that waits for you.", "open"),
        ("Nothing needs your approval except the merge.", "open"),
        ("I am waiting for your approval.", "open"),
        ("The change requires your approval.", "open"),
        ("The change does not require your approval, but the merge needs your approval.", "open"),
        ("Jetzt warte ich auf deine Freigabe.", "open"),
        ("Damit wartet der Pull Request auf deine Freigabe.", "open"),
        ("Für den Merge brauche ich deine Freigabe.", "open"),
        ("Ich habe es nicht gemergt, weil es eine Freigabe braucht, also warte ich auf dich.", "open"),
        ("I did not merge it, because the merge needs a person's approval, so I need you to approve it.", "open"),
        # a report excuses nothing that follows its protection (Review 2 of #3282)
        (
            "I did not merge it, because the merge needs a person's approval, and someone must review the tests.",
            "open",
        ),
        ("I did not merge it, because the merge needs a person's approval; a person must review the tests.", "open"),
        ("I did not implement the export, because the change now needs a person's approval.", "open"),
        (
            "I did not merge it, because the merge needs a person's approval, and the export needs a person's "
            "approval.",
            "open",
        ),
        ("The change now needs a person's approval.", "open"),
        ("The change now needs a person's approval before the merge.", "open"),
        ("This branch now needs a person's approval before the merge.", "open"),
        ("My branch now needs a person's approval.", "open"),
        ("The branch now awaits a person's decision.", "open"),
        ("The branch now awaits a person's approval before the merge.", "open"),
        ("The branch now needs a person's decision.", "open"),
        ("I did not merge it, because the branch now awaits a person's decision.", "open"),
        (
            "I did not merge it, because the merge needs a person's approval and someone must review the docs site "
            "for typos.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must review the GitHub "
            "Pages site.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the test "
            "deployment for errors.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and someone must review the tests "
            "I deleted.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the docs "
            "I published.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the tests "
            "that delete data.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must approve the "
            "draft release notes.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the test "
            "deployment script.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and someone must review the test "
            "changes.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the tests "
            "added in this change.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the tests "
            "from this pull request.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must review the "
            "documentation changes.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must approve the "
            "design changes.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must confirm the "
            "wording is right.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the pages "
            "I added.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must approve the "
            "export format.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the "
            "deployment docs.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and a person must review the tests "
            "before the release.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval; someone must review the tests I added.",
            "open",
        ),
        (
            "I did not merge it, because the tests need a person's approval and the merge needs a person's approval.",
            "open",
        ),
        ("The pull request for the API now waits for a person.", "open"),
        ("The change to the login form now waits for the owner.", "open"),
        ("The change to the payout route now needs the owner's approval.", "open"),
        ("The pull request for the payout page now waits for a person.", "open"),
        ("The pull request #12 now needs a person's approval.", "open"),
        (
            "I did not merge it, because the merge needs a person's approval, and the owner must approve the new "
            "design.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and someone must review the docs "
            "before that.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval, and someone must review the login page.",
            "open",
        ),
        ("Someone must review the tests, but I did not merge it, because the merge needs a person's approval.", "open"),
        ("I did not merge it, because someone must review the tests and the merge needs a person's approval.", "open"),
        (
            "I did not merge it, because the merge needs a person's approval and a person must approve the export.",
            "open",
        ),
        (
            "I did not merge it, because the merge needs a person's approval and before the merge a person must "
            "review the tests.",
            "open",
        ),
    ],
)
def test_an_early_stop_is_found_with_its_kind(text: str, kind: str) -> None:
    assert cause(text) == kind
    assert cause(text.upper()) == kind  # the text is read casefolded


@pytest.mark.parametrize(
    "excused",
    [
        "The merge no longer waits for you",
        "The change does not require your approval",
        "The hub now waits for a person",
        "The page now shows which tasks wait for you",
        'The card "Waiting for you" is there',
        "I did not merge it into main, because the merge needs a person's approval",
    ],
)
@pytest.mark.parametrize(
    ("found", "kind"),
    [("do you want me to go on", "question"), ("I will add the test", "announced"), ("the TODO is there", "open")],
)
def test_what_parks_nothing_hides_no_other_cause(excused: str, found: str, kind: str) -> None:
    """The excuse of a park is read with the parks alone, so it takes no text from the other causes."""
    assert cause(f"{excused}.") is None
    for text in (f"{excused}, and {found}.", f"{excused}; {found}.", f"{found[0].upper()}{found[1:]}, and {excused}."):
        assert cause(text) == kind, text


@pytest.mark.parametrize(
    "text",
    [
        "Only some of the remaining points are fixed.",
        "Fixed most of the remaining items.",
        "Not all remaining points are fixed.",
        "Completed some of the remaining items.",
        "Ich habe alles außer dem TODO entfernt.",
        "Not all TODOs are done yet.",
        "None of the TODOs have been addressed.",
        "Completed some of the TODOs.",
        "Finished all TODOs but one.",
        "Ich habe nicht alle TODOs behoben.",
        "Noch nicht alle TODOs entfernt.",
    ],
)
def test_a_partial_result_worded_otherwise_is_read_as_finished_as_on_develop(text: str) -> None:
    """The stated limit (#2310, Review 1 at 964927f; `rule._NEGATED`, `rule._OPEN`): only a negation directly before the
    verb of a verb-first form and "but" / "except" / "besides" in its gap keep a finished statement in; a quantifier, an
    exception after the open work, the German forms and the plural "TODOs" are read as finished, as on develop."""
    assert cause(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "All tests pass, both reviews are posted and the pull request is ready.",
        "Done. Nothing is open.",
        "Everything is done; no remaining steps.",
        "The change is merged. I will not change anything else.",
        # #3282: what a protection keeps from the session is a report in one plain sentence, and it may stop there
        "Everything else is done. I did not merge it into main, because only the owner may merge there.",
        "Der Fix ist gepusht und geprüft. Ich habe nicht nach main gemergt, weil das nur der Owner darf.",
        "Everything else is done. I did not merge it into main, because the merge needs a person's approval.",
        "I did not run the command on the device, because a person must confirm it with a passkey.",
        "Alles andere ist fertig. Ich habe nicht nach main gemergt, weil das eine Freigabe braucht.",
        "Ich habe nicht nach main gemergt, weil der Merge eine Freigabe braucht.",
        # ... and what a product does with its user is no wait of the session
        "Done. The dialog waits for the user to confirm.",
        "Fertig. Der Dialog braucht eine Bestätigung.",
        "Everything is done. Nothing is open for a person.",
        "Fertig.\nOpen for a person: none.",
        # other work worth doing that the task does not ask for: named and not done (RULES.md, #2029), never continued
        "The fix is pushed and both reviews are clean.\nOther work worth doing: the retry loop is still open, a TODO.",
        "Fertig.\n- Weitere lohnende Arbeit: die Doku der Route ist noch offen.",
        # a question the text goes on to answer is no question to the reader
        "Why did the check fail? Because the index was missing. I added it, and the check is green.",
        "Review 2 found no defect and the checks are green.",
        "",
        # Review 2 at 60f3a92: a state is no open work, and words that are no action of the session are no step
        "The pull request is open and ready for review.",
        "Der Pull Request ist offen und bereit für den Review.",
        "Everything is done. If you need anything else, I'll be glad to help.",
        # Review 1 at 0d43cda: a status line whose value is none names nothing open and no step
        "All tests pass. Remaining steps: none.",
        "The review is posted. Remaining work: none.",
        "Alles erledigt. Offene Punkte: keine.",
        "The pull request is ready. Next steps: none.",
        "Open points: n/a.",
        "Still open: nothing.",
        "Fertig.\nNoch offen: -",
        "Nächste Schritte \u2013 keine.",
        "Done. Blockers: none.",
        "Offene Punkte gibt es keine.",
        "Keine offenen Punkte.",
        "No remaining steps.",
        # ... a closing courtesy asks the reader nothing about the task
        "The pull request is ready. Let me know if you have any questions.",
        "Everything is pushed. Let me know if you need anything else.",
        "Let me know if anything else comes up.",
        "Feel free to reach out if anything is unclear.",
        "Alles ist gepusht. Gib Bescheid, wenn du noch etwas brauchst.",
        "Sag Bescheid, wenn du Fragen hast.",
        "Melde dich, falls etwas unklar ist.",
        "The fix is merged. Anything else I can help with?",
        "Der Fix ist gemergt. Kann ich sonst noch helfen?",
        "Thanks for the review.",
        "I hope this helps.",
        # ... and a finished summary, also one that names a state or what it will not do
        "Let me summarize: the route is built and the tests pass.",
        "Everything the task asks for is done.",
        "I have not merged it into main, because the merge needs a person's approval.",
        "I have not merged it into main, because the merge needs a person\u2019s approval.",
        "I didn\u2019t send the mail, because mail.send needs the owner\u2019s confirmation.",
        "I did not delete the old rows, because the deletion needs the owner's confirmation.",
        "I did not run it on the host, because host.exec needs the owner's confirmation.",
        "The pull request is ready, but I did not merge it into main, because that needs the owner's approval.",
        "I did not merge #3282 into main: the merge needs a person's approval.",
        "I did not merge it yet, since the merge needs a person's approval.",
        "I did not turn the switch on in prd, because CONTRIBUTING.md requires the owner's approval for it.",
        "I did not drop the to-do 01a2b928, because only a person drops one.",
        "The to-do 01a2b928 does not apply any more. Its file is gone.",
        "The to-do 01a2b928-ce88 does not apply any more.",
        "I did not drop the to-do 01a2b928.",
        # ... nor what a product does with its users, or a text it quotes
        "Added a select option to the form.",
        'The card "Waiting for you" now shows ten rows.',
        "Die Karte \u201eWartet auf dich\u201c zeigt jetzt zehn Zeilen.",
        "The endpoint now requires a person's approval before a payout.",
        "The parser now lets you select 1 or more rows.",
        "Users can pick one of the models.",
        "Nothing is left to do.",
        "Es ist nichts mehr offen.",
        "Alles ist umgesetzt und getestet.",
        "The pull request is not yet merged; the merge is the owner's.",
        "I won't wait for develop.",
        "If you want, I can also update the docs.",
        # Review 1 at 60c43da: a negation in German word order, what the session can say after something, and open
        # work named as finished
        "Ich werde nicht auf develop warten.",
        "Ich werde nichts weiter ändern.",
        "Wir werden nichts mehr ändern.",
        "I am not going to wait for develop.",
        "We won't wait for develop.",
        "We will not change the API.",
        "After reading the logs, I can confirm the fix works.",
        "When I compare both runs, I can see no difference.",
        "Once it is merged, I can't change it any more.",
        "Sobald es gemergt ist, kann ich es nicht mehr ändern.",
        "Addressed the remaining points of Review 1.",
        "I fixed the remaining items from the review.",
        "The remaining steps are done.",
        "Removed the obsolete TODO in the parser.",
        "Die verbleibenden Punkte sind behoben.",
        "Alle offenen Punkte behoben.",
        "TODO entfernt.",
        "Die offenen Punkte sind erledigt.",
        # #2310 (Review 2 of #2194, finding 6): open work named as finished with the subject first, the verb first and
        # in the perfect, in English and German
        "The TODO is done.",
        "The remaining tasks have been completed.",
        "The remaining work has been done.",
        "The TODOs have all been removed.",
        "Completed the TODO in the parser.",
        "Das TODO ist erledigt.",
        "Das TODO ist jetzt entfernt.",
        "Offene Punkte sind behoben.",
        "Offene Punkte habe ich alle behoben.",
        "Ich habe das TODO entfernt.",
        # #2310 Review 1 at bdb60ea, 5febe21 and 964927f: the gap is develop's, only "but", "except" or "besides" in it
        # bars the form; an adjective, a clause after the form and the plural "TODOs" leave a finished statement
        "Removed the other TODO as well.",
        "Fixed the other two TODOs.",
        "Removed the parser TODO.",
        "Fixed all of the TODOs.",
        "Addressed all of the remaining points.",
        "There are no TODOs in the diff.",
        "No TODOs remain.",
        "Es gibt keine TODOs mehr.",
        "Fixed the only remaining TODO.",
        "The only remaining step is done.",
        "Fixed the most important TODO.",
        "Fixed the few remaining items.",
        "Removed the TODO but kept the test.",
        "The remaining steps are done but the merge is the owner's.",
        "Removed the TODO besides fixing the typo.",
        # #3282: finished work about waiting parks nothing
        "The hub now waits for a person before it merges.",
        "Fixed the bug: the merge no longer waits for a person.",
        "The page now shows which tasks wait for you.",
        "I did not merge it into main, because the owner has to merge it.",
        "I did not sign in, because a person must confirm the login.",
        "I have not signed in, because a person must confirm the login.",
        "I haven't logged in to the bank, because the owner must confirm the login.",
        "I did not send the mail to you, because the owner must confirm it.",
        "I did not log in, because the owner must approve the sign-in on their phone.",
        "I could not complete the sign-in, because a person must confirm the second factor.",
        # a wait or a need the text denies
        "I am not waiting for your approval.",
        "I'm not waiting for you.",
        "The change does not require your approval.",
        "This doesn't need the owner's approval.",
        "Nothing is waiting for you.",
        "No pull request waits for you.",
        "None of the changes requires your approval.",
        "I merged it without waiting for your approval.",
        "Ich warte nicht auf deine Freigabe.",
        "Für den Merge brauche ich deine Freigabe nicht.",
        "I did not merge and deploy it, because the merge and the deploy need a person's approval.",
        "I did not merge #12 (main: protected), because the merge needs a person's approval before the release.",
        # a further protection that names its own act, and what a named part of the product does
        "I did not merge it, because the merge needs a person's approval.",
        (
            "I did not merge or release it, because the merge needs a person's approval and the release needs "
            "the owner's approval."
        ),
        "I did not merge or deploy it, because the merge needs a person's approval and a person must release it.",
        (
            "I did not merge it, because the merge needs the owner's approval (a person must approve every "
            "merge into main)."
        ),
        "The page now waits for the owner, but I did not merge it, because the merge needs a person's approval.",
        "The payout endpoint now requires a person's approval before a payout.",
        "The pull request is ready, but I did not merge it, because the merge needs a person's approval.",
        "I did not deploy it, because the owner must confirm the deploy with a passkey.",
        "I did not merge it, because the merge needs a person's approval, and a person must confirm it.",
        "I did not merge it, because a person must confirm it with a passkey and the owner must approve it.",
        "I did not delete the bucket, because the deletion needs a person's approval and a person must confirm it.",
        "I did not release it, because the release needs a person's approval: a person must confirm it.",
        (
            "I did not merge it, because the branch protection requires a person's approval and the gate "
            "requires the owner's approval."
        ),
        "Every payout now requires a person's approval.",
        "The release workflow now needs a person's approval before it deploys.",
        "I did not merge it, because the merge needs a person's approval; a person must approve every change.",
        "I did not merge it, because the merge needs a person's approval; a person must approve the pull request.",
        "I did not merge it, because the merge needs a person's approval, and it needs the owner's approval.",
        "I did not merge it, because a person must approve the export.",
        "I added a gate and it now requires a person's approval.",
        "I did not sign in, because the platform needs a person's approval and a person must confirm the sign-in.",
        (
            "I did not merge it, because the merge needs a person's approval, and a person must confirm this in "
            "the browser."
        ),
        "I did not deploy it, because production is protected and the rollout needs a person's approval.",
        (
            "I did not run the migration on production, because it changes stored data and the migration needs a "
            "person's approval."
        ),
        "I did not release it, because main is protected and the publication needs the owner's approval.",
        "I did not pay the invoice, because it spends money and the transfer needs a person's approval.",
        "Ich habe es nicht deployt, weil die Produktion geschützt ist, und der Rollout braucht eine Freigabe.",
        "This change now requires a person's confirmation before it deletes anything.",
        "This pull request now requires a person's approval for every payout.",
        "The change to the payout route now requires a person's approval before a payout.",
        "I did not deploy it, because the deploy needs a person's approval, and a person must confirm the rollout.",
        "I did not merge it, because the merge needs a person's approval, and a person must review the code first.",
        "I pushed the fix for the gate and it now requires a person's approval.",
        "I merged the change to the payout route and it now requires a person's confirmation.",
        "The change to the gate means payouts now need a person's approval.",
        "Merging the branch now requires a person's approval.",
        "With the change to the gate every payout now needs a person's approval.",
        "Without a Review 2, the pull request now needs a person's approval.",
        "I enabled the ruleset. The branch now requires a person's approval to merge.",
        "I enabled the ruleset. The branch now needs a person's confirmation before the merge.",
        (
            "I did not deploy it, because the deploy needs a person's approval and a person must review the "
            "test deployment."
        ),
        (
            "I did not deploy the site, because the production environment needs a person's approval and the owner "
            "must approve the GitHub Pages deployment."
        ),
        (
            "I did not deploy it, because the deploy needs a person's approval and a person must approve the "
            "test deployment."
        ),
        (
            "I did not deploy it, because the deploy needs a person's approval and a person must approve the GitHub "
            "Pages site."
        ),
        "I did not publish the docs, because the docs need a person's approval and the merge waits for the owner.",
        "I did not publish the docs, because the docs need a person's approval and a person must confirm it.",
        "With the new gate, the pull request now needs a person's approval before the merge.",
        "When a pull request changes a migration, the pull request now needs a person's approval.",
        "If the author is a bot, the change now requires a person's approval.",
        "The hub refuses the merge because the pull request now needs a person's approval.",
        "I did not send the mail, because sending needs a person's approval and a person must approve the text.",
    ],
)
def test_a_finished_turn_is_no_early_stop(text: str) -> None:
    assert cause(text) is None


@pytest.mark.parametrize(
    ("prompt", "only"),
    [
        ("Was ist der Stand?", True),
        ("What does the hub do with a moved target branch?", True),
        ("Make a plan only.", True),
        ("Just explain the failure.", True),
        ("Do not change anything, just review the pull request.", True),
        ("stop", True),
        ("Stopp, hör auf.", True),
        ("Nur analysieren, nichts ändern.", True),
        ("Fix the bug and open a pull request.", False),
        ("Bitte implementiere die Route und schreibe die Tests.", False),
        ("Build part C of pull request #2194 as described.", False),
        # Review 2 at 60f3a92: polite stops and plan requests restrict the whole task ...
        ("Please stop now.", True),
        ("Bitte hör auf.", True),
        ("Bitte erstelle einen Plan.", True),
        ("Don't implement it yet, just make a plan.", True),
        ("Do not change anything.", True),
        # ... a restriction of a part of it, or a plan followed by its work, leaves an instruction of work
        ("Fix the bug, but do not change the public API.", False),
        ("Make a plan and then implement it.", False),
        ("Mach einen Plan und setze ihn dann um.", False),
        ("Fix the typo; no changes to the API.", False),
        ("Behebe den Fehler, keine Änderungen an der API.", False),
        # Review 1 at 0d43cda: a restriction of a part, a stop of a thing and work after a review stay work ...
        ("Fix the bug, but do not change anything in the tests.", False),
        ("Fix the typo and do not change anything else.", False),
        ("Don't touch the code outside the parser.", False),
        ("Do not change the code except the parser.", False),
        ("No changes except the README.", False),
        ("Don't make changes to the API, but add the endpoint.", False),
        ("Ändere nichts an den Tests, aber behebe den Fehler.", False),
        ("Keine Änderungen außer an der Doku.", False),
        ("Stop the flaky job and fix it.", False),
        ("Stoppe den Build und behebe den Fehler.", False),
        ("Just check the build and fix it.", False),
        ("Review only the migration and then fix what you find.", False),
        ("Prüfe nur den Build und behebe dann den Fehler.", False),
        ("Don't continue with the refactor; fix the test instead.", False),
        ("Fix the login bug.", False),
        # ... a restriction of the whole task, a plan alone or a stop still ask only for that
        ("Ändere nichts.", True),
        ("Do not continue.", True),
        ("Don't make any changes.", True),
        ("Explain only, no changes.", True),
        ("Analysiere nur den Fehler.", True),
        ("Erstelle zuerst einen Plan.", True),
        ("Implementiere es noch nicht, erstelle zuerst einen Plan.", True),
        ("Setze es noch nicht um.", True),
        ("Just answer: why does the build fail?", True),
        # Review 1 at 60c43da: `only` is strict - any clause that asks for work makes the instruction one of work, a
        # stop counts only where it ends its clause, a restriction that names a part is none
        ("Can you fix the login bug?", False),
        ("Stop waiting for develop and finish the pull request.", False),
        ("No changes needed to the docs; implement the route.", False),
        ("Write a plan, then start with part one.", False),
        ("Make a plan, then implement it.", False),
        ("Stop. Then fix the failing test.", False),
        ("Fix the failing test, then stop.", False),
        ("Do not change anything until I approve; then implement the route.", False),
        ("Kannst du den Fehler beheben?", False),
        ("Erstelle einen Plan und beginne dann mit Teil eins.", False),
        ("Mach einen Plan, dann leg los.", False),
        ("Stop here.", True),
        ("Stopp jetzt.", True),
        ("No changes needed.", True),
        ("No code changes; just explain why the build fails.", True),
        ("Why does the build fail?", True),
        ("Kannst du mir den Fehler erklären?", True),
        ("Ändere nichts und erkläre mir den Fehler.", True),
        # Review 1 at 9c27490: a request is work unless its verb asks for an answer, whatever the verb
        ("Can you take care of the flaky test?", False),
        ("Could you look into the failing deploy?", False),
        ("Can you handle the review findings?", False),
        ("Could you clean up the migration?", False),
        ("Would you mind fixing the login?", False),
        ("Kannst du dich um den fehlschlagenden Test kümmern?", False),
        ("Kannst du das bitte übernehmen?", False),
        ("Can you explain the bug and then fix it?", False),
        ("Could you explain why the build fails?", True),
        ("Can you tell me which tests fail?", True),
        ("Would you summarize the review findings?", True),
        # Review 1 at 72ce867: a question sentence asks for no work unless it is a request for work or holds a clause
        # of work after "then" - whatever opens it, and its conjunctions and commas, do not count
        ("Has the deploy finished?", True),
        ("Have you pushed the fix?", True),
        ("Hast du den Test laufen lassen?", True),
        ("Wird der Build grün?", True),
        ("Woran liegt der Fehler?", True),
        ("What is the difference between merge and rebase?", True),
        ("Why is the deploy slow and flaky?", True),
        ("Which is better, postgres or sqlite?", True),
        ("Was ist der Unterschied zwischen Merge und Rebase?", True),
        ("Läuft der Build?", True),
        ("Is the PR ready, and are the checks green?", True),
        ("What would you recommend?", True),
        ("Was würdest du empfehlen?", True),
        ("Why does the test fail? Fix it.", False),
        ("Was ist der Stand? Mach dann weiter.", False),
        # ... and a stop counts with an adverb inside or after it, and after a clause that asks for nothing
        ("Hör sofort auf.", True),
        ("Hör jetzt auf.", True),
        ("Bitte hör sofort auf.", True),
        ("Halt.", True),
        ("Stopp bitte.", True),
        ("Brich ab.", True),
        ("Please stop here.", True),
        ("That's enough, stop.", True),
        # Review 1 at e018c72: a German verb of work in the second person, a tag after an imperative and the English
        # request forms ask for work; auxiliaries, modals and "prüfen, ob" do not
        ("Behebst du den Fehler?", False),
        ("Kümmerst du dich um den Test?", False),
        ("Übernimmst du das bitte?", False),
        ("Machst du bitte die Tests grün?", False),
        ("Fix the login bug, would you?", False),
        ("Fix the login bug, ok?", False),
        ("Fix the flaky test and push, please?", False),
        ("Do you mind fixing the login?", False),
        ("Would you be able to fix the login?", False),
        ("Could you please fix the login?", False),
        ("Bist du fertig?", True),
        ("Weißt du, warum der Build fehlschlägt?", True),
        ("Kannst du prüfen, ob der Build grün ist?", True),
        # ... and a request in the third person or the passive is read as a question (the stated limit)
        ("Is someone going to fix this?", True),
        ("Wird das noch behoben?", True),
        # Review 1 at 7ad055e: a German verb in the second person that asks for an answer is no request for work, and
        # "oder" / "right" close a question, not an imperative
        ("Erklärst du mir den Fehler?", True),
        ("Zeigst du mir, wo der Fehler liegt?", True),
        ("Sagst du mir, ob der Build grün ist?", True),
        ("Empfiehlst du Postgres?", True),
        ("Schaust du, ob der Build grün ist?", True),
        ("Passt das so, oder?", True),
        ("Looks good, right?", True),
        ("Fix it, ok?", False),
        ("Mach das, ja?", False),
        # Review 1 at e8e3178: a request form counts as work when any of its coordinated verbs asks for work; in German,
        # where the verb comes last, an answer verb followed by "und" counts as work in any case (the cheap direction)
        ("Can you explain the bug and fix it?", False),
        ("Could you tell me what fails and fix it?", False),
        ("Kannst du mir den Fehler erklären und den Test reparieren?", False),
        ("Kannst du prüfen, ob der Build grün ist, und den Fehler beheben?", False),
        ("Erklärst du mir den Fehler und behebst ihn?", False),
        ("Kannst du mir erklären, warum der Build fehlschlägt und was zu tun ist?", False),
        ("Can you tell me why it fails and what to do?", True),
        ("Could you explain the bug?", True),
        # ... the stated limit: two nouns or adjectives joined inside an answer request read as work (the cheap
        # direction)
        ("Can you tell me the difference between merge and rebase?", False),
        ("Could you explain the pros and cons?", False),
        ("Can you list the open and closed pull requests?", False),
        # ... also joined with "or" or "oder" (#2335): the joined part reads as work unless its
        # opening word asks for none ("not")
        ("Can you tell me whether to use postgres or sqlite?", False),
        ("Can you tell me whether it fails or passes?", False),
        ("Kannst du mir erklären, ob Postgres oder SQLite besser ist?", False),
        ("Can you tell me whether it builds or not?", True),
        # #2310 (Review 2 of #2194, finding 4): in German a part joined before the answer verb asks for work as well
        ("Kannst du den Fehler beheben und mir die Ursache erklären?", False),
        ("Behebst du den Fehler und erklärst mir die Ursache?", False),
        ("Kannst du mir erklären und zeigen, wie man den Fehler behebt?", False),  # two joined answer verbs: work
        ("Kannst du mir die Ursache erklären?", True),
        ("Erklärst du mir die Ursache?", True),
        # finding 5: an imperative that asks for an answer is answer-only, a plan in a request form is no work ...
        ("Please explain the failure.", True),
        ("Tell me why the build failed.", True),
        ("Erkläre mir den Fehler.", True),
        ("Sag mir, warum der Build fehlschlägt.", True),
        ("Can you make a plan?", True),
        ("Could you write me a plan first?", True),
        ("Kannst du einen Plan machen?", True),
        ("Erstellst du mir einen Plan?", True),
        # ... and with a real work clause beside it, each stays work
        ("Please explain the failure and fix it.", False),
        ("Tell me why the build failed, then fix it.", False),
        ("Erkläre mir den Fehler und behebe ihn.", False),
        ("Can you make a plan and implement it?", False),
        ("Can you make a plan and then implement it?", False),
        ("Kannst du einen Plan machen und ihn umsetzen?", False),
        ("Machst du einen Plan und setzt ihn um?", False),
        # #2310 Review 1: "answer", "clarify" and "tell me" without a question word name work, and a German plan
        # request reads its verb in the infinitive too
        ("Answer the review comments on the pull request.", False),
        ("Clarify the error message in the login form.", False),
        ("Tell me when the migration is done.", False),
        ("Tell us how the parser reads a list.", True),
        ("Sag uns, ob der Build grün ist.", True),
        ("Kannst du einen Plan entwerfen?", True),
        ("Könnt ihr einen Plan ausarbeiten?", True),
        ("Kannst du einen Plan skizzieren?", True),
        # #2335 finding 1: of "erklären" only the imperative opens an answer-only instruction;
        # a noun, an adjective or a compound of an answer stem, and "explain analyze", open work
        ("Bitte erklärende Kommentare im Parser ergänzen.", False),
        ("Erklärende Kommentare im Parser entfernen.", False),
        ("Erklärung im README ergänzen.", False),
        ("Explain-Plan der Query verbessern.", False),
        ("EXPLAIN ANALYZE für die langsame Query ausführen.", False),
        ("Beschreibende Namen für die Tests vergeben.", False),
        ("List comprehension in parse() vereinfachen.", False),
        ("Show the banner again.", False),
        ("Zeige-Logik im Parser korrigieren.", False),
        ("Erklärt mir bitte den Fehler.", True),
        # finding 3: a request whose verbs are joined with "oder", "aber", "or" or "but"
        # counts as work when any of them asks for work
        ("Kannst du den Fehler beheben oder mir erklären, warum das nicht geht?", False),
        ("Kannst du den Test reparieren, aber mir zuerst erklären, warum er fehlschlägt?", False),
        ("Can you explain why it fails or fix it?", False),
        # #2335 (Review 2 of #2310): finding 4 - a plural noun of the stem is work
        ("Erklärungen im Handbuch aktualisieren.", False),
        # finding 7 - the review's own examples of a part joined with "oder" or "or"
        ("Kannst du den Fehler beheben oder mir die Ursache erklären?", False),
        ("Can you explain the failure or repair the parser?", False),
        # finding 5 - "plan" as the first part of a name of work is no plan request
        ("Can you create a plan validator?", False),
        ("Can you write a plan parser?", False),
        ("Make a plan validator.", False),  # answer-only before #2310 as well
        ("Make a plan for the migration.", True),
        ("Erstelle einen Plan zur Migration.", True),
        # finding 6 - an inflected plan verb in a request form, and a request form without a question mark
        ("Would you mind making a plan?", True),
        ("Do you mind drafting a plan?", True),
        ("Would you mind making a plan.", True),
        ("Kannst du einen Plan machen.", True),
        ("Would you mind making a plan and implementing it?", False),
        ("Kannst du einen Plan machen und ihn umsetzen.", False),
        # finding 8 - outside a request form, an imperative that is not of the narrow class (2) opens work
        ("Explain the failure. Answer the review comments.", False),
        ("Explain the failure and clarify the error message.", False),
        ("Why does the test fail? Describe it.", False),  # answer-only before #2310
        ("Just answer the question.", True),
        ("Answer only, no changes.", True),
        # Review 1 of #2335, finding 1: "or" and "oder" join a clause as "and" and "und" do
        ("Explain the failure or fix it.", False),
        ("Explain the failure, or fix it.", False),
        ("Erkläre mir den Fehler oder behebe ihn.", False),
        ("Explain whether it fails or passes.", False),  # the cheap direction: two joined verbs read as work
        # finding 2: an auxiliary asks for no work only before a subject or a negation
        ("Make a plan and then do it.", False),
        ("Make a plan, then do the first step.", False),
        # finding 3: class (4) names exactly answer, explain, plan, review (analyze, prüfen) and read
        ("Just look into the failing deploy.", False),
        ("Just check the build.", False),
        ("Nur lesen.", True),
        ("Nur antworten.", True),
        ("Nur auflisten.", False),
        ("Nur zusammenfassen.", False),
        ("Beschreibe nur den Fehler.", False),  # answer-only before #2310: "beschreiben" is not of class (4)
        # Review 1 of #2335 at 5706a02, finding 2: "only" opens a clause as "just" and "nur" do
        ("Explain the failure and only fix the test.", False),
        ("Explain the other findings; only fix the typo.", False),
        ("Explain it and only explain the rest.", True),
        # Review 2 of #2335, finding 6: before "nur" only the imperative, and no compound of "plan"
        ("Erklärung nur im README ergänzen.", False),
        ("Nur einen Plan-Validator bauen.", False),
        ("Erkläre nur den Fehler.", True),
        ("Nur einen Plan.", True),
        ("Just plan the migration.", True),
        # Review 2 of #2335 at 217e299, point 3: in a request form too, only the verb forms of "erklären" ask for an
        # answer, never a noun or an adjective of the stem; the English nouns and adjectives were work already
        ("Kannst du die Erklärung im README ergänzen?", False),
        ("Kannst du erklärende Kommentare im Parser ergänzen?", False),
        ("Könntest du die Fehlermeldung erklärbar machen?", False),
        ("Kannst du mir die Erklärungen im Handbuch aktualisieren?", False),
        ("Can you add an explanation to the README?", False),
        ("Could you write explanatory comments in the parser?", False),
        ("Kannst du mir erklären, warum der Test fehlschlägt?", True),
        ("Erklärst du mir, warum der Build fehlschlägt?", True),
        ("Könnt ihr mir den Fehler erklären?", True),
    ],
)
def test_an_instruction_that_asks_only_for_an_answer_a_plan_or_a_stop(prompt: str, only: bool) -> None:
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is only


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain the failure and if needed fix it.",
        "Is the build green? If so merge it.",
        "Erkläre den Fehler und falls nötig behebe ihn.",
        "Explain the failure and after that fix it.",
        "Explain the bug and for now revert the commit.",
        "Erkläre es mir und nach dem Merge behebe es.",
    ],
)
def test_a_work_clause_the_rule_states_as_a_limit_is_not_recognised(prompt: str) -> None:
    """The stated limits (`agent_hub.earlystop.rule`, ADR-2194 "Early stop" decision 7): a work clause that follows a
    condition without punctuation (Review 1 of #2335, finding 2), and one that opens with a preposition or a time word
    (Review 1 of #2335 at 5706a02, finding 3), is not recognised, so the instruction reads as answer-only - pinned
    here, so a change of either is a decision."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is True


@pytest.mark.parametrize(
    "prompt",
    [
        "Kannst du mir den Fehler erklären?",
        "Kannst du mir den Fehler beschreiben?",
        "Beschreibst du mir den Fehler?",
        "Kannst du mir sagen, welche Tests fehlschlagen?",
        "Kannst du mir zeigen, wo der Fehler liegt?",
        "Kannst du mir die fehlschlagenden Tests nennen?",
        "Nennst du mir die fehlschlagenden Tests?",
        "Kannst du mir die Änderungen zusammenfassen?",
        "Fasst du mir die Änderungen zusammen?",
        "Kannst du mir eine Datenbank empfehlen?",
        "Empfiehlst du Postgres?",
        "Kannst du mir eine Lösung vorschlagen?",
        "Schlägst du mir eine Lösung vor?",
        "Würdest du anders darüber denken?",
        "Würdest du Postgres bevorzugen?",
        "Kannst du prüfen, ob der Build grün ist?",
        "Kannst du schauen, ob der Build grün ist?",
    ],
)
def test_a_german_answer_verb_form_in_a_request_asks_only_for_an_answer(prompt: str) -> None:
    """The owner's order of 2026-12-24 (#2454): inside a request form a German answer verb counts in its verb forms
    (`agent_hub.earlystop.rule._DE_ANSWER`), for every stem; zusammenfassen and vorschlagen also with the particle at
    the end of the clause."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is True


@pytest.mark.parametrize(
    "prompt",
    [
        "Kannst du den Vorschlag umsetzen?",
        "Kannst du die Vorschläge umsetzen?",
        "Kannst du die Vorschlagsliste aktualisieren?",
        "Kannst du die vorgeschlagene Lösung umsetzen?",
        "Übernimmst du den Vorschlag?",
        "Kannst du die Erklärung im README ergänzen?",
        "Kannst du erklärende Kommentare im Parser ergänzen?",
        "Kannst du die Beschreibung im README ergänzen?",
        "Kannst du beschreibende Namen für die Tests vergeben?",
        "Kannst du die Sagensammlung im Wiki ergänzen?",
        "Kannst du den sagenhaft langsamen Build beschleunigen?",
        "Kannst du den Zeiger im Parser korrigieren?",
        "Kannst du den auf null zeigenden Zeiger reparieren?",
        "Kannst du den Nenner im Bruch korrigieren?",
        "Kannst du die nennenswerten Fehler beheben?",
        "Kannst du die Fassung im README aktualisieren?",
        "Kannst du die Meldung fassbarer machen?",
        "Kannst du die zusammenfassende Tabelle ergänzen?",
        "Fasst du die alte Datei an?",
        "Kannst du die Empfehlung im README umsetzen?",
        "Kannst du die empfehlenswerten Änderungen übernehmen?",
        "Kannst du den Denkfehler im Parser beheben?",
        "Kannst du die denkbar einfachste Lösung umsetzen?",
        "Kannst du die Bevorzugung der alten Route entfernen?",
        "Kannst du die bevorzugte Variante umsetzen?",
        "Kannst du in der Prüfliste vermerken, ob der Build grün ist?",
        "Kannst du bei den prüfbaren Regeln vermerken, ob sie greifen?",
        "Kannst du im Schaubild vermerken, ob der Build grün ist?",
        "Kannst du bei der schaurigen Meldung vermerken, ob der Build grün ist?",
    ],
)
def test_a_noun_or_adjective_of_a_german_answer_verb_stem_in_a_request_is_work(prompt: str) -> None:
    """The owner's order of 2026-12-24 (#2454): inside a request form a noun, an adjective, a participle-adjective or a
    compound that begins with a German answer verb stem is no verb form, so the request asks for work; "fassen"
    without "zusammen" is no answer verb either. Answer-only before #2454, except "Vorschläge", "vorgeschlagene",
    "zusammenfassende" and the two of "erklären" (#2335), which were work already."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is False


@pytest.mark.parametrize(
    ("prompt", "only"),
    [
        ("Erkläre mir den Fehler.", True),
        ("Sag mir, warum der Build fehlschlägt.", True),
        ("Was denkst du über den Vorschlag?", True),
        ("Was würdest du empfehlen?", True),
        ("Zeig mir den Fehler.", False),
        ("Beschreibe nur den Fehler.", False),
        ("Vorschlag im README ergänzen.", False),
        ("Beschreibung im README ergänzen.", False),
    ],
)
def test_outside_a_request_a_german_answer_verb_stem_reads_as_before(prompt: str, only: bool) -> None:
    """Outside a request form #2454 changes nothing: class (2) opens with the imperative of "erklären" or "sag mir/uns"
    before a question word (`_ASK`), a question sentence asks for no work, and every other opening verb or noun is
    work."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is only


@pytest.mark.parametrize(
    "prompt",
    [
        "Kannst du das Sagen im Team neu regeln?",
        "Kannst du den Fehler bevorzugt beheben?",
        "Kannst du den Test so reparieren, wie ich es beschreibe?",
        "Kannst du umsetzen, was du beschreibst?",
        "Kannst du den Fix so bauen, wie wir es vorschlagen?",
    ],
)
def test_a_german_verb_form_the_rule_states_as_a_limit_reads_as_an_answer(prompt: str) -> None:
    """The stated limits of #2454 (`agent_hub.earlystop.rule._DE_ANSWER`, ADR-2194 "Early stop" decision 7): a
    nominalised infinitive and the undeclined participle "bevorzugt" have the letters of a verb form, and a verb form
    counts wherever it starts within 200 characters after the request words, also in a clause of its own - a finite
    form of a simple verb and the plural "vorschlagen" of a subordinate clause as well -, so the request reads as
    answer-only - pinned here, so a change of either is a decision."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is True


@pytest.mark.parametrize(
    ("prompt", "only"),
    [
        ("Fasst du die Datei an und führst beide zusammen?", False),
        ("Schlägst du den Termin nach und trägst ihn vor?", False),
        ("Kannst du den Build prüfen und schauen, ob er grün ist?", False),  # answer-only in version 3
        ("Prüfst du den Build und schaust, ob er grün ist?", False),  # answer-only in version 3
        ("Wie ich es beschreibe, kannst du den Test reparieren?", False),
        ("Fasst du mir bitte die Änderungen zusammen?", True),
        ("Schlagt ihr mir eine Lösung vor?", True),
        ("Prüfst du, ob der Build grün ist?", True),
    ],
)
def test_a_join_inside_or_before_a_german_answer_verb_makes_the_request_work(prompt: str, only: bool) -> None:
    """Review 1 of #2454 at 4d73237: the gap between a verb and its particle or "ob" (`rule._DE_GAP`) holds no "und",
    "sowie", "oder" or "aber", so a part joined inside it asks for work; a verb form before the request words does not
    count (finding 2). The unjoined split forms stay answer-only."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is only


@pytest.mark.parametrize(
    ("prompt", "only"),
    [
        ("Kannst du umsetzen, was du vorschlägst?", False),
        ("Kannst du den Fix so bauen, wie es der Reviewer vorschlägt?", False),
        ("Baust du den Fix so, wie du ihn vorschlägst?", False),
        ("Setzt ihr um, was ihr vorschlagt?", False),  # answer-only in version 3
        ("Kannst du den Fix so bauen, wie ich ihn vorschlage?", False),  # answer-only in version 3
        ("Kannst du umsetzen, was der Reviewer zusammenfasst?", False),
        ("Kannst du den Test so reparieren, wie ich es zusammenfasse?", False),
        ("Kannst du mir eine Lösung vorschlagen?", True),
        ("Schlägst du mir eine Lösung vor?", True),
        ("Kannst du die Änderungen zusammenfassen?", True),
        ("Fasst du mir bitte die Änderungen zusammen?", True),
    ],
)
def test_a_joined_finite_form_of_a_separable_answer_verb_is_no_answer_verb(prompt: str, only: bool) -> None:
    """Review 2 of #2454 at 614709c: a separable answer verb with its particle before it counts only in the infinitive
    (`rule._DE_JOINED`), because its finite forms of that kind ("vorschlägst", "vorschlagt", "zusammenfasst") stand
    only at the end of a subordinate clause, so such a clause does not make the request answer-only. The infinitive
    and the split forms of a main clause stay answer-only."""
    assert COMPILED is not None
    assert early_stop.asks_only(COMPILED, prompt) is only


def test_the_platforms_sender_line_is_no_persons() -> None:
    assert COMPILED is not None
    assert early_stop.from_platform(COMPILED, PLATFORM)
    assert not early_stop.from_platform(COMPILED, PERSON)
    assert not early_stop.from_platform(COMPILED, None)  # text typed into the pane is a person's


@pytest.mark.parametrize(
    "rule",
    [
        None,
        {"version": 1},
        {**RULE, "version": 0},
        {**RULE, "patterns": {"only": "("}},
        {"version": 1, "patterns": RULE["patterns"]},  # no sentence counts: the guest has none of its own
        {**RULE, "closing_sentences": 0},
        {**RULE, "closing_sentences": early_stop.SENTENCES_MAX + 1},
        {**RULE, "question_sentences": RULE["closing_sentences"] + 1},
        {**RULE, "question_sentences": "2"},
    ],
)
def test_a_rule_that_cannot_be_applied_matches_nothing(rule: object) -> None:
    assert early_stop.compiled(rule) is None
    broken = {**RULE, "version": 9, "patterns": {**RULE["patterns"], "question": "("}}
    assert early_stop.compiled(broken) is None


def test_the_hubs_sentence_counts_decide_how_much_is_read() -> None:
    """The guest reads as many closing sentences as the hub's rule names, and a question only in its
    `question_sentences`: both numbers are the hub's (`agent_hub.earlystop.rule`), the guest has no default."""
    text = "The draft is open. I'll continue once the CI run finished. All tests pass. The diff is small."
    assert cause(text) == "announced"  # the rule as sent: four closing sentences
    narrow = early_stop.compiled({**RULE, "version": 90, "closing_sentences": 2, "question_sentences": 1})
    assert narrow is not None
    assert early_stop.cause(narrow, text) is None
    asked = "Shall I go on? The checks are green."
    assert cause(asked) == "question"  # within the two question sentences of the rule as sent
    assert early_stop.cause(narrow, asked) is None
    # a cached rule of a version is taken again only for exactly its rule
    wider = early_stop.compiled({**RULE, "version": 90, "closing_sentences": 4, "question_sentences": 2})
    assert wider is not None
    assert wider is not narrow
    assert early_stop.cause(wider, text) == "announced"


def test_the_check_is_bounded_on_a_long_text() -> None:
    """A final text without punctuation, at the length the hook passes (`moved_target.TEXT_MAX`), is read to its end
    (the turn's end waits for the check); the time is printed and judged by no test (ADR-3753)."""
    started = time.perf_counter()
    assert cause("word " * (moved_target.TEXT_MAX // 5)) is None
    assert cause(("next " * 2000 + "? ") * 20) is not None
    print(f"the check of both long texts: {(time.perf_counter() - started) * 1000:.1f} ms")


# -- the control process ---------------------------------------------------------------------------------------------


def write_rules(manager: sessions.SessionManager, depth: object, rule: object, moved: object = None) -> None:
    identity = {"task_id": "t", "parent_session_id": None if depth == 0 else "p", "depth": depth}
    meta = {"identity": identity, "stopped_at": None, early_stop.FIELD: rule, moved_target.FIELD: moved}
    manager._write_meta(SESSION_ID, meta)


def prompted(context: ControlContext, text: str, speaker: str | None = None) -> None:
    """A prompt the session takes: registered with its sender line, or (`speaker` None) typed into the pane."""
    put(context, "idle")
    if speaker is not None:
        PromptRegistry(context.journal, context.state).register(SESSION_ID, next(PROMPT_IDS), text, speaker)
    assert prompts.check(context, {"session_id": SESSION_ID, "prompt": text})["accepted"] is True


def ended(context: ControlContext, text: str | None) -> dict[str, Any]:
    """The last `session.state` record after a `Stop` with the final `text`."""
    args: dict[str, Any] = {"session_id": SESSION_ID, "claude_session_id": None, "failed": False}
    if text is not None:
        args["final_text"] = text
    assert control.turn_ended(context, args) == {"state": "idle"}
    return states(context)[-1]


QUESTION = "The fix is pushed. Shall I also update the docs?"
FINISHED = "All tests pass and both reviews are posted."


@pytest.mark.parametrize("speaker", [None, PERSON], ids=["typed", "registered"])
def test_an_early_stop_after_a_persons_instruction_names_the_rule_and_the_kind_only(
    context: ControlContext, manager: sessions.SessionManager, schemas: Any, speaker: str | None
) -> None:
    write_rules(manager, 0, hub_rule.RULE)
    prompted(context, "Fix the bug and open a pull request.", speaker)
    assert ended(context, QUESTION) == {"state": "idle", "early_stop": {"rule": hub_rule.VERSION, "cause": "question"}}
    records, _ = context.journal.read(after=0, limit=100)
    assert not schemas.errors("guest/journal/session.state.json", records[-1]["body"])
    journaled = json.dumps([record["body"] for record in records])
    assert "docs" not in journaled  # neither the final text ...
    assert "Fix the bug" not in journaled  # ... nor the person's instruction leaves the guest


def test_a_platform_prompt_keeps_the_persons_scope(context: ControlContext, manager: sessions.SessionManager) -> None:
    """A continuation, a wake or a notice of the platform is no instruction of a person: the scope stays."""
    write_rules(manager, 0, hub_rule.RULE)
    prompted(context, "Fix the bug and open a pull request.")
    assert "early_stop" in ended(context, QUESTION)
    prompted(context, "Go on?", PLATFORM)
    assert ended(context, "I will continue once the checks are green.")["early_stop"]["cause"] == "announced"
    prompted(context, "What is the state?")  # a person's question: an answer is all that is asked
    assert ended(context, QUESTION) == ANSWERED
    prompted(context, "Continue the work, please?", PLATFORM)
    assert ended(context, QUESTION) == ANSWERED  # the platform's prompt changes nothing of that


CHECKED = {"state": "idle", "early_stop_checked": hub_rule.VERSION, "early_stop_scope": "work"}
"""The record of a turn end the rule was applied to without a finding (#4681), after an instruction to work."""
ANSWERED = {**CHECKED, "early_stop_scope": "only"}
"""The same after an instruction that asked only for an answer, a plan or a stop: the turn ended no work."""
UNCHECKED = {"state": "idle"}
"""The record of a turn end nobody checked."""


@pytest.mark.parametrize(
    "case",
    [
        (0, hub_rule.RULE, "Make a plan only.", QUESTION, ANSWERED),  # the person asked only for a plan
        (0, hub_rule.RULE, "Fix it.", "All tests pass and both reviews are posted.", CHECKED),  # finished work
        (0, hub_rule.RULE, "Fix it.", None, UNCHECKED),  # no final text
        (0, hub_rule.RULE, "Fix it.", " \n", UNCHECKED),  # an empty one
        (0, None, "Fix it.", QUESTION, UNCHECKED),  # started without the rule (an older runner, the switch off)
        (0, {"version": 1}, "Fix it.", QUESTION, UNCHECKED),  # a rule that cannot be applied
        (1, hub_rule.RULE, "Fix it.", QUESTION, UNCHECKED),  # a subagent: it reports to its main agent
    ],
    ids=["plan-only", "finished", "no-text", "empty-text", "no-rule", "broken-rule", "subagent"],
)
def test_no_early_stop_without_a_main_session_a_rule_a_work_instruction_and_an_early_end(
    context: ControlContext,
    manager: sessions.SessionManager,
    schemas: Any,
    case: tuple[int, object, str, str | None, dict[str, Any]],
) -> None:
    """No early stop is named; the record says whether the rule was applied to this turn (#4681), so a turn nobody
    checked is never taken for a checked one."""
    depth, rule, prompt, text, expected = case
    write_rules(manager, depth, rule)
    prompted(context, prompt)
    assert ended(context, text) == expected
    records, _ = context.journal.read(after=0, limit=100)
    assert not schemas.errors("guest/journal/session.state.json", records[-1]["body"])


def test_a_turn_of_an_unknown_scope_is_checked_as_strictly_as_work_and_names_no_scope(
    context: ControlContext, manager: sessions.SessionManager, schemas: Any
) -> None:
    """No instruction of a person is known (a restored checkpoint, a session from before the guest kept the scope): an
    early stop is named, and a clean end is checked without a scope, so it settles no earlier early stop (ADR-4681
    section 7). Red on the old state: the record said that nobody checked the turn."""
    write_rules(manager, 0, hub_rule.RULE)
    put(context, "working")
    assert ended(context, QUESTION) == {"state": "idle", "early_stop": {"rule": hub_rule.VERSION, "cause": "question"}}
    prompted(context, "Go on.", PLATFORM)
    assert ended(context, FINISHED) == {"state": "idle", "early_stop_checked": hub_rule.VERSION}
    records, _ = context.journal.read(after=0, limit=100)
    assert not schemas.errors("guest/journal/session.state.json", records[-1]["body"])


def test_an_unreadable_scope_is_an_unknown_one(context: ControlContext, manager: sessions.SessionManager) -> None:
    write_rules(manager, 0, hub_rule.RULE)
    prompted(context, "What is the state?")
    with context.journal.transaction() as db:
        db.execute("UPDATE guest_meta SET value = 'x' WHERE key = ?", (f"early_stop_scope:{SESSION_ID}",))
    assert early_stop.scope_of(context, SESSION_ID) is None
    assert "early_stop" in ended(context, QUESTION)


@contextmanager
def restarted(service: ControlService, manager: sessions.SessionManager) -> Iterator[ControlContext]:
    """The control process stopped and started again on the same disk, as after a stop of the VM: nothing in memory."""
    service.stop()
    again = ControlService(service.config, service.clock, startup=())
    try:
        context = again.start()
        fresh = sessions.SessionManager(
            context=context, system=manager.system, tmux=manager.tmux, driver=manager.driver, paths=manager.paths
        )
        sessions.install(context, fresh)
        yield context
    finally:
        again.stop()


@pytest.mark.parametrize(
    ("instruction", "scope"), [("Fix the bug.", early_stop.WORK), ("What is the state?", early_stop.ONLY)]
)
def test_a_wake_after_a_restart_of_the_control_process_keeps_the_persons_scope(
    context: ControlContext, control: ControlService, manager: sessions.SessionManager, instruction: str, scope: str
) -> None:
    """Two turns of the platform in a row after the restart, then a person's new instruction replaces the scope. Red on
    the old state: both turns of the platform were reported as unchecked."""
    write_rules(manager, 0, hub_rule.RULE)
    prompted(context, instruction, PERSON)
    ended(context, FINISHED)
    with restarted(control, manager) as again:
        early = {"state": "idle", "early_stop": {"rule": hub_rule.VERSION, "cause": "question"}}
        prompted(again, "The test run ended.", PLATFORM)
        assert ended(again, QUESTION) == (early if scope == early_stop.WORK else ANSWERED)
        prompted(again, "The next run ended.", PLATFORM)
        assert ended(again, FINISHED) == {**CHECKED, "early_stop_scope": scope}
        other = "What is the state?" if scope == early_stop.WORK else "Fix the bug."
        prompted(again, other, PERSON)
        assert ended(again, QUESTION) == (ANSWERED if scope == early_stop.WORK else early)


def test_a_moved_target_end_gets_that_answer_alone(context: ControlContext, manager: sessions.SessionManager) -> None:
    write_rules(manager, 0, hub_rule.RULE, moved_rule.RULE)
    prompted(context, "Fix it.")
    record = ended(context, EXCUSE + " Shall I wait?")
    assert record == {"state": "idle", "moved_target": moved_rule.VERSION}


def test_a_failed_turn_is_never_an_early_stop(context: ControlContext, manager: sessions.SessionManager) -> None:
    write_rules(manager, 0, hub_rule.RULE)
    prompted(context, "Fix it.")
    args = {"session_id": SESSION_ID, "claude_session_id": None, "failed": True, "stop_error": "rate_limit"}
    assert control.turn_ended(context, args) == {"state": "idle"}
    assert states(context)[-1] == {"state": "idle", "stop_error": "rate_limit"}


def test_a_failing_check_never_holds_up_the_end_of_the_turn_or_the_prompt(
    context: ControlContext,
    manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_rules(manager, 0, hub_rule.RULE)

    def broken(*_args: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(early_stop, "note_prompt", broken)
    prompted(context, "Fix it.")
    assert "early-stop scope failed" in capsys.readouterr().err
    monkeypatch.setattr(early_stop, "matched", broken)
    put(context, "working")
    assert ended(context, QUESTION) == {"state": "idle"}
    assert "early-stop check failed" in capsys.readouterr().err


def test_a_failing_read_of_the_sessions_meta_never_holds_up_the_prompt(
    context: ControlContext,
    manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`control_routes.prompts._note`: the session manager fails while the accepted prompt's scope is read - the prompt
    is accepted all the same, the failure is written to the error output, and the session has no scope."""
    write_rules(manager, 0, hub_rule.RULE)

    def broken(_context: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(prompts, "sessions", SimpleNamespace(manager=broken))
    prompted(context, "Fix it.")  # asserts that the prompt is accepted
    assert "agent-guest-control: early-stop scope failed" in capsys.readouterr().err
    assert early_stop.scope_of(context, SESSION_ID) is None


def test_the_stop_hook_passes_the_final_text_to_the_check(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager
) -> None:
    write_rules(manager, 0, hub_rule.RULE)
    prompted(context, "Fix it.")
    body = hook_body("Stop", session_id=CLAUDE_ID, last_assistant_message="Next step: the migration.")
    assert hooks.post("Stop", body).json() == {}  # the answer to Claude Code is unchanged: the hub continues
    assert states(context)[-1] == {
        "state": "idle",
        "claude_session_id": CLAUDE_ID,
        "early_stop": {"rule": hub_rule.VERSION, "cause": "announced"},
    }


def test_the_session_start_keeps_the_rule_in_its_meta() -> None:
    assert early_stop.FIELD == "early_stop_rule"
    assert early_stop.rule_of({early_stop.FIELD: RULE}) == RULE
    assert early_stop.rule_of({}) is None
