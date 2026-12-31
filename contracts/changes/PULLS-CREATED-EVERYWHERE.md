# PULLS-CREATED-EVERYWHERE – the open pull requests answer every pull request the platform created, in every repository

The hub keeps the state of every pull request the platform created, whatever repository it is in.
The decision is recorded in [ADR-4675](../../docs/platform/adr/4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md).
The routes are described in [03-api.md](../../docs/platform/spec/03-api.md) section 4.20.

There is no feature switch, no new field of an answer and no new word: the answers hold more rows.
One request has a new optional field, `release` of `POST /v1/device/pr-involvement`.

## `GET /v1/orgs/{org}/pulls/states`

- `pulls` also holds each open pull request the platform created outside the core repositories, with `display_only` true.
  That includes a repository of an owner without a webhook, one that is `archived`, `not_installed` or `forbidden`, and one the hub has not read yet.
- `repos` names the repository of such a pull request to every member, with its `reader` and `read_error`; an archived one has the reader `failing`.
  The reader is `not_configured` with a null `read_error` where another organization than the hub's own named an installation, because this hub has no reader for it.
  Such a repository is not in `unreadable` and not in `unreadable_total`.
- Until GitHub answered for it, `title` is `Title not read from GitHub yet`, `author`, `base` and `head` are `unknown`, `read_at` is null and `head_sha` is the registered head or 40 zeros.

## `GET /v1/orgs/{org}/pulls/open-counts`, `open-list` and `open-all`

- These pull requests are in the rows, totals and figures.
- A repository that is there for them alone is an entry of `repos` after the others and never one of `uncounted`.
  Its `open` is null while the owner's webhook covers it and its reading is not current.
- `pulls[].work.step` of `open-all` is `not_read_yet`, `read_throttled` or `read_failed` while the row is not GitHub's present answer, else `not_core`.

## `GET /v1/workgroups/{wg}/pr-links`

- A link of an open task to such a pull request is `open` instead of `unknown`, so the list `state=open` holds it.

## `POST /v1/device/pr-involvement`

- `release: true` registers a release pull request the CI controller of the device opened, for the session of the repository's fixed task.
- It needs the role `created` and `pull` with `head_sha`, else `400 request_invalid` at `/release`.
  The same answer comes while the hub keeps no pull request outside the core repositories (`all_repositories` of `GET /v1/device/core-repos`), and the device asks again.
- `operation_id` is an ID the device derives from the session, the repository and the number.
  The ID of an operation is `400 request_invalid` at `/operation_id`.
- The hub keeps the state of the pull request and stores no involvement row, link, task link or name of the tag, so `GET …/pr-involvement/{epoch}/{tag}` does not show it.
- A pull request the hub keeps already is `replayed`, whoever registered it, and nothing changes.

## Clients

- A client from before shows the further rows without a change.
- A device from before sends no `release`, and nothing changes for it.
- The hub is released first: a hub from before refuses the field, and the device asks again with a growing wait of at most an hour.
