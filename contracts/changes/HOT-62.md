# HOT-62 – contract changes

Additive.
Decisions: [docs/platform/decisions/HOT-62.md](../../docs/platform/decisions/HOT-62.md).

## Guest `files/export` (`guest/objects.json` `manifest_file`)
- New optional `mode` of a manifest file: git's mode, `100755` when the file's owner execute bit is set, else
  `100644`.
  A guest from 0.24.0 names it for every file; an older guest leaves it out, and the runner
  then keeps its former behaviour (a commit keeps the modes of the parent tree, the work VM mirror writes `0644`).

## Guest `files/import`
No schema change: a regular member whose owner execute bit is set is now written `0700` instead of `0600` (git's
`100755`); every other permission bit is still ignored.

## Guest
Version 0.24.0: the bundled `guest/objects.json` changes.
The runner trusts the modes of a workspace directory only
when the guest that imported it is at least this version (`guest_features.FILE_MODES`).
