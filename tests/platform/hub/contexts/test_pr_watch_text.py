"""U-HUB-contexts (owner decision of 2026-12-14, ADR-702 amendment): the hub keeps whether a linked pull request's title
and text keep the binding rule of its repository, as the watching device judged them - also a text edited on GitHub
outside the platform - and shows it with the link (`agent_hub.contexts.watch`, "Pull request text").

Red on the old state: the report had no `text` (`extra` fields are refused), and nothing kept or showed it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.contexts import watch as hub_watch
from agent_runner.github import text_rules
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item, links, report, scene


def test_the_codes_are_the_comment_gates_codes() -> None:
    assert hub_watch.TEXT_CODES == text_rules.CODES


def test_the_judgement_of_the_text_is_kept_and_shown(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    scene(checkpoints)

    def kept() -> list[tuple[Any, ...]]:
        return desk.rows("SELECT text_codes, text_at IS NOT NULL FROM hub.pr_link_watch")

    def shown() -> Any:
        [link] = links(checkpoints)
        return link["watch"].get("text")

    assert report(checkpoints, item("clean"))[0] == 200
    assert kept() == [(None, False)]
    assert shown() is None  # not judged yet: absent
    # the device judged a text edited on GitHub: it breaks the rule
    assert report(checkpoints, item("clean", text=["title_prefix", "section_missing"]))[0] == 200
    assert kept() == [(["section_missing", "title_prefix"], True)]
    assert shown()["codes"] == ["section_missing", "title_prefix"]
    with desk.hub.pool.connection() as connection:
        found = hub_watch.nonconforming(connection, UUID(str(desk.wg)), 1, TAG)
    assert found == ("section_missing", "title_prefix")
    # a report that did not judge it keeps what is stored
    assert report(checkpoints, item("checking", reason="pending"))[0] == 200
    assert kept() == [(["section_missing", "title_prefix"], True)]
    # the codes of the lines of the sections (ADR-702 second amendment, #1184): kept by the widened check
    lines = ["section_line_missing", "section_line_repeated", "section_line_empty", "section_line_none_reason"]
    assert report(checkpoints, item("clean", text=lines))[0] == 200
    assert kept() == [(lines, True)]
    assert shown()["codes"] == lines
    # fixed: it keeps the rule
    assert report(checkpoints, item("conflict", text=[]))[0] == 200
    assert kept() == [([], True)]
    assert shown()["codes"] == []
    # an unknown code is refused
    refused = report(checkpoints, item("clean", text=["nonsense"]), extensions=NOT_CONTRACT)
    assert refused[0] == 400
    assert kept() == [([], True)]
