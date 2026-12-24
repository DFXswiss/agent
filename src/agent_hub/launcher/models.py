"""The launcher's contract as the hub checks it (ADR-2020 sections 3 and 4, contracts/changes/ML-03.md).

The schema `contracts/launcher/objects.json` is the source: `order` (what the hub hands out, signed), `result` (the body
of `POST /v1/device/launcher/orders/{id}/result`) and `report` (the body of `POST /v1/device/launcher/report`). These
models refuse every field and form the schema refuses (`extra="forbid"`, strict types, the same bounds), and also a
report that names an instance, disk, image or running order twice, which the schema states in words only; so an order
the hub queues and a body it stores never leave the contract (`tests/platform/hub/launcher/test_contract.py` checks the
models against the schema's fixtures).

- An order names only the hub's identifiers: the VM by the hub's ID (`vm-<8 hex>`), the image by its SHA-256 and size
  and the address the launcher fetches it from (`StartImage`, ML-05), a size of the class table (cores, memory, disk,
  E-84) and the one network of the installation (`platform`, O-2020-2 decides its mechanism, L8). The boot data of a
  start pass through unread (D-2020-9).
- A result is `done`, or `failed` with one fault of `FAULTS` and the bounded tail of `limactl`'s error.
- A report carries what section 3 point 4 names and the launcher measures by system calls only: the instances with the
  state Lima writes, the images it holds, the capacity with the disk terms of D-2020-15, its health with the counters of
  section 6, the orders it is carrying out, and the evidence snapshot of D-2020-17 when its watchdog took one.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SCHEMA_ORDER = "launcher-order/v1"
SCHEMA_REPORT = "launcher-report/v1"
KINDS = ("start", "stop", "delete")
FAULTS = (
    "deadline",
    "signature",
    "schema",
    "order_unknown",
    "order_expired",
    "budget",
    "image_fetch",
    "image_digest",
    "exists",
    "not_found",
    "disk",
    "limactl",
)
"""The closed faults of a failed order (ADR-2020 sections 3, 4 and 6): `deadline` a call ran into its time limit (L4),
`signature` and `schema` an order the launcher refused before it acted (section 4), `order_unknown` an order of another
kind (section 3), `order_expired` an order fetched after its `expires_at`, `budget` the bound of process starts (L2),
`image_fetch` and `image_digest` the image could not be fetched or its SHA-256 differs (D-2020-8), `exists` a start of a
VM that exists, `not_found` a stop or delete of a VM or image the launcher does not hold, `disk` no room on the VM
volume, `limactl` any other failure of `limactl` (its tail says which)."""
TAIL_MAX = 2048
"""The bounded tail of `limactl`'s error in a result (section 4): characters."""
BOOT_MAX = 16384
"""The boot data of a start, which reach the VM unchanged as the order's b64u text in the file
`/var/lib/agent/boot.b64u` (D-2020-9 as amended on 2026-12-23): bytes."""
INSTANCES_MAX = 64
"""Instances in one report: the VMs of the largest class table with room to spare (E-84)."""
IMAGES_MAX = 16
"""Images in one report: the golden and work images of the releases a device keeps (D-2020-8)."""
RUNNING_MAX = 4
"""Orders a launcher carries out at a time: its bound of concurrent `limactl` calls (L2)."""
EVIDENCE_PROCESSES_MAX = 200
"""Processes in one evidence snapshot, the largest first, the rest counted (D-2020-17)."""
EVIDENCE_GROUPS_MAX = 32
"""Groups per user and per parent in one evidence snapshot, the largest first (D-2020-17)."""
ADDRESS_MAX = 2048
"""The one bound of an image's address in characters (ML-05), `https://` included: `ADDRESS_PATTERN` is the form of
`$defs/start_image/address` (`StartImage`) and of the addresses and channels of `GET /v1/device/images` and
`GET /v1/platform/images` (`agent_hub.images.store`, which reads both from here)."""
ADDRESS_CHARS = r"A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-"
"""The characters of an address (the class of `ADDRESS_PATTERN`): those RFC 3986 lets a URI carry unescaped - the
unreserved ones, the delimiters and `%` of a percent-encoding - and no other printable ASCII (not the quotation mark,
the backslash, `<`, `>`, `^`, the backquote, `{`, `|` or `}`). Each is one byte of UTF-8 and is written unescaped in
JSON, where the quotation mark and the backslash would take two, so an address of `ADDRESS_MAX` characters takes
exactly `ADDRESS_MAX` bytes in a stored order: a start order's parameters (`hub.launcher_order.spec`, at most 4,096
bytes as text, migration `20261222201830_launcher_orders`) hold its 2,048 bytes beside the fixed rest of the largest
start order, under 300 bytes, so the stored bound holds by construction (the largest start order is queued by
`orders.enqueue` in `tests/platform/hub/launcher/test_launcher.py`)."""
ADDRESS_PATTERN = rf"^https://[{ADDRESS_CHARS}]{{1,{ADDRESS_MAX - len('https://')}}}$"

Uuid7 = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
VmId = Annotated[str, StringConstraints(pattern=r"^vm-[0-9a-f]{8}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Time = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
    ),
]
B64u = Annotated[
    str,
    StringConstraints(
        pattern=r"^(?:[A-Za-z0-9_-]{4})*(?:[A-Za-z0-9_-][AQgw]|[A-Za-z0-9_-]{2}[AEIMQUYcgkosw048])?$",
        min_length=2,
        max_length=21846,
    ),
]
"""b64u of 1 to `BOOT_MAX` bytes (21,846 characters encode 16,384 bytes)."""
Version = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")]
Fault = Literal[
    "deadline",
    "signature",
    "schema",
    "order_unknown",
    "order_expired",
    "budget",
    "image_fetch",
    "image_digest",
    "exists",
    "not_found",
    "disk",
    "limactl",
]
Cpus = Literal[1, 2, 4, 8, 12, 16]
"""A size of a class table in cores (`common.json#/$defs/vm_cpus`, E-84)."""
Mib = Annotated[int, Field(ge=0, le=16_777_216)]
"""MiB, up to 16 TiB: a memory or disk figure of one device."""
Count = Annotated[int, Field(ge=0, le=1_000_000)]
Pct = Annotated[int, Field(ge=0, le=100)]

STRICT = ConfigDict(extra="forbid", strict=True, frozen=True)


class Image(BaseModel):
    """An image by its digest and size (D-2020-8)."""

    model_config = STRICT
    sha256: Sha256
    size_bytes: Annotated[int, Field(ge=1, le=1_099_511_627_776)]


class StartImage(BaseModel):
    """The image of a start order (`contracts/launcher/objects.json#/$defs/start_image`): its digest and size and the
    address the launcher fetches it from (ADR-2020 section 3 point 1, ML-05: `agent_hub.images.store.start_image`; the
    order's signature covers it). Only a start order names an address; a report's image is `Image`."""

    model_config = STRICT
    sha256: Sha256
    size_bytes: Annotated[int, Field(ge=1, le=1_099_511_627_776)]
    address: Annotated[str, Field(pattern=ADDRESS_PATTERN)] | None = None

    @model_validator(mode="after")
    def _absent_not_null(self) -> StartImage:
        """`address` is left out or a string (the contract): an explicit null is refused, never dropped."""
        if "address" in self.model_fields_set and self.address is None:
            raise ValueError("the address of a start order's image is left out, never null")
        return self


class StartParams(BaseModel):
    """`start`: create the VM from the image with exactly these values and start it (section 3 point 1)."""

    model_config = STRICT
    vm_id: VmId
    image: StartImage
    cpus: Cpus
    memory_mib: Annotated[int, Field(ge=1024, le=1_048_576)]
    disk_gib: Annotated[int, Field(ge=1, le=4096)]
    network: Literal["platform"]
    boot: B64u
    reserve_gib: Annotated[int, Field(ge=1, le=4096)]
    """The room in GiB that stays free on the VM volume after the image's fetch; the hub names it
    (`orders.RESERVE_GIB`), a producer of orders never does (`orders.checked_params`)."""


class StopParams(BaseModel):
    """`stop`: stop the VM and keep its disk (section 3 point 2)."""

    model_config = STRICT
    vm_id: VmId


class DeleteParams(BaseModel):
    """`delete`: delete the VM or the image with its files (section 3 point 3); exactly one of the two."""

    model_config = STRICT
    vm_id: VmId | None = None
    image_sha256: Sha256 | None = None

    @model_validator(mode="after")
    def _one_target(self) -> DeleteParams:
        if (self.vm_id is None) == (self.image_sha256 is None):
            raise ValueError("a delete names exactly one of vm_id and image_sha256")
        return self


PARAMS: dict[str, type[BaseModel]] = {"start": StartParams, "stop": StopParams, "delete": DeleteParams}


class ResultRequest(BaseModel):
    """Body of `POST /v1/device/launcher/orders/{id}/result` (`contracts/launcher/objects.json#/$defs/result`): `done`,
    or `failed` with its fault and, where `limactl` wrote one, the bounded tail of its error."""

    model_config = STRICT
    schema_: Literal["launcher-result/v1"] = Field(alias="schema")
    outcome: Literal["done", "failed"]
    fault: Fault | None
    tail: Annotated[str, StringConstraints(min_length=1, max_length=TAIL_MAX)] | None

    @model_validator(mode="after")
    def _fault_with_failed(self) -> ResultRequest:
        if (self.fault is not None) != (self.outcome == "failed"):
            raise ValueError("fault is given with the outcome failed and with no other")
        if self.tail is not None and self.outcome != "failed":
            raise ValueError("tail is given only with the outcome failed")
        return self


class Instance(BaseModel):
    """One VM the launcher holds, by the hub's ID, with the state Lima writes (section 3 point 4)."""

    model_config = STRICT
    vm_id: VmId
    state: Literal["Running", "Stopped", "Broken"]


class VmDisk(BaseModel):
    """The allocated blocks of one VM's disk (`fstatat`, section 3)."""

    model_config = STRICT
    vm_id: VmId
    allocated_mib: Mib


class Capacity(BaseModel):
    """The capacity of the device as the launcher measures it (section 3 point 4; the disk terms of D-2020-15)."""

    model_config = STRICT
    cpu_cores: Annotated[int, Field(ge=1, le=1024)]
    memory_mib: Mib
    cpu_use_pct: Pct
    memory_use_pct: Pct
    load_milli: Annotated[int, Field(ge=0, le=10_000_000)]
    disk_container_size_mib: Mib
    disk_container_free_mib: Mib
    disk_container_growth_mib: Mib
    vm_disks: Annotated[list[VmDisk], Field(max_length=INSTANCES_MAX)]


class Health(BaseModel):
    """The launcher's own health and the counters of its limits (section 3 point 4, section 6)."""

    model_config = STRICT
    rss_mib: Mib
    threads: Count
    open_files: Count
    processes: Count
    spawns_running: Annotated[int, Field(ge=0, le=RUNNING_MAX)]
    spawns_last_minute: Count
    spawn_refusals: Count
    deadlines: Count
    watchdog_snapshots: Count


class EvidenceProcess(BaseModel):
    """One process of the evidence snapshot: numbers only, no name is resolved (L1, D-2020-17)."""

    model_config = STRICT
    pid: Annotated[int, Field(ge=0, le=99_999_999)]
    ppid: Annotated[int, Field(ge=0, le=99_999_999)]
    uid: Annotated[int, Field(ge=0, le=4_294_967_295)]
    euid: Annotated[int, Field(ge=0, le=4_294_967_295)]
    started_at: Time
    command: Annotated[str, StringConstraints(pattern=r"^[ -~]{1,16}$")]


class EvidenceGroup(BaseModel):
    """The count of living processes of one numeric user or one parent (D-2020-17)."""

    model_config = STRICT
    id: Annotated[int, Field(ge=0, le=4_294_967_295)]
    count: Count


class Evidence(BaseModel):
    """The watchdog's snapshot of a stall (D-2020-17): bounded, the largest entries first, the rest counted."""

    model_config = STRICT
    taken_at: Time
    trigger: Literal["watchdog", "deadline"]
    process_count: Count
    omitted: Count
    processes: Annotated[list[EvidenceProcess], Field(max_length=EVIDENCE_PROCESSES_MAX)]
    per_user: Annotated[list[EvidenceGroup], Field(max_length=EVIDENCE_GROUPS_MAX)]
    per_parent: Annotated[list[EvidenceGroup], Field(max_length=EVIDENCE_GROUPS_MAX)]
    files_open: Count
    files_ceiling: Count
    procs_ceiling: Count
    procs_ceiling_per_uid: Count


class ReportRequest(BaseModel):
    """Body of `POST /v1/device/launcher/report` (section 3 point 4): the schema
    `contracts/launcher/objects.json#/$defs/report`."""

    model_config = STRICT
    schema_: Literal["launcher-report/v1"] = Field(alias="schema")
    version: Version
    uptime_s: Annotated[int, Field(ge=0, le=9_007_199_254_740_991)]
    measured_at: Time
    instances: Annotated[list[Instance], Field(max_length=INSTANCES_MAX)]
    images: Annotated[list[Image], Field(max_length=IMAGES_MAX)]
    capacity: Capacity
    health: Health
    running: Annotated[list[Uuid7], Field(max_length=RUNNING_MAX)]
    evidence: Evidence | None

    @model_validator(mode="after")
    def _each_once(self) -> ReportRequest:
        named = (
            [instance.vm_id for instance in self.instances],
            [disk.vm_id for disk in self.capacity.vm_disks],
            [image.sha256 for image in self.images],
            self.running,
        )
        if any(len(set(values)) != len(values) for values in named):
            raise ValueError("a report names each instance, disk, image and running order once")
        return self
