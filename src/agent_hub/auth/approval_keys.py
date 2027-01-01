"""The active approval keys of a person: the one definition the hub offers, verifies and counts approvals with (ADR-849
section 5 and ADR-1821 section 2, both as amended on 2026-12-26).

A person approves with the passkey they sign in with. An active approval key of a person is one of

- their sign-in passkeys that are not removed (`hub.passkey`, `removed_at IS NULL`): nothing is registered or copied for
  it, the hub uses the public key it holds since the registration;
- their dedicated approval passkeys that are not retired (`hub.approval_passkey`, `retired_at IS NULL`).

A credential is never in both tables (`auth.register`, `auth.approval_passkeys.finish`), so a credential ID names at
most one key. Being active is not enough: a key counts only once the receiving device allowlists it (`release.gate`).

The person's agent with full access approves with its own signing key (`auth.approval_agent`, ADR-5312). That key is
no key of the person and stands in neither table: an approval it gave names the agent (`OF_AGENT`, `COUNTS`).

Every reader takes the key with `active_key`: two probes of the tables' primary keys. It stands in a correlated
subquery (`EXISTS`, `LATERAL`) or alone, never in a join of its own: PostgreSQL gives the condition of a join to no
branch of a `UNION ALL` with conditions and would read both tables in full.

`usable` is the last condition, checked in the process: both tables hold 65 bytes beginning with 04 (their CHECK), and a
registration stores ES256 keys on P-256 only (`agent_core.passkey.webauthn`), so what is left is a value that is no
point of the curve. No signature verifies with it; it is neither offered nor accepted.
"""

from __future__ import annotations

from agent_core.passkey.encoding import p256_point_valid


def active_key(credential: str, person: str) -> str:
    """The statement for the public key of the active approval key `credential` of `person`: both are SQL expressions of
    this code (a column of the outer statement or a placeholder), never a value."""
    return (
        f"SELECT d.public_key FROM hub.approval_passkey d WHERE d.credential_id = {credential}"
        f" AND d.user_id = {person} AND d.retired_at IS NULL"
        f" UNION ALL SELECT s.public_key FROM hub.passkey s WHERE s.credential_id = {credential}"
        f" AND s.user_id = {person} AND s.removed_at IS NULL"
    )


OF_APPROVAL = active_key("a.credential_id", "a.person_id")
"""The key of a stored approval `a` (`hub.release_approval`) while it is an active approval key of its person."""

OF_AGENT = (
    "SELECT g.sig_pub FROM hub.agent g WHERE g.id = a.agent_id AND g.user_id = a.person_id AND g.state = 'active'"
    " AND g.gen IS NOT DISTINCT FROM a.agent_gen AND g.approval_key_at IS NOT NULL"
    " AND g.approval_key_retired_at IS NULL"
)
"""The key of a stored approval `a` that an agent with full access gave on its own proof (`a.agent_id`, ADR-5312),
while that agent is active with the generation the approval names and its key is still its approval key: one probe of
the primary key of `hub.agent`. The revocation of the agent ends the approval by this condition."""

COUNTS = f"CASE WHEN a.agent_id IS NULL THEN EXISTS ({OF_APPROVAL}) ELSE EXISTS ({OF_AGENT}) END"
"""Whether the key of a stored approval `a` is still active: the person's passkey, or the key of the agent that gave
it. An approval of an agent is told by its `agent_id`, never by a look at the tables of passkeys."""


def usable(point: bytes) -> bool:
    """The stored public key is a point of P-256 (module docstring)."""
    return p256_point_valid(point)
