# E-47 – local sessions: the fixes of the first setup on an own Mac (ADR-308)

- `events/objects.json` `body_session_input.text`: a `pattern` that refuses control characters other than line break
  and tab (C0, DEL, C1). An ESC, a carriage return or the end of a bracketed paste (`ESC [201~`) in the text would act
  as keys in the tmux session; the message is text only (KONZEPT E-46). The runner drops such a body as before an empty
  one (`input_dropped reason=body`); new invalid fixture `session.input/invalid/text-control-characters.json`.
  Narrowing: a client that sent such a text was already outside the rule.
- No new field: a local session the runner of the Mac does not take over fails as before with `agent_start_failed`;
  its `session.status` carries `details` `{local: "not_adopted", cause: "options_mismatch" | "session_missing" |
  "tmux_unavailable"}` (the open `details` object of `body_session_status`), which the web shows as its own text.
