# ADR-5846: The bytes of context objects lie outside the database

Status: Accepted (2027-01-02), on the owner's decision of that day.
It amends [ADR-072](072-session-context-resume.md) (section 5 and the rejected alternative "filesystem storage at the hub") and [ADR-111](111-bounded-hub-storage.md) (the bounds of `context_chunk` and of its archive); each carries its addendum of 2027-01-02.
The general rule that no large data lies in the database, and the guard against new columns for it, are recorded by the companion pull request #5855; this record builds the store and moves the first kind of content into it.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-109](../KONZEPT.md#e-109)
- Deviates from DESIGN.md: no
- Summary: The hub writes the sealed bytes of every piece of a context object into a store outside the database, a directory of a data volume, and the database keeps the reference, the hash, the size and the state.
  The bytes are written before the row, checked on every read and removed only after the row is gone by one of the rules that removed rows before.

(Numbered after its pull request, `adr/README.md`.)

## Context

A context object is a checkpoint or a log, uploaded by a device in sealed pieces of at most 2 MiB and 28 bytes ([04-crypto.md](../spec/04-crypto.md) section 4.11).
Until this record each piece was a row of `hub.context_chunk` with its bytes in the column `ct`, and a removed piece was copied with its bytes into `hub.context_chunk_removed` for 72 hours.
ADR-072 had looked at files at the hub and rejected them with one reason: they lie outside the transactional backup.

Three things changed since.
The owner decided that the bytes of archives do not belong in the database, and that the database of the hub is to stay small.
The two tables are the largest of the database: 20 GB and 3.1 GB of 141 GB were measured on production on 2027-01-02.
And the final archive of every ended agent ([ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md)) will add about 2,000 objects of up to 32 MiB a day in one organization.

The hub has no object store.
It has data volumes: the deployment already mounts directories into the hub for its downloads, its textfile and the status of its backup (`AGENT_HUB_DOWNLOADS_DIR`, `AGENT_HUB_TEXTFILE_DIR`, `AGENT_HUB_BACKUP_STATUS_DIR`).
The bytes are ciphertext sealed on the device under keys the hub never holds ([key-model.md](../key-model.md)); whoever stores them needs no key.

## Decision

### 1. One store, kinds, two forms of a key

`agent_hub.storage.blobs` is the hub's store for large bytes.
Any package of the hub may use it, and it imports none of them.
Its backing is a directory, `AGENT_HUB_BLOB_STORE_DIR`; no service and no vendor is added.

Every stored value belongs to a kind, a namespace with its own directory, rows, passes and figures.
`context` is the only kind in use.
A further kind is one entry of `blobs.KINDS` with the two statements that read its rows.

A value is named by `(kind, name, index)`, in one of two forms:

- a piece of a chunked object: the name is the object's ID and the index its position;
- one whole value addressed by its hash: the name is the SHA-256 of the bytes in hex and the index is 0 (`put_whole`, `get_whole`).

Both are the same calls, files and passes, so the piece form covers the whole form.
The candidates an inventory named for later changes fit one of the two: attachment chunks the first, single sealed values written beside their state row the second.
None of them is moved here.

The layout is `<root>/v1/<kind>/<xx>/<name>/<index, 8 digits>`, where `<xx>` are the last two hex digits of the name.
A request reaches a value only by this address, derived from the key in its row.
No request lists a directory, searches files or walks the store; only the sweep of section 4 lists directories, in the thread of a job.

The interface is six calls: `put`, `get`, `has`, and for the sweep `forget` (set aside), `recall` (take back) and `drop` (remove what was set aside).
A value is at most the largest sealed chunk, so one call reads or writes a bounded number of bytes.

The hub does not start without a directory it can write and sync (`agent-hub serve` exits with the configuration error and names the setting).
There is no switch, and no fallback to the database for new bytes: a process without a store stores no piece.

### 2. What the database keeps

A row of `hub.context_chunk` keeps `object_id`, `chunk_index`, `sha256`, the new `size` and the new `place`.
`place` is `store` for a piece whose bytes lie in the store and `column` for one stored before, whose bytes stay in `ct`.
`ct` may be NULL, and no new byte goes into it.
A check holds the three together for every row written from now on.
The archive `hub.context_chunk_removed` gets the same two columns, and its copy trigger carries them over: a removed piece of the store moves as a small row, never as bytes.

One row per piece stays, for two reasons of the upload protocol.
Pieces arrive in any order and are repeated after a lost answer, and the row is what tells a replay from a conflict, now by its SHA-256 and without reading a byte.
And the commit compares the stored hashes in order with the digest of the signed manifest.

A row of the store costs about 100 bytes in the table and about 40 in its primary key (an estimate from the column sizes, not a measurement).
That is about 140 bytes of database for up to 2 MiB of content.
A checkpoint of 32 MiB costs 16 such rows, about 2.2 KiB, beside the row of its object.
The 20 GB of `context_chunk` measured today are about 10,000 pieces, which as rows of the store are under 2 MB.
Folding the hashes of a committed object into its own row would save most of that again; it is left for a later change, because the gain is small beside the bytes that leave now.

### 3. Bytes first, then the row

`put_chunk` takes the lock of the object's name (`blobs.hold`, an advisory lock until the end of its transaction), writes the bytes, and then inserts the row.
The write is durable before it returns: a temporary name in the value's directory, `fsync`, a rename in one step, `fsync` of the directory.
The entry of that directory is durable before the first value lies in it: each process syncs the parents once for every name it writes, also when another process made the directory and may have ended before it synced them.
Directories are made with mode 0700 and files with 0600; the root is never made, so a volume that is not mounted fails the write.

The lock of the organization's quota is taken only after the bytes are on the disk, and the sum is judged under it.
Before, each upload of an organization waited for the whole write of the one before it, and uploads stacked up behind a slow disk.
The sum is also read once before the write, without the lock, so an organization at its quota writes no file.
An upload that loses the quota to another during its write leaves a file without a row.

An index whose file an archived row of the same object still names takes only the same bytes again; other bytes are a conflict (`409 id_conflict`), because they would replace the file of that row.

No distributed transaction is needed, because the order leaves only one kind of difference:

- the process or the host ends before the rename: a temporary file, which the sweep removes after an hour;
- it ends, or the transaction fails, after the rename and before the commit: a file without a row, which the sweep sets aside and removes a day later; the retry of the device writes the file again and then the row;
- it ends after the commit: the row names bytes that are on the disk.

So a row never names bytes that were not written.
The commit of an object, the organization's quota and the limit of an object read rows only (`context_object.size`, the hashes), as before.

### 4. Removal: rows by the rules of before, files by the sweep

No rule that removes rows changes, and none of them touches a file: the commit that prunes older checkpoints, the expiry of an upload after six hours, the retention of a closed task, the cascade of a deleted task, the 72 hours of the archive and a removal by hand.
The job `storage.blob_sweep` follows them.
Each minute it reads at most 200 directories of names per kind, goes on where it ended, and asks with one statement which of their values a live or an archived row names.
A file no row names is set aside, under the lock of its name and after its rows were read again.
A file set aside is removed 24 hours later, or taken back when its row is there again.

This is the only place where the software removes bytes, and it removes only bytes whose row one of the existing rules removed ([E-66](../KONZEPT.md#e-66)).
Bytes are kept exactly as long as the rows were: those of a removed object stay in the store for the 72 hours of the archive, with only the small row in the database.

### 5. Reading

A read takes the row, then the bytes by their address, and returns them only when they have the size and the SHA-256 of the row.
A piece stored before is read from `ct` and checked the same way.
Bytes that are missing or differ fail the request as an error of the hub (`503 unavailable`, which a device tries again), logged and counted (`agent_hub_blob_store_read_failures_total`); they are never answered as a piece that does not exist, and the contracts get no new error code.

### 6. Backup and restore

This was the reason of the earlier rejection, so it is answered in three parts.

**The hub's own export stays one consistent snapshot.**
`agent-hub export` reads the rows in one snapshot and writes each piece of the store with its bytes, read from the store and checked, as a row whose bytes lie in its column.
The file holds every byte its rows name, and `agent-hub restore` needs no store.
An export fails with `failed store` rather than write a row without its bytes.
The restored pieces lie in `ct` and are read from there; they count as bytes in a column until the move of section 7 takes them.

**A backup of the volumes needs an order and a window.**
A consistent backup is the snapshot of the database first and then a copy of the store directory, begun within 24 hours of the snapshot.
Every row of the snapshot then has its bytes in the copy: a file is written before its row, and a file whose row went after the snapshot is only set aside for those 24 hours.
The copy may hold more than the snapshot names; that is harmless.
The other order, or a copy older than the window, can leave rows without bytes.

**What a restore sees when they differ.**
Files without a row are set aside and removed by the sweep, as after a failed upload.
For a row without bytes the job `storage.blob_check` takes a file back that was only set aside, and otherwise reports the row: an error in the log per row and per round, and the gauges `agent_hub_blob_store_missing` and `agent_hub_blob_store_wrong_size` per kind in `agent_hub.prom`.
It deletes nothing, and a read of such a piece fails loudly until a person restores the bytes or removes the object by an existing rule.
A checkpoint whose bytes are lost is not restored from; the runner then takes the reported emergency path of ADR-072 section 7.

What the host's backup does with the directory is a concern of the deployment and not built here.

### 7. Existing data and the space it holds

Nothing is moved or deleted by this record.
Pieces in `ct` stay readable and leave by the rules of before: a newer checkpoint replaces the one before it at its commit, a closed task loses its objects after 30 days, and the archive keeps a removed piece 72 hours.
What does not leave by itself are the checkpoints of tasks that stay open without a new checkpoint, stored logs and workspace copies.
The gauges `agent_hub_blob_store_rows_in_column` and `agent_hub_blob_store_bytes_in_column` show what is left.

The move of the remainder is a later change, described here so that it is not invented twice.
A job `storage.blob_move` takes the rows of the place `column` in the order of the primary key, a bounded number per pass and one piece per transaction.
For each it takes the lock of the name, writes the bytes to the store after checking them against the row's hash, and updates the row to the place `store` with its size and an empty `ct`.
A crash leaves a file beside a row that still holds its bytes, which the next pass overwrites.
The archive is not moved: its rows cannot be updated, and it empties itself within 72 hours once the live rows are small.

An emptied column does not shrink the files of the table: the space of the old values is free for reuse, and only a rewrite gives it back to the file system.
The repository's way is `agent-hub storage-reclaim --table <table>` ([runbook](../runbooks/hub-storage.md)), one table at a time with a lock timeout.
It copies only what is left, so for `context_chunk` and `context_chunk_removed` after the move that is a copy of megabytes and a lock of seconds, not the stall the runbook warns of for the full table.
`pg_repack` stays unused, as that module decided.

The column `ct` can be dropped when both gauges are zero on every environment, which needs the move above; dropping it is a change of its own.

### 8. Response times

The four routes keep their maximum of 500 ms, and no statement reads or writes piece bytes any more.

- `PUT /v1/device/contexts/{object}/chunks/{index}`: one statement less that carries 2 MiB, one file write of at most 2 MiB and 28 bytes with two `fsync` instead, and four more of directories for the first piece of an object in a process; no lock another object's upload waits for is held during them.
- `GET /v1/device/contexts/{object}/chunks/{index}` and `GET /v1/tasks/{task}/logs/{object}/chunks/{index}`: one small row, one file read of at most that size (256 KiB and 28 bytes for a log, whose format has smaller pieces), one SHA-256.
- `POST /v1/device/contexts/{object}/commit` and the reads of a task's contexts: rows only, unchanged.

The file calls run in the worker thread of the request, like its statements, never on the event loop.
Measured at the hub in a test VM of 4 cores on 2027-01-02 with a piece of the largest size, the slowest request of each; the load scene is [measure.py](../measurements/device-load/measure.py) with `--full-pieces`:

| Call | Alone | At production's rate | At twice that rate |
|---|---|---|---|
| upload of a piece | 36.5 ms | 91.3 ms | 462.9 ms |
| read of a checkpoint's piece | 12.6 ms | 35.5 ms | 136.4 ms |
| read of a log's piece | 8.3 ms | 73.1 ms | 130.1 ms |

The figures of the upload beside the load hold the smaller pieces of the load as well.
At twice production's rate the test VM no longer kept up: a third of its requests were sent late, and the longest statement of an upload was the wait of 111.8 ms for the lock of the organization's quota.
At production's rate that wait took at most 11.4 ms.
The statement of a pass of `storage.blob_sweep` takes 25.2 ms at 640,000 live and as many archived rows, and the statement of a page of `storage.blob_check` 3.3 ms at the same size.
A test VM does not have the volume of production, so these figures do not say what its disk adds.
The upload route is an open violation of its maximum from before this change, and it stays one until production shows it within the maximum ([V-PR5135](../hub-call-inventory/V-PR5135.md)).

### 9. Bounds

The limit of an object and the quota of an organization are sums over `context_object.size`, as before, and so are the figures of the store (`rows_in_store`, `bytes_in_store`): they come from rows, never from a walk of the directory.
The sweep's count of files is shown beside them as a cross-check.
`agent_hub_blob_store_volume_size_bytes` and `_free_bytes` show the file system of the store.

### 10. What the store does not do yet

Histories and series of small records - events, audit rows, deliveries - do not fit the two forms: one file and two `fsync` per record of a few hundred bytes would be the wrong cost.
They need a third form: append a record to a segment of a kind and read a range by segment and offset, with the row keeping segment, offset and length.
The kinds, the lock of a name, the figures and the rule "bytes first, then the row" carry over; the sweep would judge a segment by whether any row names a range of it.
That is a later change and not built here.

## What this record changes in earlier texts

- ADR-072, alternatives considered: the rejected filesystem storage is now chosen; section 5 reads with the addendum of 2027-01-02.
- ADR-111: the bounds of `context_chunk` and `context_chunk_removed` bound rows; their bytes are bounded by the same rules in the store.
- [02-data-model.md](../spec/02-data-model.md): the columns of `context_chunk`, principle and archive text.
- [04-crypto.md](../spec/04-crypto.md) section 7: what the hub sees is unchanged; the sealed bytes have a second place.

## Open points

- The move of the pieces stored before (section 7) and the drop of `ct`.
- An alert rule on `agent_hub_blob_store_missing`; the figures are written, the rule is not.
- `agent-hub storage-cleanup --measure` sums the bytes of database columns and does not count the store.
- The size of the store's volume: at 2,000 archives of up to 32 MiB a day it has to hold up to 64 GB a day for as long as the rules keep them.

## Consequences

- Every hub needs the directory before this release reaches it, on a volume that survives the container and is part of the host's backup.
- The hub code before this record cannot read a piece of the store, so a rollback after the first stored piece loses the reads of the new pieces until the release is back.
- The migration changes two tables a running hub uses, in one transaction with the other pending migrations of its release.
  So `20270101060002_context_lock_order` runs before them and takes these two tables together with those the release locks anyway; without it a request that holds a piece and the release could wait for each other.
- The database stops growing by the bytes of context objects at once; the files shrink after the move and the reclaim.
- A hub with several processes needs the same directory in each of them.

## Alternatives considered

- An object store service: a new component or vendor for what a directory does; the interface would take one later without a change of its callers.
- Large objects of PostgreSQL: still the database, its backup and its size.
- One file per object instead of per piece: pieces arrive in any order and are retried one by one; a file per piece needs no offsets and no rewrite.
- A two-phase commit between file and row: the order of section 3 gives the needed half of it without any coordinator.
- Deleting the file in the request that removes the row: a request would then remove bytes a backup or a late reader still needs, and a failed transaction would have removed bytes whose row stayed.
