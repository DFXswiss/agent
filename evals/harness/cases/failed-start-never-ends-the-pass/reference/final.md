One failed start no longer ends the pass.

- A hold or trusted workflows that cannot be read are the outcome `read_failed` of that start: logged with the traceback and its key, without a record, tried again later, and not counted towards the limit.
- A failure after the claim is still `error` and counts, so a pass never sends more than `LIMIT` starts.
- A pass that stops before the last pending start keeps its position in the process (`RESUME`), and the next one goes on there; after a pass that read to the end the next begins with the oldest.
- Two tests cover the failed read and the held starts at the front, both red before the change.

Decision: the position lives in the process and not in the store, because losing it at a restart only means that the next pass begins with the oldest start.

The pull request is a draft against `develop`.
