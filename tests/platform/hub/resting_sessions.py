"""The devices of the hub tests report each rest of a main session (ADR-4681 section 8): the hub closes no task before
its device said that git holds every file and that no terminal is attached.

Many tests end a turn as a mere scene and expect the close that follows. `FIXTURES` stands in for the report every
updated runner sends after the turn's checkpoint: a trigger in the test database of a hub (`scene_db`) that completes
the session's row for a transition into a rest. A test of the rule itself takes it away with `unreported`."""

from __future__ import annotations

from typing import Any

import psycopg

FIXTURES = """
CREATE FUNCTION hub.fixture_rest() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
  UPDATE hub.session s SET rest_seq = n.seq, rest_workspace = 'git', rest_terminal = false, rest_at = n.received_at
    FROM (SELECT DISTINCT ON (session_id) session_id, seq, received_at FROM new_rows
      WHERE state IN ('idle', 'suspended', 'stopped', 'failed') ORDER BY session_id, seq DESC) n
    WHERE s.id = n.session_id AND s.depth = 0;
  RETURN NULL;
END $$;
CREATE TRIGGER fixture_rest AFTER INSERT ON hub.session_transition REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fixture_rest();
"""
REPORTED = (
    "rest_seq = (SELECT max(t.seq) FROM hub.session_transition t WHERE t.session_id = s.id),"
    " rest_workspace = 'git', rest_terminal = false, rest_at = now()"
)
"""The same report for a scene that sets the state of a session `s` itself, without a transition: what its `UPDATE` of
`hub.session s` sets beside the state. The session has at least one transition."""


def unreported(owner: psycopg.Connection[Any]) -> None:
    """The devices report nothing by themselves (module docstring); `owner` as the owner or the superuser."""
    owner.execute("DROP FUNCTION hub.fixture_rest() CASCADE")
    owner.commit()
