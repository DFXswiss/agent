"""Vector sections of an operation handed to a central executor (ADR-538 section 4b,
`contracts/vectors/central-result.json` and `central-item.json`): the central executor and the session's runner seal
and sign these values (`agent_runner.central.handover`), so the sections are the runner's own and have no reference in
the hub; this package marker is the runner's own too."""
