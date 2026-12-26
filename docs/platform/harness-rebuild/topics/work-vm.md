<!-- when: before your first command, build, service or file transfer in the work VM -->
<!-- for: op:workvm.request -->
# Your work VM

- `workvm_exec` and `workvm_browse` get a VM by themselves; while it starts nothing has run, so call again.
- It is an Ubuntu VM with one core, 2 GiB RAM and 15 GiB disk, and there is no larger one: name no size.
  A subagent that needs a VM of its own requests `workvm.request` with `scope` `session`.
- Your workspace is mirrored to `/workspace` before each command.
  Files the VM made come back only with `workvm_sync`, direction `from_vm` and a `path`.
- The VM is torn down after 30 minutes without use and with the session, with every file you did not bring back.
- Release it with `workvm.release` when you no longer need it.
- `workvm_browse`, or a Playwright script, is the browser for apps that run in the VM; neither is recorded.
- It holds no credentials of the platform; a command gets one as topic `vault` says.

When the platform answers `unavailable` or `workvm_unavailable`, that is a state of the platform.
Do what needs no execution, ask again later, and quote the answer if it stays.
<!-- for end -->
