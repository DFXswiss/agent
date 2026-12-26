"""U-HUB-release (ADR-1821 section 6): the hub voids a collecting release request in the background as soon as it
observes that its facts moved - another head of `staging`, another commit of `main`, another merge tree, a closed pull
request - or that it expired (`release.stale.sweep`, run by the job `release.facts`).

The void is persisted with its reason, recorded once as `pr.release_approval {event: void}` of the hub without
touching earlier audit rows, shown by `GET .../release-approvals` without any further submission, and terminal: the
request never collects again, also when the branch returns to the old value, and a further approval of its text is
refused without a second count. A missing observation (no merge computed) voids nothing.

Red on the old state: the request stayed `open` with one approval until somebody submitted another approval."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.deploy import sshsig
from agent_hub.merging import requests
from agent_hub.release import approvals, gate, jobs, stale, trust
from agent_hub.release import facts as facts_module
from agent_hub.release import text as text_module
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import grant, repo_id
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    TREE,
    Authenticator,
    Device,
    allow,
    allowed_signers_line,
    approve,
    configure_mailbox,
    enroll,
    facts,
    fingerprint_of,
    path,
    release_pull,
    release_text,
    scene_release,
    withdraw,
)
from tests.platform.hub.release.test_release_facts import Tokens, answer, reader
from tests.platform.hub.tasks.support import audit_rows

pytestmark = pytest.mark.usefixtures("two_keys")

OTHER = "1" * 40


def _collecting(checkpoints: Checkpoints, *, hours: int = 12) -> tuple[Any, Device, Authenticator, str]:
    """A request with one counting approval: open, 1 of 2."""
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    _desk, device = configure_mailbox(checkpoints)
    first = enroll(checkpoints, writer.id)
    release = release_text(checkpoints.outbox.hub.clock(), hours=hours)
    status, one = approve(checkpoints, writer, device, first, release)
    assert status == 200, one
    assert (one["count"], one["state"]) == (1, "open")
    return writer, device, first, release


def _listed(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    status, body = error(
        checkpoints.scene.reader.browser.get(path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER})
    )
    assert status == 200, body
    return list(body["requests"])


def _sweep(checkpoints: Checkpoints) -> list[Any]:
    hub = checkpoints.outbox.hub
    return stale.sweep(hub.pool, hub.clock)


def _new_head(checkpoints: Checkpoints) -> None:
    """A new head of `staging`: the reader's row and the kept facts both observe it."""
    release_pull(checkpoints, head=OTHER)
    facts(checkpoints, head=OTHER)


def _events(checkpoints: Checkpoints) -> list[tuple[str, str, Any]]:
    rows = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    return [(row[3]["event"], row[3]["state"], row[3]["reason"]) for row in rows]


@pytest.mark.parametrize(
    ("move", "reason"),
    [
        pytest.param(_new_head, "stale_head", id="head"),
        pytest.param(lambda c: facts(c, main=OTHER), "stale_base", id="base"),
        pytest.param(lambda c: facts(c, tree=OTHER), "stale_tree", id="tree"),
        pytest.param(lambda c: facts(c, parents=(OTHER, HEAD)), "stale_tree", id="parents"),
        pytest.param(lambda c: release_pull(c, state="closed"), "not_open", id="closed"),
    ],
)
def test_an_observed_change_voids_the_collecting_request(checkpoints: Checkpoints, move: Any, reason: str) -> None:
    _collecting(checkpoints)
    before = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    move(checkpoints)
    assert len(_sweep(checkpoints)) == 1
    [shown] = _listed(checkpoints)
    # its approval is kept and shown, and counts no more; the audit row keeps the count at the void
    assert (shown["state"], shown["reason"], shown["count"], len(shown["approvals"])) == ("void", reason, 0, 1)
    after = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    assert after[: len(before)] == before  # earlier rows untouched
    [void] = after[len(before) :]
    assert void[3] == {"event": "void", "pull": NUMBER, "state": "void", "reason": reason, "count": 1}
    # recorded once: a second pass finds nothing open
    assert _sweep(checkpoints) == []
    assert len(audit_rows(checkpoints.outbox.desk, approvals.AUDIT)) == len(after)


def test_the_expiry_voids_the_collecting_request(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints, hours=1)
    assert _sweep(checkpoints) == []  # still valid
    checkpoints.outbox.hub.clock.advance(3600)
    assert len(_sweep(checkpoints)) == 1
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "expired")


def test_a_void_request_never_collects_again_also_when_the_value_returns(checkpoints: Checkpoints) -> None:
    writer, device, _first, release = _collecting(checkpoints)
    release_pull(checkpoints, head=OTHER)
    facts(checkpoints, head=OTHER)
    assert len(_sweep(checkpoints)) == 1
    # the branch returns to the old head, base and tree
    release_pull(checkpoints, head=HEAD)
    facts(checkpoints, head=HEAD, main=BASE, tree=TREE)
    assert _sweep(checkpoints) == []
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "stale_head")
    # a second key on the old text is refused and counts nothing
    second = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, second, release)
    assert (status, refused["error"], refused["detail"]["reason"]) == (409, "conflict", "request_void")
    stored = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval")
    assert stored == [(1,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    # the device's next proposal, a second later, is a new text with a new nonce: a new request, the old one stays void
    # (a later creation time: two requests of the same millisecond would list in the random order of their IDs)
    checkpoints.outbox.hub.clock.advance(1)
    fresh = release_text(checkpoints.outbox.hub.clock())
    status, made = approve(checkpoints, writer, device, second, fresh)
    assert status == 200, made
    assert (made["state"], made["count"]) == ("open", 1)
    states = [(item["state"], item["reason"]) for item in _listed(checkpoints)]
    assert states == [("open", None), ("void", "stale_head")]


def test_a_missing_observation_voids_nothing(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints)
    facts(checkpoints, parents=None)  # GitHub computes no merge right now
    assert _sweep(checkpoints) == []
    [shown] = _listed(checkpoints)
    assert shown["state"] == "open"


def test_the_job_runs_the_sweep_also_without_a_token_provider(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints, hours=1)
    checkpoints.outbox.hub.clock.advance(3600)
    context = checkpoints.outbox.hub.app.state.hub
    assert jobs.collect(context) == 0  # no provider in the test hub: nothing read
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "expired")
    assert _events(checkpoints)[-1] == ("void", "void", "expired")


def test_the_approval_route_voids_a_moved_request_itself_before_any_sweep(checkpoints: Checkpoints) -> None:
    """Defence in depth: the approval route voids and refuses a moved request itself, before any sweep."""
    writer, device, _first, release = _collecting(checkpoints)
    facts(checkpoints, main=OTHER)
    second = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, second, release)
    assert (status, refused["detail"]["reason"]) == (409, "stale_base")
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "stale_base")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]
    assert _sweep(checkpoints) == []
    assert [event for event, _state, _reason in _events(checkpoints)] == ["approved", "void"]


def test_the_sweep_skips_requests_of_another_state(checkpoints: Checkpoints) -> None:
    """Only `open` rows change: an ordered or void request keeps its state whatever the facts say."""
    writer, device, _first, release = _collecting(checkpoints)
    second = enroll(checkpoints, writer.id)
    status, two = approve(checkpoints, writer, device, second, release)
    assert (status, two["state"]) == (200, "ordered")
    facts(checkpoints, head=OTHER)
    assert _sweep(checkpoints) == []
    [shown] = _listed(checkpoints)
    assert shown["state"] == "ordered"


# --- what the hub observed and that was reverted before the next pass (Review 1 of 2e71cdb8) ---


def _recorded(checkpoints: Checkpoints, kind: str, old: str | None = None, new: str | None = None) -> None:
    """A change the reader recorded for the release pull request (`hub.core_pull_change`), one second later."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    hub.clock.advance(1)
    desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'read')",
        uuid7(),
        desk.org,
        repo_id(checkpoints),
        NUMBER,
        hub.clock(),
        kind,
        old,
        new,
    )


def _head_and_back(checkpoints: Checkpoints) -> None:
    """The reader saw the head move H -> X and back X -> H; its row and the kept facts show H again."""
    _recorded(checkpoints, "head", HEAD, OTHER)
    _recorded(checkpoints, "head", OTHER, HEAD)


def _closed_and_reopened(checkpoints: Checkpoints) -> None:
    _recorded(checkpoints, "closed", "open", "closed")
    _recorded(checkpoints, "reopened", "closed", "open")


@pytest.mark.parametrize(
    ("revert", "reason"),
    [
        pytest.param(_head_and_back, "stale_head", id="head-and-back"),
        pytest.param(_closed_and_reopened, "not_open", id="closed-and-reopened"),
    ],
)
def test_a_reverted_change_the_reader_recorded_voids_the_request(
    checkpoints: Checkpoints, revert: Any, reason: str
) -> None:
    _collecting(checkpoints)
    revert(checkpoints)
    assert len(_sweep(checkpoints)) == 1
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", reason)


def _read(checkpoints: Checkpoints, *, main: str = BASE, tree: str = TREE) -> int:
    """One pass of the facts job's read (`facts.read_facts` with `stale.sweep_pull`, as the job runs it) against an
    answer of GitHub with these values."""
    hub = checkpoints.outbox.hub
    tokens = Tokens(str(checkpoints.outbox.desk.org))
    body = answer(merge={"oid": "c" * 40, "tree": {"oid": tree}, "parents": {"nodes": [{"oid": BASE}, {"oid": HEAD}]}})
    body["data"]["repository"]["ref"]["target"]["oid"] = main
    return facts_module.read_facts(
        hub.pool, hub.clock, tokens, reader=reader(tokens, body), after_keep=stale.sweep_pull
    )


@pytest.mark.parametrize(
    ("moved", "reason"),
    [
        pytest.param({"main": OTHER}, "stale_base", id="base-and-back"),
        pytest.param({"tree": OTHER}, "stale_tree", id="tree-and-back"),
    ],
)
def test_a_base_or_tree_the_facts_job_kept_voids_in_the_same_commit(
    checkpoints: Checkpoints, moved: dict[str, str], reason: str
) -> None:
    """The facts job voids in the transaction that keeps the moved value: the value back on the next read changes
    nothing, and no sweep is needed in between."""
    _collecting(checkpoints)
    assert _read(checkpoints, **moved) == 1
    assert _read(checkpoints) == 1  # back to the request's values
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", reason)
    assert [event for event, _state, _reason in _events(checkpoints)] == ["approved", "void"]


def test_a_second_approval_right_after_a_revert_is_refused_and_not_counted(checkpoints: Checkpoints) -> None:
    writer, device, _first, release = _collecting(checkpoints)
    _head_and_back(checkpoints)
    second = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, second, release)
    assert (status, refused["detail"]["reason"]) == (409, "stale_head")
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"], shown["count"]) == ("void", "stale_head", 0)
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_change_while_the_switch_is_off_voids_once_the_job_runs(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints)
    context = checkpoints.outbox.hub.app.state.hub
    off = SimpleNamespace(
        config=SimpleNamespace(features=SimpleNamespace(enabled=lambda _name: False)),
        pool=context.pool,
        clock=context.clock,
    )
    _head_and_back(checkpoints)
    assert jobs.collect(off) == 0  # reads nothing while the switch is off, but voids what the reader recorded
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "stale_head")
    assert jobs.collect(context) == 0  # on again: nothing left to void, the request stays void
    assert [event for event, _state, _reason in _events(checkpoints)] == ["approved", "void"]


def test_the_executor_refuses_a_change_recorded_after_the_order(checkpoints: Checkpoints) -> None:
    """The executor's check applies the same history: a head the reader recorded after the order, now back, is
    `release_stale` right before the write."""
    writer, device, _first, release = _collecting(checkpoints)
    second = enroll(checkpoints, writer.id)
    status, two = approve(checkpoints, writer, device, second, release)
    assert (status, two["state"]) == (200, "ordered")
    _head_and_back(checkpoints)
    assert _check_merge(checkpoints) == "release_stale"


# --- device first: no approval counts before its sealed signature is in the device's mailbox ---


def test_an_approval_without_its_delivered_signature_entry_is_refused(checkpoints: Checkpoints) -> None:
    writer, device, _first, release = _collecting(checkpoints)
    second = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, second, release, deliver=False)
    assert (status, refused["detail"]["reason"]) == (409, "signature_undelivered")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    # once the browser put the entry into the mailbox, the same approval orders the merge
    status, two = approve(checkpoints, writer, device, second, release)
    assert (status, two["state"], two["count"]) == (200, "ordered", 2)


def test_a_first_approval_without_its_entry_stores_no_request(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    _desk, device = configure_mailbox(checkpoints)
    first = enroll(checkpoints, writer.id)
    release = release_text(checkpoints.outbox.hub.clock())
    status, refused = approve(checkpoints, writer, device, first, release, deliver=False)
    assert (status, refused["detail"]["reason"]) == (409, "signature_undelivered")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_request") == [(0,)]


def test_the_executor_counts_only_approvals_with_their_delivered_entries(checkpoints: Checkpoints) -> None:
    """Defence in depth before the write: an ordered request whose stored approvals have no signature entry of the
    request in the device's mailbox is `release_unapproved`."""
    writer, device, _first, release = _collecting(checkpoints)
    second = enroll(checkpoints, writer.id)
    assert approve(checkpoints, writer, device, second, release)[1]["state"] == "ordered"
    assert _check_merge(checkpoints) is None
    # the mailbox holds the entries of this request only: under another request ID none of them is delivered
    checkpoints.outbox.desk.execute("UPDATE hub.release_request SET request_id = %s", "0" * 64)
    assert _check_merge(checkpoints) == "release_unapproved"


def _entry(checkpoints: Checkpoints, device: Device, request_id: str, key: Authenticator, by: str) -> None:
    """A sealed signature entry of `key` over the request `request_id` in the device's mailbox, stored by `by`."""
    device.seq += 1
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint, by_user, entry,"
        " received_at) VALUES (%s, %s, %s, %s, %s, 'signature', %s, %s, %s, '{}', now())",
        device.target,
        device.seq,
        uuid7(),
        desk.org,
        device.wg,
        request_id,
        fingerprint_of(key),
        by,
    )


def test_only_the_approving_persons_own_delivered_entry_counts(checkpoints: Checkpoints) -> None:
    """Delivery is bound to the approving person: an entry with the right key and request that another member of the
    workgroup stored never counts - the approval route refuses `signature_undelivered` and stores nothing, and the
    executor refuses `release_unapproved` - while the approver's own entry counts on both paths."""
    writer, device, first, release = _collecting(checkpoints)
    other = checkpoints.scene.admin.id  # another member of the workgroup, signed in on their own
    second = enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    _entry(checkpoints, device, text_module.request_id(release), second, other)
    status, refused = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, deliver=False)
    assert (status, refused["detail"]) == (409, {"reason": "signature_undelivered"})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    # the approver's own entry: the same approval orders the merge
    status, two = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed)
    assert (status, two["state"], two["count"]) == (200, "ordered", 2)
    assert _check_merge(checkpoints) is None
    # the executor: under another request ID the mailbox holds only the other member's entries of both keys
    moved = "0" * 64
    for key in (first, second):
        _entry(checkpoints, device, moved, key, other)
    checkpoints.outbox.desk.execute("UPDATE hub.release_request SET request_id = %s", moved)
    assert _check_merge(checkpoints) == "release_unapproved"
    # one of them also from the approver: still one short; both from the approver: counted again
    _entry(checkpoints, device, moved, first, writer.id)
    assert _check_merge(checkpoints) == "release_unapproved"
    _entry(checkpoints, device, moved, second, writer.id)
    assert _check_merge(checkpoints) is None


# --- a void request never counts again, whatever the allowlist says later ---


def _shown(checkpoints: Checkpoints) -> tuple[str, Any, int, int]:
    [shown] = _listed(checkpoints)
    return shown["state"], shown["reason"], shown["count"], len(shown["approvals"])


def test_a_void_request_never_counts_again_whatever_the_allowlist_says_later(
    checkpoints: Checkpoints, tmp_path: Path
) -> None:
    """The case #1829's browser regression found: a request voided `not_open` at count 1 showed count 2 once a withdrawn
    key was allowlisted again. Its approvals never count again (ADR-1821 section 6): `GET` shows count 0, also after
    the withdrawn key returns, another key is added and the trust is reloaded from its files; nothing is ordered, no
    further approval counts, and its audit rows - the void row with the count at the void - never change."""
    writer, device, first, release = _collecting(checkpoints)
    withdraw(first)  # the first key stops counting: the request is open at 0 of 2
    assert _shown(checkpoints) == ("open", "key_not_allowlisted", 0, 1)
    second = enroll(checkpoints, writer.id)
    second_signature = second.approve(release)
    status, one = approve(checkpoints, writer, device, second, release, signature=second_signature)
    assert (status, one["state"], one["count"]) == (200, "open", 1)
    release_pull(checkpoints, state="closed")
    assert len(_sweep(checkpoints)) == 1
    assert _shown(checkpoints) == ("void", "not_open", 0, 2)
    audit = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    voided = {"event": "void", "pull": NUMBER, "state": "void", "reason": "not_open", "count": 1}
    assert audit[-1][3] == voided  # the count at the void, kept as it was
    allow(first)  # the withdrawn key is allowlisted again
    assert _shown(checkpoints) == ("void", "not_open", 0, 2)
    third = enroll(checkpoints, writer.id)  # another key is added
    assert _shown(checkpoints) == ("void", "not_open", 0, 2)
    # the trust reloaded from its files with all three keys
    raw = ed25519_public_raw(device.key)
    directory = tmp_path / "trust"
    directory.mkdir(mode=0o755)
    files = {
        trust.ALLOWED_SIGNERS: "".join(allowed_signers_line(key) + "\n" for key in (first, second, third)),
        trust.DEVICE_KEY: sshsig.ed25519_key_line(raw) + "\n",
        trust.TARGET: f"{device.target}\n",
    }
    for name, text in files.items():
        (directory / name).write_text(text, encoding="ascii")
        os.chmod(directory / name, 0o644)
    os.chmod(directory, 0o755)
    assert trust.reload(directory, checkpoints.outbox.hub.config.public.rp_id, owner=os.getuid()) is None
    assert all(gate.allowlisted(fingerprint_of(key)) for key in (first, second, third))
    assert _shown(checkpoints) == ("void", "not_open", 0, 2)
    # the pull request open again: still no gesture counts on the void request, and its retry answers it void at 0
    release_pull(checkpoints)
    for key in (first, third):
        status, refused = approve(checkpoints, writer, device, key, release)
        assert (status, refused["detail"]) == (409, {"reason": "request_void"}), refused
    status, retried = approve(checkpoints, writer, device, second, release, signature=second_signature)
    assert (status, retried["state"], retried["count"], retried["merge_request"]) == (200, "void", 0, None)
    assert _shown(checkpoints) == ("void", "not_open", 0, 2)
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(2,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    assert audit_rows(checkpoints.outbox.desk, approvals.AUDIT) == audit  # no order, no row changed or added
    assert [row[3]["event"] for row in audit] == ["approved", "approved", "void"]


def _check_merge(checkpoints: Checkpoints) -> str | None:
    hub = checkpoints.outbox.hub
    gate.relying(hub.config)
    with hub.pool.connection() as connection:
        [row] = connection.execute(
            f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE origin = 'release' AND state = 'queued'"
        ).fetchall()
        return gate.check_merge(connection, row, hub.clock())
