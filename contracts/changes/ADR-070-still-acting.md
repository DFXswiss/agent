# ADR-070 (still acting) – contract changes

ADR-027 section 3 (description only, no change of shape or values).

- `audit/session.continued.json` and its outbox body in `outbox/objects.json`: the description of `triggered_by` names
  the second case of null - the person of the interrupted turn no longer writes in the session's workgroup when the
  continuation is stored (`credentials.acting.still_acting`, ADR-070 addendum HOT-28).
  The detail keys, their types
  and the fixtures are unchanged.
