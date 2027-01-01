"""Review 2 of #4452: one test per finding, each on the hub's real entry points - the release approval endpoint, the
cancel endpoint, a pass of the merge executor and the settlement of the person's acts. Each was red at the head the
review judged; findings 2 and 3 are also driven through every order of their events in `test_uncertain_table.py`.

1. The same approval gesture in another encoding - another line wrapping, a needless leading zero of an integer, the
   other valid ECDSA value `n - s` - ordered a merge again as if the person had approved anew.
2. The facts proved the merge before the waiting request was settled, and the rollout of that merge inserted a second
   record: the waiting request ended `merged` as well.
3. (Part C of the table test) a cancel ended a request whose lease was taken back after a crash at once.
4. The reader kept the pull request merged at the pinned head while the mirror named another head: the settlement
   recorded that head's merge commit for the request, and so did the rollout of the merge.
5. A cancel before the write and the executor's report `act_stale` after it: the person's next own order ended the
   cancelled request `refused` instead of `cancelled` with `superseded`.
6. The model of the table test took deadlines and reasons from the code under test.

The follow-up of #4452 added one test per point of a further analysis, each red at cd337be1:

1. The settlement committed the proven merge while the rollout of that merge decided, between its unlocked read and
   its insert: the rollout wrote a second `merged` record.
2. A cancel came while the worker ran, the worker stopped, and its lease was taken back: without a writer the request
   waited for ever, with a writer whose read failed it ended `cancelled` at once without looking at the proof; a
   request whose lease was taken back without a cancel stayed open with the proof and without a writer.
3. A second valid release text for the same pull request and head: its rollout took the waiting request of the first
   text as its own record, and the approval failed with the database's unique violation.
4. The migration stopped on a stored signature it could not read.
5. An approval the previous hub code wrote during a rolling start got no gesture, so the same gesture in another
   encoding counted again.

Two more tests of points 1 and 2: the settlement while the rollout holds the waiting request (it skips it and waits for
nothing), and a cancel while the read of a retry runs (red at eadee6f5: it went back `read_failed` with its mark).

A second analysis of the follow-up added one test per point, each red at 39aeacad (point 1 and the approval's side of
point 3 are driven through every live state in Part E of `test_uncertain_table.py`):

2. The rollout held the global audit lock from its first audit row and then waited for the row of the waiting request,
   which a settlement held while it waited for the audit lock: a deadlock.
3. The page named `request_ordered` for ever once a text rolled a merge out, also after that text expired.
4. A cancel during a retry whose writer answered `scope_unknown`: the request went back and never ended.

Review 1 of #4464 added one test per branch in which the approval's device request ends an older one - expired, or the
unwritten one it replaces -, each red at 44f624b1 with the same deadlock as point 2, and a guard that no way of
approving holds the audit lock when its order reaches the rows of merge requests.

The follow-up of #4464 added three tests, each red at c250e541: one valid approval allows exactly one rollout, whatever
text asks - a third text was ordered beside a valid text that referred to the merge -, the database refuses the same
write of the previous hub code, and it refuses the second record of a merge that a rollout of that code inserts.

Review 2 of #4614 added one test, red at 6557536f: where an older hub left two records of one merge, a valid text of
the newer record holds a new rollout, in the approval and in the database, as it holds on the page.

The follow-up of #4614 and #4730 added two tests, each red on develop: a running request of the head refuses the
rollout `duplicate` also where an older `merged` record of that head exists (point 1), and an offer kept as
`request_ordered` while the job `personacts.offers` stood still turns once it runs again (point 2). It also made the
tests of the trigger exact at the instant a text expires, added one of a text whose merge request is kept or moved, and
seeds the unread signatures as real stored approvals (point 4).

The follow-up of #4837 added three tests, each red on develop: a cancel after the second check ends a request whose
send the check right before it stops, and one after the look ends a request the merge queue gave back, instead of
putting it back with its mark for ever (point 1); and an offer kept as `facts_missing` turns once the mirror names the
merge, also after the job's two days (point 7). Review 1 of #4907 added one, red at ed2f0f92: a merge the facts prove
before a cancel stops a retry ends it `merged`.

The follow-up of #4907 added three tests, each red without its repair: a cancel the second check of a retry sees waits
for the late merge of the first write (point 1), a cancel while the first write's writer cannot begin ends the request
(point 2), and a cancel while a release leaves the merge queue for its missing facts ends it instead of letting it wait
(point 6).

The follow-up of #4790 added the ends that wake the coordinator's step after their commit (ADR-3487 point 5): each end
of the settlement and of a request that gives way to an approval, and none of a transaction that is rolled back."""

from __future__ import annotations

import ast
import base64
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.audit import chain
from agent_hub.automerge import rulesrelease
from agent_hub.coordinator import noted
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import P256_ORDER
from agent_hub.db.pool import transaction
from agent_hub.deploy import sshsig
from agent_hub.merging import executor, policy, requests
from agent_hub.merging.github_writer import SCOPE_UNKNOWN, WriterError
from agent_hub.merging.policy import Pinned, ProofLost, Written
from agent_hub.personacts import offers, settle
from agent_hub.release import approvals, gate
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import Engine, Writer, merged_in_facts, repo_id, requests_path
from tests.platform.hub.merging.test_executor_workflows import DUE_AGAIN, Counted, crashed, later, queued, run, state
from tests.platform.hub.merging.test_uncertain_table import (
    CONFIRM_SECONDS,
    UNCONFIRMED,
    Taken,
    _first_order,
    _rows,
    _stopped,
)
from tests.platform.hub.personacts.support import mirrored, reason, right, settled_meanwhile
from tests.platform.hub.personacts.test_release_own import AGENT, MERGED, OTHER, Release
from tests.platform.hub.release.support import HEAD, NUMBER, release_pull, release_text
from tests.platform.hub.release.test_release_review import Release as Reviewed
from tests.platform.hub.release.test_release_review import _unseen

Connection = psycopg.Connection[Any]
MIGRATION = Path(__file__).parents[4] / "src/agent_hub/db/migrations/20261230080000_release_gesture.sql"


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _mpint(value: int, *, pad: bool = False) -> bytes:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return _string(b"\x00" + value.to_bytes(32, "big") if pad else (b"\x00" + raw if raw[0] & 0x80 else raw))


def encoded(armored: str, how: str) -> str:
    """The same signature in another encoding the hub's parse and verification accept: `wrap` other line breaks,
    `pad` a needless leading zero of `r`, `flip` the other valid ECDSA value `n - s`."""
    blob = sshsig.blob_of_armored(armored)
    if how == "wrap":
        text = base64.b64encode(blob).decode("ascii")
        body = "\n".join(text[start : start + 64] for start in range(0, len(text), 64))
        return f"{sshsig.ARMOR_BEGIN}\n{body}\n{sshsig.ARMOR_END}\n"
    sig = sshsig.parse(blob)
    inner = sshsig.parse_webauthn(sig.signature)
    s = P256_ORDER - inner.s if how == "flip" else inner.s
    rs = _mpint(inner.r, pad=how == "pad") + _mpint(s)
    parts = [
        _string(sshsig.WEBAUTHN_SK),
        _string(rs),
        bytes([inner.flags]),
        inner.counter,
        _string(inner.origin),
        _string(inner.client_data),
        _string(inner.extensions),
    ]
    head = [sshsig.MAGIC, struct.pack(">I", sshsig.VERSION), _string(sig.public_key), _string(sig.namespace.encode())]
    return sshsig.armor(b"".join([*head, _string(b""), _string(sig.hash_alg.encode()), _string(b"".join(parts))]))


def _signature(release: Release) -> str:
    """A new gesture of the person's key over the text whose `r` has its highest bit clear, so a leading zero is
    needless and `pad` gives another text."""
    while True:
        found = release.key.approve(release.text)
        if not sshsig.parse_webauthn(sshsig.parse(sshsig.blob_of_armored(found)).signature).r >> 255:
            return found


def _refused_order(release: Release, signature: str) -> tuple[str, str]:
    """The person's own order with `signature`, its act refused by GitHub (it gives way); its request and device
    request."""
    before = set(_rows(release))
    envelope = release.sealed()
    status, body = release.approve(*release.own()["conditions"], sealed=envelope, signature=signature)
    assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
    [mine] = set(_rows(release)) - before
    device = str(envelope["header"]["id"])
    assert release.may(device)[1]["state"] == "write"
    release.answer(device, "act_refused")
    return mine, device


@pytest.mark.parametrize("how", ["wrap", "pad", "flip"])
def test_an_approval_in_another_encoding_orders_nothing_again(checkpoints: Checkpoints, how: str) -> None:
    """Finding 1: the request of the person's own order only waits for the facts after GitHub refused its write, so the
    person may order again - with a new gesture. The gesture of the first order in another encoding verifies, but it is
    the same gesture: refused `key_used`, nothing written. A new gesture still orders. Red before: it ordered."""
    release = Release(checkpoints)
    _stopped(release)
    used = _signature(release)
    _refused_order(release, used)
    again = encoded(used, how)
    assert again != used
    before = (_rows(release), release.rows("release_approval"), release.rows("release_approval_again"))
    answer = release.approve(*release.own()["conditions"], sealed=release.sealed(), signature=again)
    assert reason(answer) == (409, "conflict", "key_used")
    assert (_rows(release), release.rows("release_approval"), release.rows("release_approval_again")) == before
    status, body = release.approve(
        *release.own()["conditions"], sealed=release.sealed(), signature=release.key.approve(release.text)
    )
    assert (status, body["merge_request"]["state"]) == (200, "queued"), body


def test_the_migration_reads_the_gesture_the_hub_reads(checkpoints: Checkpoints, owner: Connection) -> None:
    """Finding 1, the stored approvals: the database's parse of a stored signature (`hub.release_gesture_r`, the
    gestures of the approvals before the migration and of those the previous hub code writes) gives the `r` the hub
    keeps for it, in every encoding, and NULL for a text it cannot read."""
    release = Release(checkpoints)
    _stopped(release)
    used = _signature(release)
    _refused_order(release, used)
    [(kept,)] = release.desk.rows("SELECT gesture FROM hub.release_gesture")
    for how in ("same", "wrap", "pad", "flip"):
        text = used if how == "same" else encoded(used, how)
        row = owner.execute("SELECT hub.release_gesture_r(%s)", (text,)).fetchone()
        assert row is not None
        assert bytes(row[0]) == bytes(kept), how
    blob = sshsig.blob_of_armored(used)
    for broken in ("s", "not base64 !", sshsig.armor(blob[:20]), sshsig.armor(b"SSHSIG"), used.replace("SSH", "XYZ")):
        assert owner.execute("SELECT hub.release_gesture_r(%s)", (broken,)).fetchone() == (None,), broken


def test_a_rollout_after_the_proof_and_before_the_settlement_records_the_merge_once(checkpoints: Checkpoints) -> None:
    """Finding 2: GitHub refused the person's write, the facts then prove the merge, and before the settlement runs the
    person approves the rollout of that merge. The waiting request is the merge's one record: it ends `merged` with the
    commit, and no second request is inserted, also after the settlement. Red before: two `merged` records."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["merge_request"]["id"], body["merge_request"]["state"]) == (200, mine, "merged"), body
    release.settle()
    merged = release.desk.rows("SELECT id::text, head_sha, merge_sha FROM hub.merge_request WHERE state = 'merged'")
    assert merged == [(mine, HEAD, MERGED)]


def test_a_merge_the_mirror_names_for_another_head_is_never_recorded(checkpoints: Checkpoints) -> None:
    """Finding 4: GitHub refused the person's write; the reader keeps the pull request merged at the pinned head, but
    the mirror names a merge commit of another head. The settlement records no merge from that: the refusal ends the
    request `refused`. Red before: it ended `merged` with the other head's commit."""
    release = Release(checkpoints)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release_pull(checkpoints, state="merged", head=HEAD)
    mirrored(checkpoints, NUMBER, name=AGENT, head=OTHER, base="main", merge_sha=MERGED)
    # `mirrored` keeps the head of a row it updates: the mirror read the pull request before, at the pinned head
    release.desk.execute("UPDATE hub.gh_pull SET head_sha = %s WHERE number = %s AND merged", OTHER, NUMBER)
    assert release.desk.rows("SELECT head_sha FROM hub.gh_pull WHERE number = %s AND merged", NUMBER) == [(OTHER,)]
    release.settle()
    assert _rows(release)[mine] == ("refused", "act_refused", True, None)


def test_a_rollout_never_records_the_merge_the_mirror_names_for_another_head(checkpoints: Checkpoints) -> None:
    """Finding 4 on the rollout's path: the reader keeps the pull request merged at the head of the text, the mirror
    names a merge commit of another head. The rollout is refused `facts_missing` and records nothing. Red before: it
    recorded that head's merge commit for the release."""
    release = Release(checkpoints)
    _stopped(release)
    _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    release.desk.execute("UPDATE hub.gh_pull SET head_sha = %s WHERE number = %s AND merged", OTHER, NUMBER)
    before = _rows(release)
    answer = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert reason(answer) == (409, "conflict", "facts_missing")
    assert _rows(release) == before


def test_a_cancel_before_the_write_ends_superseded_whatever_the_executor_reports(checkpoints: Checkpoints) -> None:
    """Finding 5: a cancel marks the person's request before its write, the executor then reports `act_stale` (it wrote
    nothing), and the person orders again. The cancelled request ends `cancelled` with `superseded`, as the table says.
    Red before: it ended `refused` with `act_stale`."""
    release = Release(checkpoints)
    _stopped(release)
    before = set(_rows(release))
    envelope = release.sealed()
    status, body = release.approve(
        *release.own()["conditions"], sealed=envelope, signature=release.key.approve(release.text)
    )
    assert status == 200, body
    [mine] = set(_rows(release)) - before
    cancel = f"/v1/workgroups/{checkpoints.scene.wg}/merge-requests/{mine}/cancel"
    status, body = error(release.writer.browser.post(cancel, json={}))
    assert (status, body["state"], body["cancel_requested"]) == (200, "queued", True), body
    device = str(envelope["header"]["id"])
    assert release.may(device)[1]["state"] != "write"  # the cancel holds the write back
    release.answer(device, "act_stale")
    status, body = release.approve(
        *release.own()["conditions"], sealed=release.sealed(), signature=release.key.approve(release.text)
    )
    assert (status, body["merge_request"]["state"]) == (200, "queued"), body
    assert _rows(release)[mine] == ("cancelled", "superseded", True, None)


def _merged_records(release: Release) -> list[tuple[Any, ...]]:
    return release.desk.rows("SELECT id::text, head_sha, merge_sha FROM hub.merge_request WHERE state = 'merged'")


def test_a_settlement_that_commits_while_the_rollout_decides_records_the_merge_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 1: GitHub refused the person's write, the facts prove the merge, and the person approves its rollout; the
    settlement commits the proven merge right after the approval's unlocked read of the waiting request and before its
    insert. The waiting request stays the merge's one record, and the rollout is answered with it. Red at cd337be1: the
    rollout inserted a second `merged` record."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    ended = settled_meanwhile(monkeypatch, release.hub)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert ended == [1]  # the settlement ran and committed in between
    assert _merged_records(release) == [(mine, HEAD, MERGED)]
    assert (status, body["merge_request"]["id"], body["merge_request"]["state"]) == (200, mine, "merged"), body
    [(approval, merge)] = release.desk.rows("SELECT state, merge_request_id::text FROM hub.release_request")
    assert (approval, merge) == ("ordered", mine)


def test_a_settlement_while_the_rollout_holds_the_request_skips_it_and_waits_for_nothing(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 1, the other interleaving: the settlement runs in a transaction of its own while the rollout holds the
    waiting request's row lock (`requests._LIVE_LOCK`) and has not decided yet. The settlement skips the locked request
    and waits for no lock (its transaction waits 2 seconds at most, so a wait in a circle fails instead of hanging),
    and the rollout ends the request `merged` itself and is answered with it: one record of the merge."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    ended: list[int] = []
    original = requests._end_proven

    def end_proven(connection: Connection, *args: Any, **named: Any) -> tuple[Any, ...] | None:
        with transaction(release.hub.pool) as other:
            other.execute("SET LOCAL lock_timeout = '2s'")
            ended.append(settle.settle(other, release.hub.clock()))
        return original(connection, *args, **named)

    monkeypatch.setattr(requests, "_end_proven", end_proven)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert ended == [0]  # the settlement ran while the rollout held the request, and skipped it
    assert _merged_records(release) == [(mine, HEAD, MERGED)]
    assert (status, body["merge_request"]["id"], body["merge_request"]["state"]) == (200, mine, "merged"), body


def test_a_second_release_text_orders_nothing_for_a_merge_the_first_one_ordered(checkpoints: Checkpoints) -> None:
    """Point 3: release text A ordered the person's merge, GitHub refused the write, the facts prove the merge; a
    rollout approval with another valid text B of the same pull request and head. It is refused `request_ordered`,
    writes nothing, and the settlement ends A's waiting request `merged`: one record, A's order; B stays unordered. Red
    at cd337be1: the approval failed with the unique violation of `release_request_merge`."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    release.text = release_text(release.hub.clock())  # the device proposes another valid text of the same head
    release.seq, release.signed = release.target.propose(release.text)
    before = (_rows(release), release.desk.rows("SELECT id, state, merge_request_id FROM hub.release_request"))
    answer = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert reason(answer) == (409, "conflict", "request_ordered")
    assert (_rows(release), release.desk.rows("SELECT id, state, merge_request_id FROM hub.release_request")) == before
    release.settle()
    assert _merged_records(release) == [(mine, HEAD, MERGED)]
    assert release.desk.rows("SELECT state, merge_request_id::text FROM hub.release_request") == [("ordered", mine)]
    again = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert reason(again) == (409, "conflict", "request_ordered")  # after the settlement as well
    assert _merged_records(release) == [(mine, HEAD, MERGED)]


@dataclass
class Unread(Counted):
    """A writer whose read of GitHub fails (`executor._retried` -> `_unread`)."""

    def merged_at(self, request: Pinned) -> str | None:
        self.reads.append(request.id)
        raise WriterError("unreachable")


@pytest.mark.parametrize("writer", ["none", "unread"])
def test_a_cancel_while_the_worker_ran_ends_only_by_proof_or_deadline(checkpoints: Checkpoints, writer: str) -> None:
    """Point 2: the worker held the request under its lease, GitHub merged, the worker stopped; a cancel came while the
    request still ran, so it was only marked. When the lease is taken back the request waits for the hub's facts like
    `S`, with or without a writer and never read at GitHub: `merged` with the proof, `cancelled` after the wait without
    it. Red at cd337be1: without a writer it went back `lease_expired` and waited for ever; with a writer whose read
    failed it ended `cancelled` at once."""
    engine = Engine()
    found = Counted(on=False) if writer == "none" else Unread()

    def stopped_while_it_ran(number: int) -> str:
        ident = queued(checkpoints, number, engine)
        crashed(checkpoints, ident)  # GitHub merged (or not), the worker stopped before its record
        cancel = f"{requests_path(checkpoints)}/{ident}/cancel"
        status, body = error(checkpoints.scene.writer.browser.post(cancel, json={}))
        assert (status, body["state"], body["cancel_requested"]) == (200, "running", True), body
        later(checkpoints, DUE_AGAIN)
        run(checkpoints, engine, found)  # the lease is taken back
        assert state(checkpoints, ident) == ("queued", UNCONFIRMED, 1)
        return ident

    proven = stopped_while_it_ran(3100)
    merged_in_facts(checkpoints, 3100, commit="e" * 40)
    later(checkpoints, DUE_AGAIN)
    run(checkpoints, engine, found)
    assert state(checkpoints, proven) == ("merged", None, 1)
    unproven = stopped_while_it_ran(3102)
    later(checkpoints, CONFIRM_SECONDS - 2 * DUE_AGAIN)
    run(checkpoints, engine, found)
    assert state(checkpoints, unproven) == ("queued", UNCONFIRMED, 1)  # nothing ends it before its wait
    later(checkpoints, 2 * DUE_AGAIN)
    run(checkpoints, engine, found)
    assert state(checkpoints, unproven) == ("cancelled", "cancelled", 1)
    assert (found.reads, found.calls) == ([], [])


def test_a_lease_taken_back_ends_merged_by_the_proof_without_a_writer(checkpoints: Checkpoints) -> None:
    """Point 2: the worker stopped after GitHub merged, no cancel, no writer. The pass takes the lease back
    (`lease_expired`, one attempt), and once the hub's facts prove the merge at the pinned head the next pass ends it
    `merged` with that commit, without a writer and without a read of GitHub. Red at cd337be1: it stayed `queued`."""
    engine, off = Engine(), Counted(on=False)
    ident = queued(checkpoints, 3104, engine)
    crashed(checkpoints, ident)
    later(checkpoints, DUE_AGAIN)
    run(checkpoints, engine, off)
    assert state(checkpoints, ident) == ("queued", "lease_expired", 1)
    merged_in_facts(checkpoints, 3104, commit="e" * 40)
    later(checkpoints, DUE_AGAIN)
    run(checkpoints, engine, off)
    assert state(checkpoints, ident) == ("merged", None, 1)
    [(sha,)] = checkpoints.outbox.desk.rows("SELECT merge_sha FROM hub.merge_request WHERE id = %s", ident)
    assert (sha, off.reads, off.calls) == ("e" * 40, [], [])


def test_a_cancel_while_the_read_of_a_retry_runs_waits_for_the_facts(checkpoints: Checkpoints) -> None:
    """Point 2, a cancel while the worker holds the lease: the request was tried once (an unclear answer), the next
    claim reads GitHub, and the cancel comes while that read runs and fails. The request waits for the hub's facts from
    then like `S` and ends `cancelled` after the wait without them, also without a writer. Red at eadee6f5: `_unread`
    judged the claim's row from before the cancel and put the request back `read_failed` with its mark, where without a
    writer it waited for ever."""
    engine, first = Engine(), Counted(answer="unclear")
    ident = queued(checkpoints, 3106, engine)
    run(checkpoints, engine, first)
    assert state(checkpoints, ident)[::2] == ("queued", 1)  # back after the unclear answer, one attempt
    desk = checkpoints.outbox.desk

    @dataclass
    class CancelledWhileRead(Unread):
        """A read of GitHub that fails, during which the person cancels the request."""

        def merged_at(self, request: Pinned) -> str | None:
            desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
            return super().merged_at(request)

    reading = CancelledWhileRead()
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, reading)
    assert (state(checkpoints, ident)[:2], len(reading.reads)) == (("queued", UNCONFIRMED), 1)
    off = Counted(on=False)
    later(checkpoints, CONFIRM_SECONDS + 1)
    run(checkpoints, engine, off)
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")
    assert (len(first.calls), reading.calls, off.reads, off.calls) == (1, [], [], [])


def _migration_text(writer: str) -> str:
    """The migration's text as `agent-hub migrate` sends it (`agent_hub.db.migrate.compose`)."""
    quoted = '"' + writer.replace('"', '""') + '"'
    return MIGRATION.read_text().replace("{writer}", quoted).replace("{{", "{").replace("}}", "}")


def test_the_migration_keeps_a_stored_signature_it_cannot_read(
    checkpoints: Checkpoints, owner: Connection, migrated_db: HubDatabase
) -> None:
    """Point 4: the old approval tables admit any text of 1 to 16384 bytes. The migration, run on stored approvals of
    which one holds a text it cannot read, does not stop: that row is kept with `parsed` false under a gesture of its
    own, the notice counts it, and the readable one keeps its `r`. Red at cd337be1: the migration stopped with the
    error of its parse."""
    release = Release(checkpoints)
    _stopped(release)
    used = _signature(release)
    _refused_order(release, used)
    [(kept, approval)] = release.desk.rows("SELECT gesture, approval_id FROM hub.release_gesture")
    [(release_id, org, wg, person, credential, fingerprint)] = release.desk.rows(
        "SELECT release_id, org_id, wg_id, person_id, credential_id, fingerprint FROM hub.release_approval"
    )
    broken = uuid4()
    notices: list[str] = []
    owner.add_notice_handler(lambda notice: notices.append(str(notice.message_primary)))
    with owner.transaction(force_rollback=True):
        owner.execute("DROP TABLE hub.release_gesture CASCADE")  # the state before the migration
        owner.execute("DROP FUNCTION IF EXISTS hub.release_gesture_kept() CASCADE")
        owner.execute("DROP FUNCTION IF EXISTS hub.release_gesture_r(text)")
        owner.execute(
            "INSERT INTO hub.release_approval_again (id, release_id, org_id, wg_id, person_id, credential_id,"
            " fingerprint, signature, at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'no signature at all', now())",
            (broken, release_id, org, wg, person, credential, fingerprint),
        )
        owner.execute(_migration_text(migrated_db.writer_role))
        found = owner.execute("SELECT approval_id, gesture, parsed FROM hub.release_gesture ORDER BY parsed").fetchall()
    assert [(row[0], row[2]) for row in found] == [(broken, False), (approval, True)]
    assert bytes(found[1][1]) == bytes(kept)
    assert bytes(found[0][1]) != bytes(kept)
    assert any("1 unread signatures" in notice for notice in notices), notices


def test_an_approval_the_previous_hub_writes_keeps_its_gesture(checkpoints: Checkpoints) -> None:
    """Point 5, a rolling start: the previous hub code writes approvals without a gesture. The database keeps the
    gesture of such an approval itself, so the same gesture in another encoding is refused `key_used` by this hub, and
    an insert of the previous hub code with a gesture used before is refused by the database. Red at cd337be1: neither
    kept nor refused anything."""
    release = Release(checkpoints)
    _stopped(release)
    used = _signature(release)
    _refused_order(release, used)
    [(release_id, org, wg, person, credential, fingerprint)] = release.desk.rows(
        "SELECT release_id, org_id, wg_id, person_id, credential_id, fingerprint FROM hub.release_approval"
    )
    insert = (
        "INSERT INTO hub.release_approval_again (id, release_id, org_id, wg_id, person_id, credential_id, fingerprint,"
        " signature, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())"
    )
    again = encoded(used, "flip")  # the gesture this hub kept, in another encoding
    with pytest.raises(psycopg.errors.UniqueViolation):
        release.desk.execute(insert, uuid4(), release_id, org, wg, person, credential, fingerprint, again)
    fresh = _signature(release)
    old = uuid4()
    release.desk.execute(insert, old, release_id, org, wg, person, credential, fingerprint, fresh)
    [(parsed,)] = release.desk.rows("SELECT parsed FROM hub.release_gesture WHERE approval_id = %s", old)
    assert parsed is True
    before = (_rows(release), release.rows("release_approval"), release.rows("release_approval_again"))
    answer = release.approve(*release.own()["conditions"], sealed=release.sealed(), signature=encoded(fresh, "wrap"))
    assert reason(answer) == (409, "conflict", "key_used")
    assert (_rows(release), release.rows("release_approval"), release.rows("release_approval_again")) == before


def _unreadable(index: int, blob: bytes) -> str:
    """A stored signature that neither the database (`hub.release_gesture_r`) nor the hub (`approvals._gesture`) can
    read, five kinds in turn, each text distinct: no armor at all, no base64, an armored blob cut short, the magic
    alone, and the armor of another format."""
    kinds = (
        f"no signature at all {index}",
        f"{sshsig.ARMOR_BEGIN}\nnot base64 ! {index}\n{sshsig.ARMOR_END}\n",
        sshsig.armor(blob[: 20 + index]),
        sshsig.armor(b"SSHSIG" + bytes([index])),
        sshsig.armor(blob).replace("SSH", "XYZ") + f"\n{index}",
    )
    return kinds[index % len(kinds)]


@pytest.mark.parametrize("unread", [16, 17])
def test_unread_signatures_of_a_key_count_up_to_their_bound(checkpoints: Checkpoints, unread: int) -> None:
    """Point 5 of the second analysis, through `POST release-approvals` (Review 2 of #4464, finding 2): the approval
    reads the stored signatures of the key the database could not read itself, at most `approvals.UNPARSED_BOUND` (16).
    With 16 of them a new gesture orders; with 17 the key counts as used, refused `key_used`, and nothing is written.
    The unread signatures are real stored approvals given again (`hub.release_approval_again`) whose texts neither the
    database nor the hub can read, so the approval reads and parses each of them; their gestures are the ones the
    database's trigger keeps with `parsed` false (follow-up of #4614 and #4730, point 4; before, gestures without an
    approval joined to no signature at all). The figures 16 and 17 are written out, so a change of the bound fails."""
    assert approvals.UNPARSED_BOUND == 16
    release = Release(checkpoints)
    _stopped(release)
    used = _signature(release)
    _refused_order(release, used)
    [(release_id, org, wg, person, credential, fingerprint)] = release.desk.rows(
        "SELECT release_id, org_id, wg_id, person_id, credential_id, fingerprint FROM hub.release_approval"
    )
    blob = sshsig.blob_of_armored(used)
    stored = [_unreadable(index, blob) for index in range(unread)]
    for text in stored:
        with pytest.raises((CryptoError, ValueError, OverflowError)):
            approvals._gesture(text)
        release.desk.execute(
            "INSERT INTO hub.release_approval_again (id, release_id, org_id, wg_id, person_id, credential_id,"
            " fingerprint, signature, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())",
            uuid4(),
            release_id,
            org,
            wg,
            person,
            credential,
            fingerprint,
            text,
        )
    read = release.desk.rows(approvals._UNPARSED, fingerprint, 100)
    assert sorted(str(text) for (text,) in read) == sorted(stored)  # each joins to its stored signature
    gestures = "SELECT count(*) FROM hub.release_gesture"
    before = (
        _rows(release),
        release.rows("release_approval"),
        release.rows("release_approval_again"),
        release.desk.rows(gestures),
    )
    answer = release.approve(*release.own()["conditions"], sealed=release.sealed(), signature=_signature(release))
    if unread == 16:
        status, body = answer
        assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
        return
    assert reason(answer) == (409, "conflict", "key_used")
    after = (
        _rows(release),
        release.rows("release_approval"),
        release.rows("release_approval_again"),
        release.desk.rows(gestures),
    )
    assert after == before


def _waits_for_a_lock(release: Release, backend: int) -> bool:
    found = release.desk.rows("SELECT wait_event_type FROM pg_catalog.pg_stat_activity WHERE pid = %s", backend)
    return found == [("Lock",)]


_HOLDS_AUDIT_LOCK = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = pg_catalog.pg_backend_pid() AND locktype = 'advisory'"
    " AND granted AND classid::bigint = 0 AND objid::bigint = %s AND objsubid = 1"
)
"""Whether the transaction of the connection holds the global audit lock (`chain.AUDIT_LOCK`, a key of one bigint)."""


def _audit_lock_at_the_row_lock(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Per merge request an approval inserts, whether its transaction already holds the global audit lock when it
    reaches the rows of merge requests (`requests._insert`, before `_LIVE_LOCK` and the insert): the one lock order
    wants the audit lock last, so it must be False for every way of approving."""
    held: list[bool] = []
    original = requests._insert

    def insert(connection: Connection, **named: Any) -> tuple[Any, ...]:
        [(count,)] = connection.execute(_HOLDS_AUDIT_LOCK, (chain.AUDIT_LOCK,)).fetchall()
        held.append(count > 0)
        return original(connection, **named)

    monkeypatch.setattr(requests, "_insert", insert)
    return held


@dataclass
class Meanwhile:
    """What a settlement found that ran while the approval was about to lock the live request: the rows it locked, its
    failures, and per insert of the approval whether that one held the audit lock already."""

    locked: list[int]
    failed: list[Exception]
    audit_locked: list[bool]
    workers: list[threading.Thread]

    def seen(self) -> tuple[list[int], list[Exception], list[bool]]:
        """Once the settlement ended: its locked rows, its failures and the approval's audit lock at the row lock."""
        for worker in self.workers:
            worker.join(10)
        return self.locked, self.failed, self.audit_locked


def _settled_meanwhile(release: Release, live: str, monkeypatch: pytest.MonkeyPatch) -> Meanwhile:
    """Right before the approval's order locks the live request `live`, a settlement in a transaction of its own locks
    that request's row and then waits for the global audit lock, as every settlement does (`personacts.settle`,
    `executor._settle_tried`); the order goes on once the settlement ended or waits for a lock."""
    found = Meanwhile([], [], _audit_lock_at_the_row_lock(monkeypatch), [])
    backend: list[int] = []
    workers = found.workers
    original = requests.insert_release

    def settlement() -> None:
        try:
            with transaction(release.hub.pool) as other:
                backend.append(other.info.backend_pid)
                row = "SELECT id FROM hub.merge_request WHERE id = %s FOR UPDATE SKIP LOCKED"
                found.locked.append(len(other.execute(row, (live,)).fetchall()))
                chain.wait_audit_lock(other)  # what its audit row takes next
        except Exception as failure:  # reported to the test's own thread
            found.failed.append(failure)

    def insert_release(connection: Connection, **named: Any) -> tuple[Any, ...]:
        worker = threading.Thread(target=settlement)
        workers.append(worker)
        worker.start()
        until = time.monotonic() + 5
        while worker.is_alive() and time.monotonic() < until:  # it ended, or it waits for a lock this one holds
            if backend and _waits_for_a_lock(release, backend[0]):
                break
            time.sleep(0.02)
        return original(connection, **named)

    monkeypatch.setattr(requests, "insert_release", insert_release)
    return found


def test_a_settlement_that_holds_the_request_while_the_rollout_audits_closes_no_circle(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 2 of the second analysis, the interval between the two locks: GitHub refused the person's write, the facts
    prove the merge, and the person approves its rollout. Between the rollout's first audit row and its lock of the
    waiting request, a settlement in a transaction of its own locks that request's row and then waits for the global
    audit lock, as every settlement does (`personacts.settle`, `executor._settle_tried`). The rollout keeps its audit
    rows back until its row locks are taken, so the settlement gets the audit lock, commits, and the rollout ends the
    request `merged` and is answered with it. Red at 39aeacad: the rollout held the audit lock from its first row and
    waited for the row, the settlement held the row and waited for the audit lock - a deadlock."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    meanwhile = _settled_meanwhile(release, mine, monkeypatch)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert meanwhile.seen() == ([1], [], [False])  # the settlement held the request's row, no wait closed a circle
    assert (status, body["merge_request"]["id"], body["merge_request"]["state"]) == (200, mine, "merged"), body
    assert _merged_records(release) == [(mine, HEAD, MERGED)]


def _cancelled_before_its_write(release: Release) -> tuple[str, str, list[str]]:
    """The person's own order, whose request carries the uncertainty of the stopped one, cancelled before its write: the
    request gives way to the person's next order (`requests.gives_way`), and its device request stays pending and
    unwritten. The request, the device request and the conditions the person passed over."""
    _stopped(release)
    before = set(_rows(release))
    envelope = release.sealed()
    over = list(release.own()["conditions"])
    status, body = release.approve(*over, sealed=envelope, signature=release.key.approve(release.text))
    assert (status, body["merge_request"]["state"]) == (200, "queued"), body
    [mine] = set(_rows(release)) - before
    cancel = f"/v1/workgroups/{release.checkpoints.scene.wg}/merge-requests/{mine}/cancel"
    status, body = error(release.writer.browser.post(cancel, json={}))
    assert (status, body["state"], body["cancel_requested"]) == (200, "queued", True), body
    device = str(envelope["header"]["id"])
    assert release.desk.rows("SELECT state FROM hub.device_request WHERE id = %s", device) == [("pending",)]
    return mine, device, over


_APPROVAL_ACTIONS = ("device_request.%", "pr.release_approval", "pr.merge_request", "pr.person_act")


def _audited_since(release: Release, seq: int) -> list[tuple[Any, ...]]:
    """`(action, target_id, event, xmin)` of the approval's audit rows after `seq`, in their order; rows of the same
    transaction share their `xmin`."""
    return release.desk.rows(
        "SELECT action, target_id, detail->>'event', xmin::text FROM hub.audit WHERE seq > %s"
        " AND (action LIKE %s OR action = ANY(%s)) ORDER BY seq",
        seq,
        _APPROVAL_ACTIONS[0],
        list(_APPROVAL_ACTIONS[1:]),
    )


def _last_seq(release: Release) -> int:
    return int(release.desk.rows("SELECT coalesce(max(seq), 0) FROM hub.audit")[0][0])


@pytest.mark.parametrize("ending", ["expired", "failed"])
def test_a_device_request_the_approval_ends_closes_no_circle(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Review 1 of #4464: the person's next own order stores its device request inside the approval's `held` block, and
    that store ends an older device request of the person first - one past its expiry (`expired`,
    `requests.store.expire_due`) or the unwritten one of the order it replaces (`failed`, the open root of the same
    device, kind and release). A settlement holds the live request's row and waits for the global audit lock. The rows
    of the ended request are kept back with every other row of the approval until its order took the row locks, so the
    settlement gets the audit lock, the order ends the cancelled request `superseded` and queues the new one, and every
    row is appended once, in the approval's transaction. Red at 44f624b1: those rows were appended at once
    (`requests.store.audit_state`), the approval held the audit lock and waited for the row - a deadlock."""
    release = Release(checkpoints)
    mine, device, over = _cancelled_before_its_write(release)
    if ending == "expired":
        now = release.hub.clock()
        moved = "UPDATE hub.device_request SET created_at = %s, expires_at = %s WHERE id = %s"
        release.desk.execute(moved, now - timedelta(minutes=2), now - timedelta(minutes=1), device)
    envelope, signature = release.sealed(), release.key.approve(release.text)
    meanwhile = _settled_meanwhile(release, mine, monkeypatch)
    since = _last_seq(release)
    assert release.desk.rows("SELECT state FROM hub.device_request WHERE id = %s", device) == [("pending",)]
    status, body = release.approve(*over, sealed=envelope, signature=signature)  # no job runs in between
    assert meanwhile.seen() == ([1], [], [False])
    assert (status, body["merge_request"]["state"]) == (200, "queued"), body
    assert _rows(release)[mine] == ("cancelled", "superseded", True, None)
    assert release.desk.rows("SELECT state FROM hub.device_request WHERE id = %s", device) == [(ending,)]
    audited = _audited_since(release, since)
    new = str(envelope["header"]["id"])
    for action, target in ((f"device_request.{ending}", device), ("device_request.pending", new)):
        assert [row[:2] for row in audited].count((action, target)) == 1, audited
    assert len({row[3] for row in audited}) == 1, audited  # one transaction
    assert len(set(audited)) == len(audited), audited  # no row twice


@pytest.mark.parametrize("way", ["own", "rollout", "app"])
def test_no_way_of_approving_holds_the_audit_lock_at_the_row_lock(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """Review 1 of #4464, the guard: the release approval keeps every audit row back until its order reached the rows
    of merge requests - the person's own order, the rollout of a merge made on GitHub, and the order the App writes
    under a grant with the review of a central executor. The tests above add the own order that ends an older device
    request and the rollout while a settlement holds the waiting request."""
    held = _audit_lock_at_the_row_lock(monkeypatch)
    if way == "app":
        Reviewed(checkpoints).ordered(gate.REQUIRED)
    else:
        release = Release(checkpoints)
        signature = release.key.approve(release.text)
        if way == "rollout":
            release.merged_on_github()
            status, body = release.approve("merged_on_github", rollout=True, signature=signature)
        else:
            status, body = release.approve(*release.own()["conditions"], signature=signature)
        assert (status, body["state"]) == (200, "ordered"), body
    assert held == [False]


def test_the_page_offers_the_rollout_again_once_the_text_that_ordered_it_expired(checkpoints: Checkpoints) -> None:
    """Point 3 of the second analysis on the page and the approval: text A rolled out the merge, but A expired before
    the rollout ended (the device refuses an update under an expired approval). Once A expired the page offers the
    rollout again, and a valid text B is ordered and refers to A's record: one `merged` record. Red at 39aeacad: the
    page named `request_ordered` for ever and the approval refused B with it."""
    release = Release(checkpoints)
    release.text = release_text(release.hub.clock(), hours=1)
    release.seq, release.signed = release.target.propose(release.text)
    release.merged_on_github()
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["merge_request"]["state"]) == (200, "merged"), body
    mine = body["merge_request"]["id"]
    assert release.own()["refusal"] == "request_ordered"  # while A is valid
    release.hub.clock.advance(timedelta(hours=2).total_seconds())
    release.desk.execute("UPDATE hub.browser_session SET expires_at = %s", release.hub.clock() + timedelta(days=1))
    right(checkpoints, "admin", name=AGENT)
    assert release.own()["refusal"] is None
    release.text = release_text(release.hub.clock())
    release.seq, release.signed = release.target.propose(release.text)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
    assert _merged_records(release) == [(mine, HEAD, MERGED)]
    owners = "SELECT merge_request_id::text, merge_owner FROM hub.release_request ORDER BY created_at, id"
    assert release.desk.rows(owners) == [(mine, True), (mine, False)]
    assert release.own()["refusal"] == "request_ordered"  # while B is valid


def test_the_page_offers_the_rollout_again_also_two_days_after_the_merge(checkpoints: Checkpoints) -> None:
    """Review 2 of #4464 (ADR-1660 note 14): GitHub merged the release at T and its row did not change since; a text
    issued at T+29h, valid 24 hours, rolls the merge out. At T+49h the release is older than `offers.RECENT`, its text
    still valid: the page names `request_ordered`. From T+53h the approval may roll the merge out again, and the page
    offers it again. Red on develop: the job `personacts.offers` stopped working the release out two days after
    GitHub's row last changed (`offers.LIVE`), and the page kept `request_ordered` for ever."""
    release = Release(checkpoints)
    release.merged_on_github()
    merged_at = release.hub.clock()
    release.desk.execute("UPDATE hub.core_pull SET updated_at = %s WHERE number = %s", merged_at, NUMBER)
    assert release.own()["refusal"] is None
    _later(release, 29)
    _proposed(release, hours=24)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["merge_request"]["state"]) == (200, "merged"), body
    mine = body["merge_request"]["id"]
    assert release.own()["refusal"] == "request_ordered"
    _later(release, 20)  # T+49h: GitHub's row is older than RECENT, the text valid until T+53h
    assert release.desk.rows("SELECT updated_at FROM hub.core_pull WHERE number = %s", NUMBER) == [(merged_at,)]
    assert release.own()["refusal"] == "request_ordered"
    _later(release, 5)  # T+54h: every text that ordered the rollout expired
    assert release.own()["refusal"] is None
    _proposed(release)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
    assert _merged_records(release) == [(mine, HEAD, MERGED)]


_ORDERED_WITH = "SELECT merge_request_id::text, merge_owner FROM hub.release_request ORDER BY created_at, id"


def _proposed(release: Release, *, hours: int = 12) -> None:
    """The device proposes another valid text of the same pull request and head, valid `hours`."""
    release.text = release_text(release.hub.clock(), hours=hours)
    release.seq, release.signed = release.target.propose(release.text)


def _later(release: Release, hours: int) -> None:
    """`hours` later, the person still signed in and still an admin of the organization."""
    release.hub.clock.advance(timedelta(hours=hours).total_seconds())
    release.desk.execute("UPDATE hub.browser_session SET expires_at = %s", release.hub.clock() + timedelta(days=1))
    right(release.checkpoints, "admin", name=AGENT)


def _rolled_out_then_expired(release: Release) -> str:
    """Text A rolled the merge made on GitHub out and expired before the rollout ended; A's merge record."""
    _proposed(release, hours=1)
    release.merged_on_github()
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["merge_request"]["state"]) == (200, "merged"), body
    _later(release, 2)
    return str(body["merge_request"]["id"])


def test_one_valid_approval_allows_exactly_one_rollout_whatever_text_asks(checkpoints: Checkpoints) -> None:
    """Follow-up of #4464: text A rolled the merge out and expired, a valid text B refers to A's record and orders the
    rollout. While B is valid, a third valid text C of the same pull request and head is refused `request_ordered` and
    writes nothing, as the page says; once B expired too, a text D refers to the record again. Red at c250e541: the
    approval read the owner A alone, found it expired and ordered C's rollout beside B's - two valid approvals, two
    rollouts of one merge."""
    release = Release(checkpoints)
    mine = _rolled_out_then_expired(release)
    _proposed(release, hours=1)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
    assert release.own()["refusal"] == "request_ordered"  # the page, while B is valid
    _proposed(release)
    before = (_rows(release), release.desk.rows(_ORDERED_WITH), release.rows("release_approval"))
    answer = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert reason(answer) == (409, "conflict", "request_ordered")
    assert (_rows(release), release.desk.rows(_ORDERED_WITH), release.rows("release_approval")) == before
    _later(release, 2)
    _proposed(release)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
    assert release.desk.rows(_ORDERED_WITH) == [(mine, True), (mine, False), (mine, False)]
    assert _merged_records(release) == [(mine, HEAD, MERGED)]


_REFERS = (
    "UPDATE hub.release_request SET state = 'ordered', merge_request_id = %s, merge_owner = false, updated_at = %s"
    " WHERE id = %s"
)
"""The write by which the previous hub code orders a text that refers to a recorded merge (`approvals._order` of
c250e541, which read the owner alone)."""
_OWNS = (
    "UPDATE hub.release_request SET state = 'ordered', merge_request_id = %s, merge_owner = true, updated_at = %s"
    " WHERE id = %s"
)
"""The write by which a text's own approval orders the merge request it creates and owns (`approvals._order`)."""
_COPY = (
    "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,"
    " proposal_sig, issued, not_after, state, created_by, created_at, updated_at)"
    " SELECT %s, %s, org_id, wg_id, number, base, head, tree, target, seq + 1, text, proposal_sig, issued, %s, 'open',"
    " created_by, %s, %s FROM hub.release_request WHERE id = %s"
)


def test_the_database_refuses_a_second_valid_rollout_the_previous_hub_orders(checkpoints: Checkpoints) -> None:
    """Follow-up of #4464, the rolling start and the way back: a hub that still reads the owner alone writes the order
    of a third text C that refers to the merge while the referring text B is valid. The trigger
    `release_request_one_rollout` refuses that write with a `check_violation`, and C stays open; once B expired the same
    write passes. A text that would own the record is held alike, and then left to the unique index. Red at c250e541:
    the write passed, and C held a second valid rollout of the merge."""
    release = Release(checkpoints)
    mine = _rolled_out_then_expired(release)
    _proposed(release, hours=1)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
    [(second,)] = release.desk.rows("SELECT id FROM hub.release_request WHERE NOT merge_owner")
    third, now = uuid4(), release.hub.clock()
    release.desk.execute(_COPY, third, "e" * 64, now + timedelta(hours=12), now, now, second)
    with pytest.raises(psycopg.errors.CheckViolation, match="another valid release text"):
        release.desk.execute(_REFERS, mine, now, third)
    assert release.desk.rows("SELECT state FROM hub.release_request WHERE id = %s", third) == [("open",)]
    # an owner's write beside the valid referring text B is refused by the trigger as well, which runs before the row is
    # written; once B expired it passes the trigger, and the unique index `release_request_merge` refuses it as a second
    # owner of A's record (Review 2 of the follow-up)
    fourth, later = uuid4(), now + timedelta(seconds=1)  # created after C, so it is listed after C
    release.desk.execute(_COPY, fourth, "f" * 64, now + timedelta(hours=12), later, later, second)
    with pytest.raises(psycopg.errors.CheckViolation, match="another valid release text"):
        release.desk.execute(_OWNS, mine, now, fourth)
    with pytest.raises(psycopg.errors.UniqueViolation) as refused:
        release.desk.execute(_OWNS, mine, now + timedelta(hours=2), fourth)
    assert refused.value.diag.constraint_name == "release_request_merge"
    assert release.desk.rows("SELECT state FROM hub.release_request WHERE id = %s", fourth) == [("open",)]
    release.desk.execute(_REFERS, mine, now + timedelta(hours=2), third)  # B expired by then
    # the refused fourth text stays open without a merge request (`merge_owner` keeps its default)
    assert release.desk.rows(_ORDERED_WITH) == [(mine, True), (mine, False), (mine, False), (None, True)]


_ROLLOUT_RECORD = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
    " grant_id, idempotency_key, state, merge_sha, created_at, updated_at, ended_at, person_act)"
    " SELECT %s, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, 'release', grant_id, %s, 'merged',"
    " %s, now(), now(), now(), person_act FROM hub.merge_request WHERE id = %s"
)
"""The insert by which the hub code from before the follow-up of #4452 records the rollout of a merge made on GitHub,
read without the lock of the live request (`requests._insert` before `_LIVE_LOCK` and `_MERGED_AT`)."""


def test_the_database_refuses_a_second_rollout_record_the_previous_hub_writes(checkpoints: Checkpoints) -> None:
    """Follow-up of #4464, the rolling start and the way back: GitHub refused the person's write, the facts prove the
    merge, and a hub that reads without the lock of the live request records the rollout of the merge as a second
    request, `merged` from the start. The trigger `merge_request_one_rollout_record` refuses that insert while the
    waiting request of the same head is live and after the settlement ended it `merged`: one record. Red at c250e541:
    both inserts passed, and the merge had two records."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    with pytest.raises(psycopg.errors.UniqueViolation, match="has a record or a live request"):
        release.desk.execute(_ROLLOUT_RECORD, uuid4(), f"old-{uuid4()}", MERGED, mine)
    release.settle()
    assert _merged_records(release) == [(mine, HEAD, MERGED)]
    with pytest.raises(psycopg.errors.UniqueViolation, match="has a record or a live request"):
        release.desk.execute(_ROLLOUT_RECORD, uuid4(), f"old-{uuid4()}", MERGED, mine)
    assert _merged_records(release) == [(mine, HEAD, MERGED)]


_RESTORED_RECORD = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
    " grant_id, idempotency_key, state, merge_sha, created_at, updated_at, ended_at, person_act)"
    " SELECT %s, org_id, wg_id, coalesce(%s, repo), number, base, coalesce(%s, head_sha), actor_kind, actor_id, origin,"
    " grant_id, %s, 'merged', merge_sha, created_at + interval '1 second', updated_at, ended_at, person_act"
    " FROM hub.merge_request WHERE id = %s"
)
_RESTORED_OWNER = (
    "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,"
    " proposal_sig, issued, not_after, state, merge_request_id, merge_owner, created_by, created_at, updated_at)"
    " SELECT %s, %s, org_id, wg_id, number, base, coalesce(%s, head), tree, target, seq + 1000, text, proposal_sig,"
    " issued, %s, 'ordered', %s, true, created_by, created_at, updated_at FROM hub.release_request"
    " WHERE merge_request_id = %s AND merge_owner"
)
"""A restore of rows an older hub wrote (`agent_hub.restoring`): a second `merged` record of the merge, one second newer
than the first, and the text that owns it, valid until the time given."""


def _restored_pair(release: Release, mine: str, valid: bool, *, repo: str | None, head: str | None) -> str:
    """The second record of `mine`'s merge an older hub left (or one of another repository or head), owned by a text
    that is valid or expired now; that text."""
    record, text, now = str(uuid4()), uuid4(), release.hub.clock()
    with transaction(release.hub.pool) as restoring:
        restoring.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        restoring.execute(_RESTORED_RECORD, (record, repo, head, f"restored-{uuid4()}", mine))
        until = now + (timedelta(hours=12) if valid else -timedelta(minutes=1))
        restoring.execute(_RESTORED_OWNER, (text, uuid4().hex * 2, head, until, record, mine))
    return str(text)


@pytest.mark.parametrize(
    ("pair", "valid", "holds"),
    [
        ("same", True, True),
        ("same", False, False),
        ("none", True, False),
        ("head", True, False),
        ("repo", True, False),
    ],
    ids=["pair, newer valid", "pair, both expired", "one record", "another head", "another repository"],
)
def test_a_rollout_is_held_by_a_valid_text_of_every_record_of_the_merge(
    checkpoints: Checkpoints, pair: str, valid: bool, holds: bool
) -> None:
    """Review 2 of #4614: an older hub left two records of one merge, the older owned by text A, which expired, the
    newer by text B, restored as it was. While B is valid a fresh rollout approval with text C is refused
    `request_ordered` and writes nothing, as the page says, and the database refuses the same write of the previous hub
    code; once B expired too, C is ordered and refers to the oldest record. One record behaves as before, and a record
    of another head or repository holds nothing. Red at 6557536f: the approval read the texts of the oldest record
    alone, which `requests._MERGED_AT` answers, and ordered C beside the valid B."""
    release = Release(checkpoints)
    mine = _rolled_out_then_expired(release)
    other = {"same": (None, None), "head": (None, OTHER), "repo": ("dfxswiss/elsewhere", None)}
    newer = None
    if pair != "none":
        repo, head = other[pair]
        newer = _restored_pair(release, mine, valid, repo=repo, head=head)
    _proposed(release)
    before = (_rows(release), release.desk.rows(_ORDERED_WITH), release.rows("release_approval"))
    answer = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    if not holds:
        status, body = answer
        assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
        [(owner,)] = release.desk.rows("SELECT merge_owner FROM hub.release_request ORDER BY created_at DESC LIMIT 1")
        assert owner is False  # C refers to the oldest record without owning it
        return
    assert reason(answer) == (409, "conflict", "request_ordered")
    assert release.own()["refusal"] == "request_ordered"  # the page says the same
    assert (_rows(release), release.desk.rows(_ORDERED_WITH), release.rows("release_approval")) == before
    third, now = uuid4(), release.hub.clock()  # the previous hub code orders an open text of the same head
    release.desk.execute(_COPY, third, uuid4().hex * 2, now + timedelta(hours=24), now, now, newer)
    _held_until_the_exact_expiry(release, newer, third, _REFERS, mine)


def _until(release: Release, text: Any) -> Any:
    """The end of the validity of the release text `text` (`not_after`), as the database keeps it."""
    [(until,)] = release.desk.rows("SELECT not_after FROM hub.release_request WHERE id = %s", text)
    return until


def _held_until_the_exact_expiry(release: Release, valid: Any, asking: Any, write: str, record: str) -> None:
    """The write `write` of the open text `asking` (valid longer than `valid`) to the merge request `record`: the
    trigger `release_request_one_rollout` refuses it one microsecond before the text `valid` expires and passes it at
    exactly that instant, since a text is valid while `not_after` lies after the write (`not_after > updated_at`); a
    bound taken as `>=` would refuse it still (follow-up of #4614 and #4730, point 4)."""
    assert valid is not None
    until = _until(release, valid)
    assert _until(release, asking) > until  # the asking text itself is still valid at that instant
    with pytest.raises(psycopg.errors.CheckViolation, match="another valid release text"):
        release.desk.execute(write, record, until - timedelta(microseconds=1), asking)
    assert release.desk.rows("SELECT state FROM hub.release_request WHERE id = %s", asking) == [("open",)]
    release.desk.execute(write, record, until, asking)  # `valid` expired at exactly this instant
    assert release.desk.rows("SELECT state FROM hub.release_request WHERE id = %s", asking) == [("ordered",)]


def test_a_text_becomes_the_owner_of_a_record_only_while_no_text_of_the_merge_is_valid(
    checkpoints: Checkpoints,
) -> None:
    """Review 1 and Review 2 of #4730: an older hub left two records of one merge, one that no release text owns and one
    owned by the valid text B. The previous hub code reads the owner of the first record alone, finds none and makes a
    text C its owner. The trigger refuses that write while B is valid and passes it at the instant B expired. Red at
    86fb9845: the trigger let every owner's write pass, and the merge had two valid rollouts."""
    release = Release(checkpoints)
    mine = _rolled_out_then_expired(release)
    newer = _restored_pair(release, mine, True, repo=None, head=None)
    unowned, third, now = str(uuid4()), uuid4(), release.hub.clock()
    with transaction(release.hub.pool) as restoring:
        restoring.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        restoring.execute(_RESTORED_RECORD, (unowned, None, None, f"restored-{uuid4()}", mine))
    release.desk.execute(_COPY, third, uuid4().hex * 2, now + timedelta(hours=24), now, now, newer)
    with pytest.raises(psycopg.errors.CheckViolation, match="another valid release text"):
        release.desk.execute(_OWNS, unowned, now, third)
    assert release.desk.rows("SELECT state FROM hub.release_request WHERE id = %s", third) == [("open",)]
    _held_until_the_exact_expiry(release, newer, third, _OWNS, unowned)
    owned = "SELECT merge_request_id::text, merge_owner FROM hub.release_request WHERE id = %s"
    assert release.desk.rows(owned, third) == [(unowned, True)]


_KEEPS = "UPDATE hub.release_request SET updated_at = %s WHERE id = %s"
"""A write that keeps the merge request of the row and what the row is to it (owner or a text that refers)."""
_TURNS = "UPDATE hub.release_request SET merge_owner = false, updated_at = %s WHERE id = %s"
"""A write that keeps the merge request of the row and turns its owner into a text that refers."""
_MOVES = "UPDATE hub.release_request SET merge_request_id = %s, updated_at = %s WHERE id = %s"
"""A write that moves the row to another merge request."""


def test_the_trigger_judges_a_text_whose_merge_request_moves_and_leaves_one_that_keeps_it(
    checkpoints: Checkpoints,
) -> None:
    """Follow-up of #4614 and #4730, point 4: text A owns the record of the merge and expired, the valid text B refers
    to it, and an older hub left a second record of the merge that no text owns. While B is valid the trigger
    `release_request_one_rollout` leaves alone the writes that keep a text's merge request - A's and B's own - but
    refuses A's write that keeps the merge request and turns A into a text that refers, and A's write that moves it to
    the second record; once B expired, the move passes."""
    release = Release(checkpoints)
    mine = _rolled_out_then_expired(release)
    _proposed(release, hours=1)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["id"]) == (200, "ordered", mine), body
    texts = release.desk.rows("SELECT id, merge_owner FROM hub.release_request ORDER BY created_at, id")
    assert [owner for _ident, owner in texts] == [True, False]  # A owns the record, B refers to it
    [(first, _owns), (second, _refers)] = texts
    unowned, now = str(uuid4()), release.hub.clock()
    with transaction(release.hub.pool) as restoring:
        restoring.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        restoring.execute(_RESTORED_RECORD, (unowned, None, None, f"restored-{uuid4()}", mine))
    release.desk.execute(_KEEPS, now, first)  # the owner keeps its merge request: left alone
    release.desk.execute(_KEEPS, now, second)  # the text that refers keeps it: left alone
    with pytest.raises(psycopg.errors.CheckViolation, match="another valid release text"):
        release.desk.execute(_TURNS, now, first)  # kept, but the owner would refer beside the valid B
    with pytest.raises(psycopg.errors.CheckViolation, match="another valid release text"):
        release.desk.execute(_MOVES, unowned, now, first)  # moved to the second record of the merge B rolls out
    moved = "SELECT merge_request_id::text, merge_owner FROM hub.release_request WHERE id = %s"
    assert release.desk.rows(moved, first) == [(mine, True)]
    release.desk.execute(_MOVES, unowned, _until(release, second), first)  # B expired at exactly this instant
    assert release.desk.rows(moved, first) == [(unowned, True)]


_OLDER_RECORD = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
    " grant_id, idempotency_key, state, merge_sha, created_at, updated_at, ended_at)"
    " SELECT %s, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id, %s, 'merged',"
    " %s, created_at - interval '1 day', created_at - interval '1 day', created_at - interval '1 day'"
    " FROM hub.merge_request WHERE id = %s"
)
"""A restore of a `merged` record of the same head that an older hub left (ADR-1660 section 4, note 15), a day older
than the request it is copied from."""


def test_a_running_request_of_the_head_refuses_the_rollout_also_beside_an_older_record(
    checkpoints: Checkpoints,
) -> None:
    """Follow-up of #4614 and #4730, point 1: text A ordered the merge, its request runs under a live lease, A expired,
    GitHub merged and the hub's facts prove it, and an older hub left a `merged` record of the same head. The rollout
    under the valid text B is refused `duplicate` for the moment and writes nothing: the running request is the one
    candidate for the record, and its worker ends it `merged`. Red before the follow-up of #4614 and #4730: the rollout
    answered with the older record (`requests._MERGED_AT`) before it looked at the running request, so B was ordered too
    early, while that request still decided, and the running request then ended `merged` beside it as a second record of
    the merge. B is the only valid text here; what the test shows is that early order, not two valid approvals at once
    (follow-up of #4837, point 4)."""
    release = Release(checkpoints)
    release.text = release_text(release.hub.clock(), hours=1)
    release.seq, release.signed = release.target.propose(release.text)
    mine = _first_order(release, "running")
    release.merged_on_github()
    older = str(uuid7())  # a UUIDv7, as the answer's contract wants of a merge request
    with transaction(release.hub.pool) as restoring:
        restoring.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        restoring.execute(_OLDER_RECORD, (older, f"restored-{uuid4()}", MERGED, mine))
    _later(release, 2)  # A expired
    _proposed(release)
    before = (_rows(release), release.desk.rows(_ORDERED_WITH), release.rows("release_approval"))
    answer = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert answer[0] == 409, answer  # not ordered with the older record
    assert reason(answer) == (409, "conflict", "duplicate")
    assert (_rows(release), release.desk.rows(_ORDERED_WITH), release.rows("release_approval")) == before
    assert release.desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", mine) == [("running",)]
    assert _merged_records(release) == [(older, HEAD, MERGED)]


def test_an_offer_kept_while_the_job_stood_still_turns_once_it_runs_again(checkpoints: Checkpoints) -> None:
    """Follow-up of #4614 and #4730, point 2: GitHub merged the release at T and its row did not change since; a text
    valid for one hour rolls the merge out and the page names `request_ordered`. The job `personacts.offers` then
    stands still for more than `offers.RECENT` beyond the text's end. Once it runs again, the page offers the rollout
    again. Red on develop: the release was in neither `offers.LIVE` (GitHub's row and every text older than `RECENT`)
    nor `offers.UNANSWERED` (it has an answer), and the stored `request_ordered` stayed for ever."""
    release = Release(checkpoints)
    release.merged_on_github()
    merged_at = release.hub.clock()
    release.desk.execute("UPDATE hub.core_pull SET updated_at = %s WHERE number = %s", merged_at, NUMBER)
    _proposed(release, hours=1)
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert (status, body["merge_request"]["state"]) == (200, "merged"), body
    assert release.own()["refusal"] == "request_ordered"
    _later(release, 1 + int(offers.RECENT.total_seconds() // 3600) + 1)  # no pass of the job meanwhile
    stored = "SELECT offer -> 'refusals' ->> 'granted' FROM hub.release_own WHERE number = %s"
    assert release.desk.rows(stored, NUMBER) == [("request_ordered",)]
    assert release.desk.rows("SELECT updated_at FROM hub.core_pull WHERE number = %s", NUMBER) == [(merged_at,)]
    assert release.own()["refusal"] is None
    assert release.desk.rows(stored, NUMBER) == [(None,)]
    assert release.own()["refusal"] is None  # and it leaves the job's reads: nothing turns it back


def test_an_offer_kept_as_facts_missing_turns_once_the_mirror_names_the_merge(checkpoints: Checkpoints) -> None:
    """Follow-up of #4837, point 7: GitHub merged the release at T and its row did not change since, but the mirror of
    GitHub's deliveries does not name the merge commit yet, so the page refuses the rollout `facts_missing`. The
    delivery is kept only after `offers.RECENT` and after every text of the release expired longer ago than that, with
    no pass of the job `personacts.offers` meanwhile. Its next pass offers the rollout. Red on develop: the release was
    in neither `offers.LIVE` (GitHub's row and every text older than `RECENT`) nor `offers.UNANSWERED` (it has an
    answer), and the stored `facts_missing` stayed for ever."""
    release = Release(checkpoints)
    release.merged_on_github(sha=None)
    merged_at = release.hub.clock()
    release.desk.execute("UPDATE hub.core_pull SET updated_at = %s WHERE number = %s", merged_at, NUMBER)
    assert release.own()["refusal"] == "facts_missing"
    stored = "SELECT offer -> 'refusals' ->> 'granted' FROM hub.release_own WHERE number = %s"
    assert release.desk.rows(stored, NUMBER) == [("facts_missing",)]
    _later(release, 12 + int(offers.RECENT.total_seconds() // 3600) + 1)  # past the text of 12 hours and `RECENT`
    mirrored(checkpoints, NUMBER, name=AGENT, head=HEAD, base="main", merge_sha=MERGED)
    recent = release.hub.clock() - offers.RECENT
    texts = release.desk.rows("SELECT not_after FROM hub.release_request")
    assert all(until < recent for (until,) in texts), texts
    assert release.desk.rows("SELECT updated_at FROM hub.core_pull WHERE number = %s", NUMBER) == [(merged_at,)]
    assert release.desk.rows(stored, NUMBER) == [("facts_missing",)]  # no pass meanwhile
    assert release.own()["refusal"] is None
    assert release.desk.rows(stored, NUMBER) == [(None,)]
    assert release.own()["refusal"] is None  # and it leaves the job's reads: nothing turns it back


@pytest.mark.parametrize("ending", ["proof", "window"])
def test_a_cancel_during_a_retry_whose_scope_is_unknown_ends_by_proof_or_deadline(
    checkpoints: Checkpoints, ending: str
) -> None:
    """Point 4 of the second analysis: the request was tried once (an unclear answer), the next claim reads GitHub, the
    cancel comes while that read runs, and the writer answers that the scope is not known yet (`scope_unknown`). The
    request waits for the hub's facts from then like `S` (Part D of the table, `Taken`): `merged` with the proof,
    `cancelled` after the wait without it. Red at 39aeacad: `_back` put it back without an attempt before it looked at
    the cancel, and it never ended."""
    engine, first = Engine(), Counted(answer="unclear")
    ident = queued(checkpoints, 3110 if ending == "proof" else 3112, engine)
    run(checkpoints, engine, first)
    assert state(checkpoints, ident)[::2] == ("queued", 1)
    desk = checkpoints.outbox.desk

    @dataclass
    class CancelledWhileUnknown(Unread):
        """A read of GitHub whose scope is not known yet, during which the person cancels the request."""

        def merged_at(self, request: Pinned) -> str | None:
            self.reads.append(request.id)
            desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
            raise WriterError(SCOPE_UNKNOWN)

    reading, model = CancelledWhileUnknown(), Taken()
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    model.cancels(checkpoints.outbox.hub.clock())
    run(checkpoints, engine, reading)
    model.passes(checkpoints.outbox.hub.clock())
    assert (state(checkpoints, ident)[:2], len(reading.reads)) == (model.row()[:2], 1)
    off = Counted(on=False)
    if ending == "proof":
        merged_in_facts(checkpoints, 3110, commit="e" * 40)
        model.proof = True
        later(checkpoints, DUE_AGAIN)
    else:
        later(checkpoints, CONFIRM_SECONDS + 1)
    run(checkpoints, engine, off)
    model.passes(checkpoints.outbox.hub.clock())
    assert model.end is not None
    assert state(checkpoints, ident)[:2] == model.end
    assert (len(first.calls), reading.calls, off.reads, off.calls) == (1, [], [], [])


@pytest.mark.parametrize("ending", ["proof", "window"])
def test_a_cancel_during_the_last_answered_read_ends_by_proof_or_deadline(
    checkpoints: Checkpoints, ending: str
) -> None:
    """Review 2 of #4825: at its third attempt the claim's read of GitHub finds no merge, and the cancel comes while
    that read runs. The request waits for the hub's facts from then like `S`: `merged` with the proof, `cancelled` after
    the wait without it. Red before: `_exhausted` judged the claim's row from before the cancel, and it ended `failed`
    at once."""
    engine, desk = Engine(), checkpoints.outbox.desk
    number = 3114 if ending == "proof" else 3116
    ident = queued(checkpoints, number, engine)
    desk.execute(
        "UPDATE hub.merge_request SET attempts = %s, reason = 'lease_expired' WHERE id = %s",
        executor.MAX_ATTEMPTS,
        ident,
    )

    @dataclass
    class CancelledWhileAnswered(Counted):
        """A read of GitHub that finds no merge, during which the person cancels the request."""

        def merged_at(self, request: Pinned) -> str | None:
            desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
            return super().merged_at(request)

    reading = CancelledWhileAnswered()
    run(checkpoints, engine, reading)
    assert state(checkpoints, ident) == ("queued", UNCONFIRMED, executor.MAX_ATTEMPTS)
    if ending == "proof":
        merged_in_facts(checkpoints, number, commit="e" * 40)
        later(checkpoints, DUE_AGAIN)
    else:
        later(checkpoints, CONFIRM_SECONDS + 1)
    off = Counted(on=False)
    run(checkpoints, engine, off)
    wanted = ("merged", None) if ending == "proof" else ("cancelled", "cancelled")
    assert state(checkpoints, ident)[:2] == wanted
    assert (len(reading.reads), reading.calls, off.reads, off.calls) == (1, [], [], [])


@pytest.mark.parametrize("marked", [True, False], ids=["marked-before", "marked-during-the-read"])
@pytest.mark.parametrize("proven", [True, False], ids=["proof", "no-proof"])
def test_a_marked_request_whose_last_read_finds_no_merge_ends_by_the_facts_of_that_moment(
    checkpoints: Checkpoints, *, marked: bool, proven: bool
) -> None:
    """Review 1 of #5034: the row of the table for an `L` a cancel marked, before its claim (an earlier hub put it back
    with its mark) or while the claim's read of GitHub runs, whose read at the third attempt finds no merge: `merged` in
    that pass where the hub's facts prove the merge by then, else `S` from then. Red where `_exhausted` gives its
    settlement back without `executor._proven` (the proof) or ends the request without regard to the mark."""
    engine, desk = Engine(), checkpoints.outbox.desk
    number = 3120 + 4 * marked + 2 * proven
    ident = queued(checkpoints, number, engine)
    desk.execute(
        "UPDATE hub.merge_request SET attempts = %s, reason = 'lease_expired', cancel_requested = %s WHERE id = %s",
        executor.MAX_ATTEMPTS,
        marked,
        ident,
    )

    @dataclass
    class Answered(Counted):
        """A read of GitHub that finds no merge, during which the cancel and the delivery of the merge may arrive."""

        def merged_at(self, request: Pinned) -> str | None:
            desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
            if proven:
                merged_in_facts(checkpoints, number, commit="e" * 40)
            return super().merged_at(request)

    reading = Answered()
    run(checkpoints, engine, reading)
    wanted = ("merged", None) if proven else ("queued", UNCONFIRMED)
    assert state(checkpoints, ident) == (*wanted, executor.MAX_ATTEMPTS)
    sha = "SELECT merge_sha FROM hub.merge_request WHERE id = %s"
    assert desk.rows(sha, ident) == [("e" * 40 if proven else None,)]
    assert (len(reading.reads), reading.calls) == (1, [])


@dataclass
class CancelledAtTheSend(Counted):
    """A writer during whose preparation of the send the person cancels the request, and whose check right before the
    send then fails with `lost` (`Pinned.check`, `executor._proof`): nothing is sent (`ProofLost`)."""

    desk: Any = None
    lost: str = policy.FACTS_PENDING
    stopped: list[str] = field(default_factory=list)

    def merge(self, request: Pinned, method: str) -> Written:
        self.stopped.append(request.id)
        self.desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", request.id)
        raise ProofLost(self.lost)


@pytest.mark.parametrize(
    ("tried", "lost"),
    [(False, policy.FACTS_PENDING), (True, policy.FACTS_PENDING), (False, executor.OWNER_CHANGED)],
)
def test_a_cancel_after_the_second_check_ends_a_request_whose_send_is_stopped(
    checkpoints: Checkpoints, tried: bool, lost: str
) -> None:
    """Follow-up of #4837, point 1: the cancel comes after the second check passed, and the check right before the send
    stops the write (the kept facts moved, or the merge owner's authority went), so nothing was sent. Without an attempt
    the request ends `cancelled` in that same pass, as the second check would have ended it a moment earlier. One that
    was tried before waits for the hub's facts like `S`, since its earlier write may still merge after this claim read
    GitHub's answer (`_retried`), and ends `cancelled` after the wait without them, also without a writer. Red on
    develop: it went back to `queued` with its mark (`facts_pending` or `owner_changed`), and without a writer and
    without proof no pass ever ended it."""
    engine, desk = Engine(), checkpoints.outbox.desk
    ident = queued(checkpoints, 3130 + 2 * int(tried) + int(lost == executor.OWNER_CHANGED), engine)
    first = Counted(answer="unclear")
    if tried:
        run(checkpoints, engine, first)
        assert state(checkpoints, ident) == ("queued", executor.UNCLEAR, 1)
        later(checkpoints, executor.RECHECK_SECONDS + 1)
    stopping = CancelledAtTheSend(desk=desk, lost=lost)
    run(checkpoints, engine, stopping)
    assert stopping.stopped == [ident]
    assert state(checkpoints, ident) == (("queued", UNCONFIRMED, 1) if tried else ("cancelled", "cancelled", 0))
    off = Counted(on=False)
    later(checkpoints, CONFIRM_SECONDS + 1)
    run(checkpoints, engine, off)
    assert state(checkpoints, ident) == ("cancelled", "cancelled", int(tried))
    read = [ident] if tried else []  # GitHub's answer, read first at the claim after an attempt (`_retried`)
    assert (len(first.calls), stopping.reads, stopping.calls) == (int(tried), read, [])  # nothing sent
    assert (off.reads, off.calls) == ([], [])


@pytest.mark.parametrize("seen", ["facts-moved", "rules-document", "second-check"])
def test_a_merge_the_facts_prove_before_a_cancel_stops_a_retry_ends_it_merged(
    checkpoints: Checkpoints, seen: str
) -> None:
    """Review 1 of #4907: the request was tried once (an unclear answer), and its next claim reads GitHub and finds no
    merge. During the assessment or the preparation of the send the merge lands - of the late first write or by hand -,
    its delivery is stored, and a cancel comes. Whatever stops the claim then - the facts that moved with the merge, a
    condition on rules documents, or the cancel the second check sees itself - the request ends `merged` with the commit
    the mirror names, never `cancelled`, and nothing is written again. Red at ed2f0f92: it ended `cancelled` for good;
    the second check did so on develop already."""
    number = {"facts-moved": 3138, "rules-document": 3139, "second-check": 3140}[seen]
    engine, desk = Engine(), checkpoints.outbox.desk
    ident = queued(checkpoints, number, engine)
    first = Counted(answer="unclear")
    run(checkpoints, engine, first)
    assert state(checkpoints, ident) == ("queued", executor.UNCLEAR, 1)
    later(checkpoints, executor.RECHECK_SECONDS + 1)

    def merged_and_cancelled() -> None:
        merged_in_facts(checkpoints, number, commit="e" * 40)
        desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)

    @dataclass
    class MergedAtTheSend(CancelledAtTheSend):
        """The merge lands and its delivery is stored while the writer prepares the send."""

        def merge(self, request: Pinned, method: str) -> Written:
            merged_and_cancelled()
            return super().merge(request, method)

    lost = rulesrelease.REASONS[0] if seen == "rules-document" else policy.FACTS_PENDING
    stopping = MergedAtTheSend(desk=desk, lost=lost)
    if seen == "second-check":
        engine.during = merged_and_cancelled
    run(checkpoints, engine, stopping)
    assert state(checkpoints, ident) == ("merged", None, 1)
    assert desk.rows("SELECT merge_sha FROM hub.merge_request WHERE id = %s", ident) == [("e" * 40,)]
    assert stopping.stopped == ([] if seen == "second-check" else [ident])
    assert (len(first.calls), stopping.reads, stopping.calls) == (1, [ident], [])


def test_a_cancel_after_the_look_ends_a_request_the_merge_queue_gave_back(checkpoints: Checkpoints) -> None:
    """Follow-up of #4837, point 1: a request waits in its base's merge queue, the organization is frozen, so the look
    takes it out of the queue (`_look`, `_out_of_queue`); the cancel comes after the look's checks and while the writer
    takes it out. GitHub gives it back unmerged, and the request ends `cancelled`, as it does where the look saw the
    cancel itself. Red on develop: it went back to `queued` with `frozen` and its mark, and it stayed so through the
    freeze, and for ever without a writer."""
    engine, desk = Engine(), checkpoints.outbox.desk
    ident = queued(checkpoints, 3136, engine)
    run(checkpoints, engine, Counted(answer="enqueued"))
    assert state(checkpoints, ident)[:2] == ("queued", executor.ENQUEUED)
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )

    @dataclass
    class CancelledWhileLeaving(Counted):
        """The writer takes the request out of the merge queue while the person cancels it; GitHub did not merge it."""

        def dequeue(self, request: Pinned) -> str | None:
            desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", request.id)
            return super().dequeue(request)

    leaving = CancelledWhileLeaving()
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, leaving)
    assert leaving.dequeued == [ident]
    assert state(checkpoints, ident) == ("cancelled", "cancelled", 0)
    assert leaving.calls == []


def test_a_cancel_while_a_release_leaves_the_merge_queue_for_missing_facts_ends_it(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #4907, point 6: a release request waits in the merge queue, well within its wait for facts
    (`executor._facts_limit`), and the look finds the facts of the release missing (`gate.FACTS_MISSING`), which takes
    it out of the queue to wait for them (`_out_of_queue`). The cancel comes while the writer takes it out. It ends
    `cancelled` in that pass and never goes back to wait as `facts_pending` with its mark. Red without the check of the
    cancel in `_out_of_queue`: it waited `facts_pending`, where a freeze never tested that check."""
    release = Reviewed(checkpoints)
    assert release.answer(release.ordered(gate.REQUIRED), "given") == (200, {})
    assert release.run(Engine(), Writer(answer="enqueued")) == ("queued", executor.ENQUEUED, 0)
    release.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    _unseen(release, "no merge")
    [(created,)] = release.desk.rows("SELECT created_at FROM hub.merge_request")
    assert release.hub.clock() < created + timedelta(seconds=executor.REVIEW_WAIT_SECONDS)  # within the wait
    reasons: list[str] = []
    out_of_queue = executor._out_of_queue

    def seen(*args: Any, **named: Any) -> str:
        reasons.append(args[4])
        return out_of_queue(*args, **named)

    monkeypatch.setattr(executor, "_out_of_queue", seen)

    @dataclass
    class CancelledWhileLeaving(Writer):
        """The writer takes the release out of the merge queue while the person cancels it; GitHub did not merge it."""

        def dequeue(self, request: Pinned) -> str | None:
            release.desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", request.id)
            return super().dequeue(request)

    leaving = CancelledWhileLeaving(answer="enqueued")
    assert release.run(Engine(), leaving) == ("cancelled", "cancelled", 0)
    assert reasons == [gate.FACTS_MISSING]  # the look found the facts missing, not a freeze or another reason
    assert (len(leaving.dequeued), leaving.calls) == (1, [])


def test_a_cancel_the_second_check_of_a_retry_sees_waits_for_the_late_merge(checkpoints: Checkpoints) -> None:
    """Follow-up of #4907, point 1: the first write's answer was unclear, the retry reads GitHub and finds no merge, and
    the person cancels during its assessment, so the second check sees the cancel; GitHub merges the first write after
    that read, and the hub's reader learns of it only after the check. The request waits for the hub's facts like `S`
    and ends `merged` with the commit the mirror names in the next pass, also without a writer. Red without the repair:
    the second check ended it `cancelled` at once and for good, although the pull request was merged."""
    engine, desk = Engine(), checkpoints.outbox.desk
    ident = queued(checkpoints, 3142, engine)
    first = Counted(answer="unclear")
    run(checkpoints, engine, first)
    assert state(checkpoints, ident) == ("queued", executor.UNCLEAR, 1)
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    engine.during = lambda: desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
    retry = Counted()
    run(checkpoints, engine, retry)
    assert state(checkpoints, ident) == ("queued", UNCONFIRMED, 1)
    engine.during = None
    merged_in_facts(checkpoints, 3142, commit="e" * 40)  # the first write landed; its delivery comes now
    off = Counted(on=False)
    later(checkpoints, DUE_AGAIN)
    run(checkpoints, engine, off)
    assert state(checkpoints, ident) == ("merged", None, 1)
    assert desk.rows("SELECT merge_sha FROM hub.merge_request WHERE id = %s", ident) == [("e" * 40,)]
    assert (len(first.calls), retry.reads, retry.calls, off.reads, off.calls) == (1, [ident], [], [], [])


@pytest.mark.parametrize("seen", ["look", "dequeue"])
def test_a_cancel_of_a_retry_in_the_merge_queue_waits_for_the_late_merge(checkpoints: Checkpoints, seen: str) -> None:
    """Follow-up of #4997: the first write's answer was unclear, and the retry put the pull request into GitHub's merge
    queue. The person cancels before the look (`look`), or while the writer takes it out for a freeze (`dequeue`).
    GitHub gives it back unmerged, but the first write may still land, so the request waits for the hub's facts like
    `S` and ends `merged` with the commit the mirror names, also without a writer. Red for `look` without the repair of
    #4997: it ended `cancelled` at once and for good."""
    engine, desk = Engine(), checkpoints.outbox.desk
    number = 3146 if seen == "look" else 3148
    ident = queued(checkpoints, number, engine)
    run(checkpoints, engine, Counted(answer="unclear"))
    assert state(checkpoints, ident) == ("queued", executor.UNCLEAR, 1)
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, Counted(answer="enqueued"))
    assert state(checkpoints, ident) == ("queued", executor.ENQUEUED, 1)

    def cancelled() -> None:
        desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)

    @dataclass
    class Leaving(Counted):
        """The writer takes the request out of the merge queue, in the case `dequeue` while the person cancels it."""

        def dequeue(self, request: Pinned) -> str | None:
            if seen == "dequeue":
                cancelled()
            return super().dequeue(request)

    if seen == "look":
        cancelled()
    else:
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
            desk.org,
            checkpoints.scene.admin.id,
        )
    leaving = Leaving()
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, leaving)
    assert state(checkpoints, ident) == ("queued", UNCONFIRMED, 1)
    assert (leaving.dequeued, leaving.calls) == ([ident], [])
    merged_in_facts(checkpoints, number, commit="e" * 40)  # the first write landed; its delivery comes now
    off = Counted(on=False)
    later(checkpoints, DUE_AGAIN)
    run(checkpoints, engine, off)
    assert state(checkpoints, ident) == ("merged", None, 1)
    assert desk.rows("SELECT merge_sha FROM hub.merge_request WHERE id = %s", ident) == [("e" * 40,)]
    assert (off.reads, off.calls) == ([], [])


def test_a_cancel_while_the_first_write_cannot_begin_ends_the_request(checkpoints: Checkpoints) -> None:
    """Follow-up of #4907, point 2: the first write of a request, no attempt before; the person cancels while the
    writer waits for its token, which does not come (`WriterError`), so nothing was sent. The request ends `cancelled`
    in that pass. Red without the repair: it went back as `writer_unavailable` with its mark, and without a writer no
    pass ever ended it."""
    engine, desk = Engine(), checkpoints.outbox.desk
    ident = queued(checkpoints, 3144, engine)

    @dataclass
    class CancelledWithoutToken(Counted):
        """A writer whose token does not come while the person cancels the request: nothing is sent."""

        def merge(self, request: Pinned, method: str) -> Written:
            desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", request.id)
            raise WriterError("token_unavailable")

    begun = CancelledWithoutToken()
    run(checkpoints, engine, begun)
    assert state(checkpoints, ident) == ("cancelled", "cancelled", 0)
    assert (begun.reads, begun.calls) == ([], [])


Wakes = list[tuple[str, dict[str, str]]]
"""Per wake of a job by a note: its name, and the state of every ended request another connection reads then."""


def _woken(release: Release, monkeypatch: pytest.MonkeyPatch) -> Wakes:
    """From now on every wake of the coordinator's step (`noted.wake`), with no note left of what came before."""
    found: Wakes = []

    def wake(name: str, after: float = 0.0) -> None:
        ended = release.desk.rows("SELECT id::text, state FROM hub.merge_request WHERE ended_at IS NOT NULL")
        found.append((name, {str(ident): str(state) for ident, state in ended}))

    monkeypatch.setattr(noted, "NOTED", noted.Noted())
    monkeypatch.setattr(noted, "wake", wake)
    return found


def _noted_once(release: Release, woken: Wakes, ident: str, state: str) -> None:
    """The end of the request woke the step once, after its commit, for exactly its pull request."""
    assert [(name, ended.get(ident)) for name, ended in woken] == [(noted.JOB, state)]
    assert noted.NOTED.take() == ([(UUID(repo_id(release.checkpoints, name=AGENT)), NUMBER)], [])


@pytest.mark.parametrize("ending", ["merged", "refused", "cancelled"])
def test_a_settled_request_wakes_the_step_after_its_commit(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """ADR-3487 point 5, every end of the job `personacts.settle`. Red before: nothing was noted, so the step waited for
    the sweep."""
    release = Release(checkpoints)
    if ending == "cancelled":
        mine, _device, _over = _cancelled_before_its_write(release)
    else:
        mine, _device = _refused_order(release, release.key.approve(release.text))
    if ending == "merged":
        release.merged_on_github()
    woken = _woken(release, monkeypatch)
    release.settle(settle.UNCLEAR if ending == "cancelled" else timedelta())
    assert _rows(release)[mine][0] == ending
    _noted_once(release, woken, mine, ending)


@pytest.mark.parametrize("way", ["stopped", "refused", "superseded", "proven"])
def test_a_request_an_approval_ends_wakes_the_step_after_its_commit(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """ADR-3487 point 5, every end before the person's own act: `requests._end_stopped`, both ends of
    `requests._end_refused`, and `requests._end_proven`. Red before: nothing was noted."""
    release = Release(checkpoints)
    if way == "superseded":
        ident, _device, _over = _cancelled_before_its_write(release)
    else:
        ident = _stopped(release)
        if way != "stopped":
            ident, _device = _refused_order(release, release.key.approve(release.text))
    envelope: Any = None
    if way == "proven":
        release.merged_on_github()
        over = ["merged_on_github"]
    else:
        over = list(release.own()["conditions"])
        envelope = release.sealed()
    signature = release.key.approve(release.text)
    woken = _woken(release, monkeypatch)
    status, body = release.approve(*over, rollout=way == "proven", sealed=envelope, signature=signature)
    assert (status, body["state"]) == (200, "ordered"), body
    state = {"stopped": "cancelled", "refused": "refused", "superseded": "cancelled", "proven": "merged"}[way]
    _noted_once(release, woken, ident, state)


def test_a_rolled_back_approval_wakes_no_step(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rollout of a second text ends the first text's waiting request `merged` (`requests._end_proven`) and is then
    refused `request_ordered`: the request is live again, so nothing is noted."""
    release = Release(checkpoints)
    _stopped(release)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    release.merged_on_github()
    _proposed(release)
    ends: list[Any] = []
    original = requests._end_proven

    def end_proven(connection: Connection, *args: Any, **named: Any) -> tuple[Any, ...] | None:
        row = original(connection, *args, **named)
        ends.append(row)
        return row

    monkeypatch.setattr(requests, "_end_proven", end_proven)
    woken = _woken(release, monkeypatch)
    answer = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    assert reason(answer) == (409, "conflict", "request_ordered")
    assert [str(row[0]) for row in ends] == [mine]  # it ended inside the transaction that was rolled back
    assert _rows(release)[mine][0] == "queued"
    assert (woken, noted.NOTED.take()) == ([], ([], []))


def test_a_rolled_back_settlement_wakes_no_step(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """The settlement fails after it ended the request: the end is rolled back and nothing is noted."""
    release = Release(checkpoints)
    mine, _device = _refused_order(release, release.key.approve(release.text))
    original = settle.settle

    def fails(connection: Connection, *args: Any) -> int:
        assert original(connection, *args) == 1
        raise RuntimeError("after the end")

    monkeypatch.setattr(settle, "settle", fails)
    woken = _woken(release, monkeypatch)
    with pytest.raises(RuntimeError, match="after the end"):
        release.settle()
    assert _rows(release)[mine][0] == "queued"
    assert (woken, noted.NOTED.take()) == ([], ([], []))


def test_the_model_of_the_table_takes_nothing_from_the_code() -> None:
    """Finding 6: the model of `test_uncertain_table.py` writes every deadline, reason and state of the table as its own
    literal, so a changed deadline or reason of the code fails there instead of moving the expectation along. Red
    before: it imported `executor.CONFIRM_SECONDS`, `LEASE_SECONDS`, `MERGE_UNCONFIRMED` and `requests.SUPERSEDED`."""
    tree = ast.parse((Path(__file__).parent / "test_uncertain_table.py").read_text())
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.extend(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
    assert [name for name in imported if name.startswith("agent_hub")] == []
