"""The jobs of the mirror (ADR-027 section 4 `<area>/jobs.py:JOBS`; ADR-2032 package S3).

`ghmirror.project` projects the stored GitHub deliveries into the mirror every `projector.PASS_SECONDS`
(`agent_hub.ghmirror.projector`), `ghmirror.compare` compares the mirror with the pull reader's tables every
`compare.PASS_SECONDS` (`agent_hub.ghmirror.compare`); both only while the switch `github_mirror` is on.
`ghmirror.merges` reads after each stored push whether the pull requests it concerns can be merged and compares the
answers with the pull reader's every `merges.PASS_SECONDS` (`agent_hub.ghmirror.merges`, ADR-2032 S6), only while the
switch `github_mirror_reads` is on.
"""

from __future__ import annotations

from agent_hub.ghmirror import compare, merges, projector
from agent_hub.jobs import Job

JOBS = (
    Job("ghmirror.project", projector.PASS_SECONDS, projector.run_job, initial_delay_seconds=projector.PASS_SECONDS),
    Job("ghmirror.compare", compare.PASS_SECONDS, compare.run_job, initial_delay_seconds=compare.PASS_SECONDS),
    Job("ghmirror.merges", merges.PASS_SECONDS, merges.run_job, initial_delay_seconds=merges.PASS_SECONDS),
)
