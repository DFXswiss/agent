-- 20261222193000_pr_link_pull: the hub keeps the pull request of a linked tag in the clear and its own read of its state (ADR-1316 D-2)
-- requires: 20261221213001_pr_watch_pull
-- requires: 20261214110324_core_pulls
--
-- ADR-1316 decision D-2: the hub's coordination covers every repository the hub's Apps are installed on, and the hub
-- stores the repository and the number of every linked pull request in the clear. This migration builds the smallest
-- part of it (`agent_hub.pulls.linked`): a pull request of a link whose task was closed leaves the open list once it
-- ended, whatever repository it is in. Nothing of the coordination of the core repositories (merge, text, Ready,
-- reviews) is extended.
--
-- `hub.pr_link_pull` names the pull request of one opaque tag of a workgroup epoch (the key of `hub.pr_link`,
-- 04-crypto.md section 4.11a): its organization, `repo` (`owner/name` in lower case) and `number`, who named it -
-- `device` (a device's involvement row of ADR-650 that carries `pull`, ADR-1137 section 6; `named_by` its session) or
-- `member` (a member with write access who opened the link with the workgroup key, `agent-platform pr name`;
-- `named_by` the user) - and when. A tag can be named before any link has it (an involvement row of a pull request no
-- link names yet), so there is no foreign key to `hub.pr_link`; the rows of a link are found by its key.
--
-- The hub's own state of the pull request, written only by the hub's synchronizer (KONZEPT E-93): `state` (`open`,
-- `merged`, `closed`) with GitHub's `updated_at` of it (`github_at`, a later read or delivery never sets an older one)
-- and the hub's time of that read or delivery (`read_at`); both null while the hub never read it. A read that failed
-- keeps the last state and records only `read_error` (a code, never GitHub's text: the App client's code as the reader
-- records it in `hub.core_repo.read_failure`, `not_installed`, `not_configured` without an App, `failed` before GitHub
-- named the installation's repositories once) and `tried_at`: a failed read is never
-- taken as an end, and while `read_error` is set a stored `merged` or `closed` does not count either (it may be
-- outdated; a stored `open` still counts, it only opens a settled link again). A read a hold of the budget kept from
-- GitHub records `rate_limited` with the time the budget reads again (`read_reset_at`). A pass's claim leaves its own
-- mark on the rows it reads (`claim_id`); every accepted answer, a read's or a delivery's, removes the mark and the
-- cause in the same statement (a rejected older answer changes nothing), and a failure or a hold writes `read_error`
-- only where its own claim's mark is still on the row - no clock of the hub decides that, so a failure never hides an
-- answer that arrived after its claim, and a later claim's mark makes an earlier claim's slow failure write nothing.
-- The open list shows the cause with the link (`agent_hub.contexts.watch.untold`, reason `reader`). A pull request the
-- hub's reader holds current (a `hub.core_pull` row of its number, the reader `ok` without a read error or failure,
-- `agent_hub.pulls.held`) is not read by the job: its state is the reader's; every other one, also of a core
-- repository, is the job's own read.
--
-- The hub deletes no row (E-66); an overwritten row is kept in `hub.row_history` by the trigger, but for an update
-- that only moves the times of a read or the mark of a claim (`read_at`, `tried_at`, `claim_id`, its bump columns).
--
-- Settled by itself after the deploy: every link whose tag a device's involvement row already named to the hub for a
-- core repository (`hub.core_pull_task` under the row's own ID, ADR-1137 section 6) is named here once, from that
-- record of the hub; other links are named by the next involvement row of their pull request or by a member.

CREATE TABLE hub.pr_link_pull (
  wg_id      uuid        NOT NULL,
  epoch      integer     NOT NULL CHECK (epoch >= 1),
  tag        text        NOT NULL CHECK (length(tag) = 43 AND tag ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  org_id     uuid        NOT NULL,
  repo       text        NOT NULL CHECK (repo ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  number     integer     NOT NULL CHECK (number > 0),
  source     text        NOT NULL CHECK (source IN ('device', 'member')),
  named_by   uuid        NULL,
  named_at   timestamptz NOT NULL,
  state      text        NULL CHECK (state IN ('open', 'merged', 'closed')),
  github_at  timestamptz NULL,
  read_at    timestamptz NULL,
  read_error text        NULL
    CHECK (read_error IN ('unauthorized', 'forbidden', 'not_found', 'rate_limited', 'unavailable', 'timeout',
      'unreachable', 'invalid_answer', 'refused', 'not_installed', 'not_configured', 'failed')),
  tried_at   timestamptz NULL,
  read_reset_at timestamptz NULL CHECK (read_reset_at IS NULL OR read_error = 'rate_limited'),
  claim_id   uuid        NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  CONSTRAINT pr_link_pull_read CHECK ((state IS NULL) = (read_at IS NULL) AND (state IS NULL) = (github_at IS NULL))
);
CREATE INDEX pr_link_pull_number ON hub.pr_link_pull (repo, number);

CREATE TRIGGER pr_link_pull_history AFTER UPDATE OR DELETE ON hub.pr_link_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '', 'read_at,tried_at,claim_id');

-- The job of this change clears columns of a link's watch row that the row history did not watch: the settling drops
-- the device's `reason`, and a member's other number clears `reason`, `conflict_at`, the core pull request a report
-- named (`repo_id`, `number`) and the judgement of its text (`text_codes`, `text_at`). So that no cleared value is lost
-- (E-66), the history of `hub.pr_link_watch` watches these columns too (`agent_hub.storage.history`).
DROP TRIGGER pr_link_watch_history ON hub.pr_link_watch;
CREATE TRIGGER pr_link_watch_history AFTER UPDATE OR DELETE ON hub.pr_link_watch
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '',
    'state,conflict_key,conflict_since,told_key,told_at,told_session_id,reason,conflict_at,repo_id,number,text_codes,text_at',
    '');

REVOKE ALL ON hub.pr_link_pull FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_pull TO {writer};

-- `hub.installation_reach`: the repositories an organization's installation reaches as GitHub last answered
-- (`GET /installation/repositories`), kept by the hub's synchronizer (the job `pulls.linked`, KONZEPT E-93) so that
-- `GET /v1/device/core-repos` answers from this database: `repos` (`owner/name` in lower case, sorted), the hub's
-- time of that answer (`read_at`, null before the first) and of the newest failed ask (`failed_at`, null before the
-- first). A failed ask keeps the last answer, and an older answer never replaces a newer one; the route names these repositories only while `read_at` is fresh
-- (`agent_hub.pulls.tasks.INSTALLED_FRESH_S`). One row per organization, overwritten, never deleted (E-66): the row
-- history keeps an earlier list, but not a change of the two times alone (bump columns).
CREATE TABLE hub.installation_reach (
  org_id    uuid        PRIMARY KEY,
  repos     text[]      NOT NULL,
  read_at   timestamptz NULL,
  failed_at timestamptz NULL
);

CREATE TRIGGER installation_reach_history AFTER UPDATE OR DELETE ON hub.installation_reach
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '', 'read_at,failed_at');

REVOKE ALL ON hub.installation_reach FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.installation_reach TO {writer};

INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)
SELECT DISTINCT ON (i.wg_id, i.epoch, i.tag) i.wg_id, i.epoch, i.tag, x.org_id, r.full_name, x.number, 'device',
  i.session_id, i.created_at
FROM hub.pr_involvement i
JOIN hub.core_pull_task x ON x.id = i.id
JOIN hub.core_repo r ON r.id = x.repo_id
WHERE r.full_name ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$' AND x.number > 0
ORDER BY i.wg_id, i.epoch, i.tag, i.at DESC, i.id DESC;
