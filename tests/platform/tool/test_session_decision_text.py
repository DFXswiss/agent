"""The line "why a session runs on its model access" of `session show` (`subscriptions.decision.text`, ADR-818 section
8) says the sentences of the session's page in the web client, word for word.

The tool cannot read the client's catalogs where it runs (the installed package ships no file of `web/`), so it keeps
the sentences itself (`subscriptions.DECISION_TEXTS`, `NO_ACCESS_TEXTS`, `FREE_TEXT`). Two tests hold them to the
page:

- every sentence the tool keeps is the text of the client's English catalog under the same key
  (`consumption.en.json`, `errors.en.json`, `subscriptions.en.json`), and the page has no further sentence the tool
  would have to say;
- one fixture, `web/tests/ui/session-access.cases.json`, holds one decision of the hub per branch of the line with the
  sentence both sides must say. This test serves each to the tool; `web/tests/ui/session-access.test.tsx` renders
  each on the page."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_platform import subaddresses, subscriptions

from .conftest import Tool
from .fakes.sessions import add_session
from .fakes.sessions import state_of as sessions_of
from .hubfake import HubFake, User
from .seeding import default_wg, new_task

WEB = Path(__file__).resolve().parents[3] / "web"
I18N = WEB / "src" / "core" / "i18n"
SERVED: dict[str, Any] = {"access": "subscription", "current": None, "served": [], "unattributed_tokens": 0}
TOOL_STEPS = {"admins", "owner", "admins_login", "owner_login", "outside", "absent", "unopened", "unloaded"}
"""The reasons of a missing address whose repair the tool names with its own command instead of the page's step."""
NOT_SAID = {"decision.others", "decision.decided"}
"""The sentences of the page's line the tool does not say: it shows the candidates and `decided_at` themselves. The
page's link is no sentence of this line: it is the link the home screen has (`shell.link.subscriptions`)."""


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _catalog() -> dict[str, str]:
    found: dict[str, str] = _read(I18N / "lazy" / "consumption.en.json")
    return found


def _errors() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = _read(I18N / "errors.en.json")
    return found


def test_the_tool_keeps_the_sentences_of_the_clients_catalogs() -> None:
    catalog = _catalog()
    for key, text in subscriptions.DECISION_TEXTS.items():
        assert catalog[key] == text, key
    of_the_line = {key for key in catalog if key.startswith("decision.")}
    assert of_the_line - set(subscriptions.DECISION_TEXTS) == NOT_SAID
    errors = _errors()
    for reason, text in subscriptions.NO_ACCESS_TEXTS.items():
        assert errors[reason]["body"] == text, reason
    named = _read(I18N / "lazy" / "subscriptions.en.json")
    assert named["free"] == subscriptions.FREE_TEXT
    # every subscription by its address with its second line (`fullName` of the page, owner order of 2026-12-23); no
    # placeholder without one: the same sentences of a missing address as the page (`agent_platform.subaddresses`)
    assert named["title.detail"] == subscriptions.TITLE_DETAIL
    assert "email.unknown" not in named
    # every reason of the page, and the page's statement word for word; where the page names a step of the page (its
    # visit or its reload) the tool names its own command (ADR-1892 section 6c as amended)
    assert {key.removeprefix("address.missing.") for key in named if key.startswith("address.missing.")} == set(
        subaddresses.MISSING
    )
    for reason, text in subaddresses.MISSING.items():
        page = named[f"address.missing.{reason}"].replace(" \N{EN DASH} ", " - ")
        page = page if reason == "file" else page.replace("{label}", "ChatGPT")
        if reason in TOOL_STEPS:
            assert text.split(" - ")[0] == page.split(" - ")[0], reason
            assert "agent-platform subscriptions addresses" in text or "run the command again" in text, reason
        else:
            assert page == text, reason


def test_the_tool_says_the_line_of_the_page_in_every_branch(tool: Tool, hub: HubFake, account: User) -> None:
    shared = _read(WEB / "tests" / "ui" / "session-access.cases.json")
    catalog, errors = _catalog(), _errors()
    session = add_session(hub, new_task(tool, default_wg(hub, account)))
    said: set[str] = set()
    for case in shared["cases"]:
        chosen = None if case["chosen"] is None else {**shared["candidate"], **case["chosen"]}
        decision = {**shared["decision"], "chosen": chosen, **case["more"]}
        sessions_of(hub).served[session] = {**SERVED, "decision": decision}
        code, found = tool.run("session", "show", "--session", session)
        assert code == 0, (case["name"], found)
        shown = found["subscriptions"]["decision"]
        # the sentence of the fixture is the catalog's text of its key, with the name and the figure of this decision
        key = case["key"]
        said.add(key)
        if key.startswith("errors."):
            sentence = errors[key.removeprefix("errors.")]["body"]
        else:
            named = shown["chosen"] or {}
            name = named.get("name") or named.get("label")
            if chosen is not None and name is None:
                name = catalog["decision.unnamed"]
                said.add("decision.unnamed")
            free = subscriptions.FREE_TEXT.format(p=named.get("net_free"))
            sentence = catalog[key].format(name=name, free=free)
        assert case["text"] == sentence, case["name"]
        # ... and the tool says it, then the wait and the device that does not carry the choice out, as the page does
        line = [sentence]
        if case["wait"] is not None:
            line.append(catalog[case["wait"]].format(at=decision["wait"]["until"]))
            said.add(case["wait"])
        if not decision["applied"]:
            line.append(catalog["decision.unapplied"])
            said.add("decision.unapplied")
        assert shown["text"] == " ".join(line), case["name"]
    # no branch is left out: every sentence the tool keeps was said
    reasons = {f"errors.{reason}" for reason in subscriptions.NO_ACCESS_TEXTS}
    assert said == set(subscriptions.DECISION_TEXTS) | reasons
