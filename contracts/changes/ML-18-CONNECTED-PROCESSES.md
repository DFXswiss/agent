# ML-18 – both ends of a placed work VM carry its processes, its screen and its uploads

Spec: `docs/platform/runner-host-inventory.md` (ML-18), `docs/platform/spec/13-work-vm.md` section 8, `docs/platform/spec/03-api.md` section 6.2.

All changes are additive.

- The daemon wires both ends of the long-lived processes of [ML-18-DUPLEX-PROCESSES.md](ML-18-DUPLEX-PROCESSES.md): the source starts them with `PlacedShell.spawn`, the target through the VM's own shell.
  This replaces the sentence there that the daemon wires neither end.
- The sealed records between the two devices (`agent_runner.workvm.remote`) name four further kinds.
  The calls `browser.upload` (the files of `browser_upload`), `vnc.start` and `vnc.stop` (the server of the browser's screen), and the process `vnc.connect` (the connection of a person to that screen).
  A target refuses every other shape with `call_refused` as before, and the hub sees none of it.
- While a process runs, the target counts the VM as in use, so it does not idle under a relay, a watched browser or a person.
- The end of a placement ends the calls and processes that still run in its VM, whichever way it ends.
- The hint `work.call` of `GET /v1/device/ws` is handled as it arrives and no longer waits behind the hints that ask a store, the hub or a guest; its form does not change.
- No route, table or schema changes.
- No runner announces `work.placed`, so none of it is reached yet, and the runner version does not rise; it rises with the announcement.
