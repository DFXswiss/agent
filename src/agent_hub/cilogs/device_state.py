"""The field `ci_log_reads` of `GET /v1/device/state`: the pages of CI logs the device is asked for and has not answered
(`agent_hub.cilogs.relay`), from memory without a statement; no field while there is none. A page of a workgroup the
device lost since is left out."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest

from .relay import RELAY

FIELD = "ci_log_reads"


def provide(request: StateRequest) -> Mapping[str, Any]:
    reads = [
        {
            "id": str(read.id),
            "org_id": str(read.org_id),
            "wg_id": str(read.key[0]),
            "job_id": read.key[1],
            "offset": read.key[2],
        }
        for read in RELAY.asked_of(request.device_id, request.now)
        if request.view.reads_wg(read.key[0])
    ]
    return {FIELD: reads or OMIT}


SECTION = Section(fields=(FIELD,), provide=provide)
