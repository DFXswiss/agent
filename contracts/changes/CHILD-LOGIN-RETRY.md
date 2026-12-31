# CHILD-LOGIN-RETRY – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

A renewal of a subscription revokes the former access token at once.
A subagent's turn that a refused login (`authentication_failed`) ended is therefore continued once the new token or another access is there.
Whether, how often and after which waits is a decision of the hub; the device carries it out (KONZEPT E-76, ADR-820 section 4).

## `model_fallback.child_login` of `GET /v1/device/state`

- `api/device-state.response.json`, active device: the optional object `child_login` of `model_fallback` with `backoff_s`, 1 to 9 values of 0 to 3600 seconds.
  The runner continues the turn for the n-th time `backoff_s[n-1]` seconds after it failed, as many times as there are values.
- The hub sends it to every device (`agent_hub.models.device_state.fallback`): 10, 180 and 600 seconds.
- The continuations after a refused login are counted apart from those after `rate_limit`, `overloaded` and `server_error`.
  Both counts hold until a turn ends normally or another prompt takes over, so errors that alternate come to an end as well.
- Without the field (an older hub) and with a value outside these bounds the runner continues no such turn: it ends the turn and the subagent fails.
- Before the first device state after its start the runner does not know the order: it keeps the turn open and decides nothing until that state is there.
- A runner from before this change reads past the field.

Fixtures: `fixtures/api/device-state.response/valid/model-fallback-issuer.json` and `invalid/model-fallback-child-login-empty.json`.
