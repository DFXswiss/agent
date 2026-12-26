"""U-HUB-release (ADR-1821 section 14): the update of one runner device in a production rollout. `agent-hub release
update` orders it only for the merged commit of a request that closed the platform's device; the device fetches the
order with the approved text and its approvals, and reports what became of it. Every refusal of its update service is
visible at the hub: in the command's answer and in the audit log. A device a person closed is left as it is.

Red on the old state: `agent-hub release` knows no `update` and the hub no `/v1/device/release-update`."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.release import approvals, cli, rollout, update
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.release.canary_support import COMMIT, Release
from tests.platform.hub.release.support import Authenticator, enroll, sign_in_key
from tests.platform.hub.release.test_release_canary import Shell, shell
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["shell"]
ORDER, REPORT = "/v1/device/release-update", "/v1/device/release-update/report"
RUNNING, SKIPPED, RED = cli.EXIT_RUNNING, cli.EXIT_SKIPPED, cli.EXIT_NOT_DONE
BEFORE = "9" * 40
"""The release the runner ran before."""


class Rollout:
    """A merged release request whose rollout closed the device, still on the release before."""

    def __init__(self, checkpoints: Checkpoints, shell: Shell, key_of: Callable[..., Authenticator] = enroll) -> None:
        self.release, self.shell = Release.approved(checkpoints, key_of), shell
        self.checkpoints, self.desk, self.hub = checkpoints, self.release.desk, self.release.hub
        self.device = self.release.device
        self.release.merge()
        self.release.close(commit=BEFORE)

    def update(self, commit: str = COMMIT, device: str | None = None) -> tuple[int, str]:
        return self.shell("update", device or self.device.id, commit, self.release.request)

    def order(self, device: Actor | None = None) -> tuple[int, Any]:
        return error(self.checkpoints.client(device or self.device).get(ORDER))

    def report(self, state: str, reason: str | None = None, *, device: Actor | None = None, **more: Any) -> Any:
        body = {"request": self.release.request, "state": state, "reason": reason, "exit": None, "runner": None}
        return error(self.checkpoints.client(device or self.device).post(REPORT, json={**body, **more}))

    def runs(self, commit: str) -> None:
        self.desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", commit, self.device.id)

    def stored(self) -> list[Any]:
        return list(self.desk.rows("SELECT state, reason, exit_status, runner_sha FROM hub.release_update"))

    def events(self) -> list[tuple[str, str, str | None]]:
        """The audit rows of the update: who, what and why."""
        found = [(row[0], row[3]) for row in audit_rows(self.desk, approvals.AUDIT)]
        return [(who, item["event"], item["reason"]) for who, item in found if item["event"].startswith("update_")]


@pytest.fixture
def ordered(checkpoints: Checkpoints, shell: Shell) -> Rollout:
    made = Rollout(checkpoints, shell)
    code, line = made.update()
    assert (code, line) == (RUNNING, "The update is ordered; the device fetches it by itself.\n")
    return made


def test_the_device_gets_the_approved_text_and_the_approvals_as_they_were_signed(ordered: Rollout) -> None:
    status, body = ordered.order()
    assert status == 200, body
    [(text, signature)] = ordered.desk.rows(
        "SELECT r.text, a.signature FROM hub.release_request r JOIN hub.release_approval a ON a.release_id = r.id"
    )
    assert body["update"] == {
        "device_id": ordered.device.id,
        "request": hashlib.sha256(text.encode()).hexdigest(),
        "commit": COMMIT,
        "text": text,
        "signatures": [signature],
    }
    assert ordered.order(ordered.desk.scene.other_device) == (200, {"update": None})


def test_a_done_update_counts_once_the_runner_is_connected_with_the_release(ordered: Rollout) -> None:
    assert ordered.report("started") == (200, {})
    assert ordered.update() == (RUNNING, "The device installs the release.\n")
    assert ordered.order()[1]["update"] is not None  # the restarted runner still finds its order
    assert ordered.report("done", exit=0, runner=COMMIT) == (200, {})
    assert ordered.order() == (200, {"update": None})
    code, line = ordered.update()  # the hub still sees the runner of before
    assert code == RUNNING
    assert BEFORE[:12] in line
    ordered.runs(COMMIT)
    assert ordered.update() == (0, "The device installed the release and is connected.\n")
    device = "device"
    assert ordered.events() == [
        ("hub", "update_ordered", None),
        (device, "update_started", None),
        (device, "update_done", None),
    ]


def test_a_done_update_whose_runner_never_comes_back_fails(ordered: Rollout) -> None:
    ordered.report("done", exit=0, runner=COMMIT)
    ordered.hub.clock.advance(update.RETURN_MAX.total_seconds())
    ordered.desk.offline(ordered.device)
    code, line = ordered.update()
    assert code == RED
    assert line == "The device reported the update as done. The device is not connected to the hub.\n"


def test_a_device_that_came_back_may_be_away_for_a_moment(ordered: Rollout) -> None:
    """The rollout asks for the update again while the canary runs: a short loss of the connection is no failure."""
    ordered.report("done", exit=0, runner=COMMIT)
    ordered.runs(COMMIT)
    ordered.hub.clock.advance(2 * update.RETURN_MAX.total_seconds())
    ordered.desk.online(ordered.device)
    assert ordered.update()[0] == 0
    ordered.desk.offline(ordered.device)
    assert ordered.update() == (RUNNING, "The device is not connected to the hub.\n")
    ordered.hub.clock.advance(update.RETURN_MAX.total_seconds())
    assert ordered.update()[0] == RED


@pytest.mark.parametrize("said", [COMMIT, BEFORE, "d" * 40, None])
@pytest.mark.parametrize("connected", [BEFORE, "d" * 40])
def test_no_word_of_the_device_makes_another_runner_count(ordered: Rollout, said: str | None, connected: str) -> None:
    """The runner of before and one of an unrelated commit pass neither the update nor the canary, whatever the device
    reports about them; the ordered commit does."""
    release = ordered.release.create()
    release.settle()
    ordered.report("done", exit=0, runner=said)
    ordered.runs(connected)
    code, line = ordered.update()
    assert (code, connected[:12] in line) == (RUNNING, True)
    refused = release.bind()
    assert (refused.done, refused.running) == (False, False)
    assert refused.text == "The runner of the device does not run this release."
    ordered.runs(COMMIT)
    assert ordered.update()[0] == 0
    assert release.bind().running
    assert release.place() == ordered.device.id


@pytest.mark.parametrize("reason", sorted(set(update.SENTENCES) - {"not_started", "not_ended"}))
def test_every_refusal_of_the_device_is_visible_at_the_hub(ordered: Rollout, reason: str) -> None:
    assert ordered.report("failed", reason) == (200, {})
    code, line = ordered.update()
    assert code == RED
    assert line.startswith(update.SENTENCES[reason])
    assert line.endswith("Nothing was changed.\n") is (reason not in update.UNKNOWN)
    assert ordered.events()[-1] == ("device", "update_failed", reason)
    assert ordered.order() == (200, {"update": None})
    assert ordered.update() == (code, line)  # never ordered again for the same request


@pytest.mark.parametrize("code", sorted(update.AFTER))
def test_a_failed_installation_says_what_runs_now(ordered: Rollout, code: int) -> None:
    ordered.report("started")
    ordered.report("failed", "daemon_ready", exit=code)
    line = f"The update of the device failed (daemon_ready). {update.AFTER[code]}\n"
    assert ordered.update() == (RED, line)


def test_an_update_the_device_does_not_start_in_time_fails_and_is_served_no_more(ordered: Rollout) -> None:
    ordered.hub.clock.advance(update.START_MAX.total_seconds() - 1)
    ordered.desk.online(ordered.device)
    assert ordered.update() == (RUNNING, "The device did not start yet.\n")
    assert ordered.order() == (200, {"update": None})  # what the device could not start in time any more
    ordered.hub.clock.advance(1)
    assert ordered.update() == (RED, update.failure("not_started", None) + "\n")
    assert ordered.events()[-1] == ("hub", "update_failed", "not_started")
    assert ordered.report("started") == (200, {})  # too late: an ended update keeps its end
    assert ordered.stored() == [("failed", "not_started", None, None)]


def test_the_hub_names_an_update_until_the_device_could_not_start_it_in_time(ordered: Rollout) -> None:
    ordered.hub.clock.advance(update.SERVE_MAX.total_seconds() - 1)
    ordered.desk.online(ordered.device)
    assert ordered.order()[1]["update"] is not None
    ordered.hub.clock.advance(1)
    assert ordered.order() == (200, {"update": None})


def test_a_started_update_that_never_ends_fails(ordered: Rollout) -> None:
    ordered.report("started")
    ordered.hub.clock.advance(update.END_MAX.total_seconds() - 1)
    ordered.desk.online(ordered.device)
    assert ordered.update() == (RUNNING, "The device installs the release.\n")
    assert ordered.order()[1]["update"] is not None  # a started one stays the device's order
    ordered.hub.clock.advance(1)
    assert ordered.update() == (RED, update.SENTENCES["not_ended"] + "\n")  # nobody knows what runs there
    assert ordered.events()[-1] == ("hub", "update_failed", "not_ended")
    assert ordered.order() == (200, {"update": None})
    assert ordered.report("done", exit=0, runner=COMMIT) == (200, {})  # too late: an ended update keeps its end
    assert ordered.stored() == [("failed", "not_ended", None, None)]


@pytest.mark.parametrize("started", [False, True])
def test_a_report_after_the_time_limit_changes_nothing_when_the_command_did_not_ask(
    ordered: Rollout, started: bool
) -> None:
    limit, reason = (update.END_MAX, "not_ended") if started else (update.START_MAX, "not_started")
    if started:
        ordered.report("started")
    ordered.hub.clock.advance(limit.total_seconds())
    ordered.desk.online(ordered.device)
    assert ordered.report("done", exit=0, runner=COMMIT) == (200, {})
    assert ordered.stored() == [("failed", reason, None, None)]
    assert ordered.events()[-1] == ("hub", "update_failed", reason)
    assert ordered.update()[0] == RED


def test_a_repeated_start_after_the_time_limit_ends_the_update(ordered: Rollout) -> None:
    """A runner that started again says `started` once more: the overdue update does not stay the device's order."""
    ordered.report("started")
    ordered.hub.clock.advance(update.END_MAX.total_seconds())
    ordered.desk.online(ordered.device)
    assert ordered.report("started") == (200, {})
    assert ordered.stored() == [("failed", "not_ended", None, None)]
    assert ordered.order() == (200, {"update": None})


@pytest.mark.parametrize("reason", ["not_started", "not_ended"])
def test_the_audit_names_the_device_for_what_the_device_said(ordered: Rollout, reason: str) -> None:
    ordered.report("failed", reason)
    assert ordered.events()[-1] == ("device", "update_failed", reason)


def test_a_repeated_report_and_one_after_the_end_change_nothing(ordered: Rollout) -> None:
    for _ in range(2):
        assert ordered.report("started") == (200, {})
    assert ordered.report("failed", "signature_invalid") == (200, {})
    assert ordered.report("started") == (200, {})
    assert ordered.report("done", exit=0, runner=COMMIT) == (200, {})
    assert ordered.stored() == [("failed", "signature_invalid", None, None)]
    assert [event for _who, event, _reason in ordered.events()] == ["update_ordered", "update_started", "update_failed"]


def test_only_the_device_of_the_update_reports_it(ordered: Rollout) -> None:
    assert ordered.report("started", device=ordered.desk.scene.other_device)[0] == 404
    assert ordered.report("started", request="0" * 64)[0] == 404
    assert ordered.stored() == [("ordered", None, None, None)]


def test_a_device_of_an_organization_has_no_part_in_it(checkpoints: Checkpoints, shell: Shell) -> None:
    made = Rollout(checkpoints, shell)
    made.desk.execute("UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s", made.desk.org, made.device.id)
    assert made.update() == (RED, rollout.FOREIGN.text + "\n")
    assert made.order()[0] == 403
    assert made.report("started")[0] == 403
    assert made.stored() == []


def _other_commit(made: Rollout) -> tuple[int, str]:
    return made.update("d" * 40)


def _open_device(made: Rollout) -> tuple[int, str]:
    return made.update(device=made.desk.scene.other_device.id)


@pytest.mark.parametrize(
    ("call", "text"),
    [
        (_other_commit, "The merge of this release request did not make this commit."),
        (_open_device, "This release request did not close the device."),
    ],
)
def test_nothing_is_ordered_for_another_commit_or_a_device_the_request_did_not_close(
    checkpoints: Checkpoints, shell: Shell, call: Callable[[Rollout], tuple[int, str]], text: str
) -> None:
    made = Rollout(checkpoints, shell)
    assert call(made) == (RED, text + "\n")
    assert made.stored() == []


def test_nothing_is_ordered_before_the_merge(checkpoints: Checkpoints, shell: Shell) -> None:
    release = Release.approved(checkpoints)
    release.close(commit=BEFORE)
    code, line = shell("update", release.device.id, COMMIT, release.request)
    assert (code, line) == (RED, "The merge of this release request did not make this commit.\n")


def _by_a_person(made: Rollout) -> None:
    made.desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_paused_release = NULL"
        " WHERE id = %s",
        made.hub.clock(),
        made.desk.scene.writer.id,
        made.device.id,
    )


def test_a_device_a_person_closed_is_left_as_it_is(checkpoints: Checkpoints, shell: Shell) -> None:
    made = Rollout(checkpoints, shell)
    _by_a_person(made)
    assert made.update() == (SKIPPED, update.TAKEN.text + "\n")
    assert made.stored() == []


def test_a_device_a_person_takes_over_gets_the_order_no_more(ordered: Rollout) -> None:
    _by_a_person(ordered)
    assert ordered.order() == (200, {"update": None})
    assert ordered.update() == (SKIPPED, update.TAKEN.text + "\n")


def test_a_withdrawn_passkey_leaves_the_order_without_its_approval(ordered: Rollout) -> None:
    """The device then refuses the order (`signature_missing`): the hub hides nothing and decides nothing for it."""
    ordered.desk.execute("UPDATE hub.approval_passkey SET retired_at = %s", ordered.hub.clock())
    assert ordered.order()[1]["update"]["signatures"] == []


def test_the_device_gets_the_approval_of_a_sign_in_passkey_until_it_is_removed(
    checkpoints: Checkpoints, shell: Shell
) -> None:
    """Section 2 as amended on 2026-12-26: the order carries it like the approval of a dedicated passkey."""
    made = Rollout(checkpoints, shell, sign_in_key)
    assert made.update()[0] == RUNNING
    [(signature,)] = made.desk.rows("SELECT signature FROM hub.release_approval")
    assert made.desk.rows("SELECT count(*) FROM hub.approval_passkey") == [(0,)]
    assert made.order()[1]["update"]["signatures"] == [signature]
    made.desk.execute(
        "UPDATE hub.passkey SET removed_at = %s WHERE credential_id = (SELECT credential_id FROM hub.release_approval)",
        made.hub.clock(),
    )
    assert made.order()[1]["update"]["signatures"] == []


def test_no_report_waits_for_the_audit_lock(ordered: Rollout) -> None:
    """ADR-1191: while another transaction holds the lock the row waits for its place; the report answers at once."""
    pool = ordered.hub.pool
    with ThreadPoolExecutor(max_workers=1) as worker, pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert worker.submit(ordered.report, "started").result(timeout=10) == (200, {})
        assert worker.submit(ordered.report, "started").result(timeout=10) == (200, {})
        assert worker.submit(ordered.report, "failed", "fetch_failed").result(timeout=10) == (200, {})
    assert ordered.stored() == [("failed", "fetch_failed", None, None)]
    readwait.chain_all(pool)
    assert [event for _who, event, _reason in ordered.events()] == ["update_ordered", "update_started", "update_failed"]


def test_the_command_waits_for_no_audit_lock(checkpoints: Checkpoints, shell: Shell) -> None:
    made = Rollout(checkpoints, shell)
    with made.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        with made.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '5s'")
            now, online = made.hub.clock(), made.hub.config.device_online_seconds
            found = update.run(connection, UUID(made.device.id), COMMIT, made.release.request, now=now, online=online)
    assert found.running
