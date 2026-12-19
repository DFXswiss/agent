# ADR-765: The header holds no navigation; the platform pages are a category of the main navigation

Status: Accepted (2026-12-07); extended by [ADR-906](906-work-management.md) (planned): the header gains two actions,
a search and "Create", and still holds no navigation; the package that changes a statement of this ADR names it in
its own pull request

- [KONZEPT](../KONZEPT.md): [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: The three text links at the top right of the header ("Platform invitations", "Devices and VMs", "Settings") are gone.
  The two platform pages are the category "Platform" of the main navigation, shown only to the platform roles that may use them; the settings are reached from one account entry of the header, an icon named "Account and settings", on every width.
  Routes, rights and pages are unchanged.

Amends [ADR-642](642-every-view-in-one-place.md) §2 (the navigation tree: the lines "Header: Account" and "Header:
Platform").

The owner, 2026-12-07: "die 3 optionen machen für mich oben rechts bei der platzierung keinen sinn".

## Context

The main navigation is the sidebar from `lg`, the row from `md` (an icon rail since the amendment of ADR-642 of
2026-12-12) and the bottom bar with "More" on a phone (ADR-642 §2).
Next to the organization and the bell the header carried three text links: "Platform invitations" (`/platform/invites`,
06-web.md §7.4, for inviters and, while `open_platform_invites` is on, every user), "Devices and VMs"
(`/platform/fleet`, §7.6, for platform admins: the roles `operator` or `inviter`) and "Settings" (`/settings`, the
category "Account").
Navigation lived in two places, and on a phone "Settings" was in the header and in "More".

"Devices and VMs" is the platform's overview of every device and VM of every organization, not the devices of the active
organization: it is a different scope from "Organization > Devices" and "Monitoring" (ADR-642 §6).
Placing it next to
them would mix the scope of one organization with the platform's and show the same word "Devices" twice in one
category.
The invitations bring people onto the platform, not into an organization (that is "Organization > Members").

## Decision

1. **Category "Platform"** (`ui/categories.ts`, `platform`, after "Monitoring and audit" and Support): its pages are
   "Devices and VMs" (`/platform/fleet`) and "Invitations" (`/platform/invites`), each a navigation entry
   (`screens/platform-fleet/nav.ts`, `screens/platform-invites/nav.ts`) that hides itself unless the verified platform
   log gives the signed-in user the right of its page (`isPlatformAdmin`, `isInviter`), the same rights the header links
   checked.
   Like every category it is in the main navigation only while one of its pages is visible, leads to its first
   visible page and is the current item on each of its pages; with two visible pages its sub-navigation shows both.
   On
   a phone it is an item of "More".
2. **One account entry in the header** (`shell/Header.tsx`): a person icon with the accessible name and tooltip
   "Account and settings", leading to `/settings` and current (`aria-current="page"`) on each page of the category
   "Account".
   It is visible on every width, so "More" no longer lists the settings.
   The header holds the brand, the
   header items (credit, organization, bell, notices) and this entry, and no other link.
   Amended by [ADR-906](906-work-management.md) §10 (work package WM-18): while the hub has work management on, the
   header items also hold two actions, the search of tasks and "Create", which open a task or the one capture form
   and are no navigation (06-web.md §12.1a).
3. Nothing else changes: the routes, the screens, the rights the hub checks and the neutral "not available" page for
   everybody else stay as they are.
   No address changes, so no redirect is needed.

## Consequences

- The header shows no loose navigation links; each destination is reachable from one place.
- `web/tests/ui/one-place.test.tsx` no longer names `/platform/invites` and `/platform/fleet` as pages outside the
  main navigation: they are navigation entries now.
- The volume gate (ADR-086 §4) loses the header items `platform-invites` and `platform-fleet`; their routes stay
  measured by their own specs.
- Open for the owner: the account entry could instead be the last item at the bottom of the sidebar.
  The header keeps
  it because the sidebar is hidden below `lg` and a phone would then reach the settings only through "More".
