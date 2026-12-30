-- 20261229161742_pull_record_pull_head_read: a read of GitHub moves the kept head of a pull request outside the core
-- repositories, so a review record of its true head is not refused as stale (ADR-4405)
-- requires: 20261224121328_pull_record_pull_merge
--
-- - `head_read_at`: the start of the newest read of the hub's own reader that named the head the row keeps; null until
--   one did.
-- - `head_seen_at`: when the hub accepted the session's read that moved the row to its head; null without one. It is
--   apart from `head_at`, which makes the row due for a read of the hub (`pull_record_pull_changed`): the read a
--   verdict names moves no row's turn.
-- - `head_confirmed_at`: when the hub accepted the newest session's read that named the head the row kept already; null
--   without one. A read older than it moves no row, so a verdict that comes late never brings an older head back. It is
--   apart from `head_seen_at`, for it moved nothing, and makes no row due for a read or a comparison.
-- - `head_moved_at`: the start of the hub's own read that moved the row to its head, or confirmed one a session's read
--   alone had named; null without one. `head_at` stays the time of the newest operation of the platform that registered
--   the row (created, adopted, pushed, rebased), as before, so a registration that arrives late never loses to a read,
--   on a row from before this migration and beside the previous hub code as well.
-- - `left_read_at`: the newest of these four times the row has lost with a head it left. It says nothing of the kept
--   head and only orders the reads: none older than it moves the row. These four name no head of their own, so the
--   trigger `pull_record_pull_left` empties them in the very write that changes `head_sha`, also one of the previous
--   hub code, which knows none of them: what a read said of one head never speaks for another.
-- - `registered_at`: the time of the newest registration while a session's read alone names the head; null otherwise.
--   `head_at` is then 1970, so the previous hub code, which compares the reviews of every row with a `head_at` within a
--   day, reads nothing from GitHub because of a verdict. The trigger `pull_record_pull_registered` compares a
--   registration of the previous hub code with `registered_at`: one that ended no later changes nothing, as its own
--   condition on `head_at` says, and a newer one takes the row and puts its time into `head_at`.
-- - `noted_by`: the operation of the newest registration. Its row of `hub.pr_involvement` carries the opaque tag of the
--   pull request, by which a session's read of the same pull request is known; null on a row from before this column.
-- - `head_observed`, `head_observed_at`: the head and the time of the hub's newest read that showed one, kept when a
--   read that failed or showed none empties `facts`; null until then, while `facts` and `read_at` say it themselves.
--   The trigger `pull_record_pull_observed` writes them, so a read of the previous hub code, beside this one or after a
--   rollback, is kept as well: no session's read older than it moves the row.
-- - `pull_record_pull_head_named`: the rows by the time a registration or the hub's own read named their head, for the
--   comparison of new heads (ADR-2930). `pull_record_pull_head_at` stays for the previous hub code.
--
-- Nullable columns without a default rewrite no row, and the previous hub code writes and reads as before. The three
-- triggers change only the row being written, before it is written, so none of them starts another. The history trigger
-- is made anew so a read that only confirms the head, the hub's or a session's, keeps no version, as for `read_at`;
-- nothing is deleted.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN head_read_at timestamptz NULL,
  ADD COLUMN head_seen_at timestamptz NULL,
  ADD COLUMN head_confirmed_at timestamptz NULL,
  ADD COLUMN head_moved_at timestamptz NULL,
  ADD COLUMN left_read_at timestamptz NULL,
  ADD COLUMN registered_at timestamptz NULL,
  ADD COLUMN noted_by uuid NULL,
  ADD COLUMN head_observed text NULL,
  ADD COLUMN head_observed_at timestamptz NULL;

-- a time the write leaves as it was belongs to the head before; one it changes is of the new head
CREATE FUNCTION hub.pull_record_pull_left() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.left_read_at := GREATEST(OLD.left_read_at, OLD.head_read_at, OLD.head_seen_at, OLD.head_confirmed_at,
    OLD.head_moved_at);
  NEW.head_read_at := NULLIF(NEW.head_read_at, OLD.head_read_at);
  NEW.head_seen_at := NULLIF(NEW.head_seen_at, OLD.head_seen_at);
  NEW.head_confirmed_at := NULLIF(NEW.head_confirmed_at, OLD.head_confirmed_at);
  NEW.head_moved_at := NULLIF(NEW.head_moved_at, OLD.head_moved_at);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.pull_record_pull_left() FROM PUBLIC;
CREATE TRIGGER pull_record_pull_left BEFORE UPDATE ON hub.pull_record_pull
  FOR EACH ROW WHEN (NEW.head_sha <> OLD.head_sha)
  EXECUTE FUNCTION hub.pull_record_pull_left();

CREATE FUNCTION hub.pull_record_pull_observed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.read_at > COALESCE(OLD.head_observed_at, '-infinity') THEN
    NEW.head_observed := OLD.facts ->> 'head_sha';
    NEW.head_observed_at := OLD.read_at;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.pull_record_pull_observed() FROM PUBLIC;
CREATE TRIGGER pull_record_pull_observed BEFORE UPDATE ON hub.pull_record_pull
  FOR EACH ROW WHEN (OLD.facts ->> 'head_sha' IS NOT NULL AND NEW.facts ->> 'head_sha' IS NULL)
  EXECUTE FUNCTION hub.pull_record_pull_observed();

CREATE FUNCTION hub.pull_record_pull_registered() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.head_at <= OLD.registered_at THEN
    RETURN NULL;
  END IF;
  NEW.registered_at := NULL;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.pull_record_pull_registered() FROM PUBLIC;
CREATE TRIGGER pull_record_pull_registered BEFORE UPDATE ON hub.pull_record_pull
  FOR EACH ROW WHEN (NEW.registered_at = OLD.registered_at AND NEW.head_at <> OLD.head_at)
  EXECUTE FUNCTION hub.pull_record_pull_registered();

CREATE INDEX pull_record_pull_head_named ON hub.pull_record_pull (org_id, (GREATEST(head_at, head_moved_at)));

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'updated_at,read_at,read_due_at,merge_head,merge_base,merge_facts,merge_failure,merge_built_at,merge_asked,head_read_at,head_confirmed_at');
