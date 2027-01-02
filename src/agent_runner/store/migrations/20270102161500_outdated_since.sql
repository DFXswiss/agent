-- 20270102161500_outdated_since: since when a stopped outdated VM and a retired golden keep their disk
-- requires: 0034_golden_switch
--
-- `outdated_since` (05-runner.md section 3.6, `agent_runner.vm.outdated`): one row per stopped workgroup VM of an older
-- golden (`vm`) and per retired golden that is still there (`golden`), with the time the runner first saw it so and the
-- time it wrote the alert line for it. The causes of `golden_switch_hold` start again whenever the cause changes, so
-- none of them says how long the VM itself has been kept. A row goes once the VM runs for its sessions, is current
-- again or is gone, and once the golden is gone. IDs, versions and times only, never content.
--
-- What is kept today takes over the oldest time the store knows: of a VM its oldest cause, of a golden the build of the
-- next newer one that is still there. Additive: the runner before does not read the table.
CREATE TABLE runner.outdated_since (
    kind text NOT NULL CHECK (kind IN ('vm', 'golden')),
    name text NOT NULL,
    since timestamptz NOT NULL,
    alerted_at timestamptz,
    PRIMARY KEY (kind, name)
);
INSERT INTO runner.outdated_since (kind, name, since)
  SELECT 'vm', h.vm_id, min(h.since) FROM runner.golden_switch_hold h JOIN runner.vm v ON v.id = h.vm_id
   WHERE v.state = 'stopped' GROUP BY h.vm_id;
INSERT INTO runner.outdated_since (kind, name, since)
  SELECT 'golden', g.version, coalesce((SELECT min(n.built_at) FROM runner.golden n WHERE n.built_at > g.built_at
   AND n.state IN ('ready', 'retired')), now()) FROM runner.golden g WHERE g.state = 'retired';
