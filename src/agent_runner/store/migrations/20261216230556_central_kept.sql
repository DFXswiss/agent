-- 20261216230556_central_kept: the central executor keeps its sealed copies of results and the sealed items of its pre-checks in the store (ADR-538 section 4b point 3)
--
-- A central executor keeps its own copy of the result and of the git metadata answer of every operation handed to it,
-- sealed to its own device key, and the items of every pre-check as they came, sealed to it by the session's guest
-- (`agent_runner.central.operations.Kept`, 03-api.md section 4.16a). Until now they lived only in the daemon's memory;
-- these tables keep them across a restart. No value is stored in the clear (rule E-62): `result`, `gitstate` and the
-- `content` of each item are ciphertext only this executor opens. A copy goes 30 minutes after the hub no longer lists
-- its operation (`ended_at`), the items 30 minutes after they came (`kept_at`); the times are the executor's clock.
-- Only a central executor writes them; on a runner device of the platform they stay empty (doctor `hardware_only`).
CREATE TABLE runner.central_kept_copy (
    operation_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    type text NOT NULL CHECK (type <> '' AND char_length(type) <= 128),
    result bytea NOT NULL,
    gitstate bytea,
    device_id uuid NOT NULL,
    boot_key text NOT NULL CHECK (boot_key ~ '^[A-Za-z0-9_-]{43}$'),
    due boolean NOT NULL DEFAULT true,
    kept_at timestamptz NOT NULL,
    ended_at timestamptz
);
CREATE INDEX central_kept_copy_due ON runner.central_kept_copy (kept_at, operation_id) WHERE due;
CREATE INDEX central_kept_copy_ended ON runner.central_kept_copy (ended_at) WHERE ended_at IS NOT NULL;

CREATE TABLE runner.central_kept_params (
    operation_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    type text NOT NULL CHECK (type <> '' AND char_length(type) <= 128),
    items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array'),
    kept_at timestamptz NOT NULL
);
CREATE INDEX central_kept_params_kept ON runner.central_kept_params (kept_at);
