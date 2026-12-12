# ADR-456: Installable web app with push notifications

Status: Accepted (2026-12-02; request of the owner of the same day: "Die website soll als PWA installiert werden können
inkl Push Benachrichtigungen analog 21gifts/app").

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: The website can be installed on a phone and a desktop and sends push notifications when a task is done, failed, waits for its person or was assigned to someone.
  Push is standard Web Push without a vendor kit; the subscriptions are stored on the hub; the payload holds no content.
  Extends ADR-020, which ruled web push out for v1.

## Context

- ADR-020 kept notifications inside the app: "No e-mail and no web push in v1 (the hub would need addresses or push
  endpoints; a later ADR may add opt-in channels)".
  People who are not in the app were not reached.
- DESIGN.md §25.14 and `docs/central-operation.md` §13 already describe the phone app: standard Web Push with a key
  pair of the hub used only for push, encrypted for the receiving browser, no vendor kit.
- 21gifts/app has the same feature in production: a push-only service worker (`public/sw.js`), the subscription logic
  with renewal after a key change (`src/lib/push.ts`), the device switch with the iPhone hint
  (`src/components/PushToggle.tsx`) and the click that opens the right page (`src/components/PushOpenListener.tsx`).
  This ADR reuses that design.
- Rule E-50: everything a person sets up is stored on agent.dfx.swiss and works on every device without a step per
  device.
  The hub never sees task titles or texts in plaintext (04-crypto.md §7).

## Decision

1. **Installable.**
   The build writes `manifest.webmanifest`, the app icons and `sw.js` next to `index.html`; the hub
   delivers them (06-web.md §10.6) and the CSP gains `manifest-src 'self'; worker-src 'self'`, nothing else.
2. **A worker for push only.**
   The service worker has no `fetch` handler and caches no part of the app: it cannot
   serve or keep code, so the integrity checks of every script (06-web.md §10.2) stay as they are.
   It is registered
   only when a person switches push on; every start of the app asks it to update (`updateViaCache: 'none'`,
   `skipWaiting`, `clients.claim`).
3. **Which notifications are pushed.**
   The existing rules of ADR-020 decide who is notified; push is one more way of
   delivering their rows, from the one place every row passes (`publish_rows`): `task.idle` (a task is done),
   `task.failed`, `task.attention` in `needs_decision` (a question or approval, another decision, or a task captured
   for a person, ADR-351) and in `blocked`, and `task.reply`.
   Every other kind stays in the app.
4. **Stored centrally.**
   `hub.push_subscription` holds each browser's endpoint and keys for its user (hub migration
   0067); every device lists and removes every subscription of the account (Settings → Push notifications, and the
   tool's `notifications push-devices` / `push-remove`).
   Only the browser's permission is given on the device itself -
   the browser asks for it and no server can.
   The VAPID key pair (`hub.push_key`) is created by the hub on first use:
   no secret on any machine, no operator step.
5. **No content.**
   The payload is `{v, kind, variant, url, tag, notification_id, lang, unread}`; the service worker
   turns `variant` into a fixed sentence in German or English.
   It is encrypted for the browser (RFC 8291), so the push
   service of the browser vendor reads nothing, and the hub sends nothing it does not already hold in plaintext
   (kinds, IDs, counts).
6. **Only to push services.**
   The hub sends only to `https` endpoints of the known push services (Apple, Google,
   Mozilla, Microsoft); any other address, an internal one above all, is refused when it is stored.
   A push service that
   answers 404 or 410 has dropped the subscription: the hub deletes it (since rule [E-66](../KONZEPT.md#e-66),
   2026-12-08, its row is kept in `hub.row_history` with the endpoint only as `endpoint_sha256` and without its keys, `02-data-model.md` §2.10).

## Consequences

- People get the notifications of their tasks on the phone without opening the app; on an iPhone only in the app added
  to the home screen (iOS 16.4 and later), which the settings section explains.
- A failed send is not retried; the notification stays in the app's list.
- The hub makes outgoing requests to the push services; their hosts are fixed in `agent_hub.push.webpush`.

## Alternatives considered

- A vendor SDK (Firebase): a third-party script in the app and an account with the vendor - refused (DESIGN.md §25.14).
- Keeping the subscription only in the browser: contradicts E-50; the hub must know it to send.
- Texts composed by the hub: the hub would need the person's language for every row; a fixed sentence per variant in
  the worker keeps the payload free of content.
- A worker that also caches the app for offline use: it would serve code past the integrity checks of 06-web.md §10.2.

## Deviation from DESIGN.md

None.
DESIGN.md §25.14 describes this design; withdrawing a notification on the person's other devices once it is read
is not part of this step.
