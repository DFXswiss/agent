# ADR-2032-REBASE-NOTE – the result of github.rebase names the checkout the next commit needs

Additive change (ADR-027 section 3).
`docs/platform/spec/03-api.md` section 9, `github.rebase`.

- `ops/objects.json#/$defs/result_github_rebase`: the optional text `note` (1-500 characters).
  The runner names it when the branch was moved: the workspace still holds the files from before the rebase, so the next `github.commit` to the branch is refused `non_fast_forward` until a `github.checkout` of the new head, which the note names as the next step (`agent_runner.github.rebase.CHECKOUT_NEXT`).
- Fixture: `fixtures/ops/github.rebase.result/valid/note.json`.
- Guest: the guest validates operation answers against its bundled contracts (`contracts/mcp/objects.json` refers to `ops/objects.json#/$defs/result`).
  The change is recorded as `src/agent_guest/contract_changes/ADR-2032-REBASE-NOTE.json` and gated by `guest_features.REBASE_NOTE`: a guest without it gets the result without `note` (`guest_features.without_rebase_note`).

Rollout: hub first.
An older hub refuses a result with `note` (`additionalProperties: false`), so the runner follows the hub; older guests need nothing (the runner leaves the field out for them).
