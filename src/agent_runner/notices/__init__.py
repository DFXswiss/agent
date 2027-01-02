"""The device's part of the hub's notices to sessions: delivery only (ADR-1316 P4, rule E-88; hub side
`agent_hub.notices`).

The hub writes every text and decides who gets it; this device writes no text and judges nothing. It fetches the hub's
notices for the sessions it runs, hands each one's text unchanged to its session and reports what happened.

- **Fetch** (`fetch`, on the hint `notice_now` and with the watch's tick `events.TICK_S` for a lost hint, `run`):
  `GET /v1/device/notices` answers `{notices: [...]}`, each `{id, kind, session_id, prompt_id, text, line, covers}`
  (`notice_of`), only of sessions this device runs; one the hub marks `shared` may share its turn with others that wait
  for the session (ADR-5761, `delivery.Notice.shared`). A malformed notice, or a hub without the route (an older one),
  hands nothing.
- **Hand-over** (`hand`): through the wake of working modes (`agent_runner.modes.drivers.deliver`: an instruction of a
  person goes first, a paused session is resumed, the prompt is stored with the cause of its kind for nobody - a notice
  is the platform's, never a person's instruction - under the hub's prompt ID, so a notice handed twice is one).
- **Outcome** (`report`, `POST /v1/device/notices/{id}` `{kind, outcome, session_id, covers, code}`): `delivered`, or
  `held` while the session cannot take it now; the hub lists a held notice again. Each outcome is reported once while
  the hub lists the notice. It counts as told only when the hub took it or answered that the notice is no longer open
  (`404`); after any other refusal or a hub that cannot be reached it is reported with a later fetch, after a refusal
  with `Retry-After` (`429`, `5xx`) not before the hub's time, and a delivered notice is never handed twice. The
  `delivered` of a moved-target answer (`delivery.REPORT_UNLISTED`) is reported until the hub took it, also once the
  hub no longer lists it - its session took the prompt and works -, so the session's audit names the delivery and the
  hub's bound of answers in a row need not wait for it longer than its hold (`DELIVERY_HOLD_MAX` of
  `agent_hub.movedtarget.store`, after which the hub counts the answer as delivered anyway); so is the one of the notes
  of other tasks, and a further notice with one of those notes waits for it (`delivery._overlaps`), and the one of a job
  of the coordinator. So is the one of a notice of an open pull request, which the hub may have taken back meanwhile;
  its open report stands in the runner's store until the hub took it, so a restart of the daemon does not lose it
  (`delivery.STORED`, `delivery.unreported`). Every other kind is forgotten with its listing. A notice the hub lists
  although its session took the prompt before - its `delivered` was lost, also by a restart of the daemon - is not
  handed again and reported `delivered` (`delivery.taken`): the jobs of the coordinator, and the order of an open pull
  request with the rows its text named, exactly as that prompt held them, which the runner keeps with the prompt before
  the guest gets it (`delivery.COVERS_KEPT`), every other kind for the item that names the prompt alone. What that
  prompt did not hold may have arrived after it, so the hub lists it again. A job of the coordinator that another
  registered prompt holds waits until the guest accepted or refused that prompt, which wakes the fetch at
  once (`session_state`, `tasks.listen`), or lost it (`delivery.pending`).

Nothing is logged with a text.
"""
