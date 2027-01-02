"""The jobs of the records area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`records.contained` counts the open to-dos of the tasks each queued repository's open release pull requests contain
every `PASS_SECONDS` (`agent_hub.records.contained`, docs/platform/pull-request-records.md, "Releases"), while the
switch `task_todos` is on; off, it reads and writes nothing.

`records.outside_read` reads the pull requests outside the core repositories on GitHub, whatever holds up the other work
of the reader (`agent_hub.records.outside_reading`), while the switch `pull_records_outside_hub` acts; off, it reads and
writes nothing. Whoever makes a row due wakes it after the commit, and it waits no longer than until the next row is
due; its interval is the safety net.

`records.outside_write` marks the pull requests outside the core repositories ready whose Ready check H3e accepted
(`agent_hub.records.outside_write`, docs/platform/pull-request-records.md, "The hub acts outside the core
repositories"), while the switch `pull_records_outside_hub` acts; off, it reads and writes nothing.

`records.outside_light` starts the light checks of those pull requests whose clean Review 1 record marked them
(`agent_hub.records.outside_light`), behind the same switch; off, it reads and writes nothing.

`records.outside_merge` asks the one merge executor for the merge of those pull requests whose facts the hub built and
whose assessment passes (`agent_hub.records.outside_merge`), behind the same switch and only while the merge executor
runs; off, it reads and writes nothing.

`records.outside_follow` ends the holds of those pull requests no link set `off` and no missing role holds any more and
lets who can merge the others follow their links and persons (`agent_hub.records.outside_follow`), behind the same
switches. Whoever changed a link or a role wakes it after the commit; its timed pass logs what nobody announced.
"""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.records import outside_light, outside_merge, outside_reading, outside_write
from agent_hub.records.contained import PASS_SECONDS, count

JOBS = (
    Job("records.contained", PASS_SECONDS, count, initial_delay_seconds=PASS_SECONDS),
    *outside_reading.JOBS,
    *outside_write.JOBS,
    *outside_light.JOBS,
    *outside_merge.JOBS,
)
