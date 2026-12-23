"""The guest link's bodies as the hub checks them (ML-06, first part; contracts/changes/ML-06.md).

The schemas `contracts/api/device-guest-links-*.json`, `guest-enroll.*.json` and `guest-health.*.json` are the source.
These models refuse every field and form the schemas refuse (`extra="forbid"`, strict types, the same bounds), so a
body the hub stores never leaves the contract (`tests/platform/hub/guestlink/test_guestlink.py` checks the models
against the schemas' fixtures).

- A device names a work VM by its ID (`wvm-<8 hex>`) and its kind; only `work` exists in this part.
- The guest names its new Ed25519 public key (32 bytes, b64u) and proves that it holds it with a signature over the
  code and the key (`store.enroll_text`).
- A health report carries what the device's poll asked today, measured inside the VM: whether the job helper answers
  (`helper_ok`), how many of its jobs run and the VM's uptime; never a log, a command or any other content of the VM
  (rule E-67). It is signed with the guest's key over the text of `store.health_text` and numbered by `seq`.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SCHEMA_ENROLL = "guest-enroll/v1"
SCHEMA_HEALTH = "guest-health/v1"
VM_KINDS = ("work",)
"""The kinds of VM a link exists for in this part: the work VM (ML-06 part 1); the others follow by part."""
JOBS_MAX = 50
"""Jobs of the job helper one report counts at most: its `list` answers the last 50 (13-work-vm.md section 5)."""

VmId = Annotated[str, StringConstraints(pattern=r"^wvm-[0-9a-f]{8}$")]
Uuid7 = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
Time = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
    ),
]
Key32 = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")]
"""b64u of 32 bytes: an Ed25519 public key or an enrollment code."""
Signature = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{85}[AQgw]$")]
"""b64u of the 64 bytes of an Ed25519 signature."""

STRICT = ConfigDict(extra="forbid", strict=True, frozen=True)


class LinkRequest(BaseModel):
    """`POST /v1/device/guest-links`: the device asks for the link of a work VM it started."""

    model_config = STRICT
    vm_kind: Literal["work"]
    vm_id: VmId


class EndRequest(BaseModel):
    """`POST /v1/device/guest-links/end`: the device deleted a work VM; its links end with it (D-2020-9)."""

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
