# PULLS-EVERY-REPOSITORY – the open pull requests answer every repository of every GitHub owner with a webhook

The owner's order of 2026-12-30: on the page "Pull Requests" and in `agent-platform pr list --org`, every repository of every GitHub owner with an active webhook into the hub is covered as completely as the core repositories.
The decision is recorded in [ADR-4518](../../docs/platform/adr/4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md).
The routes are described in [03-api.md](../../docs/platform/spec/03-api.md) section 4.20.

There is no feature switch.
The list of the core repositories stays as it is: `GET /v1/orgs/{org}/pulls/summary` and `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answer them alone, as before.

## Words

- Covered repository: one of a GitHub owner with an active owner webhook into the hub that an installation of the organization reaches and that is no listed core repository.
  The platform shows its pull requests and starts nothing on them.
- Unreadable repository: one the page would show and the hub does not read, because it is `archived`, `not_installed` or `forbidden`.
- Pending repository: a covered one the hub has not read completely yet, because its first read runs (`not_read_yet`), the newest try failed (`read_failing`) or the hub waits for GitHub's rate limit (`budget_pause`).
- The repositories of the page, each once: those of the setting in its order, then the coordinated core repositories it does not name, then the covered ones, the last two by name.
  A repository of the last two kinds is one of them after the hub read it completely for the first time.

## `GET /v1/orgs/{org}/pulls/states` (new)

One page of at most 100 open pull requests of the core and the covered repositories, each as the hub stored it.

- Query `after`: `next` of the page before; any other value is `400 request_invalid` at `/after`.
- `pulls[]`: `id`, `repo`, `number`, `title`, `author`, `state`, `draft`, `base`, `head`, `head_sha`, `mergeable`, `mergeable_current`, `ci`, `review1`, `review2`, `read_at`, `task`, `task_hidden`, `display_only`.
- `pulls[].state` is always `open`.
  A merged or closed pull request has no row, also while a link to it has no `outcome`: such links only grow in number, so reading them had no bound within the response time.
- `pulls[].display_only`: true for a pull request of no core repository.
- `repos[]`, on the first page alone: `repo`, `display_only`, `reader`, `read_error`, `read_at`.
  `reader` is `failing` for a covered repository whose newest read failed for another reason than GitHub's rate limit; its rows are those of the read before.
  A covered repository that is `not_installed` or `forbidden` is named to an admin of the organization only, and a pending one is not in `repos`.
- `unreadable_total`, `unreadable`, `pending_total`, `pending`, on the first page alone and null on every later one: as in `open-counts`, so a member gets the numbers and an admin the names with their reasons, an archived repository among them.
  No page holds the pull requests of these repositories.
- `next`, `more`: the next page.

## `GET /v1/orgs/{org}/pulls/open-counts`

- `repos`: the repositories of the page instead of those of the setting alone, at most 500 instead of 50.
  An organization without a setting is no longer always empty.
- `total`, `uncounted`, `figures`, `repos_total`: over all of them.
- `unreadable_total` (new, optional): integer, the unreadable repositories; they are in no other figure.
- `unreadable` (new, optional): `[{name, reason}]` for an admin of the organization, null for every other member.
- `pending_total` (new, optional): integer, the pending repositories; they are in no other figure either.
- `pending` (new, optional): `[{name, reason}]` for an admin of the organization, null for every other member; at most 1,000 repositories.
- The query `limit` stays 1 to 50.

## `GET /v1/orgs/{org}/pulls/open-list` and `GET /v1/orgs/{org}/pulls/open-all`

- The rows and the totals hold the pull requests of all repositories of the page, and `repo` takes each of them.
- `pulls[].work` of `open-all` has the step `not_core` for a covered repository, a word the contract had before.
- No field is new.

## `GET /v1/orgs/{org}/pulls/open-history`

- The points count the repositories of the page from their first complete read on; no earlier point changes.
- `coverage` (new, optional): `[{slot, repos}]`, the number of repositories the points count at the start of the window and at each slot where it changes.
  A step of the line at such a slot comes from the repositories, not from the pull requests.
- A covered repository without a current read at the end of a slot is not counted in that slot, which `coverage` says; the slot stays `complete` with the count of the others.
  A core repository without a current read makes the slot `partial`, as before.

## `GET` and `PUT /v1/orgs/{org}/pull-overview`

- The saved list and its limit of 50 entries stay.
- It orders the page and no longer bounds it: a repository an admin removes from it stays on the page, behind the ones it names, while the hub reads it.

## Clients

- The new fields are optional in the contracts, so an answer of a hub from before stays valid during a deployment.
  A client from before ignores them.
- A hub from before has no route `states` and answers it with `404 not_found`.
  The tool and the web client then know no covered repository and say `not_kept`, as before.
- The tool says `no_row` and the web client `not_open` for a pull request of a covered repository without a row.
- For a pull request of an unreadable covered repository both say `not_kept` to a member who is no admin, and an admin gets the reason; the web client says `not_kept` for an archived and for a pending one to an admin as well, and the tool gives the reason.
- `agent-platform pr list --org` prints `unreadable_total` and `pending_total` for everybody, and names the repositories with their reasons in `unread` for an admin.
