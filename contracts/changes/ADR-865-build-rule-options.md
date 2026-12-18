# ADR-865 section 7 – contract changes (optional fields of a build rule)

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: [ADR-865](../../docs/platform/adr/865-container-images-of-branch-heads.md) section 7, amendment of 2026-12-18, with the amendment lines of ADR-538 section 4c.
Builds on ADR-538 step P4, question Q3 (`contracts/changes/ADR-538-P4-Q3-build-records.md`).

## Operator -> hub

- `POST /v1/platform/build-rules` and `GET /v1/platform/build-rules` (`api/platform-build-rules-post.request.json#/$defs/rule`): the rule may name the optional fields `context`, `dockerfile`, `version_file` with `version_key`, and `paths`.
- A path of these fields is relative (`$defs/rule_path`); the hub also refuses a `.` or `..` segment and a `version_file` without `version_key` or the reverse, with `refused` and the reason `build_rule_invalid`.

## Hub -> device

- `GET /v1/device/state`, `central.builds[].rule.rule` and `central.build_rules[].rule`: the same optional fields.
- `central_builds[]`: the optional fields `context` and `dockerfile`, only when the rule names them.

## Device -> hub

- `POST /v1/device/central-builds/steps`: no new field; `judge` may end `unchanged` with the reason `paths_unchanged`, and `error` may carry the reasons `version_invalid` and `version_taken`.

## Vectors

- `contracts/vectors/build-rule.json`: a third signed item, a rule with the optional fields, and refused rules with an absolute context, a context and a Dockerfile path that leave the repository, a version file without its key and an empty `paths`.
