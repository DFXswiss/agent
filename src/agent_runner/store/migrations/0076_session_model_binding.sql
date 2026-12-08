-- The model and provider family a session is bound to (ADR-791; 05-runner.md section 10.1).
--
-- `bound_family`: the provider family that may serve the session, `claude` (the owner's own subscription or API key,
-- the organization's subscriptions) or `openrouter` (DFX access, `platform`). `bound_model_id`: the model it was
-- started on, NULL for the family's default (Claude Code's own default model). The first resolution of the session
-- writes both (`model.access.resolve`), or takes them from the hub's binding of the session (`binding` of the device
-- state: a session continued on this device after a failure elsewhere); every later resolution - a resume, a move after
-- a used-up access - takes only accesses of that family and runs that model. NULL (a session resolved before this
-- column) is bound at its next resolution, from the hub's binding when it has one.
--
-- `model_crossed`: the runner ended the session with `model_not_allowed` (served across provider families); no cached
-- checkpoint of it is ever restored, whatever the hub's device state says (`contexts.restore`).
ALTER TABLE runner.session
    ADD COLUMN bound_family text CHECK (bound_family IN ('claude', 'openrouter')),
    ADD COLUMN bound_model_id text,
    ADD COLUMN model_crossed boolean NOT NULL DEFAULT false;
