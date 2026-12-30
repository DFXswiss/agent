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
6. The model of the table test took deadlines and reasons from the code under test."""

from __future__ import annotations

import ast
import base64
import re
import struct
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.keys import P256_ORDER
from agent_hub.deploy import sshsig
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.test_uncertain_table import _rows, _stopped
from tests.platform.hub.personacts.support import mirrored, reason
from tests.platform.hub.personacts.test_release_own import AGENT, MERGED, OTHER, Release
from tests.platform.hub.release.support import HEAD, NUMBER, release_pull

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
    """Finding 1, the stored approvals: the migration's parse of a stored signature (`release_gesture_r`, the gestures
    of the approvals before it) gives the `r` the hub keeps for it, in every encoding. The owner runs the migrations,
    so the owner's connection holds the migration's temporary function."""
    release = Release(checkpoints)
    _stopped(release)
    used = _signature(release)
    _refused_order(release, used)
    function = re.search(r"CREATE FUNCTION pg_temp\.release_gesture_r.*?\$\$;", MIGRATION.read_text(), re.DOTALL)
    assert function is not None
    [(kept,)] = release.desk.rows("SELECT gesture FROM hub.release_gesture")
    with owner.transaction(force_rollback=True):
        owner.execute(function.group(0).replace("{{", "{").replace("}}", "}"))
        for how in ("same", "wrap", "pad", "flip"):
            text = used if how == "same" else encoded(used, how)
            row = owner.execute("SELECT pg_temp.release_gesture_r(%s)", (text,)).fetchone()
            assert row is not None
            assert bytes(row[0]) == bytes(kept), how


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
