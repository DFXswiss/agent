# ADR-414: Workspace imports and exports without the interpreter lock convoy, and imports of changes only

Status: Accepted (2026-12-02)

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Importing a repository of 11 700 files into a session's workspace took 6 to 9 minutes on 2026-12-02 (35 to 50 ms per file), also when only 5 files had changed.
  Measured: the guest's import code needs 0.6 s for it alone, but up to 15.7 ms per file as soon as one busy Python thread runs in the same process - every system call gives the interpreter lock up and waits up to CPython's switch interval of 5 ms to get it back (a lock convoy).
  The guest's control process and the runner's daemon now switch every 0.2 ms; the import opens each directory once instead of every parent for every file; and `github.merge_base` sends only the files the merge changes (`files/import?changes=true`, guest change `HOT-52-import-changes`), checked against what the workspace holds, instead of the whole tree

Implements HOT-52 stage 4.
The owner, on 2026-12-02 with the figures of release 44: "Der Import in den Workspace des
Gasts braucht 6 bis 9 Minuten für 11 700 Dateien, also 35 bis 50 ms je Datei, auch wenn sich nur 5 Dateien geändert
haben." and "Miss, was der Import je Datei tut (Aufrufe an den Gast, Journal-Einträge, Platte) und warum unveränderte
Dateien Zeit kosten.
Ein Import schreibt nur, was sich gegenüber dem Workspace geändert hat, und überträgt es in einem
Stück statt Datei für Datei."
Builds on ADR-352 (the merge base in seconds) and ADR-370 (the GitHub quota).

## Context

Operations, 2026-12-02, 02:20 to 02:35 UTC, release 44:

```
runner.github merge_base conflicts=0 changed=5 elapsed_ms=410510 phases=started:0,trees:3585,contents:43117,merged:53634,imported:408373
runner.github merge_base conflicts=1 changed=287 elapsed_ms=592208 phases=...,merged:57471,imported:589712
```

Trees, contents and the merge took less than a minute; the import into the guest's workspace 6 to 9 minutes.

Measured in a work VM (4 cores) with the guest's real code (`files.import_tar` with the capture's guard, the journal
on disk, a session user) on the 11 758 files of this repository (62 MB, a 72 MB tar):

- **Per import**: one call to the guest (`files/import`, the tar in one stream, not file by file); no journal entry
  (0 `session.file` records in every run - the import is the scanner's baseline, ADR-057); about 23 400 read and
  11 900 write system calls; about 100 MB written to the disk (the new tree, the old one removed).
- **Per file**: the staging extraction opened every parent directory again from the tree root (2 system calls per
  level), then created, owned, wrote and closed the file; the scanner's survey opened, read and hashed it once more.
  Unchanged files cost the same as changed ones: the whole tree is extracted, surveyed and moved, and the old tree
  removed.
- **Alone** the import takes 0.6 s (0.05 ms per file), the export before a commit 0.4 s.
- **The transport is not the cause**: 75 MB through a Unix socket in 0.11 s, through an SSH socket forward (Lima
  forwards the control socket so) in 0.22 s, with four busy cores in 0.48 s.
- **The journal is not the cause**: an import writes no journal entry, so `synchronous = NORMAL` of HOT-51 (#407)
  does not change it.
- **The lock convoy is**: with one busy Python thread in the same process - the control process runs the capture
  scanners, the transcript followers and the journal beside every import and uses about 1.6 cores - the same import
  took 184 s (15.7 ms per file).
  Each system call releases the interpreter lock; the busy thread takes it and keeps
  it for up to the switch interval (5 ms) before the import thread gets it back.
  With more busy threads and a loaded
  host this reaches the 35 to 50 ms per file of the operations.

## Decision

1. **Switch interval** (`agent_guest.control.SWITCH_SECONDS`, `agent_runner.lifecycle.SWITCH_INTERVAL_S`): both
   long-running processes call `sys.setswitchinterval(0.0002)` at their start (the guest's control process had set
   1 ms since HOT-55; this lowers it).
   A thread that waits for the lock gets it after 0.2 ms instead of 5 ms; the busy
   threads lose a few per cent of their throughput.
2. **One open per directory** (`files._Chain`): the import keeps the directories of the member before open and opens
   only what is new below them; at most `MAX_DEPTH` descriptors.
3. **Imports of changes** (`files.import_changes`, `files/import?dir=...&replace=true&changes=true`, guest change `HOT-52-import-changes`):
   the first member `.agent-import-changes.json` names every path the import writes or deletes with the git blob its
   file must have now (`null`: none); the other members are the written files.
   Inside the scanner's lock every named
   file is checked (another content, a link, a directory or a file of another owner: `state_conflict`, nothing
   changes; a change of the session during the moves that follow is `state_conflict` too, with the earlier moves
   done, and the runner imports the whole tree), then each written file is moved into place with one `rename` and each deleted one unlinked.
   Files the
   import does not name are never opened; the scanner takes the written files as known and forgets the deleted ones
   (`changing`), so nothing is reported as a change of the session.
4. **`github.merge_base` sends only changes**: the pre-check's export of the workspace (which it makes anyway for the
   workspace protection) is kept as `workspace.json` (path, blob, execute bit); the executor imports only what the
   merge changes against it - for #320 the files the base brought, not 11 700.
   An older guest (`request_invalid`), a
   workspace that is no longer as exported at a path the merge names (`state_conflict`) or no export (`discard`)
   gets the whole tree as before.
   Unlike the whole tree, an import of changes leaves alone what the merge does not
   name: a file the session changed or added elsewhere after the pre-check, and what the export leaves out (`.git`
   directories, protected names, empty directories).
   That is no loss of protection - the session can make the same
   state right after any import, and `github.commit` exports and compares again - but a change of `github.merge_base`.

## Measured before and after

The guest's code of develop (8098f9c) and of this change, each on the 11 758 files of this repository in a work VM
with 4 cores, as root with a session user, the capture's guard and the journal on disk.
"Busy" is one CPU-bound Python
thread in the same process, as the control process has beside every import; the median of 5 runs, develop and this
change alternating (range in brackets).
The spread is the host's: the convoy depends on when the busy thread is
scheduled.

| 11 758 files | develop, idle | develop, busy | this change, busy |
| --- | --- | --- | --- |
| checkout (whole tree into an empty directory) | 0.7 s | 42.2 s (8.9 - 123.0) | 11.1 s (3.7 - 14.8) |
| merge of 5 changed files, whole tree again | 0.9 s | 54.8 s (5.8 - 142.0) | 15.4 s (4.9 - 30.6) |
| merge of 5 changed files, import of changes | - | - | 0.6 s (0.5 - 2.6) |
| export before a commit | 0.4 s | 21.7 s (3.2 - 47.1) | 3.9 s (1.9 - 7.4) |

The first single measurement with one busy thread gave 184 s for the checkout of develop, 25.6 s with the directory
chain alone and 4.4 s with the chain and the switch interval.
In operations the same import took 408 s, about eight
times the median above: there more threads compete and the host is loaded.
Scaled the same way, a merge of few changes
(the import of changes) stays at a few seconds, the export before a commit at about half a minute, and a checkout of
the whole tree at about a minute and a half - the checkout is the next to send only changes.

## Consequences

- An import, a checkout and the export before a commit no longer wait 5 ms per system call for the interpreter lock;
  a merge of few changes writes few files.
- A guest without the change `HOT-52-import-changes` refuses `changes=true` (`request_invalid`); the runner then imports the whole tree.
  Such a
  guest keeps its switch interval (5 ms, or 1 ms since HOT-55) and its walk per file until its image is updated; the runner's switch
  interval applies at once.
- Not covered: `github.checkout` still sends the whole tree (the workspace may hold anything; it gets decisions 1 and
  2), and the keeper's import (#389) wrote the whole merged tree until the keeper left with ADR-1316 P9a - both can use `changes=true` once the
  runner knows the workspace's state there.
  Why the control process uses 1.6 cores is HOT-51's and HOT-55's question.

## Addendum (2026-12-24): the served hub switches every 0.2 ms as well

The hub is the third long-running process with this convoy: a worker thread gives the interpreter lock up at every round trip to the database and waits for it while another thread computes, with its connection lent all the while.
`agent_hub.cli.serve` therefore sets decision 1's interval for as long as the server runs (`agent_hub.cli.SWITCH_INTERVAL_S`, 0.2 ms).
The value is the one of the runner and the guest.
Two runs that can be repeated leave open whether it helps the hub in production.
In the first, with 2 CPUs and small tables, more requests took over 100 ms at 0.2 ms than at CPython's 5 ms, and the slowest ones were slower.
In the second, the outbox push at production's volume, 0.2 ms brought every push under 100 ms beside one permanently busy thread, which 5 ms did not.
Beside bursts of three threads at once and pushes without a pause, about as many pushes took over 100 ms at both intervals; that load is harder than production at night (34 to 81 % busy windows instead of 15 %).
A comparison under a load like production's has not been made with this change.
The figures at both intervals, the CPU they cost and what is not known for production are in [F-PR2708](../hub-call-inventory/F-PR2708.md).
