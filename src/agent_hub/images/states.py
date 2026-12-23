"""The states of a build of an image of the VMs that runs on its device (ADR-2020 D-2020-8, ML-05; `hub.vm_image_build`,
migration `20261223114500_vm_images`), defined once for the images store (`agent_hub.images.store`), the scheduler's
occupancy (`agent_hub.scheduler.occupancy.IMAGE_BUILDS`) and the disk reservations (`agent_hub.scheduler.diskroom`).

It imports nothing, so the scheduler, which the images store imports, reads them without an import cycle.
"""

from __future__ import annotations

PLACED, STARTED, BUILT = "placed", "started", "built"
LIVE = (PLACED, STARTED, BUILT)
"""A build that runs on its device and is kept by its executor: placed, started or built, not ended."""
LIVE_SQL = ", ".join(f"'{state}'" for state in LIVE)
"""`LIVE` as the SQL list of the statements and of the predicates of the partial indexes of the migration."""
