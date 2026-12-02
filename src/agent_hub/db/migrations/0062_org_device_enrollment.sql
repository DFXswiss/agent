-- 0062_org_device_enrollment: every org device has its enrollment row (ADR-074; 02-data-model.md section 2.1).
--
-- `hub.device_enrollment` names the invitation a device enrolled with, and so the person who added it. Until now only
-- a platform enrollment wrote it (HUB-04); an org enrollment (`agent-platform device add --this-computer`, the devices
-- page) created the device and used its invitation but wrote no row - the first version of local sessions read exactly
-- that row ("an org device the caller enrolled") and refused every one with `403 placement_forbidden`. Since this
-- version `enroll_org` writes the row (its request, certified at once: an org device needs no certification). This migration adds it for the org devices enrolled before: the
-- invitation the device used (`invite.used_by`, kept by the `accept` of its org log), the request as far as the hub
-- kept it (the device's ID, kind, OS, architecture and version) and the enrollment time as both times. A row that is
-- there already stays.

INSERT INTO hub.device_enrollment (invite_id, device_id, request, created_at, certified_at)
SELECT i.id, d.id,
       jsonb_build_object('device_id', d.id::text, 'kind', 'org', 'invite_id', i.id, 'os', d.os, 'arch', d.arch,
                          'agent_version', d.agent_version),
       d.enrolled_at, d.enrolled_at
  FROM hub.device d
  JOIN hub.invite i ON i.used_by = d.id AND i.scope = 'org' AND i.kind = 'device' AND i.org_id = d.owner_org
 WHERE d.kind = 'org'
ON CONFLICT (invite_id) DO NOTHING;
