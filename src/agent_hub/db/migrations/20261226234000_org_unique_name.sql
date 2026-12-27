-- 20261226234000_org_unique_name: the unique name of an organization for its links, and every name ever used (ADR-2813)
-- requires: 20261226221217_audit_wait_measuring
--
-- ADR-2813: links to the pages of an organization can carry a name an admin chose (`/o/<name>`) in place of its ID.
--
-- - `hub.org_unique_name` (append-only): every name an organization ever had, in the order of their first use. A name
--   is the primary key, so it belongs to one organization for ever, also when two transactions take it at once, and an
--   old link never leads to another organization.
-- - `hub.org_current_name`: the current name, at most one row per organization, null after a removal. No row exists by
--   default and no migration writes one: an organization without a row has no name. An admin's change overwrites the
--   row, and the trigger keeps the old one in `hub.row_history` (rule E-66). The name refers to its row of
--   `hub.org_unique_name` together with the organization: the database itself refuses a name of another organization.
-- - Neither table refers to `hub.org`, and the name is no column of it: an append to the log of an organization holds
--   that row `FOR UPDATE` and may wait for the global audit lock meanwhile, and both a change of the row and the check
--   of a foreign key (its `KEY SHARE`, also when it is deferred to the commit) would wait for it, beyond the 100 ms of
--   every request (E-87, ADR-1191). The organization exists because the admin right is checked in the same transaction,
--   and no organization is ever deleted.
-- - The check of the waiting audit rows (ADR-1191 V51) also admits the row of the change, `org.unique_name`, and the
--   write log's rows of its route `PUT /v1/orgs/{org}/unique-name`. The rest is the check of
--   20261226221217_audit_wait_measuring; it stays `NOT VALID` as before, so no stored row is read.
--
-- An older hub reads and writes neither table. The hub deletes no row of them.

CREATE TABLE hub.org_unique_name (
  name   text        PRIMARY KEY
         CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$'
           AND name !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  org_id uuid        NOT NULL,
  set_by uuid        NOT NULL,
  set_at timestamptz NOT NULL,
  UNIQUE (name, org_id)
);
CREATE INDEX org_unique_name_org ON hub.org_unique_name (org_id, set_at DESC, name);

REVOKE ALL ON hub.org_unique_name FROM PUBLIC;
GRANT SELECT, INSERT ON hub.org_unique_name TO {writer};

CREATE TRIGGER org_unique_name_no_change BEFORE UPDATE OR DELETE ON hub.org_unique_name
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER org_unique_name_no_truncate BEFORE TRUNCATE ON hub.org_unique_name
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.org_unique_name ENABLE ALWAYS TRIGGER org_unique_name_no_change;
ALTER TABLE hub.org_unique_name ENABLE ALWAYS TRIGGER org_unique_name_no_truncate;

CREATE TABLE hub.org_current_name (
  org_id      uuid        PRIMARY KEY,
  unique_name text        NULL UNIQUE
              CHECK (unique_name ~ '^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$'
                AND unique_name !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  set_by      uuid        NOT NULL,
  set_at      timestamptz NOT NULL,
  FOREIGN KEY (unique_name, org_id) REFERENCES hub.org_unique_name (name, org_id)
);

CREATE TRIGGER org_current_name_history AFTER UPDATE OR DELETE ON hub.org_current_name
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');

REVOKE ALL ON hub.org_current_name FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_current_name TO {writer};

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN (
      'audit.repeat',
      'org.pull_overview',
      'org.unique_name',
      'github.head_read_installation',
      'device.launcher_order',
      'pr.release_approval'
    )
    OR (
      action IN ('request.write', 'request.refused')
      AND (
        (
          detail->>'method' = 'PUT'
          AND detail->>'route' IN (
            '/v1/orgs/{org}/pull-overview',
            '/v1/orgs/{org}/unique-name',
            '/v1/github-identities/{id}/head-read-installation'
          )
        )
        OR (detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/launcher/orders/{id}/result', '/v1/device/launcher/report'))
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/ci-placements',
            '/v1/device/ci-placements/room',
            '/v1/device/ci-placements/poll',
            '/v1/device/ci-placements/cancel',
            '/v1/device/ci-placements/report'
          )
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/work-placements/report', '/v1/device/work-placements/cancel')
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/guest-links',
            '/v1/device/guest-links/end',
            '/v1/guest/enroll',
            '/v1/guest/health'
          )
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/image-builds/{id}/report', '/v1/platform/image-builds')
        )
        OR (
          detail->>'method' = 'PUT'
          AND detail->>'route' IN (
            '/v1/device/contexts/{object}/chunks/{index}',
            '/v1/workgroups/{wg}/attachments/{object}/chunks/{index}'
          )
        )
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/release-update/report')
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/work-start',
            '/v1/device/run-placements/report',
            '/v1/device/run-placements/cancel'
          )
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/measuring-jobs/{id}/start', '/v1/device/measuring-jobs/{id}/end')
        )
      )
    ) IS TRUE
  ) NOT VALID;
