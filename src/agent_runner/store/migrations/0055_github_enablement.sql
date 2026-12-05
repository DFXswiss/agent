-- The enablement of company GitHub accounts per workgroup (ADR-113; 02-data-model.md section 4).
-- `github_enablement`: the last desired state's `github_enablement` - the workgroups the device is assigned to for
-- which a company record may act (task choice, workgroup default, organization default). `github_enablement_known`
-- holds one row once a desired state carried the field: until then (a hub before ADR-113) the rule of ADR-078 stays,
-- every company record of the task's organization. Both keep the hub's last answer, so a restart without the hub
-- never acts with another account.
CREATE TABLE runner.github_enablement (
    identity_id uuid NOT NULL,
    wg_id uuid NOT NULL,
    PRIMARY KEY (identity_id, wg_id)
);

CREATE TABLE runner.github_enablement_known (
    id smallint PRIMARY KEY CHECK (id = 1)
);
