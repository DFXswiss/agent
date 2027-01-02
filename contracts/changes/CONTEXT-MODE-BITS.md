# CONTEXT-MODE-BITS: the file modes fit into every export request

Repair of #5176, pull request #5387, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 8.

- `guest/session-context-export.request.json`, `trees`: the optional `executable_bits`, b64u of one bit per path of `files` (guest change `CONTEXT-MODE-BITS`).
  Bit `n % 8` of byte `n / 8` is set when the path at place `n` in code point order has mode `100755`.
  100,000 paths take 16,667 characters, however long the paths are; `executable` repeats each path and could take the request over its limit.
- It means the same as `executable`; a tree with both, a bit set of another length or a bit behind the last path is `400 request_invalid`.
- Runner migration `20270101234653_rest_modes_proof` ends every stored answer `git` of a session at rest; the session is reported `unknown`, and one that did not end is checked again.
- Runner migration `20270102052000_session_was_orchestrator` keeps known that a session was the main orchestrator, so no checkpoint of it is asked for again.
  Each session that ended before the update counts as one, since nothing tells it apart: its rest stays `unknown` until its VM is deleted, and a request still due for it ends.

## Old and new side by side

- A guest with the change gets `executable_bits`, one with `CONTEXT-TREE-MODES` alone gets `executable`, and an older one neither.
- When the request with `executable_bits` is over its limit, the runner sends `executable` where that fits.
- When known modes fit in no form the guest takes, the runner sends no trees: nothing is counted, and the checkpoint is `git_unsaved` as before this change.
  The task then stays open (`files_unsaved`) and the VM is not switched, since a changed execute bit could be the only copy.
- An older runner sends `executable` as before.
