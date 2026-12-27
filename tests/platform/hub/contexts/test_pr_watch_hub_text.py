"""U-HUB-contexts (pull request #3054): the assignment of `GET /v1/device/pr-watch` names the hub's own judgement of a
due title and text (`agent_hub.contexts.watch_text`) - `text_kept` from the facts auto-merge decides on, no order to
judge while the build of those facts is outstanding, and the reader's count of the changed files - and in every other
state asks the device as before.

Red on the old state: every move of the head, the base tip or GitHub's `updated_at` asked the device for a judgement of
its own, whatever the hub had judged.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.features import AUTO_FIX_CONFLICTS, FEATURES, LOCAL, PR_OUTCOMES_BOOK, ROUNDS_FROM_HUB, Switches
from agent_hub.pulls.device_pull import FRESH_S
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import item, report, watched
from tests.platform.hub.contexts.test_pr_watch_pull import HEAD, NUMBER, CoreOrg, bound, core_org, named

__all__ = ["core_org"]

OTHER = "d" * 40


def facts(
    checkpoints: Checkpoints,
    repo_id: str,
    *,
    wording: bool | None = True,
    summary_both: bool | None = True,
    text_check: str | None = hubfacts.TEXT_VERSION,
    **columns: Any,
) -> None:
    """The kept facts of the scene's pull request, built now for its head and base, with `columns` changed; None for
    `summary_both` or `text_check` leaves the fact out, as a hub before it built them."""
    now = checkpoints.outbox.hub.clock()
    row = {"head_sha": HEAD, "base_ref": "develop", "failure": None, "built_at": now, "source_read_at": now, **columns}
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
        " built_at, source_read_at) VALUES (%s, %s, %s, %s, %s, jsonb_build_object('wording', %s::boolean) ||"
        " jsonb_strip_nulls(jsonb_build_object('summary_both', %s::boolean, 'text_check', %s::text)),"
        " true, %s,"
        " %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts,"
        " base_ref = EXCLUDED.base_ref, failure = EXCLUDED.failure, built_at = EXCLUDED.built_at,"
        " source_read_at = EXCLUDED.source_read_at",
        repo_id,
        NUMBER,
        checkpoints.scene.org,
        row["head_sha"],
        row["base_ref"],
        wording,
        summary_both,
        text_check,
        row["failure"],
        row["built_at"],
        row["source_read_at"],
    )


def pull_of(checkpoints: Checkpoints) -> dict[str, Any]:
    (entry,) = watched(checkpoints)["items"]
    return dict(entry["pull"])


def asked(checkpoints: Checkpoints) -> tuple[bool, bool]:
    """Whether the item asks for a judgement, and whether it names the hub's own one."""
    pull = pull_of(checkpoints)
    return pull["text_due"], pull.get("text_kept", False)


def read_now(checkpoints: Checkpoints, repo_id: str) -> None:
    """The reader reconciled the repository now, so the row is current whatever the clock did."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s", now, repo_id)


@without_auto_fix
def test_the_hubs_own_judgement_is_named_and_reported_back_ends_the_order(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    assert asked(checkpoints) == (True, False)  # no facts: the device judges as before
    facts(checkpoints, repo_id)
    pull = pull_of(checkpoints)
    assert (pull["text_due"], pull["text_kept"]) == (True, True)
    assert report(checkpoints, item(text=[], pull=named(text_mark=pull["text_mark"])))[0] == 200
    assert asked(checkpoints) == (False, False)  # judged under the mark: nothing is named any more


@without_auto_fix
@pytest.mark.parametrize(
    "columns",
    [
        {"wording": False},  # broken: the notice needs the codes, which the facts do not name
        {"summary_both": False},  # a missing summary block holds no merge, but its task is told (ADR-702)
        {"failure": "timeout"},
    ],
    ids=["broken", "no-block", "failed"],
)
def test_a_broken_text_and_a_failed_build_ask_the_device(
    checkpoints: Checkpoints, core_org: CoreOrg, columns: dict[str, Any]
) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    facts(checkpoints, repo_id, **columns)
    assert asked(checkpoints) == (True, False)


@without_auto_fix
@pytest.mark.parametrize(
    "columns",
    [
        {"head_sha": OTHER},
        {"base_ref": "staging"},
        {"wording": None},
        {"summary_both": None},
        {"text_check": None},  # judged before the check had a version
        {"text_check": "earlier"},
        {"text_check": "earlier", "wording": False},
    ],
)
def test_facts_of_another_state_are_awaited_for_a_bounded_time_then_the_device_judges(
    checkpoints: Checkpoints, core_org: CoreOrg, columns: dict[str, Any]
) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    facts(checkpoints, repo_id, **columns)
    assert asked(checkpoints) == (False, False)
    checkpoints.outbox.hub.clock.advance(hubfacts.LATE_S + 1)
    read_now(checkpoints, repo_id)
    assert asked(checkpoints) == (True, False)


@without_auto_fix
def test_a_base_that_moved_since_a_judgement_waits_for_the_hubs_build(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """Only the base tip moved since the last judgement: the hub's build answers, at most `MAX_AGE_S` long; after that
    the device judges. An edit after the judgement waits only `LATE_S`."""
    repo_id, _updated = bound(checkpoints, core_org)
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    hub.clock.advance(hubfacts.LATE_S + 1)
    read_now(checkpoints, repo_id)
    mark = pull_of(checkpoints)["text_mark"]
    assert report(checkpoints, item("conflict", text=["title_prefix"], pull=named(text_mark=mark)))[0] == 200
    facts(checkpoints, repo_id)
    hub.clock.advance(60)
    now = hub.clock()
    desk.execute(
        "UPDATE hub.core_pull SET mergeable_base_sha = %s, read_at = %s WHERE repo_id = %s", OTHER, now, repo_id
    )
    assert asked(checkpoints) == (False, False)  # the facts are older than the move
    facts(checkpoints, repo_id)
    assert asked(checkpoints) == (True, True)
    facts(checkpoints, repo_id, source_read_at=now - timedelta(seconds=30))
    hub.clock.advance(hubfacts.MAX_AGE_S)
    read_now(checkpoints, repo_id)
    assert asked(checkpoints) == (True, False)


@without_auto_fix
def test_an_outdated_row_of_the_reader_names_no_judgement(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET changed_files = 3, changed_files_head = head_sha WHERE repo_id = %s", repo_id
    )
    checkpoints.outbox.hub.clock.advance(FRESH_S + 60)
    facts(checkpoints, repo_id)
    pull = pull_of(checkpoints)
    assert (pull["text_due"], "text_kept" in pull, "changed_files" in pull) == (True, False, False)


@without_auto_fix
def test_the_count_of_the_changed_files_is_named_only_for_the_current_head(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    desk = checkpoints.outbox.desk
    assert "changed_files" not in pull_of(checkpoints)
    desk.execute(
        "UPDATE hub.core_pull SET changed_files = 3, changed_files_head = %s WHERE repo_id = %s", HEAD, repo_id
    )
    assert pull_of(checkpoints)["changed_files"] == 3
    desk.execute("UPDATE hub.core_pull SET changed_files_head = %s WHERE repo_id = %s", OTHER, repo_id)
    assert "changed_files" not in pull_of(checkpoints)


OFF = Switches(LOCAL, frozenset(FEATURES) - {AUTO_FIX_CONFLICTS, PR_OUTCOMES_BOOK, ROUNDS_FROM_HUB})


@pytest.mark.parametrize("switches", [OFF], ids=["rounds-off"])
def test_without_the_hubs_rounds_the_device_judges_as_before(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    repo_id, updated = bound(checkpoints, core_org)
    assert isinstance(updated, datetime)
    facts(checkpoints, repo_id)
    assert asked(checkpoints) == (True, False)
