-- Dedicated Macs (ADR-112; docs/platform/spec/17-dedicated-mac.md section 7).
--
-- `mac_box`: the stock of this device - one row per physical Mac the operator added (`agent-runner mac add`). Its state
-- is the box's place in the cycle free -> assigned -> erasing [-> setup] -> free; `failed` needs the operator, `retired`
-- is removed from the stock. `host_key` is the SSH host key pinned at the last verification, `generation` the value the
-- bootstrap package wrote at the box's first boot after its last erase (a new one proves a new installation).
--
-- `mac`: one row per dedicated Mac (allocation of one box to a task or a session). The partial unique indexes make
-- "one live allocation per box", "one live task Mac per task" and "one live session Mac per session" database rules:
-- two requests can never get the same box. Runtime = `released_at - created_at`.
--
-- `mac_mirror`: the manifest of the workspace last mirrored to the Mac's /workspace (per Mac, session and root).
-- `mac_erase`: every erase of a box with its method, times and outcome (no content); a running MDM erase keeps the
-- MDM's command IDs and when `EraseDevice` was sent, so a restart of the runner continues it. `mac_box.ecid` is the
-- box's ECID for the DFU restore from the controller (`cfgutil --ecid`), when the box is cabled for it.
CREATE TABLE runner.mac_box (
    id text PRIMARY KEY CHECK (id ~ '^mb-[0-9a-f]{8}$'),
    name text NOT NULL UNIQUE CHECK (name ~ '^[a-z][a-z0-9-]{0,31}$'),
    host text NOT NULL,
    ssh_port integer NOT NULL CHECK (ssh_port BETWEEN 1 AND 65535),
    serial text NOT NULL,
    model text NOT NULL,
    chip text NOT NULL,
    cpus integer NOT NULL CHECK (cpus > 0),
    memory_gib integer NOT NULL CHECK (memory_gib > 0),
    disk_gib integer NOT NULL CHECK (disk_gib > 0),
    erase_method text NOT NULL CHECK (erase_method IN ('mdm', 'restore')),
    ecid text CHECK (ecid ~ '^0x[0-9A-F]{1,16}$'),
    state text NOT NULL CHECK (state IN ('setup', 'free', 'assigned', 'erasing', 'failed', 'retired')),
    state_since timestamptz NOT NULL,
    host_key text,
    generation text,
    problem text,
    added_at timestamptz NOT NULL
);

CREATE TABLE runner.mac (
    id text PRIMARY KEY CHECK (id ~ '^mac-[0-9a-f]{8}$'),
    box_id text NOT NULL REFERENCES runner.mac_box (id),
    scope text NOT NULL CHECK (scope IN ('task', 'session')),
    task_id uuid NOT NULL,
    session_id uuid,
    requested_by uuid NOT NULL,
    org_id uuid NOT NULL,
    wg_id uuid NOT NULL,
    owner_id uuid,
    triggered_by uuid,
    purpose text NOT NULL CHECK (length(purpose) BETWEEN 1 AND 500),
    account text NOT NULL CHECK (account ~ '^agent-[0-9a-f]{8}$'),
    state text NOT NULL CHECK (state IN ('assigned', 'releasing', 'released')),
    created_at timestamptz NOT NULL,
    last_used_at timestamptz NOT NULL,
    until timestamptz NOT NULL,
    released_at timestamptz,
    release_reason text CHECK (release_reason IN ('released', 'idle', 'expired', 'session_ended', 'task_closed',
        'credit_exhausted', 'failed')),
    CHECK ((scope = 'session') = (session_id IS NOT NULL)),
    CHECK ((state = 'released') = (released_at IS NOT NULL))
);
CREATE UNIQUE INDEX mac_box_live ON runner.mac (box_id) WHERE state <> 'released';
CREATE UNIQUE INDEX mac_task_live ON runner.mac (task_id) WHERE scope = 'task' AND state <> 'released';
CREATE UNIQUE INDEX mac_session_live ON runner.mac (session_id) WHERE scope = 'session' AND state <> 'released';

CREATE TABLE runner.mac_mirror (
    mac_id text NOT NULL REFERENCES runner.mac (id) ON DELETE CASCADE,
    session_id uuid NOT NULL,
    root text NOT NULL,
    manifest jsonb NOT NULL,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (mac_id, session_id, root)
);

CREATE TABLE runner.mac_erase (
    id bigserial PRIMARY KEY,
    box_id text NOT NULL REFERENCES runner.mac_box (id),
    mac_id text REFERENCES runner.mac (id),
    method text NOT NULL CHECK (method IN ('mdm', 'restore')),
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    outcome text CHECK (outcome IN ('erased', 'failed')),
    mdm_command text,
    mdm_sent_at timestamptz,
    package_command text
);
CREATE UNIQUE INDEX mac_erase_open ON runner.mac_erase (box_id) WHERE ended_at IS NULL;
