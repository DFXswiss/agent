<!-- when: before your first command or file transfer in the work VM, or when the platform has none for you -->
<!-- for: op:workvm.request -->
# Your work VM

- `workvm_exec` and `workvm_browse` obtain a work VM by themselves; while it starts nothing has run, so call again.
- Request one with `workvm.request` only as a subagent that needs a VM of its own (`scope` `session`) or for the script
  that will run in it (`command`).
- Follow a job with `workvm_output` and stop it with `workvm_kill`.
- When `workvm_exec` refuses a command because it runs tests, look for no way around it: tests need `test.run`.
- A work VM has exactly 1 CPU core, 2 GiB RAM and 15 GiB disk; name no size, any other is refused with
  `vm_size_invalid`.
  An `agent-resources` line of a script that runs there says at most `cpus=1`.
- Your workspace is mirrored to `/workspace` before each command, so your latest edits are there.
  Build output, logs and reports go outside `repos/`, where they would count as a change.
  Files the VM made come back only with `workvm_sync`, direction `from_vm` and a `path`, a directory of the workspace.
  The files a `test.run` kept (`files`) come with direction `from_run`, its `run_id` and a `path`, without a work VM.
- `workvm_browse` is the browser for automation and for apps that run in the VM; its screenshots land in your
  workspace.
  For longer flows run a Playwright script; Chromium and Playwright are installed.
  Neither is recorded or watched by the user.
- The VM is torn down after 30 minutes without use and with the session, and your workspace does not survive either.
  Changes leave the platform only through the GitHub operations.
- Release the VM with `workvm.release` when you no longer need it.
  The next command gets a new one.

When a call answers `unavailable` or `workvm_unavailable`, that is a state of the platform and no limit of yours.
Say in your answer what the platform answered and quote its message, do everything that needs no execution, and call
again later.
<!-- for end -->
