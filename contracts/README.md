# contracts

Single source of truth for every cross-component format of the platform (`docs/platform/spec/07-testing.md`
section 4, ADR-027 section 3): JSON Schemas of the hub, device, guest and MCP messages, closed enums, crypto test
vectors and golden fixtures.
The contract packages author this directory in `agent-core`.
The `agent` repository
holds a byte-identical copy that is updated only by `scripts/sync-contracts.sh <agent-core checkout>` (the merge of
an agent-core change that touches `contracts/` syncs it automatically) and is **never edited by hand**.

The contracts version is derived and never stored: the SHA-256 over the manifest lines `<sha256 of the file>  <path>\n`
of every file in this directory except a file `VERSION` at its root, sorted by POSIX path relative to `contracts/`
(directories `node_modules`, `__pycache__`, `.pytest_cache` and files `.DS_Store` are skipped).
`scripts/contracts_version.py` computes it (`make contracts-version` prints it).
A committed `contracts/VERSION` would
conflict with every other pull request that touches `contracts/`, so `tests/platform/test_derived_files.py` fails
while that file exists.
The end-to-end orchestrator computes the version in both checkouts and refuses to start when
they differ (CON-04).

## Layout

- Path: `common.json`
  - Content: named formats (`uuid`, `time`, `b64u`, fixed-length `b64u_<n>`, key IDs, query texts), the closed code lists used inside schemas, and the **single definition** of the signed structures of `04-crypto.md` section 4: event envelope and header, wrap, membership- and platform-log entries (one exact body per type), credential record, device request/response envelopes, error body
  - Owner: CTR-01 (later changes per ADR-027 §3)
- Path: `api/INDEX.json`
  - Content: every HTTP endpoint of `03-api.md` sections 4, 5, 6.1, 6.2: method, path, auth, rights, path parameters, schema files, read-log resource
  - Owner: CTR-01 (device rows: CTR-03)
- Path: `api/<name>.request.json`, `api/<name>.response.json`
  - Content: one pair per endpoint; `api/objects.json` shared rows; `api/error.response.json` the error body
  - Owner: CTR-01 (browser), CTR-03 (`device-*`)
- Path: `enums/`
  - Content: closed lists: error codes with HTTP statuses, operation error codes, session failure reasons, outbox item kinds and audit actions, audit actions, session and task states, event-kind matrix; attention categories and reasons (`attention.json`, KOR-39)
  - Owner: CTR-01
- Path: `ws/`, `outbox/`, `events/`, `credentials/`, `requests/`, `log/`
  - Content: live channels, outbox items, the plaintext **bodies** per event kind, credential kind and request kind; files there reference the envelopes of `common.json` instead of redefining them
  - Owner: CTR-03
- Path: `ws/INDEX.json`, `ws/sse/`, `ws/device/`
  - Content: `GET /v1/stream` and `GET /v1/device/ws`: query schema, one data schema per frame type, the frame unions (`ws/sse/frame.json`, `ws/device/hint.json`) and the device heartbeat
  - Owner: CTR-03
- Path: `events/kinds.json`, `events/<kind>.json`, `events/objects.json`
  - Content: event kinds with body schema, scopes, authors and ciphertext limit (consistent with `enums/event-kinds.json`); bodies; kind-restricted envelopes (device kinds, `operation.params`, all but terminal, terminal)
  - Owner: CTR-03
- Path: `outbox/item.json`, `outbox/<item_kind>.json`, `outbox/objects.json`
  - Content: items of `POST /v1/device/outbox` and their bodies per item kind
  - Owner: CTR-03
- Path: `credentials/<kind>.json`, `requests/<kind>.{request,response}.json`
  - Content: plaintext bodies of credential records and of device requests and responses
  - Owner: CTR-03
- Path: `log/membership/<type>.json`, `log/platform/<type>.json`, `log/invitation-package.json`, `log/session-statement.json`
  - Content: one schema per membership- and platform-log entry type (thin over `common.json`), the invitation package plaintext, the session statement text
  - Owner: CTR-03
- Path: `guest/`, `mcp/`, `ops/`, `audit/`, `model-catalog.json`
  - Content: guest control protocol and journal, MCP, operation types, audit details, model catalog
  - Owner: CTR-02
- Path: `guest/INDEX.json`, `guest/journal/INDEX.json`
  - Content: guest control endpoints (03-api.md section 7.1) and journal kinds with their schemas
  - Owner: CTR-02
- Path: `mcp/INDEX.json`, `mcp/hook-deny-reasons.json`
  - Content: JSON-RPC methods, platform tools, hook events; the fixed deny sentences, block reason and notice template
  - Owner: CTR-02
- Path: `ops/INDEX.json`, `ops/dedupe-fields.json`, `ops/rules.json`
  - Content: operation types; dedupe fields and windows; formal rules a schema cannot state (branch, path, secret patterns, limits) with examples
  - Owner: CTR-02
- Path: `workflow-dispatch.json`
  - Content: the allowlist, the hard deny and the ref rules of `github.workflow_dispatch` (ADR-1259, rule E-76), applied by `ops/objects.json#/$defs/params_github_workflow_dispatch`; the runner ships a byte copy (`src/agent_runner/operations/contracts/workflow-dispatch.json`); an entry is a reviewed change of this file (`docs/platform/runbooks/operator-github.md` section 5)
  - Owner: ADR-1259
- Path: `audit/<action>.json`
  - Content: `detail` of the audit rows of each action of `enums/audit-actions.json` (flat metadata)
  - Owner: CTR-02
- Path: `launcher/objects.json`
  - Content: the contract of the minimal VM launcher of a runner device (ADR-2020 section 4): the order the hub signs (`launcher-order/v1`), the result of one order (`launcher-result/v1`) and the periodic report (`launcher-report/v1`), each versioned by its field `schema`; the routes are the rows of `api/INDEX.json` owned by ML-03
  - Owner: ML-03
- Path: `skills/manifest.json`
  - Content: the manifest of an organization skill source and the delivered skill (ADR-433)
  - Owner: ORG-SKILLS
- Path: `model-catalog.example.json`
  - Content: example catalog with the platform default (data, not a schema)
  - Owner: CTR-02
- Path: `vectors/`, `tools/make_vectors.py`
  - Content: crypto test vectors and their generator
  - Owner: CRY-01/CRY-02
- Path: `tasks/title.json`
  - Content: cases of the task title derivation (`06-web.md` section 4.2): `prompt` → `title`, the whitespace and line-break sets in `about`; hand-maintained data (no generator), consumed by the web core and the runner
  - Owner: WCR-01
- Path: `tasks/analysis.json`
  - Content: the fixed title and prompt of an analysis task per language (ADR-097 sections 1 and 6) and their vectors; hand-maintained data, consumed by the web core and the agent tool
  - Owner: KOR-53
- Path: `release/rollout-status.json`
  - Content: status texts of the release target with the step records of a rollout and what a reader says of them (ADR-1821 section 11); hand-maintained data (no generator), consumed by the tests of the web core and of the agent tool
  - Owner: ADR-1821
- Path: `subscriptions/kinds.json`
  - Content: the registry of the subscription kinds (ADR-3383), the only place that names one; hand-maintained data, shipped as byte copies by the hub and the runner and compared with the typed twin of the web core
  - Owner: ADR-3383
- Path: `query/fields.json`
  - Content: the field lists and functions of the query language (ADR-906 section 6): what the hub evaluates (equal to its registry), what only a client evaluates, which names resolve through which sealed profiles; hand-maintained data, consumed by the tests of the hub and of the agent tool and, with work package WM-11, by the web core
  - Owner: WM-10
- Path: `vectors/query/*.json`
  - Content: shared vectors of the query language: parser, resolver and splitter, evaluation, the rule of days, the values at their edges, registered fields and functions, the letters, the comparison of a text; hand-maintained data (no generator), except `letters.json`, which `generated_letters` of `tests/platform/tool/test_taskquery.py` generates
  - Owner: WM-10
- Path: `fixtures/<schema path without .json>/{valid,invalid}/*.json`
  - Content: examples per schema
  - Owner: the owner of the schema
- Path: `tools/validate.mjs`, `package.json`
  - Content: TypeScript-side harness (Ajv)
  - Owner: CTR-01
- Path: `changes/<package id>.md`
  - Content: note of every later contract change (ADR-027 section 3)
  - Owner: the changing package

A change of the contracts the guest validates against (below `guest/` and `mcp/`, and the parts of other files they
reference) also adds `src/agent_guest/contract_changes/<NAME>.json` with `python scripts/guest_version.py --record
<NAME> --summary "<one sentence>"`: the guest version is derived from these files, and the runner gives the new fields
only to guests with the change (`guest_features.Change("<NAME>")`, ADR-491).
NAME is the ticket or ADR of the change,
with a suffix when one ticket has several pull requests (`HOT-52-waiting`), so two pull requests never add the same
file.
A change that reached develop without its file, or two that crossed so that develop's guest contracts cannot be
read, is repaired by a new one that names the commit (`--record <NAME> --summary "<one sentence>" --covers <commit>`).

## Rules

- JSON Schema **Draft 2020-12**.
  Every schema file starts with `$schema`, `$id` (`https://agent.dfx.swiss/contracts/`
  + its path; an identifier, never fetched), `title` and `description`.
    A JSON file is a schema exactly when its top
    level declares `$schema`; other JSON files (enums, `INDEX.json`, fixtures, vectors) are data.
- References are relative (`../common.json#/$defs/uuid`, `objects.json#/$defs/task_row`, `#/$defs/x`) and always point
  at a named definition under `$defs`.
  One exception: an endpoint whose whole answer is the one of another endpoint names that response contract beside it (`device-operations-answer.response.json`: `device-operations.response.json`).
- `additionalProperties: false` on every object with `properties`; maps keyed by IDs (no `properties`) carry a value
  schema in `additionalProperties`.
  Unknown fields are refused (`400 request_invalid`).
- Exception for **third-party input** only (Claude Code hook bodies `mcp/hooks/*.request.json`, the MCP `clientInfo`):
  an object may be open with `additionalProperties: {}` if it carries `"$comment": "open: <producer>"`.
  The listed
  properties are still checked; unknown fields are ignored so that a new Claude Code field never makes a hook fail
  (and thereby fail open).
  `tests/platform/contracts/test_ctr02.py` pins the places where this is allowed.
- Integers are JSON integers: booleans and floats (also `4.0`) are refused.
  Implementations check this explicitly
  where their language blurs it (Python `bool` is an `int`; the harness redefines `integer`).
- `pattern` is anchored (`^…$`) and restricted to the common subset of Python `re` and ECMA-262 (explicit character
  classes, groups `(…)`/`(?:…)`, alternation, quantifiers); no `\d`, `\w`, `\s`, `\b`, `\Z`, lookaround or named
  groups (the harness checks it).
  `$` matches only at the very end of the string: Python implementations must not let
  it match before a trailing line feed (use `\Z` or `fullmatch` internally).
- Bytes are canonical b64u without padding (`common.json#/$defs/b64u`); fixed sizes use `b64u_<bytes>`.
- Query parameters are described as an object of text values (`request_kind: "query"` in `INDEX.json`); a repeatable
  parameter (`terminal=`, `cursor=`) is an array of text values.
  Path parameters are listed by `path_params` in
  `INDEX.json`, naming a definition of `common.json`.
  Streaming endpoints (`/v1/stream`, `/v1/device/ws`) have
  `request_kind: "stream"`; their `request`/`response` name the schemas of the query and of the frames.
- `INDEX.json` rows with `request`/`response` `null` are allowed only for an owner listed in `pending_owners`; an
  owner removes itself when it has delivered all of its schemas.
  The tables that `INDEX.json` is checked against are
  `tests/platform/contracts/spec/endpoints-<package>.json` (one file per contract package).
- List responses are objects with a named array (`{"tasks": [...], "next_before": ...}`), never bare arrays.
- Size limits come from `03-api.md` section 12 and `04-crypto.md` E8 (`maxLength` of b64u = encoded length of the byte
  limit).
- Every message schema has fixtures: at least one valid and one invalid example (missing required field, extra field,
  wrong type, plus targeted cases).
  Definition libraries (`common.json`, `api/objects.json`) are covered through the
  schemas that use them and the format table of `tests/platform/contracts/test_common.py`.
- Built cases instead of fixture files: the App form of `credentials/github.json` (`$defs/app_form`, ADR-681) holds a
  private key in PEM, which the secret scan refuses in a committed file.
  Its cases are built at test time in
  `tests/platform/contracts/app_form.py`: `VALID` (`basic`, `full`), `INVALID` (a missing required field, an extra
  field, a wrong type and targeted cases, each one change from `basic`) and `mutations` (per valid case: each required
  field left out, an unknown field and each field `null`, at the top level and in `app`).
  `test_github_app_form.py`
  checks them with the Python harness, the Ajv harness and the runner's `app.app_of`, which must agree.

## Allowed schema keywords

The subset implemented by the guest's standard-library validator (GST-01).
Any other keyword fails the harness.

Assertions and applicators:

- `type`
- `properties`
- `required`
- `additionalProperties`
- `enum`
- `const`
- `pattern`
- `minLength`
- `maxLength`
- `minimum`
- `maximum`
- `items`
- `minItems`
- `maxItems`
- `uniqueItems` (only `true`)
- `minProperties`
- `maxProperties`
- `propertyNames`
- `$ref`
- `$defs`
- `oneOf`
- `anyOf`
- `not` (one schema object; ADR-1259: the hard deny and the ref rules of `workflow-dispatch.json`, which no other
  part of a schema can lift; ADR-2813: `org_unique_name`, never the form of a UUID)

Annotations:

- `$schema`
- `$id`
- `title`
- `description`
- `$comment`

`type` is a single name (unions are written with `anyOf`).
`$ref` may have sibling keywords (Draft 2020-12 semantics: both
apply).
`format` is not used: formats are named `$defs` with a `pattern`.

## Harness

- Python: `tests/platform/contracts/` (`harness.py`: `Contracts.load()`, `Contracts.validate(path, instance)`); run by
  `make platform-test`.
  It checks the metaschema, `$id`, the keyword whitelist, closed objects, `$ref` resolution, the
  fixtures (plus generated mutations), `INDEX.json` against the endpoint tables of `03-api.md` and the enums against
  `03-api.md`, `04-crypto.md` and `02-data-model.md`.
- TypeScript: `node contracts/tools/validate.mjs` after `npm ci` in `contracts/` (Ajv, a development dependency of
  this directory only).
  It compiles every schema in strict mode and classifies every fixture; `make platform-test`
  runs it, the web tests import `loadContracts()` from it (WEB-01).
