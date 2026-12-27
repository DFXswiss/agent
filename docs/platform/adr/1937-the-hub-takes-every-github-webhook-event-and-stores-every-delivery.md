# ADR-1937: The hub takes every GitHub webhook event and stores every delivery

Status: Proposed (2026-12-21); the concept of step 1 of rule [E-94](../KONZEPT.md#e-94), which the owner decided on 2026-12-21.
It changes no code, no runtime behaviour, no permission and no secret by itself; the implementation follows in the pull requests of section 5.
Built: W1 (#1964) - every event accepted and every accepted delivery stored whole and in the clear (`hub.github_delivery_raw`), the readers of today fed after the commit by the job `webhooks.relay`, the test double covering every event, and the figures of section 7 measured ([measurements/github-webhooks.md](../measurements/github-webhooks.md), "W1"); the body limit stays 1 MiB.
Open: W3, W4, the owner's steps at GitHub of W2 and the raise of the body limit of section 4.6.
Built on 2026-12-22: W2 (#2092, ADR-2032 S2) - the hook kinds of section 4.3 behind the switch `github_hook_kinds` and the runbook of section 6 ([hub-operation.md](../runbooks/hub-operation.md) section 2.4); the owner's steps at GitHub are still open.
Amended on 2026-12-22: step 2, the use of the stored deliveries, has its proposed decision in [ADR-2032](2032-webhook-deliveries-replace-github-reads.md), which takes W2, W3 and W4 into its packages S2, S1 and S0.

- [KONZEPT](../KONZEPT.md): [E-94](../KONZEPT.md#e-94), [E-93](../KONZEPT.md#e-93), [E-88](../KONZEPT.md#e-88), [E-87](../KONZEPT.md#e-87), [E-83](../KONZEPT.md#e-83), [E-67](../KONZEPT.md#e-67), [E-66](../KONZEPT.md#e-66)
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
| Events accepted | 11; a name outside `^[a-z_]{1,32}$` is refused, any other one `ignored` | `deliveries.EVENTS`, `routes._EVENT_RE` |
| Events GitHub documents | 78 | GitHub's page "Webhook events and payloads" |
| Stored per delivery | event, action, delivery ID, hook ID, two times and four sealed fields | `hub.github_delivery` |
| Payload | dropped after the hand-off in memory | `agent_hub.webhooks.routes` |
| Largest delivery read | 1 MiB, a larger one is refused `413` | `routes.MAX_BODY` |
| Largest delivery GitHub sends | 25 MB | GitHub's page, "Payload cap" |
| Deliveries stored per day | 11 246 to 76 049 from 2026-12-15 to 2026-12-21 | `hub.github_delivery_count` |
| Deliveries refused for the owner | 20 334 in those seven days | `hub.github_delivery_count`, reason `owner` |
| Rows and size of the table | 349 712 rows, 191 MB | `hub.github_delivery` |
| Time of the route | 58 ms and 76 ms with 18 and 23 statements in two requests read | the hub's request log |
| Missed deliveries | nothing fetches them again | no such job exists |

An event name outside `^[a-z_]{1,32}$`, such as `projects_v2`, `projects_v2_item` or `projects_v2_status_update`, is refused `400 request_invalid` and counted with the reason `headers`; every other event outside the eleven is answered `ignored` and not stored.
The same pattern is the CHECK of `hub.github_delivery.event` and `hub.github_delivery_count.reason` (migration `0100_github_webhooks`).
Stored per delivery are the event, the action, the delivery ID, the hook ID, `sent_at` and `received_at`, and the four fields `head_sha`, `number`, `repo` and `state` sealed in 211 bytes on average.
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
- An organization webhook takes `events: ["*"]` and then receives all possible events (GitHub's wording); that an event GitHub adds later arrives as well is expected, not documented.
- An App receives an event only when it holds the permission the event needs and has subscribed to it; a new permission must be accepted by every organization that installed the App.
- Some actions need more than read: `check_run` with `rerequested` or `requested_action` and `check_suite` with `requested` or `rerequested` reach an App only with write access to Checks.
- `installation` and `github_app_authorization` reach an App without a subscription.

## 4. Decision

### 4.1 Subscribe to everything, through both kinds of webhook

Every GitHub owner the platform works for gets both:

1. an organization webhook with `events: ["*"]`, pointed at the hub's endpoint, and
2. the webhook of the App "DFX Agent" (6080269), the one App of the Agent ([ADR-1759](1759-one-github-app-for-dfx-agent.md)), with every event its permissions allow, and the permissions raised to at least read level for every event of section 3 an App can get.

So each owner sends the 76 events GitHub offers it; that a later event arrives without a change at the hub is expected, not documented.
"DFX Agent" already holds write access to Checks ([ADR-1759](1759-one-github-app-for-dfx-agent.md), context), so the actions of section 3 that need it arrive as well; for every other event this decision asks for read level.
An event both kinds bring arrives twice, as two deliveries with two delivery IDs; the hub stores both, because each is a message GitHub sent, and step 2 treats them as one fact.
Amended on 2026-12-22: whether the two hooks use two delivery IDs or one is not documented by GitHub (V2 of [webhook-facts.md](../github-request-inventory/webhook-facts.md)); with one ID the second copy is refused as a replay, and ADR-2032 treats both cases as one fact.
Each App with an active webhook sends its own copy: while the reader App of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 3 still has its webhook, its deliveries arrive beside those of "DFX Agent" (section 7).
The changes at GitHub are actions of the owner, listed in section 6.
This changes ADR-798 A1.1 (event list, 1 MiB, check 4 for an `app` hook), A1.2 (a hook belongs to one owner) and A1.7 (individual events; step 4's deletion of the organization webhook no longer applies).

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
Built on 2026-12-22 (ADR-2032 S2, #2092, behind the switch `github_hook_kinds`), narrowing "every owner that installed the App": "installed the App" is read from the rows the hub already holds, not from GitHub.
An `app` hook speaks for an installation that a public organization of the platform chose for that App (`hub.github_app`, ADR-1759), looked up after the signature verified, in the first statement of the transaction that stores the delivery (Review 1 of #2092, second pass).
A delivery of another installation or without one is refused and counted with the reason `installation`, one that names no owner with `owner`; the App webhook's own `ping` is accepted when its `hook.app_id` is the hook's App.
Amended on 2026-12-27 (intern#800): a delivery that names no owner is malformed, through either kind of hook, and refused `400` with the reason `owner_unread`.
That choice is the organization admin's, unverified: it proves that GitHub signed the delivery for an installation of this App and that a public organization named it, not that the organization owns or installed it.
So until package S5 of ADR-2032 replaces it by GitHub's own installation facts (`gh_installation`), an `app` hook's deliveries are stored, for the mirror's later projection and replay, and fed to the platform devices' sealed feed, but never handed to the pull reader, whose rows the members of an organization read (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`); they are not read.
An `owner` hook is checked against its owner as before, also while an `app` hook is active, and only one hook of the same kind rotates another.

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

The order in the request is: verify the signature, the replay guard and, for an `owner` hook, the owner; store the row; answer `2XX`.
Everything that uses the delivery (the pull reader's hand-off, the hint to the devices and every later consumer) runs after the commit and outside the request.
A consumer that fails loses no delivery: the row is stored, and the consumer starts again from the stored rows.
So the hub also answers GitHub well within its 10 seconds whatever a consumer does.

### 4.6 Size and the 100 ms limit

The route reads a body up to GitHub's cap of 25 MB instead of 1 MiB.
Every hub call and every statement behind it stays within 100 ms ([E-87](../KONZEPT.md#e-87)); today the route already takes 58 ms to 76 ms.
E-87 counts the receipt of the body as well, so W1 also measures the receipt time per size before the limit is raised.
Two things keep the limit:

- the hand-off moves out of the request (section 4.5), which removes most of today's statements from it;
- the first pull request measures the size of every body and the time of its insert, and a body that cannot be stored within the limit in one statement is written in bounded parts.

Which bound that is follows from the measurement, not from a guess; until it exists, the limit is a known open point of section 7 and no exception.
Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) proposes, as its open decision O-10, to fetch a delivery the route refused for its size from GitHub's record of it instead of raising the route's limit; the limit itself stays this section's open point.

### 4.7 Nothing is lost when a delivery fails

GitHub does not send a failed delivery again by itself, and offers a redelivery only for 3 days.
So the hub's background synchronizer ([E-93](../KONZEPT.md#e-93)) compares, per hook, GitHub's list of deliveries with the stored rows and asks GitHub to redeliver each one the hub does not hold.
It runs at least once a day, so a gap is closed within the 3 days, and an alarm names a delivery that could not be recovered.
Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) section 3.4 proposes to run this comparison every 30 seconds per hook, because it then proves for every fact at once that no delivery is missing.
For the organization webhook, listing its deliveries needs the organization permission "Webhooks" at read and a redelivery that permission at write (or an organization owner).
For the webhook of "DFX Agent" both use the App's JWT, signed with the App's key the hub already holds under KM-36, which is no new credential but a use of it that the operation catalogue of [ADR-1759](1759-one-github-app-for-dfx-agent.md) does not list yet.
A redelivery is a write at GitHub, so under [E-93](../KONZEPT.md#e-93) point 7 a central executor sends it; the credential for the organization webhook is a new exception to [E-62](../KONZEPT.md#e-62) and KM-36 for the owner to decide.
Both are open points of section 7.
The job runs on the hub ([E-88](../KONZEPT.md#e-88)).
These calls, the listing as a read and the redelivery as a write, are the only requests step 1 makes to GitHub.
Amended on 2026-12-22: W3 is built in parts by ADR-2032 S1 (switch `github_delivery_ledger`) for the webhooks of the GitHub Apps the hub holds the key of, every 30 seconds per hook, with the App's JWT: the comparison and the hook health by S1a (#2090), the redelivery by S1c; [ADR-1759](1759-one-github-app-for-dfx-agent.md) section 2 names that use now.
A delivery that cannot be had again raises the alarm `agent-hub-github-deliveries-lost`; the organization webhook stays unlisted until the owner decides O-3 of ADR-2032.
Amended on 2026-12-23: decision O-3 of ADR-2032 is yes for the permissions of the App, and the hub's own executor sends the redelivery.
The exception from E-62 and KM-36 for the access to the organization webhook, which this section names, is not granted by that and stays open until [KONZEPT E-62](../KONZEPT.md#e-62) names it; until then nothing that needs it is built.
The organization webhook stays unlisted until then; only after it S1c lists it behind its switch, once the permission "Webhooks" is set in the App's settings, accepted by the organization and verified.

### 4.8 Disk

The hub deletes nothing, so the table only grows.
The data disk of the production hub had 158 GiB free of 246 GiB on 2026-12-21, with a database of 65 GB (read on the production hub on 2026-12-21 with `df` of the data disk and `pg_database_size`).
The number of deliveries is known (up to 76 049 a day with eleven events); their size is not.
The first pull request therefore records the bytes per day from its first delivery on, the monitoring shows them, and an alarm fires before the disk fills.
After seven days of measurement the operator sizes the disk from the measured bytes per day; this is a step of the operator with a date, not an open end.

### 4.9 Who reads the stored deliveries

Step 1 adds no route that serves a stored body.
The operator sees counts, sizes and the state of the redelivery job.
Who may read which body, per organization, is part of step 2.
Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) section 3.9 proposes that no route serves a stored delivery as such and that a text is served only as part of its object, to the readers of that object.
The hub's backup contains the stored bodies from then on and is protected as the database is.

### 4.10 Environments

DEV and STG have no real access to the repositories of production (owner's rule of 2026-12-19), so they receive no real deliveries.
Their tests use the test double of GitHub (`agent_doubles/github/webhooks.py`), which W1 extends to send deliveries of every event of section 3.

## 5. Work packages

Each is a pull request of its own, with a Review 1 and a Review 2.

| Package | Content |
|---|---|
| W1 | the table of section 4.4, every event's body stored, the hand-off out of the request, sizes measured |
| W2 | the hook kinds of section 4.3 and the runbook of the owner's actions of section 6 |
| W3 | the redelivery job of section 4.7 with its alarm |
| W4 | the measurement and the alarm of the disk (section 4.8), and `github-events.md` lists all events |

W1 also makes the route's event name pattern and the event CHECKs of `hub.github_delivery` and `hub.github_delivery_count` admit every event name GitHub sends, and extends the GitHub test double (`agent_doubles/github/webhooks.py`) to every event.
W1 comes first and is complete by itself: from its release on, every delivery the hub accepts is stored.
W2 widens what arrives, W3 closes the gaps of failed deliveries, W4 makes the growth visible.

## 6. Actions of the owner at GitHub

No pull request can do these; they are settings of the GitHub App and of each organization.

1. Raise the permissions of the App "DFX Agent" (6080269) to at least read level for the events of section 3 and subscribe it to every event it can get.
2. Accept the new permissions in every organization that installed the App.
3. Create in every organization a webhook with `events: ["*"]`, the hub's endpoint and the secret the hub issues for that owner (`agent-platform github webhook create --owner <login>`).

The runbook of W2 lists each step with its check.

## 7. Open points

- The size of a payload is not measured; W1 measures it, and sections 4.6 and 4.8 are decided on its figures.
  Measured by W1 ([measurements/github-webhooks.md](../measurements/github-webhooks.md), "W1 of ADR-1937"): GitHub's example payloads are 1 KB to 27 KB; the sizes of production's deliveries are recorded per row from W1's release on, their bytes per day are W4.
- Whether one statement stores a body of 25 MB within 100 ms is not measured; W1 measures it before the limit is raised.
  Measured by W1: no - 305 ms with PostgreSQL's default compression and 76 ms with lz4 for the insert alone on one core, beside 153 ms for the 20 HMACs; the limit stays 1 MiB, where the route's own work is about 21 ms.
- Whether a body of up to 25 MB is received within 100 ms (E-87 counts the receipt of the body) is not measured; W1 measures the receipt time per size before the limit is raised.
  Measured by W1 on loopback only (25 MB in 5 ms to 12 ms): the receipt from GitHub is bound by the network's bandwidth, which is still to be measured on the production hub.
- The redelivery job of section 4.7 writes at GitHub: for the organization webhook it needs the organization permission "Webhooks", a credential that would be a new exception to E-62 and KM-36, for the owner to decide; for the webhook of "DFX Agent" it uses the App's JWT, a use of the existing key that ADR-1759's catalogue must add.
  Amended on 2026-12-22: ADR-1759 section 2 names the use of the App's JWT (#2090); the organization webhook's credential stays open as O-3 of ADR-2032.
  Amended on 2026-12-23: decision O-3 of ADR-2032 is yes for the permissions of the App; the exception for this credential stays open until [KONZEPT E-62](../KONZEPT.md#e-62) names it (section 4.7).
- Whether the webhook of the reader App of ADR-1137 stays active until that App is retired (ADR-1759), and so delivers its own copies, is not decided.
- Step 2, the use of the stored deliveries, has no decision yet: which jobs stop asking GitHub, in which order, and who may read a stored body.
  Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) is the proposed decision, and [github-request-inventory.md](../github-request-inventory.md) is its plan with the inventory of every request, the verdict for every read and the order of the packages.
  [github-events.md](../github-events.md) lists the jobs that still ask GitHub on a timer and the event that reports the same change.

## 8. What this decision does not do

- It builds nothing and changes no behaviour of the hub.
- It removes no consumer and no read of today; they stay until step 2 replaces them one by one.
- It keeps the signature check and the replay guard; the owner check stays for an `owner` hook and is replaced for an `app` hook by the App's installations (section 4.3).
