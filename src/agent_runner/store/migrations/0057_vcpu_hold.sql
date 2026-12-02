-- No CPU overcommit (ADR-364 addendum 1, docs/platform/spec/05-runner.md section 3.8).
--
-- A VM that the daemon does not start itself - the golden build of `agent-runner image build` and the work image build
-- of `agent-runner workvm image build`, both run in their own process - reserves its vCPUs and memory through the
-- device's one admission all the same: the build asks with a `waiting` hold, the daemon grants it under its admission
-- lock once the vCPUs and the memory fit (`granted`), and a granted hold counts like a running VM until the build
-- deletes it. `pid` is the build's process: the daemon removes a hold whose process has ended (a build that crashed).
CREATE TABLE runner.vcpu_hold (
    holder text PRIMARY KEY CHECK (holder ~ '^[a-z][a-z0-9-]{0,63}$'),
    pid integer NOT NULL CHECK (pid > 0),
    cpus integer NOT NULL CHECK (cpus > 0),
    memory_mib integer NOT NULL CHECK (memory_mib >= 0),
    state text NOT NULL CHECK (state IN ('waiting', 'granted')),
    since timestamptz NOT NULL
);
