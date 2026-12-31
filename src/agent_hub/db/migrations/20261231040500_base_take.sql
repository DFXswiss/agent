-- 20261231040500_base_take: the hub takes the base into a finished pull request (ADR-1660 section 4)
-- requires: 20261230215100_merge_request_one_rollout_record
--
-- `hub.base_take`: one row per merge of the base branch into the head of a pull request the merge executor ordered at
-- GitHub (`agent_hub.merging.basetake`), written and committed before the call, so a crash or a lost answer never sends
-- it twice: at most one per head and base tip (`base_take_once`), at most three in a row until somebody pushes
-- (`round`). GitHub merges the tip of the moment of the call, so `base_tip` names the judged one. `common` names the
-- files both sides changed (the first 20), `own` every file of the pull request (null where it has more than 300):
-- while the row holds the place of its base (`held_until`), a waiting request of the same base that changes one of them
-- waits. `state` is `sent` from the start, `unsent` where the call provably wrote nothing (the same row is then sent
-- again), and `refused` with GitHub's class of refusal.
--
-- `hub.merge_request.waits_for`: the row a queued request waits for - its own or the one that holds the place -, so the
-- executor leaves it out of its pass by that key without a statement of its own; null again with its next claim.
-- `facts_since`: from when the 30 minutes a request waits for the hub's facts of its head count after such a wait, null
-- for one that never waited so (it counts from its creation). `base_since`: from when the 30 minutes a request waits for
-- a base merge that cannot be ordered yet count (a state that does not read, somebody else's work on the branch, a call
-- GitHub does not take), null while it waits for none of these.
--
-- Paths and SHAs are no copy of code (E-67). Never deleted (E-66); every overwrite is kept by `hub.keep_row()`.
-- `pull_id` references `hub.core_pull`; the other IDs are plain. Additive: the previous hub code neither reads nor
-- writes any of it.

CREATE TABLE hub.base_take (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  pull_id     uuid        NOT NULL REFERENCES hub.core_pull (id),
  request_id  uuid        NOT NULL,
  repo        text        NOT NULL CHECK (repo ~ '^[a-z0-9._-]{{1,100}}/[a-z0-9._-]{{1,100}}$'),
  number      integer     NOT NULL CHECK (number > 0),
  base        text        NOT NULL CHECK (octet_length(base) BETWEEN 1 AND 255 AND base NOT IN ('staging', 'main')),
  head_sha    text        NOT NULL CHECK (head_sha ~ '^[0-9a-f]{{40}}$'),
  base_tip    text        NOT NULL CHECK (base_tip ~ '^[0-9a-f]{{40}}$'),
  merge_base  text        NOT NULL CHECK (merge_base ~ '^[0-9a-f]{{40}}$'),
  common      text[]      NOT NULL CHECK (cardinality(common) BETWEEN 1 AND 20),
  own         text[]      CHECK (cardinality(own) BETWEEN 1 AND 300),
  round       integer     NOT NULL CHECK (round BETWEEN 1 AND 3),
  state       text        NOT NULL CHECK (state IN ('sent', 'unsent', 'refused')),
  reason      text        CHECK (reason ~ '^[a-z_]{{1,40}}$'),
  taken_at    timestamptz NOT NULL,
  held_until  timestamptz NOT NULL,
  CHECK ((state = 'sent') = (reason IS NULL)),
  CHECK (held_until > taken_at)
);

-- one call per head and base tip; also the rounds of a head
CREATE UNIQUE INDEX base_take_once ON hub.base_take (pull_id, head_sha, base_tip);
-- the takes that may hold the place of a base
CREATE INDEX base_take_place ON hub.base_take (org_id, repo, base, held_until) WHERE state = 'sent';

REVOKE ALL ON hub.base_take FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.base_take TO {writer};

CREATE TRIGGER base_take_history AFTER UPDATE OR DELETE ON hub.base_take
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

ALTER TABLE hub.merge_request ADD COLUMN waits_for uuid;
ALTER TABLE hub.merge_request ADD COLUMN facts_since timestamptz;
ALTER TABLE hub.merge_request ADD COLUMN base_since timestamptz;

-- the newest merge of the hub into a base: a state of the base read before it is old (`basetake._STATE`)
CREATE INDEX merge_request_merged_base ON hub.merge_request (org_id, repo, base, ended_at DESC) WHERE state = 'merged';
