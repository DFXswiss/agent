# Design acceptance of LISTS-VIEWS: the six list pages of the account

The pictures of the six list pages whose search and order pull request #4474 changed, as pull request #4524 repaired them.
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the production build of the web client, served by the real hub of `scripts/hub_test_server.py` on a database of its own.
A test person made for the pictures was signed in; every name, mailbox, agent, passkey and device is simulated.
They were made at 390 x 844, 820 x 1180 and 1440 x 900 CSS px, each light and dark, and no page was wider than its window.

**What the first pictures showed, and #4524 repaired.**

- Passkeys: below the width of the table head two times stood beside each other without saying which is the last use and which the creation.
- Push devices: an introduction without content left a gap above the number.

**File names.**
`<number>-<page>-<phone|tablet|desktop>-<light|dark>.png`.

- Pictures: `01-passkeys`
  - Screen: `/settings/passkeys`
  - What it shows: 25 passkeys; the time of the last use and the one of the creation each name themselves at every width
- Pictures: `02-push-devices`
  - Screen: `/settings/preferences/push`
  - What it shows: 12 devices; the number and the order stand directly below the heading
- Pictures: `03-agents`
  - Screen: `/settings/agents`
  - What it shows: 36 ended agents with search, filter and order, one of three with a long name
- Pictures: `04-member-access`
  - Screen: `/o/:org/members/:member/access/passkey`
  - What it shows: 25 passkeys of a member, the oldest first
- Pictures: `05-mailboxes`
  - Screen: `/settings/connections/mailboxes`
  - What it shows: 12 mailboxes, the first one released to ten workgroups
- Pictures: `06-mailbox-workgroups`
  - Screen: `/settings/connections/mailboxes/workgroups?mailbox=<id>`
  - What it shows: the ten workgroups of that mailbox

## Passkeys

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Passkeys, 390 px, light](01-passkeys-phone-light.png) | ![Passkeys, 390 px, dark](01-passkeys-phone-dark.png) |
| 820 px | ![Passkeys, 820 px, light](01-passkeys-tablet-light.png) | ![Passkeys, 820 px, dark](01-passkeys-tablet-dark.png) |
| 1440 px | ![Passkeys, 1440 px, light](01-passkeys-desktop-light.png) | ![Passkeys, 1440 px, dark](01-passkeys-desktop-dark.png) |

## Push devices

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Push devices, 390 px, light](02-push-devices-phone-light.png) | ![Push devices, 390 px, dark](02-push-devices-phone-dark.png) |
| 820 px | ![Push devices, 820 px, light](02-push-devices-tablet-light.png) | ![Push devices, 820 px, dark](02-push-devices-tablet-dark.png) |
| 1440 px | ![Push devices, 1440 px, light](02-push-devices-desktop-light.png) | ![Push devices, 1440 px, dark](02-push-devices-desktop-dark.png) |

## Agents

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Agents, 390 px, light](03-agents-phone-light.png) | ![Agents, 390 px, dark](03-agents-phone-dark.png) |
| 820 px | ![Agents, 820 px, light](03-agents-tablet-light.png) | ![Agents, 820 px, dark](03-agents-tablet-dark.png) |
| 1440 px | ![Agents, 1440 px, light](03-agents-desktop-light.png) | ![Agents, 1440 px, dark](03-agents-desktop-dark.png) |

## Access of a member

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Access of a member, 390 px, light](04-member-access-phone-light.png) | ![Access of a member, 390 px, dark](04-member-access-phone-dark.png) |
| 820 px | ![Access of a member, 820 px, light](04-member-access-tablet-light.png) | ![Access of a member, 820 px, dark](04-member-access-tablet-dark.png) |
| 1440 px | ![Access of a member, 1440 px, light](04-member-access-desktop-light.png) | ![Access of a member, 1440 px, dark](04-member-access-desktop-dark.png) |

## Mailboxes

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Mailboxes, 390 px, light](05-mailboxes-phone-light.png) | ![Mailboxes, 390 px, dark](05-mailboxes-phone-dark.png) |
| 820 px | ![Mailboxes, 820 px, light](05-mailboxes-tablet-light.png) | ![Mailboxes, 820 px, dark](05-mailboxes-tablet-dark.png) |
| 1440 px | ![Mailboxes, 1440 px, light](05-mailboxes-desktop-light.png) | ![Mailboxes, 1440 px, dark](05-mailboxes-desktop-dark.png) |

## Workgroups of a mailbox

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Workgroups of a mailbox, 390 px, light](06-mailbox-workgroups-phone-light.png) | ![Workgroups of a mailbox, 390 px, dark](06-mailbox-workgroups-phone-dark.png) |
| 820 px | ![Workgroups of a mailbox, 820 px, light](06-mailbox-workgroups-tablet-light.png) | ![Workgroups of a mailbox, 820 px, dark](06-mailbox-workgroups-tablet-dark.png) |
| 1440 px | ![Workgroups of a mailbox, 1440 px, light](06-mailbox-workgroups-desktop-light.png) | ![Workgroups of a mailbox, 1440 px, dark](06-mailbox-workgroups-desktop-dark.png) |
