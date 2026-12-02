# HOT-58 – contract changes

ADR-027 section 3 (additive).

## Operation `github.bundle` (`ops/`)
New type `github.bundle` (class `read`, no dedupe): parameters `repo`, `ref` (optional, the default branch when
absent), `base` (optional), `github_identity`; result `{repo, head_sha, base_sha?, path, objects, bytes}` with `path`
`bundles/<owner>/<name>/git.bundle`; new `$defs` `params_github_bundle`, `result_github_bundle`.
`events/objects.json` `body_operation_params` gains its alternative.

The runner fetches the commits over Git's smart HTTP protocol (version 2) with the token of the resolved identity
and imports them as one Git bundle (refs `refs/heads/head`, `refs/heads/base` when the base is another commit, `HEAD`)
into the workspace. `git clone` of the bundle in the work VM is a clean checkout of `ref` with the file modes of the
commit and the base commit present: what `agent a38 run` needs for the local CI report, also for a private repository
and for the head of a pull request from a fork, while no credential reaches the session or the work VM.

## Guest
The bundled `ops/objects.json` gains `github.bundle`, so the guest version rises. An older guest refuses the type
locally, as with `github.rebase` (0.17.0).
