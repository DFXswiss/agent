# PWA-PUSH – contract changes

ADR-027 section 3 (additive).
Request of 2026-12-02: the website can be installed as an app with push notifications
(KONZEPT E-50: the subscriptions are stored on agent.dfx.swiss).

## API (`api/INDEX.json`, section 4.9 of 03-api.md)
| Endpoint | Right | Purpose |
|---|---|---|
| `GET /v1/push/key` (`push-key`) | `user` | the hub's VAPID public key (RFC 8292) |
| `GET /v1/me/push-subscriptions` (`push-subscriptions-list`) | `user` | every own push subscription (service, times, SHA-256 of the endpoint) |
| `POST /v1/me/push-subscriptions` (`push-subscriptions-create`) | `user` | store this browser's subscription `{endpoint, keys, lang}` |
| `DELETE /v1/me/push-subscriptions/{id}` (`push-subscriptions-delete`) | `user` | remove an own subscription |

## Audit
Actions `notification.push_subscribe` (`{service, created}`), `notification.push_unsubscribe` (`{service}`),
`read.push.key` and `read.me.push_subscriptions`.
