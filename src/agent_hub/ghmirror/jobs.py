"""The jobs of the mirror (ADR-027 section 4 `<area>/jobs.py:JOBS`; ADR-2032 package S3).

`ghmirror.project` projects the stored GitHub deliveries into the mirror every `projector.PASS_SECONDS`
(`agent_hub.ghmirror.projector`), `ghmirror.compare` compares the mirror with the pull reader's tables every
`compare.PASS_SECONDS` (`agent_hub.ghmirror.compare`); both only while the switch `github_mirror` is on.
`ghmirror.reads` compares the hub's own reads of GitHub with the mirror every `reads.PASS_SECONDS`
(`agent_hub.ghmirror.reads`, ADR-2032 S8), only while `github_mirror_facts_compare` is on as well.
"""

from __future__ import annotations

from agent_hub.ghmirror import compare, projector, reads
from agent_hub.jobs import Job

JOBS = (
    Job("ghmirror.project", projector.PASS_SECONDS, projector.run_job, initial_delay_seconds=projector.PASS_SECONDS),
    Job("ghmirror.compare", compare.PASS_SECONDS, compare.run_job, initial_delay_seconds=compare.PASS_SECONDS),
    Job("ghmirror.reads", reads.PASS_SECONDS, reads.run_job, initial_delay_seconds=reads.PASS_SECONDS),
)
