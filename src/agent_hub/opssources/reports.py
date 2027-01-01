"""The bodies of `POST /v1/ops/reports` and what they say (ADR-4755, 03-api.md section 6.1).

The schema `contracts/api/ops-reports.request.json` is the source; these models refuse every field and form it refuses.
Three kinds of body, each from the reporter of one source:

- `host`: the use of CPU, memory and disk of the machine a hub environment runs on. The stored value is the share of
  each in whole percent, rounded up, and the worst one decides the colour: yellow from `WARN_PERCENT`, red from
  `FULL_PERCENT`, the bounds of the hub's data volume (08-monitoring.md section 5).
- `log_access`: whether a read of the log store worked with the access the environment has.
- `live_tests`: the end of one run of the live tests. Green needs exit code 0, a passed test and no failed one. Exit
  code `EXIT_NOTHING_CHECKED`, or a run without any test, checked nothing and is grey; every other end is red. It may
  name its single tests (`tests`), at most `MAX_LISTED`; the counts stay those of the whole run, so a reporter with more
  tests names some of them, and a list with more failed or passed ones than were counted is refused. They are stored
  as the page shows them: the failed ones in the value, which the history keeps, the passed ones beside it.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator, model_validator

from agent_hub.crypto.encoding import parse_time
from agent_hub.launcher.models import Time
from agent_hub.opssources.store import GREEN, GREY, HOST, LIVE_TESTS, LOG_ACCESS, RED, YELLOW, Result

WARN_PERCENT, FULL_PERCENT = 80, 90
EXIT_NOTHING_CHECKED = 3
MAX_AHEAD = timedelta(minutes=5)
"""How far the clock of a reporter may be ahead of the hub's; a later time is refused."""
MAX_BYTES = 9_007_199_254_740_991
MAX_TESTS = 100_000
MAX_LISTED = 200
"""Single tests one report names at most."""
MAX_DURATION_MS = 86_400_000
NO_CONTROL = r"^[^\x00-\x1f\x7f-\x9f]+$"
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


class SingleTest(BaseModel):
    """One test of a run."""

    model_config = STRICT
    name: Annotated[str, StringConstraints(max_length=120, pattern=NO_CONTROL)]
    group: Annotated[str, StringConstraints(max_length=60, pattern=NO_CONTROL)]
    result: Literal["passed", "failed"]
    duration_ms: Annotated[int, Field(ge=0, le=MAX_DURATION_MS)]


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
    tests: Annotated[list[SingleTest], Field(max_length=MAX_LISTED)] | None = None

    @field_validator("tests", mode="before")
    @classmethod
    def _a_list(cls, value: object) -> object:
        """A report without single tests leaves the field out; the schema refuses a null."""
        if value is None:
            raise ValueError("no list")
        return value

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.started_at > self.ended_at:  # one form of fixed width: the order of the texts is that of the times
            raise ValueError("ended before it started")
        if len(self._named("passed") or ()) > self.passed or len(self._named("failed") or ()) > self.failed:
            raise ValueError("more single tests than were counted")
        return self

    def _named(self, result: str) -> list[dict[str, str | int]] | None:
        """The single tests with this result in the order of the report, None where it names none at all."""
        if self.tests is None:
            return None
        return [
            {"name": test.name, "group": test.group, "duration_ms": test.duration_ms}
            for test in self.tests
            if test.result == result
        ]

    def result(self) -> Result:
        if self.exit_code == EXIT_NOTHING_CHECKED or (self.exit_code == 0 and self.passed + self.failed == 0):
            state, colour = NOT_CHECKED, GREY
        elif self.exit_code == 0 and self.failed == 0:
            state, colour = PASSED, GREEN
        else:
            state, colour = FAILED, RED
        failed, passed = self._named("failed"), self._named("passed")
        value = {
            "environment": self.environment,
            "started_at": self.started_at,
            "exit_code": self.exit_code,
            "passed": self.passed,
            "failed": self.failed,
            **({} if failed is None else {"failed_tests": failed}),
        }
        return Result(LIVE_TESTS, state, colour, value, parse_time(self.ended_at), passed)


Report = Annotated[HostReport | LogAccessReport | LiveTestsReport, Field(discriminator="kind")]
REPORT: TypeAdapter[HostReport | LogAccessReport | LiveTestsReport] = TypeAdapter(Report)


def in_time(result: Result, now: datetime) -> bool:
    """The measurement is not from the future beyond the slack of a reporter's clock."""
    return result.measured_at <= now + MAX_AHEAD
