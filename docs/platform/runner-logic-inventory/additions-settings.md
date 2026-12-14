# Runner logic inventory: additions for the runner settings

Every runner setting (`agent_runner.config.NAMES`) is judged in the guard's allow-list.
Sixty of them are named by an
item of an area file; the eight below were named by none.

## Modules

`src/agent_runner/config.py` | AM-01

## Items

### AM-01  Provider endpoints, login programs and the platform model key as device settings
- where: `src/agent_runner/config.py` `load` (settings `OPENROUTER_KEY_FILE`, `MODEL_UPSTREAM_ANTHROPIC`, `MODEL_UPSTREAM_OPENROUTER`, `ANTHROPIC_USAGE_URL`, `LOGIN_ARGV`, `SUBSCRIPTION_LOGIN_ARGV`, `CLAUDE_TOKEN_URL`, `CLAUDE_OAUTH_CLIENT_ID`)
- names: `agent_runner.config:NAMES`
- kind: local-state, choose
- decides: which provider endpoints the device calls, which login programs it runs and which key file of the platform's model access it reads, each from a setting of its own with a default in the code.
- inputs: the eight `AGENT_RUNNER_*` settings and their defaults in `config.py`.
- hub knows today: nothing; the hub never sees these values.
- two devices differ: two devices with different endpoints or login programs measure, renew and serve model access differently, and a device without the key file serves no platform-key access while another does.
- verdict: removed
- why: these are credential functions that ADR-538 moves to the central executor; with the strip of P6 the settings are refused (`config_invalid`, ADR-538 §6) and become settings of the central executor, so no device chooses an endpoint, a login program or a key.
- adr538: P6
- risk: medium
