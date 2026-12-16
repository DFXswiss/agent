# ADR-538 step P4, question Q3 – contract changes (the records of the image builds)

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: ADR-538 section 4c point 1, rules E-62, E-78 and E-88.
Builds on step P3 (the central secrets, `contracts/changes/ADR-538-P3-relay.md`).

## Operator -> hub

- `POST /v1/platform/central-secrets` and `GET /v1/platform/central-secrets`, `GET /v1/device/central-secrets`: the kinds `registry_token` (named by the registry host) and `github_app` (named by the App's slug) join `platform_model_key`, `platform_management_key` and `operator_subscription` (04-crypto.md section 4.15e).
- `POST /v1/platform/build-rules` (`api/platform-build-rules-post.{request,response}.json`): `{item: {id, version, label, removed, rule, created_at, sig}}`, one version of a build rule signed by the platform root (04-crypto.md section 4.15i), `rule` `{task, repo, branch, app, registry, image, tag, cpus, timeout_seconds, max_bytes}`, or null for the version with `removed` true, which ends the rule.
  It answers `{id, version, result, reason?}`: `stored`, `kept`, `stale`, `conflict`, or `refused` with `reason` (`build_rule_invalid`, `build_branch_production`, `build_tag_reserved`, `vm_size_invalid`, `build_rule_conflict`, `label_taken`, `label_changed`, `task_unknown`).
  An item the root did not sign is `400 params_invalid`.
- `GET /v1/platform/build-rules` (`api/platform-build-rules-get.{request,response}.json`, read resource `platform.build_rules`): `{rules: [item]}`, the newest version of every rule, removed ones included.

## Hub

- Hub migration `20261216102453_central_build_records`: the kind CHECK of `hub.central_secret` widens; `hub.build_rule` (appended, never changed or deleted).
- Audit actions `build_rule.put` (group `platform`, detail `{result, version}`) and `read.platform.build_rules` (group `read`, empty detail).

## Vectors

- `contracts/vectors/central-secret-build.json`: one item of `registry_token` and of `github_app`.
- `contracts/vectors/build-rule.json`: a build rule and its removal signed by the root, the refused rules and the conflicts.
