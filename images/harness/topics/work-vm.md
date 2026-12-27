<!-- when: before your first command or file transfer in the work VM, or when the platform has none for you -->
<!-- for: op:workvm.request -->
# Your work VM

- `workvm_exec` and `workvm_browse` obtain a work VM by themselves; while it starts nothing has run, so call again.
- Request one with `workvm.request` only as a subagent that needs a VM of its own (`scope` `session`) or for the script
  that will run in it (`command`).
- Your workspace is mirrored to `/workspace` before each command, so your latest edits are there.
  Files the VM made come back only with `workvm_sync`, direction `from_vm` and a `path`, a directory of the workspace.
- `workvm_browse` is the browser for automation and for apps that run in the VM; its screenshots land in your
  workspace.
  For longer flows run a Playwright script; Chromium and Playwright are installed.
  Neither is recorded or watched by the user.
- Release the VM with `workvm.release` when you no longer need it.
  The next command gets a new one.

When a call answers `unavailable` or `workvm_unavailable`, that is a state of the platform and no limit of yours.
Say in your answer what the platform answered and quote its message, do everything that needs no execution, and call
again later.
<!-- for end -->
