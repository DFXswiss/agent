"""The owner of a pull request a session of another device created (spec 16 section 18.6, decisions D-12 and D-13).

Every runner registers each pull request its sessions create at the hub (`contexts.prlinks`): an opaque tag
`HMAC(pk_e, {number, repo})` and a sealed body under the workgroup key `WK_e` whose additional data binds the
workgroup, epoch, tag, the task and the origin `device:<session_id>` (04-crypto.md section 4.11a). The hub sets the
task and session of such a link itself from the registering device's own session and can neither compute a tag nor
move a link. `HubPulls.find(repo, number, org_id)` reads that link back on any device of the workgroup:

1. for every workgroup the device is assigned to (`OrgBook.assignments`) - only those of the repository's
   organization when the controller names it, so other organizations see no read rows - and every epoch of it whose
   key the device holds (`runner.scope_key`, newest first) it computes the tag and asks
   `GET /v1/device/pr-links/{wg}/{epoch}/{tag}`, up to `ASKED_AT_ONCE` of them at the same time;
2. a link counts only when a session registered it (`session_id` set, `linked_by` empty: a person's link is no
   creation by the platform, D-12) and its sealed body opens with that epoch's key under the origin
   `device:<session_id>` and the row's task, names exactly this repository and number (`open_pr_link_body` recomputes
   the tag) and is not sealed as adopted (the session's `github.create_pull_request` found the pull request open
   already, `contexts.prlinks`). Every candidate link is read; a link sealed as adopted vetoes the links of the same
   session under older epochs, which were sealed before CI-02 (the runner registers its adopted links once more after
   the update, migration `0070_adopted_pr_links`; the hub replaces the body of the same epoch and tag, a rotated epoch
   gets a link of its own). A link of that session under a newer epoch counts only where the hub has the session's row
   as the creator (`opened_as` `created`, contracts/changes/PR-LINK-OPENED-AS.md): an undecided find is registered as
   adopted and, once it is decided to be the session's creation, again under the key of that time
   (`operations.creations`), while later work on the pull request (`github.merge_base`) makes a link as well. A link
   whose session only adopted the pull request or worked on it by the hub's rows never counts, whatever its body says;
   without that answer (an older hub, or no row) it counts unless the session has a link sealed as adopted or, where an
   older hub answered beside a newer one (a rolling start), another answer says that it did not create it. In the same
   way `created` of a hub that does not say that it regards GitHub's ID of the pull request (no `opened_as_by_id`)
   counts only where no answer of one that does names the session; where that alone decides, or an older hub's answer
   without `opened_as` stands against it, the lookup ends as one the hub did not answer (below) and is asked again
   until the newer hub answers both links. The adopted mark does not veto the link of another session that created the
   pull request (after a key rotation the creator's link and an adopter's link lie under different epochs). A link
   without a body (registered by an older runner) authenticates no task and does not count;
3. the owner is the workgroup's organization (from the verified logs of `OrgBook.assignments`), the workgroup, the
   task and the session: the session bears the runtime of the checks (D-13), wherever it runs.

`404 not_found` of the hub is "no link under this tag"; any other refusal or a transport failure ends the lookup with
`LinkRefused("hub_unavailable")`, so the controller asks again on its next poll instead of refusing the pull request.
The creating device registers its link a few seconds after the operation, later after a hub outage (with backoff), so
"no link" is not final at once: the controller asks again on every poll for `ci.bounds.LINK_WAIT_S` after the pull
request was opened and refuses only then (spec 16 section 18.6). No link is kept between lookups: the session that
registered a link may seal its body again (an adopted pull request, CI-02), so every lookup reads the links anew; the
controller asks once per head. Only that a newer hub said that a session did not create the pull request is kept for
`DENIED_S`, so a later lookup that only older hubs answer does not take the session for it. Log lines carry IDs and
codes only, never the repository.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from agent_runner.ci.area import Owner
from agent_runner.ci.link import LinkRefused
from agent_runner.crypto import context as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/pr-links/{wg}/{epoch}/{tag}"
ASKED_AT_ONCE = 8
"""The links of one lookup asked at the hub at the same time."""
DENIED_S = 3600.0
"""How long the answer of a hub that regards GitHub's ID that a session did not create a pull request outweighs that of
one that does not: longer than a rolling start, and it ends by itself where the hub was set back."""


class _Adopted(Exception):
    """A link sealed as adopted by `session`: no link of that session under this epoch or an older one names a creator,
    and one under a newer epoch only with the session's row as the creator."""

    def __init__(self, session: str) -> None:
        super().__init__(session)
        self.session = session


class Hub(Protocol):
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]: ...


class Book(Protocol):
    def assignments(self) -> list[tuple[str, str]]: ...


@dataclass
class HubPulls:
    """The hub's links of the device's workgroups (module docstring)."""

    hub: Hub
    db: Any
    storage_key: bytes
    book: Book
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    denied: dict[tuple[tuple[str, int], object], float] = field(default_factory=dict)
    """When a hub that regards GitHub's ID last said of a pull request's session that it did not create it (`_sure`)."""

    async def _keys(self, wg: str) -> list[tuple[int, bytes]]:
        async with self.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT epoch FROM runner.scope_key WHERE scope = 'wg' AND scope_id = %s ORDER BY epoch DESC", (wg,)
            )
            epochs = [int(row[0]) for row in await cursor.fetchall()]
            keys: list[tuple[int, bytes]] = []
            for epoch in epochs:  # each slot was just listed, so its key is there
                keys.append((epoch, cast(bytes, await load_scope_key(conn, self.storage_key, "wg", wg, epoch))))
            return keys

    async def _row(self, wg: str, epoch: int, tag: str) -> dict[str, object] | None:
        try:
            return await self.hub.request("GET", TARGET.format(wg=wg, epoch=epoch, tag=tag))
        except HubRefusal as refused:
            if refused.code == "not_found":
                return None
            self.log(f"runner.ci pull_lookup_failed code={refused.code}")
        except HubTransportError as failed:
            self.log(f"runner.ci pull_lookup_failed {failed.describe()}")
        raise LinkRefused("hub_unavailable")

    def _owner(self, row: dict[str, object], scope: tuple[str, str, int], key: bytes, tag: str) -> Owner | None:
        org, wg, epoch = scope
        task, session, sealed = row.get("task_id"), row.get("session_id"), row.get("sealed")
        if not isinstance(task, str) or not isinstance(session, str) or row.get("linked_by") is not None:
            return None  # a person's link (D-12) or a row that does not fit
        try:
            _repo, _number, adopted = crypto.open_pr_link_body(
                crypto.pr_link_body_key(key),
                crypto.pr_link_key(key),
                wg_id=wg,
                epoch=epoch,
                tag=tag,
                task_id=task,
                origin=f"device:{session}",
                sealed=sealed,
            )
        except CryptoError as refused:
            self.log(f"runner.ci pull_link_refused wg_id={wg} epoch={epoch} code={refused.code}")
            return None
        if adopted:  # the session found the pull request open already: it did not create it (D-12)
            self.log(f"runner.ci pull_link_adopted wg_id={wg} epoch={epoch}")
            raise _Adopted(session)
        return Owner(org, wg, task, session)

    def _sure(self, pull: tuple[str, int], said: Iterable[tuple[object, object, bool]]) -> set[object]:
        """The sessions a hub that regards GitHub's ID of the pull request spoke of, by the answers of this lookup or as
        no creator within `DENIED_S` before it (`denied`): what another hub answers alone decides nothing for them."""
        now = self.clock()
        self.denied = {key: at for key, at in self.denied.items() if now - at < DENIED_S}
        answers = [(session, opened_as) for session, opened_as, by_id in said if by_id]
        creators = {session for session, opened_as in answers if opened_as == "created"}
        for session, _opened_as in answers:
            if session in creators:
                self.denied.pop((pull, session), None)
            else:
                self.denied[pull, session] = now
        return {session for session, _opened_as in answers} | {session for of, session in self.denied if of == pull}

    async def find(self, repo: str, number: int, org_id: str | None = None) -> Owner | None:
        """The owner of pull request `number` of `repo` that a session of the workgroup created (module docstring);
        with `org_id` only the workgroups of that organization are asked."""
        pull = (repo.lower(), number)
        asked: list[tuple[tuple[str, str, int], bytes, str]] = []
        for org, wg in self.book.assignments():
            if org_id is not None and org != org_id:
                continue
            for epoch, key in await self._keys(wg):
                asked.append(((org, wg, epoch), key, crypto.pr_link_tag(crypto.pr_link_key(key), *pull)))
        gate = asyncio.Semaphore(ASKED_AT_ONCE)

        async def row_of(wg: str, epoch: int, tag: str) -> dict[str, object] | None:
            async with gate:
                return await self._row(wg, epoch, tag)

        # together: one after the other, the waits of a slow hub added up past the controller's bound (2026-12-31)
        rows = await asyncio.gather(*(row_of(wg, epoch, tag) for (_org, wg, epoch), _key, tag in asked))
        owners: list[tuple[int, Owner, bool]] = []
        adopted: dict[str, int] = {}
        # what the hub's rows say of each session, whichever epoch's link says so: the creator, or anything else
        said = [
            (row.get("session_id"), row.get("opened_as"), row.get("opened_as_by_id") is True)
            for row in rows
            if row is not None and row.get("opened_as") is not None
        ]
        named = {session for session, _opened_as, _by_id in said}
        # a hub that regards GitHub's ID of the pull request outweighs one that does not say so: that one may take the
        # creation of an older pull request of the number for this one's
        sure = self._sure(pull, said)
        created = {
            session for session, opened_as, by_id in said if opened_as == "created" and (by_id or session not in sure)
        }
        for (scope, key, tag), row in zip(asked, rows, strict=True):
            if row is None:
                continue
            try:
                owner = self._owner(row, scope, key, tag)
            except _Adopted as mark:
                adopted[mark.session] = max(scope[2], adopted.get(mark.session, 0))
                continue
            if owner is not None:
                # nothing said of the link: by a hub that knows the answer (null), or by an older one, whose silence
                # counts only where no other answer of this lookup names the session
                silent = row["opened_as"] is None if "opened_as" in row else owner.session_id not in named | sure
                owners.append((scope[2], owner, silent))

        def creates(epoch: int, owner: Owner, *, silent: bool) -> bool:
            """Whether the link names its session as the creator. An adopted mark vetoes the links its own session
            registered before it (one sealed before CI-02 under an older epoch), never the creation of another session;
            a later one of its session needs the session's row as the creator (a find decided to be the session's
            creation after a rotation of the key)."""
            if owner.session_id in created:
                return epoch > adopted.get(owner.session_id, 0)
            return silent and owner.session_id not in adopted

        first = next((owner for epoch, owner, silent in owners if creates(epoch, owner, silent=silent)), None)
        # a creation only such an older hub names, or does not rule out (no `opened_as`), against the answer of a newer
        # one: the links may be of one pull request, whose creator it is, or of an older one of the number; once the
        # newer hub answers both, it says which
        claimed = {session for session, opened_as, _by_id in said if opened_as == "created"}
        unsaid = {row.get("session_id") for row in rows if row is not None and "opened_as" not in row}
        contested = ((claimed | unsaid) & sure) - created
        if (first is None or first.session_id not in created) and any(
            owner.session_id in contested and epoch > adopted.get(owner.session_id, 0)
            for epoch, owner, _silent in owners
        ):
            self.log("runner.ci pull_link_undecided")
            raise LinkRefused("hub_unavailable")
        if first is not None:
            self.log(f"runner.ci pull_found source=hub task_id={first.task_id} session_id={first.session_id}")
        elif owners:
            self.log(f"runner.ci pull_link_no_creator links={len(owners)}")
        return first
