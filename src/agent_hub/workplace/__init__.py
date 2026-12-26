"""Work VMs placed on any eligible device (ML-18 of docs/platform/runner-host-inventory.md, second part; ADR-1774 V1, V3
and V4, ADR-2020 D-2020-13): the placements in `hub.work_placement` (`store`), their routes (`routes`), the orders of
the target's desired state (`device_state`), the check of an end of a placement's calls stream (`stream`) and the job
that ends what a switched-off hub left behind (`jobs`). The switch `work_vm_anywhere` gates new placements and the calls
stream; the routes and the orders serve every placement that exists, so one made while it was on is settled after it
went off."""
