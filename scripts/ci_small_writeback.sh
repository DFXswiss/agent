#!/usr/bin/env bash
# Hosted test runners write out what was written to files early and in small amounts.
#
# Linux keeps written data in memory and writes it out in bursts. A burst fills the queue of the runner's one disk with
# about 32 MB, which takes it over 100 ms, and a COMMIT of the test database waits behind it: up to 140 ms on a runner
# without any test, up to 252 ms beside the databases the hub tests make. With 4 MiB as the amount that starts the
# writing, no COMMIT of 10,618 took over 29.8 ms; without it 14 of 10,444 took over 100 ms (runs 52130668645 and
# 52143002585, 2026-12-27).
#
# Nothing the database promises changes: fsync, synchronous_commit and every other setting stay as they are, and data
# reaches the disk earlier than before, never later.
set -euo pipefail
sudo sysctl -w vm.dirty_background_bytes=4194304
