"""U-HUB-automerge (ADR-695 section 1, amendment of 2026-12-22; ADR-1660 section 4): an auto-merge `off` holds for the
pull request - across every link of every session and task the hub keeps for it, also a link a later session creates -,
the strictest setting wins, the link's answer shows that effective setting, and the merge executor checks it again right
before its write (`store.PULL_OFF`, `merging.requests.PULL_OFF`, `executor._authority`).

Red on the old state (incident of 2026-12-22, DFXswiss/app#1981): `off` held only for the one link it was set on; an
older session's link of the same task and pull request stayed `inherit`, a person's merge order covered it, and the hub
merged the pull request through it."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.automerge import store
from agent_hub.contexts import linkstates
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, policy
from agent_hub.merging import requests as merge_requests
from tests.platform.hub.automerge.support import NUMBER, SEALED, _mapped
from tests.platform.hub.automerge.test_decision import decided, facts, merge_item, ready, setting, shown
from tests.platform.hub.automerge.test_executor_handover import kept, merging_policy_configure
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.tasks.support import audit_rows

OTHER_TAG = "B" * 42 + "A"


def other_link(
    checkpoints: Checkpoints,
    task: str,
    *,
    epoch: int,
    value: str | None,
    wg: str | None = None,
    mapped: bool = True,
) -> tuple[str, int, str]:
    """Another link of the scene's pull request (`support.core`): of `task` under the key epoch `epoch` in the
    workgroup `wg` (the scene's by default), as a session's `pushed` involvement maps it - without its task link of the
    core pull request when not `mapped` (a repository the hub does not keep as core) -, with its own setting `value`
    (None: none, `inherit`). Its key."""
    desk = checkpoints.outbox.desk
    group = str(desk.wg) if wg is None else wg
    repo = _mapped(checkpoints, TAG)
    session, involvement = uuid7(), uuid7()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, now())",
        group,
        epoch,
        OTHER_TAG,
        task,
        session,
    )
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', %s, now(), now())",
        involvement,
        group,
        epoch,
        OTHER_TAG,
        task,
        session,
        SEALED,
    )
    if mapped:
        desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role,"
            " source, at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pushed', 'operation', now())",
            involvement,
            desk.org,
            repo,
            NUMBER,
            task,
            session,
            involvement,
        )
    if value is not None:
        desk.execute(
            "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, '{}', %s, now())",
            group,
            epoch,
            OTHER_TAG,
            value,
            checkpoints.scene.writer.id,
        )
    return (group, epoch, OTHER_TAG)


def setting_of(checkpoints: Checkpoints, key: tuple[str, int, str]) -> str:
    [(found,)] = checkpoints.outbox.desk.rows(
        "SELECT setting FROM hub.pr_link_auto_merge WHERE wg_id = %s AND epoch = %s AND tag = %s", *key
    )
    return str(found)


def test_a_persons_inherit_takes_back_the_off_of_another_link_of_the_pull_request(checkpoints: Checkpoints) -> None:
    """Review 1 of #2085: the agent tool's `pr auto-merge ... inherit` sets the task's newest link; an `off` of an older
    link (or of another task's link) of the same pull request in the workgroup is taken back with it, audited as that
    link's setting, so the person's newer word frees the pull request; the order merges again."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off")
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == "inherit"
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT_SETTING)
    assert [(row[3]["epoch"], row[3]["setting"]) for row in rows][-1] == (2, "inherit")
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found


@pytest.mark.parametrize(("number", "after"), [(NUMBER, "inherit"), (NUMBER + 1, "off")])
def test_a_persons_inherit_of_a_link_tied_only_by_its_watch_row_takes_back_the_off_it_shows(
    checkpoints: Checkpoints, number: int, after: str
) -> None:
    """Review 1 of #5118: the link has no involvement row with a task link, only its watch row and its task say which
    pull request it is (`merging.requests.TIE`). It shows the `off` of that pull request's other link, so the person's
    `inherit` there takes it back; the `off` of another pull request stays."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off")
    if number != NUMBER:
        task_link(checkpoints, key, task, number)
    desk, repo = checkpoints.outbox.desk, _mapped(checkpoints, TAG)
    desk.execute("DELETE FROM hub.pr_involvement WHERE epoch = 1 AND tag = %s", TAG)
    desk.execute(
        "UPDATE hub.pr_link_watch SET repo_id = %s, number = %s WHERE epoch = 1 AND tag = %s",
        repo,
        NUMBER,
        TAG,
    )
    assert desk.rows("SELECT number FROM hub.pr_link_watch WHERE epoch = 1 AND tag = %s", TAG) == [(NUMBER,)]
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == after


def asked(checkpoints: Checkpoints, key: tuple[str, int, str], task: str) -> None:
    """A person's `asked` row as the link's newest involvement (`contexts.involvement.ask`, `pr fix-conflicts`): it
    writes no task link of the core pull request."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'asked', %s, now() + interval '1 hour', now())",
        uuid7(),
        *key,
        task,
        checkpoints.scene.writer.id,
        SEALED,
    )


@pytest.mark.parametrize(
    ("bound", "holds"),
    [("merged", False), ("closed", True), ("asked_on_off", True), ("asked_on_held", True), ("not_core", False)],
)
def test_an_off_holds_from_every_link_but_a_merged_one_of_the_same_core_pull_request(
    checkpoints: Checkpoints, bound: str, holds: bool
) -> None:
    """Review 2 of #2085 at 2791950c and 561cbb31, Review 1 at e06df2f9: the pull requests held `off` are those of
    links set `off` that are not `merged`, each the pull request of the link's newest involvement row with a task link,
    as the decision ties a link to it. An `off` link booked `merged` holds nothing any more; one booked `closed` still
    holds - its pull request may have been reopened since, and the link keeps `closed` until its device reads it again;
    a person's `asked` row as the newest row of the `off` link or of the held link changes nothing (it has no task
    link); and a link without any task link (a repository the hub does not keep as core) neither holds nor is held."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off", mapped=bound != "not_core")
    desk = checkpoints.outbox.desk
    if bound in ("merged", "closed"):
        desk.execute(
            "UPDATE hub.pr_link SET outcome = %s, outcome_at = now(), outcome_seen_at = now()"
            " WHERE wg_id = %s AND epoch = %s AND tag = %s",
            bound,
            *key,
        )
    elif bound == "asked_on_off":
        asked(checkpoints, key, task)
    elif bound == "asked_on_held":
        asked(checkpoints, (str(desk.wg), 1, TAG), task)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    if holds:
        assert found == {"state": "waiting", "reason": None, "attempt": None}
        assert requests(checkpoints) == []
    else:
        assert found["state"] == "merging", found


def task_link(checkpoints: Checkpoints, key: tuple[str, int, str], task: str, number: int) -> None:
    """A newer `pushed` involvement row of the link `key` with its task link of core pull request `number`."""
    desk = checkpoints.outbox.desk
    involvement, session = uuid7(), uuid7()
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', %s, now() + interval '1 hour', now())",
        involvement,
        *key,
        task,
        session,
        SEALED,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pushed', 'operation', now() + interval '1 hour')",
        involvement,
        desk.org,
        _mapped(checkpoints, TAG),
        number,
        task,
        session,
        involvement,
    )


def test_the_setting_row_follows_the_task_links_of_its_link(checkpoints: Checkpoints) -> None:
    """Review 2 of #2085 at 982bf3ce: the setting row keeps its link's core pull request
    (`hub.pr_link_auto_merge_pull()`), so the check probes the pull request. An `off` set while its link has no task
    link yet holds once the task link arrives; a link whose newer task link names another pull request holds that one
    and no longer the first."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off", mapped=False)
    desk = checkpoints.outbox.desk
    assert desk.rows("SELECT repo_id, number FROM hub.pr_link_auto_merge WHERE epoch = 2") == [(None, None)]
    task_link(checkpoints, key, task, NUMBER)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found == {"state": "waiting", "reason": None, "attempt": None}
    assert requests(checkpoints) == []
    task_link(checkpoints, key, task, NUMBER + 1)
    assert desk.rows("SELECT number FROM hub.pr_link_auto_merge WHERE epoch = 2") == [(NUMBER + 1,)]
    [after] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert after["state"] == "merging", after


def watched(checkpoints: Checkpoints, key: tuple[str, int, str], number: int = NUMBER) -> None:
    """The watch row of the link `key` names the core pull request `number`, as its device reported it."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, %s, %s, 'clean', now(), now(), %s, %s)",
        *key,
        _mapped(checkpoints, TAG),
        number,
    )


@pytest.mark.parametrize("first", ["the setting", "the watch row"])
def test_an_off_of_a_link_known_by_its_watch_row_alone_holds_the_pull_request(
    checkpoints: Checkpoints, first: str
) -> None:
    """Follow-up of #5191: only its watch row and its task say which pull request the link is (`merging.requests.TIE`),
    so its setting row keeps none. Its `off` holds the pull request all the same, whichever row was written first: the
    other link shows it, the executor refuses a request queued before, and the hub orders nothing. A person's `inherit`
    on the other link takes it back, and the pull request merges."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    task, desk = covered(checkpoints), checkpoints.outbox.desk
    key = other_link(checkpoints, task, epoch=2, value=None, mapped=False)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found
    if first == "the watch row":
        watched(checkpoints, key)
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, %s, %s, 'off', '{}', %s, now())",
        *key,
        checkpoints.scene.writer.id,
    )
    if first == "the setting":
        watched(checkpoints, key)
    assert desk.rows("SELECT repo_id, number FROM hub.pr_link_auto_merge WHERE epoch = 2") == [(None, None)]
    executor.run_pass(checkpoints.outbox.hub.pool, checkpoints.outbox.hub.clock, assessor=engine, writer=writer)
    assert (writer.calls, requests(checkpoints)) == ([], [("refused", "opt_out")])
    [held] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert held == {"state": "waiting", "reason": None, "attempt": None}
    answer = shown(checkpoints)
    assert (answer["setting"], answer["effective"]) == ("off", False)
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == "inherit"
    [after] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert after["state"] == "merging", after


@pytest.mark.parametrize("apart", ["another pull request", "another task", "merged"])
def test_an_off_of_a_watched_link_holds_no_other_pull_request(checkpoints: Checkpoints, apart: str) -> None:
    """The bounds of the one before: a watch row that names another pull request, one the link's task never worked on
    (the device's word alone), and a link booked `merged` hold nothing, and a person's `inherit` leaves that `off`."""
    task = covered(checkpoints)
    of = checkpoints.outbox.session()[0] if apart == "another task" else task
    key = other_link(checkpoints, of, epoch=2, value="off", mapped=False)
    watched(checkpoints, key, NUMBER + 1 if apart == "another pull request" else NUMBER)
    if apart == "merged":
        checkpoints.outbox.desk.execute(
            "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()"
            " WHERE wg_id = %s AND epoch = %s AND tag = %s",
            *key,
        )
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found
    if apart != "merged":
        assert setting(checkpoints, "inherit")[0] == 200
        assert setting_of(checkpoints, key) == "off"


def named(checkpoints: Checkpoints, key: tuple[str, int, str], number: int = NUMBER) -> None:
    """The link `key` is named as the core pull request `number` of the scene's repository."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " SELECT %s, %s, %s, org_id, full_name, %s, 'device', now() FROM hub.core_repo WHERE id = %s",
        *key,
        number,
        _mapped(checkpoints, TAG),
    )


def test_a_link_with_many_newer_rows_stays_the_pull_request_its_setting_keeps(checkpoints: Checkpoints) -> None:
    """Review 2 of #5367: `NEWEST_ROWS` newer involvement rows without a task link push the link's task link out of what
    its newest rows say, and a name says another pull request. Its setting row still keeps the first, so a person's
    `inherit` takes back the `off` of that one's other link and leaves the `off` of the one it is only named as."""
    task = covered(checkpoints)
    own, wg = other_link(checkpoints, task, epoch=2, value="off"), str(checkpoints.outbox.desk.wg)
    foreign = other_link(checkpoints, task, epoch=3, value="off", mapped=False)
    named(checkpoints, foreign, NUMBER + 1)
    for _ in range(merge_requests.NEWEST_ROWS):
        asked(checkpoints, (wg, 1, TAG), task)
    named(checkpoints, (wg, 1, TAG), NUMBER + 1)
    answer = shown(checkpoints)
    assert (answer["setting"], answer["effective"]) == ("off", False)
    assert setting(checkpoints, "inherit")[0] == 200
    assert (setting_of(checkpoints, own), setting_of(checkpoints, foreign)) == ("inherit", "off")


def test_the_stored_state_of_such_a_link_is_that_of_the_pull_request_its_setting_keeps(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #5367: the facts of the stored state left the kept pull request out, so the link showed the `off` of
    one pull request and the state of the one it is named as. Without the kept one nothing ties the link, and the name
    says which one it is."""
    task, wg = covered(checkpoints), str(checkpoints.outbox.desk.wg)
    assert setting(checkpoints, "off")[0] == 200
    for _ in range(merge_requests.NEWEST_ROWS):
        asked(checkpoints, (wg, 1, TAG), task)
    named(checkpoints, (wg, 1, TAG), NUMBER + 1)

    def fact() -> tuple[bool, int | None]:
        params = {"wg": wg, "epochs": [1], "tags": [TAG]}
        with checkpoints.outbox.hub.pool.connection() as connection:
            [row] = connection.execute(linkstates._facts_sql(), params).fetchall()
        found = linkstates._fact(row)
        return found.tied, found.number

    assert checkpoints.outbox.desk.rows(
        "SELECT number FROM hub.pr_link_auto_merge WHERE wg_id = %s AND epoch = 1 AND tag = %s", wg, TAG
    ) == [(NUMBER,)]
    assert fact() == (True, NUMBER)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link_auto_merge SET repo_id = NULL, number = NULL WHERE epoch = 1 AND tag = %s", TAG
    )
    assert fact() == (False, NUMBER + 1)


def test_an_off_of_a_link_known_by_its_name_alone_holds_a_listed_pull_request(checkpoints: Checkpoints) -> None:
    """Review 2 of #5264: only its name says which pull request of a listed repository the link is, and its `off` held
    nothing. Now the other link shows it, the executor refuses a request queued before, the hub orders nothing, and a
    person's `inherit` on the other link takes it back."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off", mapped=False)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found  # nothing says yet which pull request it is
    named(checkpoints, key)
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert (writer.calls, requests(checkpoints)) == ([], [("refused", "opt_out")])
    [held] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert held == {"state": "waiting", "reason": None, "attempt": None}
    answer = shown(checkpoints)
    assert (answer["setting"], answer["effective"]) == ("off", False)
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == "inherit"
    [after] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert after["state"] == "merging", after


def test_an_off_of_a_link_its_watch_row_ties_elsewhere_holds_not_the_listed_one_it_is_named_as(
    checkpoints: Checkpoints,
) -> None:
    """The tie goes before the name: the link's task worked on the pull request its watch row names, so the `off` is
    that one's and a person's `inherit` here leaves it."""
    task, desk = covered(checkpoints), checkpoints.outbox.desk
    key = other_link(checkpoints, task, epoch=2, value="off", mapped=False)
    named(checkpoints, key)
    watched(checkpoints, key, NUMBER + 1)
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        uuid7(),
        desk.org,
        _mapped(checkpoints, TAG),
        NUMBER + 1,
        task,
    )
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == "off"


def marked(checkpoints: Checkpoints, key: tuple[str, int, str], root: tuple[int, str]) -> None:
    """The link `key` marked same with the link `root` of its workgroup."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link SET same_epoch = %s, same_tag = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
        *root,
        *key,
    )


@pytest.mark.parametrize("by", ["the scene's link", "another tied link", "a named link"])
def test_an_off_of_a_link_known_by_its_mark_alone_holds_a_listed_pull_request(
    checkpoints: Checkpoints, by: str
) -> None:
    """Nothing but the mark says which pull request of a listed repository the link is: a link marked same with it is
    tied to it or named as it. Red before: its `off` held nothing. Now the other link shows it, the executor refuses a
    request queued before, the hub orders nothing, and a person's `inherit` on the other link takes it back."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off", mapped=False)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found  # nothing says yet which pull request it is
    root = (1, TAG)
    if by != "the scene's link":
        beside = other_link(checkpoints, task, epoch=3, value=None, mapped=by == "another tied link")
        if by == "a named link":
            named(checkpoints, beside)
        root = beside[1:]
    marked(checkpoints, key, root)
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert (writer.calls, requests(checkpoints)) == ([], [("refused", "opt_out")])
    [held] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert held == {"state": "waiting", "reason": None, "attempt": None}
    answer = shown(checkpoints)
    assert (answer["setting"], answer["effective"]) == ("off", False)
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == "inherit"
    [after] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert after["state"] == "merging", after


@pytest.mark.parametrize("known", ["named", "marked"])
def test_a_link_without_a_tie_shows_and_takes_back_the_off_of_a_tied_one_of_a_listed_pull_request(
    checkpoints: Checkpoints, known: str
) -> None:
    """Red before: a link known by its name or its mark alone did not show the `off` of a tied link without a name,
    which held the pull request all the same."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value=None, mapped=False)
    off = other_link(checkpoints, task, epoch=3, value="off")
    assert link_of(checkpoints, key).setting == "inherit"
    if known == "named":
        named(checkpoints, key)
    else:
        marked(checkpoints, key, (1, TAG))
    shows = link_of(checkpoints, key)
    assert (shows.setting, shows.candidate) == ("off", False)
    path = f"/v1/workgroups/{key[0]}/pr-links/{key[1]}/{key[2]}/auto-merge"
    assert setting(checkpoints, "inherit", path=path)[0] == 200
    assert setting_of(checkpoints, off) == "inherit"
    assert (link_of(checkpoints, key).setting, shown(checkpoints)["setting"]) == ("inherit", "inherit")


def test_an_off_marked_same_with_links_of_two_listed_pull_requests_holds_both(checkpoints: Checkpoints) -> None:
    """In doubt it holds: a link marked same with it is tied to this pull request, another one named as the next. A
    person's `inherit` of the tied link leaves the `off`, which may be the other pull request's."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off", mapped=False)
    beside = other_link(checkpoints, task, epoch=3, value=None, mapped=False)
    named(checkpoints, beside, NUMBER + 1)
    marked(checkpoints, key, (1, TAG))
    marked(checkpoints, beside, (1, TAG))
    asks = f"SELECT {merge_requests.off_at('q', '%(repo)s::uuid', '%(number)s')}"
    with checkpoints.outbox.hub.pool.connection() as connection:
        for number in (NUMBER, NUMBER + 1):
            params = {"repo": _mapped(checkpoints, TAG), "number": number}
            assert connection.execute(asks, params).fetchone() == (True,)
    assert setting(checkpoints, "inherit")[0] == 200
    assert setting_of(checkpoints, key) == "off"
    assert shown(checkpoints)["setting"] == "off"


def test_the_conditions_of_a_watched_link_count_for_the_pull_request(checkpoints: Checkpoints) -> None:
    """The conditions of a link known by its watch row alone hold the merge the orchestration handed over and the
    owner's merge (`merging.requests.CONDITIONS`), as those of every other link."""
    task, desk = covered(checkpoints), checkpoints.outbox.desk
    asks = f"SELECT {merge_requests.CONDITIONS.format(number=NUMBER)} FROM hub.core_repo r WHERE r.id = %s"
    key = other_link(checkpoints, task, epoch=2, value="on", mapped=False)
    desk.execute("""UPDATE hub.pr_link_auto_merge SET conditions = '{"github_approvals": 2}' WHERE epoch = 2""")
    repo = _mapped(checkpoints, TAG)
    assert desk.rows(asks, repo) == [(False,)]
    watched(checkpoints, key)
    assert desk.rows(asks, repo) == [(True,)]
    with desk.hub.pool.connection() as connection:
        named = {"org": desk.org, "wg": desk.wg, "repo": "invented-org/invented-core", "number": NUMBER}
        found = connection.execute(merge_requests.COORDINATOR_HOLD, named).fetchone()
        assert found is not None
        assert found[2] is True
        [(stored,)] = connection.execute(
            f"SELECT jsonb_agg(s.conditions) FROM {merge_requests.settings_of('%(repo)s', '%(number)s')} s"
            " WHERE s.epoch = 2",
            {"repo": repo, "number": NUMBER},
        ).fetchall()
    assert stored == [{"github_approvals": 2}]


def test_an_off_of_another_workgroups_link_stays(checkpoints: Checkpoints) -> None:
    """The person's setting takes back only the `off` of links of its own workgroup: an `off` of a link of another
    workgroup of the same pull request stays and still holds it."""
    task = covered(checkpoints)
    key = other_link(checkpoints, task, epoch=2, value="off", wg=str(uuid7()))
    assert setting(checkpoints, "on")[0] == 200
    assert setting_of(checkpoints, key) == "off"
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found == {"state": "waiting", "reason": None, "attempt": None}
    assert requests(checkpoints) == []


def link_of(checkpoints: Checkpoints, key: tuple[str, int, str]) -> store.Link:
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        return store.links(connection, [key])[key]


def requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request")]


def covered(checkpoints: Checkpoints) -> str:
    """The scene's link set `inherit`, the workgroup handing over to the executor and a person's merge order covering
    the task's owner: every condition but the class holds, the order lifts the class. The task."""
    task, _session, _identity = ready(checkpoints)
    assert setting(checkpoints, "inherit")[0] == 200
    decided(checkpoints, merge_item(facts(guard="pending")))  # maps the link to its core pull request
    kept(checkpoints)
    policy.set_hand_over(True)
    status, body = order(checkpoints, person_id=owner(checkpoints, task), repo="Invented-Org/invented-core")
    assert status == 200, body
    return task


@pytest.mark.parametrize("other", ["same_task_other_session", "other_task"])
def test_an_off_of_another_link_of_the_pull_request_holds_it(checkpoints: Checkpoints, other: str) -> None:
    """The incident: the scene's link `inherit` under a merge order, another link of the same pull request `off` - of an
    older session of the same task (another key epoch) or of another task. The hub orders nothing, and the scene's link
    shows the effective setting `off`."""
    task = covered(checkpoints)
    owner_task = task if other == "same_task_other_session" else checkpoints.outbox.session()[0]
    other_link(checkpoints, owner_task, epoch=2, value="off")
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found == {"state": "waiting", "reason": None, "attempt": None}  # the answer of a link set `off` itself
    assert requests(checkpoints) == []
    answer = shown(checkpoints)
    assert (answer["setting"], answer["effective"]) == ("off", False)
    assert [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, store.AUDIT)].count("ordered") == 0


def test_without_an_off_the_merge_order_merges_as_before(checkpoints: Checkpoints) -> None:
    """The control: the other link `inherit` (or `on`) holds nothing, so the order merges through the scene's link."""
    task = covered(checkpoints)
    other_link(checkpoints, task, epoch=2, value="inherit")
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found
    assert requests(checkpoints) == [("queued", None)]


def test_the_newest_sessions_off_holds_an_older_and_a_later_link(checkpoints: Checkpoints) -> None:
    """The scene's link `off` (the newest session's): an older link left `inherit`, and a link a later session creates,
    count as `off` as well - a new session's link takes the opt-out over."""
    task = covered(checkpoints)
    assert setting(checkpoints, "off")[0] == 200
    key = other_link(checkpoints, task, epoch=2, value=None)
    later = link_of(checkpoints, key)
    assert (later.setting, later.candidate) == ("off", False)
    # the scene's own `off` taken back: the later link is `inherit` again
    assert setting(checkpoints, "inherit")[0] == 200
    assert link_of(checkpoints, key).setting == "inherit"


def test_the_executor_refuses_a_queued_request_once_any_link_is_set_off(checkpoints: Checkpoints) -> None:
    """Checked again at the hand-over: a request of the hub's merge order path queued before the opt-out is refused
    `opt_out` right before the write, and nothing is written; the link's next report takes the end as the hub's own stop
    (`STOPPED_BY_HUB`), which counts nothing against the head."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    task = covered(checkpoints)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging"
    other_link(checkpoints, task, epoch=2, value="off")
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert writer.calls == []
    assert requests(checkpoints) == [("refused", "opt_out")]
    [after] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert after == {"state": "waiting", "reason": None, "attempt": None}  # `off` now: no candidate, nothing again
    assert requests(checkpoints) == [("refused", "opt_out")]
    [(refusals,)] = checkpoints.outbox.desk.rows("SELECT refusals FROM hub.auto_merge_state WHERE tag = %s", TAG)
    assert refusals == 0


def test_a_link_held_by_the_off_of_another_link_shows_no_state(checkpoints: Checkpoints) -> None:
    """A link held by an `off` of another link of its pull request waits for nothing, so the workgroup's figure
    `waiting`, which the job takes from what the row shows (`agent_hub.contexts.linkstates`), does not count it."""
    task = covered(checkpoints)
    other_link(checkpoints, task, epoch=2, value="off")
    assert shown(checkpoints)["state"] is None
