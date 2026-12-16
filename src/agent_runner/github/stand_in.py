"""The nil ID of a stand-in operation of the GitHub identity resolution for a read no task operation makes (ADR-078,
ADR-636): the branch keeper's stand-in (`github.keeper.Stand`) carries it as its ID. The stand-ins of a person's own
read of pull requests (`Reader`, `Scope`) went with the device's pull status (ADR-1316 work package P2) and the
repository overview (P1); an operation that is a person's own read still says so with `own_read`
(`credentials.acting`)."""

from __future__ import annotations

NIL = "00000000-0000-0000-0000-000000000000"
