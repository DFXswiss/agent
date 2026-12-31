"""The bodies of `POST /v1/ops/reports` and what they say (ADR-4755, 03-api.md section 6.1).

The schema `contracts/api/ops-reports.request.json` is the source; these models refuse every field and form it refuses.
Three kinds of body, each from the reporter of one source:

- `host`: the use of CPU, memory and disk of the machine a hub environment runs on. The stored value is the share of
  each in whole percent, rounded up, and the worst one decides the colour: yellow from `WARN_PERCENT`, red from
  `FULL_PERCENT`, the bounds of the hub's data volume (08-monitoring.md section 5).
- `log_access`: whether a read of the log store worked with the access the environment has.
- `live_tests`: the end of one run of the live tests. Green needs exit code 0, a passed test and no failed one. Exit
  code `EXIT_NOTHING_CHECKED`, or a run without any test, checked nothing and is grey; every other end is red.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

from agent_hub.crypto.encoding import parse_time
from agent_hub.launcher.models import Time
from agent_hub.opssources.store import GREEN, GREY, HOST, LIVE_TESTS, LOG_ACCESS, RED, YELLOW, Result

WARN_PERCENT, FULL_PERCENT = 80, 90
EXIT_NOTHING_CHECKED = 3
MAX_AHEAD = timedelta(minutes=5)
"""How far the clock of a reporter may be ahead of the hub's; a later time is refused."""
MAX_BYTES = 9_007_199_254_740_991
MAX_TESTS = 100_000
OK, HIGH, FULL, FAILED, PASSED, NOT_CHECKED = "ok", "high", "full", "failed", "passed", "not_checked"

STRICT = ConfigDict(extra="forbid", strict=True, frozen=True)
Bytes = Annotated[int, Field(ge=0, le=MAX_BYTES)]
Total = Annotated[int, Field(ge=1, le=MAX_BYTES)]
Tests = Annotated[int, Field(ge=0, le=MAX_TESTS)]


class HostReport(BaseModel):
    """The use of the machine at `at`; `cpu_ratio` is the busy share of all its cores."""

    model_config = STRICT
    kind: Literal["host"]
    at: Time
    cpu_ratio: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    mem_used_bytes: Bytes
    mem_total_bytes: Total
    disk_used_bytes: Bytes
    disk_total_bytes: Total

    @model_validator(mode="after")
    def _within(self) -> Self:
        if self.mem_used_bytes > self.mem_total_bytes or self.disk_used_bytes > self.disk_total_bytes:
            raise ValueError("more used than there is")
        return self

    def result(self) -> Result:
        used = {
            "cpu_percent": math.ceil(self.cpu_ratio * 100),
            "mem_percent": -(-self.mem_used_bytes * 100 // self.mem_total_bytes),
            "disk_percent": -(-self.disk_used_bytes * 100 // self.disk_total_bytes),
        }
        worst = max(used.values())
        state, colour = OK, GREEN
        if worst >= FULL_PERCENT:
            state, colour = FULL, RED
        elif worst >= WARN_PERCENT:
            state, colour = HIGH, YELLOW
        return Result(HOST, state, colour, used, parse_time(self.at))


class LogAccessReport(BaseModel):
    """Whether the read of the log store at `at` worked."""

    model_config = STRICT
    kind: Literal["log_access"]
    at: Time
    ok: bool

    def result(self) -> Result:
        return Result(LOG_ACCESS, OK if self.ok else FAILED, GREEN if self.ok else RED, {}, parse_time(self.at))


class LiveTestsReport(BaseModel):
    """The end of one run of the live tests against `environment`, a label of the reporter's own."""

    model_config = STRICT
    kind: Literal["live_tests"]
    environment: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
    started_at: Time
    ended_at: Time
    exit_code: Annotated[int, Field(ge=0, le=255)]
    passed: Tests
    failed: Tests

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.started_at > self.ended_at:  # one form of fixed width: the order of the texts is that of the times
            raise ValueError("ended before it started")
        return self

    def result(self) -> Result:
        if self.exit_code == EXIT_NOTHING_CHECKED or (self.exit_code == 0 and self.passed + self.failed == 0):
            state, colour = NOT_CHECKED, GREY
        elif self.exit_code == 0 and self.failed == 0:
            state, colour = PASSED, GREEN
        else:
            state, colour = FAILED, RED
        value = {
            "environment": self.environment,
            "started_at": self.started_at,
            "exit_code": self.exit_code,
            "passed": self.passed,
            "failed": self.failed,
        }
        return Result(LIVE_TESTS, state, colour, value, parse_time(self.ended_at))


Report = Annotated[HostReport | LogAccessReport | LiveTestsReport, Field(discriminator="kind")]
REPORT: TypeAdapter[HostReport | LogAccessReport | LiveTestsReport] = TypeAdapter(Report)


def in_time(result: Result, now: datetime) -> bool:
    """The measurement is not from the future beyond the slack of a reporter's clock."""
    return result.measured_at <= now + MAX_AHEAD
