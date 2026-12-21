# ADR-1937: The hub takes every GitHub webhook event and stores every delivery

Status: Proposed (2026-12-21); the concept of step 1 of rule [E-94](../KONZEPT.md#e-94), which the owner decided on 2026-12-21.
It changes no code, no runtime behaviour, no permission and no secret by itself; the implementation follows in the pull requests of section 5.

- [KONZEPT](../KONZEPT.md): [E-94](../KONZEPT.md#e-94), [E-93](../KONZEPT.md#e-93), [E-87](../KONZEPT.md#e-87), [E-83](../KONZEPT.md#e-83), [E-67](../KONZEPT.md#e-67), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: The hub subscribes to every webhook event GitHub offers, accepts every delivery signed for an active hook and stores it completely, unchanged and in the clear, before anything uses it.
  Step 1 is only this: receive and store.
  Using the stored deliveries is step 2 and has its own decision.
  The built state accepts eleven events and keeps almost nothing of a delivery; those are the gaps of section 2, not exceptions.

(Numbered after its pull request, `adr/README.md`.)

## 1. The rule

The owner on 2026-12-21 ([E-94](../KONZEPT.md#e-94)): the platform takes every webhook GitHub offers without cost, every one, and every message is stored.
Using this information comes afterwards, as a process of its own.
The most important part is step 1: the deliveries are received and stored.
On the question how a complete delivery is stored, which also carries texts and code excerpts of private repositories, the owner decided: completely and in the clear.

Why it matters: a delivery costs no request of GitHub's rate limit, while a read does.
On 2026-12-21 the App installation of the platform's first organization spent about 5 000 counted requests an hour in five hours in which one session operation used GitHub and no pull request of that organization changed (`hub.github_budget_count` and `hub.operation`, 01:00 to 06:00 UTC).
What a delivery already told the hub need not be asked again.

## 2. The built state and its gaps

Measured on the production hub on 2026-12-21 with read-only queries, and read from the code at `develop` 151a3df.

| Fact | Built state | Source |
|---|---|---|
| Events accepted | 11, every other one is answered `ignored` and not stored | `agent_hub.webhooks.deliveries.EVENTS` |
| Events GitHub documents | 78 | GitHub's page "Webhook events and payloads" |
| Stored per delivery | event, action, two times and four routed fields, sealed in 211 bytes on average | `hub.github_delivery` |
| Payload | dropped after the hand-off in memory | `agent_hub.webhooks.routes` |
| Largest delivery read | 1 MiB, a larger one is refused `413` | `routes.MAX_BODY` |
| Largest delivery GitHub sends | 25 MB | GitHub's page, "Payload cap" |
| Deliveries stored per day | 11 246 to 76 049 from 2026-12-15 to 2026-12-21 | `hub.github_delivery_count` |
| Deliveries refused for the owner | 20 334 in those seven days | `hub.github_delivery_count`, reason `owner` |
| Rows and size of the table | 349 712 rows, 191 MB | `hub.github_delivery` |
| Time of the route | 58 ms and 76 ms with 18 and 23 statements in two requests read | the hub's request log |
| Missed deliveries | nothing fetches them again | no such job exists |

The size of a payload is not measured anywhere today: the hub does not record it.

What GitHub says about deliveries, on its pages read on 2026-12-21:

- A server must answer a delivery with a `2XX` status within 10 seconds, or GitHub records a failure.
- GitHub does not redeliver a failed delivery by itself.
- A delivery of the past 3 days can be redelivered on request.
- A payload is capped at 25 MB, and GitHub does not deliver an event whose payload would be larger.

## 3. Which webhook brings which event

No single kind of webhook brings every event.
Of the 78 events, an organization webhook can bring 66 and the webhook of a GitHub App 70; together they bring 76.

| Events | Organization webhook | App webhook | Count |
|---|---|---|---|
| in both | yes | yes | 60 |
| only for an App | no | yes | 10 |
| only for an organization or repository | yes | no | 6 |
| for neither | no | no | 2 |

- Only an App gets `deployment_protection_rule`, `deployment_review`, `github_app_authorization`, `installation`, `installation_repositories`, `installation_target`, `merge_group`, `repository_dispatch`, `security_advisory` and `workflow_dispatch`.
- Only an organization or repository webhook gets `package`, `projects_v2`, `projects_v2_item`, `projects_v2_status_update`, `repository_import` and `repository_vulnerability_alert`.
- `marketplace_purchase` belongs to a GitHub Marketplace listing and `sponsorship` to a sponsored account; the platform has neither, so GitHub offers it neither.
- An organization webhook takes `events: ["*"]` and then receives all possible events, also one GitHub adds later.
- An App receives an event only when it holds the permission the event needs and has subscribed to it; a new permission must be accepted by every organization that installed the App.

## 4. Decision

### 4.1 Subscribe to everything, through both kinds of webhook

Every GitHub owner the platform works for gets both:

1. an organization webhook with `events: ["*"]`, pointed at the hub's endpoint, and
2. the App's webhook with every event its permissions allow, and the permissions raised to read level for every event of section 3 an App can get.

So each owner sends the 76 events GitHub offers it, and a later event arrives without a change at the hub.
An event both kinds bring arrives twice, as two deliveries with two delivery IDs; the hub stores both, because each is a message GitHub sent, and step 2 treats them as one fact.
The changes at GitHub are actions of the owner, listed in section 6.

### 4.2 Accept every event

The route keeps no list of accepted events.
A delivery of any event name is stored, also one the code has never seen.
`deliveries.EVENTS` stays only as the list of events the existing consumers route (the pull reader and the feed), and no longer decides what is stored.

### 4.3 Which deliveries are accepted

A delivery is accepted when its signature verifies with the secret of an active hook, as today.
A hook gets a kind:

- an `owner` hook is an organization's own webhook and speaks only for that owner, as today;
- an `app` hook is the webhook of a GitHub App and speaks for every owner that installed the App, since GitHub signs all of them with the App's one secret.

Today a delivery of the App for an owner without a hook of its own is refused with the reason `owner`; with the kind `app` it is stored.
A delivery without a valid signature is no message of GitHub and stays refused and counted.

### 4.4 Store the complete delivery, in the clear

A new append-only table holds one row per accepted delivery:

| Column | Content |
|---|---|
| `seq` | the hub's order of arrival |
| `delivery_id` | GitHub's `X-GitHub-Delivery`, unique |
| `hook_id` | the hub's hook whose secret verified it |
| `event`, `action` | GitHub's `X-GitHub-Event` and the payload's `action` |
| `owner`, `repository` | the owner and the repository the delivery names, when it names one |
| `headers` | GitHub's delivery headers, with the signature |
| `body` | the body exactly as received, byte for byte |
| `size`, `digest` | the length of the body and its SHA-256 |
| `received_at` | the hub's time of arrival |

- The body is kept as the bytes GitHub sent, not as a parsed copy, so nothing is lost or reordered and the signature can be verified again later.
- It is stored in the clear, for every repository, as the owner decided; that changes ADR-798 A1.3a and 04-crypto.md section 7, which the implementing pull request rewrites.
- No row is ever deleted or changed ([E-66](../KONZEPT.md#e-66)).
- The existing table `hub.github_delivery` and the feed stay as they are in step 1, so every consumer of today keeps working unchanged.

### 4.5 Store first, use afterwards

The order in the request is: verify the signature, store the row, answer `2XX`.
Everything that uses the delivery (the pull reader's hand-off, the hint to the devices and every later consumer) runs after the commit and outside the request.
A consumer that fails loses no delivery: the row is stored, and the consumer starts again from the stored rows.
So the hub also answers GitHub well within its 10 seconds whatever a consumer does.

### 4.6 Size and the 100 ms limit

The route reads a body up to GitHub's cap of 25 MB instead of 1 MiB.
Every hub call and every statement behind it stays within 100 ms ([E-87](../KONZEPT.md#e-87)); today the route already takes 58 ms to 76 ms.
Two things keep the limit:

- the hand-off moves out of the request (section 4.5), which removes most of today's statements from it;
- the first pull request measures the size of every body and the time of its insert, and a body that cannot be stored within the limit in one statement is written in bounded parts.

Which bound that is follows from the measurement, not from a guess; until it exists, the limit is a known open point of section 7 and no exception.

### 4.7 Nothing is lost when a delivery fails

GitHub does not send a failed delivery again by itself, and offers a redelivery only for 3 days.
So the hub's background synchronizer ([E-93](../KONZEPT.md#e-93)) compares, per hook, GitHub's list of deliveries with the stored rows and asks GitHub to redeliver each one the hub does not hold.
It runs at least once a day, so a gap is closed within the 3 days, and an alarm names a delivery that could not be recovered.
These calls are the only requests step 1 spends on GitHub's rate limit.

### 4.8 Disk

The hub deletes nothing, so the table only grows.
The data disk of the production hub had 158 GiB free of 246 GiB on 2026-12-21, with a database of 65 GB.
The number of deliveries is known (up to 76 049 a day with eleven events); their size is not.
The first pull request therefore records the bytes per day from its first delivery on, the monitoring shows them, and an alarm fires before the disk fills.
After seven days of measurement the operator sizes the disk from the measured bytes per day; this is a step of the operator with a date, not an open end.

### 4.9 Who reads the stored deliveries

Step 1 adds no route that serves a stored body.
The operator sees counts, sizes and the state of the redelivery job.
Who may read which body, per organization, is part of step 2.
The hub's backup contains the stored bodies from then on and is protected as the database is.

### 4.10 Environments

DEV and STG have no real access to the repositories of production (owner's rule of 2026-12-19), so they receive no real deliveries.
Their tests use the test double of GitHub, which sends deliveries of every event of section 3.

## 5. Work packages

Each is a pull request of its own, with a Review 1 and a Review 2.

| Package | Content |
|---|---|
| W1 | the table of section 4.4, the route stores every event's body, the hand-off leaves the request, sizes are measured |
| W2 | the hook kinds of section 4.3 and the runbook of the owner's actions of section 6 |
| W3 | the redelivery job of section 4.7 with its alarm |
| W4 | the measurement and the alarm of the disk (section 4.8), and `github-events.md` lists all events |

W1 comes first and is complete by itself: from its release on, every delivery the hub accepts is stored.
W2 widens what arrives, W3 closes the gaps of failed deliveries, W4 makes the growth visible.

## 6. Actions of the owner at GitHub

No pull request can do these; they are settings of the GitHub App and of each organization.

1. Raise the App's permissions to read level for the events of section 3 and subscribe the App to every event it can get.
2. Accept the new permissions in every organization that installed the App.
3. Create in every organization a webhook with `events: ["*"]`, the hub's endpoint and the secret the hub issues for that owner (`agent-platform github webhook create --owner <login>`).

The runbook of W2 lists each step with its check.

## 7. Open points

- The size of a payload is not measured; W1 measures it, and sections 4.6 and 4.8 are decided on its figures.
- Whether one statement stores a body of 25 MB within 100 ms is not measured; W1 measures it before the limit is raised.
- Step 2, the use of the stored deliveries, has no decision yet: which jobs stop asking GitHub, in which order, and who may read a stored body.
  [github-events.md](../github-events.md) lists the jobs that still ask GitHub on a timer and the event that reports the same change.

## 8. What this decision does not do

- It builds nothing and changes no behaviour of the hub.
- It removes no consumer and no read of today; they stay until step 2 replaces them one by one.
- It weakens no check of a delivery: the signature and the replay guard stay.
