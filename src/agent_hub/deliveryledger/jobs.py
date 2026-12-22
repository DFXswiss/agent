"""The job of the ledger of GitHub's deliveries (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`deliveryledger.compare` compares the list of deliveries of every webhook the hub may list with the stored deliveries
and asks for the missing ones (ADR-2032 S1, `agent_hub.deliveryledger.ledger`): one pass every `ledger.PASS_SECONDS`,
which does nothing while the switch `github_delivery_ledger` is off.
"""

from __future__ import annotations

from agent_hub.deliveryledger import ledger
from agent_hub.jobs import Job

JOBS = (Job("deliveryledger.compare", ledger.PASS_SECONDS, ledger.run_job, initial_delay_seconds=ledger.PASS_SECONDS),)
