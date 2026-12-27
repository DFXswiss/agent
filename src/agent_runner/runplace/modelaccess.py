"""The model access of a placed run on its target (ADR-2970; 13-work-vm.md section 12).

A run whose order names `model` gets a grant of the central model relay of its own. After the workspace came and before
the hub is asked for the start (`agent_runner.runplace.target`), the target

1. checks that the VM's helper knows the model access (`jobs.RELAY_HELPER`) and has the VM make a key (`relaykey`);
2. reports `alive` with that key (`run_key`) every `POLL_SECONDS`, which also keeps the attempt's lease, until the
   answer carries the grant an executor sealed to it, at most `WAIT_SECONDS`;
3. hands the ciphertext to the helper with the job (`Access.spec`). This device cannot open it: only the VM holds the
   key.

Without a grant the run ends `error` before its command starts, with the sentence that says what is missing (`obtain`
returns it): another device would meet the same relay, so the hub places the run nowhere else.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.workvm import jobs

POLL_SECONDS = 3.0
WAIT_SECONDS = 90.0
"""How long a run waits for its grant, also while no relay is online: one may come back within a restart."""
SHELL_SECONDS = 15.0
_ENDS = "The command of the test run did not start: "
OLD_HELPER = _ENDS + "the work image of its device is too old to give a run model access."
NO_KEY = _ENDS + "its VM could not make the key its model access is sealed to."
UNSERVED = _ENDS + "it asked for model access, and no executor that serves the central model relay is online."
WAITING = _ENDS + "it asked for model access, and the central model relay issued no grant in time."
ENDED = _ENDS + "the hub no longer keeps its attempt."


@dataclass(frozen=True, repr=False)
class Access:
    """The sealed grant of a run; ciphertext to this device."""

    placement_id: str
    grant_id: str
    sealed: str

    def spec(self) -> dict[str, str]:
        """The `relay` of the job's spec (`jobs.start_input`)."""
        return {"placement_id": self.placement_id, "grant_id": self.grant_id, "sealed": self.sealed}

    def __repr__(self) -> str:
        return f"Access(placement_id={self.placement_id!r}, grant_id={self.grant_id!r})"


async def _key(shell: jobs.Shell) -> tuple[str, bool]:
    """The VM's public key and True, or the sentence of what is missing and False."""
    try:
        version = jobs.helper_version(await shell(jobs.version_argv(), stdin=None, timeout=SHELL_SECONDS, limit=64))
        if version is None or version < jobs.RELAY_HELPER:
            return OLD_HELPER, False
        key = jobs.relay_key(await shell(jobs.relay_key_argv(), stdin=None, timeout=SHELL_SECONDS, limit=64))
    except jobs.WorkVmError:
        return NO_KEY, False
    return (NO_KEY, False) if key is None else (key, True)


async def obtain(
    placement: str,
    shell: jobs.Shell,
    report: Callable[[str], Awaitable[Mapping[str, Any]]],
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
) -> Access | str:
    """The run's sealed grant, or the sentence the run ends with (module docstring). `report(run_key)` is the report
    `alive` with the key and the hub's answer to it."""
    key, made = await _key(shell)
    if not made:
        return key
    deadline = clock() + WAIT_SECONDS
    while True:
        answer = await report(key)
        found = answer.get("relay")
        relay: Mapping[str, Any] = found if isinstance(found, Mapping) else {}
        if relay.get("state") == "granted":
            return Access(placement, str(relay["grant_id"]), str(relay["sealed"]))
        if answer.get("state") not in ("accepted", "unknown"):
            return ENDED
        if clock() >= deadline:
            return UNSERVED if relay.get("state") == "unserved" else WAITING
        await sleep(POLL_SECONDS)
