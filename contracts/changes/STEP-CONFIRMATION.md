# STEP-CONFIRMATION: the person's confirmation of a step of the person (ADR-1750 gap G1)

- New hub error code `confirmation_required` (403) in `enums/error-codes.json`, with the detail keys `confirmation_id` and `expires_at` in `common.json` `error`.
- While the feature `step_confirmation` is on, an active agent of an account with a passkey, a local agent and the hosted orchestrator alike, gets `403 confirmation_required` on a route of `agents.scope.ORCHESTRATOR_EXCEPTIONS` and on a trust entry of `POST /v1/orgs/{org}/log` until the person confirmed exactly that request.
- A request the person declined is refused `403 forbidden` with the reason `confirmation_declined` until its confirmation expires.
- New routes behind the feature: `GET /v1/me/step-confirmations`, `POST /v1/me/step-confirmations/{confirmation_id}/confirm` (a browser session only, an entry of `agents.scope.EXCEPTIONS`) and `POST /v1/me/step-confirmations/{confirmation_id}/decline`.
- New objects `step_confirmation`, `step_confirmation_decided` and `step_confirmation_fields` in `api/objects.json`; each confirmation names the decisive fields of its body (`fields`: top-level booleans, integers, nulls and UUIDs, at most 16) that the person sees before confirming.
- New audit actions `auth.step_confirmation` (detail `step`, `method`, `route`, `agent`) and `read.me.step_confirmations`.
- `GET /v1/config` names the feature `step_confirmation`.
- Since 2026-12-26 an agent paired to a session makes an admin of an organization only with this confirmation (ADR-1528 section 3): an `invite` with the role `admin` at `POST /v1/orgs/{org}/invites`, an `admit` with it or a `role` change to it at `POST /v1/orgs/{org}/log`.
  The hosted orchestrator gets `403 confirmation_required`, whose `fields` name `makes_admin` (true) and, except for an invitation, `account` (the account's ID); where no confirmation is possible the answer is `403 forbidden` with reason `human_only`.
  A batch holds one such entry and no `trust` entry beside it (`400 request_invalid`), and `POST /v1/agent/identity` and `POST /v1/me/agents` take none in their batches.
  A browser session and a local agent are unchanged.
- Since ADR-5003 a trust entry, an entry that makes an admin and nine routes need no confirmation any more ([note](ADR-5003.md)); `fields` names neither `makes_admin` nor `account` in new confirmations.
