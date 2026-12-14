# HOT-62 – decisions (a file's mode survives every way through the platform)

Observed: new scripts committed through `github.commit` were never executable on GitHub, an executable file of a
repository was no longer executable in the workspace after `github.checkout`, and tests that check file permissions
failed in `test.run` although the state on GitHub was right.
A session could neither set nor remove the execute bit of
a file on any way.

Causes, one per way:

- **Checkout** (and the merge of `github.merge_base` and the branch keeper): `tarsafe.repack` wrote every file of the
  plain tar `0600`, `merge_base.write_import` likewise, and the guest's `files/import` created every file `0600`
  whatever the member said.
  The kept plain tars of `archives.plain` (HOT-52) hold that form too.
- **Work VM** (`workvm_sync`, `test.run`, the dedicated Macs): the guest's `files/export` manifest named no mode,
  `sync.write_push_tar` wrote every file `0644`, the helper's `pack` packed every file `0644`, and
  `sync.merge_from_vm` wrote every file `0600` for the import.
- **Commit**: `commit.new_tree` kept the parent's mode of an existing file and gave every new file `100644`; the
  export it reads named no mode, so there was nothing else to take.

Decisions:

1. **Git's modes are the measure.**
   A regular file is `100755` when its owner execute bit is set (git's own rule),
   else `100644`; symbolic links (`120000`) and submodules stay as they are, as before (the workspace never holds
   them).
   The workspace keeps `0600`/`0700`: only the owner execute bit carries information.
2. **The guest carries the mode.**
   `files/import` writes a member with the owner execute bit `0700`; `files/export`
   names `mode` for every file (contract change, additive; `contracts/changes/HOT-62.md`).
   The runner learns from the
   guest version whether it does (`guest_features.FILE_MODES`).
3. **Every writer keeps it.**
   `tarsafe.repack` and `merge_base.write_import` write `0700` for `100755`; the kept plain
   tars carry the format in their key (`archives.FORMAT`), so a tar kept before is never taken again.
   The work VM
   mirror writes `0755`/`0644`, the mirror manifest marks an executable file (`+x` after its SHA-256, so a change of
   the bit alone is pushed and no migration is needed), the helper's `pack` names the executable files
   (`executable`), and `merge_from_vm` writes them `0700`.
   A work image from before names no modes; then a VM file
   keeps the mode of the workspace file of the same path whatever its content (a script edited in such a VM must not
   lose its execute bit on the next commit), and a file the workspace does not have is not executable.
   The duplicate
   key of `test.run` names each file's execute bit as well, so a run after a `chmod` never joins one on the old modes.
4. **The commit takes the workspace's mode.**
   A new file gets the mode it has in the workspace, and a change of the
   mode alone is a change.
   For a file the parent already has, the workspace's mode counts only while the directory
   holds git's modes: the latest import of it by the platform (`github.checkout`, or `github.merge_base` that imported)
   ran with a guest that keeps them (`modes` in the operation's pre-check data, `checkout.modes_kept`).
   A directory
   imported before this change has every file without its execute bit; taking its modes would remove the execute bit
   of every script on the next commit.
   There, and with a guest before `FILE_MODES`, an existing file keeps the parent's
   mode as before; checking the repository out again makes the modes count.
5. **Mode-only changes are changes for the workspace protection, too.**
   Where the directory holds git's modes,
   `github.merge_base` reports a `chmod` not committed yet as `workspace_dirty`: against the head a file whose mode
   differs from the head's, against the remembered state (the last import or committed snapshot) its digest, which then
   names the execute bits (`+x` after the blob in `merge_prep.digest`, written by `github.checkout`, `github.merge_base`,
   `github.commit` and the branch keeper).
   A `chmod` committed but not pushed yet matches the remembered state and gets
   the push refusal like any other committed change.
   The branch keeper does not merge over such a change either.
   Remembered states
   of a directory without git's modes stay content-only, so no stored digest needs a migration.

Not changed (checked): context checkpoints and restores already kept execute bits (KOR-33); the files a checkpoint
leaves out because git holds them are files without execute bit only, so they come back `0644` correctly.
Subagents
have their own workspace; nothing of a workspace is handed over between sessions.
`github.rebase` works on GitHub's
trees and keeps their modes.
Attachments of prompts are data files and stay `0600`.
