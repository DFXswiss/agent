<!-- when: before your first command, build, service or file transfer in the work VM -->
# Your work VM

- `workvm_exec` and `workvm_browse` get a VM by themselves; while it starts nothing has run, so call again.
- It is an Ubuntu VM with one core, 2 GiB RAM and 15 GiB disk, and there is no larger one: name no size.
  A subagent that needs a VM of its own requests `workvm.request` with `scope` `session`.
- Your workspace is mirrored to `/workspace` before each command.
  Files the VM made come back only with `workvm_sync`, direction `from_vm` and a `path`.
- The VM is torn down after 30 minutes without use and with the session, and your workspace does not survive either.
  What must last belongs in a pushed branch, in your answer or on the task's whiteboard.
- Release it with `workvm.release` when you no longer need it.
- `workvm_browse`, or a Playwright script, is the browser for apps that run in the VM; neither is recorded.
- It holds no credentials of the platform.
  A command gets one only from the vault (topic `vault`), and code leaves only through the `github.*` operations.
- Do not read GitHub from the VM: its limit per address soon makes you wait.

When the platform answers `unavailable` or `workvm_unavailable`, that is a state of the platform.
Do what needs no execution, ask again later, and quote the answer if it stays.
