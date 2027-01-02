# AGENT-CLICK-ANSWERED – an agent's click into a check for humans gets an answer

A description only; no field, type or value changes, so no client or hub reads anything new from the schema.

- `requests/claude.login.response.json` (and `requests/program.login.response.json`, which refers to it): the step
  `needs_human {vnc_available}` is also the device's answer to a follow-up `{click}` of an agent
  (`agent_runner.login.requests.HumanCheck.click`, ADR-4749 section 4, D15).
  The click is never carried out, since the provider's check asks for a human (ADR-4749 section 6); before, the device
  dropped it with a line in its own log and the agent got no answer.
  The answer is a response of the agent's own follow-up request, never one of the login, once for each picture of the
  check: the login's responses and their bound stay as they are, and so does the picture the hub relays to the owner.
  Every client already reads the step: the web client (`web/src/core/requests/bodies.ts`) and the agent tool
  (`agent_platform.devicereq`) take it from any login, with or without `vnc` in the root.
  An older device keeps dropping the click; the agent tool answers an agent's click itself, at once
  (`agent_platform.subscriptions.check`), so no agent waits for such a device.
  The tool sends the click as the agent's request all the same: the hub records it and tells the person at once
  (`agent.account_change`, `device_request`), as it does for every request of an agent to a device.
