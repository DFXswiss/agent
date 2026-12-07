-- 0082_invite_creator_ended: an org invitation ends with the admin right of the user that created it (04-crypto.md
-- section 4.7, 02-data-model.md section 2.1 `invite`).
--
-- The log projection (`agent_hub.orgs.projection`) marks such an invitation revoked from now on. A row stored before
-- that rule is marked here exactly as the projection and the rebuild mark it: an unused, unrevoked org invitation whose
-- creator was removed from its org, or lost the admin role there, by a later entry of the org's log gets the receipt
-- time of the first such entry as `revoked_at`, and its package is deleted. `invite.created_by` is the user whose
-- admin right created the invitation (also for an invitation its agent signed); an `invite` is an admin entry, so the
-- first later `role` entry of that user that is not `admin` is its demotion. Used and already revoked rows, platform
-- invitations and the membership logs are left as they are.

UPDATE hub.invite i SET revoked_at = ended.received_at, package_ct = NULL
  FROM (SELECT DISTINCT ON (x.id) x.id, m.received_at
          FROM hub.invite x
          JOIN hub.membership_entry m
            ON m.org_id = x.org_id AND m.subject_id = x.created_by AND m.seq > x.log_seq
               AND (m.type = 'remove' OR (m.type = 'role' AND m.entry_text::jsonb -> 'body' ->> 'role' <> 'admin'))
         WHERE x.scope = 'org' AND x.used_at IS NULL AND x.revoked_at IS NULL
         ORDER BY x.id, m.seq) ended
 WHERE i.id = ended.id;
