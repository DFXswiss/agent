# ADR-2032 (the content of a lost delivery is read from GitHub) – contract changes

ADR-027 section 3 (text only).
Producer: the hub (`agent_hub.deliveryledger.routes`); consumer: the operator reading `GET /v1/platform/github-mirror`.

## `api/platform-github-mirror.response.json`

After its fifth redelivery a gap keeps `ask_at`: it is then the time its content is read from GitHub (#4715).
Before, `ask_at` was absent from then on.
Only the description of `ask_at` is new; no field, type or bound changes.
