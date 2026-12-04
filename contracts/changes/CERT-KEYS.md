# CERT-KEYS – an event author's keys come from its current certification

Stricter check, no format change.

- Event checks (step 3, `author_not_writer`): a platform device is an author only if its `platform_seq` at `lh` is its
  `platform_seq` in the current state of the log. A device that was removed and assigned again under a new
  certification (its earlier one ended, 04-crypto.md section 6.2) authors nothing with the keys of the ended one.
- Vectors (`vectors/log-events.json`): `logs.platform_recertified` and the negative cases
  `author_key_of_ended_certification` (`check_event`) and `hub_author_key_of_ended_certification` (`check_event_hub`).
  Hub, runner copy and web run them.
