-- 20261228100237_session_access_crossed_held: A second-program session the hold by urgency paused at the one walk keeps its organization's record as well
-- requires: 20261227164741_session_access_crossed
--
-- The backfill of 20261227164741_session_access_crossed marked the running sessions alone (`wait IS NULL`). An order the
-- hold by urgency paused then (ADR-1148; `cause` names the reason `urgency_hold`) has a wait too, the time of the hub's
-- next look, although its subscription serves it: without the mark `hub.session_access.crossed` the next decision walks
-- the session anew and takes the still eligible subscription of the organization away (ADR-818 section 2).
--
-- Marked are only the orders of that moment: `decided_at` is not later than the time that migration was applied
-- (`hub.schema_version.applied_at`). An order decided later followed the one walk and gets no mark, and neither does one
-- that waits for a used-up quota: any free access takes that session.
--
-- One backfill of an existing column, which only an UPDATE of the marked rows locks; the previous hub code starts on
-- this schema and reads the column as before.

UPDATE hub.session_access a SET crossed = true
  FROM hub.schema_version v, hub.session s
  LEFT JOIN hub.session_combination sc ON sc.session_id = s.id
  LEFT JOIN hub.task_combination c ON c.task_id = s.task_id
 WHERE v.version = 20261227164741 AND a.decided_at <= v.applied_at
   AND s.id = a.session_id AND s.state NOT IN ('stopped', 'failed')
   AND COALESCE(sc.provider_family, c.provider_family) = 'openai'
   AND a.applied AND a.kind = 'subscription' AND a.source = 'shared'
   AND a.wait IS NOT NULL AND a.cause->>'reason' = 'urgency_hold' AND NOT a.crossed;
