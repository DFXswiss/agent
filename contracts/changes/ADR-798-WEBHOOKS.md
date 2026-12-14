# ADR-798 addendum 1 (GitHub webhooks) – contract changes

ADR-027 section 3 (additive).
GitHub tells the hub when something changes, so waiting for checks costs no GitHub
requests (ADR-798 addendum 1).

## API (`api/INDEX.json`, sections 4.17 and 6.1 of 03-api.md)
- Endpoint: `POST /v1/github/webhooks` (`github-webhooks`)
  - Right: `anon`, the hook's signature
  - Purpose: a GitHub delivery; rate class `webhook`
- Endpoint: `POST /v1/platform/github-hooks` (`platform-github-hooks-create`)
  - Right: `platform:operator`
  - Purpose: a new hook of a GitHub owner, its secret answered once
- Endpoint: `GET /v1/platform/github-hooks` (`platform-github-hooks`)
  - Right: `platform:admin`
  - Purpose: the newest 100 hooks with their deliveries (`truncated` when older ones were left out), never a secret
- Endpoint: `POST /v1/platform/github-hooks/{id}/retire` (`platform-github-hooks-retire`)
  - Right: `platform:operator`
  - Purpose: end a hook
- Endpoint: `GET /v1/device/github-events` (`device-github-events`)
  - Right: `device`, platform devices only
  - Purpose: the deliveries after a `seq`, their routed fields only sealed for the platform key (`epoch`, `sealed`), and the epoch new deliveries are sealed for (`epoch`); a hook's last delivery is `delivered_at` (a runner of before goes live on `last_delivery_at` only)

## Live channel
Device hint `github_events {}` (platform devices only).

## Operations
`github.get_checks`: parameter `wait_seconds` (0-1800); result fields `waited_seconds` and `wait_ended`
(`finished`, `no_checks`, `timed_out`, `restart`) when a wait was asked for.

## Audit
Actions `github_hook.create` (`{owner, rotated}`), `github_hook.retire` (`{owner}`), `read.device.github_events` and
`read.platform.github_hooks`.
