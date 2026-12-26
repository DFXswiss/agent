# ADR-2032 (the ledger's own bound without a reading of the App's budget) – contract changes

ADR-027 section 3.
Producer: the hub (`agent_hub.deliveryledger.routes`); consumer: the operator reading `GET /v1/platform/github-mirror`.

## `api/platform-github-mirror.response.json`

The hub no longer writes the value `budget_unknown` into `reasons` of a hook, and a hook without another reason is `healthy`: a missing reading of the App's budget no longer slows the ledger (#2887).
The value and the bound of 7 entries stay in the schema, so a reader of this contract still reads the answer of an older hub, and a reader of the older contract reads every answer of the new one.
Only the description of `reasons` is new; no field, type or bound changes.
