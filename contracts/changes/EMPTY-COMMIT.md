# EMPTY-COMMIT – contract changes

Additive. `ops/objects.json#/$defs/params_github_commit` gets the optional `allow_empty` (`const: true`, like `merge`):
a `github.commit` whose snapshot has no change against the parent keeps the parent's tree and becomes a commit without
a change, attributed and signed like every commit, instead of the refusal `no_changes`. That is the start commit a
task opens its draft pull request with before it writes code. `allow_empty: false` and every other value are
`params_invalid`; omitting the field keeps `no_changes`. A snapshot with changes is an ordinary commit with or without the field. Fixtures
`ops/github.commit.params/valid/allow-empty.json`, `invalid/allow-empty-false.json` and `invalid/allow-empty-text.json`.
Taken from draft pull request #415, without its other parts.
