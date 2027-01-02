"""The requests that make an admin of an organization (`agent_hub.orgs.appoint`), for the suites of the steps of the
person."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.invites.support import expires_in, package_of
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.orgs.test_admit import Anchors
from tests.platform.hub.orgs.test_admit import _admit as add_admit
from tests.platform.hub.orgs.test_admit import _wraps as admit_wraps

APPOINTING = ("invite", "admit", "role")
"""The three entries that make an admin of an organization (`agent_hub.orgs.appoint`)."""


class Appointment:
    """The scene's admin makes an admin with an entry of `kind`; `body` is the request, sent byte for byte again. `by`:
    who signs the entry, the admin or an agent of the admin with its own identity (`orgs.append.authored`)."""

    def __init__(self, checkpoints: Checkpoints, kind: str, role: str = "admin", by: Actor | None = None) -> None:
        scene = checkpoints.scene
        admin, draft = scene.admin, scene.draft
        author = by or admin
        self.draft, self.kind = draft, kind
        self.owner, self.hub = admin, checkpoints.outbox.hub
        self.path = f"/v1/orgs/{draft.id}/{'invites' if kind == 'invite' else 'log'}"
        if kind == "invite":
            found = draft.invite(author, role=role, expires=expires_in(draft.world, 3600))
            self.body: dict[str, Any] = {
                "entry": draft.entries[-1],
                "package_ct": package_of(draft, found, [draft.default_wg]),
            }
            return
        wraps: list[dict[str, Any]] = []
        if kind == "admit":
            with self.hub.pool.connection() as connection:  # every runner of the org reads `admit`
                connection.execute("UPDATE hub.device SET features = array_append(features, 'log.admit')")
            anchors = Anchors(draft.world)
            by_seq, seq = anchors.certify(admin), anchors.certify(scene.stranger)
            add_admit(draft, author, by_seq, scene.stranger, seq, role=role)
            wraps = admit_wraps(draft, author, scene.stranger)
        else:
            draft.add("role", author, subject=scene.writer.id, role=role)
        self.body = {"expected_seq": draft.submitted, "entries": draft.pending(), "wraps": wraps, "events": []}

    def send(self, client: Any) -> Any:
        return client.post(self.path, json=self.body)

    def appended(self) -> int:
        """How many entries of this request the organization's log holds."""
        query = "SELECT count(*) FROM hub.membership_entry WHERE org_id = %s AND seq >= %s"
        with self.hub.pool.connection() as connection:
            found = connection.execute(query, (UUID(self.draft.id), self.draft.submitted)).fetchone()
        assert found is not None
        return int(found[0])
