-- 0053_github_enablement: a company GitHub account is enabled per workgroup (ADR-113; 02-data-model.md section 2.7).
--
-- `github_enablement` names the workgroups in which a company record (a `github` record owned by an organization)
-- may be chosen for a task, set as the workgroup's default and acts through the organization's default. An admin of
-- the owning organization sets the list; a workgroup of another organization, a record of a person or an organization
-- that is private never gets a row (the hub code refuses them). A row goes away with its record (workgroups are archived,
-- never deleted).
--
-- Nothing changes for anybody by the migration: every company record that a workgroup default, an organization
-- default or a task choice names today is enabled for the active workgroups it applies to - the workgroup of the
-- default or of the task, every workgroup of the organization of an organization default.

CREATE TABLE hub.github_enablement (
  identity_id uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  wg_id       uuid        NOT NULL,
  set_by      uuid        NOT NULL,
  set_at      timestamptz NOT NULL,
  PRIMARY KEY (identity_id, wg_id)
);
CREATE INDEX github_enablement_wg ON hub.github_enablement (wg_id);

INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at)
SELECT DISTINCT ON (c.id, w.id) c.id, w.id, d.set_by, d.set_at
  FROM hub.github_default d
  JOIN hub.credential c ON c.id = d.identity_id AND c.kind = 'github' AND c.owner_kind = 'org'
  JOIN hub.wg w ON w.org_id = c.owner_id AND w.archived_seq IS NULL
    AND ((d.scope = 'wg' AND w.id = d.scope_id) OR d.scope = 'org')
  JOIN hub.org o ON o.id = c.owner_id AND NOT o.private
ON CONFLICT DO NOTHING;

INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at)
SELECT DISTINCT ON (c.id, t.wg_id) c.id, t.wg_id, t.owner_id, now()
  FROM hub.task t
  JOIN hub.wg w ON w.id = t.wg_id AND w.archived_seq IS NULL
  JOIN hub.credential c ON c.id = t.github_identity AND c.kind = 'github' AND c.owner_kind = 'org'
    AND c.owner_id = w.org_id
  JOIN hub.org o ON o.id = c.owner_id AND NOT o.private
ON CONFLICT DO NOTHING;

REVOKE ALL ON hub.github_enablement FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.github_enablement TO {writer};
