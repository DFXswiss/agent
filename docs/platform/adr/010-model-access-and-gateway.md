# ADR-010: Model access and model gateway (KONZEPT §4, §14.4)

Status: Accepted (2026-11-21)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the gateway in the VM forwards to the central model relay, which injects the provider credential (§3); on platform devices - devices of an organization keep this decision until D-538-1 (§6).
Amended by [ADR-791](791-one-model-and-provider-family-per-session.md) (2026-12-08): the selection binds a session to
the provider family of its first access and to its model for its lifetime; later selections stay in that family.

- [KONZEPT](../KONZEPT.md): §4, §6, §14.4
- Deviates from DESIGN.md: no
- Summary: Model access and model gateway

## Context
- KONZEPT §4: Claude Code only; users may store a Claude subscription or an Anthropic API key; without own credentials and hardware DFX servers and DFX model access via OpenRouter with DeepSeek as default; compatibility to be checked.
- Spike C (Claude Code 2.1.330): all 12 tested DeepSeek models work via OpenRouter without proxy or patch (tools, MCP, multi-turn, 100k context, errors). `deepseek/deepseek-v4.1-flash-1017`: full tool turn 0.13 ¢, 100k question 1.5 ¢. Claude Code's own cost figures use Opus prices for unknown models (30–40× too high); real cost arrives as `usage.cost` in the OpenRouter stream. Subscription quotas only via `GET /api/oauth/usage` (unofficial).
- Spike B: the session sandbox has no network except port 7700; credentials must not enter the sandbox.

## Decision
- Access kinds per session: `subscription`, `api_key`, `platform` (DFX OpenRouter key, only on platform devices). Selection: user preference (`auto` = subscription → API key → platform), credential availability on the device.
- Default platform model: `deepseek/deepseek-v4.1-flash-1017` (fixed snapshot, not a `~latest` alias); all Claude Code model slots set to it.
- The guest **model gateway** (`/model/…` on 127.0.0.1:7700) authenticates the session token, injects the provider credential (API key → `x-api-key`; OpenRouter → Bearer; subscription → Bearer + `anthropic-beta: oauth-2025-04-20`), enforces the model allow-list (refused otherwise), checks the provider allow-list for OpenRouter by audit only (`model.provider_outside_allowlist`, never blocked), and records usage per request. Credentials live only in the gateway's memory.
- Cost: OpenRouter = stream `usage.cost` (`provider`); API key = list price from the runner model catalog; subscription = list-price equivalent, flagged. Context % = last request's input + cache tokens / catalog context window.
- Quotas: subscription usage endpoint polled every 900 s (≥ 300 s); OpenRouter key spend via `/api/v1/key`.
- OpenRouter upstream routing varies per request (11 providers observed): the platform key must carry an OpenRouter guardrail (ZDR providers / allow-list / budget); every response's `provider` is recorded and audited, out-of-list providers raise a warning (audited, counted, not blocked).
- Subscription setup tokens: whether the OAuth usage endpoint accepts them is unverified; quota polling and the account email are therefore optional and feature-detected (UI: "not available"). The gateway path with a subscription token is verified by a LIVE check already in M0 (read-only current access token, never refresh).

## Note (2026-11-21, M0): LIVE-03 result
LIVE-03 passed (ADR-029, `docs/platform/measurements/M0.md` in the agent repository): a read-only current access
token of a subscription answered a Claude Code turn through the guest model gateway (HTTP 200), and the usage
endpoint accepted the same token (HTTP 200, windows `five_hour` and `seven_day`). Setup tokens remain untested, so
quota polling stays feature-detected as decided above.

## Addendum (2026-12-02): OpenAI Responses transport

The same peer-bound gateway accepts the additive `POST /model/v1/responses` wire for an explicitly provisioned
OpenAI credential. It uses the public Responses upstream without redirects, keeps credentials outside the session,
requires a confirmed turn and stateless streaming input, and keeps its headers and usage parsing separate from the
Messages wire. API-key and approved plan credentials share this transport but remain explicit credential choices.
This addendum supplies the transport; the Codex launcher, its access order and the onboarding of the key are
ADR-431.

## Consequences
- Usage/cost/context are tamper-resistant (gateway, not the session).
- Subscription via gateway injection is unverified with a real subscription token through a proxy; verified in the LIVE test with a read-only access token.
- The usage endpoint may change; failure only hides quotas.

## Alternatives considered
Credentials in the session environment (leak into sandbox), stream-json mode as metrics source (ADR-025), Claude Code's cost fields (wrong for OpenRouter).

## Deviation from DESIGN.md
None (model traffic never passes through the hub; DESIGN §25.18 refusal respected). DESIGN §25.13 broker idea is replaced by a platform key on platform devices.
