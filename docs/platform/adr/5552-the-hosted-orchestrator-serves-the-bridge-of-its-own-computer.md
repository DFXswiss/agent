# ADR-5552: The hosted orchestrator serves the bridge of its own computer

Status: Accepted (opens a part of step D4 of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4 on the base of ADR-4880 and [ADR-5429](5429-screens-and-the-laptop-bridge-for-an-agent-with-full-access.md)); amends [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) section 4 and ADR-5429 sections 4 and 5.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The hosted orchestrator of a person serves the person's bridge on its own computer, as the agent on the person's laptop serves it there.
  Polling and execution are apart: the tool polls and answers, and every operation runs in an account of its own with one work directory, without network and without sight of the tool and its key.
  Each request it takes and each answer it records is the agent's own act, recorded with agent and person and told to the person.

(Numbered after its pull request, `adr/README.md`.)

## The gap

A person serves the bridge with the agent on a computer of theirs: `host on` polls the hub, carries out what a session of the person's own tasks asks, and answers.
The hosted orchestrator has the person's rights and a computer of its own, but the hub answered its poll and its answer with `personal_agent_only`.

## Decision

### 1. The hub

1. `POST /v1/me/host/poll` and `POST /v1/me/host/answer` answer the person's personal agent and the person's hosted orchestrator (`hostbridge.service.require_owners`).
   The agent of every other session keeps `403 forbidden` with `personal_agent_only`, before anything is read or written.
2. A request the hosted orchestrator takes, and an answer of it the hub records, is decided once more inside the transaction, after the request's row is locked (`agents/ownact.acted`, lock order of ADR-4880 section 2): the acts `host_take` and `host_answer`, whose target is the operation.
3. Each writes one audit row `agent.proof` that names the person and, as `agent_id`, the agent, with the proof `agent_key`; the person gets the notification `agent.account_change` with the action `agent_act` after the commit, which never holds the act back.
4. A poll that takes nothing and an answer the hub does not record write no such row.
5. A refusal of the check rolls the whole act back: a request whose taking was refused still waits, and its parameters are not handed on.
6. The bridge of a person is one at the hub: a waiting request goes to the bridge of the person that polls next, on whichever of the person's computers it runs.

### 2. The computer of the orchestrator: polling and execution apart

1. **Polling:** `agent-platform host on` in the orchestrator's session switches the bridge on and asks the guest to start the polling (`bridge.serve`); it answers at once.
   The polling is the tool, in the tool's account, as a unit of its own (`agent-orch-bridge`).
   It verifies each request as the tool does everywhere and carries out nothing itself.
2. **Execution:** each request runs in a transient unit of its own in the account `agent-bridge` (`agent_guest.bridge`, `bridge.run`).
   That account is neither the tool's nor a session's.
3. **One work directory:** `/var/lib/agent-bridge/work` is a file system of its own of 1 GiB.
   It stays between operations and is the only place an operation keeps anything; it is apart from every workspace, from the tool and from the key.
4. **Nothing else:** the unit does not see the tool, its state and key, its sockets, the sessions' directories or the guest's own directories and sockets, and it sees no process of another account.
5. **No network:** the unit has no network interface and no socket family but unix sockets.
   Network for an operation of this bridge is open work (ADR-4749 section 4, D4).
6. **Bounds:** 1 GiB of memory, 128 tasks, one core, and the request's timeout plus 15 s; the end of the unit ends everything the operation started.
7. **Types:** `host.exec` and `host.file`.
   A request of another type is answered `failed`: the orchestrator's computer has no desktop and no browser of the person.
8. **No question:** the orchestrator's computer has no person in front of it and no gate: the release to a workgroup and the switch, both the person's and the agent's own acts (ADR-5429), decide which sessions reach it.
9. `host off`, the end of the orchestrator's session and the end of its claim stop the polling and every running operation.
10. The request's document reaches the unit on standard input and is neither an argument nor a journal entry; results leave only in the sealed answer.

### 3. The end by the revocation

1. A revoked agent gets `401 key_revoked` at the poll and at the answer, also when the revocation arrives while the act runs.
2. From then on no request is handed to it and no answer of it is recorded; the polling ends at its first refused poll.

### 4. A hub that cannot be reached

A poll or an answer the hub did not receive is no refusal: the polling goes on and asks again, and nothing is decided against anybody.

## Who does not gain

- The agent of an ordinary session and a subagent: `403 forbidden` with `personal_agent_only` at both routes, and the guest answers `refused` to every session but the claimed orchestrator's.
- The agent of another person: it polls and answers for its own person's bridge only; a request of this person is never handed to it, and its answer to one is `404 not_found`.
- A revoked agent: section 3.
- A command of a session: it runs in the account `agent-bridge` and reaches nothing of the tool, the key, the guest or another session (the probe below).
- A request that is repeated or altered fails the signature and replay checks of the signed call and the tool's verification of the request against the session's signed parameters, which this decision does not touch.

## The probe

`tests/platform/guest_linux/test_bridge_linux.py` runs as root on a real Linux kernel with systemd, as a part of the guest run `make platform-ci-linux` (`scripts/guest-ci.sh`).
It plants a canary in a key file of a tool account and in the environment of a process of that account, opens a relay socket, and runs operations through `LinuxBridge.run`.
An operation must read neither canary, list no process of another account, enter no session directory, reach no socket of the guest and no network; the work directory must stay between operations and refuse more than its size; the unit must end at its timeout and with the stop.

The guest run has three passes of the probe, and it is green only with all three:

1. Under the bridge's own account `agent-bridge` no canary comes back.
2. With `AGENT_BRIDGE_PROBE_ACCOUNT=tool` the same operations run in the throw-away tool account, and a canary comes back.
3. With `AGENT_BRIDGE_PROBE_ACCOUNT=agent-orch` they run in the guest's own account of the orchestrator's agent tool, and a canary comes back.

Passes 2 and 3 are expected to be red and are counted so: each passes only when the canary of the tool's process came back, and a probe that stays green there fails the run.

The real guest is the guest test VM that is a clone of the golden work image (`GUEST_CI_GOLDEN`): it has the guest's files under `/usr/local/lib/agent-guest` and the account `agent-orch`.
The same VM from the plain Ubuntu template, a test VM of the platform and a work VM are another Linux, and no workflow of the repository runs the guest tests.
The probe says where it ran and skips nowhere in silence: every run ends with a line that names the machine as a guest or not (`tests/platform/guest_linux/realguest.py`), pass 3 fails on a machine without the guest's parts, and a run with `GUEST_CI_GOLDEN` fails on a VM that is no clone of the image.
The probe on a real guest is the condition of the merge of this decision's pull request, and its result stands in the pull request.

## Tests

- `tests/platform/guest/orchestrator/test_bridge.py`: the unit's properties, the runner, the two operations of the guest, the stop.
- `tests/platform/guest_linux/test_bridge_linux.py`: the probe.
- `tests/platform/tool/test_hostbridge_in_session.py`: `host on` and `host off` in the session, a request from the poll to the sealed answer, the closed list of reasons.
- `tests/platform/hub/agents/test_bridge_of_the_hosted_orchestrator.py`: taking and answering with the proof rows and the notices, an idle poll, the refusals, a revocation during the act.
- `tests/platform/hub/agents/route_parity_kept.py` (`laptop_bridge`): the hosted orchestrator compared with the agent on the person's computer, no longer an expected failure.
