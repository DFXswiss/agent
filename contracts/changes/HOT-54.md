# HOT-54 – contract changes (migration numbers of parallel pull requests)

ADR-027 section 3 (additive).
Decision: ADR-386 section 2.

## Device requests (`requests/objects.json`)
- New `migration_check {blocked, findings, added, overlaps}`: `findings` up to 20 `{series, code, file, free}` with
  `code` in `changed`, `name`, `taken`, `duplicate`, `gap` and `free` the number to take (null for `changed`); `added`
  up to 20 `{series, version}`; `overlaps` up to 20 `{number, series, version}`.
- `pull_state` (found) adds the optional `migrations` (`migration_check`): only for an open pull request whose base
  declares `.agent/migrations.json`.
  Clients accept answers with and without it, so devices and clients update in any
  order.
