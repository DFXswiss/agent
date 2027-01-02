# ADR-2842: The hub acts through further installations of its GitHub App

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26 that the pull requests of a second GitHub organization also run through the platform.
Extends [ADR-1759](1759-one-github-app-for-dfx-agent.md) sections 1 to 3 and 6 and [ADR-1778](1778-github-access-is-the-organizations-decision.md) section 1.1, which know exactly one installation per organization.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): a repository of a further installation is new like any other: it gets a record and is reachable by admins only until one of them assigns it; the organization's list (point 5) alone opens it to no workgroup.

- [KONZEPT](../KONZEPT.md): [E-29](../KONZEPT.md#e-29), [E-64](../KONZEPT.md#e-64), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: An organization of the platform may name, on its company record, further installations of its one GitHub App on other GitHub accounts, and the hub then acts for the repositories of those accounts as for those of its first account.
  Each installation has its own verification, permissions, tokens and rate limit, so a fault of a further one ends or holds that one alone.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub acts through the one App "DFX Agent" and through exactly the installation the organization chose (ADR-1759 section 1).
- An installation of a GitHub App belongs to one GitHub account, so the repositories of a second account need an installation of their own.
- The head read installation (ADR-1778 section 9) is a proposal for one single read behind a switch and reaches neither pull requests nor writes.
- One rate guard serves the provider today; GitHub counts each installation on its own.

## Decision

1. No second App and no second key: the organization's App is installed on the further account, by that account's owner and for the repositories the owner selects.
2. An active admin of the organization names the installation and the ID of its GitHub account in `further` of `PUT /v1/github-identities/{id}/installation`, the route of the first choice.
   `hub.github_app.further_installations` keeps the whole list, at most 4; a request without `further` leaves it, another App on the record empties it, and clearing the first choice empties it.
   The chosen installation or its account is refused there, so there is never a second way to it.
3. The provider checks each further installation in the job `dfx_app.verify`, after its own verification: GitHub must name it as an installation of this App on exactly the named account, of type Organization and not suspended.
   Two company records with different lists are ambiguous, and then none of them acts.
4. The installation of a repository is the one on the account of its owner.
   Every operation of `dfx_app.json` keeps its role, its exact permissions, its one repository and the echo check of GitHub's answer, and needs the permissions of that installation.
5. What the hub reaches (`installed_repositories`) is what all verified installations reach together.
   The organization's own list still decides which of them the hub reads and writes (ADR-1778 section 1.2).
6. A further installation never harms the first one.
   - Its requests and holds go into a rate guard and a meter identity of its own.
   - The reader answers a hold there as `unavailable`, because `throttled` and `rate_limited` end the pass over all repositories.
   - A definite refusal (missing, suspended, another account, no longer named) ends it and drops its tokens.
     An answer that lacks a fact or has one out of its form ends it as well, but does not decide what it reaches: the hub asks again every 30 seconds.
   - When GitHub gives no answer, its last verification stays; once that is older than 600 seconds, its tokens are refused, and its repositories stay in the scope.
   - When GitHub gave no answer since a start, the hub asks again every 30 seconds, and a merge request or another write there waits or goes back to its session instead of ending as outside the scope.
     Such a write holds no write to another account.
   - Each write is decided on one answer of GitHub (`github_access.Scope.seen`), and of two overlapping reads of that answer the one that began later counts.
   - When two checks at once contradict each other, the one that began later counts.
     The installation is open when the earlier check's answer arrives after the later one's, and while the later one still asks after a refusal of the earlier one.
     It is then asked for again with the next answer of `installed_repositories` or the next check, whichever comes first.
     When the answers arrive in the order of the checks, the later definite answer settles it.
7. A refusal of the organization's own binding ends every installation, because the further ones act only under it.
8. No feature switch: nothing changes until an admin names a further installation, and the owner ordered no switch.

## Consequences

- A person of the further account installs the App, and an admin of the platform organization enters two numbers; no key and no secret moves.
- The hub checks the App and the account's ID at GitHub; it cannot check that the platform organization controls the account.
  Whoever installed the App on an account agreed to the App acting there.
- A webhook delivery of a further installation is stored for nobody until the webhook's binding knows it (ADR-2032); the reader's reconciliation reads the repositories meanwhile.
- Which repositories the hub coordinates and merges is decided as before by the inventory and the merge rules; this decision adds none.
- The merge writer's own requests are metered under the installation their token was minted for, and a repository's state on the "Pull requests" page names a hold of its own installation.

## Alternatives considered

- **A second company record with another choice**: ADR-1759 section 1 makes two choices ambiguous on purpose.
- **A second platform organization**: the owner keeps the workgroup and the people of the one organization.
- **A second App for the further account**: a second key to keep and a second identity on GitHub, for the same rights.
- **The head read installation widened**: it would change a proposal the owner has not accepted.
- **A table with one row per installation**: the list is short, belongs to one record and is written as a whole.
