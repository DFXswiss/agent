"""The full log of a platform CI check, page by page, from the device that ran it (ADR-889, amendment of 2026-12-29).

The hub stores no log (ADR-080): the device keeps the masked output of the checks it ran (`agent_runner.ci.logs`), and a
reader's request for a page goes to the devices of the workgroup, whose sealed answer the hub hands on from memory.

- `relay`: the pages asked for and their answers, in the memory of the hub's process.
- `store`: who is asked and what an answer must look like.
- `routes`: the reads of a person (`GET /v1/workgroups/{wg}/ci-logs/{job}`) and of a session's device (`GET
  /v1/device/workgroups/{wg}/ci-logs/{job}`), and the devices' answers (`POST /v1/device/ci-logs`).
- `device_state`: the pages a device is asked for, in its desired state (`ci_log_reads`).
"""
