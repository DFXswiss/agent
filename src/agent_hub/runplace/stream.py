"""The stream of a placed run between its two devices (ADR-1776 section 4; rule E-67, rule E-92, ADR-631 option 3).

The hub only streams in flight: it never retains, buffers or queues a copy of a workspace - not in a table, a file, a
log or its memory beyond the one record it is handing on. The two ends are WebSockets of the run's two devices, paired
by `agent_hub.vnc.relay.Tunnels`, the hub's tunnel of VNC and terminal sessions (ADR-106, ADR-544): it holds one end
until the other one joined (at most `PAIR_SECONDS`), then copies each binary record of one end to the other unchanged,
awaiting the send of each record before it reads the next one - so the sender's speed follows the receiver's, and
nothing piles up at the hub. A record is at most `RECORD_MAX` bytes (one sealed part of
`agent_runner.runplace.seal`); a record that breaks the form ends the stream.

Two phases of each attempt, each its own pair (`pair_id`):

- `workspace`: the source (the session's device) sends the signed, sealed order and then every sealed part of the
  exported workspace, in order; the target (the device the run is placed on) checks and opens them
  (`agent_runner.runplace.seal.Assembler`). A stream that breaks before the target holds the whole workspace is begun
  again from the order: nothing ran, the command starts only after the hub recorded the start once
  (`agent_hub.runplace.store.report`, `started`).
- `result`: the target sends the signed result sealed to the source's device key; the source checks, opens and takes
  it. The target keeps its own sealed copy until the source took it (`agent_runner.runplace.target`), so a broken
  stream is paired again; the hub keeps nothing.

Every record is ciphertext the hub cannot open; the hub learns only the pairing, the time and the byte count (the audit
rows `run_stream.connect` and `run_stream.close` with `{phase}` and `{reason, seconds, bytes}`).

The same path serves every placement, also one whose target is the session's own device: one device or two makes no
difference (rule E-92).
"""

from __future__ import annotations

import uuid
from uuid import UUID

from agent_hub.vnc import relay

PHASES = ("workspace", "result")
SOURCE, TARGET = relay.CLIENT, relay.DEVICE
"""The source takes the tunnel's first side and the target the second; `Tunnels` knows them by those names."""
PART_CT_BYTES = 12 + 1024 * 1024 + 16
"""The largest sealed part (`agent_runner.runplace.seal.PART_CT_BYTES`)."""
RECORD_MAX = 8 + PART_CT_BYTES
"""The largest record: one sealed part and the frame header of `agent_runner.runplace.stream` (5 bytes), with room."""
PAIR_SECONDS = 60.0
"""How long one end waits for the other (the source polls the attempt's state every few seconds and joins at once)."""
STREAM_SECONDS = 3600.0
"""The longest one stream stays open (a workspace of the largest size at a modest rate; a broken stream is begun
again, nothing ran)."""
_NAMESPACE = UUID("0193b6a1-7e00-7000-8000-000000001776")


def pair_id(placement: UUID, phase: str) -> UUID:
    """The tunnel key of one phase of one attempt."""
    if phase not in PHASES:
        raise ValueError("phase_invalid")
    return uuid.uuid5(_NAMESPACE, f"{placement}:{phase}")


TUNNELS = relay.Tunnels(pair_seconds=PAIR_SECONDS, record_max=RECORD_MAX)
"""The hub process's tunnels of placed runs (apart from the VNC and terminal tunnels)."""
