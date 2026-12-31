# PULLS-CREATED-EVERYWHERE – the open pull requests answer every pull request the platform created, in every repository

The hub keeps the state of every pull request the platform created, whatever repository it is in.
The decision is recorded in [ADR-4675](../../docs/platform/adr/4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md).
The routes are described in [03-api.md](../../docs/platform/spec/03-api.md) section 4.20.

There is no feature switch, no new field and no new word: the answers hold more rows.

## `GET /v1/orgs/{org}/pulls/states`

- `pulls` also holds each open pull request the platform created outside the core repositories, with `display_only` true.
  That includes a repository of an owner without a webhook, one that is `archived`, `not_installed` or `forbidden`, and one the hub has not read yet.
- `repos` names the repository of such a pull request to every member, with its `reader` and `read_error`; an archived one has the reader `failing`.
- Until GitHub answered for it, `title` is `Title not read from GitHub yet`, `author`, `base` and `head` are `unknown`, `read_at` is null and `head_sha` is the registered head or 40 zeros.

## `GET /v1/orgs/{org}/pulls/open-counts`, `open-list` and `open-all`

- These pull requests are in the rows, totals and figures.
- A repository that is there for them alone is an entry of `repos` after the others and never one of `uncounted`.
  Its `open` is null while the owner's webhook covers it and its reading is not current.
- `pulls[].work.step` of `open-all` is `not_read_yet`, `read_throttled` or `read_failed` while the row is not GitHub's present answer, else `not_core`.

## `GET /v1/workgroups/{wg}/pr-links`

- A link of an open task to such a pull request is `open` instead of `unknown`, so the list `state=open` holds it.

## Clients

- A client from before shows the further rows without a change.
