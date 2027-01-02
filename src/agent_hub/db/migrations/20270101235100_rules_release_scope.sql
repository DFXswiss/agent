-- 20270101235100_rules_release_scope: for which base and at which state of its head a release of rules documents was given (ADR-4767)
-- requires: 20261231140500_rules_release
--
-- `hub.rules_release` names the head a person released. A pull request that is moved to another base, or whose head
-- leaves the released commit and comes back to it, still matches that row. `hub.rules_release_scope` keeps what the
-- release was given for besides: the base, and the generation of the head, a number in the row of the pull request
-- that every new head raises (`hub.core_pull.head_generation`, migration 20270102060200_core_pull_head_generation). A
-- release counts only through a row whose base and generation are the present ones
-- (`agent_hub.automerge.rulesrelease`). The same person may release the same head again after it came back: that adds a
-- row here and changes none.
--
-- Additive: the previous hub code neither reads nor writes the table. A release without a row here, one of before this
-- migration or of the previous hub code, counts for nothing, and its person gives it again.

CREATE TABLE hub.rules_release_scope (
  release_id       uuid        NOT NULL REFERENCES hub.rules_release (id),
  base             text        NOT NULL CHECK (octet_length(base) BETWEEN 1 AND 255),
  head_generation  integer     NOT NULL CHECK (head_generation >= 0),
  org_id           uuid        NOT NULL,
  released_at      timestamptz NOT NULL,
  PRIMARY KEY (release_id, base, head_generation)
);

REVOKE ALL ON hub.rules_release_scope FROM PUBLIC;
GRANT SELECT, INSERT ON hub.rules_release_scope TO {writer};
