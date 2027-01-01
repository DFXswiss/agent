# CONTEXT-MODE-BITS: the file modes fit into every export request

Repair of #5176, pull request #5387, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 8.

- `guest/session-context-export.request.json`, `trees`: the optional `executable_bits`, b64u of one bit per path of `files` (guest change `CONTEXT-MODE-BITS`).
  Bit `n % 8` of byte `n / 8` is set when the path at place `n` in code point order has mode `100755`.
  100,000 paths take 16,667 characters, however long the paths are; `executable` repeats each path and could take the request over its limit.
- It means the same as `executable`; a tree with both, a bit set of another length or a bit behind the last path is `400 request_invalid`.
- Runner migration `20270101213000_rest_modes_proof` ends every stored answer `git` of a session at rest; the session is reported `unknown` and checked again.

## Old and new side by side

- A guest with the change gets `executable_bits`, one with `CONTEXT-TREE-MODES` alone gets `executable`, and an older one neither.
- When the request is over its limit only because of the modes, the runner sends it without them.
  The unsaved files are then counted as before #5176, so the checkpoint is `git` and holds no switch of the VM, and the session at rest is `unknown`.
  The task then stays open (`files_unknown`) until the VM runs a guest with the change.
- An older runner sends `executable` as before.
