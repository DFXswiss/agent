# LISTS-ADMIN – the lists of the administration, the subscriptions and the account, page by page and with their number

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets the answer of before; only the monitoring overview names a number more by itself.

## New
- `GET /v1/me/passkeys?before=&limit=`: the active passkeys of the account, newest first, with `next_before` and `total`.
- `GET /v1/orgs/{org}/access/{user}/entries?kind=&before=&limit=` (admins): one list of a member's access page by page: `kind` is `passkey`, `agent` or `session`.
  Passkeys and agents come in the order of their number, sessions newest first, each with the number of its passkey.
- `GET /v1/orgs/{org}/members/count`: `total`, `admins` and `members`, for every member of the organization.
- Audit `read.me.passkeys`, `read.org.access_entries` and `read.org.members_count`.

## Changed
- `api/me.request.json`: optional `passkeys` (1 to 200), the newest passkeys only; `api/me.response.json`: with it `passkeys_total`.
- `api/me-step-confirmations.request.json`, `api/me-devices.request.json`, `api/me-quotas.request.json`: optional `before` and `limit`; their responses: with one of them `next_before` and `total`.
- `api/org-access.response.json`: `total`, the members, on a page (`after`, `limit` or `members`).
- `api/org-support.request.json`: optional `limit`, `part` (`releases`, `people`), `before` and, with `releases`, `wg`; the response: `releases_total` and `people_total`, or the page of the part, the releases latest grant first and the people by name.
- `api/org-quotas.request.json`: optional `limit`, `part` (`subscriptions`) and `before`; the response: `own.windows_total` and `operator.subscriptions_total`, or the page of the part.
- `api/org-subscriptions.request.json`: optional `limit`, `part` (`subscriptions`, `program_records`), `before`, `need`, `state` and `sort` (`attention`, `waiting`); the response: `subscriptions_total` and `program_records_total`, or the page of the part, with `records=sealed` the `records` and `addresses` of its rows.
- `api/subscriptions-list.request.json`: optional `limit`, `part` (`subscriptions`, `shared`), `before`, `provider`, `need`, `state`, `sort` (`attention`, `created`) and `via`; the response: `subscriptions_total`, `shared_total` and `groups`, or the page of the part, with the `own_addresses` of its rows or with `groups`.
- `api/subscriptions-summary.request.json`: optional `limit`, `sort` (`least_free`, `usable_again`) and, with `variant`, `before`; the response: `next_before` of a variant and `orgs_total` of the urgency holds; the number of all subscriptions is `total` (SUB-OVERVIEW-COUNTS).
  With `part` (`owner_requests`, `urgency_holds`, `parts`, `subscriptions`), `section` and `provider` the answer is one page of that list: `part`, `entries`, `next_before` and `total`, both variants null; it is ordered and fetched as every summary is (`order`).
- `api/subscription-limits.request.json`: optional `limit`; the response: with it `total`.
- `api/platform-fleet.request.json`: optional `limit`, `part` (`devices`, `vms`, `queue`, `summary`), `before`, `device`, `presence`, `kind`, `attention`, `sort`, `dir`, `q`, `group` and `state`; the response: `devices_total`, `vms_total` and `vms_total` of a device, or the page of the part.
  `part=summary` is the figures without a list, with `low_total`, the devices low on capacity.
  `part=queue` with `device` is the starts that wait on that device for a VM (`queue`, `entries`), which no answer gave before.
  `part=overview` is what the first page of the platform overview shows: the figures, the first devices by `state`, `kind` and `sort` with `total`, and the first devices that work starts wait for (`waiting`, `waiting_total`).
  `part=device` with `device` is what the page of one device shows: the figures, the device, and the first VMs of each group in a `state` with `groups` (`total`, `attention`).
  `sort` also takes `status` and `load`, and every device names its `name_number`.
- `api/workgroup-get.request.json`: optional `outdated` (1 to 50); the response: `outdated_total`, only the devices of the first outdated VMs with these VMs alone, no `members`, and of each VM's `upgrade` at most as many `holds`, `sessions` and `without_state` with `holds_total`, `sessions_total` and `without_state_total`.
- `api/subscriptions-usage.request.json`: optional `people` (1 to 100), without `subscription`, `session` or `task`; the response: only the first people, each with at most ten `subscriptions` and `subscriptions_total`, no entry in `subscriptions`, and `subscriptions_total` and `subscriptions_unused` of the whole answer.
  A person's subscription of another owner then carries the sealed `address` its entry has (ADR-1892 section 6e), as no entry is there to name it; one without an address and outside the reader's own list is not shown.
- `api/monitoring-overview.response.json`: `vms_total` and `sessions_total` of a device, `sessions_total` of a VM and `workvms_total` of a session.
- `api/monitoring-overview.request.json`: `part=device` with `device` and `part=vm` with `vm`: one page of the VMs on a device or of the sessions on a VM with their work VMs, as `part=unassigned`.
  `part=device` also names the device itself in `devices`, without its `sessions_total`; `part=vm` gives at most `limit` work VMs of each session, and `workvms_total` counts all of them.
- `api/org-audit.request.json`: optional `total=true` with `task`, without `target` and `before`; `api/org-audit.response.json`: with it `total`, the rows of the task the other filters keep.

## What a client must know
- `limit` alone gives at most that many rows of each list with its number; `part` gives one page of one list as `next_before`, `total` and the list, and `before` is the `next_before` of the page before.
- `total` of the members (also of `members/count`, whose other two numbers are null then), of the confirmations, of the support releases and people and of the limits is counted up to 10001, which means that many or more; `total` of the audit rows of a task up to 201.
- Every other number of this change is exact.
- `total` of the audit rows is absent when the newest 250 rows of the task do not settle it: a client then shows no number, never a zero.
  For a reader who is no admin these are the newest 250 rows this reader may read, so a task the reader cannot read answers like an unknown one, apart from the reader's own actions.
  Over more than 100 workgroups the request may go down the rows asked for themselves instead and name a `total` these 250 would not settle, or none (`api/org-audit.response.json`).
- With `total=true` a page may hold fewer rows than `limit`, even none, with `next_before` set where the next page goes on.
- A page and its number come from one snapshot of the database.
- A name the clients seal is unknown to the hub, so no list is ordered or searched by it; only the names of the support people are the hub's own.
- With `limit` the owner requests come with the longest waiting first and the parts of a total with the least free first, as on their pages; without it both keep the order of before.
- `least_free` and `usable_again` read the limits of now: a subscription can change its place between two pages.

- `need`, `state`, `sort`, `provider` and `via` go with `limit` or `part` only, and a total counts the rows they leave.
- `sort=name` and `q` of the platform's devices know the host name and the hardware name, never a label: labels are sealed.
- `images` in an answer to `limit` or `part=vms` holds only the images of its VMs, and `assignment.image` is the place in that list.
- `list=one` of the two lists of subscriptions (PR-3381) goes with `limit` and `part` since LISTS-SUBSCRIPTIONS; a hub from before refuses it beside them with `400 request_invalid` at `/list`.
  The summary takes them together.
- `shared` with `limit` or `part=shared` comes by ID, ascending; the page's rows alone are read, whatever the number of the subscriptions.
- The platform's devices come by ID, descending, without `sort`, and its VMs by kind and then ID; the hub reads both from the index stored with the answer.
- `held` in `preview` and `ahead` of a subscriptions summary with `limit` names at most that many subscriptions per reason; its `count` is the number of all.
- `total` of `part=queue` counts the starts the device named, at most its 100 oldest; `queue.counts` counts all that wait.
- A page of subscriptions by `attention` or `waiting` follows the need of now: a row can change its place between two pages.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters and ignores the new fields.
- An older hub answers the new route with `404` and the new parameters with `400 request_invalid`; the web client ships with its hub.

## Fixtures
- Request and response of `me-passkeys`, `org-access-entries` and `org-members-count` and the audit details of their reads.
- Each changed request and response: valid examples with the new parameters and fields, and their invalid counterparts.
