# CERT-KEYS – an event author's keys are the ones it holds in the current state

Stricter check, no format change.

- Event checks (step 3, `author_not_writer`): an author is accepted only if its keys and its `platform_seq` at `lh` are
  the ones it has in the current state of the log.
  A platform device that was removed and assigned again under a new
  certification (its earlier one ended, 04-crypto.md section 6.2), or an org device that rejoined with new keys
  (section 4.7), authors nothing with the keys of the ended certification or membership.
  Users and agents rejoin only
  with their earlier keys, so their history is unaffected.
- Vectors (`vectors/log-events.json`): `logs.platform_recertified` and the negative cases
  `author_key_of_ended_certification` (`check_event`) and `hub_author_key_of_ended_certification` (`check_event_hub`);
  the negative cases `author_key_of_ended_membership` and `hub_author_key_of_ended_membership` (the org device
  `device` removed and joined again with new keys, in the case's `entries`).
  Hub, runner copy and web run them.
