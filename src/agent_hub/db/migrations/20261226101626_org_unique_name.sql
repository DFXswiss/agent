-- 20261226101626_org_unique_name: the unique name of an organization for its links, and every name ever used (ADR-2813)
-- requires: 20261223114500_vm_images
--
-- ADR-2813: links to the pages of an organization can carry a name an admin chose (`/o/<name>`) in place of its ID.
--
-- - `hub.org.unique_name`: the current name, null without one. No organization gets one here. It is no part of the
--   projection of the membership log, so a rebuild of the projections keeps it. Its unique index is partial: a
--   partial index is no candidate key, so a change of the name takes no lock a reference to the organization waits for.
-- - `hub.org_unique_name` (append-only): every name an organization ever had, in the order of their first use. A name
--   is the primary key, so it belongs to one organization for ever, also when two transactions take it at once, and an
--   old link never leads to another organization. The current name refers to its row together with the organization:
--   the database itself refuses a name of another organization. The reference to the organization is checked at the
--   commit, because a restore inserts the names before the organizations whose names refer to them.
-- - The check of the waiting audit rows (ADR-1191 V51) also admits the row of the change, `org.unique_name`, and the
--   write log's rows of its route `PUT /v1/orgs/{org}/unique-name`. The rest of the check is unchanged; it stays
--   `NOT VALID` as before, so no stored row is read.
--
-- An older hub reads and writes neither the column nor the table.

CREATE TABLE hub.org_unique_name (
  name   text        PRIMARY KEY
         CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$'
           AND name !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  org_id uuid        NOT NULL REFERENCES hub.org (id) DEFERRABLE INITIALLY DEFERRED,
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

ALTER TABLE hub.org ADD COLUMN unique_name text NULL
  CHECK (unique_name ~ '^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$'
    AND unique_name !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$');
CREATE UNIQUE INDEX org_unique_name_current ON hub.org (unique_name) WHERE unique_name IS NOT NULL;
ALTER TABLE hub.org ADD CONSTRAINT org_unique_name_own
  FOREIGN KEY (unique_name, id) REFERENCES hub.org_unique_name (name, org_id);

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN (
      'audit.repeat',
      'org.pull_overview',
      'org.unique_name',
      'github.head_read_installation',
      'device.launcher_order'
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
      )
    ) IS TRUE
  ) NOT VALID;
