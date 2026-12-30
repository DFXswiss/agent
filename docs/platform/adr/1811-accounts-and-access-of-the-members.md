# ADR-1811: Accounts and access of the members, read only, for the admins of the organization

Status: Proposed (2026-12-19), on the owner's order to integrate "Konten und Zugänge" into the members view of agent.dfx.swiss.
Reads only what the hub already stores; it adds no action, no switch and no right.

- [KONZEPT](../KONZEPT.md): [E-61](../KONZEPT.md#e-61), [E-70](../KONZEPT.md#e-70), [E-87](../KONZEPT.md#e-87), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: An admin of an organization sees, on its members page, how every member's account can reach the platform: sign-in passkeys, active agent pairings and valid browser sessions, with the organization's devices apart.
  The hub counts and reads it in one route; the times of account-wide activity are given only for the reader's own account.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner asked for an overview of the accounts and their access in the members area of a workspace, read only, with the hierarchy of an approved example layout: a summary of the accounts and roles, the permanent access split into passkeys and agent pairings, the valid browser sessions apart, a compact row per person and the details of a person on request.

What existed before:

- The members page (`/o/:org/members`) lists the members from the verified membership log, with their names, roles and workgroup access, and the admin's actions.
- The passkeys of a person and the person's agents are shown to that person alone in the settings (`GET /v1/me/passkeys`, `GET /v1/me/agents`).
- `GET /v1/orgs/{org}/people/agents` counts the open tasks per person; it counts no pairing.
- No route told an admin how many accesses a member's account has.

Passkeys, agent pairings and browser sessions belong to an account, not to one organization.
Their times (set up, activated, last used, started, valid until) tell when the person was active anywhere on the platform, also in organizations the admin does not belong to and in the person's private organization.
The owner ordered on 2026-12-19:

> Avoid exposing account-wide activity timestamps to admins of unrelated organizations.
> If the rights model requires stronger rights for sensitive personal details, enforce them on the hub and keep authorized workspace data useful.

## Decision

### 1. One read of the hub, for admins

`GET /v1/orgs/{org}/access` (`org:admin`, read log `read.org.access`, `agent_hub.orgs.access`) answers one page of the organization's current user members (at most 200, cursor `after`) and, on the first page, the organization's totals as the hub's job counted them (section 5).
The right and every read run in one snapshot: a member who lost the admin role or left between two requests gets `404 not_found`, as every read of a foreign scope does.
The route adds no revoke or edit action; besides its read-log row it writes only the ask for the totals (section 5).

### 2. What counts

- Accounts: every enabled current user member once, also one without any access; a disabled account is listed without figures and counts in no total, so no zero is made up for it.
- Permanent access: sign-in passkeys that are not removed (a dedicated approval passkey of ADR-849 is no sign-in and never counts; a sign-in passkey that also approves counts once, as a sign-in) plus agent pairings in state `active`, of the enabled accounts.
- Browser sessions: not ended, not expired and signed in with a passkey that is not removed; they stand apart from the permanent access.
- Removed passkeys and agent pairings that are not active (never claimed, or revoked) count only as inactive, never in an active figure.
- Devices: the organization's active device members by kind (`org`, `platform`); they are the workspace's devices and are never attributed to a person, and the platform's root is no member at all.
- Tasks and VMs are no access and are not counted.

### 3. Privacy: account-wide times only for the own account

For the reader's own account the hub gives every time.
For every other member it gives the items, numbered per member in the order they were set up and with the kind of each agent pairing (`local`, `remote`, `hosted`), and the counts, but every time of a credential or a session is null and the member names `times` in `restricted`.
The registration of an account is given for the own account and for an account registered with an invitation of this organization (an event of this organization); otherwise it is null and `registered_at` is in `restricted`.
`joined_at`, when the member joined this organization, is the organization's own fact and always given; the workgroup rights stay in the member table's own column, from the verified log the client holds anyway.
No credential, key, session or pairing ID, no IP address and no token leaves the hub.
The client shows a restricted detail as restricted, never as a zero or an empty value.

### 4. The web client and the agent tool

The members page keeps its one list (E-61): for an admin, a section "Konten und Zugänge" ("Accounts and access") sits above the member card with the summary, and the member table gains one column of the hub's figures of each person, "permanent (passkeys + agents) · sessions", one element per row.
The row menu's "Show access" opens the person's details in a read-only dialog; an expanding row would put the details' controls into each of the up to 100 rows and cross the page budget of 6,000 elements (KOR-35: 8,218 measured with them).
Four columns of their own with units and marks cost about 1,200 elements (6,918 measured) and widened the table until its rows wrapped, so the figures stand in one column.
The summary opens with five figures (C14); the split, the inactive items, the devices and the privacy note stay closed until asked for (C6).
The names are the verified names of the client; the client computes no figure: the totals, each member's counts and the number of sessions it does not list are the hub's.
The section reads on entry, when the membership log changes, after a reconnect, when the page becomes visible again and every 60 seconds while it is visible, every 5 seconds while the hub counts the totals, and it shows the time of the count.
Amended on 2026-12-30 by [E-105](../KONZEPT.md#e-105): these intervals describe the built state; that no live frame carries a change of the totals is a defect against that rule.
Times are relative, with the exact local time on request; a validity reads as the time until it ends.
The agent tool has the same read as `member access --org` (E-91), for a local agent and the hosted orchestrator alike.

### 5. Within 100 ms

The route reads with a bounded number of statements per page (members, passkeys, sessions, agents, inactive agents, the stored totals), each by an index of the members' user IDs or a key; none grows with the organization beyond the page.
The totals of the whole organization do grow with it, so no request counts them (E-87, ADR-1191 section 4).
The first page asks for them (`hub.org_access_totals.requested_at`, at most once a minute, in a transaction of its own).
The job `orgs.access_totals` counts every organization asked for in the last ten minutes whose totals are missing or older than a minute, in steps of at most 200 members, each a transaction of its own under the organization's advisory lock (`agent_hub.orgs.access_totals`).
The route answers the stored totals with the time of their count and says whether a count runs or is due (`counting`); before the first count the page says it counts.
A partial index `browser_session_live` on `(user_id, expires_at) WHERE ended_at IS NULL` keeps the read of the valid sessions from growing with the sessions the hub keeps forever (E-66).
Measured at 1,000 members with their history on a work VM with 1 core: the slowest call 37.4 ms, the slowest statement 8.0 ms, the slowest step of the job 13.3 ms (hub-call inventory V-PR3143, until #3143 M66).

## Consequences

- An admin sees the security-relevant shape of every member's access without learning when the member was active elsewhere.
- An admin who wants the times of another member's access has no way to read them; widening that would need the owner's decision on a stronger right, recorded here as open.
- The last activity of a member within this organization is not shown yet; it would need a read of the organization's own audit rows and is left open.
