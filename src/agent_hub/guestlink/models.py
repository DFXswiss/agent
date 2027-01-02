"""The guest link's bodies as the hub checks them (ML-06, first part; contracts/changes/ML-06.md).

The schemas `contracts/api/device-guest-links-*.json`, `guest-enroll.*.json` and `guest-health.*.json` are the source.
These models refuse every field and form the schemas refuse (`extra="forbid"`, strict types, the same bounds), so a
body the hub stores never leaves the contract (`tests/platform/hub/guestlink/test_guestlink.py` checks the models
against the schemas' fixtures).

- A device names a VM by its ID and its kind: a work VM (`wvm-<8 hex>`, kind `work`, the first part) or a session VM
  (`vm-<8 hex>`, kind `session`, the second part); the ID's form must fit the kind.
- The guest names its new Ed25519 public key (32 bytes, b64u) and proves that it holds it with a signature over the
  code and the key (`store.enroll_text`).
- A health report carries what the device's poll asked today, measured inside the VM: whether the job helper answers
  (`helper_ok`), how many of its jobs run and the VM's uptime; never a log, a command or any other content of the VM
  (rule E-67). It is signed with the guest's key over the text of `store.health_text` and numbered by `seq`. A session
  VM has no job helper: its guest names in `helper_ok` whether its control process is healthy and in `jobs_running` 0.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent_hub.launcher.models import Time, Uuid7

SCHEMA_ENROLL = "guest-enroll/v1"
SCHEMA_HEALTH = "guest-health/v1"
VM_KINDS = ("work", "session")
"""The kinds of VM a link exists for: the work VM (ML-06 part 1) and the session VM (part 2)."""
VmKind = Literal["work", "session"]
ID_PREFIX = {"work": "wvm-", "session": "vm-"}
"""The form of a VM's ID by its kind: `common.json#/$defs/workvm_id` and `#/$defs/vm_id`."""
JOBS_MAX = 50
"""Jobs of the job helper one report counts at most: its `list` names 50 at most, the running ones first
(13-work-vm.md section 5)."""

VmId = Annotated[str, StringConstraints(pattern=r"^w?vm-[0-9a-f]{8}$")]
"""A work VM's ID (`common.json#/$defs/workvm_id`) or a session VM's (`#/$defs/vm_id`); `Uuid7` and `Time` are the
launcher's identical field types."""


def kind_of(vm_id: str) -> VmKind:
    """The kind of VM an ID of `VmId` names."""
    return "work" if vm_id.startswith(ID_PREFIX["work"]) else "session"


Key32 = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")]
"""b64u of 32 bytes: an Ed25519 public key or an enrollment code."""
Signature = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{85}[AQgw]$")]
"""b64u of the 64 bytes of an Ed25519 signature."""

STRICT = ConfigDict(extra="forbid", strict=True, frozen=True)


class LinkRequest(BaseModel):
    """`POST /v1/device/guest-links`: the device asks for the link of a work VM or a session VM it runs; the ID's form
    fits the kind (`request_invalid` otherwise, as the schema's `oneOf`)."""

    model_config = STRICT
    vm_kind: VmKind
    vm_id: VmId

    @model_validator(mode="after")
    def _kind_fits(self) -> Self:
        if kind_of(self.vm_id) != self.vm_kind:
            raise ValueError("vm_id does not fit vm_kind")
        return self


class EndRequest(BaseModel):
    """`POST /v1/device/guest-links/end`: the device deleted a work VM or a session VM; its links end with it
    (D-2020-9)."""

    model_config = STRICT
    vm_id: VmId


class EnrollRequest(BaseModel):
    """`POST /v1/guest/enroll`: the guest signs in once with its code and its own new key."""

    model_config = STRICT
    schema_: Literal["guest-enroll/v1"] = Field(alias="schema")
    code: Key32
    public_key: Key32
    proof: Signature


class HealthRequest(BaseModel):
    """`POST /v1/guest/health`: the guest's signed health report."""

    model_config = STRICT
    schema_: Literal["guest-health/v1"] = Field(alias="schema")
    link: Uuid7
    seq: Annotated[int, Field(ge=1, le=9_007_199_254_740_991)]
    sent_at: Time
    uptime_s: Annotated[int, Field(ge=0, le=31_622_400_000)]
    helper_ok: bool
    jobs_running: Annotated[int, Field(ge=0, le=JOBS_MAX)]
    sig: Signature
