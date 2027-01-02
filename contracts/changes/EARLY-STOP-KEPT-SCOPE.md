# EARLY-STOP-KEPT-SCOPE: the scope of a turn lasts over a resume

[ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 7; it extends [EARLY-STOP.md](EARLY-STOP.md) and [ADR-4681-early-stop-settled.md](ADR-4681-early-stop-settled.md).

- `guest/journal/record.json`, `session.state`: only the descriptions of `early_stop`, `early_stop_checked` and `early_stop_scope` change, no field and no form (guest change `src/agent_guest/contract_changes/EARLY-STOP-KEPT-SCOPE.json`).
- The guest keeps the word `work` or `only` in its journal database (`guest_meta` key `early_stop_scope:<session>`), never the instruction, until the session is purged.
  So a turn the platform starts after a restart of the control process or a stop of the VM is checked with the scope it had before.
- A start that restores a checkpoint, or that hands no early-stop rule, drops the word, because an instruction may have come where this guest did not read it.
- While the scope is unknown the guest applies the rule as for work: a finding is `early_stop`, a clean end is `early_stop_checked` without `early_stop_scope`.

## Old and new side by side

- A runner and a hub from before this change read both records already: a check without a scope proves that one turn and settles no earlier early stop.
- An older guest reports neither record for a turn without a scope, so such a turn stays `blocked/end_unchecked` until its VM runs the new guest.
- No runner needs a gate for this change, since it sends nothing new.
