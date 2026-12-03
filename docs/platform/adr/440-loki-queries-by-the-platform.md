# ADR-440: Sessions query production logs through the platform with the operation `loki.query` – the owner's sealed Loki login, released to workgroups, used by the device itself, read only

Status: Proposed (2026-12-02)

- [KONZEPT](../KONZEPT.md): [§10 Punkt 3](../KONZEPT.md#k-10-b3), [E-05](../KONZEPT.md#e-05), [E-19](../KONZEPT.md#e-19), [E-31](../KONZEPT.md#e-31)
- Deviates from DESIGN.md: no
- Summary: Sessions query the production logs (Loki) the way they query the DFX debug endpoint (ADR-110): the owner's Loki login as the credential `loki` (the password only on stdin, sealed under the owner's `CK`), released to workgroups, used by the device itself with the read-only operation `loki.query` only for the owner's own instructions; one path of the log store (`query_range`), bounded queries and answers; the log store's refusals in plain words; audit `loki.read` with the time range, limit, number of entries and result, never the query, a label value or a log line

## Context
- The owner decision of 2026-12-02: platform sessions get read-only access to the production logs the
  same way they already get the DFX debug endpoint (ADR-110): the platform holds the credential, the session never
  sees it, every query is audited and bounded.
- Rules: [§10 point 3](../KONZEPT.md#k-10-b3) (a session executes nothing itself, everything is a platform
  operation), [E-31](../KONZEPT.md#e-31) (a person's access is used only where the person switches it on),
  [E-05](../KONZEPT.md#e-05) (a refusal names its remedy), A15/E-19 (a personal connection is never used on behalf of
  another person, [ADR-070](070-personal-connections-follow-the-instruction.md));
  [ADR-099](099-mailboxes-read-by-the-platform.md) §1: what the device can do itself with a credential the session
  must not see is a platform operation.
- Built before: ADR-110 – the single credential kind `dfx_debug` with its release `use {wgs}`, the owner-only access
  check, the per-owner admission bound of the runner (`dfx_admitted_at`, runner migration 0046), the audit item
  `dfx.read` through the outbox. This ADR reuses each of them, generalised by kind and operation type.

## Decision

### 1. An operation, executed by the device
The log store is queried by the runner on the device, never by a session or in a VM: the operation type `loki.query`
(class `read`, no dedupe: every query is a new read). The device opens the owner's login for the one query, sends it
and answers the result to the session. Neither the user nor the password reaches a session, a VM, an event, a log
line or an audit row. No MCP tool: sessions use `request_operation {type: "loki.query", params}`.

### 2. The Loki login as a platform credential
- A new credential kind `loki`, one record per user (primary, like `dfx_debug`), sealed under the user's `CK`; the
  hub never sees its content. Body (`contracts/credentials/loki.json`): `url` (`https://` host, optional port, up to
  eight path segments – the same shape as `dfx_debug`'s `api_url`), `user` (`[A-Za-z0-9._-]{1,64}`), `password`
  (printable ASCII, 1–256) and the optional release `use {wgs}` (§3).
- Agent tool: `agent-platform credentials set-loki --url <url> --user <login> [--release <wg>]...` reads the password
  from standard input only; without `--release` the stored release stays. `agent-platform credentials release-loki
  --wg <wg>... | --none` changes only the release. `credentials list` shows the URL, the user and the released
  workgroups, never the password; `credentials delete --kind loki` removes it. These are the commands of ADR-110 §2,
  generalised: one implementation stores and releases both kinds. The hub's change notices learn the kind (hub
  migration `0074_loki_credential`); a `CK` rotation carries up to eight records now.

### 3. Who may use it (E-31, A15)
Exactly ADR-110 §3, with the same shared check (`agent_runner.credentials.owner_access`): the session belongs to a
task of the login's owner and the instruction of the turn is the owner's (a continuation of the owner's own turn
counts), the record opens on the device, its sealed release names the session's workgroup and the owner has explicit
`read` or `write` access to it now. The refusals name the remedy (`set-loki`, `release-loki`). The result is sealed in
the task's events under the workgroup key: the release per workgroup is the owner's decision about that audience.
Logs can contain personal data; nothing is released by default.

**Anthropic only.** The log store's personal-data exception, under which it admits the platform's queries, covers
Anthropic's models only. The access check therefore first refuses, with `rights_denied`
("Production logs may only be read by sessions that run on an Anthropic model (personal-data exception of the log
store)."), every session whose recorded model access (`runner.session.model_access`, set at the start and on every
switch) is not one of the owner's Anthropic accesses (`api_key`, `subscription`, whose upstream is the Anthropic API;
`model.provision.CREDENTIAL_KINDS`): the platform access (OpenRouter) and an access not known yet. The lines can reach
every other session of the task (an instruction to a subagent, a subagent's answer), so the check then refuses the
same way ("Production logs may only be read while every running session of this task runs on an Anthropic model
(personal-data exception of the log store).") while any session of the task that has not ended (`stopped`, `failed`)
has a recorded model access outside these, or none yet (`agent_runner.loki.reads.task_outside`): for example a
subagent on a platform model, or a main session already moved to `platform`. A session in state `resuming` counts as
outside whatever its recorded access: a resume (also the suspend and resume of a fallback move) records the new access
only once the session runs again, so while it resumes the column may still name the old Anthropic access. The check runs in the pre-check and again
at the execution, so a session switched to another model in between is refused too.

**After a read, the logs stay with Anthropic.** Log lines a session has read stay in its transcript and can reach the
other sessions of its task (a subagent's answer, an instruction to a subagent, the context checkpoint a restarted
session continues from). Once a
`loki.query` of a task is executing or succeeded - its row in `runner.operation` in one of these states is the mark
(`agent_runner.loki.reads`), **no runner migration**; the runner records `succeeded` only after the query returned, so
the mark already holds while it runs, and a query that ended `failed` stops counting - the model access selection never moves a session of that task to an access outside Anthropic: the step
`platform` is left out of every start, resume and fallback (`model.access.walk`), whatever the owner's fallback
settings (`operator_to_platform`, `own_to_dfx`) or the task's consent allow. What is left decides as for any used-up
access: a running main session waits with `model_quota_exhausted` until an Anthropic access is free again, a subagent
ends with `model_quota_exhausted`, and a start or resume without any Anthropic access fails with
`model_quota_exhausted`; a new subagent, whatever model it asks for, never starts outside Anthropic, and one that
requires a model of another access is refused with the plain reason ("This task has read production logs …"). The
mark and the check of the task's sessions are local to the device that ran the query.

### 4. The query
- Parameters (`contracts/ops/objects.json#/$defs/params_loki_query`): `query` (LogQL, printable, 1–2048 characters,
  required); either `since_minutes` (1–1440, default 60) or `start` and `end` (UTC times: `end` not in the future
  beyond 60 s, `end` after `start`, at most 24 h apart, `start` at most 30 days ago); `limit` (1–1000, default 100);
  `direction` (`backward`, the default, or `forward`); `step` (1–3600 seconds, optional). A violation is
  `params_invalid` with pointers.
- Request: `GET {url}/loki/api/v1/query_range` with HTTP Basic authentication, start and end in nanoseconds, 30 s,
  no redirects, `https` only. No other path of the log store is ever called.
- Result: `{result_type, entries: [{ts, labels, line}], series: [{labels, values}], rows_total, truncated}`. Streams
  are merged into `entries`, ordered by time in the requested direction; a metric query answers `series`. A line is
  cut to 2000 characters; the last entries (or series) are left out (`truncated`) until the answer is at most
  200 KiB.
- **Read only.** The client knows one path, a `GET`.

### 5. Refusals, limits and audit
- The runner bounds the queries of one login in the pre-check over every session of the owner on the device: at most
  2 admitted queries open at once and at most 20 admitted in the last 60 s (`limit_exceeded` beyond). It is the bound
  of ADR-110 §6, generalised by operation type: the admission is recorded in the same column
  `runner.operation.dfx_admitted_at`, counted per type – **no runner migration**.
- The log store's refusals reach the session in plain words (E-05): `400` → `params_invalid` with the store's message
  (e.g. a LogQL parse error); `401` → `upstream_error` naming the owner's remedy (store the login again); `403` →
  `upstream_error` (the login is not admitted to the query path); `429`/`5xx` → `upstream_error`, retryable; no answer
  in 30 s → `timeout`, retryable; an answer that is not JSON or of an unknown shape → `upstream_error`. A message
  passes only as printable ASCII, bounded, with the login's user and password replaced by `[hidden]`.
- The runner writes the audit item `loki.read` (target kind `credential`, target the login record) for every attempt
  that reached the log store: `{operation_id, owner_id, range_seconds, limit, entries, result}`. Never the query
  text, a label value or a log line.

### 6. Rights profiles
`loki.query` is an operation type of class `read`: the built-in roles keep it; a profile whose operation list leaves it
out forbids it (`rights_denied`, ADR-094 §3).

## Consequences
- Each person who lets sessions query keeps a login of their own on the log store, named `<who>-platform` (for
  example `someone-platform`): the store attributes each query to that person, and the login can be revoked alone.
- The hub learns that a user keeps a Loki login (kind and version), never its content; from the audit it learns when
  a session queried, over which time range, with which limit and how many entries came back.
- The bundled contracts change: guest version minor bump; an older guest refuses the type locally (`unknown_type`).
- The files named `agents.md` (`docs/platform/agents.md`, `web/public/agents.md`) are byte-identical copies of
  `src/agent_platform/guide.md`; they follow it with this change.
- Not part of this decision: a settings section of the web client for the login, a release to other people's tasks,
  any other path of the log store (labels, series, tail).

## Alternatives considered
- A Loki CLI (`logcli`) in the work VM with the login injected: the password would sit in a VM (§10 point 3, ADR-099
  §1).
- One shared login released to every session of a workgroup: it needs the hub's release mirror of ADR-099 §3 and
  loses the attribution of each query to one person.
- A dedicated MCP tool `loki_query`: one more tool in every profile check and guest; `request_operation` already
  records, audits and checks profiles.

## Deviation from DESIGN.md
None.
