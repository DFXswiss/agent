# PARAMS-JSON – contract changes

ADR-027 section 3 (additive).
Case: task #813, where every `request_operation` of a session on the platform model
arrived as `{"params": {}}` and was refused `params_invalid`.

## Tool `request_operation` (`mcp/objects.json#/$defs/input_request_operation`)
- New optional `params_json` (string, 2 to 1 048 576 characters): the parameters as the text of one JSON object.
- `params` is no longer required by the schema: the guest requires `params` or `params_json` and refuses both with
  content, neither, and a text that is not one JSON object with `params_invalid` (journaled `platform.refused`,
  nothing forwarded).
  An absent or empty `params` next to `params_json` is ignored.
- The text gets the checks the object form gets: the strict JSON of `/mcp` (no duplicate keys, no `NaN`/`Infinity`,
  bounded nesting, UTF-8 without lone surrogates) and the runner's storable rule (no NUL, at most 64 levels).
- The decoded object is the `params` of `operation.request`: the journal, the runner and the hub are unchanged.

## Tool `dfx_debug` (`mcp/objects.json#/$defs/input_dfx_debug`)
- New optional `where_json` (string, 2 to 65 536 characters): the WHERE tree as the text of one JSON object, decoded
  into `where` by the same rule.

## Why
A tool input that is an object without properties (`params`, `where`) can only be produced empty on the platform
model path (the request goes in the Anthropic format through OpenRouter to the provider's tool calling); a string
field arrives as it was written.
These two are the only object arguments without properties among the tools that
`tools/list` serves (`tests/platform/guest/mcp_tools/test_params_json.py` keeps it so).

## Guest
The guest change `PARAMS-JSON` (`src/agent_guest/contract_changes/PARAMS-JSON.json`, ADR-491).
The runner gives the
new arguments to no guest: they come from the session's model, and an older guest's schema refuses them
(`params_invalid`), as before.
