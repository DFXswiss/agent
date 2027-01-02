# CREATION-PULL-ID – a creation names GitHub's ID of its pull request

The decision is [ADR-695](../../docs/platform/adr/695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-31.

This is an additive contract change (ADR-027 section 3) without a feature switch; the owner asked for none.
A creation of a core pull request counts for an exemption only for the incarnation of the repository whose pull request it created, not for the pull request of the same number after the repository was replaced under the same name, apart from the gaps named under Hub.

## Added

- Contract: `api/device-pr-involvement-post.request.json`
  - Added: `pull.id`, GitHub's ID of the pull request, only for the roles `created` and `adopted`; another role is `400 request_invalid` at `/pull/id`.
  - The device takes it from the result of `github.create_pull_request` (`id`); a result without one sends none.
  - Fixtures: `api/device-pr-involvement-post.request/valid/core-pull-id.json`, `invalid/pull-id-zero.json`.

No body, code or field of an existing answer changes.

## Hub

- Migration `20261231054500_core_pull_task_pull_id` adds the nullable column `hub.core_pull_task.pull_id` with a check: at least 1 and only for a creation or adoption.
  No row changes.
- `agent_hub.pulls.tasks.link_operation` keeps the ID with the row of a creation or adoption.
- `agent_hub.automerge.admins.creation_counts` decides at each decision whether a creation is proven to be that of the present pull request of its number.
  - The mirror's row of the number (`hub.gh_pull`) is compared only where GitHub's creation time in it is the reader's; a row with another creation time, such as the old pull request before the next read of the repository, is not compared.
    The login takes no part in finding that row.
  - It is proven by the ID where the creation's ID is that row's and the row names the reader's author (`hub.core_pull.author`, compared without case).
    A known ID beside a found row of another ID is never proven, whatever login that row names, and neither is the same ID of another login.
  - The mirror holds only the projection of stored deliveries (`agent_hub.ghmirror.projector`); a read of the repository writes no mirror row, so a pull request without a projected delivery has none.
  - Only where one of the two IDs is missing is it proven by the times: the hub received the end of the operation (`hub.operation.finished_at`) no earlier than 60 seconds before GitHub created the present pull request, and the mirror holds no pull request of the creation's ID that GitHub created at another time or with another or missing login.
  - Without the reader's row of the pull request it is not proven.
  - `admins.CORE` and `agent_hub.automerge.owners` let a proven creation count for an exemption; a row of anybody else, a creation or adoption too, counts against it whatever pull request it names.
- `agent_hub.automerge.owners` reads the author of a pull request without a proven creation from the mirror's row only when GitHub's creation time in it is the reader's and its login is the reader's author, compared without case, and never when its ID is another one than the reader keeps (`hub.core_pull.github_id`, ADR-695, addendum of 2027-01-02).
  Otherwise the author is unknown and gives no exemption: until the next read of a replaced repository, and after it until a delivery of the present pull request was projected.
  It is unknown as well while the reader's row still has the old pull request's ID beside the mirror's row of the present one, until an accepted delivery or read renews or clears that ID.
- In front of these rules stands the ID the reader keeps with its own row (`hub.core_pull.github_id`, ADR-695, addendum of 2027-01-02): a creation that names another ID is never proven, whatever the mirror and the times say.
  An equal ID, or one missing on either side, leaves the decision to the rules above.
- One gap stays, only where the two IDs cannot tell the pull requests apart: the creation has none (an older device), the reader's row has none (nothing wrote it since the column exists, or the newest accepted delivery or read named no usable ID), or the row still has the old pull request's.
  The last happens when a hub of the version before the column writes the replacement over the row; the creation of the replacement is not proven either while it lasts.
  The row gets the present ID with the next delivery or read of the pull request that this version accepts and that names a usable ID: an older delivery is skipped, and one without an ID leaves the row without one.
  - A creation decided by the times alone, reported late or within the 60 seconds, still counts for a replacement opened before the report arrived.
  - When the old repository and its replacement opened the number in the same second by the same account, the old creation still counts until a delivery of the new pull request is projected; a pull request of another account is no part of it.
- A read of GitHub that began earlier never writes over what a newer read or a delivery wrote (`agent_hub.pulls.store`: the repository and its read error, a listed branch's head and the blob IDs of its lists, a pull request).
  Reads that began at the same time, or in processes whose clocks differ, are not ordered: of two such reads the later write stands until the next read or delivery, an accepted limit (ADR-695, addendum of 2027-01-02).

## Roll-out

Either side may be updated first.

- An older hub refuses `pull.id` at `/pull` (an unknown field).
  A newer runner then sends the row once more without it (`agent_runner.contexts.prlinks.send`), so the row is stored as before.
- An older runner sends no `pull.id`; the newer hub decides its rows by the times.
- The hub's `MINIMUM` and the runner raises stay as they are.
