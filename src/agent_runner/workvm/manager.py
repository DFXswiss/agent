"""Work VMs of this runner (docs/platform/spec/13-work-vm.md sections 2, 3, 7; ADR-059).

`WorkVms` owns every work VM of the device:

- **request** (`workvm.request` executor): the live VM of the scope is returned (`created:false`, started again when it
  was stopped); otherwise the formal limits are checked (size cap, per task / organization / owner), the request waits
  FIFO for a free slot and RAM (at most `decisions.queue.workvm_s`, then `timeout`, retryable, with the device's name,
  its place and an estimate; the place belongs to the task or session and is kept for the next request, `Place`), and a
  new VM is
  cloned from the slot's base of the ready work image and started (`.cpus`, `.memory`, `.disk`, `.ssh.localPort` = the
  slot's pinned port, `.dns` = Cloudflare's public resolvers, reached through the tunnel). The base has the smallest
  disk of the device class's table (`service.base_template`), so the clone grows it to the disk of its cores; a base
  of an older, larger disk is replaced once no clone from it is in flight, and until then the clone keeps the larger
  base disk (`_clone_disk`): Lima grows the disk of a clone but never shrinks it. It is ready when the job helper
  answers. A new VM keeps the person whose turn requested it (`triggered_by`, ADR-083 section 2): the operation's
  acting user, or for a VM obtained implicitly by a tool call the session's acting user at that moment
  (`credentials.acting.stamp`).
- **size: cores** (`agent_runner.vm_size`, rule E-84, ADR-1085): a work VM has N cores, a size of the device class's
  table (1, 2, 4, 8, 12 on M6; 1, 2, 4, 8, 16 on M5), with RAM and disk from that row (`Settings.sizes`, keyed by
  cores); a request names N (`cpus` of `workvm.request` and of the calls `workvm_exec` / `workvm_browse` that must
  obtain a VM) or a resource declaration names it. A size name and cores that are no such size are `vm_size_invalid`
  at once (a tool call answers `params_invalid` with the same sentence, `TOOL_SIZE_ERROR`). A request or start that
  names no size gets the default the hub names in the device state (`default_cpus`, 1 core, `Deps.default_cpus`;
  KONZEPT E-84 point 2, owner decision of 2026-12-15), for every guest; that default never replaces a VM the scope has,
  and without the hub's value the start fails visibly (`vm_size.DEFAULT_MISSING`). Pool entries have
  `POOL_CPUS`, the work VM of a login the hub's default like a session's; a new row names no size name (stored rows
  keep theirs).
- **size from the script** (ADR-390, `resources`): `workvm_exec` reads the resource declaration of the script its
  command runs (the files through the guest's export of listed paths) before it chooses or obtains the VM, and the
  implicit start, `workvm.request` with `command` and the size check of an existing VM use the larger of the declared
  and the requested cores. A running or stopped VM of the scope that has fewer cores is replaced (deleted
  with the reason `resized`) unless a call or a job is in progress in it (then the tool error `unavailable`, or
  `limit_exceeded` of `workvm.request`: a VM never shrinks and a running job is never ended); an implicit start in
  flight that is smaller is cancelled and started again with more cores. Every exec job names `resources`
  (declared need, cores, reason `declared` / `requested` / `enlarged`, a sentence) in its result, e.g. "No resource
  declaration - 4 CPU / 8 GiB." An invalid declaration is `params_invalid` naming the file and line (also
  for cores or RAM that are no package, `vm_size_invalid` of the operations), more cores than the device gives
  `params_invalid` (`limit_exceeded` of the operations) naming its largest work VM. A guest before
  `guest_features.RESOURCES` gets no `resources`.
- **full suite before Review 1** (ADR-655, `full_suite`): a `workvm_exec` of `agent a38 run` or `agent a38 job` is the
  tool error `params_invalid` with `full_suite.HELD` (or `NO_HEAD`) before any VM is used or started, while no
  defect-free Review 1 comment of the head the task fetched with `github.bundle` was posted through the platform; while
  the review records decide, while the hub counts no defect-free Review 1 record of that head (`Deps.review_facts`).
- **tests in a test VM** (ADR-1594, `test_rule`): a `workvm_exec` of a command the hub's rule names a test
  (`test_rule` of the device state, `Deps.test_rule`) is the tool error `params_invalid` with `test_rule.MESSAGE`
  before any VM is used or started, so the development VM is neither started nor enlarged for it: the test runs in a
  fresh test VM of `test.run`, for a public repository as for a private one. Without the hub's rule (null or absent)
  nothing is checked; a rule in another form is the tool error `unavailable` (`decision_missing test_rule`).
- **vault items** (ADR-904 decision 3, stage S1c, `agent_runner.vaultuse.vm`): a `workvm_exec` with `vault` is checked
  formally before any VM is used (`vm.check`); right before its job starts, the VM's helper must place items
  (`jobs.VAULT_HELPER`, else `unavailable` with `OLD_HELPER`), and each item is asked from the hub and opened
  (`vm.place`); a refusal is the tool error of its code (`VAULT_ERRORS`) with the reason and nothing starts. The values
  go to the VM only in the job spec on the helper's stdin; the log names the count (`vault_placed`), never a value.
- **SSH keys** (ADR-904 stage S1d, `agent_runner.vaultuse.ssh`, `agent_runner.workvm.sshagent`): a `workvm_exec` with
  `ssh_keys` may not name `SSH_AUTH_SOCK` in `env` or `vault` (`SSH_CLASH`, before any VM is used); right before its
  job starts the VM's helper must relay an agent socket (`jobs.SSH_HELPER`, else `unavailable` with `OLD_SSH_HELPER`),
  each key is asked from the hub and opened on this device, and the relay is ready (`SSH_RELAY` otherwise); a job that
  then does not start ends its forwarding at once (`not_started`). The keys never go to the VM.
- **slots** (ADR-059 addendum 4, 05-runner.md section 3.7): a slot is held only by a VM that is not stopped (and by a
  pool entry). A stopped VM keeps its disk in its slot's Lima home and starts again in that slot when the slot is
  free; a new VM prefers the free slot with the fewest stopped VMs. The queue (`queue`, mirrored in
  `runner.workvm_wait`) is FIFO: a request goes when every request before it is a stopped VM whose own slot another VM
  holds; a slot that becomes free wakes the waiting requests at once (`_wake`), not only at the next poll. The
  accounts only isolate: when every slot is held while the host has room, a ready pool entry or the least recently
  used idle VM gives its slot back at once (`_free_a_slot`, deleted `idle`, ADR-5782) - a request never waits for a
  slot an idle VM holds (owner, 2026-12-03). A VM taken up after a restart keeps its real last use (`_adopt`).
- **release** (`workvm.release` executor) and `delete`: `limactl delete -f`, row `deleted`. A subagent releases only
  its own session VM, and a subagent's release (or a main session's release of its own scope) cancels the start of
  that scope still in flight too. The task VM stays while another session holds it (`_held_by`): a job of another live
  session, a tool call in progress, and - while another live main session of the task exists - a job from before a
  restart, a job list that cannot be read, and any start of the VM in flight, whichever session triggered it
  (`_start_in_flight`: an implicit start and a call waiting for it until the call is counted, an explicit
  `workvm.request` of the VM's scope until it answered, a resume until its caller has the VM). A job that was
  still running when its VM was deleted or stopped keeps why (`lost_jobs`): its `workvm_output` / `workvm_kill` names
  the VM, the reason and the releasing session, and the log has `runner.workvm job_lost`. A stopped VM whose slot
  another VM holds is deleted without the mark `deleting`, which holds the slot (`_mark_deleting`, `_delete_parked`);
  when Lima fails it stays stopped, and its release answers `upstream_error` (`RELEASE_FAILED`) instead of `released`.
- **calls** of the five tools (`journal.py`): the VM is always resolved from the session of the journal that carried
  the call (its own session VM, else the task VM), never from arguments; a stopped VM is started on the way.
- **implicit start in flight**: the start of an implicit VM runs as its own asyncio task, remembered per scope (the
  task, or the session of a subagent: `_vm_of`) in memory only (`starting`); a further `workvm_exec` or
  `workvm_browse` of the scope joins it instead of starting another VM. A call waits for the start at most
  `START_JOIN_SECONDS` (within the guest's budget) and otherwise answers `starting` (`workvm_id`, `started_at`,
  `queue_position`, a sentence) instead of running into the guest's time limit; `workvm_status` reports the start. The
  marker goes when the start ends (success, failure or cancellation); a restart forgets it and deletes what it left.
  A failed or cancelled start is logged (`implicit_start_failed`), its row and instance are torn down, and a
  failure no waiting call saw is answered once to the next call of the scope before a new start; it is forgotten when
  the scope gets a VM through `request`, its session ends or its task closes. A session end or task close first
  cancels a start of its scopes still in flight (it tears down what it left and keeps no failure).
- **start phases**: every start of a VM is measured (queue wait, clone, boot, ready check): log line
  `runner.workvm start_phases` with what held it back last (`held_back`) and the counters of `start_times`
  (`agent_runner.metrics.workvm`). A start that waited longer than `SLOW_QUEUE_SECONDS` raises the alarm
  `runner.alert workvm_start_wait` (log line and audit row, `Deps.slow_start`), except that of a login, which waits by
  design.
- **idle pass**: a VM without a running job, without a call in progress and without a call for
  `decisions.idle.workvm_s` (default 600) is deleted (reason `idle`, ADR-5782): it gives its slot, RAM and disk back,
  and the next call or request gets a new VM. A VM that is stopped goes with the next pass, without a keep time; a VM
  whose deletion failed is deleted again, and own `wvm-` instances without a row (left by a failed deletion) are swept.
  The disk of a placement of the hub goes only by the hub's word, by its age as well (`_kept_for_hub`), and whoever
  deletes it (`_disk_goes`).
- **slot pass** (`slot_pass`, every minute): the rows that hold a slot are compared with the instances Lima lists and
  with the sessions of this device: a VM whose instance is gone, a start nobody finishes, a VM that is no longer
  running and a VM whose sessions all ended give their slot back, so no slot stays held.
- **a move of the task** (ADR-631 sections 3 and 6, `prompts.release`): the release decision reads the task's VMs,
  starts, calls and jobs (`task_vms`, `in_flight`, `waiting`, `booting`, `calls_in`, `jobs_running`) and takes the
  VM locks only when they are free (`vm_lock`), never `slot_lock`; the cut of a turn takes the task's waiting starts
  out of the queue (`withdraw`): an implicit start is cancelled, a request ends `device_short`, and the places go to
  the others. While the gate of the task is closed (`Deps.moves`) its requests take nothing (`_held`), so none is
  granted between the decision and the withdrawal, and a request of a leaving session ends `device_short`. A call
  counts for the bound of a cut only once `_tool` runs it (`sessions.moving.reached`).
- **paused sessions** (KOR-43, ADR-080 section 4): `pause` deletes the session's VM (ADR-5782); a request or call of the
  resumed session gets a new one.
- **run VMs** (scope `run`, `obtain_run_vm`): one fresh VM per `test.run` of `agent_runner.workvm.testrun`.
- **hard lifetime** (ADR-1849, `lifetime`): a VM of scope `run` or `ci` remembers when it was allocated on the host's
  monotonic clock (`allocated_at`: its row inserted with a slot, or a pool entry assigned - after the queue), and
  `run_lifetime` answers the policy the hub names (`Deps.run_lifetime`; `lifetime.PolicyMissing` for a malformed
  value); its owner (`testrun`, `ci.area`) ends it by then and confirms its deletion (`gone`).
- **browser VMs** (scope `browser`): the VM of a session's platform browser (`agent_runner.workvm.browser`).
- **CI VMs** (scope `ci`, `agent_runner.ci.area`): one fresh VM per check of a pull request head, admitted as kind
  `ci` (`can_start` looks whether one would start now); its row names the pull request's task and the session that
  bears its runtime (spec 16 section 18.1).
- **the work VM of a login** (scope `login`, `obtain_login`; ADR-100 section 3, owner decision of 2027-01-02): an
  ordinary work VM - the image, size, slots, network, browser and screen of a session's - as the browser sandbox of one
  subscription login (`agent_runner.login.sandbox`). Only its owner differs: no session, task or organization (`NO_ID`,
  `session_id` = the login request), so no credit check and no bill. It waits in this device's queue and admission like
  every other start, as long as its request leaves time (`Waiter.patience`), also on a connected runner: the hub's
  tickets are for a task's VMs. It serves one login and nothing after it: no session ever gets it, it never goes back to
  the warm pool, and it is deleted with the login (`login_ended`), also with one that ended before it got its VM
  (`_end_unowned`), or by a restart. After its patience it takes no room any more, and its wait is neither an alarm nor
  in the mirror the doctor judges the queue by: it is meant to wait.
- **no log of the work** (ADR-3022): neither a VM (request, start, stop, deletion) nor a job of it is written as an
  event; the hub knows a work VM by its samples (`agent_runner.metrics.workvm`) and by the device's own log lines. The
  complete output of a job stays in its work VM while that VM lives (`workvm_output` with an offset); nothing of it is
  uploaded.
- **memory timeline** (JOB-TIMELINE): every job that ends - also one that is `lost` at teardown - sends the memory
  timeline its job helper sampled in the VM to the hub in the background (`jobmemory.remember`, injected
  `report_memory`); the teardown waits for it (at most `CAPTURE_TIMEOUT`).
- **credit**: on a platform device an exhausted organization gets no new VM (`credit_exhausted`).
- **lease** (ADR-087 section 4): `workvm_exec` and `workvm_browse` (and the implicit VM they start) reach the internet
  without a hub registration; they are refused `unavailable` (`NO_LEASE`) while the runner has not reached the hub for
  longer than the failover time (`Deps.hub_lease`, `sync.lease`). The other tools and running jobs go on.

Availability (`available`): slots configured, a ready work image, and the boundary check (`boundary_ok`, the host
filter; always true in `TEST_MODE` self mode). Lima calls are synchronous and run in threads; one lock per VM
serialises its start, stop and delete. A failed Lima call is logged with its code and Lima's last error line
(`lima="..."`, at most `LIMA_REASON_LIMIT` characters), so the cause is in the runner log (HOT-18).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import posixpath
import re
import secrets
import socket
import tempfile
import time
import unicodedata
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from agent_runner import bulkio, sealfile, vm_size
from agent_runner.admission import (
    CI,
    DISK,
    MEMORY,
    TURN,
    WORK,
    Admission,
    Demand,
    Device,
    Ticket,
    Verdict,
    known_reason,
)
from agent_runner.credentials import acting
from agent_runner.crypto.encoding import format_time
from agent_runner.errors import RunnerError
from agent_runner.failplace import PassAlarm, describe, note
from agent_runner.operations import records as operation_records
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.registry import TEARDOWN
from agent_runner.sessions import moving
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features
from agent_runner.subagents.guest_features import RESOURCES, START_ANSWER, current_guest
from agent_runner.taskwipe import folders
from agent_runner.vaultuse import ssh
from agent_runner.vaultuse import vm as vault_vm
from agent_runner.vm import diskfit
from agent_runner.vm.capacity import vm_footprint_mib
from agent_runner.vm.lima import (
    EXIT_TIMEOUT,
    Asked,
    Instance,
    Lima,
    LimaError,
    ask,
    blocking,
    cut_off,
    end_starts,
    hand_over,
    settled,
)
from agent_runner.vm.pool import warm_pool_fields, warm_pool_state
from agent_runner.workvm import (
    firewall,
    full_suite,
    image,
    jobmemory,
    jobs,
    lifetime,
    records,
    remote,
    resources,
    resultfiles,
    sshagent,
    sync,
    unsaved,
    work_cap,
)
from agent_runner.workvm import test_rule as tests_rule
from agent_runner.workvm.jobs import JobView, Shell, WorkVmError
from agent_runner.workvm.records import Pooled, WorkVm
from agent_runner.workvm.resources import Choice, Need
from agent_runner.workvm.shell import EXIT_REFUSED

if TYPE_CHECKING:
    from agent_runner.workvm.placed_source import PlacedSource  # it imports this module

SIZES: Mapping[int, tuple[int, int, int]] = vm_size.CATALOGUE
"""The sizes of a work VM in the class sold: cores -> `(cores, memory_mib, disk_gib)` (`agent_runner.vm_size`; a
device sizes by its own class, `Settings.sizes`)."""
READY_TIMEOUT = 60.0
READY_POLL_S = (0.5, 1.0, 2.0)
"""The waits between the readiness probes of a starting work VM (`WorkVms._wait_ready`), the last one repeated: each
probe is a `limactl shell` through `sudo` with its processes and user lookups, so a VM that does not answer at once is
asked at most every 2 s instead of every 0.5 s (2026-12-22, a production runner device whose directory service hung).
`limactl start` waits for the guest's SSH itself, so the first probe usually answers and no wait is taken."""
POOL_CPUS = 4
"""The cores of a work VM pool entry (spec 11 section 7); a request of other cores is cloned on demand."""
TOOL_SIZE_ERROR = "params_invalid"
"""The tool error of a call whose size is refused (invalid cores, a size name, RAM or disk that does not follow from
the cores, or no default size from the hub for a VM it must obtain): the closed code list of
`mcp/objects.json#/$defs/tool_error` has no `vm_size_invalid`, so the call answers `params_invalid` with the fixed
sentence and the reason of `vm_size` (the guest refuses an out-of-range `cpus` itself, journal record
`platform.refused` `vm_size_invalid`)."""
POOL_HEALTH_TIMEOUT = 5.0
POOL_PROBE_ID = "wvm-00000000"
NO_ID = "00000000-0000-0000-0000-000000000000"
NO_IMAGE = "image"
"""`start_refusal`: the device has no ready image and boundary for a new VM."""
NO_SLOT = "slot"
"""`start_refusal`: every slot of the device is taken."""
QUEUE_POLL = 2.0
POLL_AFTER = "poll_after_ms"
"""The field of a waiting work start's answer in which the hub names how soon it is to be asked again (`poll_after`)."""
POLL_AFTER_MIN = 0.05
"""The shortest wait between two polls, whatever an answer names, in seconds."""
GRANT_YIELD = "grant_yield"
"""The hub's grant that orders the ready agent pool VMs to give their disk to the start (WORK-DISK.md)."""
PLACED = "placed"
"""The hub's answer to a work start whose VM it placed on a device it chose (`Deps.placed`, ML-18)."""
NO_ANSWER = ""
"""The answer of `Deps.start_request` when the hub did not answer this poll (transport, 429, 5xx): poll again."""
PLACED_REFUSED = "placed_refused"
"""The `cause` of the device's refusal of a VM the hub placed (`hub_placed`, a central image build) in `_queued`: its
one physical check found no room, or a move of its task held it before any look. No VM exists and nothing ran, so the
build reports `refused` and the hub places just that VM elsewhere (`agent_runner.ci.central_build`, ADR-1774 section
1.4). No other refusal carries it."""
ASK_AGAIN_S = 61.0
"""Above the pipeline's 60 s, so the operation is never retried inside it (`operations.pipeline`): the `retry_after`
of a central time-out and of a capacity refusal of a device-bound VM (05-runner.md section 3.7); a queue time-out of a
runner without a hub asks for `decisions.queue.workvm_s` and this much, the time its place is kept."""
WAIT_LOG_S = 30.0
"""A waiting request logs why it waits when it starts waiting and then every this many seconds (`_log_wait`)."""
CALL_MARGIN = 5.0
# The guest waits for a work VM answer at most `GUEST_MARGIN + wait_seconds`, capped at `GUEST_MAX` seconds
# (`agent_guest.mcp_tools._forward`); the runner keeps `ANSWER_RESERVE` of that budget for its own answer.
GUEST_MARGIN = 5.0
GUEST_MAX = 33.0
LIMA_REASON_LIMIT = 200
START_TIMEOUT = 30.0
START_WITHIN = START_TIMEOUT + remote.MARGIN
"""How long a start sent to another device is waited for, in seconds: its own time and the margin of its stream. The
device refuses one that did not reach its ready VM within as long after it arrived
(`placed_target.PlacedTarget._shell`)."""
START_SETTLED = timedelta(seconds=3 * START_WITHIN)
"""After this time a start sent to another device counts as one that takes effect no more (`Run.unsure_until`). It
arrives there within `START_WITHIN` or never, it reaches its ready VM within as long again or it is refused, and its
command ends within as long once more, `START_TIMEOUT` after its process started. The rest is a margin, no proof: a
`limactl` that was cut off does not say when the helper in the VM ended."""
SILENT_HUB_S = 4.0
"""How long a start this device cannot take waits for a hub that does not answer (`WorkVms._hub_time`), in seconds: a
poll without an answer ends then, and none begins that would have no time left. Then the device names its own reason."""
GIB = 1024**3
"""Bytes of a GiB (`Instance.disk_bytes` of `limactl list --json` in GiB, `_clone_disk`)."""
_LIMA_MESSAGE = re.compile(r'\bmsg="((?:[^"\\]|\\.)*)"')
_LIMA_PROBLEM = re.compile(r'^(?:time="[^"]*"\s+)?level=(?:fatal|error)\b')
ANSWER_RESERVE = 3.0
BROWSE_RESERVE = 8.0
SYNC_TIMEOUT = 600.0
SYNC_LIMIT = 512 * 1024 * 1024
WORKSPACE = "/workspace"
NOT_ENABLED = (
    "The platform has not switched on work VMs on this execution device yet. This is a state of the platform,"
    " not a limit of the session: tell the user that execution is not available on this device yet and that the"
    " operator switches it on; request it again later."
)
NOT_READY = (
    "The work VMs of this execution device are not ready right now (work image or network boundary). This is a"
    " state of the platform: tell the user, then request it again in a few minutes."
)
NO_BOUNDARY = (
    "The network boundary of the work VMs does not hold on this execution device right now, so no work VM may start"
    " here. During an update of the device it is back by itself within minutes; when it stays away the platform"
    " alerts the operator, who repairs the device. Tell the user that work VMs are unavailable on this device right"
    " now, and request one again in a few minutes at the earliest; do not request one again in a loop."
)
"""The message when the boundary check fails (HOT-57): the real reason instead of `NOT_READY`."""
NO_VOLUME = (
    "The disk volume of the work VMs is not mounted on this execution device right now, so no work VM may start here."
    " The runner mounts it back by itself and has alerted the operator. Tell the user that work VMs are unavailable"
    " on this device right now, and request one again in a few minutes at the earliest; do not request one again in"
    " a loop."
)
"""The message when the volume of the slot homes stays away (`VOLUME_WAIT`): the real reason instead of `NOT_READY`."""
NOT_ENDED = (
    "The last start of the stopped work VM failed and the runner could not end what was left of it yet, so the VM could"
    " not be started again. It is kept with its disk. Tell the user that this work VM is unavailable right now, and"
    " request it again in a few minutes at the earliest; do not request it again in a loop."
)
"""The message while the end of a failed start is not confirmed (`WorkVms._settled`)."""
NOT_RESUMED = (
    "The instance of the stopped work VM was not found, but the runner could not confirm that it is gone, so the VM"
    " could not be started yet and is kept stopped with its disk. Tell the user that this work VM is unavailable"
    " right now, and request it again in a few minutes at the earliest; do not request it again in a loop."
)
"""The message when the start of a stopped VM found no instance and the hold is not the volume's (`NOT_THE_VOLUME`):
the volume may be in place, so `NO_VOLUME` would name the wrong reason."""
NO_BOUNDARY_STOPPED = NO_BOUNDARY + (
    " Your stopped work VM is kept with its files and starts again on the next call once the boundary holds."
)
"""The message when a stopped VM may not start because the boundary does not hold (`WorkVms._boundary_back`)."""
START_KEPT = (
    "The stopped work VM did not start. It is kept stopped with its disk, because it may hold files that exist nowhere"
    " else, but not for ever: it goes when the session ends, when the time a stopped VM is kept is over or when the"
    " disk of the device runs short. Try again in a few minutes. When it keeps failing, tell the user what may be"
    " lost: workvm.release gives this work VM and its files up at once, and the next request gets a new one."
)
"""The message when a stopped VM that may hold unsaved work did not start for a reason that does not pass by itself."""
NOT_THERE = (
    "The stopped work VM did not start: the device that holds its disk is not reachable or has no room for it right"
    " now. It is kept stopped with its files on that device, but not for ever: it goes when the session ends or when"
    " the time a stopped VM is kept is over. Try again in a few minutes. When it keeps failing, tell the user what may"
    " be lost: workvm.release gives this work VM and its files up at once, and the next request gets a new one."
)
"""The message when a stopped VM on another device could not start again (`WorkVms._resume_placed`)."""
STOPPED = "Stopped"
"""Lima's status of an instance none of whose processes runs: the only one that confirms an end (`_halted`)."""
FLUSH_SECONDS = 5.0
"""How long the boundary guard lets a VM write its page cache to its disk before it ends the VM's processes
(`WorkVms._cut`)."""
LOCK_SECONDS = 1.0
"""How long the boundary guard waits at a time for the lock of a VM it ends (`WorkVms._lock_to_end`)."""
HELD_SECONDS = 30.0
"""How long it waits in all for the lock of a VM it ended by force already; then the next round looks at it."""
STORE_SECONDS = 2.0
"""How long the boundary guard waits for the store before it ends VMs without its answer (`_in_time`)."""
END_AGAIN_SECONDS = 5.0
"""How long the boundary guard waits before it asks Lima again: for the end of a VM it deletes (`_end_and_delete`) and
for the VMs of a slot Lima could not list."""
NOT_THE_VOLUME = frozenset({"instance_present", "relist_failed", "not_relisted"})
"""The causes of `WorkVms.instance_held` that do not say the volume is away: answered with `NOT_RESUMED`."""
UNAVAILABLE = {"boundary": NO_BOUNDARY, "volume": NO_VOLUME}
"""The message of `workvm_unavailable` per reason of `_availability` (else `NOT_READY`)."""
UNREADY = frozenset({"image", "volume", "boundary"})
"""The reasons of `_availability` the hub takes as `unready` of a work start's poll (ML-18,
`contracts/api/device-work-start.request.json`): the device can start no new work VM now, another one may. `slots` is
none of them: a device without work VMs at all."""
VOLUME_WAIT = 90.0
"""How long a start waits for the volume of the slot homes to be mounted back before `workvm_unavailable`."""
VOLUME_POLL = 10.0
"""While the volume is away: how often a waiting start looks again and how often the volume check looks and tries the
mount (`service.VolumeCheck.retry`) - the same 10 s as the boundary's `service.WATCHER_RECHECK`."""
NO_VM = "No work VM: request one with request_operation type workvm.request."
OLD_HELPER = (
    "This work VM runs a work image from before vault items (ADR-904 stage S1c); nothing was placed. Release it"
    " (request_operation type workvm.release) and call again once the device has built the current work image."
)
OLD_SSH_HELPER = (
    "This work VM runs a work image from before SSH keys of the vault (ADR-904 stage S1d); no SSH key was forwarded."
    " Release it (request_operation type workvm.release) and call again once the device has built the current work"
    " image."
)
PLATFORM_DEVICE = (
    "This VM runs on a device of the platform, or on one this device cannot prove to be its organization's own; such a"
    " device may never read or use a credential (rule E-62). No vault item or SSH key was opened and nothing ran."
)
"""A placed VM whose target is no proven own device of the organization (`WorkVms.credentials_allowed`)."""
RELEASE_IT = (
    " Release it (request_operation type workvm.release) and call again: a new work VM of a session on a device of its"
    " organization runs on such a device."
)
SSH_RELAY = "The SSH agent connection of the work VM did not start; no SSH key was forwarded, nothing ran. Try again."
SSH_FULL = (
    f"At most {sshagent.MAX_PER_VM} jobs with SSH keys run at once in one work VM; no SSH key was forwarded and nothing"
    " ran. Wait until one of them ends, or end one with workvm_kill, and call again."
)
SSH_SOCKET = "SSH_AUTH_SOCK"
SSH_CLASH = "SSH_AUTH_SOCK is set by ssh_keys; do not name it in env or vault as well. Nothing ran."
VAULT_ERRORS: Mapping[str, str] = {
    "params_invalid": "params_invalid",
    "rights_denied": "forbidden",
    "not_found": "not_found",
}
"""The tool error of a refusal of a vault item (`vm.place`); any other code (the hub not reached, a refusal of the hub
for the device) is `unavailable`."""
ENDED_JOBS_KEPT = 1000
"""How many jobs that ended with their VM `WorkVms.lost_jobs` keeps (oldest first out)."""
JOB_ENDED = (
    "The job {job_id} was still running when its work VM {workvm_id} was {action} by the runner (reason: {reason}{by})."
    " It did not finish. Start it again; workvm_exec obtains a work VM."
)
"""The tool error of `workvm_output` / `workvm_kill` for a job that ended with its VM (`Ended`)."""
JOB_LOST = (
    "The work VM {workvm_id} of the job {job_id} ended on its device before the end of the job was known. It is not"
    " known whether the job finished: check what it did outside the work VM before you start it again; workvm_exec"
    " obtains a work VM."
)
"""`JOB_ENDED` for a job whose VM on another device ended there (`Ended.lost`)."""
COMMAND: dict[bool | None, str] = {
    True: "The command ran, but its result is lost",
    False: "The command did not run",
    None: "It is not known whether the command ran",
}
"""What the session hears of a command whose VM ended on another device before its answer came (`jobs.Lost.ran`)."""
UNANSWERED: dict[bool | None, str] = {
    True: "The command started as job {job_id}, but the device of its work VM did not answer. workvm_output with this"
    " job_id gives its result.",
    False: "The command did not run: the device of its work VM did not take it. Run it again.",
    None: "It is not known whether the command ran: the device of its work VM gave no word on its start. Ask"
    " workvm_output for the job {job_id} before you run it again: if the command ran, that gives its result.",
}
"""The same while its VM may still run: a job that started, or may have, can be asked for there."""
VM_ENDED = "the work VM ended on its device with everything in it."
NEW_VM = "workvm_exec starts a new work VM once the platform has closed this one."
"""Not at the next call: a hub that does not take the end keeps the old VM `deleting` until it does."""
JOBS_UNREAD = "The jobs of the work VM could not be read from its device. Call workvm_status again."
"""`workvm_status` of a VM on another device: an empty list would say that no command runs there."""
UNCLAIMED_SECONDS = 120.0
"""How long the result of a mirror whose call answered `MIRRORING` serves the repetition (`_push_within`), and how long
a failure its session did not get waits for the next call (`Unheard`)."""
MIRRORING = (
    "The workspace is still being mirrored into the work VM (this mirror takes longer than the call may wait, for"
    " example the first one of a large workspace); the command was not started. Call workvm_exec again with the same"
    " command: the mirror goes on meanwhile, and the command then starts on the workspace as it was at this call (files"
    " you change before that reach the VM with the next workvm_exec or workvm_sync)."
)
STILL_ENDING = (
    "An earlier work VM on another device has not ended yet, so the new one cannot start on this device. The platform"
    " ends it by itself; request the work VM again in a minute."
)
"""The message while the hub has not taken the end of a VM on another device (`WorkVms._ended_elsewhere`)."""
SIZE_LIMIT = "This work VM size is above the limit of the device."
"""`limit_exceeded` of a size the device does not give: a requested size, or what a resource declaration needs."""
TEST_SIZE_LIMIT = "This test VM size is above the limit of the device."
"""`SIZE_LIMIT` for the VM of a `test.run` or of a CI check, which is no work VM (`NO_WORK_SCOPES`, ADR-2054)."""
IMPLICIT_TOOLS = frozenset({"workvm_exec", "workvm_browse"})
VOLUME_TOOLS = frozenset({"workvm_exec", "workvm_browse", "workvm_sync"})
"""The tools that write in the VM: the task volume is opened before each of them (`open_volume`)."""
CRYPT_TIMEOUT = 300.0
"""A first opening makes the file system of the volume and copies the image's content of its directories."""
VOLUME_LEAST = 10.0
"""How long a tool call waits at least for the task volume, also when the guest's budget of the call is spent. A resume
in a call leaves as much of the budget, at most half of it (`WorkVms._call_vm`), so the call still says what became of
the volume."""
VOLUME_GRACE = 1.0
"""How much later than the call that opens the volume its tool call gives up: a stream to another device waits
`remote.MARGIN` longer than the call's own time, and the guest is gone by then (`WorkVms._volume_for_call`)."""
DEVICE_SECONDS = 0.5
"""How long the name of this device may take in the message of a volume that did not open: less than `VOLUME_GRACE`, so
the code of the failure is still there when the tool call gives up (`WorkVms._device_in_time`). As long at most a call
waits for the store of the failures no session got (`UnheardStore.save`)."""
LIST_SECONDS = 10.0
"""How long the VM may take to list its jobs."""
OLDER_AGAIN_SECONDS = 5.0
"""How long after a question for a job from before this daemon the VM is asked again while one may run
(`WorkVms.older_job`): each question is a process on this device."""
RESUME_FAILED = "The stopped work VM could not start yet: "
"""The tool error `unavailable` of a call whose stopped VM did not start, before the reason."""
RESUMING = (
    "The stopped work VM is starting again on the device that holds its disk, which can take some minutes; nothing was"
    " run yet. Call the tool again in a minute."
)
"""The tool error `unavailable` while a VM on another device starts again and its call may wait no longer
(`WorkVms._resume_within`)."""
VOLUME_FAILED = (
    "The encrypted volume of {where} could not be opened: the VM reported a failure. Nothing was written. Do not repeat"
    " the request at once: the same failure is to be expected."
)
VOLUME_UNANSWERED = (
    "No answer came from {where} when its encrypted volume was to be opened (the VM or its device could not be reached,"
    " or had no room for the call). Nothing was written. Try again in 5 minutes, not at once."
)
"""`VOLUME_FAILED` where no answer of the VM came at all, so nothing is known to be wrong with its volume. `where`
names the VM and its device (`VolumeFailed.where`)."""


class VolumeFailed(WorkVmError):
    """The task volume of a VM did not open (`WorkVms.open_volume`): `returncode` of the helper's call, whose
    `EXIT_TIMEOUT` and `EXIT_REFUSED` mean that the VM gave no answer (`shell.VmShell`, `placed_source.PlacedShell`),
    like `remote.LOST`, what `ssh` answers for a connection that failed, and `where`, the VM and the device it runs on,
    in printable ASCII. The device of a placed VM hands on the code of its own call (`placed_target`)."""

    def __init__(self, returncode: int, where: str) -> None:
        super().__init__("workvm_volume_failed")
        self.returncode = returncode
        self.where = where

    @property
    def silent(self) -> bool:
        """Whether no answer of the VM came at all."""
        return self.returncode in (EXIT_TIMEOUT, EXIT_REFUSED, remote.LOST)


def volume_message(error: WorkVmError) -> str:
    """What a session reads about a volume that did not open: which VM on which device, whether it reported a failure
    or never answered, and whether and when to ask again."""
    if not isinstance(error, VolumeFailed):
        return VOLUME_FAILED.format(where="the work VM")
    return (VOLUME_UNANSWERED if error.silent else VOLUME_FAILED).format(where=error.where)


def volume_failure(error: WorkVmError) -> OperationFailed:
    """The end of an operation whose VM's volume did not open: `retryable` says the same as its message. No answer is
    retryable by the session, never within the operation (`ASK_AGAIN_S` is above the pipeline's bound), so the failure
    shows at once; a failure the VM reported is not."""
    silent = isinstance(error, VolumeFailed) and error.silent
    return OperationFailed(
        "workvm_unavailable",
        retryable=silent,
        retry_after=ASK_AGAIN_S if silent else None,
        message=volume_message(error),
        cause="volume_failed",
    )


START_JOIN_SECONDS = 15.0
"""How long an implicit-start call waits at most for the start it began or joined (less when the guest's budget is
smaller, `_join_seconds`) before it answers `starting`."""
STARTING = (
    "The work VM is still starting (a cold start can take several minutes); nothing was run yet. Call the tool again"
    " in a minute, or follow the start with workvm_status."
)
"""The `message` of the non-error `starting` answer of `workvm_exec` and `workvm_browse`."""
NOT_RUNNING = "The work VM is starting or being removed. Try again shortly."
"""The tool error `unavailable` of a call whose VM does not run (yet): a VM being removed, the other tools during an
implicit start, and a guest that does not know the `starting` answer."""
SESSION_ENDING = "This session is ending: no command starts in its work VM any more."
"""The tool error `unavailable` of a call that would start a job for a session whose end began (`WorkVms.ending`)."""
NOT_STARTED = "The work VM did not start."
START_REASON_TEXT: Mapping[str, str] = {
    "hostagent_slow": "the host process of the VM did not come up in time while the device started many VMs",
    "hostagent_exited": "the host process of the VM ended during the start",
    "lima_timeout": "the start took too long",
}
"""The sentence of each closed reason of a failed start (`LimaError.reason`)."""
RESUME_KEEPS = 3
"""Failed starts in a row of a stopped VM for a transient reason (`START_REASON_TEXT`) that are answered as retryable;
the next failure counts like any other failed start (HOT-42, `WorkVms._start_stopped`)."""
RELEASE_FAILED = "The work VM could not be removed yet. Try the release again in a minute."
"""The `upstream_error` of a release whose VM is still there (`WorkVms.release`)."""
START_CANCELLED = "The start of the work VM was cancelled. Call the tool again to start a new one."
UNRESPONSIVE_SECONDS = 120
"""A running work VM whose control channel has not answered for this long raises the alarm (HOT-45)."""
HEALTH_TIMEOUT = 20.0
"""How long the health pass waits for one VM's answer."""
LINK_PHASE_SECONDS = 5.0
"""How long the link phase of one health pass may take at most (ML-06): the read of the hub's state of the device's
guest links and then the asks for the links of the pass's new VMs, one after the other. It runs beside the asks of the
VMs, and a VM that waits for the phase's word on it waits no longer than this before it is asked the ordinary way, so
the pass stays within its 30 seconds and the health of a VM never depends on the hub answering; what the phase did not
reach is asked in the next pass."""
START_PHASES = ("queue", "clone", "boot", "ready")
"""Measured phases of a VM start: waiting in the capacity queue, clone (with the slot's base), boot, ready check."""
SLOW_QUEUE_SECONDS = 60.0
"""A start that waited longer than this in the queue raises the alarm `workvm_start_wait` (owner, 2026-12-03: no
session waits minutes for a work VM; the release's operational check reads it)."""
WITHDRAWN = (
    "The work VM did not start here: the task moves to an execution device with room, where this turn is repeated."
)
"""The message of a request taken out of the queue for the cut of its task's turn (`withdraw`, ADR-631 section 6)."""
SLOT = "slot"
"""What held a request back: every slot account is held and no idle VM could give one back."""
RUN_COMMAND_LIMIT = 4096
RUN_OUTPUT_LIMIT = 8192
"""Bytes of a job's output a pass reads that only looks whether the job ended (`_settle_runs`)."""
BROWSE_COMMAND = "/usr/local/bin/workvm-browse"
BROWSE_TIMEOUT = 120
CAPTURE_TIMEOUT = 300.0
NO_LEASE = (
    "This execution device has not reached the platform hub for longer than the failover time, so the platform may"
    " have moved this session to another device: commands and browsing in the work VM are refused until the hub is"
    " reachable again. Tell the user; try again in a few minutes."
)
NO_CREDIT = (
    "The organization's credit is used up: the platform starts no new work VM or test run until credit is added."
    " Tell the user; the work continues once credit is available."
)
RUN_SCOPE = "run"
BROWSER_SCOPE = "browser"
CI_SCOPE = "ci"
LOGIN_SCOPE = "login"
OWNED_SCOPES = frozenset({RUN_SCOPE, BROWSER_SCOPE, LOGIN_SCOPE, CI_SCOPE})
"""VMs owned by one test run, one browser session, one login or one CI job (ADR-080, ADR-085, ADR-100, spec 16 section
17): no per-task limit, not torn down by the idle pass or stopped by the credit stop of this
manager (their owner ends them). CI VMs are admitted as kind `ci` (`agent_runner.admission.CI`), the others as
`work`."""
NO_WORK_SCOPES = frozenset({RUN_SCOPE, CI_SCOPE})
"""The VM of one `test.run` and of one CI check: no work VMs (ADR-2054), so the device's default limit of work VMs does
not hold them (`Settings.largest`)."""
PLACED_SCOPE = "placed"
"""The work VM the hub placed on this device for a session of any device (ML-18, `agent_runner.workvm.placed_target`).
Not an owned scope: it idles, stops, keeps its disk and gives way like the device's own work VMs, by its last call. Its
session need not have a row here, so no pass asks for one (`_unused`, `_needed`), and a restart of the daemon
stops it with its disk for the hub's list to judge (`_adopt`)."""
HUB_SIZED_SCOPES = NO_WORK_SCOPES | {PLACED_SCOPE}
"""The scopes the device's default limit of work VMs does not hold (`Settings.largest`): the test VM of one `test.run`
and the VM of one CI check (`NO_WORK_SCOPES`), and the VM the hub placed here, whose size the hub decided (rule E-76):
the session's device held an ordinary one to the hub's cap and its own limit before it asked, and the test VM of a
`test.run` placed this way keeps the cores of the class table (13-work-vm.md sections 12.0b and 12.2d)."""


def lima_reason(detail: str) -> str:
    """Lima's last error line of a failed call's stderr tail: the message of the last `level=fatal|error` line, else
    the last line; one line of printable characters, at most `LIMA_REASON_LIMIT` characters. The tail may repeat
    arguments of the call; those of the work VMs (instance names, `--set` sizes, port, resolvers) hold no secret."""
    lines = [line.strip() for line in detail.splitlines() if line.strip()]
    problems = [line for line in lines if _LIMA_PROBLEM.search(line)]
    line = (problems or lines or [""])[-1]
    if match := _LIMA_MESSAGE.search(line):
        line = re.sub(r"\\(.)", r"\1", match.group(1))
    line = " ".join("".join(char if char.isprintable() else " " for char in line).split())
    return line if len(line) <= LIMA_REASON_LIMIT else line[: LIMA_REASON_LIMIT - 3] + "..."


def failure(error: RunnerError) -> str:
    """`code=<code>` of a failed work VM step, with Lima's last error line when Lima gave one, and the closed reason
    of a start with the number of attempts when Lima's failure is a known one (`lima.start_reason`, HOT-42)."""
    line = lima_reason(error.detail) if isinstance(error, LimaError) else ""
    known = error.reason if isinstance(error, LimaError) else None
    return (
        f"code={error.code}"
        + (f" reason={known} attempts={error.attempts}" if isinstance(error, LimaError) and known else "")
        + (f" lima={json.dumps(line)}" if line else "")
    )


def not_started(error: RunnerError) -> str:
    """The sentence of a start that failed: with its reason when Lima's failure is a known one (HOT-42); it never
    repeats Lima's own text (paths of the device)."""
    known = error.reason if isinstance(error, LimaError) else None
    if not isinstance(error, LimaError) or known is None:
        return NOT_STARTED
    tries = "1 attempt" if error.attempts == 1 else f"{error.attempts} attempts"
    return f"The work VM did not start: {START_REASON_TEXT[known]} ({tries}). Try again."


@dataclass(frozen=True)
class Settings:
    slots: int
    """Slot accounts (isolation units; their number follows what the admission admits, `accounts.slot_count`), not a
    limit."""
    max_cpus: int
    """The cores of the largest work VM of the device (`decisions.workvm.max_size`); see `run_max_cpus`."""
    idle_seconds: int
    queue_seconds: int
    ssh_port_base: int
    test_mode: bool
    pool_size: int = 0
    keep_stopped_seconds: int = 86_400
    """How long a stopped VM keeps its disk before it is deleted (`decisions.idle.workvm_keep_stopped_s`, ADR-059
    addendum 4)."""
    retired: frozenset[int] = frozenset()
    """Slots beyond `slots` that `workvm install` retired (HOT-57: their processes ended, the anchor blocks their
    account entirely; `service.retired_slots`). Only their VMs are marked deleted without Lima."""
    vm_class: str = vm_size.DEFAULT_CLASS
    """`Config.vm_class`: the class of the device (`vm.device_class`); every work, test, browser, login and CI VM and
    every pool entry gets the RAM and disk of its row of that class (`sizes`)."""
    run_max_cpus: int | None = None
    """The cores of the largest VM of a `test.run`, of a CI check or placed here by the hub (`HUB_SIZED_SCOPES`): what
    the device physically has, or fewer where a person limited this one device (`service.run_max_cpus`); None:
    `max_cpus`."""

    def largest(self, scope: str) -> int:
        """The cores of the largest VM of `scope`: the VM of a `test.run` and of a CI check, which are no work VMs, and
        the VM the hub placed here, whose size the hub decided, have a bound of their own, every other VM the device's
        `max_cpus` (ADR-2054 as corrected on 2026-12-24 and 2026-12-28; `HUB_SIZED_SCOPES`)."""
        return self.run_max_cpus if scope in HUB_SIZED_SCOPES and self.run_max_cpus is not None else self.max_cpus

    @property
    def sizes(self) -> Mapping[int, tuple[int, int, int]]:
        """The sizes of a VM of this device, the table of its class (M6: 1, 2, 4, 8, 12 cores; M5: 1, 2, 4, 8, 16):
        cores -> `(cores, memory_mib, disk_gib)` (`contracts/vm/packages.json`)."""
        return vm_size.catalogue(self.vm_class)


_OPERATION: ContextVar[str | None] = ContextVar("workvm_operation", default=None)
"""The `workvm.request` or `browser.open` the current asyncio task executes (`for_operation`): its queue request names
it (`Waiter.operation_id`), so a cut sets aside only the operation whose own start waits (ADR-631 section 6)."""


_TELLS: ContextVar[str | None] = ContextVar("workvm_tells", default=None)
"""The operation whose session is told why a start of the current asyncio task waits (`telling`)."""


@contextlib.contextmanager
def for_operation(operation_id: str) -> Iterator[None]:
    """Run the executor of an operation: a request it puts into the queue names the operation, and its session is told
    why the request waits (`telling`)."""
    token = _OPERATION.set(operation_id)
    try:
        with telling(operation_id):
            yield
    finally:
        _OPERATION.reset(token)


@contextlib.contextmanager
def telling(operation_id: str) -> Iterator[None]:
    """Run a part of an operation whose session is told why a start waits for room (`Waiter.tells`,
    `Deps.wait_said`); a cut sees nothing of it, as a `test.run` is no operation whose own start it sets aside."""
    token = _TELLS.set(operation_id)
    try:
        yield
    finally:
        _TELLS.reset(token)


@dataclass(eq=False)
class Waiter:
    """A request in the slot queue: `slot` is the own slot of a stopped VM that starts again (None: a new VM),
    `workvm_id` the VM it starts once known, `granted` once it got its slot (it leaves the queue when its VM runs)."""

    ticket: str
    slot: int | None = None
    workvm_id: str | None = None
    granted: bool = False
    hub_placed: bool = False
    admit: Ticket | None = None
    """Its place in the device's admission while it waits (fewest active first, then the older)."""
    kind: str = WORK
    """Its kind in the device's admission (`work`, or `ci` for a CI VM)."""
    task_id: str | None = None
    """The task the VM is for (the VM start queue of the device sample, VM-QUEUE); None for a login VM."""
    session_id: str | None = None
    """The session whose request or call waits (a cut takes only its main session's start, ADR-631 section 6); None
    for a login VM and a start without one."""
    operation_id: str | None = field(default_factory=_OPERATION.get)
    """The operation whose executor put it into the queue (`for_operation`); None for a call's implicit start and a
    start without an operation."""
    tells: str | None = field(default_factory=_TELLS.get)
    """The operation whose session is told why this request waits (`telling`); None: nobody."""
    cpus: int | None = None
    """The vCPUs of the size it asked for."""
    place: tuple[str, str] | None = None
    """The task or session whose place it holds (`Place`); None: a place of its own."""
    org_id: str = NO_ID
    """The organization of the request: its texts name this device as that organization knows it
    (`Deps.device_name`)."""
    since: float = 0.0
    """Since when its place waits (the admission's clock): the queue is ordered by it."""
    reason: str | None = None
    """What held it back at its last look (`_held_back`, or `turn`), or the reason the hub named last for its ticket
    (`_hub_held`, ML-16); None while nothing did."""
    hub_message: str | None = None
    """The sentence of the hub's last `held_back` for its ticket (`_hub_held`), shown to the session while it waits and
    when the queue deadline ends the wait (`_timed_out`); None while the hub named none (a hub before ML-16), and again
    from its first answer that is no wait."""
    grant: dict[str, Any] | None = None
    yield_pool: bool = False
    """The hub's grant ordered the ready agent pool VMs to give their disk to this start (`GRANT_YIELD`, WORK-DISK.md);
    only then does its attempt claim them (`Deps.claim_agent_pool`)."""
    withdrawn: bool = False
    """Taken out for the cut of its task's turn (`withdraw`, ADR-631 section 6 step 3.3): it ends `device_short`."""
    left: asyncio.Event = field(default_factory=asyncio.Event)
    """Set once it left the queue (`_leave`)."""
    build: Callable[[], WorkVm] | None = None
    """The row of its VM when the hub places it on another device (`placed_source`); None: this start is never
    placed."""
    patience: float | None = None
    """How many seconds a start without a hub ticket waits in this device's queue, at most `decisions.queue.workvm_s`
    (the work VM of a login); None: on a connected runner such a start gets one look (`WorkVms._queued`)."""
    placement: str | None = None
    """The hub's placement recorded for it; None: none."""
    placed_since: float = 0.0
    """When its first placement was recorded (`time.monotonic`)."""
    boot_seconds: float | None = None
    """How long the placed VM took to start from then on; None: its VM is on this device."""
    elsewhere: bool = False
    """This device could start no new work VM when it was made (`UNREADY`): it waits only for the hub to place it on
    another device, and its polls name why (`WorkVms._elsewhere`, ML-18)."""
    silent_since: datetime | None = None
    """When the first of its polls was sent the hub has not answered since (`WorkVms._heard`); None: it answered."""
    scope: str | None = None
    """The scope of the VM it starts (`RUN_SCOPE` for the test VM of a `test.run`): its polls name it to the hub
    (`work_cap.start_scope`), and each poll and each placement it takes is held to the hub's cap of that scope again
    (`WorkVms._central_start`); None: a start without one (a login VM, a stopped VM that starts again)."""


class NotPlaced(Exception):
    """A start this device could not take (`Waiter.elsewhere`) got no VM on another device: the switch
    `work_vm_anywhere` is off, no other device could ever take it, none had room within the hub's or the queue's time,
    the hub ended its ticket after a placement that never started, or it granted the start to this device. Never leaves
    `WorkVms._elsewhere`: the device's own checks answer then, so the session gets the true reason."""


@dataclass
class Place:
    """The place of a task or session in the queue (2026-12-02, owner: under lasting load a request that timed out and
    came again went to the back each time - 34 waited, the oldest 26 minutes, so a task could never get its turn).
    A time-out keeps it (`kept_until`, `WorkVms._kept_seconds`) beyond the wait its answer asks for before the next
    request (`retry_after`) by another `decisions.queue.workvm_s` (2026-12-07: a place kept only as long as that wait
    was gone when the session asked again): the next request of the task or session goes where the first one stood. A
    request that comes while another one of the same task or session waits gets a place of its own (`WorkVms._place`).
    The place ends when the request gets its VM or fails otherwise, when its session ends or its task closes, when the
    cut of its task's turn withdraws the task's starts (`WorkVms.withdraw`), or when nobody took it up within the kept
    time. An implicit start cancelled for a larger one hands it on (`_resized`); a
    time-out of an implicit start answered later keeps it from that answer on (`_renew_place`)."""

    since: float
    """Since when it waits, on the admission's clock (the order of the queue and of the admission)."""
    began: datetime
    """Since when it waits, on the wall clock (`waited_s` of the log and of the answer)."""
    kept_until: datetime | None = None
    """None while a request of it waits; after a time-out, until when the next request finds it."""


def _resized() -> bool:
    """The request is the implicit start that `_implicit` cancels for a larger one of the same scope (ADR-390)."""
    start = _START.get()
    return start is not None and start.resized


def _wait_target(waiter: Waiter) -> str:
    """The work VM a request waited for: its row's ID, else the implicit start's ID, else `none`."""
    start = _START.get()
    return waiter.workvm_id or (start.vm.id if start is not None else "none")


def _outcome(error: BaseException) -> str:
    """How a wait ended without a VM: `timeout` (the queue time ran out), `cancelled` or `failed`."""
    if isinstance(error, OperationFailed) and error.code == "timeout":
        return "timeout"
    return "cancelled" if isinstance(error, asyncio.CancelledError) else "failed"


HUB_REASON = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
"""A reason of the hub's `held_back` as the contract gives it (`api/device-work-start.response.json`); another value
is not written into a log line."""
HUB_MESSAGE_MAX = 400
"""The longest sentence of the hub's `held_back` (its contract)."""
HUB_REFUSED = "refused"
"""The hub's reason after this device's own physical check refused its grant: that check named why (`_held_back`)."""


def _hub_held(waiter: Waiter, answer: str | Mapping[str, Any]) -> str:
    """The state of the hub's answer to a work start poll (`Deps.start_request`: the state alone, or the answer with
    its `held_back`, ML-16), with the hub's reason and sentence kept on `waiter`: the device passes on what the hub
    says and judges nothing (rule E-76). An answer without `held_back` - a hub before ML-16, a ticket the hub has not
    judged yet (it judges after its answer, ML-19) - keeps what the hub said last. The hub's `refused` keeps the reason
    this device's own check gave (`_held_back`): that check is what the hub names. Every other answer than a wait (a
    move, a grant, an end) drops the sentence, which named the figures of a wait that is over; a poll the hub did not
    answer (`NO_ANSWER`) keeps it. The reason stays: it is what held the start back last, which its `start_phases` line
    names."""
    state = answer if isinstance(answer, str) else str(answer.get("state"))
    if state not in ("waiting", NO_ANSWER):
        waiter.hub_message = None
        return state
    held = None if isinstance(answer, str) else answer.get("held_back")
    if isinstance(held, Mapping):
        reason, message = held.get("reason"), held.get("message")
        if isinstance(reason, str) and HUB_REASON.match(reason) and not (reason == HUB_REFUSED and waiter.reason):
            waiter.reason = reason
        if isinstance(message, str) and message.strip():
            waiter.hub_message = message.strip()[:HUB_MESSAGE_MAX]
    return state


def _request_ended() -> OperationFailed:
    """The end of a hub ticket by an answer that is no wait, grant or placement: retryable."""
    return OperationFailed(
        "workvm_unavailable", retryable=True, retry_after=ASK_AGAIN_S, message="The central VM request ended."
    )


def _timed_out(waiter: Waiter) -> OperationFailed:
    """The end of a hub ticket by the queue deadline, with what the hub said last about its wait (`_hub_held`): the
    reason, the figures and whether another device had room. Without a sentence of the hub it names the end alone."""
    said = "" if waiter.hub_message is None else f" The hub said last: {waiter.hub_message}"
    message = f"Central VM admission timed out.{said}"
    return OperationFailed("timeout", retryable=True, retry_after=ASK_AGAIN_S, message=message)


def poll_after(answer: str | Mapping[str, Any], usual: float = QUEUE_POLL) -> float:
    """The seconds until a waiting work start asks the hub again: what the hub's answer names (`POLL_AFTER`: it judges
    the ticket right after that answer, contracts/changes/ML-19-WORK-START-POLL-AFTER.md), never longer than `usual`,
    which holds for every answer without a usable value (rule E-76: the hub decides, the device only asks)."""
    named = None if isinstance(answer, str) else answer.get(POLL_AFTER)
    if isinstance(named, bool) or not isinstance(named, int):
        return usual
    return min(usual, max(POLL_AFTER_MIN, named / 1000))


def _held_back(*, fits: bool, disk: bool, refused: Verdict | None) -> str:
    """What held a request back at a look that found no room: the reason of the admission's refusal at that look
    (`cpu`, `memory`, `turn`), also for a request without a ticket (the proof of an update), else the
    measured disk room, else no free slot account (the only one left)."""
    if not fits:
        return (refused.reason if refused is not None else None) or MEMORY
    return DISK if not disk else SLOT


class HubImpossible(OperationFailed):
    """The hub's final answer `impossible` to a work start, with the hub's sentence, as `Deps.start_request` raises it
    (`service.HubLink`). It ends the start like every other refusal, except one this device could not take
    (`Waiter.elsewhere`): there the device's own checks name the reason (`WorkVms._ask_hub`)."""


class ScopeRefused(OperationFailed):
    """The hub refused a work start that named `scope` as `400 request_invalid`: a hub before `work_start_scope` refuses
    the unknown field so. Raised and taken inside `service.HubLink.start_request` alone, which sends that one request
    once more without the field; no sender sees it."""


class _OverCap(Exception):
    """The last check of a placed VM before its start refused it (`WorkVms._boots_within`): `refusal` is the error its
    caller gets once the VM that never started is put back."""

    def __init__(self, refusal: OperationFailed) -> None:
        super().__init__(refusal.code)
        self.refusal = refusal


class NoRoom(OperationFailed):
    """The `timeout` of a start that found no room; `reason`: what held it back at its last look (`Waiter.reason`)."""

    def __init__(self, reason: str | None, *, retry_after: float, message: str) -> None:
        super().__init__("timeout", retryable=True, retry_after=retry_after, message=message)
        self.reason = reason


@dataclass(frozen=True)
class SlotState:
    """The slots of the device now (metrics and `agent-runner status`, 08-monitoring.md section 3)."""

    total: int
    held: int
    free: int
    stopped: int
    waiting: int
    memory_free_mib: int = 0
    """RAM a new work VM may still use (above the reserve, less room for one more workgroup VM)."""
    cpu_load: float = 0.0
    """The host's CPU load per core."""
    disk_used_gib: int = 0
    """The nominal disk of work VMs and pool entries, shown only: no quota bounds it (#1855), the device's measured
    figures decide (`Deps.disk_measured`)."""
    kinds: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    """The device's admission: `{kind: (active instances, waiting requests)}` (05-runner.md section 3.8)."""
    unresponsive: int = 0
    """Running work VMs that have not answered for `UNRESPONSIVE_SECONDS` (the alarm, HOT-45)."""
    cpu_idle_cores: float | None = None
    """The idle cores of the admission's last CPU measurement (None before the first)."""
    waited_s: Mapping[str, float] = field(default_factory=dict)
    """The longest wait per kind with a waiting request (the alarm `agent-runner-admission-wait`)."""
    image_outdated: int = 0
    """1 when the `ready` work image was built from other sources than the runner's own (`image.freshness`, HOT-60)."""
    boundary_ok: bool = True
    """The boundary holds (filter and watcher, `Deps.boundary_holds`: a watcher missing only for a short time still
    counts, HOT-57; `agent_runner_workvm_boundary_ok`)."""
    volume_ok: bool = True
    """The volume of the slot homes hangs at its mount point (`Deps.volume_ok`, mounted back when it can be;
    `agent_runner_workvm_volume_ok`, alert `agent-runner-workvm-volume`)."""


class _Gone(Exception):
    """The stopped VM a request waited for is no longer stopped (deleted or started meanwhile)."""


@dataclass
class Evidence:
    """What a pass decides a deletion on because something is absent (a Lima listing, a job list) against the volume
    of the slot homes (HOT-25, `WorkVms.volume_gone`): `since` is the time (`time.monotonic`) just before the pass
    began to gather it. `looked` and `in_place` keep the one fresh look at the volume taken for it, set only once that
    look returned, so a pass whose evidence is complete before its first deletion looks once, not once per VM. Fail
    closed: `in_place` is False until a look said otherwise, and a look that raised (`failed`) holds every deletion
    decided on this evidence. `slots` names the slots whose listing lacked the instance of a row (set by the pass);
    `relisted` keeps, per slot, the instance names of the listing taken again right after that look, all of them at
    once in the same call that took the look, before any deletion of the pass (`WorkVms.volume_gone`; None in the map:
    that listing failed; None: not taken), and `relist_held` why the fresh look after those listings holds every
    deletion decided because a listing lacked an instance (None: lets them go; `WorkVms.instance_gone`)."""

    since: float = field(default_factory=time.monotonic)
    looked: bool = False
    in_place: bool = False
    failed: bool = False
    slots: set[int] = field(default_factory=set)
    relisted: dict[int, frozenset[str] | None] | None = None
    relist_held: str | None = None


@dataclass(frozen=True)
class GuestState:
    """The hub's state of one work VM's guest link (ML-06, `GET /v1/device/guest-links`): `live`, `pending` or
    `silent`, whether the VM's guest signed in with it, and the answer's `own_ask_max_s`: how many seconds after the VM
    last answered the device's own ask the device may take `live` as its answer (the hub's figure, rule E-76); None
    when the answer names none or one outside the contract, and then no state spares the VM's own ask. `own_ask_fault`
    says why it is None (`service.own_ask_fault`: `missing` or `unreadable`), and the health pass reports it
    (`WorkVms._own_ask_report`)."""

    state: str
    enrolled: bool
    own_ask_max_s: int | None = None
    own_ask_fault: str | None = None


@dataclass(frozen=True)
class GuestGrant:
    """The hub's new link of a work VM's guest (ML-06, `POST /v1/device/guest-links`): the stdin of `jobs.link_argv`
    (the single-use code and the hub's address) and the end of the code's lifetime the hub named in its answer
    (`expires_at`). The device asks the hub for no further code of the VM before that end once it handed this one into
    an ask (`WorkVms.code_until`, Review 1 of #2336 at aa314625); an answer that names no valid end is no grant
    (`service.HubLink.guest_link` raises), so the device never chooses a lifetime of its own."""

    stdin: bytes
    expires_at: datetime


GuestWord = tuple[GuestState | None, GuestGrant | None]
"""The link phase's word on one VM (`WorkVms._link_phase`): the hub's state of its link, read in time, and the link the
hub gave in this pass; `(None, None)` when the phase had none in time."""


def _tell(words: Mapping[str, asyncio.Future[GuestWord]], vm: WorkVm, word: GuestWord) -> None:
    """Hand the link phase's word on `vm` to its probe while the probe still waits for it (`WorkVms._link_phase`). That
    the word was set says nothing of whether the probe took it or its ask answered: a code counts as handed over only
    after that ask (`WorkVms.health_pass`)."""
    future = words.get(vm.id)
    if future is not None and not future.done():
        future.set_result(word)


def _abandoned(words: Mapping[str, asyncio.Future[GuestWord]]) -> bool:
    """A probe of the pass stopped waiting for its word: its pass is being cancelled, as a probe's word is cancelled
    only with its probe, at once when the cancellation reaches it (`WorkVms._link_phase` asks the hub for no further
    code then; Review 2 of #2336 at 96e306d8)."""
    return any(future.cancelled() for future in words.values())


def hub_delay(error: BaseException) -> int | None:
    """The delay in seconds a refusal of the hub names for asking again (`HubRefusal.retry_after`, its `Retry-After` as
    the hub client caps it), else None: the one reading of the hub's retry for the guest link routes (ML-06; the end of
    a link, `WorkVms._send_guest_end`, and a new link, `WorkVms._guest_link`), so the device keeps no retry of its own
    (E-76)."""
    delay = getattr(error, "retry_after", None)
    return delay if type(delay) is int and delay > 0 else None


@dataclass
class Deps:
    """Collaborators (injected; production wiring in `service.py`)."""

    db: Any
    settings: Settings
    now: Callable[[], datetime]
    lima_for: Callable[[int], Lima]
    shell_for: Callable[[WorkVm], Shell]
    base_for: Callable[[int, str], Awaitable[str]]
    """The stopped instance in the slot's Lima home to clone from for the image (created on first use)."""
    boundary_ok: Callable[[], Awaitable[bool]]
    free_memory_mib: Callable[[], Awaitable[int]]
    log: Callable[[str], None]
    start_request: Callable[[Mapping[str, Any]], Awaitable[str | Mapping[str, Any]]] | None
    """Mandatory wiring. Only standalone harnesses without a hub pass None. It answers the state of the hub's answer,
    or the answer itself where it names why the start waits (`held_back`, ML-16: `_hub_held`) or where the hub placed
    the VM (`PLACED`)."""
    placed: PlacedSource | None = None
    """The work VMs of this device's sessions on other devices (ML-18, `placed_source`); None (a standalone harness):
    an answer `PLACED` ends the start like every unknown one."""
    asks_elsewhere: Callable[[], bool] = field(default_factory=lambda: _asks_nowhere)
    """Whether this runner's connection announced `work.placed` (`service._work_placed_announced`): only then does a
    start this device cannot take now ask the hub for another device (`WorkVms._elsewhere`, ML-18). Default: no."""
    emit: Callable[[Any, str, Mapping[str, Any]], Awaitable[None]] = field(default_factory=lambda: _no_emit)
    """Writes an event of the session (`Identity`, kind, body); default: none."""
    real_free_memory_mib: Callable[[], Awaitable[int]] | None = None
    """`free_memory_mib` without the VMs still settling, for the pressure pass (`pressure_pass`): their memory is
    already in the reading as far as their guests touched it, so the pass acts on the memory really free alone
    (ADR-364 addendum of 2026-12-15). None: `free_memory_mib`."""
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    scratch: Path = field(default_factory=lambda: Path(tempfile.gettempdir()))
    exhausted: Callable[[str], bool] = field(default_factory=lambda: _never)
    """The organization's credit is used up on this (platform) device (`billing.state.exhausted`)."""
    report_memory: jobmemory.Report | None = None
    """Hands the memory timeline of an ended job to the hub (outbox item `job_memory`, JOB-TIMELINE); default: none."""
    hub_lease: Callable[[], bool] = field(default_factory=lambda: _always)
    """The runner's lease of the tools with internet egress (`sync.lease.held`, ADR-087 section 4)."""
    admission: Admission = field(default_factory=lambda: Admission(cpu_load=_idle_cpu))
    """The device's one admission (`agent_runner.admission`): its transaction, the order of the kinds, CPU; default:
    idle CPU."""
    boundary_holds: Callable[[], Awaitable[bool]] | None = None
    """The running work VMs may stay (HOT-57: a watcher missing only for a short time, `service.Boundary.holds`);
    None: `boundary_ok`."""
    boundary_look: Callable[[], Awaitable[bool]] | None = None
    """A check of the boundary begun after the call, never a cached answer (`service.Boundary.fresh`, for `proof`);
    None: `boundary_ok`."""
    volume_ok: Callable[[], Awaitable[bool]] = field(default_factory=lambda: _in_place)
    """The volume of the slot homes hangs at its mount point (HOT-25; always in self mode): the cached answer of the
    service's `VolumeCheck`, at most `service.VOLUME_TTL` old."""
    volume_look: Callable[[], Awaitable[bool]] | None = None
    """A look at the volume begun after the call, never a cached answer (`VolumeCheck.fresh`): every round
    (`volume_pass`) and before every deletion decided because something is absent (`volume_gone`); None: `volume_ok`."""
    volume_away_at: Callable[[], float] = field(default_factory=lambda: _never_away)
    """When a look last found the volume away (`time.monotonic`), also a look that then mounted it back
    (`VolumeCheck.away_at`); `-inf`: never. `volume_gone` holds a deletion whose evidence was gathered since then."""
    alert: Callable[[WorkVm, int], Awaitable[None]] = field(default_factory=lambda: _no_alert)
    """Raises the alarm of a work VM that has not answered for `UNRESPONSIVE_SECONDS` (VM, seconds; HOT-45)."""
    guest_links: Callable[[], bool] = field(default_factory=lambda: _no_guest_links)
    """Whether the hub's device state names `guest_links` (ML-06, the switch `guest_hub_link`,
    `service.guest_links_named`): only then does the device call `guest_link`, `guest_states` and `guest_end`;
    absent (the switch off, an organization's own device, an older hub) it calls none of them. Default: no."""
    guest_links_unreadable: Callable[[], bool] = field(default_factory=lambda: _readable)
    """Whether the device state names `guest_links` with a value that is no boolean
    (`service.guest_links_unreadable`): `guest_links` is False then, and the change is logged as `decision_missing`
    (`WorkVms._guest_links_switch`). Default: never."""
    guest_link: Callable[[WorkVm], Awaitable[GuestGrant | None]] = field(kw_only=True)
    """The hub's link of the VM's guest (`POST /v1/device/guest-links`, ML-06): the stdin of `jobs.link_argv`, the
    single-use code and the hub's address the device hands to the VM once and keeps nothing of, with the end of the
    code's lifetime the hub named (`GuestGrant`, `service.HubLink`); None: the hub gives none (switch
    `guest_hub_link` off, an older hub). Required, with no default that would give no link silently while the switch
    is on (Review 2 of #2235 at fb6ceffa)."""
    guest_end: Callable[[WorkVm], Awaitable[None]] = field(kw_only=True)
    """Tells the hub that the VM was deleted, so its guest links end with it (`POST /v1/device/guest-links/end`, ML-06,
    D-2020-9: the key ends with the VM); called only while `guest_links` is named. Required, as `guest_link`."""
    guest_states: Callable[[], Awaitable[Mapping[str, GuestState]]] = field(kw_only=True)
    """The hub's state of the device's guest links per work VM ID (`GET /v1/device/guest-links`, ML-06): `live`,
    `pending` or `silent`, and whether the VM's guest signed in (`enrolled`); empty when the hub names none. Required,
    as `guest_link`."""
    image_tag: str | None = None
    """The source tag of the runner's own `images/` tree (`image.own_tag`, HOT-60); None: the image is not compared."""
    review_facts: full_suite.ReviewFacts | None = None
    """The hub's review facts of a head for the hold of a full suite (`review_records.read` with the runner's context,
    pull request records); None (a standalone harness without a hub): the comments decide."""
    slow_start: Callable[[str, int, str], Awaitable[None]] = field(default_factory=lambda: _no_slow_start)
    """Raises the alarm of a request that waited longer than `SLOW_QUEUE_SECONDS` (work VM ID or `none`, seconds,
    what held it back)."""
    wait_said: Callable[[str, str | None, float], None] = field(default_factory=lambda: _no_wait_said)
    """Hands on the hub's last word on an operation's start after each poll (operation ID, the hub's sentence or None
    when it waits no more, wall-clock time the wait ends): the pipeline tells the session (`Pipeline.vm_wait`)."""
    moves: moving.Moves = field(default_factory=moving.Moves)
    """The daemon's registry of moving tasks (`sessions.moving.moves_of`; default: one that closes nothing): a request
    of a task whose cut is being decided takes nothing (`WorkVms._held`), one of a leaving session ends `device_short`
    (`WorkVms._withdrawn_meanwhile`)."""
    device_name: Callable[[str], Awaitable[str | None]] = field(default_factory=lambda: _no_name)
    """The name of this device in an organization (its ID): the label of its `device.profile`, as `list_members`
    shows the device (`service.DeviceName`); None while it has none."""
    disk_measured: Callable[[int], Awaitable[diskfit.Figures | None]] = field(default_factory=lambda: _no_disk_measured)
    """The device's measured disk figures (`service.disk_measured_of`, `agent_runner.vm.diskfit`, #1855): free space
    per volume and what the disks there may still take, each pool entry with the GiB given; None: not measured."""
    footprints_mib: Callable[[Sequence[int]], Awaitable[Mapping[int, int]]] = field(
        default_factory=lambda: _no_footprints
    )
    """The RAM the VM of each of these slots holds, measured on the host and never asked of the guest
    (`service.footprints_of`); a slot it cannot tell is missing."""
    refresh_disk: Callable[[], Awaitable[int]] = field(default_factory=lambda: _no_refresh_disk)
    """Ask the slots' wrappers again for what their VM disks hold (`service.SlotAllocations.refresh`, #1855), outside
    every lock: the daemon task `workvm_disk`; the number of slots asked."""
    agent_pool_gib: Callable[[], Awaitable[int]] = field(default_factory=lambda: _no_agent_pool_gib)
    """The disk of the device's ready agent pool VMs (`vm.pool.Pool.ready_disk_gib`); only reported."""
    claim_agent_pool: Callable[[], Awaitable[Callable[[], Awaitable[None]] | None]] = field(
        default_factory=lambda: _no_agent_pool_claim
    )
    """Claim one ready agent pool VM for deletion on the hub's order (`vm.pool.Pool.claim_ready`, under the slot
    lock); its result finishes the deletion after the lock. None: no ready agent pool VM."""
    spawn: Callable[[WorkVm, Sequence[str]], Awaitable[Any]] = field(default_factory=lambda: _no_spawn)
    """Starts a long-lived process in a VM (the relay of a job's SSH agent socket, ADR-904 stage S1d); default: none."""
    audit: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None
    """Writes one runner audit row through the outbox (`vault.ssh`); None: none."""
    port_free: Callable[[int], bool] = field(default_factory=lambda: _port_free_always)
    """Nobody holds the local port now (`port_free` in production, `service.py`); default: always free."""
    default_cpus: Callable[[], int | None] = field(default_factory=lambda: _no_default_cpus)
    """The cores the hub names in the device state for a VM request that names no size (`vm_size.default_cpus` of the
    desired state, KONZEPT E-84 point 2); None: the hub names none."""
    test_rule: Callable[[], tests_rule.Rule | None] = field(default_factory=lambda: _no_test_rule)
    """The rule of the tests that run in a test VM of `test.run` (`test_rule.of` of the desired state, ADR-1594); None:
    the hub names none and nothing is checked; `test_rule.RuleMissing` for a value in another form."""
    work_max_cpus: Callable[[], work_cap.Cap | None] = field(default_factory=lambda: _no_work_cap)
    """The hub's cap of the work VMs of the scopes it names (`work_cap.of` of the desired state, ADR-1836); None: the
    hub names none and the class table applies; `work_cap.CapMissing` for a value in another form. Read at every
    check, so a switch the hub flips reaches the next start, resume and job."""
    reports_purpose: Callable[[], bool] = field(default_factory=lambda: _no_purpose)
    """The hub takes the purpose of a work VM in its metric samples (`report_vm_purpose` of the desired state,
    ADR-1836 section 4); default: no."""
    reports_assignment: Callable[[], bool] = field(default_factory=lambda: _no_purpose)
    """The hub takes the assignment of a work VM in its metric samples (`report_vm_assignment` of the desired state,
    contracts/changes/FLEET-ASSIGNMENT.md); default: no."""
    reports_job_disk: Callable[[], bool] = field(default_factory=lambda: _no_purpose)
    """The hub takes the disk record of a job with its timeline (`report_job_disk` of the desired state,
    contracts/changes/JOB-DISK.md); default: no."""
    names_scope: Callable[[], bool] = field(default_factory=lambda: _no_purpose)
    """The hub takes the scope of a work start and names it in the orders of a placement (`work_start_scope` of the
    desired state, `work_cap.names_scope`); default: no. Read at every poll, so a hub that comes with it reaches the
    next one."""
    run_lifetime: Callable[[], lifetime.Policy | None] = field(default_factory=lambda: _no_run_lifetime)
    """The hub's lifetime of a test or CI VM (`lifetime.of` of the desired state, ADR-1849); None: the hub names none
    and nothing changes; `lifetime.PolicyMissing` for a value in another form (`WorkVms.run_lifetime`)."""
    run_files: Callable[[], resultfiles.Policy | None] = field(default_factory=lambda: _no_run_files)
    """The hub's limits of the result files of a test run (`resultfiles.of` of the desired state, ADR-2488); None: the
    hub names none and a run that names files is refused; `resultfiles.PolicyMissing` for a value in another
    form."""
    monotonic: Callable[[], float] = time.monotonic
    """The host's monotonic clock of the allocation of a VM (`allocated_at`, ADR-1849)."""
    base_disk_gib: Callable[[str], Awaitable[int]] = field(default_factory=lambda: _no_base_disk)
    """The disk in GiB of a slot's clone base of the image (`service.Bases.disk_gib`: read off the event loop, once per
    image), which a clone of fewer cores keeps (`_clone_gib`); 0: unknown (self mode), the clone's disk is then read
    from Lima before it (`_clone_disk`). Asked before `slot_lock` is taken."""
    clear_templates: Callable[[int], Awaitable[None]] = field(default_factory=lambda: _no_templates)
    """Removes the templates of the slot's clone bases a crashed daemon left (`service.Bases.clear_templates`), once at
    the start of the daemon (`reconcile`) under the slot's base lock. Default: there are none."""
    warm_pool: Callable[[], bool | None] = field(default_factory=lambda: _no_warm_pool)
    """Whether the hub's device state names warm reserve VMs (`vm.pool.warm_pool_named`, ADR-1824): True keeps
    `Settings.pool_size` ready entries, False keeps none and gives back those there are, None (no device state yet)
    holds the pool as it is. Default: False, work VMs only on demand."""
    warm_pool_unreadable: Callable[[], bool] = field(default_factory=lambda: _readable)
    """Whether the device state names `warm_pool` with a value that is no boolean (`vm.pool.warm_pool_unreadable`):
    `warm_pool` is False then, and the change is logged as `decision_missing`. Default: never."""
    checkpointed: Callable[[Sequence[str], datetime | None], Awaitable[bool]] = field(
        default_factory=lambda: _not_checkpointed
    )
    """The newest checkpoint of each of these sessions is complete (`contexts.store.checkpoint_holds` names no hold)
    and, with a time, was taken after it (`contexts.store.saved_since`): only then is the VM of a suspended session
    given back (`WorkVms.give_back_pass`). Default: no."""


async def _not_checkpointed(_session_ids: Sequence[str], _since: datetime | None) -> bool:
    return False


def _readable() -> bool:
    return False


def _no_guest_links() -> bool:
    return False


def _asks_nowhere() -> bool:
    return False


def _no_default_cpus() -> int | None:
    return None


def _no_warm_pool() -> bool | None:
    return False


def _no_test_rule() -> tests_rule.Rule | None:
    return None


def _no_run_lifetime() -> lifetime.Policy | None:
    return None


def _no_run_files() -> resultfiles.Policy | None:
    return None


def _no_work_cap() -> work_cap.Cap | None:
    return None


def _no_purpose() -> bool:
    return False


def _browse_answer(view: JobView) -> dict[str, Any]:
    """The JSON line the browse helper prints last (an object), or an empty answer."""
    for line in reversed(view.output.strip().splitlines()):
        if line.startswith("{"):
            with contextlib.suppress(ValueError):
                return cast(dict[str, Any], json.loads(line))  # a JSON text that starts with "{" is an object
    return {}


class NoBoundary(LimaError):
    """The start of a new VM was refused because the network boundary does not hold (`WorkVms._asked_start`)."""


class CallFailed(Exception):
    """A tool call that ends with a tool error (`mcp/objects.json#/$defs/tool_error`)."""

    ran: bool | None = False
    """Of a call on another device: whether its command ran; False until its start was sent, None: not known."""
    unheard: Callable[[], None] | None = None
    """Called when the session did not get this error, because its guest waited no longer or could not be reached
    (`journal.Calls`): keeps the error for the next call. None: the error is worth nothing to a later call."""

    def __init__(self, error: str, message: str) -> None:
        super().__init__(error)
        self.error = error
        self.message = message


class ExportTooLarge(CallFailed):
    """The files of an export are above the guest's limit: the same files stay too large however often it is tried."""


class CommandLost(CallFailed):
    """The device of a placed VM gave no answer about the start of a command, or about one that had started (ML-18): the
    tool error says once whether it ran, did not run or may have run, and never asks to try again what may have run.
    `job_id`: its job, to be asked for while its VM may still run; None: its VM ended there."""

    def __init__(self, ran: bool | None, job_id: str | None) -> None:
        if job_id is not None:
            message = UNANSWERED[ran].format(job_id=job_id)
        else:
            check = "" if ran is False else " Check what it did outside the work VM before you run it again."
            message = f"{COMMAND[ran]}: {VM_ENDED}{check} {NEW_VM}"
        super().__init__("unavailable", message)
        self.ran = ran


@dataclass(frozen=True)
class Unheard:
    """A failure of a VM its session did not get, for the next call: its message, when the opening or the start that
    failed began and when it failed (`time.monotonic`). Both times stay when telling it fails again."""

    message: str
    began: float
    failed: float


@dataclass
class TaskVolumes:
    """What this process knows of the task volumes of its VMs (ADR-776 section 4, `WorkVms.open_volume`)."""

    plain: set[str] = field(default_factory=set)
    """VMs whose helper has no `crypt` (an older work image): their task writes on the VM's disk as before."""
    opened: set[str] = field(default_factory=set)
    """VMs whose task volume this process opened since their last start; a resume forgets it, so the first call after
    it opens the volume again whatever the tool (`WorkVms.volume_ready`)."""
    since: dict[str, float] = field(default_factory=dict)
    """Per VM: when its newest successful opening or its newest resume began (`time.monotonic`). A failure of an opening
    that began before says nothing of the volume as it is now (`outdated`)."""
    ended: dict[str, float] = field(default_factory=dict)
    """Per VM: when an opening last ended, open or failed (`time.monotonic`): a failure from before is not the newest
    word on the volume, so it is not kept (`keep`)."""
    unheard: dict[str, Unheard] = field(default_factory=dict)
    """Per VM: the newest failure of an opening its session did not get (`WorkVms._volume_for_call`)."""

    def open(self, workvm_id: str, began: float) -> None:
        """An opening that began at `began` succeeded."""
        self.opened.add(workvm_id)
        self.unheard.pop(workvm_id, None)
        self.since[workvm_id] = max(began, self.since.get(workvm_id, began))
        self.ended[workvm_id] = time.monotonic()

    def closed(self, workvm_id: str) -> None:
        """The VM starts again: its volume is closed, and nothing said of it before counts any more."""
        self.opened.discard(workvm_id)
        self.unheard.pop(workvm_id, None)
        self.since[workvm_id] = time.monotonic()

    def outdated(self, workvm_id: str, began: float) -> bool:
        """Whether a later opening than the one that began at `began` succeeded, or the VM started again since."""
        return self.since.get(workvm_id, began) > began

    def fails(self, workvm_id: str, began: float) -> float:
        """The opening that began at `began` failed now, which its own call or request says: an older failure still kept
        is told no more, unless this one is `outdated` itself. The time of the failure."""
        now = time.monotonic()
        if not self.outdated(workvm_id, began):
            self.unheard.pop(workvm_id, None)
            self.ended[workvm_id] = now
        return now

    def keep(self, workvm_id: str, failure: Unheard) -> None:
        """The session did not get `failure`: kept, unless it is outdated or another opening ended after it."""
        if not self.outdated(workvm_id, failure.began) and self.ended.get(workvm_id, failure.failed) <= failure.failed:
            _keep(self.unheard, workvm_id, failure)

    def forget(self, workvm_id: str) -> None:
        """A deleted VM leaves everything here (`WorkVms._remove`)."""
        self.plain.discard(workvm_id)
        self.opened.discard(workvm_id)
        self.since.pop(workvm_id, None)
        self.ended.pop(workvm_id, None)
        self.unheard.pop(workvm_id, None)


def _keep(kept: dict[str, Unheard], workvm_id: str, failure: Unheard) -> None:
    """Keep the failure for the next call of the VM, for `UNCLAIMED_SECONDS` since it happened (`_kept`); what is older
    goes, also of VMs nobody calls any more."""
    kept[workvm_id] = failure
    for other in [other for other, one in kept.items() if time.monotonic() - one.failed > UNCLAIMED_SECONDS]:
        del kept[other]


def _kept(kept: dict[str, Unheard], workvm_id: str) -> Unheard | None:
    """What is kept for the next call of the VM, taken out; None when it is too old."""
    found = kept.pop(workvm_id, None)
    return found if found is not None and time.monotonic() - found.failed <= UNCLAIMED_SECONDS else None


def _resume_failure(failed: OperationFailed) -> Unheard:
    """A resume that failed now. When it began does not matter: a newer one ends it (`WorkVms._resume_refused`)."""
    now = time.monotonic()
    return Unheard(f"{RESUME_FAILED}{failed.message}", now, now)


class UnheardStore:
    """The failures kept for the next call, by kind (`volume`: `TaskVolumes.unheard`, `resume`: `Resumes.unheard`), in
    the runner's store (`runner.workvm_unheard`), so a restart of the runner drops none. The memory decides and the
    store follows it: what the memory took, dropped or finds too old goes there as well. The first `save` of a process
    reads what the one before left; what this process already knows better, by a later opening or start, stays out.
    The store has the wall clock's time of a failure, because `time.monotonic` means nothing to the next process."""

    def __init__(
        self, deps: Deps, kinds: Mapping[str, tuple[dict[str, Unheard], Callable[[str, Unheard], None]]]
    ) -> None:
        self.deps = deps
        self.kinds = kinds
        """Per kind: what is kept per VM, and what keeps a failure there unless it is outdated."""
        self.stored: dict[tuple[str, str], Unheard | None] | None = None
        """What the store holds per VM and kind; None: not read yet. A failure that is None may be there or not: a write
        of it runs, or ended without a clear outcome, so the next `save` writes or deletes it again."""
        self.began = time.monotonic()
        """What the process before left failed before this, whatever the wall clock did meanwhile, so every opening and
        start of this process is newer."""
        self.removed: set[str] = set()
        """The VMs deleted while a first read runs: it may have fetched their failures already, and takes none. Empty
        once it ended or failed: a later one leaves out every VM deleted before it (`records.unheard_read`)."""
        self.lock = asyncio.Lock()
        self.saves: set[asyncio.Task[None]] = set()

    async def save(self) -> None:
        """Bring the store to what the memory keeps, within `DEVICE_SECONDS`, a write in flight included. A store that
        fails costs no call its answer: it is logged, and the next `save` tries again."""
        if self.stored == self._wanted():
            return
        try:
            async with asyncio.timeout(DEVICE_SECONDS), self.lock:
                await self._follow()
        except Exception as error:  # the store's failure or any other: the call goes on
            self.deps.log(f"runner.workvm unheard_store_failed {describe(error)}")

    def soon(self) -> None:
        """`save` beside the caller, which waits for no store; a stop of the daemon gives it its time (`TEARDOWN`)."""
        if self.stored != self._wanted():
            task = asyncio.create_task(self._beside(), name=f"{TEARDOWN}unheard failures")
            self.saves.add(task)
            task.add_done_callback(self.saves.discard)

    def remove(self, workvm_id: str) -> None:
        """The VM was deleted and the memory forgot its failures: the store does too, also when a first read runs."""
        if self.stored is None and self.lock.locked():  # a first read runs
            self.removed.add(workvm_id)
        self.soon()

    async def _beside(self) -> None:
        """`save` for `soon`: its time begins only after the write before it, which may have used up its own."""
        async with self.lock:
            try:
                async with asyncio.timeout(DEVICE_SECONDS):
                    await self._follow()
            except Exception as error:  # as in `save`
                self.deps.log(f"runner.workvm unheard_store_failed {describe(error)}")

    async def _follow(self) -> None:
        """Write to the store what differs from the memory; the caller holds the lock."""
        if self.stored is None:
            try:
                self.stored = {**await self._recalled()}
            finally:
                self.removed.clear()
        stored, wanted = self.stored, self._wanted()
        gone = [key for key in stored if key not in wanted]
        new = {key: one for key, one in wanted.items() if stored.get(key) != one}
        if gone or new:
            now, clock = self.deps.now(), time.monotonic()
            at = {key: now - timedelta(seconds=clock - one.failed) for key, one in new.items()}
            kept = {key: (one.message, at[key]) for key, one in new.items()}
            self.stored = {**stored, **dict.fromkeys([*gone, *new])}  # not known until the write is confirmed
            await records.unheard_write(self.deps.db, gone, kept)
        self.stored = {**wanted}

    def _wanted(self) -> dict[tuple[str, str], Unheard]:
        """What the memory keeps and is not too old."""
        oldest = time.monotonic() - UNCLAIMED_SECONDS
        return {
            (workvm_id, kind): one
            for kind, (kept, _) in self.kinds.items()
            for workvm_id, one in kept.items()
            if one.failed >= oldest
        }

    async def _recalled(self) -> dict[tuple[str, str], Unheard]:
        """What the store holds, taken into the memory as well unless that knows better or the VM was deleted."""
        now, clock = self.deps.now(), time.monotonic()
        rows = await records.unheard_read(self.deps.db, since=now - timedelta(seconds=UNCLAIMED_SECONDS), until=now)
        found: dict[tuple[str, str], Unheard] = {}
        for (workvm_id, kind), (message, at) in rows.items():
            failed = min(clock - (now - at).total_seconds(), self.began)
            found[workvm_id, kind] = Unheard(message, failed, failed)
            kept, keep = self.kinds[kind]
            if workvm_id not in kept and workvm_id not in self.removed:
                keep(workvm_id, found[workvm_id, kind])
        return found


@dataclass(frozen=True)
class Identity:
    """Where an event of a work VM belongs: organization, workgroup, task and session (header of 11 section 8)."""

    org_id: str
    wg_id: str
    task_id: str
    session_id: str


@dataclass
class Run:
    """A job the runner started and has not yet seen ended."""

    identity: Identity
    workvm_id: str
    command: str
    started_at: datetime
    unsure_until: datetime | None = None
    """Set while it is not known whether the job started: its start is on its way to another device or got no answer.
    It is known once the VM names the job; a VM that does not name it after this time never got it (`WorkVms._wait`)."""


@dataclass
class Older:
    """A VM that may still run a job from before this daemon (`WorkVms.older_job`): the last answer (`runs`, None before
    the first one), the question under way, and when the last one began (`time.monotonic`)."""

    vm: WorkVm
    runs: bool | None = None
    question: asyncio.Task[None] | None = None
    asked: float = -math.inf


@dataclass(frozen=True)
class Ended:
    """A job that was still running when the runner deleted or stopped its VM (`WorkVms.lost_jobs`): a later
    `workvm_output` or `workvm_kill` of the job names why (`JOB_ENDED`) instead of "no work VM"."""

    workvm_id: str
    task_id: str
    action: str
    """`deleted` or `stopped`."""
    reason: str
    by: str | None = None
    """The session whose `workvm.release` deleted the VM."""
    lost: bool = False
    """The VM ended on another device or that device gave no word on the job, or the job's start got no answer: whether
    the job still ran then is not known."""

    def message(self, job_id: str) -> str:
        if self.lost:
            return JOB_LOST.format(job_id=job_id, workvm_id=self.workvm_id)
        by = "" if self.by is None else f", released by session {self.by}"
        return JOB_ENDED.format(job_id=job_id, workvm_id=self.workvm_id, action=self.action, reason=self.reason, by=by)


class InUse(Exception):
    """A VM to be replaced by a larger one has a call or a job in progress, or is starting or being removed: it stays
    (`delete(..., unless_busy=True)`, ADR-390)."""


@dataclass(frozen=True)
class Look:
    """What a caller saw before it asked a VM for its jobs, to end the VM only if that still holds (`retire`)."""

    uses: int
    """`WorkVms.uses` of the VM then: a call that began or ended since may have started a job the look missed."""
    paused: bool = False
    """The VM goes because its session is suspended: it stays once a working session may use it."""
    idle: bool = False
    """The VM goes because nothing used it for the idle time: it stays once its last use is newer."""
    unused: bool = False
    """The VM gives way because it is `WorkVms._unused`: it stays once it is not, as when its session is resumed."""


@dataclass(frozen=True)
class TooSmall:
    """The VM of a call's scope is smaller than the declaration of the call's script needs (`_call_vm`)."""

    vm: WorkVm


@dataclass
class Starting:
    """An implicit start in progress (`WorkVms.starting`): the shape of the VM about to start, the task that
    starts it, its ticket in the capacity queue once it waits there, and the failure sentence once it
    failed."""

    vm: WorkVm
    task: asyncio.Task[WorkVm] = field(init=False)
    ticket: str | None = None
    failure: str | None = None
    resized: bool = False
    """Cancelled because a call needs a larger VM (ADR-390): what it left goes with reason `resized`."""
    ended: str | None = None
    """The teardown reason of a cancellation for another cause (`_cancel_starts`): `released` when its session gave its
    own scope up (`workvm.release`, or `workvm.request` of the task VM); else what it left goes with reason `failed`."""
    given_up: bool = False
    """Cancelled because its scope was given up (release, request of the task VM, session end, task close), not for a
    larger start: a call resizing it answers the cancellation and starts the scope no more (`_implicit`)."""
    credentials: bool = False
    """A call that waits for it names a vault item or an SSH key (`WorkVms.obtain`)."""


@dataclass
class ExecMirrors:
    """The mirrors of `workvm_exec` that may outlast their call (`WorkVms._push_within`, HOT-60)."""

    background: set[asyncio.Task[dict[str, int]]] = field(default_factory=set)
    """Every mirror still running."""
    pushing: dict[tuple[str, str], asyncio.Task[dict[str, int]]] = field(default_factory=dict)
    """The mirror in flight per (work VM, session): a repetition joins it."""
    answered: set[asyncio.Task[dict[str, int]]] = field(default_factory=set)
    """Mirrors whose call answered `MIRRORING` before they ended."""
    unclaimed: dict[tuple[str, str], tuple[dict[str, int], float, str]] = field(default_factory=dict)
    """Per (work VM, session): the result of such a mirror once it ended, when (`time.monotonic`), and the command of
    the call that began that mirror."""
    commands: dict[asyncio.Task[dict[str, int]], str] = field(default_factory=dict)
    """Per mirror still running: the command of the call that began it (a repetition is the same command)."""

    def owed(self, key: tuple[str, str], command: str) -> bool:
        """A mirror of (work VM, session) that a call of `command` answered `MIRRORING` for runs or waits for its
        repetition: the repetition starts on it, whatever its `sync` and whatever another session did meanwhile. A
        mirror whose call has not answered yet is not owed (a concurrent call with `sync: none` does not wait)."""
        running = self.pushing.get(key)
        if running is not None and running in self.answered and self.commands.get(running) == command:
            return True
        kept = self.unclaimed.get(key)
        return kept is not None and kept[2] == command and time.monotonic() - kept[1] <= UNCLAIMED_SECONDS


@dataclass
class Resumes:
    """The resumes of VMs on another device, which may outlast the tool call that began them
    (`WorkVms._resume_within`)."""

    running: dict[str, asyncio.Task[WorkVm | None]] = field(default_factory=dict)
    """The resume in flight per VM: a later call or request joins it."""
    waiting: Counter[str] = field(default_factory=Counter)
    """How many calls and requests wait for the resume of the VM."""
    told: set[asyncio.Task[WorkVm | None]] = field(default_factory=set)
    """Resumes in `running` whose failure a waiting call took before `WorkVms._resume_done` ran."""
    unheard: dict[str, Unheard] = field(default_factory=dict)
    """Per VM: the failure of a resume no session got."""


_START: ContextVar[Starting | None] = ContextVar("workvm_start", default=None)
"""The implicit start the current asyncio task runs (set by `WorkVms._start`), so the queue can name its ticket."""


@dataclass
class StartTimes:
    """Counters of the VM starts of this runner (in memory; a restart starts them at 0, 08-monitoring.md section 3)."""

    starts: int = 0
    cold: int = 0
    seconds: dict[str, float] = field(default_factory=lambda: dict.fromkeys(START_PHASES, 0.0))
    failures: int = 0
    """Starts that failed in Lima or in the ready check (new VM, stopped VM, pool entry; HOT-42)."""
    slow: int = 0
    """Starts that waited longer than `SLOW_QUEUE_SECONDS` in the queue (the alarm `workvm_start_wait`)."""


Emit = Callable[[Identity, str, Mapping[str, Any]], Awaitable[None]]


async def _no_spawn(_vm: WorkVm, _argv: Sequence[str]) -> Any:
    raise WorkVmError("workvm_unavailable")


def _vault_checks(arguments: Mapping[str, Any]) -> None:
    """The formal checks of a `workvm_exec`'s vault items (ADR-904 stage S1c) and SSH keys (stage S1d) before any VM is
    used: `CallFailed` `params_invalid` with the reason; the socket's variable of `ssh_keys` is the platform's."""
    if arguments.get("vault"):
        try:
            vault_vm.check(arguments["vault"], arguments.get("env", []))
        except CheckFailed as refused:
            raise CallFailed("params_invalid", str(refused.message)) from None
    if arguments.get("ssh_keys"):
        named = [*arguments.get("env", []), *arguments.get("vault", [])]
        if any(str(entry["name"]) == SSH_SOCKET for entry in named):
            raise CallFailed("params_invalid", SSH_CLASH)


def _names_credentials(arguments: Mapping[str, Any]) -> bool:
    """Whether a tool call names a vault item or an SSH key (`workvm_exec` alone takes them)."""
    return bool(arguments.get("vault") or arguments.get("ssh_keys"))


async def _no_emit(_identity: Identity, _kind: str, _body: Mapping[str, Any]) -> None:
    return None


def _never(_org_id: str) -> bool:
    return False


async def _in_place() -> bool:
    return True


def _never_away() -> float:
    return -math.inf


def _port_free_always(_port: int) -> bool:
    return True


async def _no_base_disk(_image: str) -> int:
    return 0


async def _no_templates(_slot: int) -> None:
    return None


def port_free(port: int) -> bool:
    """Nobody listens on `127.0.0.1:port` now: a probe binds it as Lima's host agent will (`SO_REUSEADDR`, as Go's
    listeners set it, so a connection in `TIME_WAIT` does not count) and closes it at once."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _always() -> bool:
    return True


async def _idle_cpu() -> float:
    return 0.0


async def _no_alert(_vm: WorkVm, _seconds: int) -> None:
    return None


async def _no_slow_start(_target: str, _seconds: int, _held_back: str) -> None:
    return None


def _no_wait_said(_operation_id: str, _said: str | None, _end: float) -> None:
    return None


async def _no_name(_org_id: str) -> str | None:
    return None


async def _no_disk_measured(_pool_gib: int) -> diskfit.Figures | None:
    return None


async def _no_footprints(_slots: Sequence[int]) -> Mapping[int, int]:
    return {}


async def _no_refresh_disk() -> int:
    return 0


async def _no_agent_pool_gib() -> int:
    return 0


async def _no_agent_pool_claim() -> Callable[[], Awaitable[None]] | None:
    return None


class WorkVms:
    outdated: str | None = None
    """The `ready` work image when it is outdated and its alarm was logged (HOT-60, `image_check`), else None."""
    alarms: set[asyncio.Future[None]]
    """Alarms of slow starts being raised (`_slow_start`, kept until they end)."""

    @cached_property
    def mirrors(self) -> ExecMirrors:
        """The mirrors of `workvm_exec` that may outlast their call (`_push_within`, HOT-60)."""
        return ExecMirrors()

    @cached_property
    def ssh_agents(self) -> sshagent.SshAgents:
        """The SSH agent connections of the jobs (ADR-904 stage S1d, `_ssh`)."""
        link = sshagent.Link(
            spawn=self.deps.spawn,
            audit=self.deps.audit,
            log=self.deps.log,
            job_over=self._job_over,
            may_use=self.credentials_allowed,
        )
        return sshagent.SshAgents(link)

    async def _job_over(self, vm: WorkVm, job_id: str) -> bool:
        """Whether the job reached its end, asked from its VM (`workvm-job wait` without waiting); False for a job still
        running and for a VM that does not answer as expected (it went, its channel broke)."""
        try:
            answer = await self.deps.shell_for(vm)(
                jobs.wait_argv(job_id, None, 1, 0), stdin=None, timeout=10.0, limit=jobs.HEADER_LIMIT + 1
            )
            return jobs.parse_piece(answer, limit=1).state != "running"
        except WorkVmError:
            return False

    step_failures = 0
    """Steps of the passes that failed unexpectedly since the daemon started (`_step`, `_delete_orphan`: every line
    `runner.workvm step_failed`; in memory, a restart starts at 0; `agent_runner_workvm_step_failures_total`, alert
    `agent-runner-workvm-steps-failing`)."""
    ended_through: datetime | None = None
    """The time of the last sampling round that reported the work VMs whose deletion was confirmed before it
    (`metrics.workvm._ended`, ADR-1836 section 4, task 01a297b9); None before the first round of this process."""
    lost_jobs: dict[str, Ended]
    """The jobs that were still running when the runner deleted or stopped their VM (at most `ENDED_JOBS_KEPT`, in
    memory: a restart keeps the VMs and their jobs, `reconcile`)."""
    volume_held = False
    """The slot pass is held because the volume of the slot homes is not in place (`slot_pass`, logged once)."""
    reconcile_held = False
    """The start reconciliation is held for the same reason (`reconcile`, logged once)."""

    def __init__(self, deps: Deps) -> None:  # noqa: PLR0915 - one statement per piece of the manager's state
        self.deps = deps
        self.space_short = False
        """The last `space_pass` found no room for a further start beside the reserve."""
        self.pool_gib = deps.settings.sizes[POOL_CPUS][2]
        self.base_gib = 0
        """The disk of the clone base of the current work image as last asked (`_clone_disks`); 0 before that."""
        """The disk a pool entry holds: a pool clone of the current image's base (`_clone_disks`, set before every
        pool fill and every disk check), until then that of the pool's cores; the disk sums count each entry with it
        (`_disk_fits`, `Deps.disk_measured`, `slot_state`, `capacity.usage`)."""
        self.locks: dict[str, asyncio.Lock] = {}
        self.queue: list[Waiter] = []
        # Cancellation handles only. No ordering or memory is reserved while the hub holds a ticket.
        self.hub_calls: dict[str, Waiter] = {}
        self.released = asyncio.Event()
        """Set (and replaced) when a slot, RAM or a place in the queue became free: the waiting requests look now."""
        self.last_call: dict[str, datetime] = {}
        self.calls, self.resuming, self.requesting = Counter[str](), Counter[str](), Counter[tuple[str, str]]()
        """Tool calls in progress per work VM (a VM with a call in progress is not idle); the starts in flight per work
        VM until their caller has the VM (`_resuming`: a resume of a stopped VM from the queue on, a call waiting in
        `_implicit` until it counts itself in `calls`); and the explicit `workvm.request`s that obtain a new VM, per
        scope (`("task", task_id)` or `("session", session_id)`, `_requesting`), from before the queue until the
        request answered."""
        self.uses = Counter[str]()
        """How often a use of a work VM began or ended, counted with `calls` (`_use_begins`, `_use_ends`): unlike
        `calls` and `last_call` it also tells of a use that began and ended between two looks (`Look`). Its entry goes
        with the VM (`_remove`), and a use that outlives its VM brings none back."""
        self.runs: dict[str, Run] = {}
        self.job_calls = Counter[str]()
        """Calls under way per session that may start a job (`IMPLICIT_TOOLS`), from before their first wait: a job is
        in `runs` only once its VM started it, and its call in `calls` only once it has its VM (`under_way`)."""
        self.ending: dict[str, str] = {}
        """The sessions that end for a move of their workgroup VM, each with its task (`end_begins`): no job starts for
        them any more, and the task VM does not go with their end while a job runs in it (`_held_for_jobs`). Each leaves
        with its teardown (`session_ended`), and one that ended without one with the slot pass (`_forget_ended`)."""
        self.unsure: dict[str, str] = {}
        """Those of `ending` whose end may not have begun, each with the child whose row says it (`end_unsure`)."""
        self.marking = asyncio.Lock()
        """One writer at a time for the mark of `ending` on the rows of the VMs (`end_marks`, `_release_unneeded`,
        `_restore`)."""
        self.older: dict[str, Older] | None = None
        """The VMs that may still run a job from before this daemon, by ID (`older_job`); None before the first look."""
        self.older_looked = -math.inf
        """When `older_vms` last looked which of them still run (`time.monotonic`)."""
        self.slot_lock = deps.admission.lock
        """The device's one transaction (`Admission.lock`, shared with the workgroup VMs): held from choosing a free
        slot to inserting its row (work VM or pool entry)."""
        self.pool_wanted = asyncio.Event()
        """Set when a pool entry was assigned: the daemon task refills the pool at once (`tasks.py`)."""
        self.warm_seen: str | None = None
        """The state of the hub's `warm_pool` (`on`, `off`, `unknown` or `unreadable`, `vm.pool.warm_pool_state`) the
        last `pool_pass` saw (ADR-1824), so each change is logged once as `runner.workvm warm_pool state=<state>`
        (`unreadable` with `cause=decision_missing`); None before the first pass."""
        self.captures: dict[str, set[asyncio.Task[None]]] = {}
        """The memory-timeline sends of ended jobs per work VM (its teardown waits for them)."""
        self.mirror_locks: dict[tuple[str, str], asyncio.Lock] = {}
        """One lock per (work VM, session): its mirrors run one after the other (`push`)."""
        self.starting: dict[tuple[str, str], Starting] = {}
        """Implicit starts in flight per scope (`_start_key`)."""
        self.start_failed: dict[tuple[str, str], Starting] = {}
        """The last failed implicit start per scope that no waiting call saw: its failure goes once to the next call."""
        self.resumes = Resumes()
        self.base_locks: dict[int, asyncio.Lock] = {}
        """Per slot: held while a clone is made from the slot's base and while its bases are deleted (`_base_lock`)."""
        self.guarding = False
        """A round of the network guard ends VMs and has not renewed every keep time yet (`guard_pass`)."""
        self.parked_deleting: set[str] = set()
        """Stopped VMs being deleted while another VM holds their slot (`_mark_deleting`): their resume waits."""
        self.places: dict[tuple[str, str], Place] = {}
        """The place in the queue per task or session (`_place`): kept over a time-out until the next request."""
        self.start_times, self.alarms, self.lost_jobs = StartTimes(), set(), {}
        self.silent: dict[str, datetime] = {}
        """Per running work VM: since when it has not answered (HOT-45; `heard`, `unheard`, `health_pass`)."""
        self.alerted: set[str] = set()
        """The VMs whose alarm is raised (once per silence)."""
        self.linked: set[str] = set()
        """The running VMs that hold a guest link (ML-06, `health_pass`): handed over in an ask that answered, and kept
        while the hub's state read names an enrolled link of the VM; one the hub names no such link of holds none."""
        self.no_guest_link: set[str] = set()
        """The running VMs whose work image has no `workvm-guestlink` (`jobs.NO_GUEST_LINK`): handed no code while they
        run, asked with `list` like every VM (Review 2 of #2336 at 96e306d8)."""
        self.no_link_route: set[str] = set()
        """The running VMs whose link the hub answered it has no route for (`404`, `service.HubLink.guest_link` None:
        the switch went off at the hub, or an older hub): asked for no link again while they run, whatever the hub's
        state read names of them, as such a hub names none (Review 2 of #2336 at 245e78c6)."""
        self.code_until: dict[str, datetime] = {}
        """Per running VM the end of the lifetime the hub named for the last code the device handed into an ask of it
        (`GuestGrant.expires_at`, `_ask`): no further code is asked for the VM before it, so a VM whose guest cannot
        sign in costs at most one code per code lifetime (Review 1 of #2336 at aa314625). The device's own wall clock
        (`Deps.now`) decides that the hub's end has passed (`_code_pending`); the hub took the signed request that gave
        the code only with the device's time within `agent_hub.auth.gate.TIME_WINDOW_SECONDS` of its own, so the wait
        differs from the code's lifetime by at most that window either way (Review 1 of #2336 at 7b5fdb60). Kept only
        for running VMs, dropped once the hub names an enrolled link of the VM, once the end passed and with the VM's
        deletion."""
        self.asked: dict[str, datetime] = {}
        """Per running VM the time it last answered an ask of the health pass itself (ML-06: a VM the hub reads `live`
        is asked again the hub's `GuestState.own_ask_max_s` after it; a failed ask removes the time, so the VM is asked
        at every pass)."""
        self.guest_ends: set[asyncio.Task[None]] = set()
        """The ends of deleted VMs' guest links (ML-06, `_end_guest_link`), each a task of its own beside the deletion
        and the health pass - its first send and every send the hub asked for again later - kept until it is done."""
        self.link_after: datetime | None = None
        """The time before which the device asks the hub for no new guest link: the hub refused one with a delay
        (`hub_delay` of the refusal, `_guest_link`); None: it named none."""
        self.guest_links_seen = "off"
        """The state of the hub's `guest_links` (`on`, `off` or `unreadable`) the last health pass saw, so each change
        is logged once as `runner.workvm guest_links state=<state>` (`unreadable` with `cause=decision_missing`), as
        `warm_seen` for `warm_pool`; it starts at `off`, the state of every device whose hub names no links."""
        self.own_ask_seen: str | None = None
        """How the hub's last read of the links named `own_ask_max_s` (`named`, `missing` or `unreadable`), so each
        change is logged once as `runner.workvm own_ask_max_s state=<state>` (`missing` and `unreadable` with
        `cause=decision_missing`); None before the first read that named a link."""
        self.allocated: dict[str, float] = {}
        """Per VM of a test or CI scope (`lifetime.SCOPES`): when it was allocated, on the host's monotonic clock
        (`Deps.monotonic`) - its row inserted with a slot, or a ready pool entry assigned - until it is deleted
        (`allocated_at`, ADR-1849)."""
        self.kept_runs: set[str] = set()
        """The VMs of the test runs (`TestRuns.reconcile`) and CI checks (`checkkeep.spare`) that go on after a restart
        of the daemon: the work VM reconciliation takes them up instead of deleting them (`_adoptable`); until the VM
        is deleted."""
        self.kept_checks: dict[str, datetime] = {}
        """The end of the time of each VM of a CI check in `kept_runs` (`checkkeep.untaken_pass`)."""
        self.resume_failures: dict[str, int] = {}
        """Failed starts in a row of a stopped VM that was kept with its disk (`_keep_stopped`, HOT-42)."""
        self.unavailable: set[str] = set()
        """The VMs of a slot beyond the count whose `slot_unavailable` is logged (`_remove`, HOT-57)."""
        self.enlarged: dict[str, int] = {}
        """Per VM begun in place of a smaller one: that one's cores, until its first job records `enlarged`
        (ADR-390)."""
        self.claimed: set[str] = set()
        """The VMs of `enlarged` whose first job is being started by a call: a concurrent job is not the first one."""
        self.volumes = TaskVolumes()  # the task volumes of the VMs (ADR-776 section 4)
        self.reports = UnheardStore(
            deps,
            {
                "volume": (self.volumes.unheard, self.volumes.keep),
                "resume": (self.resumes.unheard, self._keep_resume),
            },
        )
        self.nothing_unsaved: set[str] = set()
        """The stopped VMs that held nothing their session's workspace lacks when they were stopped (`stop`,
        `_unsaved`); a resume forgets it. In memory: after a restart of the runner a VM stopped before is kept as long
        as any stopped one."""
        self.baselines: dict[str, unsaved.Baseline] = {}
        """Per VM what the workspaces hold of its `/workspace` (`_mirror`, `_sync`); in memory, as `nothing_unsaved`."""
        self.started_since: set[str] | None = None
        """The instances whose start was asked for since the guard began (`_guard_all`; None: it does not run). Each was
        asked for before a look that found the boundary back (`_ask_start`), so the guard leaves it alone."""
        self.guard_deletions: dict[str, asyncio.Task[bool]] = {}
        """The deletions the guard began (`_deletion`), by VM; one that outlives its round goes on in the next."""
        self.guard_ends: dict[str, asyncio.Task[bool]] = {}
        """The ends by force of the VMs the guard deletes (`_end_now`), by VM; one that hangs goes on in the next round,
        so none holds the round of the others."""
        self.guard_rounds = 0
        """How often the guard began to end the VMs (`_guard_all`): a start during which it grew was ended by it."""
        self.came_up: set[str] = set()
        """The VMs a session may have written to since this daemon started them, noted in one step with the last look
        at whether their start was ended (`_clone_and_start`, `_started_again`), before their row says `running`: the
        guard may still hold an older row that says `starting`, and it deletes no such VM as one that never ran."""
        self.ahead: dict[str, set[asyncio.Event]] = {}
        """The ends by force under way without their VM's lock (`_halt_ahead`), by instance; its next start waits for
        every one of them."""
        self.began: dict[str, str] = {}
        """Per VM its newest start from `stopped` (`_resume_queued`, the ticket of its waiter). The guard may end a VM
        whose start is being cleaned up, and another call start it again: the cleanup then finds a newer start here,
        under the VM's lock, and leaves the VM alone (`_newer_start`)."""
        self.ci_checks: dict[str, Mapping[str, str]] = {}
        """Per CI VM whose check runs now: the check it carries (`check_id`, `check`, and `sha` when the controller
        named the head), set by the CI area when the VM is ready and removed when the check ended or the VM went
        (`agent_runner.ci.area`; the samples report it, `metrics.workvm.assignment_of`). In memory: after a restart
        the work VM reconciliation deletes the CI VMs left over, so no entry outlives its VM."""
        self.placed_jobs: set[str] = set()
        """The placed VMs (`PLACED_SCOPE`) in which a job runs as far as this device knows (`executing_placed`): the
        session's device keeps the jobs' records, so a VM enters with the call that started a job (`placed_target`) and
        enters or leaves with the job list of every answered ask of the health pass (`_note_jobs`)."""
        self.placed_processes: Counter[str] = Counter()
        """Per placed VM the long-lived processes of its session that run in it or start for it (`placed_target._held`):
        they are no call in progress and stand in no job list, and while one lives the VM is not unused (`_unused`)."""
        self.placed_resumes: set[str] = set()
        """The placed VMs whose kept disk starts for a resume the hub does not count as running yet
        (`placed_target._again`): their row keeps `stopped_at` when it becomes `running` (`_started_again`), until the
        hub does (`placed_target._counted`)."""
        self.placed_deciding: set[str] = set()
        """The placements on this device `placed_target` works on now (`PlacedTarget._begin`): the hub may decide about
        their disks at any moment, so none goes by its age or for its room (`_kept_for_hub`)."""
        self.placed_heard: set[str] = set()
        """The placements of which this daemon stored the hub's `stopped` with its time (`PlacedTarget._named`). Until
        then no time in the row counts (`_disk_goes`): a runner of before the column `kept_until` may have run since
        and left an old one, also when the first word of the hub could not be stored."""
        self.closing: set[asyncio.Task[None]] = set()
        """The closes of hub tickets their start did not wait for to the end (`_end_ticket`), kept until they end."""
        self.placed_browsers: set[str] = set()
        """The placed VMs in which their source opened a browser (`placed_target`): like the VMs of `OWNED_SCOPES` they
        belong to that browser session, whose own idle time the source keeps, so `idle` and `idle_pass` leave them."""
        self.placed_scopes: dict[str, str] = {}
        """What each placed VM (`PLACED_SCOPE`) is for, by the scope its order names (`work_cap.placed_scope`), set
        before its first row is written (`obtain`, `placed_as`) and by `placed_target` before it starts the VM again:
        its samples name the purpose of that scope (`agent_runner.metrics.workvm`), which takes an entry out once it
        reported the VM's end."""
        self.placed_unnamed: set[str] = set()
        """The placed VMs whose order names no scope (an order the hub kept from before the scope, read as an ordinary
        work VM for the cap, `work_cap.placed_scope`): their samples name no purpose, since what they are for is not
        known (`agent_runner.metrics.workvm.purpose_of`), and their entry in `placed_scopes` serves the checks alone."""
        self.placed_orders: dict[str, str] = {}
        """The scope each order of the hub's last list of placements itself names, by placement (`placed_target.follow`;
        none for an order without one): after a restart, which empties `placed_scopes`, a placed VM's samples take the
        purpose from the order of its placement (`WorkVm.placement`) again."""
        self.own_scope: set[str] = set()
        """The main sessions whose own session VM was replaced (ADR-390): they work in their own scope, also when its
        replacement failed, and never fall back to the task VM; forgotten when the session ends, requests the task VM
        (`request`) or releases its own VM (`release`)."""
        self.left: list[WorkVm] | None = None
        """The live VMs when this daemon started (`left_over`, taken once)."""
        self.alarm = PassAlarm(self._alarm_line, "workvm")
        """The alarm of the passes of `workvm`, `workvm_guard` and `workvm_health` (`failplace.PassAlarm`, HOT-59)."""
        self.pool_cleared = False
        """The pool entries and waits of the old daemon are gone (the first `reconcile`)."""
        self.runs_reconciled = False
        """The test runs of the old daemon were ended (`tasks.run_workvm`, once per daemon)."""
        self.placed_left = False
        """A VM the hub placed here before this daemon was taken up again (`_adopt`): `placed_target` is asked to judge
        it although the hub may list no placement any more (`reconcile.placements_step`)."""
        self.reconciled = False
        """The start reconciliation ran to its end in this daemon (`reconcile`; the daemon task does not repeat it)."""
        self.taken_up = asyncio.Event()
        """The first try of the start reconciliation is over (`tasks.run_workvm`): the guard's rounds begin."""
        self.busy_port_slots: set[int] = set()
        """The slots whose SSH port was found taken (`_slot_port_free`): logged once each until the port is free."""
        self._count_in_admission()

    def executing(self, workvm_id: str) -> bool:
        """A job runs in the VM now: a job of a work VM call or `test.run` (`runs`), or the check of a CI VM
        (`ci_checks`). Read by the samples (`metrics.workvm.assignment_of`)."""
        return workvm_id in self.ci_checks or any(run.workvm_id == workvm_id for run in self.runs.values())

    def executing_placed(self, vm: WorkVm) -> bool:
        """`executing` of a placed VM (`PLACED_SCOPE`), whose jobs have no record here: it runs, and a call of its
        session is in progress (`calls`) or a job runs in it (`placed_jobs`, at most one health pass old, or as old as
        the hub's `own_ask_max_s` lets an answer be)."""
        return vm.state == "running" and (self.calls[vm.id] > 0 or vm.id in self.placed_jobs)

    def _note_jobs(self, vm: WorkVm, answer: jobs.ShellResult) -> None:
        """Whether a job runs in a placed VM by the job list its ask of the health pass answered, so knowing it costs no
        further process in the guest or on the host (E-96). A list that cannot be read changes nothing."""
        if vm.scope != PLACED_SCOPE:
            return
        with contextlib.suppress(WorkVmError):
            if any(job["state"] == "running" for job in jobs.parse_list(answer)):
                self.placed_jobs.add(vm.id)
            else:
                self.placed_jobs.discard(vm.id)

    def _count_in_admission(self) -> None:
        """The active work, browser and test VMs count for the order of the kinds in the device's admission; the
        active CI VMs count as kind `ci`."""
        self.deps.admission.counters[WORK] = self.active
        self.deps.admission.counters[CI] = self.active_ci

    async def _not_stopped(self) -> list[WorkVm]:
        return await records.live(self.deps.db, "starting", "running", "stopping", "deleting")

    async def active(self) -> int:
        """Work VMs that are not stopped, CI VMs aside (a pool entry is not active: it is speculative)."""
        return sum(1 for vm in await self._not_stopped() if vm.scope != CI_SCOPE)

    async def active_ci(self) -> int:
        """CI VMs that are not stopped."""
        return sum(1 for vm in await self._not_stopped() if vm.scope == CI_SCOPE)

    # -- availability ------------------------------------------------------------------------------------------

    async def available(self) -> str | None:
        """The ready image, or None when this device offers no work VMs now (`_availability`)."""
        image, _reason = await self._availability()
        return image

    async def _availability(self) -> tuple[str | None, str | None]:
        """The ready image and None, or None and why this device offers no work VM now: `slots`, `image`, `volume`
        or `boundary` (returned, not kept: concurrent calls each keep their own reason)."""
        if self.deps.settings.slots == 0:
            return None, "slots"
        image = await records.ready_image(self.deps.db)
        if image is None:
            return None, "image"
        if not await self.deps.volume_ok():
            return None, "volume"
        if not await self.deps.boundary_ok():
            return None, "boundary"
        return image, None

    async def _ready_image(self, *, wait: bool = True) -> str:
        """The ready image, or `workvm_unavailable` with the sentence of the reason (`UNAVAILABLE`: the boundary's own,
        HOT-57, the volume's own, else `NOT_READY`). A volume that is away is waited for up to `VOLUME_WAIT` - not with
        `wait` False (inside a tool call, whose guest waits less than that: it gets the sentence at once)."""
        image, reason = await self._availability()
        waited = 0.0
        while wait and reason == "volume" and waited < VOLUME_WAIT:
            # the volume check mounts it back (`VolumeCheck`, every `VOLUME_POLL` while it is away): a start waits
            # for that instead of failing at once - on 2026-12-04 every start failed while the volume was away
            await self.deps.sleep(VOLUME_POLL)
            waited += VOLUME_POLL
            image, reason = await self._availability()
        if image is None:
            self.deps.log(f"runner.workvm unavailable cause={reason}")
            raise OperationFailed("workvm_unavailable", message=UNAVAILABLE.get(str(reason), NOT_READY))
        return image

    async def _volume_back(self, *, wait: bool = True) -> None:
        """Before the resume of a stopped VM (`_resume`): the volume of the slot homes waited for as `_ready_image`
        waits (up to `VOLUME_WAIT`, not with `wait` False), else `workvm_unavailable` with `NO_VOLUME` - the VM stays
        stopped with its disk: without the volume Lima finds no instance and the start would delete it."""
        waited = 0.0
        while await self.volume_away():
            if not wait or waited >= VOLUME_WAIT:
                self.deps.log("runner.workvm unavailable cause=volume")
                raise OperationFailed("workvm_unavailable", message=NO_VOLUME)
            await self.deps.sleep(VOLUME_POLL)
            waited += VOLUME_POLL

    async def _boundary_back(self) -> None:
        """Before a stopped VM starts: the boundary as for a new VM (`_availability`), else `workvm_unavailable` with
        `NO_BOUNDARY_STOPPED` - the VM stays stopped with its disk."""
        if not await self.deps.boundary_ok():
            self.deps.log("runner.workvm unavailable cause=boundary")
            raise OperationFailed("workvm_unavailable", message=NO_BOUNDARY_STOPPED)

    async def check_volume(self) -> bool:
        """Log once at the start of the task when the volume of the slot homes does not hang at its mount point
        (HOT-25): no work VM is offered until it does; `doctor` names it (`workvm_volume`)."""
        if self.deps.settings.slots == 0 or await self.deps.volume_ok():
            return True
        self.deps.log("runner.workvm volume_missing")
        return False

    async def volume_away(self) -> bool:
        """The volume of the slot homes is not in place on a device with slots: Lima finds no slot home, a listing is
        empty, a job list fails and a deletion counts as done. Every pass that stops or deletes VMs changes nothing
        meanwhile: `slot_pass`, `reconcile`, `idle_pass`, `pressure_pass`, `sweep`, `pool_pass`, the pool part of
        `give_way` (`capacity.reclaim`), the test runs' `TestRuns.reconcile`, the credit pass of the reconcile step
        `reconcile.credit_pass`, the browser's `Browsers.idle_pass`, `Browsers.sweep` and `Browsers.credit_pass`, and
        the pass of the VMs the hub placed here (`PlacedTarget._pass`); the browser's three and the credit pass still
        end a VM the hub placed on another device (`placed_source`), which has no disk there.
        The one exception is `guard_pass`: a boundary that no longer holds ends every VM at once (spec 13
        section 6.4). Not passes, and not held: the teardowns of one VM that its own event decides (a release, a pause
        or the end of its session, the end of its task, test run, login or CI job, the failed start of a new VM, a
        resize, a start that makes room - by deleting a pool entry or a stopped VM only while the volume is in place);
        the instance a deletion leaves on the volume meanwhile is deleted by the sweep as an orphan once it is back. A
        start waits for the volume (`_ready_image`) and neither gives a pool entry's slot back nor deletes a stopped
        VM for its disk while it is away (`_obtain`); the resume of a stopped VM waits and gives no pool entry's slot
        back either (`_resume`, `_volume_back`).
        The failed start of a stopped VM is held as well, unlike that of a new VM: a start that finds no instance
        deletes the VM only when it is gone (`instance_gone`), any other failed start only with the volume in place
        (`_start_stopped`, `_resume_held`).

        This hold reads the cached answer (`Deps.volume_ok`): the round's `volume_pass` looked first in the round,
        before every other pass, and every deletion a pass decides because an instance or a job list is absent waits
        for a fresh look and for the volume to have stayed in place since the pass gathered that evidence
        (`volume_gone`), and a VM whose instance a listing lacked also for a listing of its slot taken after that look
        (`instance_gone`): fail closed - a look that raised holds every such deletion decided on that evidence (the
        whole pass for `slot_pass`, `reconcile` and `sweep`, one VM or run for `idle_pass` and `TestRuns.reconcile`)."""
        return bool(self.deps.settings.slots) and not await self.deps.volume_ok()

    async def _look(self) -> bool:
        """A fresh look at the volume (`Deps.volume_look`), never a cached answer."""
        return await (self.deps.volume_look or self.deps.volume_ok)()

    @staticmethod
    def evidence() -> Evidence:
        """New evidence of a pass, taken before it lists or asks for anything: the time it begins (nothing to fail)."""
        return Evidence()

    async def volume_gone(self, step: str, subject: str, evidence: Evidence) -> bool:
        """Before a deletion decided because something is absent (an instance Lima does not list, a job list that
        cannot be read, a row left `deleting`, an instance without a row), on `evidence` the pass gathered from
        `evidence.since` on. Without the slot homes Lima lists nothing and every such deletion would take a VM whose
        disk is only out of sight - the cached answer of `volume_away` may be a minute old. So the deletion is held
        (True, logged `runner.workvm deletion_held step=<pass> <subject> cause=<cause>`) when
        - a fresh look at the volume (`Deps.volume_look`, taken once per `evidence`) does not find it in place
          (`volume_not_in_place`), or
        - a look found it away at any time since `evidence.since` (`Deps.volume_away_at`, `volume_was_away`): also one
          that then mounted it back - this pass's own look or that of a start waiting for the volume - answers "in
          place", while the listing or job list taken before it lacked every instance and job.
        Neither sees the volume unmounted and mounted back by something else than the runner's looks between the
        evidence and the look (macOS mounting volumes back after an update): the look finds it in place and no look
        recorded it away. Such evidence is confirmed on the volume itself after the look - the slot listed again
        (`instance_gone`), the job list asked again (`idle_pass`, `TestRuns._salvage`) - and that read again by one more
        fresh look after it (`volume_left_since`): left unseen is only an unmount and a mount back by something else
        both between the beginning of that read again and the look after it.
        When `evidence.slots` names slots whose listing lacked an instance, the call that takes the look lists those
        slots again right after it, all at once, and looks once more after them (`_relist`), whichever deletion of the
        pass asked first - also one decided on a row (a run, browser, login or CI VM, a row left starting or
        deleting) that `instance_gone` never sees: no deletion of the pass stands between the look and the second
        listings, so an unmount by something else during a deletion never empties them.
        Fail closed: until a look returned, `evidence` counts as "not in place"; a look that raised holds this deletion
        and every later one on the same `evidence` (`look_failed`, logged once with the error's type) - the next VM of
        the pass never decides on a look that was not taken.
        Nothing is deleted then; the pass decides again in the next round on new evidence."""
        if not self.deps.settings.slots:
            return False
        if evidence.failed:
            return True
        if not evidence.looked:
            try:
                in_place = await self._look()
            except Exception as error:  # fail closed: no deletion of this pass without a look
                evidence.failed = True
                self.deps.log(
                    f"runner.workvm deletion_held step={step} {subject} cause=look_failed error={type(error).__name__}"
                )
                return True
            evidence.looked, evidence.in_place = True, in_place
            if in_place and evidence.slots and self.deps.volume_away_at() < evidence.since:  # else held below anyway
                await self._relist(evidence)
        if not evidence.in_place:
            cause = "volume_not_in_place"
        elif self.deps.volume_away_at() >= evidence.since:
            cause = "volume_was_away"
        else:
            return False
        self.deps.log(f"runner.workvm deletion_held step={step} {subject} cause={cause}")
        return True

    async def instance_gone(self, step: str, vm: WorkVm, evidence: Evidence) -> bool:
        """Whether the instance of `vm`, which a listing gathered as `evidence` lacked, is gone: `volume_gone` lets the
        deletion go, its slot listed again right after that look lacks it too, and a fresh look after that second
        listing finds the volume in place and no look found it away since the second listing began
        (`volume_left_since`). The second listings of every slot of `evidence.slots` (here with `vm.slot` added while
        no look was taken) and the look after them come in the call of `volume_gone` that takes the pass's look,
        whichever deletion of the pass asks first (`_relist`), so no deletion of any kind stands between the look and
        the second listings. Else the deletion is held (False, logged `deletion_held step=<pass> workvm_id=<id>
        cause=<cause>`): `instance_present` when the second listing names the instance - the volume was unmounted and
        mounted back by something else between the first listing and the look -, `relist_failed` when that listing
        fails (fail closed; `_instances` logs why), `not_relisted` when the slot was not listed again right after the
        look (fail closed: a pass that did not name the slot in `evidence.slots` before its look), and the cause of
        `volume_left_since` when the volume went again during the second listings. Left: an unmount and a mount back
        by something else both between the beginning of the second listings and the fresh look after them."""
        return await self.instance_held(step, vm, evidence) is None

    async def instance_held(self, step: str, vm: WorkVm, evidence: Evidence) -> str | None:
        """Why the deletion of `vm` is held (`instance_gone`, which logs it), None when its instance is gone: `volume`
        when `volume_gone` holds it (that logs its own cause), else the logged cause - one of `NOT_THE_VOLUME`, or
        that of `volume_left_since`. A gone instance of a placement is noted in its row, which lets the row go
        (`_disk_goes`)."""
        subject = f"workvm_id={vm.id}"
        if not evidence.looked:
            evidence.slots.add(vm.slot)
        if await self.volume_gone(step, subject, evidence):
            return "volume"
        relisted = evidence.relisted or {}
        if evidence.relist_held is not None:
            cause = evidence.relist_held
        elif vm.slot not in relisted:
            cause = "not_relisted"
        elif (names := relisted[vm.slot]) is None:
            cause = "relist_failed"
        elif vm.lima_name in names:
            cause = "instance_present"
        else:
            if vm.placement is not None:
                await records.prove(self.deps.db, vm.id, records.GONE)  # a newer VM of the placement may run already
            return None
        self.deps.log(f"runner.workvm deletion_held step={step} {subject} cause={cause}")
        return cause

    async def _relist(self, evidence: Evidence) -> None:
        """The second listing of every slot of `evidence.slots`, each in a thread, outside any VM lock, right after the
        pass's look and before any deletion of the pass, and the fresh look after them (`volume_left_since`): kept in
        `evidence.relisted` and `evidence.relist_held` for `instance_gone`."""
        began = time.monotonic()
        relisted: dict[int, frozenset[str] | None] = {}
        for slot in sorted(evidence.slots):
            instances, _ = await self._instances(slot, self.deps.lima_for(slot))
            relisted[slot] = None if instances is None else frozenset(item.name for item in instances)
        evidence.relisted, evidence.relist_held = relisted, await self.volume_left_since(began)

    async def volume_left_since(self, began: float) -> str | None:
        """After something was read again from `began` on because a read before a look lacked it (the second listing
        of `instance_gone`, the job list asked again by `idle_pass` and `TestRuns._salvage`): a fresh look at the
        volume. None when it finds the volume in place and no look found it away since `began` - the read again was
        taken on the volume; else why it holds (fail closed): `volume_not_in_place`, `volume_was_away` (also a look
        that mounted it back) or `look_failed error=<type>`. An unmount and a mount back by something else both
        between `began` and this look stay unseen."""
        if not self.deps.settings.slots:
            return None
        try:
            in_place = await self._look()
        except Exception as error:  # fail closed: the read again does not count without a look after it
            return f"look_failed error={type(error).__name__}"
        if not in_place:
            return "volume_not_in_place"
        if self.deps.volume_away_at() >= began:
            return "volume_was_away"
        return None

    async def volume_pass(self) -> bool:
        """First in every round of the daemon task: a fresh look at the volume of the slot homes (`Deps.volume_look`,
        in the service `VolumeCheck.fresh`: mounted back when it was unmounted, the alarm while it stays away) also
        when no start asks - before, nothing noticed an unmounted volume until a start failed `workvm_unavailable`.
        Every pass of the round after it, the reconciliations included, reads that look (`volume_away`)."""
        return self.deps.settings.slots == 0 or await self._look()

    # -- request / release -------------------------------------------------------------------------------------

    async def request(
        self,
        session: LocalSession,
        params: Mapping[str, Any],
        *,
        implicit: bool = False,
        triggered_by: str | None = None,
        env: Any = None,
    ) -> dict[str, Any]:
        """The VM of the scope, of at least the requested `cpus` and of what the declaration of `command` needs (the
        larger of both, ADR-390; neither: the hub's default size, `default_cpus`, which never replaces a VM the scope
        has - KONZEPT E-84 point 2): an existing VM that is smaller than a size the request names is replaced
        (`resized`) unless a job runs in it (`limit_exceeded`); a larger one is returned as it is - a VM never shrinks.
        A new VM is a start in flight of the scope from before the queue until the answer (`_requesting`, `_held_by`),
        a resumed one until the request has it running (`_resuming`). A VM the scope has is handed out with its task
        volume open; one whose volume does not open stays with its files, and the request says why
        (`volume_failure`)."""
        requested = requested_cpus(params)
        command = params.get("command")
        need = None
        if command is not None:
            try:
                need = await self._declared(env, session, str(command), str(params.get("cwd", WORKSPACE)))
            except CallFailed as failed:
                raise OperationFailed(failed.error, message=failed.message) from None
        # a subagent always gets its own VM: the VM's /workspace mirrors one workspace (decisions #19 M7)
        scope = "session" if session.parent_id is not None else str(params.get("scope", "task"))
        found = self.size_for(need, requested, scope=scope)
        defaulted = found is None
        if found is None:
            # no size named: the hub's default (KONZEPT E-84 point 2), never a reason to replace a VM the scope has
            found = self.size_for(None, self.default_cpus(), scope=scope)
        choice = cast(Choice, found)
        own = session.id if scope == "session" else None
        existing = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=own)
        if existing is not None and (drain := self.drained(existing)) is not None:
            # a larger VM from before the hub's cap (ADR-1836): never handed out or resumed for work, never deleted
            # here (its files stay until the session collected them and released it); refused before any side effect
            raise OperationFailed("limit_exceeded", message=drain)
        await self.reports.save()  # what a restart left is known before this request drops it
        existing = await self._settled(existing)
        if scope == "task" and session.parent_id is None:
            # the session asked for the task VM: its calls look there again, its own start in flight is given up
            await self._leave_own_scope(session, reason="released")
        started = self.deps.now()
        previous: int | None = None
        if existing is not None and choice.cpus > existing.cpus and not defaulted:
            await self.check_new(session, cpus=choice.cpus)  # the new VM may start before the old one goes
            previous = existing.cpus
            try:
                await self._replace(existing, choice)
            except CallFailed as busy:
                raise OperationFailed("limit_exceeded", retryable=True, message=busy.message) from None
            existing = None
        key = ("session", session.id) if scope == "session" else ("task", session.task_id)
        got: WorkVm | None = None
        if existing is not None:
            with self._resuming(existing.id):  # a start in flight until this request has the running VM (`_held_by`)
                got = await self._handed_out(existing, session)
        if got is not None:
            self.start_failed.pop(key, None)  # the scope that got the VM: its kept failure is stale
            # the declaration as `size_for` judged it on this device's class (its RAM that of the class's row)
            return self._result(got, created=False, started=started, choice=self._ran(choice.need, got, None, command))
        # a start in flight of the scope's VM until this request answers (`_held_by`): also a pool VM handed over
        # without a waiter, and after the start left the queue (`_leave`); the VM has no ID before its row: the scope
        with self._requesting(key):
            vm = await self.obtain(session, scope=scope, cpus=choice.cpus, implicit=implicit, triggered_by=triggered_by)
            self.start_failed.pop(key, None)
            if previous is not None:  # it replaced a smaller VM: its first job records `enlarged`, gets the workspace
                self.enlarged[vm.id] = previous
            chosen = self._ran(choice.need, vm, previous, command)
            return self._result(vm, created=True, started=started, choice=chosen)

    async def _handed_out(self, existing: WorkVm, session: LocalSession) -> WorkVm | None:
        """The VM the scope of a request has, running with its task volume open; None once a stopped one is gone. A
        resume a tool call left behind is joined (`_resume_within`)."""
        resuming = self.resumes.running.get(existing.id)
        if resuming is not None or existing.state == "stopped":
            self._check_credit(session)
            self.resumes.unheard.pop(existing.id, None)  # this request finds out anew
            self.reports.soon()
            if resuming is not None:
                resumed = await self._joined(existing.id, resuming)
            else:
                resumed = await self._resume(existing, session.id)
            if resumed is None:
                return None
            existing = resumed
        with self._using(existing.id):  # as a call: no idle end takes the VM this request answers with
            running = await self.ensure_running(existing)
            self.volumes.unheard.pop(running.id, None)  # this request finds out anew as well
            self.reports.soon()
            try:
                await self.volume_ready(running, session.task_id)
            except WorkVmError as error:
                raise volume_failure(error) from None
            await self._used(running)
        return running

    def size_for(
        self, need: Need | None, requested: int | None = None, *, scope: str = "task", any_class: bool = False
    ) -> Choice | None:
        """The cores for `need` and the `requested` cores (the larger of both) on this device, None when neither names
        any; more than the device gives is `limit_exceeded` with the sentence of a size above the limit
        (`SIZE_LIMIT`) and what was asked for. A VM of a `scope` the hub caps (`work_cap`, ADR-1836; the test VM of one
        `test.run` sizes itself with its scope `run`) is held to the cap: more cores, from the call's `cpus` or from a
        resource declaration, are `vm_size_invalid` with the sentence that names each source and its cores.
        `any_class`: a placed run (rule E-92, ADR-1776), sized by every class's table and the largest size of all, never
        by this device's class or cores limit - the hub judges the targets'. The sentences of a VM that is no work VM
        (`NO_WORK_SCOPES`) name the sizes of the class table, those of a work VM only its 1 core (ADR-2054)."""
        test_vm = scope in NO_WORK_SCOPES
        try:
            settings = self.deps.settings
            if any_class:
                choice = resources.choose(need, requested, max_cpus=vm_size.MAX_CPUS, vm_class=None)
            else:
                choice = resources.choose(
                    need, requested, max_cpus=settings.largest(scope), vm_class=settings.vm_class, test_vm=test_vm
                )
        except resources.TooLarge as error:
            limit = TEST_SIZE_LIMIT if test_vm else SIZE_LIMIT
            raise OperationFailed("limit_exceeded", message=_ascii(f"{limit} {error}")) from None
        except vm_size.VmSizeInvalid as error:
            # a size, RAM or disk that is not one of the table of the device's class (ADR-1085 D15)
            raise OperationFailed(error.code, message=error.message if test_vm else error.work_message) from None
        if choice is not None:
            cap = self.work_cap(scope)
            if cap is not None and choice.cpus > cap.cpus:
                asked = []
                if requested is not None and requested > cap.cpus:
                    asked.append(f"cpus {requested} asks for {requested}")
                if need is not None and need.cpus > cap.cpus:
                    sources = ", ".join(need.sources)
                    asked.append(f"the resource declaration {sources} ({need.text()}) asks for {need.cpus}")
                raise OperationFailed(vm_size.CODE, message=work_cap.refusal(cap.cpus, " and ".join(asked)))
        return choice

    def work_cap(self, scope: str) -> work_cap.Cap | None:
        """The hub's cap of a work VM of `scope` (`work_max_cpus` and `work_cap_scopes`, ADR-1836), None when the hub
        names none or not for this scope. A cap the runner cannot read is `workvm_unavailable` with `work_cap.MISSING`
        for every scope but a login VM (no work VM of a session, ADR-100): without the hub's scopes the runner does not
        know which ones the cap spares, so nothing it might cap starts (ADR-820 §4)."""
        try:
            cap = self.deps.work_max_cpus()
        except work_cap.CapMissing as missing:
            if scope == LOGIN_SCOPE:
                return None
            self.deps.log(f"runner.workvm decision_missing field=work_max_cpus cause={missing}")
            raise OperationFailed("workvm_unavailable", message=work_cap.MISSING, cause="decision_missing") from None
        return cap if cap is not None and cap.holds(scope) else None

    def within_cap(self, scope: str, cpus: int) -> None:
        """A new VM of `scope` and `cpus` cores is admitted by the hub's cap (ADR-1836): a capped scope with more cores
        is `vm_size_invalid` - for every path that starts one (a request, an implicit start, a queued start, the
        browser), whatever asked for the size. The scopes the hub leaves out (the test VM of one `test.run`, the VM of
        one CI check) are set only by the runner's own executors."""
        cap = self.work_cap(scope)
        if cap is not None and cpus > cap.cpus:
            raise OperationFailed(
                vm_size.CODE, message=work_cap.refusal(cap.cpus, f"a work VM of scope {scope} asks for {cpus}")
            )

    def cores_for(self, scope: str, cpus: int) -> int:
        """The cores of a VM the runner sizes itself (the platform browser, `BROWSER_CPUS`): at most the hub's cap for
        a capped scope (ADR-1836), else `cpus`."""
        cap = self.work_cap(scope)
        return cpus if cap is None else min(cpus, cap.cpus)

    def drained(self, vm: WorkVm) -> str | None:
        """The sentence for a work VM of a capped scope larger than the cap (one from before the rule, ADR-1836): it
        takes no new job and is not resumed for one; None when it may work."""
        cap = self.work_cap(vm.scope)
        if cap is None or vm.cpus <= cap.cpus:
            return None
        return work_cap.drain(cap.cpus, vm.id, vm.cpus)

    def default_cpus(self) -> int:
        """The cores the hub names in the device state for a VM request that names no size (`default_cpus`, 1 core:
        KONZEPT E-84 point 2, owner decision of 2026-12-15); without the hub's value `vm_size_invalid` with
        `vm_size.DEFAULT_MISSING`: the runner chooses no size itself (ADR-820)."""
        found = self.deps.default_cpus()
        if found is None:
            raise OperationFailed(vm_size.CODE, message=vm_size.work_message(vm_size.DEFAULT_MISSING))
        return found

    def _ran(self, need: Need | None, vm: WorkVm, previous: int | None, command: Any = True) -> Choice | None:
        """What a job (or a request with a `command`; None without one) records: the declaration, the cores of the VM
        it runs on and why - `enlarged` when a VM of `previous` cores was replaced for it."""
        if command is None:
            return None
        choice = resources.on_vm(need, vm.cpus, vm.memory_mib)
        return choice if previous is None else resources.enlarged(choice, previous)

    async def _replace(self, vm: WorkVm, choice: Choice) -> None:
        """Delete the VM that is too small for `choice` (`resized`) so the scope gets one of the needed size; a VM in
        which a call or a job runs, or that is starting or being removed, is never ended (`delete(...,
        unless_busy=True)` decides under the VM's lock; else `CallFailed` `unavailable`: try again once it is done). A
        deletion Lima did not finish leaves the row `deleting` for the sweep and still holds the scope: `CallFailed`
        `unavailable`, try again once the sweep removed it. A stopped VM whose slot another VM holds stays `stopped`
        instead (`_delete_parked`): the same answer, and the next call tries the replacement again."""
        self.deps.log(f"runner.workvm resizing workvm_id={vm.id} cpus={vm.cpus} needed={choice.cpus}")
        has, gets = vm_size.label(vm.cpus, vm.memory_mib), vm_size.label(choice.cpus, choice.memory_mib)
        try:
            if not await self.delete(vm, reason="resized", unless_busy=True):
                row = await records.get(self.deps.db, vm.id)
                if row is not None and row.state != "deleted":
                    raise CallFailed(
                        "unavailable",
                        _ascii(
                            f"{choice.message()} The work VM {vm.id} ({has}) could not be removed yet; it is"
                            f" removed again shortly. Call again then: the work VM is then replaced by a"
                            f" {gets} one."
                        ),
                    )
        except InUse:
            raise CallFailed(
                "unavailable",
                _ascii(
                    f"{choice.message()} The work VM {vm.id} ({has}) is smaller and still in use (a job runs or"
                    f" it is starting or being removed); a VM never shrinks or ends a running job. Let the job end or"
                    f" kill it, then call again: the work VM is then replaced by a {gets} one."
                ),
            ) from None

    async def _declared(self, env: Any, session: LocalSession, command: str, cwd: str) -> Need | None:
        """The declaration of the scripts `command` runs (`resources.declared`), the files read from the session's
        workspace through the guest; an invalid declaration is the tool error `params_invalid` naming file and line
        (`vm_size_invalid` for cores or RAM that are no package)."""

        async def read(paths: Sequence[str]) -> Mapping[str, bytes]:
            wanted = [path for path in paths if sync.valid_path(path) and not sync.is_git(path)]
            if not wanted:
                return {}
            async with bulkio.scratch_dir(self.deps.scratch, _task_of(session.task_id)) as scratch:
                target = Path(scratch) / "declared.tar"
                try:
                    # only the bytes a declaration is read from (`READ_LIMIT`): a large binary is not sent whole
                    await _export(env, session, ".", target, paths=wanted, head=resources.READ_LIMIT)
                except CallFailed as failed:
                    if failed.error == "params_invalid":  # a path the guest does not export: no declaration
                        return {}
                    raise
                return await bulkio.run(sync.read_files, target, wanted, resources.READ_LIMIT)

        try:
            return await resources.declared(command, cwd, read)
        except resources.DeclarationError as error:  # `vm_size_invalid` for a size that is no package
            raise CallFailed(error.code, _ascii(str(error))) from None

    def _check_credit(self, session: LocalSession) -> None:
        if self.deps.exhausted(session.org_id):
            raise OperationFailed("credit_exhausted", message=NO_CREDIT)

    def check_credit(self, session: LocalSession) -> None:
        """The organization's credit for a new VM (`credit_exhausted`), the one check of a placed run here."""
        self._check_credit(session)

    async def check_new(self, session: LocalSession, *, cpus: int, wait: bool = True, scope: str = "task") -> str:
        """The formal checks of a new VM (credit, its cores - a size of the table of the device's class,
        `vm_size_invalid`, and at most the largest the device gives a VM of `scope` (`Settings.largest`),
        `limit_exceeded` -, availability); returns the ready image. There is no number of VMs per task,
        organization or owner: the free resources decide (`_fits`, ADR-075 addendum 2). `wait`: see `_ready_image`
        (False inside a tool call)."""
        self.check_request(session, cpus=cpus, scope=scope)
        return await self._ready_image(wait=wait)

    def check_request(self, session: LocalSession, *, cpus: int, scope: str = "task") -> None:
        """The checks of `check_new` that concern the request itself, the same whichever device takes its VM."""
        self._check_credit(session)
        _cores(cpus, self.deps.settings.vm_class)
        self._within_largest(scope, cpus)

    def _within_largest(self, scope: str, cpus: int) -> None:
        """At most the largest VM the device gives a VM of `scope` (`Settings.largest`), else `limit_exceeded`."""
        largest = self.deps.settings.largest(scope)
        if cpus > largest:
            test_vm = scope in NO_WORK_SCOPES
            text = f"{TEST_SIZE_LIMIT} It gives one at most {largest} CPU cores." if test_vm else SIZE_LIMIT
            raise OperationFailed("limit_exceeded", message=text)

    def placed_within(self, scope: str | None, cpus: int) -> None:
        """The checks of the first start of a VM the hub placed here, by what its order says it is for (`scope`,
        `work_cap.placed_scope`), before it is obtained: an ordinary work VM is held to the hub's cap of its scope
        (`within_cap`, `vm_size_invalid`) and to the bound of this device's work VMs, a test VM of a `test.run`
        (`RUN_SCOPE`) to the bound of its test VMs (`_within_largest`, `limit_exceeded`), as on the session's device.
        `obtain` holds every placed VM to the bound of the test VMs besides (`HUB_SIZED_SCOPES`). None: the order of a
        hub before the scopes, whose placed VM keeps that bound alone (#4329)."""
        if scope is None:
            return
        self.within_cap(scope, cpus)
        self._within_largest(scope, cpus)

    def _boots_within(self, vm: WorkVm) -> None:
        """The last check of a VM the hub placed here before it starts, its first boot (`_clone_and_start`) and every
        resume (`_start_stopped`): the checks of its order's scope (`placed_within`, by `placed_scopes`), called with no
        await between it and the command that starts the VM, so a cap that came during the clone, the queue or the
        admission is seen. From that command on the VM counts as running, as on the local path: a cap that comes later
        holds it as one that booted before (`drained`). `_OverCap` with the refusal; nothing for a VM of this device's
        own (no entry in `placed_scopes`)."""
        scope = self.placed_scopes.get(vm.id)
        if scope is None:
            return
        try:
            self.placed_within(scope, vm.cpus)
        except OperationFailed as refused:
            raise _OverCap(refused) from None

    async def check_start(self, session: LocalSession, *, cpus: int, wait: bool = True, scope: str = "task") -> None:
        """The checks before a start whose `obtain` follows: those of `check_new`, but where the hub may place the VM
        on another device (`_asks_hub`) only those of the request - what this device lacks refuses nothing before
        `obtain` has asked the hub."""
        if self._asks_hub(session):
            self.check_request(session, cpus=cpus, scope=scope)
        else:
            await self.check_new(session, cpus=cpus, wait=wait, scope=scope)

    def _asks_hub(self, session: LocalSession) -> bool:
        """Whether the hub may place a work VM of the session on another device: this runner announced `work.placed`
        (`Deps.asks_elsewhere`), knows the hub and takes a placement up. The hub decides whether it
        does (rule E-76)."""
        deps = self.deps
        known = deps.start_request is not None and deps.placed is not None
        return known and _task_of(session.task_id) is not None and deps.asks_elsewhere()

    async def _unready(self) -> str | None:
        """Why this device can start no new work VM now, as the hub takes it (`UNREADY`); None: it can, or it has no
        work VMs at all."""
        _image, reason = await self._availability()
        return reason if reason in UNREADY else None

    async def _elsewhere(
        self, session: LocalSession, start: Callable[[str], Awaitable[WorkVm]], *, cpus: int, scope: str
    ) -> tuple[WorkVm | None, bool]:
        """A new VM of `start` this device cannot take now, and whether the hub was asked for it: it is before the
        device refuses the start (rule E-92, ML-18). Its polls name what the device lacks at that moment
        (`_central_start`), so the hub leaves the device out while that lasts, and nothing starts here. No VM when the
        device can take the start (nobody was asked), or when no other device gave it one (`NotPlaced`; its ticket and
        its placement are ended by then): `check_new` answers, with the true reason or, on a device that can start
        again, for a start by a ticket of its own that waits its own time."""
        self.check_request(session, cpus=cpus, scope=scope)
        reason = await self._unready()
        if reason is None:
            return None, False
        self.deps.log(f"runner.workvm asks_elsewhere session_id={session.id} scope={scope} cause={reason}")
        try:
            return await start(""), True
        except NotPlaced:
            self.deps.log(f"runner.workvm not_placed session_id={session.id} scope={scope}")
            return None, True

    async def obtain_login(self, request_id: str, *, cpus: int | None = None, patience: float | None = None) -> WorkVm:
        """A new running work VM for the login request (module docstring), of the size the hub names for every work VM
        (`default_cpus`) unless `cpus` names one: only the device's availability is checked (`workvm_unavailable`),
        then it waits in the queue up to `patience` seconds (`NoRoom` afterwards; None: one look on a connected runner,
        as the proof of an update asks, which repeats it itself). A work VM's size is none of the warm pool's
        (`_from_pool`), so the VM is cloned and started anew. A request that ends without its VM - cancelled at any
        moment, also right before the hand-over - leaves none behind (`_end_unowned`)."""
        image = await self._ready_image()
        if cpus is None:
            cpus = self.default_cpus()
        holder = LocalSession(
            id=request_id,
            task_id=NO_ID,
            org_id=NO_ID,
            wg_id=NO_ID,
            vm_id=None,
            parent_id=None,
            depth=0,
            state="running",
            claude_session_id=None,
            model_access=None,
            model_id=None,
            owner_id=None,
            created_at=self.deps.now(),
            ready_at=None,
            ended_at=None,
        )
        try:
            return await self._obtain(holder, image, scope=LOGIN_SCOPE, cpus=cpus, patience=patience)
        except BaseException:
            # the login knows its VM only once it is handed over: one that exists by now - it boots, or it runs and the
            # cancellation came before the hand-over - has no other owner, and the idle pass leaves it alone
            await _to_the_end(self._end_unowned(request_id))
            raise

    async def _end_unowned(self, request_id: str) -> None:
        """Delete the work VM of a login that ended before it got it (`obtain_login`); a failed deletion is swept, one
        the store refuses is logged and goes with the next start of the runner (`reconcile`)."""
        try:
            for vm in await records.live(self.deps.db, "starting", "running"):
                if vm.scope == LOGIN_SCOPE and vm.session_id == request_id:
                    await self.delete(vm, reason="login_ended")
        except Exception as error:  # the login's own end stays the answer
            self.deps.log(f"runner.workvm login_vm_left session_id={request_id} {self._unexpected(error)}")

    async def obtain(
        self,
        session: LocalSession,
        *,
        scope: str,
        cpus: int,
        implicit: bool = False,
        workvm_id: str | None = None,
        triggered_by: str | None = None,
        kind: str = WORK,
        hub_placed: bool = False,
        wait: bool = True,
        credentials: Callable[[], bool] = lambda: False,
        placed_as: str | None = None,
        placed_unnamed: bool = False,
        volume_later: bool = False,
    ) -> WorkVm:
        """A new running VM of the scope (formal checks, warm pool, else the FIFO queue and a cold clone), admitted as
        `kind` by the device's admission. `wait` False: no wait for the volume of the slot homes (inside a tool call,
        `_ready_image`). An ordinary scope is held to the hub's cap first (`within_cap`, ADR-1836). A work VM this
        device cannot take now is asked of the hub first (`_elsewhere`), but never one the hub placed here
        (`hub_placed`). `credentials`: whether a request that waits for the VM names a vault item or an SSH key, asked
        once the VM runs. A VM whose device may not have one (`credentials_allowed`) is returned with its task volume
        closed: the request is refused with that reason, and whoever uses the VM opens the volume first. `placed_as`:
        what the order of a VM the hub placed here says it is for (`work_cap.placed_scope`), held to its checks
        (`placed_within`) at every try of the admission and right before the boot, and named in its samples from its
        first row on (`placed_scopes`). `placed_unnamed`: the order named no scope, so its samples name no purpose
        (`placed_unnamed`). `volume_later`: the caller opens the task volume itself and keeps the VM when it does not
        open, so that its session, on another device, hears why (`placed_target`, `runplace.target`)."""
        self.within_cap(scope, cpus)
        start = partial(
            self._obtain,
            session,
            scope=scope,
            cpus=cpus,
            implicit=implicit,
            workvm_id=workvm_id,
            triggered_by=triggered_by,
            kind=kind,
            hub_placed=hub_placed,
            placed_as=placed_as,
            placed_unnamed=placed_unnamed,
        )
        vm: WorkVm | None = None
        asks = kind == WORK and not hub_placed and self._asks_hub(session)
        asked = not asks  # nobody is left to ask before a refusal
        if asks:
            vm, asked = await self._elsewhere(session, start, cpus=cpus, scope=scope)
        if vm is None:
            try:
                image = await self.check_new(session, cpus=cpus, wait=wait and asked, scope=scope)
            except OperationFailed:
                if asked:
                    raise
                # the device became unready since the look of `_elsewhere`: the hub is asked before the refusal
                vm, _asked = await self._elsewhere(session, start, cpus=cpus, scope=scope)
                if vm is None:
                    image = await self.check_new(session, cpus=cpus, wait=wait, scope=scope)
        if vm is None:
            if asks:
                await self._ended_elsewhere(session, scope, workvm_id)
            vm = await start(image)
        if volume_later or (credentials() and not self.credentials_allowed(vm)):
            return vm
        async with self._handed_over(vm):
            try:
                await self.open_volume(vm, session.task_id)
            except WorkVmError as error:  # nothing of the task is in it yet: torn down like a failed start
                await self.delete(vm, reason="failed")
                raise volume_failure(error) from None
        return vm

    async def _ended_elsewhere(self, session: LocalSession, scope: str, workvm_id: str | None) -> None:
        """Before a start on this device whose VM the hub could have placed on another one: a VM there that was given
        up holds the place of the scope, or the ID the start keeps, until the hub took its end. The start is refused
        with that reason then, retryable: the pass of the placed VMs tells the hub again (`PlacedSource.settle`). An
        implicit start keeps its ID also after a placement that ended, whose row goes."""
        for vm in await records.placed(self.deps.db):
            owner = vm.task_id == session.task_id if scope == "task" else vm.session_id == session.id
            holds = vm.state == "deleting" and scope in ("task", "session") and vm.scope == scope and owner
            if holds or vm.id == workvm_id:
                self.deps.log(f"runner.workvm placed_not_ended workvm_id={vm.id} placement={vm.remote_placement}")
                raise OperationFailed(
                    "workvm_unavailable", retryable=True, retry_after=ASK_AGAIN_S, message=STILL_ENDING
                )
        if workvm_id is not None:
            await records.forget_placed(self.deps.db, workvm_id, "deleted")

    @contextlib.asynccontextmanager
    async def _handed_over(self, vm: WorkVm) -> AsyncIterator[None]:
        """The steps between the hub's word that a placed VM runs and its caller: one that fails, is cancelled or is
        withdrawn there ends the VM on the other device when only this start knew it (`PlacedSource.end_unowned`), also
        when its caller is cancelled once more. Every VM of this device stays as it is."""
        try:
            yield
        except BaseException:
            if vm.remote_placement is not None and self.deps.placed is not None:
                await self._end_placed(vm.id, self.deps.placed.end_unowned(self, vm))
            raise

    async def open_volume(self, vm: WorkVm, task_id: str, *, timeout: float = CRYPT_TIMEOUT) -> None:
        """Open the task volume of the VM before the task writes there (ADR-776 section 4, `workvm-job crypt`): the
        workspace, temporary files, homes, container layers and the jobs lie on a dm-crypt device under a key of the VM
        derived from the task's key (`taskwipe.folders.volume_key`), which the task's wipe destroys. Idempotent in the
        VM, so it runs for every call that writes and after a restart of the VM opens the volume again. A VM of no task
        (a login) and a VM whose helper has no `crypt` (an older work image: logged once per VM) are used as before;
        a refusal, or no answer of the VM within `timeout`, is `VolumeFailed` - nothing is written unencrypted then."""
        if task_id == NO_ID or vm.id in self.volumes.plain:
            return
        key = await operation_records.task_key(task_id)
        assert key is not None  # made on its first use
        shell, began = self.deps.shell_for(vm), time.monotonic()
        result = await shell(
            jobs.crypt_argv(vm.disk_gib), stdin=folders.volume_key(key, vm.id), timeout=timeout, limit=4096
        )
        if result.returncode == jobs.UNKNOWN_COMMAND:
            self.volumes.plain.add(vm.id)
            self.deps.log(f"runner.workvm volume_unsupported workvm_id={vm.id}")
            return
        if result.returncode != 0:
            raise await self._unopened(vm, result.returncode, began)
        self.volumes.open(vm.id, began)
        self.reports.soon()

    async def _unopened(self, vm: WorkVm, returncode: int, began: float) -> VolumeFailed:
        """The task volume did not open (the try that began at `began`): logged, and the failure that names the VM and
        its device. An earlier opening counts no more, so the next call or request asks the VM anew (`volume_ready`);
        a later one that succeeded meanwhile does."""
        if not self.volumes.outdated(vm.id, began):
            self.volumes.opened.discard(vm.id)
        target = vm.remote_target
        placed = "" if target is None else f" placement={vm.remote_placement} device={target}"
        self.deps.log(f"runner.workvm volume_failed workvm_id={vm.id}{placed} code={returncode}")
        # another device by its ID: device names are not unique, and `list_workgroup_operations` lists both
        device = await self._device_in_time(vm.org_id) if target is None else f"the device {target}"
        self.volumes.fails(vm.id, began)
        self.reports.soon()
        return VolumeFailed(returncode, f"the work VM {vm.id} on {device}")

    async def _device_in_time(self, org_id: str) -> str:
        """`_device` within `DEVICE_SECONDS`, else "this device": a slow store must not cost the session the failure
        itself, nor the caller its code."""
        try:
            async with asyncio.timeout(DEVICE_SECONDS):
                return await self._device(org_id)
        except TimeoutError:
            self.deps.log("runner.workvm device_name_failed error=TimeoutError")
            return "this device"

    async def volume_ready(self, vm: WorkVm, task_id: str, *, timeout: float = CRYPT_TIMEOUT) -> None:
        """The task volume of a VM that reads what the task wrote (`workvm_output`, `workvm_kill`, `workvm_status`, the
        other tools): opened unless this process opened it since the VM's last start (`TaskVolumes.opened`) - after a
        stop and resume the bind mounts are gone and the image's empty directories would answer."""
        if vm.id not in self.volumes.opened:
            await self.open_volume(vm, task_id, timeout=timeout)

    async def _volume_for_call(self, vm: WorkVm, task_id: str, tool: str, left: float) -> None:
        """The task volume before a tool call: opened again before every tool that writes (`VOLUME_TOOLS`), else once
        per start of the VM (`volume_ready`); a refusal is the call's `unavailable` with `volume_message`. A VM that
        gives no answer within `left`, what the guest still waits for the call (`VOLUME_LEAST` at least), is a refusal
        as well, so the session hears which VM and device it is and not only that its call ran out of time. A guest
        that waits less than `VOLUME_LEAST` may be gone by then: the next call within `UNCLAIMED_SECONDS` hears a
        refusal the session did not get (`CallFailed.unheard`), once, before the volume is opened anew, also when the
        runner restarted in between (`UnheardStore`)."""
        await self.reports.save()
        began = time.monotonic()
        kept = _kept(self.volumes.unheard, vm.id)
        if kept is not None:
            await self.reports.save()  # taken out of the store before it is told, so no restart tells it again
            raise self._volume_refused(vm.id, kept)
        within = max(VOLUME_LEAST, left)
        opens = self.open_volume if tool in VOLUME_TOOLS else self.volume_ready
        failure: WorkVmError
        try:
            async with asyncio.timeout(within + VOLUME_GRACE):
                await opens(vm, task_id, timeout=within)
            return
        except TimeoutError:
            failure = await self._unopened(vm, EXIT_TIMEOUT, began)
        except WorkVmError as error:
            failure = error
        failed = self.volumes.fails(vm.id, began)
        self.reports.soon()
        raise self._volume_refused(vm.id, Unheard(volume_message(failure), began, failed))

    def _volume_refused(self, workvm_id: str, failure: Unheard) -> CallFailed:
        """The tool error of a volume that did not open, kept for the next call when the session does not get it."""

        def unheard() -> None:
            self.volumes.keep(workvm_id, failure)
            self.reports.soon()

        refused = CallFailed("unavailable", failure.message)
        refused.unheard = unheard
        return refused

    async def _obtain(  # noqa: PLR0915 - the steps of one start in one hold of the slot lock, each named
        self,
        session: LocalSession,
        image: str,
        *,
        scope: str,
        cpus: int,
        implicit: bool = False,
        workvm_id: str | None = None,
        triggered_by: str | None = None,
        kind: str = WORK,
        hub_placed: bool = False,
        placed_as: str | None = None,
        placed_unnamed: bool = False,
        patience: float | None = None,
    ) -> WorkVm:
        """`image`: the ready image, or empty for a start this device cannot take now (`_elsewhere`): it gets its VM
        from the hub on another device or ends `NotPlaced`, and takes nothing here. `placed_as`, `placed_unnamed`: as
        `obtain`; `patience`: as `Waiter`."""

        def placed(vm_id: str) -> None:
            """The purpose of a placed VM from its first row on, before any sample reads it (`placed_scopes`)."""
            if placed_as is not None:
                self.placed_scopes[vm_id] = placed_as
                if placed_unnamed:
                    self.placed_unnamed.add(vm_id)

        async def from_pool() -> WorkVm | None:
            pooled = await self._from_pool(
                session,
                scope,
                cpus,
                image,
                implicit=implicit,
                workvm_id=workvm_id,
                triggered_by=triggered_by,
                within=lambda: self.placed_within(placed_as, cpus),
                placed=placed,
            )
            if pooled is not None:
                self._allocate(pooled.id, scope)
            return pooled

        # a request of a moving task goes through the queue, where a cut decision holds it (`_queued`)
        if (
            self.deps.start_request is None
            and not self.queue
            and not self.deps.moves.closed(session.task_id, session.id)
        ):
            pooled = await from_pool()
            if pooled is not None:
                self._measured(pooled, {"queue": 0.0})
                return pooled

        def build(slot: int) -> WorkVm:
            return self._row(
                session,
                scope=scope,
                cpus=cpus,
                image=image,
                slot=slot,
                lima_name=self.deps.lima_for(slot).name(_lima_suffix()),
                implicit=implicit,
                workvm_id=workvm_id,
                triggered_by=triggered_by,
                disk_gib=disk_gib,
            )

        def build_placed() -> WorkVm:
            """The row of the VM on another device: its image and its instance there are the target's."""
            return self._row(
                session,
                scope=scope,
                cpus=cpus,
                image="",
                slot=records.NO_SLOT,
                lima_name="",
                implicit=implicit,
                workvm_id=workvm_id,
                triggered_by=triggered_by,
            )

        memory_mib = self.deps.settings.sizes[_cores(cpus, self.deps.settings.vm_class)][1]
        # the disk the clone gets: the disk checks reserve it, its row books it; a pool entry holds its own clone's
        disk_gib, pool_gib = await self._clone_disks(cpus, image) if image else (0, 0)
        waiter = Waiter(
            secrets.token_hex(8),
            kind=kind,
            hub_placed=hub_placed,
            task_id=_task_of(session.task_id),
            session_id=session.id,
            cpus=cpus,
            place=_place_key(session, scope),
            org_id=session.org_id,
            build=build_placed if kind == WORK else None,
            elsewhere=not image,
            scope=scope,
            patience=patience,
        )

        async def attempt() -> WorkVm | None:
            """A ready pool entry (`running`, `POOL_CPUS` only), else a free slot with RAM and disk: the row
            `build(slot)` (`starting`). A ready pool entry gives its slot, RAM and disk back to a request that does not
            fit otherwise, the oldest stopped VM its disk - neither while the volume of the slot homes is away: the
            deletion would count as done while the disk stays out of sight (`volume_away`). Every try checks the hub's
            cap again (ADR-1836): a start that waited in the queue while the cap came takes nothing and fails with
            `vm_size_invalid` before it claims a slot, a VM the hub placed here the checks of its order's scope
            (`placed_within`). A start without an image (`_elsewhere`) takes nothing here."""
            if waiter.elsewhere:
                raise NotPlaced
            while True:
                self.within_cap(scope, cpus)
                self.placed_within(placed_as, cpus)
                pooled = await from_pool()
                if pooled is not None:
                    return pooled
                yielded: list[Callable[[], Awaitable[None]]] = []
                inserted = None
                try:
                    async with self.slot_lock:
                        slot = await self._free_slot()
                        fits, free = await self._fits(memory_mib, waiter.admit, kind=kind)
                        refused = self.deps.admission.refusals.get(kind)  # of this look: every look holds the lock
                        disk = await self._disk_fits(disk_gib, cpus, pool_gib=pool_gib)
                        if waiter.yield_pool and slot is not None and fits and not disk:
                            disk = await self._yield_agent_pool(yielded, disk_gib, cpus, pool_gib)
                        if fits and not disk and waiter.admit is not None:
                            waiter.admit.reason = DISK  # the admission let it through; the device's disk holds it back
                        if slot is not None and fits and disk:
                            row = build(slot)
                            waiter.workvm_id = row.id
                            placed(row.id)
                            try:
                                inserted = await self._insert(row)
                            except BaseException:  # no row: no purpose stays behind (`_unplaced`)
                                self._unplaced(row.id)
                                raise
                            self._allocate(inserted.id, scope)  # its life starts here, after the queue (ADR-1849)
                            # it boots: the next one sees its cores taken and its memory settling
                            await self.deps.admission.started(
                                kind, memory_mib=vm_footprint_mib(memory_mib), key=inserted.id
                            )
                finally:  # the claimed pool VMs go now, outside the hold, also when the hold failed (rows deleted)
                    await self._finish_yielded(yielded)
                if inserted is not None:
                    return inserted
                # while the volume is away no pool entry and no stopped VM goes: its deletion would count as done
                if not await self.volume_away() and (
                    await self._drop_one_pooled(free_mib=free, need_mib=memory_mib, disk_short=not disk)
                    or (not disk and await self._drop_one_stopped())
                ):
                    continue
                if await self._make_room(memory_mib, free):
                    continue
                if slot is None and fits and disk and await self._free_a_slot():
                    continue
                waiter.reason = _held_back(fits=fits, disk=disk, refused=refused)
                return None

        queued = time.monotonic()
        try:
            vm = await self._queued(waiter, attempt, memory_mib)
        except NotPlaced:
            self._withdrawn_meanwhile(waiter)  # a cut that came while its ticket and its placement ended
            raise
        phases = {"queue": time.monotonic() - queued}
        if waiter.boot_seconds is not None:  # placed: its target booted it before the hub said that it runs
            phases = {"queue": max(0.0, phases["queue"] - waiter.boot_seconds), "boot": waiter.boot_seconds}
        async with self._handed_over(vm):
            try:
                if vm.state == "starting":
                    vm = await self._boot(vm, phases)
            except BaseException as error:  # a long wait whose start then failed is reported as well
                if phases["queue"] > SLOW_QUEUE_SECONDS and scope != LOGIN_SCOPE:
                    self._slow_start(vm.id, phases["queue"], waiter.reason, _outcome(error))
                raise
            finally:
                await self._leave(waiter)
            self._measured(vm, phases, waiter.reason)
            self._withdrawn_meanwhile(waiter)
        return vm

    def _measured(self, vm: WorkVm, phases: Mapping[str, float], held_back: str | None = None) -> None:
        """Count the phases of a VM start (`start_times`) and log them (`start_phases`; pooled: no clone) with what held
        it back last in the queue (`held_back`: `turn`, `cpu`, `memory`, `disk`, `slot`, or the reason the hub named for
        its ticket, `_hub_held`: `turn`, `busy`, `disk`, ...; `none`). A start that waited
        longer than `SLOW_QUEUE_SECONDS` raises the alarm (`_slow_start`)."""
        cold = "boot" in phases
        times = self.start_times
        times.starts += 1
        times.cold += cold
        for phase, seconds in phases.items():
            times.seconds[phase] += seconds
        queue = phases.get("queue", 0.0)
        parts = " ".join(f"{phase}_ms={int(phases.get(phase, 0.0) * 1000)}" for phase in START_PHASES)
        self.deps.log(
            f"runner.workvm start_phases workvm_id={vm.id} scope={vm.scope} pooled={int(not cold)} {parts}"
            f" total_ms={int(sum(phases.values()) * 1000)} held_back={held_back or 'none'}"
        )
        if queue > SLOW_QUEUE_SECONDS and vm.scope != LOGIN_SCOPE:
            self._slow_start(vm.id, queue, held_back)

    def _slow_start(self, target: str, seconds: float, held_back: str | None, outcome: str = "started") -> None:
        """A request waited longer than `SLOW_QUEUE_SECONDS` in the queue (owner, 2026-12-03: an overload is a bug,
        never a wait for a free VM) - it got its VM (`started`) or left the queue without one (`timeout`, `cancelled`,
        `failed`): log line `runner.alert workvm_start_wait` and the audit row of `Deps.slow_start` with the work VM's
        ID (`none` before one was known; best effort, in the background: the start is never held up by its alarm).
        Never for a login (`LOGIN_SCOPE`): it waits up to its patience by design and its owner gets the link then."""
        times = self.start_times
        times.slow += 1
        self.deps.log(
            f"runner.alert workvm_start_wait workvm_id={target} queue_s={int(seconds)}"
            f" held_back={held_back or 'none'} outcome={outcome}"
        )
        alarm = asyncio.ensure_future(self.deps.slow_start(target, int(seconds), held_back or "none"))
        self.alarms.add(alarm)
        alarm.add_done_callback(self._alarm_done)

    def _alarm_done(self, alarm: asyncio.Future[None]) -> None:
        self.alarms.discard(alarm)
        if not alarm.cancelled() and alarm.exception() is not None:
            self.deps.log(f"runner.workvm start_wait_alert_failed error={type(alarm.exception()).__name__}")

    async def _free_a_slot(self, slot: int | None = None) -> bool:
        """Every slot account is held while the host still has room (or `slot`, the own slot of a stopped VM, is held):
        the slot of the least recently used idle task or session VM (`idle`: no call, no job and not used for
        `decisions.idle.workvm_s` or no working session) is given back - the VM is deleted (`idle`, `retire`; a
        ready pool entry gave its slot before: `_drop_one_pooled`, `_drop_pooled_in`). The accounts only isolate; they
        never hold a request back while an idle VM could give way (owner, 2026-12-03, the queue of up to six minutes
        after a restart). True when a slot was freed."""
        for vm in await self.idle():
            if slot in (None, vm.slot) and await self.retire(vm, reason="idle", unless_busy=True):
                self.deps.log(f"runner.workvm gave_slot slot={vm.slot} workvm_id={vm.id}")
                return True
        return False

    async def _central_start(
        self, waiter: Waiter, attempt: Callable[[], Awaitable[WorkVm | None]], memory_mib: int
    ) -> WorkVm:
        """Collect the hub grant. A physical refusal gives it back without joining a local queue. A VM the hub placed
        on another device is recorded and the ticket polled on until the hub says that it runs (`placed_source`). The
        queue deadline counts from the last answer that says a rollout holds the device closed (`rollout`, PR 3021):
        the hub decides how long such a wait may last. A start this device cannot take now (`Waiter.elsewhere`) names in
        each poll what the device lacks then (`unready`), nothing once it lacks nothing any more, and does not wait for
        a silent hub (`_heard`). Each poll names the scope of the VM while the hub takes it (`_named`), and each poll
        and each placement whose VM does not run yet is held to the hub's cap of that scope again
        (`_still_within_cap`)."""
        send = self.deps.start_request
        assert send is not None
        request = {
            "session_id": waiter.session_id,
            "ticket": waiter.ticket,
            "cpus": waiter.cpus,
            "kind": waiter.kind,
        }
        self.hub_calls[waiter.ticket] = waiter
        _mark_queued(waiter.ticket)
        action = "poll"
        limit = timedelta(seconds=self.deps.settings.queue_seconds)
        deadline = self.deps.now() + limit
        try:
            while self.deps.now() < deadline:
                self._still_within_cap(waiter)
                lacks = await self._lacks(waiter)
                self._withdrawn_meanwhile(waiter)
                asked = self.deps.now()
                answer = await self._ask_hub(
                    waiter, {**request, "action": action, **lacks, **self._named(waiter)}, send
                )
                state = _hub_held(waiter, answer)
                if isinstance(answer, Mapping) and answer.get("rollout") is True:
                    deadline = self.deps.now() + limit
                self._tell_wait(waiter, deadline)
                self._withdrawn_meanwhile(waiter)
                self._heard(waiter, state, asked)
                if state == PLACED and self.deps.placed and waiter.build and not isinstance(answer, str):
                    found = await self._take_placed(waiter, answer, self.deps.placed)
                    if found is not None:
                        return await self._granted(waiter, found)
                    action = "poll"
                    await self.deps.sleep(QUEUE_POLL)
                    continue
                if state == NO_ANSWER:
                    # the hub did not answer this poll: the same ticket asks again, keeping its action and place
                    await self.deps.sleep(QUEUE_POLL)
                    continue
                if state not in ("waiting", "moving", "grant", GRANT_YIELD):
                    raise await self._without_vm(waiter, _request_ended())
                action = "poll"
                # the order holds for the ticket's grant until the runner gives it back: a renewal of the same grant
                # answers `grant` (an answer lost, a held waiter), a refusal or a wait ends it
                waiter.yield_pool = state == GRANT_YIELD or (state == "grant" and waiter.yield_pool)
                if state in ("grant", GRANT_YIELD) and not self._held(waiter):
                    waiter.admit = self.deps.admission.ticket(
                        waiter.kind, memory_mib, task_id=waiter.task_id, cpus=waiter.cpus
                    )
                    if waiter.placement is not None and self.deps.placed is not None:
                        await self.deps.placed.moved_here(self, waiter)
                    found = await attempt()
                    if found is not None:
                        return await self._granted(waiter, found)
                    action = "refuse"
                    waiter.yield_pool = False  # the grant goes back: a new grant brings its own order
                    continue
                await self.deps.sleep(poll_after(answer))
            raise await self._without_vm(waiter, _timed_out(waiter))
        finally:
            await self._end_poll(waiter, request, send)

    def _named(self, waiter: Waiter) -> dict[str, str]:
        """The field `scope` of a request of the waiter's ticket while the device state says the hub takes it
        (`work_cap.start_scope`), read anew for each request: a hub that refuses it is asked that one request once more
        without it (`service.HubLink.start_request`), and the next request names it again."""
        return work_cap.start_scope(waiter.scope or "", self.deps.names_scope())

    async def _take_placed(self, waiter: Waiter, answer: Mapping[str, Any], placed: PlacedSource) -> WorkVm | None:
        """Take the placement of the answer `PLACED` (`placed_source.PlacedSource.take`), held to the cap of the
        waiter's scope once it is recorded unless its VM runs already: a refusal then ends exactly that placement on the
        way out (`_end_poll`), also one whose VM starts in that moment; a VM that runs is held as one of this device
        (`_still_within_cap`)."""
        return await placed.take(self, waiter, answer, held=lambda: self._still_within_cap(waiter))

    def _still_within_cap(self, waiter: Waiter) -> None:
        """A start of a hub ticket is held to the hub's cap of its scope again before each poll and before it takes a
        placement whose VM does not run yet (ADR-1836, ADR-2054): a cap that came while the ticket waited ends it with
        `vm_size_invalid`, as a queued start on this device ends at its next try (`_obtain.attempt`). Its ticket closes
        and an unstarted placement ends on the way out (`_end_poll`). A placed VM that runs already is held as one of
        this device that booted when the cap came: it takes no new job above the cap (`drained`). The test VM of a
        `test.run` (`RUN_SCOPE`) is under no cap."""
        if waiter.scope is not None and waiter.cpus is not None:
            self.within_cap(waiter.scope, waiter.cpus)

    def _tell_wait(self, waiter: Waiter, deadline: datetime) -> None:
        """The session of the operation the start is for reads why it waits, and until when (`Deps.wait_said`)."""
        if waiter.tells is not None:
            self.deps.wait_said(waiter.tells, waiter.hub_message, deadline.timestamp())

    async def _end_poll(
        self, waiter: Waiter, request: dict[str, Any], send: Callable[[Mapping[str, Any]], Awaitable[Any]]
    ) -> None:
        """The poll of a hub ticket is over, however it ended: its session reads of no wait any more (`_tell_wait`), a
        placement without its VM ends first, and the ticket ends also when that fails."""
        if waiter.tells is not None:
            self.deps.wait_said(waiter.tells, None, self.deps.now().timestamp())
        try:
            await self._abandon_placed(waiter)
        finally:
            await self._end_ticket(waiter, request, send)

    def _heard(self, waiter: Waiter, state: str, asked: datetime) -> None:
        """Note the hub's answer to the poll sent at `asked`. A start with a limit for a silent hub (`_hub_time`) ends
        `NotPlaced` when its next poll would have no time left, so the session gets the device's own reason soon."""
        if state != NO_ANSWER:
            waiter.silent_since = None
            return
        waiter.silent_since = waiter.silent_since or asked
        left = self._hub_time(waiter)
        if left is not None and left <= QUEUE_POLL:
            raise NotPlaced

    def _hub_time(self, waiter: Waiter) -> float | None:
        """How long a start this device cannot take (`Waiter.elsewhere`) still waits for a hub that does not answer, in
        seconds: `SILENT_HUB_S` from the first poll without an answer. None: no such limit, for every other start and
        for one with a placement, whose VM may run on the other device."""
        if not waiter.elsewhere or waiter.placement is not None:
            return None
        since = waiter.silent_since
        silent = 0.0 if since is None else (self.deps.now() - since).total_seconds()
        return min(max(SILENT_HUB_S - silent, 0.0), SILENT_HUB_S)

    async def _ask_hub(
        self, waiter: Waiter, body: dict[str, Any], send: Callable[[Mapping[str, Any]], Awaitable[Any]]
    ) -> str | Mapping[str, Any]:
        """The hub's answer to one request of the ticket. Its `impossible` ends the start with the hub's sentence, but
        one this device could not take as every end without a VM (`_without_vm`). A hub that takes the request and never
        answers holds such a start no longer than one that cannot be reached (`_hub_time`). A hub that refuses the
        field `scope` is asked that one request once more without it by `send` itself
        (`service.HubLink.start_request`)."""
        limit = asyncio.timeout(self._hub_time(waiter))
        try:
            async with limit:
                answer: str | Mapping[str, Any] = await send(body)
        except TimeoutError:
            if not limit.expired():
                raise
            waiter.silent_since = waiter.silent_since or self.deps.now()
            raise NotPlaced from None
        except HubImpossible as ended:
            if waiter.elsewhere:
                raise await self._without_vm(waiter, ended) from None
            raise
        return answer

    async def _without_vm(self, waiter: Waiter, ended: OperationFailed) -> Exception:
        """How a hub ticket without a VM ends its start: `ended`, but `NotPlaced` for one this device could not take, so
        its own checks name why (`_elsewhere`). Not once the VM recorded for its placement was given up meanwhile (a
        release, the end of its session): nobody wants that start any more."""
        if not waiter.elsewhere:
            return ended
        if waiter.placement is not None:
            row = await records.get(self.deps.db, str(waiter.workvm_id))
            if row is None or row.state != "starting":
                return ended
        return NotPlaced()

    async def _lacks(self, waiter: Waiter) -> dict[str, str]:
        """The field `unready` of the next poll of a start this device could not take (`Waiter.elsewhere`)."""
        reason = await self._unready() if waiter.elsewhere else None
        return {} if reason is None else {"unready": reason}

    async def _end_ticket(
        self, waiter: Waiter, request: dict[str, Any], send: Callable[[Mapping[str, Any]], Awaitable[Any]]
    ) -> None:
        """The poll of a hub ticket is over: a start without its VM closes the ticket, a granted one keeps the request
        for the close after its boot (`_leave`).

        A start this device could not take (`Waiter.elsewhere`) waits for the answer to the close at most
        `SILENT_HUB_S`, and not at all for a hub that was silent already; the close goes on by itself (`closing`). One
        that never reaches the hub leaves nothing behind there: no poll renews the ticket any more, so its lease lapses
        after 30 s (`agent_hub.capacity.starts.LEASE`), 90 s with a placement (`ATTEMPT_LEASE`). From then on it holds
        no grant and counts as no waiting start, though its row stays. A placement this runner never heard of ends
        before its VM started with its target's next report (`agent_hub.workplace.store.source_gone`), afterwards
        because this runner does not name it among those it holds (`held` there)."""
        self.hub_calls.pop(waiter.ticket, None)
        if waiter.granted:
            waiter.grant = request
            return
        waiter.left.set()
        close = self._close_ticket(request, send)
        if not waiter.elsewhere:
            await close
            return
        closing = asyncio.create_task(close, name=f"{TEARDOWN}{waiter.ticket}")
        self.closing.add(closing)
        closing.add_done_callback(self.closing.discard)
        await asyncio.wait({closing}, timeout=SILENT_HUB_S if waiter.silent_since is None else 0)

    @staticmethod
    async def _close_ticket(request: dict[str, Any], send: Callable[[Mapping[str, Any]], Awaitable[Any]]) -> None:
        with contextlib.suppress(Exception):
            await send({**request, "action": "close"})

    async def _granted(self, waiter: Waiter, found: WorkVm) -> WorkVm:
        """The start of a hub ticket has its VM: it leaves the queue once its caller has it (`_leave`)."""
        await self._decided(waiter, found)
        waiter.granted = True
        self.queue.append(waiter)  # only booting, removed by _leave after boot
        return found

    async def _abandon_placed(self, waiter: Waiter) -> None:
        """A start that ends without its VM ends its placement on the other device as well, also when its caller is
        cancelled meanwhile (`placed_source.PlacedSource.abandon`). Once it is granted `_handed_over` does."""
        if waiter.granted or waiter.placement is None or self.deps.placed is None:
            return
        await self._end_placed(waiter.workvm_id or waiter.ticket, self.deps.placed.abandon(self, waiter))

    async def _end_placed(self, name: str, ending: Coroutine[Any, Any, None]) -> None:
        """Run `ending` of a placed VM (or of the ticket `name`) to its end, also when the caller is cancelled."""
        try:
            await _to_the_end(asyncio.create_task(ending, name=f"{TEARDOWN}{name}"))
        except Exception as error:  # the pass of the placed VMs ends what is left
            self.deps.log(f"runner.workvm placed_abandon_failed workvm_id={name} {self._unexpected(error)}")

    async def _queued(self, waiter: Waiter, attempt: Callable[[], Awaitable[WorkVm | None]], memory_mib: int) -> WorkVm:
        """Hub admission for connected runners. A transport failure never selects standalone mode. The work VM of a
        login (`Waiter.patience`) has no task the hub could give a ticket for: it waits in this device's own queue."""
        if self.deps.start_request is not None and waiter.patience is None:
            if waiter.task_id and waiter.session_id and waiter.slot is None and not waiter.hub_placed:
                return await self._central_start(waiter, attempt, memory_mib)
            # A hub-placed central build already has its order. Like a disk resume or the
            # proof of an update it gets one immediate physical check without a second ticket.
            self._withdrawn_meanwhile(waiter)
            if not self._held(waiter):
                found = await attempt()
                if found is not None:
                    await self._decided(waiter, found)
                    waiter.granted = True
                    self.queue.append(waiter)
                    return found
            if waiter.hub_placed:  # a central build reports the refusal through the build protocol
                # the device's own physical refusal of a VM the hub placed, before any VM exists: the one cause the
                # central build reports as `refused`, so the hub places just that VM on another device (ADR-1774 1.4)
                raise OperationFailed(
                    "workvm_unavailable", message="No capacity for the device-bound VM.", cause=PLACED_REFUSED
                )
            # a resume or a proof can start only on this device: no room now is a capacity outcome, never final
            raise NoRoom(
                waiter.reason,
                retry_after=ASK_AGAIN_S,
                message="No room for the VM on its device right now; ask again.",
            )
        return await self._standalone_start(waiter, attempt, memory_mib)

    async def _standalone_start(
        self, waiter: Waiter, attempt: Callable[[], Awaitable[WorkVm | None]], memory_mib: int
    ) -> WorkVm:
        """Wait in the queue until it is the waiter's turn (`_turn`) and `attempt` finds capacity, at most
        `decisions.queue.workvm_s` or its shorter `patience` (then `timeout`, retryable). The waiter stays in the queue,
        `granted`, until the caller leaves it (`_leave`) once its VM runs; a time-out, a cancelled operation or a
        failing step leave it at once. Meanwhile it holds its place in the device's admission (`waiter.admit`): freed
        room goes to the kind with the fewest active instances first, then to the older request.

        The place belongs to the task or session (`Place`, `waiter.place`): the waiter stands where the first request
        of it stood, and a time-out keeps the place for the next request (its answer names the device, the place, an
        estimate and the kept time, `_wait_text`); the place ends with the VM, another failure or the end of its
        session or task."""
        place = self._place(waiter.place)
        waiter.since = place.since
        later = next((i for i, other in enumerate(self.queue) if other.since > waiter.since), len(self.queue))
        self.queue.insert(later, waiter)
        _mark_queued(waiter.ticket)
        most = self.deps.settings.queue_seconds
        deadline = self.deps.now() + timedelta(seconds=most if waiter.patience is None else min(most, waiter.patience))
        began, logged = place.began, None
        begun = time.monotonic()
        try:
            # the mirror names the place's first age, as the admission's ticket and its metric do; a login's wait is by
            # design (`patience`) and would make the doctor's `workvm_queue` judge the queue `stuck`
            if waiter.patience is None:
                await records.wait_add(self.deps.db, waiter.ticket, waiter.slot, place.began)
            async with self.deps.admission.waits(
                waiter.kind, memory_mib, task_id=waiter.task_id, cpus=waiter.cpus, since=place.since
            ) as admit:
                waiter.admit = admit
                while True:
                    self._withdrawn_meanwhile(waiter)  # its task moves: its place and slot go to the others
                    # taken before the look: a slot freed while the request looks wakes the pause below at once
                    released = self.released
                    held = self._held(waiter)  # a cut decision of its task runs: it takes nothing now
                    turn = not held and await self._turn(waiter)
                    # a login whose patience ended takes nothing more: its request needs the time left for the link
                    late = waiter.patience is not None and self.deps.now() >= deadline
                    if turn and not late:
                        found = await attempt()
                        if found is not None:
                            await self._took(waiter, place, found)
                            return found
                    elif not held and not turn:
                        admit.reason = waiter.reason = TURN  # a request before it in the FIFO goes first
                    if logged is None or (self.deps.now() - logged).total_seconds() >= WAIT_LOG_S:
                        logged = self.deps.now()
                        self._log_wait(waiter, turn, (logged - began).total_seconds(), held=held)
                    if self.deps.now() >= deadline:
                        # the name first: no await between the keep and the raise, so no request of the key takes the
                        # kept place up before this one's `except` looks at it
                        where = await self._device(waiter.org_id)
                        # a cut withdrew it during the name's await (`withdraw`, `forget_places`): `device_short`, and
                        # no kept place comes back for the task that moves
                        self._withdrawn_meanwhile(waiter)
                        waited_s = (self.deps.now() - began).total_seconds()
                        self._keep_place(waiter, place)
                        # retryable for the caller, never retried inside the operation: a retry after more than 60 s
                        # ends the pipeline's retries at once (`operations.pipeline`), also for a short queue time
                        raise NoRoom(
                            waiter.reason, retry_after=self.deps.settings.queue_seconds + ASK_AGAIN_S,
                            message=self._wait_text(waiter, waited_s, where),
                        )  # fmt: skip
                    await self._pause(released)
        except BaseException as error:
            # only the queue time-out above keeps the place; any other end - also a `timeout` that `attempt` raises for
            # a slot taken meanwhile (`_insert`, `_from_pool`) - ends it (second review of bf842933), except an implicit
            # start cancelled for a larger one of its scope (`_implicit`): that one continues the place
            if _resized():
                self._keep_place(waiter, place)
            elif place.kept_until is None:
                self._end_place(waiter, place)
            await self._leave(waiter)
            waited = time.monotonic() - begun
            if waited > SLOW_QUEUE_SECONDS and waiter.patience is None:  # a long wait that ended without a VM
                self._slow_start(_wait_target(waiter), waited, waiter.reason, _outcome(error))
            raise

    async def _took(self, waiter: Waiter, place: Place, found: WorkVm) -> None:
        """The waiter of this device's own queue has its VM: its place ends, and the mirror and the doctor learn it."""
        await self._decided(waiter, found)
        waiter.granted = True
        self._end_place(waiter, place)
        # it waits no more: the mirror (`agent-runner doctor` `workvm_queue`) counts the queue only, not the clone and
        # boot that follow
        with contextlib.suppress(Exception):
            await records.wait_remove(self.deps.db, waiter.ticket)
        # every grant - a new VM, a pool entry, a stopped VM started again: the doctor reports the time since as
        # `granted_s` and the release preflight judges by it (ADR-953); a measurement only, a failure is ignored
        with contextlib.suppress(Exception):
            await records.granted(self.deps.db, self.deps.now())

    def _held(self, waiter: Waiter) -> bool:
        """A cut decision of the request's task runs, or decided the cut and `withdraw` has not run yet: the gate of
        the task is closed (`sessions.moving`, without an `await` before the decision checks anything). The request
        takes nothing then - no pool entry, no slot - and does not hold back the requests behind it (`_turn`); what a
        look that began before took waits for the decision (`_decided`). So no start of the task is granted between a
        cut decision and the withdrawal (ADR-631 section 6 step 3.3). Its admission ticket stays, though: during the
        decision window a held request's RAM still counts ahead of the requests behind it (a short window, accepted)."""
        return waiter.task_id is not None and waiter.task_id in self.deps.moves.gated

    def _withdrawn_meanwhile(self, waiter: Waiter) -> None:
        """A request taken out for a move fails `device_short`: one withdrawn by a cut (`withdraw`) - a waiting one at
        its next look (`_queued`), one withdrawn after it got its slot once its start ended (the VM it started stays the
        task's and ends with the task's sessions; the turn is not given it) -, and one of a session that leaves this
        device (the leaving mark of a release or a cut) unless a cut decision holds it (`_held`). A test run's or a
        browser's VM on another device does not stay: only this start knew it, so it ends (`_handed_over`)."""
        leaving = waiter.session_id in self.deps.moves.leaving and not self._held(waiter)
        if waiter.withdrawn or leaving:
            raise OperationFailed("device_short", message=WITHDRAWN)

    async def _decided(self, waiter: Waiter, found: WorkVm) -> None:
        """What a look took goes to the request only once no cut decision of its task holds it (`_held`: the gate
        closed while it looked); a request withdrawn meanwhile, or whose session leaves, gives it back
        (`_give_back`) and fails `device_short` - also one cancelled while it waits here."""
        try:
            while self._held(waiter) and not waiter.withdrawn:
                await self._pause(self.released)  # `withdraw` and the opened gate wake it
            self._withdrawn_meanwhile(waiter)
        except BaseException:
            await self._give_back(waiter, found)
            raise

    def wake(self) -> None:
        """The gate of a task opened (a cut decision answered `busy`): its held requests look again at once."""
        self._wake()

    async def _give_back(self, waiter: Waiter, vm: WorkVm) -> None:
        """What a withdrawn request took in its last look goes back before anything runs (ADR-631 section 6 step 3.3):
        a stopped VM it was about to start stays stopped with its disk, a new row that was not cloned yet is gone
        (`session_ended`). A ready pool entry it was given already runs: it stays the task's VM, ended with the task's
        sessions like every other."""
        if vm.state == "starting" and waiter.slot is not None:
            await records.update(self.deps.db, vm.id, expect=("starting",), state="stopped")
        elif vm.state == "starting":
            await records.update(
                self.deps.db, vm.id, state="deleted", deleted_at=self.deps.now(), delete_reason="session_ended"
            )
            self.allocated.pop(vm.id, None)
        self.deps.log(f"runner.workvm withdrawn_after_look workvm_id={vm.id} state={vm.state}")
        self._wake()

    def _place(self, key: tuple[str, str] | None) -> Place:
        """The place a new request of `key` waits in (`Place`): the place a time-out of `key` kept, else a new one at
        the back. A request of `key` that comes while another one of it waits (parallel test runs, the CI jobs of one
        session) gets a place of its own: only the request after a time-out continues an old place, so no key keeps
        its first age for ever by always having one request waiting (review of 2026-12-02). Places kept after a
        time-out that nobody took up again end here."""
        now = self.deps.now()
        for gone in [k for k, p in self.places.items() if p.kept_until is not None and p.kept_until <= now]:
            del self.places[gone]
        found = None if key is None else self.places.get(key)
        if found is not None and found.kept_until is not None:
            found.kept_until = None  # taken up again: it waits from its first age on
            return found
        fresh = Place(self.deps.admission.clock(), now)
        if key is not None and found is None:
            self.places[key] = fresh
        return fresh

    def _keep_place(self, waiter: Waiter, place: Place) -> None:
        """A time-out keeps the request's place for `_kept_seconds` - the one of its key, or its own when the key holds
        none (a parallel request whose key's place ended meanwhile)."""
        key = waiter.place
        if key is None or self.places.get(key) not in (None, place):
            return  # the key's place belongs to another request of it that still waits
        place.kept_until = self.deps.now() + timedelta(seconds=self._kept_seconds())
        self.places[key] = place

    def _kept_seconds(self) -> float:
        """How long a time-out keeps the place: the wait its answer asks for before the next request (`retry_after`,
        `decisions.queue.workvm_s` + `ASK_AGAIN_S`) and another `decisions.queue.workvm_s` for the session to come back
        - a place kept only as long as that wait is gone when the session asks again after it (2026-12-07: five requests
          of
        one session in 80 minutes, each at the back of a queue of 39 to 68). Bounded: a kept place holds nobody back
        while nobody of it waits, and it ends when nobody took it up in that time."""
        return 2 * self.deps.settings.queue_seconds + ASK_AGAIN_S

    def _renew_place(self, key: tuple[str, str]) -> None:
        """An implicit start that timed out while no call waited keeps its answer for the next call (`start_failed`):
        that call is the first to tell the session, and the session waits from then on before it asks again. The place
        of the start's scope (the implicit start's key is its place's key, `_start_key`, `_place_key`) is kept for
        `_kept_seconds` from this answer on, once and only while it is still kept - an expired place stays gone."""
        place = self.places.get(key)
        now = self.deps.now()
        if place is not None and place.kept_until is not None and place.kept_until > now:
            place.kept_until = now + timedelta(seconds=self._kept_seconds())

    async def _device(self, org_id: str) -> str:
        """How the texts of a request of the organization `org_id` name this device: by the name that organization
        gave it (`Deps.device_name`), else as "this device" (also when the name cannot be read: the answer never fails
        for its name). The messages are printable ASCII (`output_workvm_starting.message`, the operation's message): a
        label's accents are dropped (an accented letter keeps its base letter), another character outside ASCII is
        left out and a control character becomes `?`; a label with nothing left is "this device"."""
        try:
            name = await self.deps.device_name(org_id)
        except Exception as error:
            self.deps.log(f"runner.workvm device_name_failed error={type(error).__name__}")
            name = None
        shown = _ascii(unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()).strip()
        return f'the device "{shown}"' if shown else "this device"

    def _end_place(self, waiter: Waiter, place: Place) -> None:
        """The place ends: its VM came, or the request failed otherwise."""
        key = waiter.place
        if key is not None and self.places.get(key) is place:
            del self.places[key]

    def forget_places(self, *ids: str) -> None:
        """The places of a session or task that ended (`session_ended`, `close_task`)."""
        for key in [key for key in self.places if key[1] in ids]:
            del self.places[key]

    def _wait_text(self, waiter: Waiter, waited_s: float, where: str) -> str:
        """The answer of a request that waited `decisions.queue.workvm_s` in vain on the device `where` (`_device`): its
        place, how many wait, an honest estimate from the admissions of the last half hour (`Admission.estimate_s`),
        and that the place is kept and for how long (`_kept_seconds`)."""
        ahead = [other for other in self.queue[: self.queue.index(waiter)] if not other.granted]
        place, waiting = len(ahead) + 1, sum(1 for other in self.queue if not other.granted)
        estimate, count, window = self.deps.admission.estimate_s(waiter.kind, place)
        if estimate is None:
            outlook = f"no VM of this kind started on this device in the last {_minutes(window)}, so no estimate"
        else:
            outlook = (
                f"at the rate of the last {_minutes(window)} ({count} started) the turn comes in about"
                f" {_minutes(estimate)} - an estimate, not a promise"
            )
        return (
            f"{where[0].upper()}{where[1:]} is busy: no work VM could start yet (waited {_minutes(waited_s)})."
            f" Place {place} of {waiting} in its queue; {outlook}. The place is kept for"
            f" {_minutes(self._kept_seconds())}: request again within that time and the request continues from it"
            " instead of starting at the back."
        )

    def _log_wait(self, waiter: Waiter, turn: bool, waited_s: float, *, held: bool = False) -> None:
        """Why the request still waits, with the numbers (Release 44: 55 requests waited up to 13 minutes and no line
        said why): a cut decision of its task that holds it (`_held`), its place in the queue, else the admission's
        last refusal of its kind."""
        refusal = self.deps.admission.refusals.get(waiter.kind)
        numbers: dict[str, Any]
        if not turn:  # also while a cut decision of its task holds it (`_held`): it takes no turn then
            reason, numbers = "held" if held else "queue", {}
        elif waiter.reason in (DISK, SLOT):
            reason, numbers = waiter.reason, {}
        elif refusal is not None:
            reason, numbers = str(refusal.reason), dict(refusal.numbers)
        else:
            reason, numbers = "slot", {}  # no slot, disk or RAM after the idle VMs gave way
        detail = "".join(f" {key}={value}" for key, value in numbers.items())
        self.deps.log(
            f"runner.workvm admission_wait ticket={waiter.ticket} kind={waiter.kind} waited_s={int(waited_s)}"
            f" reason={reason}{detail}"
        )

    async def _turn(self, waiter: Waiter) -> bool:
        """FIFO: the waiter goes when every request before it that has not got its VM yet is a stopped VM whose own
        slot another VM holds (it cannot start now anyway). A request that got its VM (`granted`) no longer holds the
        ones behind it while it boots: its row (`starting`) already holds its slot, RAM and disk, so the next start
        is judged on what is really left (HOT-42: before, every work VM waited for the boot of the one before it -
        5-6 minutes in the queue with 310 GiB free; owner, 2026-12-01: a wait for a place while the host has
        reserves is a bug). A request a cut decision holds (`_held`) holds no one back either."""
        before = [
            other for other in self.queue[: self.queue.index(waiter)] if not other.granted and not self._held(other)
        ]
        if any(other.slot is None for other in before):
            return False
        held = await records.vm_slots(self.deps.db) if before else set()
        return all(other.slot in held for other in before)

    async def _pause(self, since: asyncio.Event) -> None:
        """Wait `QUEUE_POLL` seconds or until a slot, RAM or a place in the queue became free (`_wake`) - also when that
        happened after `since` was taken (the request was looking then): no wake is lost."""
        released = asyncio.ensure_future(since.wait())
        polled = asyncio.ensure_future(self.deps.sleep(QUEUE_POLL))
        try:
            done, _pending = await asyncio.wait({released, polled}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            released.cancel()
            polled.cancel()
        for finished in done:
            finished.result()  # a failing sleep fails the wait (the request leaves the queue)

    def _wake(self) -> None:
        """Something became free: every waiting request looks again at once."""
        self.released.set()
        self.released = asyncio.Event()

    async def _leave(self, waiter: Waiter) -> None:
        self.queue.remove(waiter)  # once: `_queued` leaves on a failure, else its caller after the start
        waiter.left.set()
        self._wake()
        if waiter.grant is not None and self.deps.start_request is not None:
            with contextlib.suppress(Exception):
                await self.deps.start_request({**waiter.grant, "action": "close"})
            return
        with contextlib.suppress(Exception):  # the mirror is for display; the queue itself is `queue`
            await records.wait_remove(self.deps.db, waiter.ticket)

    async def _make_room(self, memory_mib: int, free_mib: int) -> bool:
        """When the RAM is short for a VM of `memory_mib`, idle work VMs give way first (ADR-364: nobody waits or is
        refused while an idle VM could give the room back): True when one was ended, so the request looks again."""
        need = vm_footprint_mib(memory_mib)
        return free_mib < need and await self.give_way(need - free_mib, pool=False) > 0

    async def pressure_pass(self) -> int:
        """Watch the host while VMs run (ADR-364): when the memory the host really has free falls below the reserve
        (without a measurement: the promised memory over its bound), idle work VMs give way until it is back; running
        work is never ended. The VMs still settling do not count here (`Deps.real_free_memory_mib`): they hold back new
        starts, never stop an idle VM.
        Returns the MiB given back. Nothing while the volume of the slot homes is away (`volume_away`)."""
        if await self.volume_away():
            return 0
        free = await (self.deps.real_free_memory_mib or self.deps.free_memory_mib)()
        if free >= 0:
            return 0
        released = await self.give_way(-free)
        self.deps.log(f"runner.workvm pressure short_mib={-free} released_mib={released}")
        return released

    async def _drop_one_stopped(self) -> bool:
        """Give the disk of a stopped VM back to a waiting request (the disk room is short; a stopped VM holds no
        slot): the oldest that held nothing unsaved (`_saved`), else the oldest, none a call waits for (`_resuming`) and
        none whose disk is kept for a placement (`_kept_for_hub`).
        The reason of the deletion is `idle`. True when it left the stopped VMs: a stopped VM whose slot another VM
        holds and that Lima did not delete stays stopped (`_delete_parked`), and one a call started again meanwhile
        stays as well, so the request waits for the next wake instead of asking Lima again at once. None goes while the
        network boundary does not hold: its session cannot fetch its files then (`delete`, `claim`)."""
        stopped = [vm for vm in await self._reclaimable() if not self.resuming[vm.id]]
        if not stopped:
            return False
        oldest = next((vm for vm in stopped if self._saved(vm)), stopped[0])
        await self.delete(oldest, reason="idle", claim="disk")
        return not await self._still_usable(oldest.id)

    async def _reclaimable(self) -> list[WorkVm]:
        """The stopped work VMs whose disk a start may take back, the oldest first: none whose disk is kept for a
        placement (`_kept_for_hub`), so none of those is counted as room either (`disk_figures`,
        `_yield_agent_pool`)."""
        return [vm for vm in await records.live(self.deps.db, "stopped") if not self._kept_for_hub(vm)]

    async def can_start(self, cpus: int, *, kind: str = WORK) -> bool:
        """Whether a new VM of `cpus` cores would start now as `kind` (`start_refusal` names nothing against it)."""
        return await self.start_refusal(cpus, kind=kind) is None

    async def start_refusal(self, cpus: int, *, kind: str = WORK) -> str | None:
        """What keeps a new VM of `cpus` cores from starting now as `kind` - a look, no reservation; the CI controller
        acquires a job only when nothing does (`ci.area`, `capacity`), and its queued checks name the answer: `image`
        (no ready image and boundary), `slot` (every slot taken), the reason of the device's admission (`cpu`,
        `memory`, `disk`, `macos`, `turn`; `admission.REASONS`, `memory` for a refusal that names none) or `disk` (the
        disk room). None: it would start."""
        memory_mib = self.deps.settings.sizes[_cores(cpus, self.deps.settings.vm_class)][1]
        image = await self.available()
        if image is None:
            return NO_IMAGE
        disk_gib, pool_gib = await self._clone_disks(cpus, image)
        async with self.slot_lock:
            if await self._free_slot() is None:
                return NO_SLOT
            verdict, _free = await self._judged(memory_mib, kind=kind)
            if not verdict.admitted:
                return known_reason(verdict.reason) or MEMORY
            return None if await self._disk_fits(disk_gib, cpus, pool_gib=pool_gib) else DISK

    async def held_by_runs(self, cpus: int, reason: str | None) -> bool:
        """Whether the test runs that went on over the restart (`kept_runs`) hold the room for which a new VM of `cpus`
        cores was refused with `reason` (`NoRoom.reason`): it still lacks that room, and with what their VMs measurably
        hold it would fit. Only RAM, disk or a slot, which any one of them gives back; a busy CPU, another request's
        turn, an unknown reason or a slot whose port something else holds is no evidence against them. Their
        configured size is none either, nor is anything a guest says, which its root may make up: a VM counts with
        the RAM and the disk the host itself measured for it, and with nothing while that is not known."""
        kept = [vm for vm in await records.live(self.deps.db, "running") if vm.id in self.kept_runs]
        if not kept or reason not in (MEMORY, DISK, SLOT):
            return False
        if reason == SLOT and set(range(self.deps.settings.slots)) - await records.used_slots(self.deps.db):
            return False
        _cpus, memory_mib, disk_gib = self.deps.settings.sizes[_cores(cpus, self.deps.settings.vm_class)]
        need_mib, start_mib = vm_footprint_mib(memory_mib), diskfit.start_gib(disk_gib) * 1024
        disk = await self.deps.disk_measured(self.pool_gib)
        if disk is None:
            return False
        free_mib, room_mib = await self.deps.free_memory_mib(), disk.room_mib()
        if (reason == MEMORY and free_mib >= need_mib) or (reason == DISK and room_mib >= start_mib):
            return False  # what refused it is over: no evidence of who held it
        held_mib = sum((await self.deps.footprints_mib([vm.slot for vm in kept])).values())
        written_mib = sum(disk.written_mib.get(vm.lima_name, 0) for vm in kept)
        return free_mib + held_mib >= need_mib and room_mib + written_mib >= start_mib

    async def _fits(self, memory_mib: int, own: Ticket | None = None, *, kind: str = WORK) -> tuple[bool, int]:
        """Whether the device's one admission admits a work, browser or test VM of `memory_mib` now (`_judged`), and
        the free RAM. Call it under `slot_lock` (the admission's transaction)."""
        verdict, room = await self._judged(memory_mib, own, kind=kind)
        return verdict.admitted, room

    async def _judged(self, memory_mib: int, own: Ticket | None = None, *, kind: str = WORK) -> tuple[Verdict, int]:
        """The verdict of the device's one admission for a work, browser or test VM of `memory_mib` now (CPU; the RAM
        above `MEMORY_RESERVE_MIB` that every VM and every admitted workgroup VM in flight leave, less what waiting
        requests of other kinds that go first need - `own` is the request's place), and that free RAM. The disk room
        is `_disk_fits`; the slot accounts only isolate. Call it under `slot_lock` (the admission's transaction)."""
        room = await self.deps.free_memory_mib()
        # the VM's memory and its host share (its Lima helper, `vm.capacity.VM_HOST_MIB`), counted at its start; a work
        # VM a request waits for (`own`) has no other device: a busy CPU holds it back only while another start boots
        # (`Demand.booting`); a CI VM, a look (`can_start`) and the pool refill keep the CPU as a hard bound
        booting = None if own is None or kind == CI else sum(1 for waiter in self.queue if waiter.granted)
        verdict = await self.deps.admission.judge(
            Demand(kind, vm_footprint_mib(memory_mib), booting=booting), Device(free_mib=room), own
        )
        return verdict, room

    async def _free_slot(self) -> int | None:
        """The free slot with the fewest stopped VMs (their own slot stays free for their start when it can), among the
        slots whose local SSH port (`ssh_port_base + slot`, the instance's `.ssh.localPort`) nobody holds now
        (`Deps.port_free`).

        Each slot has one fixed port, and the lowest free slot is taken first, so a slot is given again seconds after
        its VM went. On 2026-12-14 from about 11 UTC half of the starts on the platform device failed: the host agent of
        the new instance found its port still bound (`listen tcp 127.0.0.1:47237: bind: address already in use`, Lima
        then reports the start `Exiting:true`) - by the previous instance of the slot that was still exiting or by an
        instance the runner no longer tracks. A slot whose port is taken is skipped (`runner.workvm slot_port_busy`,
        once per slot until its port is free again); it is free again as soon as the port is."""
        used = await records.used_slots(self.deps.db)
        parked = await records.parked(self.deps.db)
        free = [slot for slot in range(self.deps.settings.slots) if slot not in used and self._slot_port_free(slot)]
        return min(free, key=lambda slot: (parked.get(slot, 0), slot)) if free else None

    def _slot_port_free(self, slot: int) -> bool:
        """Nobody holds the slot's SSH port now (`Deps.port_free`); a taken one is logged once until it is free again
        (`runner.workvm slot_port_busy`). Also the resume of a stopped VM in its own slot asks it (`_resume_queued`)."""
        port = self.deps.settings.ssh_port_base + slot
        if not self.deps.port_free(port):
            if slot not in self.busy_port_slots:
                self.busy_port_slots.add(slot)
                self.deps.log(f"runner.workvm slot_port_busy slot={slot} port={port}")
            return False
        self.busy_port_slots.discard(slot)
        return True

    async def slot_state(self) -> SlotState:
        """The slots now: held (a VM that is not stopped, a pool entry), free, the stopped VMs and the waiting
        requests - and the capacity that decides: RAM a new work VM may use, CPU load, disk in use."""
        total = self.deps.settings.slots
        held = len(await records.used_slots(self.deps.db))
        stopped = len(await records.live(self.deps.db, "stopped"))
        return SlotState(
            total,
            held,
            max(0, total - held),
            stopped,
            len(self.queue),
            memory_free_mib=max(0, await self.deps.free_memory_mib()),
            cpu_load=await self.deps.admission.cpu_load(),
            disk_used_gib=await records.disk_in_use(self.deps.db, self.pool_gib),
            kinds=await self.deps.admission.summary(),
            unresponsive=self.unresponsive(),
            cpu_idle_cores=None if self.deps.admission.sample is None else self.deps.admission.sample.idle_cores,
            waited_s=self.deps.admission.oldest_wait(),
            image_outdated=int(await self.image_check() is not None),
            boundary_ok=total == 0 or await self._boundary_holds(),
            volume_ok=total == 0 or await self.deps.volume_ok(),
        )

    def _row(
        self,
        session: LocalSession,
        *,
        scope: str,
        cpus: int,
        image: str,
        slot: int,
        lima_name: str,
        implicit: bool,
        triggered_by: str | None = None,
        state: str = "starting",
        workvm_id: str | None = None,
        disk_gib: int | None = None,
    ) -> WorkVm:
        """The row of a new VM of `cpus` cores: RAM and disk follow (`vm_size`), the disk `disk_gib` when given (the
        disk of a clone, `_clone_gib`); it names no size name (migration `20261214120000_vm_size_cores`)."""
        cpus, memory_mib, cores_gib = self.deps.settings.sizes[_cores(cpus, self.deps.settings.vm_class)]
        disk_gib = cores_gib if disk_gib is None else disk_gib
        now = self.deps.now()
        return WorkVm(
            id=workvm_id or new_workvm_id(),
            lima_name=lima_name,
            slot=slot,
            scope=scope,
            task_id=session.task_id,
            session_id=None if scope == "task" else session.id,
            requested_by=session.id,
            implicit=implicit,
            org_id=session.org_id,
            wg_id=session.wg_id,
            owner_id=session.owner_id,
            size=None,
            cpus=cpus,
            memory_mib=memory_mib,
            disk_gib=disk_gib,
            image=image,
            state=state,
            created_at=now,
            last_used_at=now,
            stopped_at=None,
            triggered_by=triggered_by,
        )

    def _clone_gib(self, cpus: int, base_gib: int) -> int:
        """The disk a new VM of `cpus` cores gets as a clone of a base of `base_gib` (`Deps.base_disk_gib`, asked
        before `slot_lock`): the disk of its cores, or the base's disk when that is larger (Lima never shrinks the disk
        of a clone, `_clone_disk`). The disk checks reserve it and the row records it."""
        return max(self.deps.settings.sizes[_cores(cpus, self.deps.settings.vm_class)][2], base_gib)

    async def _clone_disks(self, cpus: int, image: str) -> tuple[int, int]:
        """The disk of a new clone of `cpus` cores and the disk of a pool entry, both clones of the base of `image`
        (`_clone_gib`, kept as `pool_gib`); asked before `slot_lock`."""
        base_gib = await self.deps.base_disk_gib(image)
        self.base_gib = base_gib  # reported (`disk_figures`): no clone of this base gets less disk
        self.pool_gib = self._clone_gib(POOL_CPUS, base_gib)
        return self._clone_gib(cpus, base_gib), self.pool_gib

    async def _insert(self, row: WorkVm) -> WorkVm:
        try:
            return await records.insert(self.deps.db, row)
        except RunnerError:
            raise OperationFailed("timeout", retryable=True, message="The work VM slot was taken; try again.") from None

    def _sets(self, vm: WorkVm) -> list[str]:
        """The `limactl clone --set` expressions of the VM: its cores, RAM and disk in its slot."""
        sets = [f".cpus={vm.cpus}", f'.memory="{vm.memory_mib // 1024}GiB"', f'.disk="{vm.disk_gib}GiB"']
        sets.append(f".ssh.localPort={self.deps.settings.ssh_port_base + vm.slot}")
        sets.append(".dns=[" + ",".join(f'"{address}"' for address in firewall.resolvers()) + "]")
        return sets

    async def _clone_and_start(self, probe: WorkVm, phases: dict[str, float] | None = None) -> WorkVm:
        """Clone, start and wait for the VM; the seconds of each phase go into `phases` when given. Returns the VM with
        the disk its clone really got (`_clone_disk`). A base or clone that failed is made once more, from
        the image that is ready now, when `_replaced` allows it. A VM the guard or a release ends from here on does not
        start (`_asked_start`), and one ended while it became ready does not come up: from its end on nobody gets it,
        and until then it is noted (`came_up`), so the guard deletes no VM a session may have written to."""
        lima = self.deps.lima_for(probe.slot)
        asked = await self._asked_start(probe)
        lap = time.monotonic()
        async with self._base_lock(probe.slot):  # no `_end_bases` between the base and its clone
            try:
                probe = await self._clone(lima, probe)
            except (LimaError, WorkVmError) as error:
                replaced = await self._replaced(lima, probe, error)
                asked = await self._asked_start(probe)  # another start: what the failed clone left was deleted
                probe = await self._clone(lima, replaced)
        lap = _lap(phases, "clone", lap)
        self._boots_within(probe)  # the last check of a placed VM: no await between it and `limactl start`
        await blocking(lima.start, probe.lima_name, asked=asked)
        lap = _lap(phases, "boot", lap)
        await self._wait_ready(probe)
        _lap(phases, "ready", lap)
        if asked.over():  # one step with the note: every end from now on finds it
            raise LimaError("lima_cut_off", "start")
        if probe.id != POOL_PROBE_ID:
            self.came_up.add(probe.id)
        return probe

    def _ask_start(self, lima_name: str) -> Asked:
        """The start of an instance, asked for now: an end from now on holds for it (`lima.ask`). The caller looks at
        the boundary only after it: a guard that begins later ends this start, and one that began before knows it
        (`started_since`) and leaves it to that look."""
        if self.started_since is not None:
            self.started_since.add(lima_name)
        return ask(lima_name)

    async def _asked_start(self, probe: WorkVm) -> Asked:
        """`_ask_start` for a new VM, before its clone. It is refused when the boundary does not hold (the request
        looked before its wait in the queue) or when its row is `starting` no more: the guard or a release deleted it.
        An entry of the pool has no row yet; one taken out meanwhile goes after its start (`_keep_started`)."""
        asked = self._ask_start(probe.lima_name)
        if await self._boundary_holds():
            current = None if probe.id == POOL_PROBE_ID else await records.get(self.deps.db, probe.id)
            if probe.id == POOL_PROBE_ID or (current is not None and current.state == "starting"):
                return asked
            raise LimaError("lima_cut_off", "start")
        raise NoBoundary("lima_cut_off", "start")

    async def _clone(self, lima: Lima, probe: WorkVm) -> WorkVm:
        """Clone the VM from its slot's base of its image, under the slot's base lock: a cancelled start gives the lock
        back only once its clone ended (`lima.settled`), so `_end_bases` never deletes a base a clone still reads."""
        base = await self.deps.base_for(probe.slot, probe.image)
        probe = await self._clone_disk(lima, base, probe)
        await settled(lima.clone, base, probe.lima_name, sets=self._sets(probe))
        return probe

    async def _replaced(self, lima: Lima, probe: WorkVm, error: LimaError | WorkVmError) -> WorkVm:
        """The VM of the failed clone with the image that is ready now, or `error` again when its image was not
        replaced or what the clone left cannot be deleted. A device keeps one work image (`image.KEEP_READY`), so a
        build may retire the image of a start at any moment until its clone ended: before its base is looked up
        (`workvm_image_missing`), while Lima creates the base from the exported disk or, in self mode, while it clones
        the image instance. What the clone left goes, and the row names the new image. A pool entry fails instead
        (`POOL_PROBE_ID`, no row yet), and the next refill makes it."""
        if probe.id == POOL_PROBE_ID or (isinstance(error, WorkVmError) and error.code != "workvm_image_missing"):
            raise error
        ready = await records.ready_image(self.deps.db)
        if ready is None or ready == probe.image:
            raise error
        try:
            await settled(lima.delete, probe.lima_name)
        except LimaError:
            raise error from None
        self.deps.log(f"runner.workvm image_replaced workvm_id={probe.id} image={ready}")
        # with the booked disk: the base of the new image may be smaller than the one before (`_clone_disk`)
        kept = await records.update(self.deps.db, probe.id, expect=("starting",), image=ready, disk_gib=probe.disk_gib)
        if kept is None:  # the guard or a release ended it meanwhile
            raise error
        return replace(probe, image=ready)

    async def _clone_disk(self, lima: Lima, base: str, probe: WorkVm) -> WorkVm:
        """The VM with the disk its clone gets: the larger of its booked disk (`probe.disk_gib`, `_clone_gib`) and the
        disk of the base it is cloned from (`Instance.disk_bytes`, read from Lima before every clone, never assumed).

        Lima grows the disk of a clone but cannot shrink it: `limactl clone --set .disk` of less than the base's disk
        fails ("shrinking the disk (50GiB --> 25GiB) is not supported", every start on class M5 devices on 2026-12-15).
        This is a physical limit of Lima, not a policy (ADR-820). The booked disk already holds the base's disk
        (`Deps.base_disk_gib`); a base that is larger still - an older one whose replacement failed (`Bases`), or the
        image instance in self mode - is the safety net here, logged (`clone_disk`). A row records the disk the VM
        really holds (`disk_gib`), so the disk booking (`_disk_fits`, `records.disk_in_use`,
        `vm.records.disk_promised`) counts it; a pool entry has no row before it is assigned (`_probe`). A base Lima
        does not list by name (a foreign name) leaves the booked disk."""
        try:
            found = await blocking(lima.get, base)
        except LimaError:
            found = None
        base_gib = 0 if found is None else math.ceil(found.disk_bytes / GIB)
        if base_gib <= probe.disk_gib:
            return probe
        self.deps.log(f"runner.workvm clone_disk workvm_id={probe.id} booked_gib={probe.disk_gib} base_gib={base_gib}")
        if probe.id != POOL_PROBE_ID:
            await records.update(self.deps.db, probe.id, disk_gib=base_gib)
        return replace(probe, disk_gib=base_gib)

    async def _boot(self, vm: WorkVm, phases: dict[str, float]) -> WorkVm:
        """Clone, start and wait for the `starting` row's VM (the cold path, empty pool or a larger size). It runs only
        when its row is still `starting` then: one the guard or a release ended meanwhile is deleted. One the guard
        ended is refused for the boundary, also when that holds again by now (`guard_rounds`)."""
        rounds = self.guard_rounds
        try:
            await self._clone_and_start(vm, phases)
            running = await records.update(
                self.deps.db, vm.id, expect=("starting",), state="running", last_used_at=self.deps.now()
            )
            if running is None:
                raise LimaError("lima_cut_off", "start")
        except _OverCap as over:  # the cap of its order's scope came before `limactl start`: nothing booted
            await self._remove(vm, reason="failed")
            self.allocated.pop(vm.id, None)
            raise over.refusal from None
        except (LimaError, WorkVmError) as error:
            self.start_times.failures += 1
            self.deps.log(f"runner.workvm start_failed workvm_id={vm.id} {failure(error)}")
            # looked at before the deletion, which takes its time: the boundary may be back after it
            ended = isinstance(error, NoBoundary) or self.guard_rounds != rounds
            refused = ended or not await self._boundary_holds()
            await self._remove(vm, reason="failed")
            self.allocated.pop(vm.id, None)
            if refused:
                raise OperationFailed("workvm_unavailable", message=NO_BOUNDARY) from None
            raise OperationFailed("upstream_error", retryable=True, message=not_started(error)) from None
        self.deps.log(
            f"runner.workvm created workvm_id={vm.id} slot={vm.slot} cpus={vm.cpus} scope={vm.scope} pooled=0"
        )
        return running

    # -- warm pool (spec 11 section 7) -------------------------------------------------------------------------

    async def _from_pool(
        self,
        session: LocalSession,
        scope: str,
        cpus: int,
        image: str,
        *,
        implicit: bool,
        workvm_id: str | None = None,
        triggered_by: str | None = None,
        within: Callable[[], None] = lambda: None,
        placed: Callable[[str], None] = lambda _vm_id: None,
    ) -> WorkVm | None:
        """Assign a ready pool entry (a row update) when the cores are the pool's (`POOL_CPUS`); None: none fits or it
        is unhealthy (then the request continues on the cold path). None as well while the pool keeps no entry
        (`pool_target` 0: the hub names no warm reserve VMs, ADR-1824): the VM is cloned on demand, and an entry left
        from before goes with the next `pool_pass`. `within`: the last check before the entry, which runs already, is
        assigned (`placed_within` of a VM the hub placed here), with no await between them. `placed`: registers the
        purpose of a VM the hub placed here (`placed_scopes`) inside the transaction that writes its running row, so no
        sample - also one during the health check below - reads that row without it; an assignment that fails or takes
        nothing takes it back (`_unplaced`), and an unhealthy VM keeps it for the sample of its end (`purpose_of`)."""
        if self.pool_target() == 0 or cpus != POOL_CPUS:
            return None
        disk_gib = self._clone_gib(cpus, await self.deps.base_disk_gib(image))
        registered: list[str] = []

        def build(lima_name: str, slot: int) -> WorkVm:
            row = self._row(
                session,
                scope=scope,
                cpus=cpus,
                image=image,
                slot=slot,
                lima_name=lima_name,
                implicit=implicit,
                triggered_by=triggered_by,
                state="running",
                workvm_id=workvm_id,
                disk_gib=disk_gib,
            )
            placed(row.id)  # in the transaction of the row, before any sample can read it
            registered.append(row.id)
            return row

        within()  # a VM the hub placed here: the last check of its order's scope, no await before it is assigned
        try:
            vm = await records.pool_assign(self.deps.db, image, self.deps.settings.sizes[cpus][1], disk_gib, build)
        except RunnerError:
            self._unplaced(*registered)
            raise OperationFailed("timeout", retryable=True, message="The work VM slot was taken; try again.") from None
        except BaseException:
            self._unplaced(*registered)
            raise
        if vm is None:
            self._unplaced(*registered)
            return None
        # its work starts now and touches the guest's memory: it settles (ADR-364 addendum of 2026-12-15)
        self.deps.admission.settle(vm_footprint_mib(vm.memory_mib), vm.id)
        self.pool_wanted.set()
        result = await self.deps.shell_for(vm)(
            jobs.list_argv(), stdin=None, timeout=POOL_HEALTH_TIMEOUT, limit=jobs.LIST_LIMIT
        )
        if result.returncode != 0:
            self.deps.log(f"runner.workvm pool_unhealthy workvm_id={vm.id} slot={vm.slot}")
            # its purpose stays for the sample of its end, which takes it out (`purpose_of`, `_forget_gone`)
            await self._remove(vm, reason="failed")
            self.allocated.pop(vm.id, None)
            return None
        self.deps.log(
            f"runner.workvm created workvm_id={vm.id} slot={vm.slot} cpus={vm.cpus} scope={vm.scope} pooled=1"
        )
        return vm

    def _unplaced(self, *vm_ids: str) -> None:
        """The purpose of placed VMs whose row never became visible goes (`placed_scopes`, `placed_unnamed`): an insert
        or a pool assignment that failed or took nothing."""
        for vm_id in vm_ids:
            self.placed_scopes.pop(vm_id, None)
            self.placed_unnamed.discard(vm_id)

    def _probe(self, entry: Pooled, disk_gib: int) -> WorkVm:
        """A row-shaped handle of a pool entry of `disk_gib` (`_clone_gib`) for Lima and the shell (no row exists
        before it is assigned)."""
        cpus, memory_mib, _cores_gib = self.deps.settings.sizes[POOL_CPUS]
        return WorkVm(
            id=POOL_PROBE_ID,
            lima_name=entry.lima_name,
            slot=entry.slot,
            scope="task",
            task_id=NO_ID,
            session_id=None,
            requested_by=NO_ID,
            implicit=False,
            org_id=NO_ID,
            wg_id=NO_ID,
            owner_id=None,
            size=None,
            cpus=cpus,
            memory_mib=memory_mib,
            disk_gib=disk_gib,
            image=entry.image,
            state=entry.state,
            created_at=entry.created_at,
            last_used_at=entry.created_at,
            stopped_at=None,
        )

    def pool_target(self) -> int:
        """The ready entries to keep now: `Settings.pool_size` while the hub's device state names warm reserve VMs
        (`Deps.warm_pool` True, ADR-1824), none otherwise."""
        return self.deps.settings.pool_size if self.deps.warm_pool() is True else 0

    async def pool_pass(self) -> int:
        """Keep `pool_target` ready VMs of `POOL_CPUS` cores of the current image (entries of another image, or all when
        no image is offered, go); never while a request waits, never into the RAM of the last free such VM. Starts at
        most one entry per pass so the other passes of the daemon task never wait behind a long refill; when more are
        missing it sets `pool_wanted` for the next pass at once. Returns the number of entries started (0 or 1).
        Nothing while the volume of the slot homes is away (`volume_away`): no image is offered then, every entry would
        go and its deletion count as done while its disk stays.

        While the hub's device state names no warm reserve VMs (`Deps.warm_pool` False, ADR-1824) it starts none and
        gives back every entry there is (`_warm_switch`, `_drop`: only the caller whose removal took the row deletes
        the VM, so an entry `_from_pool` assigned meanwhile stays a work VM); while it has named nothing yet (None) it
        holds the pool as it is. An entry whose start ends after the switch went off goes at once instead of becoming
        ready (`_keep_started`)."""
        self.pool_wanted.clear()  # also while held: a set wish would make the daemon round loop without its wait
        size = await self._warm_switch()
        if size == 0 or await self.volume_away():
            return 0
        image = await self.available()
        memory_mib = self.deps.settings.sizes[POOL_CPUS][1]
        disk_gib = None if image is None else (await self._clone_disks(POOL_CPUS, image))[0]  # before `slot_lock`
        for entry in await records.pool(self.deps.db):
            # an entry of another image or of another class of the device (its RAM), one made before its disk was
            # recorded (an upgrade, even with the same image) or one with less disk than a clone gets now is never
            # handed out; one cloned from a larger base keeps its truthful larger disk
            if (
                entry.image != image
                or entry.memory_mib != memory_mib
                or entry.disk_gib is None
                or disk_gib is None
                or entry.disk_gib < disk_gib
            ):
                await self._step("pool_pass", "pool_entry", self._drop(entry))
        if image is None or disk_gib is None or self.queue:
            return 0
        async with self.slot_lock:
            slot = await self._free_slot()
            if (
                len(await records.pool(self.deps.db)) >= size
                or slot is None
                or not (await self._fits(2 * memory_mib))[0]
                or not await self._disk_fits(2 * disk_gib, POOL_CPUS, count=2, pool_gib=disk_gib, spare=1)
            ):
                return 0
            lima_name = self.deps.lima_for(slot).name(_lima_suffix())
            entry = Pooled(lima_name, slot, image, memory_mib, "starting", self.deps.now(), disk_gib)
            await records.pool_add(self.deps.db, entry)
        begun = time.monotonic()
        try:
            cloned = await self._clone_and_start(self._probe(entry, disk_gib))
        except Exception as error:  # any failure: the entry goes, so it never holds its slot (HOT-59)
            self.start_times.failures += 1
            cause = failure(error) if isinstance(error, (LimaError, WorkVmError)) else self._unexpected(error)
            self.deps.log(f"runner.workvm pool_failed slot={slot} {cause}")
            await self._drop(entry)
            return 0
        # the entry records the disk its clone really got: a base larger than expected gave it more (`_clone_disk`)
        if not await self._keep_started(entry, cloned.disk_gib):
            return 0
        self.deps.log(f"runner.workvm pool_ready slot={slot} start_ms={int((time.monotonic() - begun) * 1000)}")
        if len(await records.pool(self.deps.db)) < size:
            self.pool_wanted.set()
        return 1

    async def _warm_switch(self) -> int:
        """`pool_target` after carrying out the hub's `warm_pool` (ADR-1824): each change is logged once
        (`runner.workvm warm_pool state=on|off|unknown`, a value that is no boolean as `state=unreadable
        cause=decision_missing`), and while it is off every entry is given back (`_drop`), not
        while the volume of the slot homes is away (`volume_away`); unknown (no device state yet) touches nothing."""
        warm = self.deps.warm_pool()
        state = warm_pool_state(warm, self.deps.warm_pool_unreadable())
        if state != self.warm_seen:
            self.warm_seen = state
            line = " ".join(f"{key}={value}" for key, value in warm_pool_fields(state).items())
            self.deps.log(f"runner.workvm warm_pool {line}")
        if warm is False and not await self.volume_away():
            for entry in await records.pool(self.deps.db):
                await self._step("pool_pass", "pool_entry", self._drop(entry))
        return self.pool_target()

    async def _keep_started(self, entry: Pooled, disk_gib: int) -> bool:
        """Mark the started entry ready with the disk its clone really got (`disk_gib`); False when it went while it
        started (guard, restart: its VM goes too) or the hub switched the reserve off meanwhile (ADR-1824: the entry and
        its VM go)."""
        if not await records.pool_ready(self.deps.db, entry.lima_name, self.deps.now(), disk_gib):
            await self._delete_instance(entry)
            return False
        if self.deps.warm_pool() is False:
            await self._drop(entry)
            return False
        return True

    async def _drop(self, entry: Pooled) -> None:
        """Remove the entry, then its VM: only the caller whose removal took the row deletes the instance (a
        concurrent assignment turned it into a work VM)."""
        if await records.pool_remove(self.deps.db, entry.lima_name):
            await self._delete_instance(entry)
            self._wake()

    async def _delete_instance(self, entry: Pooled, *, bases: bool = True) -> bool:
        """Delete the instance of an entry taken out of the pool; False when Lima did not (its VM may still run).
        `bases` False: the clone bases of its slot are left to the sweep (`_end_bases` asks the store)."""
        if self._beyond(entry):  # no Lima as its account (HOT-57)
            kind = "retired" if self._retired(entry) else "unavailable"
            self.deps.log(f"runner.workvm pool_slot_{kind} slot={entry.slot}")
            return True
        try:
            await blocking(self.deps.lima_for(entry.slot).delete, entry.lima_name)
        except LimaError as error:
            self.deps.log(f"runner.workvm pool_delete_failed slot={entry.slot} {failure(error)}")
        except Exception as error:  # the sweep deletes the instance as an orphan later (HOT-59)
            self.deps.log(f"runner.workvm pool_delete_failed slot={entry.slot} {self._unexpected(error)}")
        else:
            if bases:
                await self._end_bases(entry.slot, ended=entry.lima_name)
            return True
        return False

    async def _disk_fits(self, disk_gib: int, cpus: int, count: int = 1, *, pool_gib: int, spare: int = 0) -> bool:
        """The device's last physical check of the disk of `count` new VMs (`disk_gib` together, each charged as a
        start, `diskfit.start_gib`; `cpus` only names them): the hub's rule with the hub's constants (ADR-2928) on what
        is measured now - of every volume the new disks land on (the container, and the work volume while it has a limit
        of its own) the free space less its reserve less the VMs being started there (`Deps.disk_measured`,
        `diskfit.Figures.room_mib`). At the reserve nothing new starts; what running disks could still take and the
        number of VMs decide nothing. `spare`: the further starts that must fit beside them, for a VM the hub did not
        ask for (the warm pool). `pool_gib` is the disk of a pool entry recorded without its own. Unknown figures: the
        hub's judgement stands."""
        del cpus
        found = await self.deps.disk_measured(pool_gib)
        if found is None:
            return True
        need = diskfit.start_gib(-(-disk_gib // count)) * count + diskfit.START_GIB * spare
        return need * 1024 <= found.room_mib()

    async def space_pass(self) -> int:
        """Give disk back in time (ADR-2928): while the device's room holds no further start (`diskfit.Figures.room_mib`
        below `START_GIB`; the hub places nothing new here then), one VM nobody uses goes
        per pass - a ready pool entry of the work VMs, else a ready warm VM of the sessions, else the oldest stopped
        work VM. Running work is never ended. One per pass, so the next pass judges by the space measured after it.
        The number given back (0 or 1); nothing while the figures are not known or the volume of the slot homes is
        away. Each change between short and not short is logged once."""
        if await self.volume_away():
            return 0
        found = await self.deps.disk_measured(self.pool_gib)
        room = None if found is None else found.room_mib()
        short = room is not None and room < diskfit.START_GIB * 1024
        if short != self.space_short:
            self.space_short = short
            self.deps.log(f"runner.workvm space_{'short' if short else 'ok'} room_mib={room}")
        if not short:
            return 0
        if await self._drop_one_pooled(free_mib=0, need_mib=0, disk_short=True):
            given = "pool"
        else:
            async with self.slot_lock:
                finish = await self.deps.claim_agent_pool()
            if finish is not None:
                await self._finish_yielded([finish])
                given = "agent_pool"
            elif await self._drop_one_stopped():
                given = "stopped"
            else:
                return 0
        self.deps.log(f"runner.workvm space_given_back from={given} room_mib={room}")
        return 1

    async def _yield_agent_pool(
        self, yielded: list[Callable[[], Awaitable[None]]], disk_gib: int, cpus: int, pool_gib: int
    ) -> bool:
        """Carry out the hub's order of a `GRANT_YIELD` (WORK-DISK.md): claim ready agent pool VMs one by one
        (`Deps.claim_agent_pool`, only unassigned ones) until the start's disk fits or none is left; the caller holds
        `slot_lock` and books its row in the same hold, so no refill takes the disk meanwhile, and runs the deletions
        collected in `yielded` after it left the lock. Whether the disk fits now. While the start's own reclaimable disk
        is there - a ready work VM pool entry or a stopped work VM (`_reclaimable`), which `attempt` drops next - no
        agent pool VM goes: the reserve yields only when it alone blocks the start."""
        if not await self.volume_away() and (
            any(entry.state == "ready" for entry in await records.pool(self.deps.db)) or await self._reclaimable()
        ):
            return False
        while (finish := await self.deps.claim_agent_pool()) is not None:
            yielded.append(finish)
            if await self._disk_fits(disk_gib, cpus, pool_gib=pool_gib):
                return True
        return False

    async def _finish_yielded(self, yielded: list[Callable[[], Awaitable[None]]]) -> None:
        """Delete the agent pool VMs claimed for a start (`_yield_agent_pool`), each on its own: their rows are deleted
        already, so a failure is logged (the VM area's reconciliation removes an instance without a row) and never stops
        the next one or the start."""
        for finish in yielded:
            try:
                await finish()
            except Exception as error:  # the instance outlives its row: the VM area's reconciliation deletes it
                self.deps.log(f"runner.workvm pool_yield_delete_failed {self._unexpected(error)}")

    async def disk_figures(self) -> dict[str, int]:
        """The disk figures of the heartbeat's capacity, measured only and judged only by the hub (rule E-76;
        contracts/changes/DISK-MEASURED.md, #1855): the free space per volume, what the disks there may still take
        (display only; `Deps.disk_measured`, `agent_runner.vm.diskfit`), when they were measured (`disk_measured_s`, the
        runner's wall clock in seconds, taken before the measurement), `workvm_disk_reclaim_mib`, what a start takes
        back by itself (the ready pool entries and the stopped work VMs, `_reclaimable`), and `workvm_disk_base_mib`,
        the disk of the current image's clone base (no clone gets less, `_clone_gib`; 0 before it was asked). None while
        the free space is not known: the hub then judges the device as a runner before these figures."""
        # the time first, then the measurement: every row it reads is at least as new as this time, so the hub counts
        # every grant and VM after it (less a margin) as not held yet (`diskroom.RESERVED_SQL`, review 2 of #1855)
        measured_s = int(self.deps.now().timestamp())
        found = await self.deps.disk_measured(self.pool_gib)
        if found is None:
            return {}
        # what a start takes back by itself when its disk is short: a ready pool entry (`_drop_one_pooled`, or taken
        # by a start of its cores) and the oldest stopped work VM (`_drop_one_stopped`); deleting a disk frees at least
        # its nominal size (what it may still take and what it wrote on its own), as the base reported it
        ready = [entry for entry in await records.pool(self.deps.db) if entry.state == "ready"]
        # each ready entry with the disk its clone really got (#1858), as `records.disk_in_use` books it
        pooled = sum(self.pool_gib if entry.disk_gib is None else int(entry.disk_gib) for entry in ready)
        stopped = sum(vm.disk_gib or 0 for vm in await self._reclaimable())
        return {
            **found.heartbeat(),
            "disk_measured_s": measured_s,
            "workvm_disk_reclaim_mib": (pooled + stopped) * 1024,
            "workvm_disk_base_mib": self.base_gib * 1024,
            # what the ready agent pool VMs (session VMs in the container) would give back on the hub's order of a
            # `grant_yield`: their whole disks, which the container's growth counts (`Waiter.yield_pool`)
            "workvm_disk_pool_mib": await self.deps.agent_pool_gib() * 1024,
        }

    async def _drop_one_pooled(self, *, free_mib: int, need_mib: int, disk_short: bool) -> bool:
        """Give the slot, RAM and disk of the oldest `ready` pool entry back (a `starting` one belongs to the running
        refill) - when the disk is short or the RAM of all ready entries would make the request fit; False otherwise
        or when there is none."""
        ready = [entry for entry in await records.pool(self.deps.db) if entry.state == "ready"]
        if not ready or (not disk_short and free_mib + sum(entry.memory_mib for entry in ready) < need_mib):
            return False
        await self._drop(ready[0])
        return True

    async def _wait_ready(self, vm: WorkVm) -> None:
        shell = self.deps.shell_for(vm)
        deadline = self.deps.now() + timedelta(seconds=READY_TIMEOUT)
        probes = 0
        while True:
            result = await shell(jobs.list_argv(), stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT)
            if result.returncode == 0:
                return
            if self.deps.now() >= deadline:
                raise WorkVmError("workvm_not_ready")
            await self.deps.sleep(READY_POLL_S[min(probes, len(READY_POLL_S) - 1)])
            probes += 1

    async def image_check(self) -> str | None:
        """Compare the `ready` work image with the runner's own sources (`image.freshness`, HOT-60): an image built
        from other `images/` lacks the VM side of the runner's fixes (HOT-45 never reached the VMs). The image is used
        all the same; the alarm is the log line `runner.alert workvm_image_outdated` (once per image) and the gauge
        `agent_runner_workvm_image_outdated`; the root maintenance builds a new one. Returns the outdated image's name
        (None: current, no image yet or no own tag). Runs at the daemon's start (`reconcile`) and with every look at the
        slots (`slot_state`)."""
        tag = self.deps.image_tag
        ready = None if tag is None else await records.ready_image(self.deps.db)
        if tag is None or image.freshness(tag, ready) != image.OUTDATED:
            self.outdated = None
            return None
        assert ready is not None
        if self.outdated != ready:
            self.deps.log(
                f"runner.alert workvm_image_outdated image={ready} image_tag={image.tag_of(ready) or 'none'}"
                f" source_tag={tag}: rebuild it with `agent-runner workvm image build`"
            )
        self.outdated = ready
        return ready

    def _result(self, vm: WorkVm, *, created: bool, started: datetime, choice: Choice | None = None) -> dict[str, Any]:
        ready_ms = max(0, int((self.deps.now() - started).total_seconds() * 1000))
        result: dict[str, Any] = {
            "workvm_id": vm.id,
            "state": "running",
            "scope": vm.scope,
            "cpus": vm.cpus,
            "memory_mib": vm.memory_mib,
            "disk_gib": vm.disk_gib,
            "created": created,
            "ready_ms": ready_ms,
        }
        if choice is not None:
            result["resources"] = choice.body()
        return result

    async def release(self, session: LocalSession, params: Mapping[str, Any]) -> dict[str, Any]:
        """`workvm.release`: the VM of the scope goes. A subagent works only in its own session VM (`_vm_of`,
        `request`), so its release only ever reaches that one, whatever `scope` it names - before, a subagent's
        release without `scope` (`task` by default) deleted the task VM of its main session in the middle of its jobs.
        A subagent's release, and a main session's release of its own scope, cancel the start of that scope still in
        flight as well (`_leave_own_scope`). The task VM stays while another session holds it (`_held_by`: a job of
        another live session, a tool call in progress, or - while another live main session exists - any start of the VM
        in flight (an implicit start, an explicit `workvm.request` or a resume, `_start_in_flight`), a job from before a
        restart or a job list that cannot be read): the answer is `released: false` with `in_use` (log
        `release_refused ... holders=<n>`); a running job of another session is never ended by a release. The check
        runs under the VM's lock in `_delete` (`keep_for`), and the calls are looked at again after the VM is marked
        `deleting`, as `unless_busy` does: a call that began meanwhile keeps the VM as well."""
        own = session.id if session.parent_id is not None or params.get("scope", "task") == "session" else None
        cancelled = None
        if own is not None:
            # a main session that gives its own VM back works in the task VM; its own VM still starting goes as well
            # (a subagent's own start in flight too: the subagent has no other VM)
            cancelled = await self._leave_own_scope(session, reason="released")
        vm = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=own)
        if vm is None:
            return {"released": False} if cancelled is None else {"released": True, "workvm_id": cancelled.vm.id}
        holders: set[str] = set()
        keep_for = None if own is not None else session
        deleted = await self.delete(vm, reason="released", by=session.id, keep_for=keep_for, holders=holders)
        if not deleted and not holders and await self._still_usable(vm.id):
            # a stopped VM whose slot another VM holds and that Lima did not delete (`_delete_parked`), or a VM that
            # started meanwhile: it is still the scope's VM, so the release says so instead of `released`
            self.deps.log(f"runner.workvm release_failed workvm_id={vm.id} session_id={session.id}")
            raise OperationFailed("upstream_error", retryable=True, message=RELEASE_FAILED)
        if holders:
            self.deps.log(
                f"runner.workvm release_refused workvm_id={vm.id} session_id={session.id} cause=in_use"
                f" holders={len(holders)}"
            )
            return {"released": False, "workvm_id": vm.id, "in_use": True}
        self.deps.log(f"runner.workvm release workvm_id={vm.id} scope={vm.scope} session_id={session.id}")
        return {"released": True, "workvm_id": vm.id}

    async def _held_by(self, vm: WorkVm, session: LocalSession) -> set[str]:
        """What holds the VM for another session now (called under the VM's lock): a tool call in progress (`call`),
        any start of the VM in flight - whichever session triggered it, the releasing one too - while another live main
        session of the task exists (`start`, `_start_in_flight`: an implicit start and a call waiting for it in
        `_implicit` until the call counts itself, an explicit `workvm.request` of the VM's scope that obtains a new VM
        until it answered, and the resume of a stopped VM until its caller has it - a call is counted in `calls` only
        once the VM runs, a request never, and no start holds the VM's lock while it waits or boots), and every job
        running in the VM's
        job list that belongs to another live session (its run) or that this daemon did not start - a job from before
        a restart - while another live main session of the task exists (`job:<id>`; a subagent never works in the task
        VM). A list that cannot be read keeps every run of another session, and - as a job the daemon does not know -
        the VM itself while another live main session of the task exists (`jobs_unreadable`; after a restart the
        daemon knows no run at all): nothing is ended on a guess."""
        holders = {"call"} if self.calls[vm.id] else set()
        if self._start_in_flight(vm) and await records.live_main_sessions(
            self.deps.db, vm.task_id, except_id=session.id
        ):
            holders.add("start")
        if vm.state != "running":
            return holders  # no job runs in a VM that does not run
        known = {job_id: run.identity.session_id for job_id, run in self.runs.items() if run.workvm_id == vm.id}
        try:
            running = {str(job["job_id"]) for job in await self._jobs(vm) if job["state"] == "running"}
        except WorkVmError:
            running = set(known)
            if await records.live_main_sessions(self.deps.db, vm.task_id, except_id=session.id):
                holders.add("jobs_unreadable")
        for job_id in sorted(running):
            owner = known.get(job_id)
            if owner is None:
                if await records.live_main_sessions(self.deps.db, vm.task_id, except_id=session.id):
                    holders.add(f"job:{job_id}")
            elif owner != session.id and await records.session_live(self.deps.db, owner):
                holders.add(owner)
        return holders

    async def _leave_own_scope(self, session: LocalSession, *, reason: str | None = None) -> Starting | None:
        """The session leaves its own scope - a main session works in the task VM again (`_own_scope`, ADR-390): a
        start of its own scope still in flight is cancelled (`_cancel_starts`; what it left goes with `reason`, else
        `failed`), and its own scope and its kept start failure are forgotten. A call resizing that start (`_implicit`)
        may begin a larger one meanwhile: that one goes as well, until no start of the scope is in flight. Returns the
        last start it cancelled itself."""
        key = ("session", session.id)
        cancelled: Starting | None = None
        while self.starting.get(key) is not None:
            for start in await self._cancel_starts([key], reason=reason):
                cancelled = start
        self.own_scope.discard(session.id)
        self.start_failed.pop(key, None)
        return cancelled

    async def delete(
        self,
        vm: WorkVm,
        *,
        reason: str,
        unless_busy: bool = False,
        retiring: bool = False,
        look: Look | None = None,
        by: str | None = None,
        keep_for: LocalSession | None = None,
        holders: set[str] | None = None,
        saved_for: Mapping[str, str | None] | None = None,
        began: str | None = None,
        ask: bool = True,
        claim: Literal["age", "disk"] | None = None,
        lost: bool = False,
    ) -> bool:
        """Tear the VM down (temporary VMs, ADR-059 decision 8): record its runs, keep their logs, delete it, record
        its runtime. Shielded: a cancelled caller never leaves a VM half torn down. True when this call deleted it (a
        failed deletion leaves the row `deleting` for the sweep - a stopped VM whose slot another VM holds stays
        `stopped` instead, `_delete_parked`). With `unless_busy` (a VM replaced by a larger one,
        ADR-390) only a running VM without a call or a job in progress, or a stopped one, goes - checked under the
        VM's lock before it is marked `deleting`, and the calls again after, also one that began and ended meanwhile;
        else `InUse` and the VM stays as it was. With `retiring` (`retire`) only a VM goes that still runs under the
        VM's lock, else False, and one that ends for `idle` stays for a call as well. `look`: what the caller saw before
        it asked for the jobs; the VM stays when it was used since (`_used_since`), looked at the same two times. A job
        still running ends with the VM and keeps why (`lost_jobs`; `by`: the releasing session). `keep_for` (a
        release, `release`): what holds the VM for another session (`_held_by`) is looked at under the VM's lock before
        the VM is marked, and the calls again after; whatever holds it goes into `holders`, the VM stays as it was and
        the answer is False. A VM that stays keeps the reason its row had (`_restore`, `_held_for_jobs`).
        With `saved_for` (`give_back_pass`: the suspended
        sessions, `records.suspended_users`, whose checkpoints hold what is in it) only a VM goes that is still stopped
        since the same stop with nothing unsaved and without a call, while exactly these sessions could still use it and
        are suspended - looked at under the VM's lock, in one step with the mark (`_mark_deleting`); else False. With
        `began` (the cleanup of a failed start) nothing is deleted once a newer start of the VM began
        (`_newer_start`). `ask` False: its processes ended already, so its jobs are settled without asking it. With
        `claim` (a stopped VM that goes in the idle pass, `age`, or for the room of its `disk`) only a VM goes that is
        still stopped since the stop the caller read and that no call waits for, while the network boundary holds and no
        round of its guard runs: a call may have started it again meanwhile, and the guard renews the time of its stop
        (`_mark_deleting`). Its disk may not be kept for a placement either (`_kept_for_hub`); no keep time of this
        device holds it (ADR-5782). `lost`: the hub said that the VM's placement on
        another device ended, so its jobs are not asked and what became of them is not known (`Ended.lost`); a VM of
        another placement under its ID stays, looked at under the VM's lock."""
        work = self._delete(
            vm,
            reason=reason,
            unless_busy=unless_busy,
            retiring=retiring,
            look=look,
            by=by,
            keep_for=keep_for,
            holders=holders,
            saved_for=saved_for,
            began=began,
            ask=ask,
            claim=claim,
            lost=lost,
        )
        return await asyncio.shield(asyncio.create_task(self._deleting(vm, work), name=f"{TEARDOWN}{vm.id}"))

    async def _deleting(self, vm: WorkVm, work: Awaitable[bool]) -> bool:
        """Run a deletion. One of a VM on another device that fails, as with the store, may leave its row `running`,
        which no sweep takes: the pass of the placed VMs ends it (`PlacedSource.given_up`)."""
        try:
            return await work
        except InUse:
            raise  # it stays on purpose
        except Exception:
            if vm.remote_placement is not None and self.deps.placed is not None:
                self.deps.placed.given_up.add(vm.id)
            raise

    async def _delete(
        self,
        vm: WorkVm,
        *,
        reason: str,
        unless_busy: bool = False,
        retiring: bool = False,
        look: Look | None = None,
        by: str | None = None,
        keep_for: LocalSession | None = None,
        holders: set[str] | None = None,
        saved_for: Mapping[str, str | None] | None = None,
        began: str | None = None,
        ask: bool = True,
        claim: Literal["age", "disk"] | None = None,
        lost: bool = False,
    ) -> bool:
        found: set[str] = set() if holders is None else holders
        async with self._lock(vm.id):
            # the boundary may have failed while this waited for the lock
            current = None if claim and not await self._boundary_holds() else await records.get(self.deps.db, vm.id)
            if (
                current is None
                or current.state == "deleted"
                or self._newer_start(vm, began)
                or (lost and current.remote_placement != vm.remote_placement)
                or (retiring and current.state != "running")
                or (claim and (current.state != "stopped" or current.stopped_at != vm.stopped_at))
                or (saved_for is not None and (current.stopped_at != vm.stopped_at or not self._saved(current)))
            ):
                return False
            if keep_for is not None and (held := await self._held_by(current, keep_for)):
                found.update(held)
                return False
            idle = retiring and reason == "idle"
            guarded = unless_busy or idle or look is not None
            seen = look or Look(self.uses[vm.id])  # before the jobs are asked below
            if idle and unless_busy:
                seen = replace(seen, unused=True)
            if (guarded and await self._used_since(current, seen)) or (
                unless_busy and await self._in_use(current, reason, listed=current.remote_placement is not None)
            ):
                raise InUse  # it stays as it was, never marked
            # the reason goes with the state: a deletion cut off by a stop or crash keeps it (sweep, reconcile); a call
            # that begins now finds the VM not running and starts nothing in it (`ensure_running`). The mark and the
            # look at the slot are one step under the slot lock (store work only): a stopped VM whose slot another VM
            # holds is not marked (`_mark_deleting`, `_delete_parked`)
            before = await records.delete_reason(self.deps.db, vm.id)  # a live row may be held for a job by it
            marked = await self._mark_deleting(current, reason, saved_for, claim)
            if not marked:  # None: it started or its session came back meanwhile, and it stays
                return marked is False and await self._delete_parked(current, reason=reason, by=by)
            if (guarded and await self._used_since(current, seen)) or (keep_for is not None and self.calls[vm.id]):
                # a call began while the state changed: it saw the VM as it was, so the VM stays - also when a session
                # that may use it was resumed since the looks above
                await self._restore(current, before)
                if keep_for is not None:
                    found.add("call")
                    return False
                raise InUse
            if current.state == "running" and not self._beyond(current):
                ended = Ended(vm.id, vm.task_id, "deleted", reason, by, lost)
                await self._settle_runs(current, ended=ended, ask=ask and not lost)
            await self.wait_captures(vm.id)
            if not await self._remove(current, reason=reason, by=by):
                return False
        return True

    async def _restore(self, vm: WorkVm, before: str | None) -> None:
        """The VM stays after its mark `deleting` (`records.restore`), with the reason `before` its row had. While an
        end for a move is under way that holds it (`ending`), it keeps or gets the mark of that end, although the
        session that ends still seems to stay: `end_marks` passes over a row that is `deleting`. One step at a time
        with `end_marks` and with the slot pass, which takes the mark off later (`marking`)."""
        async with self.marking:
            held = vm.session_id in self.ending if vm.session_id else vm.task_id in self.ending.values()
            reason = before or "session_ended" if held else before
            await records.restore(self.deps.db, vm, reason, held=held)

    async def _used_since(self, vm: WorkVm, look: Look) -> bool:
        """Whether the VM is used again since `look`, looked at under the VM's lock before the row is marked and after:
        a call is in progress, or one began or ended since - it may have started a job and returned -, or what the VM
        was chosen for holds no more: its last use is newer than the idle time (`idle`), it is not `_unused`
        (`unused`), or, for the VM of a suspended session (`paused`), a working session may use it: that one came back,
        or another one of the task began. There the state of a session that changes right now is waited for, because its
        observer runs before the change is committed (`session_state`). A call that begins after the mark finds the VM
        not running."""
        if self.calls[vm.id] or self.uses[vm.id] != look.uses:
            return True
        if look.idle and self.deps.now() - self._last_use(vm) < timedelta(seconds=self.deps.settings.idle_seconds):
            return True
        if look.unused and not await self._unused(vm):
            return True
        return look.paused and await records.stays(self.deps.db, vm.task_id, session_id=vm.session_id, working=True)

    async def _in_use(self, vm: WorkVm, reason: str, *, listed: bool = True) -> bool:
        """Whether a deletion with `unless_busy` leaves the VM as it is (called under the VM's lock): it neither runs
        nor is stopped, a call or a job is in progress, or - the idle end of a VM on another device (`placed_source`) -
        a call used it since the pass looked, also one that ended already; `_last_use` is read after the look at the
        jobs, which takes a call to that device. The idle end goes by the jobs the list names, as `idle_pass` does for
        a VM of this device: a full list of an older helper stays full, so the VM would never end otherwise. Without
        `listed` such a list keeps the VM: one of this device that gives way (`give_way`), which the idle pass ends."""
        if vm.state not in ("running", "stopped") or self.calls[vm.id]:
            return True
        if await self._busy(vm, listed=listed and reason == "idle"):
            return True
        if reason != "idle" or vm.remote_placement is None:
            return False
        return self.deps.now() - self._last_use(vm) < timedelta(seconds=self.deps.settings.idle_seconds)

    # -- the hard lifetime of a test or CI VM (ADR-1849, `lifetime`) ---------------------------------------------------

    def _allocate(self, workvm_id: str, scope: str) -> None:
        """Remember when a VM of a test or CI scope was allocated (its life starts there, `allocated_at`)."""
        if scope in lifetime.SCOPES:
            self.allocated.setdefault(workvm_id, self.deps.monotonic())

    def allocated_at(self, workvm_id: str) -> float | None:
        """When the VM was allocated (`Deps.monotonic`); None when this process did not allocate it."""
        return self.allocated.get(workvm_id)

    def run_lifetime(self) -> lifetime.Policy | None:
        """The hub's lifetime of a test or CI VM (`Deps.run_lifetime`): None while it names none; a value in another
        form is logged and raised again as `lifetime.PolicyMissing`, so its run or check is refused visibly - never
        a bound of the device's own (ADR-1849, rule E-76)."""
        try:
            return self.deps.run_lifetime()
        except lifetime.PolicyMissing as missing:
            self.deps.log(f"runner.workvm decision_missing field={lifetime.FIELD} cause={json.dumps(str(missing))}")
            raise

    async def gone(self, workvm_id: str) -> bool:
        """Whether the VM's deletion is confirmed: its row is `deleted` (or gone). A row still `deleting` waits for
        the sweep, which repeats the deletion (`sweep`)."""
        current = await records.get(self.deps.db, workvm_id)
        return current is None or current.state == "deleted"

    async def _still_usable(self, workvm_id: str) -> bool:
        """Whether the VM's row is still one its scope uses (not `deleting` or `deleted`)."""
        current = await records.get(self.deps.db, workvm_id)
        return current is not None and current.state not in ("deleting", "deleted")

    async def _mark_deleting(  # noqa: PLR0911 - one return per case
        self,
        vm: WorkVm,
        reason: str,
        saved_for: Mapping[str, str | None] | None = None,
        claim: Literal["age", "disk"] | None = None,
    ) -> bool | None:
        """Mark the VM `deleting` (True) - one step with the look at its slot under the slot lock, store work only, so
        no start takes the slot of a stopped VM between the look and the mark. A stopped VM whose slot another VM holds
        now is not marked: `deleting` holds the slot (unique index `workvm_slot_held`), so the mark failed with a
        unique violation and every release, replacement or sweep of such a VM ended in an error, the VM kept for good
        (2026-12-16). It is remembered in `parked_deleting` instead - its resume waits meanwhile (`_resume_queued`) -
        and False returned. None: the stopped VM started meanwhile, or - with `saved_for` - a session that may use it
        came back (it may be idle, waiting for a test run or a review, without a call), or - with `claim` - it was
        stopped again, the time of its stop renewed or a call waits for its start. The guard renews it without this
        lock, so the mark itself asks for the same stop (`_mark_stopped`), nothing is awaited between that look and
        `parked_deleting`, and a round of the guard that ran during the look may have renewed it after the store read
        it. None as well when the disk is one of a placement and the guard keeps it (`_disk_goes`)."""
        async with self.slot_lock:
            if claim is None and not self._disk_goes(vm):
                self._disk_held(vm, reason)
                return None
            if vm.state == "stopped":
                held = vm.slot in await records.vm_slots(self.deps.db)  # taken only under this lock
                guard = (self.guarding, self.guard_rounds)
                current = await records.get(self.deps.db, vm.id)
                if current is None or current.state != "stopped":
                    return None
                same = current.stopped_at == vm.stopped_at
                stays = not same or self._kept_for_hub(current)
                if claim and (self._guarded(guard) or stays or self.resuming[vm.id]):
                    return None
                if saved_for is not None:
                    users = await records.suspended_users(self.deps.db, vm.task_id, session_id=vm.session_id)
                    if users != saved_for or not self._saved(current):
                        return None
                if held:
                    self.parked_deleting.add(vm.id)
                    return False
                if claim:
                    return await self._mark_stopped(vm, reason)
            if vm.placement is None:
                await records.update(self.deps.db, vm.id, state="deleting", delete_reason=reason)
            elif not await records.claim_placed(self.deps.db, vm, reason):  # its proof went since it was read
                self._disk_held(vm, reason)
                return None
            return True

    async def _mark_stopped(self, vm: WorkVm, reason: str) -> bool | None:
        """Mark the stopped VM `deleting` while its stop is still the same one (True), under the slot lock. None: it is
        not, or a condition of the deletion was lost during the mark, and the row goes back to `stopped`: a call began
        to wait for the VM (its start still waits for this lock, so it finds the row stopped), a round of the guard
        began, or the target of its placement began to ask the hub about it (`_kept_for_hub`; whatever the hub says
        then, its task waits for the VM's lock). The guard renews the time of the stop only of rows that are `stopped`,
        so it is renewed here: with the way back, and again when a round runs or ran during it."""
        guard = (self.guarding, self.guard_rounds)
        if not await records.claim_stopped(self.deps.db, vm, reason):
            return None
        stays = self._kept_for_hub(vm)
        if not (self._guarded(guard) or self.resuming[vm.id] or stays):
            return True
        seen = (self.guarding, self.guard_rounds)
        back: dict[str, Any] = {"state": "stopped", "delete_reason": None}
        if self._guarded(guard):
            back["stopped_at"] = self.deps.now()
        await records.update(self.deps.db, vm.id, expect=("deleting",), **back)
        if self._guarded(seen):
            await records.update(self.deps.db, vm.id, expect=("stopped",), stopped_at=self.deps.now())
        return None

    def _guarded(self, before: tuple[bool, int]) -> bool:
        """Whether a round of the network guard runs, or ran since `before` (`guarding` and `guard_rounds` then)."""
        return self.guarding or before != (False, self.guard_rounds)

    def _disk_goes(self, vm: WorkVm) -> bool:
        """The one guard of every deletion of a row with a placement (13-work-vm.md section 12.2d), asked before the row
        is marked (`_mark_deleting`) and again before its instance is deleted (`_remove`). Whoever deletes needs to know
        nothing of the rule: the guard is closed unless the row holds a proof, or its slot was retired. A read or a
        write that failed, and whatever is not known, leaves none, so the disk stays and the next list asks again.

        - `disk_proof`: the hub ended the placement (`records.ended`), or, of this very VM (`records.prove`), no
          `started` was sent or its instance is gone.
        - `kept_until`: the last time the hub named is over. It is empty from before `started` is sent until the hub
          names the time of a stop after it (`records.named`), so no start without an answer goes by an older one. It
          counts neither before this daemon stored the hub's `stopped` of the placement (`placed_heard`) nor while the
          target works on the placement (`placed_deciding`).
        - The row is `deleting` already: the guard let it go before, and the sweep only repeats the deletion.
        - The slot was retired (`_retired`): the disk is no longer this device's."""
        if vm.placement is None or vm.state in ("deleting", "deleted") or vm.disk_proof is not None:
            return True
        if self._retired(vm):
            return True
        if vm.placement not in self.placed_heard or vm.placement in self.placed_deciding:
            return False
        return vm.kept_until is not None and self.deps.now() >= vm.kept_until

    def _disk_held(self, vm: WorkVm, reason: str) -> None:
        self.deps.log(f"runner.workvm disk_held workvm_id={vm.id} reason={reason}")

    def _kept_for_hub(self, vm: WorkVm) -> bool:
        """Whether neither its age nor a lack of room may take the disk of the VM now: the guard keeps it
        (`_disk_goes`), or its placement is just starting for the first time. No figure of this device shortens it,
        neither its own keep time nor its room."""
        starts = vm.disk_proof == records.UNSTARTED and vm.placement in self.placed_deciding
        return starts or not self._disk_goes(vm)

    def _left_to_the_hub(self, vm: WorkVm) -> bool:
        """The VM of a placement lies in a slot this daemon cannot act as (`_beyond`), and which was not retired: its
        disk is there and only out of reach, so nothing but the hub's word marks it for deletion."""
        return vm.placement is not None and self._beyond(vm) and not self._retired(vm)

    def _expired(self, vm: WorkVm) -> bool:
        """Whether the stopped VM goes now: always (ADR-5782: no work VM is kept stopped, so the idle pass deletes one
        that still exists without a keep time), the disk of a placement once the hub no longer keeps it
        (`_kept_for_hub`)."""
        return vm.placement is None or not self._kept_for_hub(vm)

    def _kept_whole(self, vm: WorkVm) -> bool:
        """Whether the VM is stopped for the device's whole keep time (`decisions.idle.workvm_keep_stopped_s`)."""
        keep = timedelta(seconds=self.deps.settings.keep_stopped_seconds)
        return self.deps.now() - (vm.stopped_at or vm.last_used_at) >= keep

    async def _delete_parked(self, vm: WorkVm, *, reason: str, by: str | None) -> bool:
        """Delete a stopped VM whose slot another VM holds (`_mark_deleting`; called under the VM's lock), outside the
        slot lock: Lima is never asked under the device's lock. When Lima fails the row stays `stopped` as before
        (`_remove` with `kept`); the next release, replacement or idle pass tries again."""
        try:
            if not await self._remove(vm, reason=reason, by=by, kept="stopped"):
                return False
        finally:
            self.parked_deleting.discard(vm.id)
        return True

    async def wait_captures(self, workvm_id: str) -> None:
        """Wait (at most `CAPTURE_TIMEOUT`) for the memory timelines of the VM's ended jobs still being sent."""
        pending = self.captures.get(workvm_id, set())
        if pending:
            await asyncio.wait(set(pending), timeout=CAPTURE_TIMEOUT)

    def _beyond(self, vm: WorkVm | Pooled) -> bool:
        """The VM's slot is not one of the slots this daemon acts as: the runner cannot ask Lima as its account."""
        return vm.slot >= self.deps.settings.slots

    def _retired(self, vm: WorkVm | Pooled) -> bool:
        """The VM's slot was retired by `workvm install` (HOT-57, `Settings.retired`): it ended every process of that
        account before the anchor without it was loaded, and that anchor blocks the account entirely. A slot beyond
        the daemon's count for another reason (an account lookup that failed at the start, a larger reserve without a
        new install) is not retired: its VM may still run."""
        return self._beyond(vm) and vm.slot in self.deps.settings.retired

    async def _remove(self, vm: WorkVm, *, reason: str, by: str | None = None, kept: str = "deleting") -> bool:
        """Delete the instance and mark the row `deleted`; when Lima fails the row stays `kept` - `deleting` (no slot
        is given back for a VM that may still run; `sweep` tries again), or `stopped` for a stopped VM whose slot
        another VM holds (`_delete_parked`; the next release, replacement or idle pass tries
        again). A VM of a retired slot (`_retired`) is only marked: Lima can no
        longer be asked as its account. A VM of another slot beyond the count (`_beyond`) stays `kept` (its RAM and
        slot stay counted, `slot_unavailable`) until a daemon that has its slot again deletes it. A VM on another
        device ends with its placement (`placed_source`), and its call key goes with the row's deletion. A run that
        was not settled ends with the VM and keeps why (`by`: the releasing session). Every deletion is one log line
        (`runner.workvm deleted ...`), the runner's only record of it besides the row: no event names it. The disk of a
        placement here goes only when the guard lets it go by the row as it is now (`_disk_goes`); else False, and the
        row stays as it is."""
        if vm.placement is not None:
            current = await records.get(self.deps.db, vm.id)
            if current is None or not self._disk_goes(current):
                self._disk_held(vm, reason)
                return False
        if vm.remote_placement is not None:
            if self.deps.placed is None or not await self.deps.placed.end(vm, reason):
                await records.update(self.deps.db, vm.id, state=kept, delete_reason=_kept_reason(kept, reason))
                return False
        elif self._retired(vm):
            self.deps.log(f"runner.workvm slot_retired workvm_id={vm.id} slot={vm.slot}")
        elif self._beyond(vm):
            self._note_unavailable(vm)
            await records.update(self.deps.db, vm.id, state=kept, delete_reason=_kept_reason(kept, reason))
            return False
        else:
            try:
                await blocking(self.deps.lima_for(vm.slot).delete, vm.lima_name)
            except Exception as error:  # Lima's failure or any other: the sweep tries again (HOT-59)
                cause = failure(error) if isinstance(error, LimaError) else self._unexpected(error)
                self.deps.log(f"runner.workvm delete_failed workvm_id={vm.id} {cause}")
                await records.update(self.deps.db, vm.id, state=kept, delete_reason=_kept_reason(kept, reason))
                return False
            await self._end_bases(vm.slot, ended=vm.lima_name)
        await records.update(
            self.deps.db, vm.id, state="deleted", deleted_at=self.deps.now(), delete_reason=reason, remote_key=None
        )
        self.deps.log(
            f"runner.workvm deleted workvm_id={vm.id} cpus={vm.cpus} scope={vm.scope} reason={reason}"
            + (" slot_held=true" if kept == "stopped" else "")
        )
        self._wake()
        self.last_call.pop(vm.id, None)
        self.uses.pop(vm.id, None)
        self.enlarged.pop(vm.id, None)  # a replacement VM that ended before its first job
        self.silent.pop(vm.id, None)
        self.allocated.pop(vm.id, None)
        self.kept_runs.discard(vm.id)
        self.kept_checks.pop(vm.id, None)
        if vm.remote_placement is None:  # the guest link of a placed VM is its own device's
            await self._end_guest_link(vm)
        self.alerted.discard(vm.id)
        self.unavailable.discard(vm.id)
        self.volumes.forget(vm.id)
        self.resumes.unheard.pop(vm.id, None)
        self.reports.remove(vm.id)
        self.nothing_unsaved.discard(vm.id)
        self.came_up.discard(vm.id)
        self.began.pop(vm.id, None)
        self.baselines.pop(vm.id, None)
        self.ci_checks.pop(vm.id, None)
        self.placed_jobs.discard(vm.id)
        self.placed_browsers.discard(vm.id)
        for job_id in [job_id for job_id, run in self.runs.items() if run.workvm_id == vm.id]:
            # not settled (a VM not running, or beyond the slots): it ends with the VM all the same
            self._end(job_id, Ended(vm.id, vm.task_id, "deleted", reason, by))
            del self.runs[job_id]
        return True

    def _note_unavailable(self, vm: WorkVm) -> None:
        """Log that the VM's slot is out of this daemon's reach (`_beyond`), once per VM and not on every sweep."""
        if vm.id not in self.unavailable:
            self.unavailable.add(vm.id)
            self.deps.log(f"runner.workvm slot_unavailable workvm_id={vm.id} slot={vm.slot}")

    def _base_lock(self, slot: int) -> asyncio.Lock:
        return self.base_locks.setdefault(slot, asyncio.Lock())

    async def _clear_templates(self, slot: int) -> None:
        async with self._base_lock(slot):
            await self.deps.clear_templates(slot)

    async def _end_bases(self, slot: int, *, ended: str | None = None) -> None:
        """Delete the clone bases of a slot without a VM, so an ended VM leaves nothing in its slot's Lima home: a
        device keeps the exported disk of the work image once and no copy of it per slot.

        A base stays while a row or pool entry other than `ended` (the VM being deleted) names the slot: its disk figure
        deducts what it shares with the base (`service.disk_measured_of`). A start inserts its row or entry before it
        clones and clones under the same lock, so its base is never deleted between the two. Best effort: a failure is
        logged (`base_delete_failed`) and the sweep tries again (`_delete_orphans`); in self mode no slot has a base."""
        async with self._base_lock(slot):
            held = {vm.lima_name for vm in await records.live(self.deps.db) if vm.slot == slot}
            held |= {entry.lima_name for entry in await records.pool(self.deps.db) if entry.slot == slot}
            if held - {ended}:
                return
            lima = self.deps.lima_for(slot)
            instances, _ = await self._instances(slot, lima)
            for instance in instances or ():
                if instance.name.startswith(lima.prefix + image.BASE_PREFIX):
                    await self._delete_orphan("end_bases", slot, lima, instance.name, kind="base")

    # -- jobs --------------------------------------------------------------------------------------------------

    def _started(self, vm: WorkVm, session: LocalSession, job_id: str, command: str) -> Run:
        run = Run(
            identity=Identity(session.org_id, session.wg_id, session.task_id, session.id),
            workvm_id=vm.id,
            command=command,
            started_at=self.deps.now(),
        )
        self.runs[job_id] = run
        return run

    def job_sessions(self) -> set[str]:
        """The sessions with a job of this daemon still running in one of their work VMs (`runs`: from a job's start
        until it is seen ended); the device of a child on another device reports it (ADR-631 section 5,
        `subagents.remote`). A job from before a restart of the daemon is not in `runs`: `older_job`."""
        return {run.identity.session_id for run in self.runs.values()}

    async def older_vms(self) -> bool:
        """Whether a VM may still run a job from before this daemon. The list is taken once, of every running VM of this
        device's sessions wherever it runs: a VM made or started later runs only jobs of this daemon. Every
        `OLDER_AGAIN_SECONDS` those that run no more leave it, also the ones nobody asks (`older_job`)."""
        if self.older is None or (self.older and time.monotonic() - self.older_looked >= OLDER_AGAIN_SECONDS):
            self.older_looked = time.monotonic()
            found = await records.every(self.deps.db, "running", "stopping")
            if self.older is None:
                self.older = {vm.id: Older(vm) for vm in found if vm.scope in ("task", "session")}
            else:
                left = {vm.id for vm in found}
                self.older = {key: one for key, one in self.older.items() if key in left or one.question is not None}
        return bool(self.older)

    async def stop_older(self) -> None:
        """End the questions of `older_job` under way: whoever asks for them ends (`subagents.remote`)."""
        pending = []
        for one in (self.older or {}).values():
            if one.question is not None:
                one.question.cancel()
                pending.append(one.question)
                one.question = None
        await asyncio.gather(*pending, return_exceptions=True)

    def older_job(self, task_id: str, session_ids: Collection[str]) -> bool | None:
        """Whether a job from before this daemon runs in a session VM of one of the sessions or in the VM of their task
        (after `older_vms`); None: not known yet. A VM's job list names no session, so a job in the task VM counts for
        each of them. The VMs are asked beside the caller, never waited for, and again every `OLDER_AGAIN_SECONDS` until
        one says that no such job runs: from then on it runs only jobs of this daemon. An unreadable answer counts as a
        running job."""
        answers: list[bool | None] = []
        for one in list((self.older or {}).values()):
            theirs = one.vm.session_id in session_ids if one.vm.scope == "session" else one.vm.task_id == task_id
            if not theirs:
                continue
            if one.question is None and time.monotonic() - one.asked >= OLDER_AGAIN_SECONDS:
                one.asked = time.monotonic()
                one.question = asyncio.create_task(self._ask_older(one))
            answers.append(one.runs)
        return True if True in answers else None if None in answers else False

    async def _ask_older(self, one: Older) -> None:
        """One question of `older_job`: the VM leaves `older` once it runs no job this daemon does not know."""
        try:
            vm = await records.get(self.deps.db, one.vm.id)
            if vm is None or vm.state not in ("running", "stopping"):
                one.runs = False  # its jobs ended with it, or it starts and has none yet
            else:
                one.runs = await self._runs_unknown(vm)
        except Exception as error:  # unreadable, or the store failed: nothing is called ended on a guess
            if one.runs is None:  # said once per VM, not with every question
                self.deps.log(f"runner.workvm older_jobs_unknown workvm_id={one.vm.id} {describe(error)}")
            one.runs = True
        finally:
            one.question = None
        if one.runs is False and self.older is not None:
            self.older.pop(one.vm.id, None)

    async def _runs_unknown(self, vm: WorkVm) -> bool:
        """Whether a job this daemon does not know runs in the VM; a list that may leave one out (`_leaves_out`) counts
        as such a job."""
        found = await self._jobs(vm)
        if any(job["state"] == "running" and job["job_id"] not in self.runs for job in found):
            return True
        return await self._leaves_out(vm, found)

    async def _leaves_out(self, vm: WorkVm, found: Sequence[Mapping[str, Any]]) -> bool:
        """Whether the job list `found` of the VM may leave a running job out: it is full of running jobs, or full at
        all from a helper before `jobs.LIST_HELPER`."""
        if len(found) < jobs.LISTED:
            return False
        if all(job["state"] == "running" for job in found):
            return True
        answer = await self.deps.shell_for(vm)(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        version = jobs.helper_version(answer)
        return version is None or version < jobs.LIST_HELPER

    def _record(self, job_id: str, view: JobView, *, state: str | None = None, silent: bool = False) -> None:
        """Take a known job that ended out of `runs` and send its memory timeline. Nothing of the job is written as an
        event: work VMs are not logged (ADR-3022); its output stays in its VM while that VM lives (`workvm_output`).
        `silent`: the VM did not answer for the job just now (its timeline is not asked for)."""
        if (state or view.state) == "running":
            return
        run = self.runs.pop(job_id, None)
        if run is not None:
            self._remember(run, job_id, silent=silent)

    def _remember(self, run: Run, job_id: str, *, silent: bool = False) -> None:
        """Send the memory timeline of the ended job to the hub in the background (JOB-TIMELINE, `jobmemory`); the
        teardown of its VM waits for it (`wait_captures`). A VM whose alarm is raised, or that just did not answer
        for this job (`silent`), is not asked (HOT-45: its teardown does not wait for calls that time out); the job
        then has no timeline, and the log line says why."""
        if self.deps.report_memory is None:
            return
        if silent or run.workvm_id in self.alerted:
            self.deps.log(f"runner.workvm job_memory_missing job_id={job_id} reason=unresponsive")
            return
        task = jobs.outliving(self._remembered(run, job_id))
        self.captures.setdefault(run.workvm_id, set()).add(task)
        task.add_done_callback(lambda done: self.captures.get(run.workvm_id, set()).discard(done))

    async def _remembered(self, run: Run, job_id: str) -> None:
        vm = await records.get(self.deps.db, run.workvm_id)
        if vm is None:
            return
        await jobmemory.remember(
            self.deps.shell_for(vm),
            self.deps.report_memory,
            self.deps.log,
            job_id=job_id,
            run_id=None,
            workvm_id=vm.id,
            session_id=run.identity.session_id,
            started_at=run.started_at,
            ended_at=self.deps.now(),
            with_disk=self.deps.reports_job_disk(),
        )

    async def _settle_runs(self, vm: WorkVm, *, ended: Ended | None, ask: bool = True) -> None:
        """Look which of the runner's open jobs of the VM ended (`_record`); at teardown (`ended`: why the VM goes) a
        still running job is `lost` and keeps why (`lost_jobs`, `_end`); `ended` None only takes the jobs that finished.
        A VM whose alarm is raised is not asked (HOT-45: its teardown does not wait for calls that time out), nor one
        that runs no more (`ask` False, `_cut`), and one that did not answer for a job is not asked again for that
        job's timeline. Of a job a VM on another device gave no word on nobody says that it did not finish
        (`Ended.lost`): it may have ended before that device's runner restarted, for example."""
        for job_id in [job_id for job_id, run in self.runs.items() if run.workvm_id == vm.id]:
            silent = False
            try:
                if vm.id in self.alerted or not ask:
                    raise WorkVmError("workvm_unresponsive")
                view = await self._wait(vm, {"job_id": job_id, "wait_seconds": 0, "limit": RUN_OUTPUT_LIMIT})
            except WorkVmError:
                if job_id not in self.runs:
                    continue  # it never started (`_wait`), or a call beside this look took it out
                view = JobView(job_id, "", "running", None, "", 0, 0, 0)
                silent = True
            if view.state == "running" and ended is not None:
                unheard = silent and ask and vm.remote_placement is not None
                self._end(job_id, replace(ended, lost=True) if unheard else ended)
                self._record(job_id, view, state="lost", silent=silent)
            else:
                self._record(job_id, view)

    def _end(self, job_id: str, ended: Ended) -> None:
        """Keep why the job ended with its VM (`lost_jobs`, at most `ENDED_JOBS_KEPT`) and log it: `runner.workvm
        job_lost job_id= workvm_id= action= reason= [by=]`. Of a job that may never have started nobody says that it
        was still running (`Ended.lost`)."""
        run = self.runs.get(job_id)
        if run is not None and run.unsure_until is not None:
            ended = replace(ended, lost=True)
        self.lost_jobs[job_id] = ended
        while len(self.lost_jobs) > ENDED_JOBS_KEPT:
            del self.lost_jobs[next(iter(self.lost_jobs))]
        by = "" if ended.by is None else f" by={ended.by}"
        self.deps.log(
            f"runner.workvm job_lost job_id={job_id} workvm_id={ended.workvm_id} action={ended.action}"
            f" reason={ended.reason}{by}"
        )

    # -- lifecycle ---------------------------------------------------------------------------------------------

    def _lock(self, workvm_id: str) -> asyncio.Lock:
        return self.locks.setdefault(workvm_id, asyncio.Lock())

    async def ensure_running(self, vm: WorkVm) -> WorkVm:
        """The VM when it is running; a VM that is starting, being deleted or gone cannot be used."""
        current = await records.get(self.deps.db, vm.id)
        if current is None or current.state == "deleted":
            self.uses.pop(vm.id, None)  # a use that began after its VM went (`_use_begins`)
        if current is None or current.state != "running":
            raise WorkVmError("workvm_gone")
        return current

    async def _settled(self, vm: WorkVm | None) -> WorkVm | None:
        """The VM a request or call found, once more when it is left `stopping` because its end was not confirmed (after
        a start that failed, `_back_to_stopped`, by the guard, `_cut`, or by the slot pass, `_settle_not_running`) or
        because its stop was cancelled while it still ran (`stop`): its end is asked for again now, so the session need
        not wait for the slot pass, and confirmed it is `stopped` and starts as any stopped one. None: deleted
        meanwhile. While its end fails it may still run: `workvm_unavailable`, the VM and its files stay. A stop in
        progress holds the VM's lock until its row is settled: such a VM is returned as it is."""
        if vm is None or vm.state != "stopping":
            return vm
        lock = self._lock(vm.id)
        if vm.stopped_at is None and lock.locked():
            return vm
        if vm.remote_placement is not None:
            async with lock:
                current = await records.get(self.deps.db, vm.id)
                if current is not None and current.state == "stopping":
                    await self.keep_placed(current, reason="failed")
                    current = await records.get(self.deps.db, vm.id)
            if current is not None and current.state == "stopping":
                # an older failure of its start (`_resume_within`) says no more than this one, and may be over by then
                self.resumes.unheard.pop(vm.id, None)
                self.reports.soon()
                raise OperationFailed("workvm_unavailable", retryable=True, retry_after=ASK_AGAIN_S, message=NOT_THERE)
            return None if current is None or current.state == "deleted" else current
        async with lock:
            current = await records.get(self.deps.db, vm.id)
            if current is not None and current.state == "stopping":
                if not await self._halted(vm, flush=True):
                    message = NO_VOLUME if await self.volume_away() else NOT_ENDED
                    raise OperationFailed("workvm_unavailable", message=message)
                ended = Ended(vm.id, vm.task_id, "stopped", "instance_not_running")
                await self._settle_runs(current, ended=ended, ask=False)
                stopped_at = current.stopped_at or self.deps.now()
                await records.update(self.deps.db, vm.id, expect=("stopping",), state="stopped", stopped_at=stopped_at)
                current = await records.get(self.deps.db, vm.id)  # also when the slot pass settled it meanwhile
        self._wake()
        return None if current is None or current.state == "deleted" else current

    async def pause(self, session: LocalSession, *, reason: str, when_idle: bool = False) -> list[str]:
        """End the VMs a paused session works in (ADR-080 section 4): its own session VM, and the task VM when no
        other session of the task is active - with `when_idle` (the observer of a suspended session, in the background)
        only a VM in which no job and no call runs, while no working session may use it, looked at again under the VM's
        lock (`Look`). They are deleted at once (`retire`, ADR-5782), and what was not brought back from them goes with
        them; the next call or request of the session gets a new VM. A VM that does not run now, or that stays, is left
        to the idle pass. Returns the IDs of the ended."""
        found: list[WorkVm] = []
        own = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=session.id)
        if own is not None:
            found.append(own)
        task_vm = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=None)
        if (
            task_vm is not None
            and await records.active_sessions(self.deps.db, session.task_id, except_id=session.id) == 0
        ):
            found.append(task_vm)
        ended: list[str] = []
        for vm in found:
            look = Look(self.uses[vm.id], paused=True) if when_idle else None  # before the jobs are asked
            if when_idle and await self._busy(vm):
                continue
            if await self.retire(vm, reason=reason, unless_busy=when_idle, look=look):
                ended.append(vm.id)
        return ended

    async def _busy(self, vm: WorkVm, *, listed: bool = False) -> bool:
        """A job runs in the running VM. An unreadable answer and a job list that may leave a running job out
        (`_leaves_out`) count as busy: nothing is stopped on a guess. With `listed` only a job the list names counts,
        for an end after the idle time (`_in_use`)."""
        if vm.state != "running":
            return False
        try:
            found = await self._jobs(vm)
            if any(job["state"] == "running" for job in found):
                return True
            return not listed and await self._leaves_out(vm, found)
        except WorkVmError:
            return True

    async def give_way(self, need_mib: int, *, pool: bool = True) -> int:
        """Idle work VMs give way (05-runner.md section 3.8): give back up to `need_mib` of RAM to a workgroup VM that
        needs it - ready pool entries, then the idle task and session VMs, least recently used first: deleted, reason
        `idle` (`retire`), and the next call gets a new VM. Idle means no job and no call in progress
        and, besides, either no use for `decisions.idle.workvm_s` or no working session that may use it (`_unused`: a
        session between two tool calls keeps its services, containers and background processes, HOT-32). Running work
        is never ended: `retire(..., unless_busy=True)` checks the calls and jobs again under the VM's lock and backs
        off. Run and browser VMs belong to their owner. Returns the MiB given back. Without `pool` the pool entries
        stay (a work VM request settles them itself, `_drop_one_pooled`); they also stay while the volume of the slot
        homes is away (`volume_away`, HOT-25: the deletion of an entry counts as done then while its disk stays)."""
        released = 0
        for entry in await records.pool(self.deps.db) if pool and not await self.volume_away() else []:
            if released < need_mib and entry.state == "ready":
                await self._drop(entry)
                released += entry.memory_mib
        for vm in await self.idle():
            if released >= need_mib:
                break
            if await self.retire(vm, reason="idle", unless_busy=True):
                released += vm.memory_mib
        if released:
            self.deps.log(f"runner.workvm gave_way need_mib={need_mib} released_mib={released}")
        return released

    async def idle(self, *, jobs: bool = True) -> list[WorkVm]:
        """The running task and session VMs that give way on demand (`give_way`), least recently used first: no call
        in progress, `_unused` and - with `jobs` - no job running (asked in the guest). Run and browser VMs belong to
        their owner. Without `jobs` (no guest call) they count as yielding in the device's capacity
        (`workvm.capacity.usage`, ADR-059 addendum 4); `retire(..., unless_busy=True)` still spares a VM whose job
        runs."""
        found: list[tuple[datetime, str, WorkVm]] = []
        for vm in await records.live(self.deps.db, "running"):
            if self._owned(vm) or self.calls[vm.id] or not await self._unused(vm):
                continue
            if not jobs or not await self._busy(vm):
                found.append((self._last_use(vm), vm.id, vm))
        return [vm for _last, _id, vm in sorted(found)]

    def _owned(self, vm: WorkVm) -> bool:
        """The VM belongs to an owner that ends it: a scope of `OWNED_SCOPES`, or a placed browser's
        (`placed_browsers`)."""
        return vm.scope in OWNED_SCOPES or vm.id in self.placed_browsers

    def _last_use(self, vm: WorkVm) -> datetime:
        return max(vm.last_used_at, self.last_call.get(vm.id, vm.last_used_at))

    async def _unused(self, vm: WorkVm) -> bool:
        """No use for `decisions.idle.workvm_s`, or no working session (not final, not suspended) that may use the VM:
        its own session for a session VM, any session of the task for a task VM. A placed VM (`PLACED_SCOPE`) is unused
        by the time alone, because whether its session works is not known here, and never while a long-lived process of
        its session lives (`placed_processes`), however long ago the last use was noted."""
        if self.placed_processes[vm.id]:
            return False
        if self.deps.now() - self._last_use(vm) >= timedelta(seconds=self.deps.settings.idle_seconds):
            return True
        if vm.scope == PLACED_SCOPE:
            return False
        return await records.working_sessions(self.deps.db, vm.task_id, session_id=vm.session_id) == 0

    async def retire(self, vm: WorkVm, *, reason: str, unless_busy: bool = False, look: Look | None = None) -> bool:
        """End a running VM that is not needed now: it is deleted with `reason`, never kept stopped with its disk
        (ADR-5782), and what it holds goes with it; a VM on another device ends with its placement. False when it does
        not run or stays, all of it looked at under the VM's lock (`delete`, `retiring`), as `stop` does: an end for
        `idle` leaves a VM with a call in progress, with `unless_busy` every end leaves one with a call or a job in
        progress, and an end for `idle` with `unless_busy` also leaves one that is no longer `_unused`. With `look`
        every end leaves one that was used since the caller looked (`_used_since`). The VM of a placement here is
        stopped instead (`stop`): its disk goes on the hub's word only."""
        if vm.placement is not None:
            return await self.stop(vm, reason=reason, unless_busy=unless_busy)
        try:
            return await self.delete(vm, reason=reason, unless_busy=unless_busy, retiring=True, look=look)
        except InUse:
            return False

    async def stop(self, vm: WorkVm, *, reason: str, unless_busy: bool = False) -> bool:
        """`limactl stop` a running VM (its jobs end and are recorded `lost`); False when it does not run. A stop for
        `idle` backs off while a call is in progress (a call counts before it reads the VM's state, `call`), with
        `unless_busy` also while a job runs or the VM is no longer `_unused` (a working session used it since the look
        of `give_way`) - checked under the VM's lock, so nothing started in between is ended. A placed VM is looked at
        for a new use at every stop for `idle`: a long-lived process of its session leaves no call in progress and
        stands in no job list (`placed_processes`). Before the stop, once no
        call can begin in it, a task or session VM is looked through for unsaved work (`_unsaved`): only one without
        any is given back while its session is suspended (`give_back_pass`). When Lima fails to stop it, a VM that may
        hold unsaved work is ended by force (`_halted`) and stays stopped with its disk; one that still runs then is
        `running` again and the next stop tries again. Only a VM with nothing unsaved, or one of `OWNED_SCOPES`, is
        deleted (`failed`); one the boundary guard ended during its stop stays with its disk all the same. A placed VM
        whose resume was not handed over keeps the time of its stop before that (`placed_resumes`). A VM on another
        device is stopped by the hub and keeps its disk there (`_stop_placed`)."""
        if vm.remote_placement is not None:
            return await self._stop_placed(vm, reason=reason)
        async with self._lock(vm.id):
            current = await records.get(self.deps.db, vm.id)
            if current is None or current.state != "running":
                return False
            if reason == "idle" and (
                self.calls[vm.id]
                or ((unless_busy or current.scope == PLACED_SCOPE) and not await self._unused(current))
                or (unless_busy and await self._busy(current))
            ):
                return False
            await records.update(self.deps.db, vm.id, state="stopping")
            if reason == "idle" and self.calls[vm.id]:
                # a call began while the state changed: it saw `running`, so the VM stays
                await records.update(self.deps.db, vm.id, state="running")
                return False
            open_runs = {job_id: run for job_id, run in self.runs.items() if run.workvm_id == vm.id}
            await self._settle_runs(current, ended=Ended(vm.id, vm.task_id, "stopped", reason))
            await self.wait_captures(vm.id)
            asked = ask(vm.lima_name)
            kept_for = "owned" if current.scope in OWNED_SCOPES | {PLACED_SCOPE} else await self._unsaved(current)
            try:
                # under the lock to its end: a cancelled caller leaves no stop behind that meets a later start
                await settled(self.deps.lima_for(vm.slot).stop, vm.lima_name)
            except LimaError as error:
                self.deps.log(f"runner.workvm stop_failed workvm_id={vm.id} {failure(error)}")
                # ended by the boundary guard meanwhile: that is no failure of the VM
                cause = kept_for or ("boundary" if asked.over() else None)
                if not await self._forced(current, cause, open_runs):
                    return False
            stopped_at = current.stopped_at or self.deps.now()
            stopped = await records.update(self.deps.db, vm.id, state="stopped", stopped_at=stopped_at)
            assert stopped is not None
            if kept_for is None:
                self.nothing_unsaved.add(vm.id)
        self._wake()
        self.deps.log(f"runner.workvm stopped workvm_id={vm.id} reason={reason} unsaved={kept_for or 'none'}")
        return True

    async def _forced(self, vm: WorkVm, kept_for: str | None, open_runs: Mapping[str, Run]) -> bool:
        """Lima failed to stop the VM (`stop`, under the VM's lock): True when it was ended by force and stays with its
        disk. False when it was deleted, because nothing in it was unsaved or it is one of `OWNED_SCOPES`, or when it
        still runs: then its row is `running` again, and its jobs of `open_runs` that counted as lost go on."""
        if kept_for is None or vm.scope in OWNED_SCOPES:
            await self._remove(vm, reason="failed")
            return False
        if await self._halted(vm):
            return True
        for job_id, run in open_runs.items():
            if self.lost_jobs.pop(job_id, None) is not None:
                self.runs[job_id] = run
        await records.update(self.deps.db, vm.id, expect=("stopping",), state="running")
        return False

    async def _halted(self, vm: WorkVm, *, flush: bool = False) -> bool:
        """End the VM's processes at once (`limactl stop -f`); its disk stays. `flush`: it may have run until now, so it
        writes its page cache first, for at most `FLUSH_SECONDS` (`_flush`). True when it runs no more: also when
        Lima refused and its listing names the instance `Stopped` (it had ended before). Nothing else confirms the end:
        one listed `Broken` may still have a process, and one it does not list at all may be out of sight only (the
        volume of the slot homes went away). The caller holds the VM's lock, and a cancelled one leaves only once the
        call ended (`settled`), so it never meets a later start."""
        lima = self.deps.lima_for(vm.slot)
        if flush:
            await self._flush(vm)
        try:
            await settled(lima.halt, vm.lima_name)
        except LimaError as error:
            self.deps.log(f"runner.workvm halt_failed workvm_id={vm.id} {failure(error)}")
            instances, _ = await self._instances(vm.slot, lima)
            return any(item.name == vm.lima_name and item.status == STOPPED for item in instances or ())
        return True

    async def _stop_placed(self, vm: WorkVm, *, reason: str) -> bool:
        """The stop of a VM on another device (`stop`), which follows the hub's word that its target stopped it
        (`PlacedSource._follow_stop`); one that is not needed ends with its placement instead (`retire`). It stops and
        its target keeps the disk (`keep_placed`), or it ends when no disk is kept; False when it does not run or the
        hub gave no word yet (its row stays `stopping`, and the pass tells the hub again). A VM of `OWNED_SCOPES` ends
        with the reason of the stop."""
        if vm.scope in OWNED_SCOPES or self.deps.placed is None:
            try:
                return await self.delete(vm, reason=reason, retiring=True)
            except InUse:
                return False
        async with self._lock(vm.id):
            current = await records.get(self.deps.db, vm.id)
            if current is None or current.state != "running":
                return False
            await records.update(self.deps.db, vm.id, state="stopping")
            await self._settle_runs(current, ended=Ended(vm.id, vm.task_id, "stopped", reason))
            await self.wait_captures(vm.id)
            return await self.keep_placed(current, reason=reason)

    async def keep_placed(self, vm: WorkVm, *, reason: str) -> bool:
        """Under the VM's lock: the hub stops the VM on its device and keeps the disk there (`placed_source`), and the
        row says so; where no disk is kept the VM ends. False while the hub gives no word: the row stays `stopping`, and
        the pass of the placed VMs or the next call tells the hub again. The time of the first stop stays. A job a
        stop that was cut off left open is `lost` once the VM is stopped (`_settle_runs`), as for a VM of this
        device."""
        assert self.deps.placed is not None
        kept = await self.deps.placed.stop(vm, reason)
        if kept is None:
            await records.update(self.deps.db, vm.id, state="stopping")
            return False
        if kept != "stopped":
            return await self._remove(vm, reason=kept)
        await self._settle_runs(vm, ended=Ended(vm.id, vm.task_id, "stopped", reason), ask=False)
        stopped_at = vm.stopped_at or self.deps.now()
        await records.update(self.deps.db, vm.id, state="stopped", stopped_at=stopped_at)
        self.deps.log(f"runner.workvm stopped workvm_id={vm.id} reason={reason} placed=1")
        return True

    async def _resume_placed(self, vm: WorkVm) -> WorkVm | None:
        """`_resume` of a VM on another device: it starts there from its disk (`placed_source.resume`). None once its
        disk is gone, so the caller gets a new VM as after a kept time here; while its device is away, has no room or
        did not start it, `workvm_unavailable` with `NOT_THERE`, the VM stopped with its disk. With `STILL_ENDING`
        while the hub has not taken the end of a VM whose disk is gone. The row is `starting` meanwhile and goes back
        on every other way out, also of a caller cancelled while the row is written."""
        placed = self.deps.placed
        assert placed is not None  # `_settled` or the pass of `placed` wrote the row `stopped`
        with self._resuming(vm.id):
            async with self._lock(vm.id):
                current = await records.get(self.deps.db, vm.id)
                if current is None or current.state != "stopped":
                    return None if current is None or current.state == "deleted" else current
                try:
                    await records.update(self.deps.db, vm.id, state="starting")
                    cause = await placed.resume(self, current)
                    if cause is None:
                        running = await records.update(
                            self.deps.db, vm.id, state="running", stopped_at=None, last_used_at=self.deps.now()
                        )
                        self.deps.log(f"runner.workvm resumed workvm_id={vm.id} placed=1")
                        return running
                except BaseException:
                    await _to_the_end(self.keep_placed(current, reason="failed"))
                    raise
                self.deps.log(f"runner.workvm resume_kept workvm_id={vm.id} cause={cause}")
                await _to_the_end(self.keep_placed(current, reason="failed"))
            left = await records.get(self.deps.db, vm.id)
            if left is None or left.state == "deleted":
                return None
            message = STILL_ENDING if left.state == "deleting" else NOT_THERE
            raise OperationFailed("workvm_unavailable", retryable=True, retry_after=ASK_AGAIN_S, message=message)

    async def _unsaved(self, vm: WorkVm) -> str | None:
        """Why the running VM may hold work its session's workspace lacks (`unsaved`), None when it holds none; called
        under the VM's lock while no call can begin in it. Whatever cannot be read counts as unsaved, and no failure
        here holds up the stop, nor do the looks for longer than `unsaved.LOOK_SECONDS`: a VM that does not answer or
        whose task volume is not open is not asked."""
        if self.calls[vm.id]:  # begun before the stop: it may still write
            return unsaved.IN_USE
        if vm.id in self.silent or vm.id not in self.volumes.opened:
            return unsaved.UNREADABLE
        try:
            async with asyncio.timeout(unsaved.LOOK_SECONDS):
                cause = await self._look_through(vm)
        except Exception as error:
            self.deps.log(f"runner.workvm unsaved_unreadable workvm_id={vm.id} {describe(error)}")
            return unsaved.UNREADABLE
        return unsaved.IN_USE if self.calls[vm.id] else cause

    async def _look_through(self, vm: WorkVm) -> str | None:
        """The looks of `_unsaved`, in the order of `unsaved`: once nothing runs any more, nothing is written after
        them."""
        shell = self.deps.shell_for(vm)
        first = await shell(unsaved.first_argv(), stdin=None, timeout=unsaved.FIND_TIMEOUT, limit=4096)
        if first.returncode != 0:
            return unsaved.UNREADABLE
        if (cause := unsaved.cause_of(first.stdout)) is not None:
            return cause
        outside = await shell(unsaved.outside_argv(), stdin=None, timeout=unsaved.FIND_TIMEOUT, limit=4096)
        if outside.returncode != 0:
            return unsaved.UNREADABLE
        if outside.stdout:
            return unsaved.OUTSIDE
        async with bulkio.scratch_dir(self.deps.scratch, _task_of(vm.task_id)) as scratch:
            packed = Path(scratch) / "vm.tar"
            result = await shell(
                ["sudo", "-n", jobs.HELPER, "pack", "."],
                stdin=None,
                timeout=unsaved.PACK_TIMEOUT,
                limit=SYNC_LIMIT,
                out=packed,
            )
            if result.returncode != 0 or result.truncated:
                return unsaved.UNREADABLE
            pack = await bulkio.run(sync.read_pack, packed)
        return await self._look_at_workspace(vm, pack)

    async def _look_at_workspace(self, vm: WorkVm, pack: sync.Packed) -> str | None:
        saved = await self._held_files(vm)
        if saved is None:
            return unsaved.UNKNOWN
        if (cause := await bulkio.run(unsaved.in_workspace, pack, saved)) is not None:
            return cause
        left = await bulkio.run(unsaved.left_to_compare, pack, saved)
        if left is None:
            return unsaved.LEFT_OUT
        if left:
            shell = self.deps.shell_for(vm)
            listing = await shell(
                unsaved.left_argv(left), stdin=None, timeout=unsaved.PACK_TIMEOUT, limit=unsaved.LEFT_LIMIT
            )
            if listing.returncode != 0 or listing.truncated:
                return unsaved.UNREADABLE
            if not await bulkio.run(unsaved.left_as_mirrored, listing.stdout, saved):
                return unsaved.LEFT_OUT
        return None

    async def _held_files(self, vm: WorkVm) -> dict[str, str] | None:
        """The files the workspaces hold of the VM's `/workspace` (`unsaved.Baseline`): none for a VM no session ever
        mirrored into. None when it is not known - only a part was mirrored last, or the runner restarted since:
        a file deleted in the VM would go unseen."""
        baseline = self.baselines.get(vm.id)
        if baseline is None:
            return None if await records.mirrored(self.deps.db, vm.id) else {}
        manifest = await records.mirror(self.deps.db, vm.id, baseline.pushed_by, ".")
        return None if manifest is None else baseline.saved(manifest)

    def _saved(self, vm: WorkVm) -> bool:
        """The VM is stopped with nothing unsaved (`nothing_unsaved`), and no call or start of it is in flight."""
        return (
            vm.state == "stopped"
            and vm.id in self.nothing_unsaved
            and not self.calls[vm.id]
            and not self._start_in_flight(vm)
        )

    async def _resume(self, vm: WorkVm, session_id: str | None = None, *, wait: bool = True) -> WorkVm | None:
        """Start a stopped VM again with its disk (what the session installed is still there) through the queue: in
        its own slot - the one whose Lima home holds its disk - once that slot is free and its RAM fits (a ready pool
        entry in that slot gives it back). The VM that is not stopped any more when its turn comes is returned as it
        is (None: deleted meanwhile). A VM that does not start is deleted (`failed`) and None returned (the caller gets
        a new VM) only when its instance is gone or it held nothing unsaved (`nothing_unsaved`). Else it stays stopped
        with its disk: `upstream_error` is raised for a transient reason of a busy device (`_start_stopped`, HOT-42),
        `workvm_unavailable` while the volume of the slot homes is away or an absent instance is not confirmed gone
        (`_resume_held`: `NO_VOLUME`, else `NOT_RESUMED`) and with `START_KEPT` for any other failure. It does not
        start while the network boundary does not hold (`_boundary_back`). Raises `timeout` (retryable) when the slot
        has no room: with a hub at once after one physical check on its device (WORK-START, 13-work-vm.md section 2),
        without a hub when the slot did not become free within `decisions.queue.workvm_s`; the VM stays stopped with its
        disk. Before the queue it waits for the volume of the slot homes as a new start does (`_volume_back`; `wait`
        False inside a tool call): `workvm_unavailable` with `NO_VOLUME` while it stays away, the VM stopped with its
        disk. The resume is a start in flight of the VM (`_resuming`, `_held_by`) until it returns - also after it left
        the queue -, and a call counts itself in `calls` right after, without a wait between (`_call`)."""
        self.volumes.closed(vm.id)  # a start leaves the task volume closed (`volume_ready`)
        self.reports.soon()
        if vm.remote_placement is not None:
            return await self._resume_placed(vm)
        with self._resuming(vm.id):
            await self._volume_back(wait=wait)
            await self._boundary_back()
            # the mark goes only once the VM runs (`_start_stopped`): a start that failed wrote nothing of a session
            return await self._resume_queued(vm, session_id, saved=vm.id in self.nothing_unsaved)

    async def _resume_queued(self, vm: WorkVm, session_id: str | None = None, *, saved: bool = False) -> WorkVm | None:
        """The resume of `_resume`: its turn in the queue (its waiter names the session the resume is for), then the
        start in its slot. Once `attempt` set the row to `starting` (`mine`), any exception that leaves before
        `_start_stopped` takes the VM's lock - a caller cancelled during `admission.started` or the queue's
        `records.wait_remove`, or an error there - puts the row back to `stopped`, shielded (`_stopped_again`), so the
        slot pass finds no row left `starting` to delete with its disk; `_start_stopped` does so itself for a cancel
        while it waits for the lock."""
        mine = False  # whether this request set the row to `starting`
        waiter = Waiter(
            secrets.token_hex(8),
            slot=vm.slot,
            workvm_id=vm.id,
            task_id=_task_of(vm.task_id),
            session_id=session_id,
            cpus=vm.cpus,
            place=("vm", vm.id),
            org_id=vm.org_id,
        )

        async def attempt() -> WorkVm | None:
            nonlocal mine
            while True:
                async with self.slot_lock:
                    enough, free = await self._fits(vm.memory_mib, waiter.admit)
                    refused = self.deps.admission.refusals.get(WORK)  # of this look: every look holds the lock
                    # its own slot, and that slot's SSH port free: right after `_drop_pooled_in` or `_free_a_slot` the
                    # instance that went may still hold it (`_free_slot`, #1220)
                    # and not being deleted while its slot is held (`_mark_deleting`): it waits until that ended
                    fits = (
                        enough
                        and vm.id not in self.parked_deleting
                        and vm.slot not in await records.used_slots(self.deps.db)
                        and self._slot_port_free(vm.slot)
                    )
                    # one conditional update: `starting` when it fits, else unchanged; no row: it is not stopped now
                    current = await records.update(
                        self.deps.db, vm.id, expect=("stopped",), state="starting" if fits else "stopped"
                    )
                    if current is None:
                        raise _Gone
                    if fits:
                        mine = True  # from here on an exit before `_start_stopped` puts the row back
                        self.began[vm.id] = waiter.ticket
                        # it boots: the next one sees its cores taken and its memory settling
                        await self.deps.admission.started(
                            waiter.kind, memory_mib=vm_footprint_mib(vm.memory_mib), key=vm.id
                        )
                        return current
                # no pool entry goes while the volume is away: its deletion would count as done (`volume_away`)
                if not await self.volume_away() and (
                    await self._drop_pooled_in(vm.slot)
                    or await self._drop_one_pooled(free_mib=free, need_mib=vm.memory_mib, disk_short=False)
                ):
                    continue
                if not enough and await self._make_room(vm.memory_mib, free):
                    continue
                if enough and await self._free_a_slot(vm.slot):  # an idle VM holds its own slot: it gives way
                    continue
                waiter.reason = _held_back(fits=enough, disk=True, refused=refused)
                return None

        queued = time.monotonic()
        try:
            starting = await self._queued(waiter, attempt, vm.memory_mib)
        except _Gone:
            current = await records.get(self.deps.db, vm.id)
            return current if current is not None and current.state != "deleted" else None
        except BaseException:  # after the update to `starting`: the row never stays `starting`
            if mine:
                await self._stopped_again(vm, stop=False, began=waiter.ticket)
            raise
        if (waited := time.monotonic() - queued) > SLOW_QUEUE_SECONDS:
            self._slow_start(starting.id, waited, waiter.reason)
        try:
            resumed = await self._start_stopped(starting, saved=saved, began=waiter.ticket)
        finally:
            await self._leave(waiter)
        self._withdrawn_meanwhile(waiter)
        return resumed

    async def _start_stopped(self, vm: WorkVm, *, saved: bool = False, began: str | None = None) -> WorkVm | None:
        """Start the stopped VM in its slot, not while the boundary does not hold: it is looked at once more under the
        VM's lock, after the queue (`_boundary_back`). A VM whose instance is there and that did not start is deleted
        only when `saved` (nothing in it was unsaved at its stop); else it is stopped again with its disk and
        `workvm_unavailable` with `START_KEPT` raised (logged `resume_kept cause=unsaved`). A start that failed for a
        transient reason (`START_REASON_TEXT`: the device was busy starting other VMs) leaves the VM stopped with its
        disk and raises `upstream_error` (retryable, with the reason), at most `RESUME_KEEPS` times in a row (HOT-42).
        One the boundary guard ended (`Asked.over`) did not fail by itself: the VM is stopped again whatever `saved`
        says, and `workvm_unavailable` with `NO_BOUNDARY_STOPPED` raised (logged `resume_kept cause=boundary`). A
        start that found no instance deletes it only when it is gone (`instance_gone`: a fresh look finds the volume in
        place and its slot listed again lacks it); else - the volume went after `_resume` checked it, or a look failed -
        the VM is stopped again with its disk and `workvm_unavailable` raised: with `NO_VOLUME` when the volume is the
        cause, with `NOT_RESUMED` when the second listing failed or still names the instance (`NOT_THE_VOLUME`). Any
        other failure deletes it only with the volume in place (`_resume_held`); else the VM is stopped again with its
        disk as well and `workvm_unavailable` with `NO_VOLUME` raised. The looks and the second listing come after the
        VM's lock is left, as in the passes (`_relist`); the row stays `starting` and the resume a start in flight
        (`_resuming`) meanwhile, and it goes back to `stopped` only from `starting` (one conditional update,
        `_stopped_again`) - also when the caller is cancelled or fails during them, so the slot pass finds no row left
        `starting` to delete. So it does on every other exit of the start: a caller cancelled while it waits for the
        VM's lock puts the row back, shielded, with `_stopped_again` (which takes the lock itself), and one cancelled
        (or any unexpected error) during `limactl start` or the ready check puts the VM back to `stopped` with its disk,
        shielded and under the VM's lock it holds (`_start_cancelled`), and the cancel is raised once the row is back; a
        transient failure's put back is shielded as well (`_keep_stopped`). After a start that succeeded the update to
        `running` is shielded too (`_to_the_end`): a caller cancelled during it waits for the row to be `running` and
        the cancel is raised afterwards, so the slot pass never deletes a running instance whose row stayed
        `starting`. `began` names this start: a newer one of the VM is never touched by its cleanup (`_newer_start`)."""
        evidence = self.evidence()
        missing = False
        over: _OverCap | None = None
        lock = self._lock(vm.id)
        try:
            await lock.acquire()
        except BaseException:  # cancelled while it waits for the VM's lock: the row never stays `starting`
            await self._stopped_again(vm, stop=False, began=began)  # it holds no lock: `_put_back` takes it itself
            raise
        try:
            asked = await self._boundary_or_stopped(vm, began)
            try:
                self._boots_within(vm)  # the last check of a placed VM: no await between it and `limactl start`
            except _OverCap as refused:
                over = refused
            else:
                started, missing = await self._launch_stopped(vm, asked)
                if started is not None:
                    return started
        finally:
            lock.release()
        if over is not None:  # nothing started: the VM is stopped again with its disk, and the refusal is raised
            await self._stopped_again(vm, stop=False, began=began)
            raise over.refusal
        try:
            cause = await self._resume_held(vm, evidence, missing=missing)
        except BaseException:  # a cancelled caller (the look can hang): the row never stays `starting`
            await self._stopped_again(vm, stop=not missing, began=began)
            raise
        if cause is not None:
            await self._stopped_again(vm, stop=not missing, began=began)  # shielded: the caller may go during it
            raise OperationFailed("workvm_unavailable", message=NOT_RESUMED if cause in NOT_THE_VOLUME else NO_VOLUME)
        ended = asked.over()  # by the guard, also during the looks: no failure of its own
        if not missing and (ended or not saved):  # its disk may hold the only copy of the session's work
            await self._stopped_again(vm, stop=True, began=began)
            self.deps.log(f"runner.workvm resume_kept workvm_id={vm.id} cause={'boundary' if ended else 'unsaved'}")
            raise OperationFailed("workvm_unavailable", message=NO_BOUNDARY_STOPPED if ended else START_KEPT)
        self.resume_failures.pop(vm.id, None)
        await self.delete(vm, reason="failed", began=began)
        if self._newer_start(vm, began):  # the guard ended this start and another call started the VM since
            raise OperationFailed("workvm_unavailable", message=NOT_RESUMED)
        return None

    async def _launch_stopped(self, vm: WorkVm, asked: Asked) -> tuple[WorkVm | None, bool]:
        """`limactl start` of the stopped VM and its ready check, under the VM's lock (`_start_stopped`, right after the
        last check of a placed VM, with no await between them): the VM `running`, or None with whether its instance was
        missing. A transient failure keeps it stopped and raises `upstream_error` (`_keep_stopped`), and a cancelled
        caller puts it back to `stopped` with its disk (`_start_cancelled`) before the cancel is raised."""
        self.came_up.discard(vm.id)  # until this start is ready
        start = asyncio.ensure_future(blocking(self.deps.lima_for(vm.slot).start, vm.lima_name, asked=asked))
        try:
            await asyncio.shield(start)  # a cancel leaves `limactl start` running: the put back waits for it
            await self._wait_ready(vm)
        except (LimaError, WorkVmError) as error:
            self.start_times.failures += 1
            self.deps.log(f"runner.workvm resume_failed workvm_id={vm.id} {failure(error)}")
            if not asked.over() and await self._keep_stopped(vm, error):
                raise OperationFailed("upstream_error", retryable=True, message=not_started(error)) from None
            return None, error.code == "lima_instance_missing"
        except BaseException:  # a cancelled caller during the start: the row never stays `starting`
            await _to_the_end(self._start_cancelled(vm, start))
            raise
        return await self._started_again(vm), False

    async def _started_again(self, vm: WorkVm) -> WorkVm:
        """The start of a stopped VM succeeded (`_start_stopped`, under the VM's lock): its row is `running`, without
        `stopped_at` unless its placement still has to be handed over (`placed_resumes`)."""
        stop: dict[str, Any] = {} if vm.id in self.placed_resumes else {"stopped_at": None}
        self.resume_failures.pop(vm.id, None)
        self.nothing_unsaved.discard(vm.id)  # what is written from now on is looked for at the next stop
        self.came_up.add(vm.id)
        # shielded: a cancel waits for the row to be `running` (the instance runs) and is raised afterwards
        running = await _to_the_end(
            records.update(self.deps.db, vm.id, state="running", last_used_at=self.deps.now(), **stop)
        )
        assert running is not None
        self.deps.log(f"runner.workvm resumed workvm_id={vm.id} slot={vm.slot}")
        return running

    def _newer_start(self, vm: WorkVm, began: str | None) -> bool:
        """The VM began another start since the one `began` (`self.began`; None: no start is named)."""
        return began is not None and self.began.get(vm.id, began) != began

    async def _boundary_or_stopped(self, vm: WorkVm, began: str | None) -> Asked:
        """The start of a stopped VM, asked for (`_ask_start`) once an end by force still under way is over
        (`_halt_ahead`), then the last look at the boundary before `limactl start`, under the VM's lock
        (`_start_stopped`): when it does not hold, the row goes back to `stopped` and the call is refused
        (`_boundary_back`). So it is when the guard ended the VM (`_cut`) between the queue and the lock, also when the
        boundary holds again: its slot was free since, and another VM may have it. A newer start of the VM keeps its row
        (`_newer_start`)."""
        if self._newer_start(vm, began):
            raise OperationFailed("workvm_unavailable", message=NO_BOUNDARY_STOPPED)
        try:
            while endings := self.ahead.get(vm.lima_name):
                await next(iter(endings)).wait()
            asked = self._ask_start(vm.lima_name)
            await self._boundary_back()
            current = await records.get(self.deps.db, vm.id)
            if current is not None and current.state in ("stopping", "stopped"):
                raise OperationFailed("workvm_unavailable", message=NO_BOUNDARY_STOPPED)
        except BaseException:  # also a cancelled caller: the row never stays `starting`
            await _to_the_end(self._back_to_stopped(vm, stop=False))
            raise
        return asked

    async def _resume_held(self, vm: WorkVm, evidence: Evidence, *, missing: bool) -> str | None:
        """Why a stopped VM whose start failed is kept (`_start_stopped`; logged `deletion_held step=resume
        workvm_id=<id> cause=<cause>`), None when it may be deleted. A start that found no instance (`missing`):
        `instance_held`. Any other failure: `volume` while the volume of the slot homes is away - the cached answer
        says so (`volume_away`, cause `volume_away`), or the fresh look of `volume_gone` on `evidence`, taken before
        the start, does: without the volume a start fails in ways Lima does not name, and the deletion would count as
        done while the disk stays out of sight."""
        if missing:
            return await self.instance_held("resume", vm, evidence)
        subject = f"workvm_id={vm.id}"
        if await self.volume_away():
            self.deps.log(f"runner.workvm deletion_held step=resume {subject} cause=volume_away")
            return "volume"
        return "volume" if await self.volume_gone("resume", subject, evidence) else None

    async def _stopped_again(self, vm: WorkVm, *, stop: bool, began: str | None = None) -> None:
        """The VM whose start failed and that is kept, or whose start never began (`_resume_queued` left before it, or
        `_start_stopped` was cancelled while it waited for the VM's lock; then without `stop`), goes back to `stopped`,
        only from `starting` (one conditional update). With `stop` its instance may run (the start failed after Lima
        found it): `limactl stop` first, under the VM's lock, as `_keep_stopped` does. Shielded (`_to_the_end`): a
        caller cancelled during the lock wait, the stop or the update never leaves the row `starting` with no start in
        flight, which the slot pass would delete with its disk (`start_interrupted`); its cancel is raised once the row
        is back. With `began` only while no newer start of the VM began (`_newer_start`)."""
        await _to_the_end(self._put_back(vm, stop=stop, began=began))

    async def _put_back(self, vm: WorkVm, *, stop: bool, began: str | None) -> None:
        """The body of `_stopped_again`."""
        async with self._lock(vm.id):
            if not self._newer_start(vm, began):
                await self._back_to_stopped(vm, stop=stop)

    async def _back_to_stopped(self, vm: WorkVm, *, stop: bool) -> None:
        """`limactl stop` (with `stop`; when it fails the processes are ended at once, `_halted`) and the row back from
        `starting` to `stopped`, for a caller that holds the VM's lock (`_put_back`, `_start_cancelled`,
        `_keep_stopped`), which shields it. A VM whose end is not confirmed goes to `stopping` instead: its slot and RAM
        stay taken, and the boundary guard, which skips a `stopped` one, sees it. The slot pass settles it once Lima
        names what it does (`_settle_slot`), or the next call or request of its session does (`_settled`)."""
        state = "stopped"
        if stop:
            try:
                await blocking(self.deps.lima_for(vm.slot).stop, vm.lima_name)
            except LimaError:
                if not await self._halted(vm):
                    state = "stopping"
        await records.update(self.deps.db, vm.id, expect=("starting",), state=state)

    async def _start_cancelled(self, vm: WorkVm, start: asyncio.Future[None]) -> None:
        """The put back of a start left early (`_start_stopped`, shielded, under the VM's lock it holds): once
        `limactl start` in its thread has ended - whatever it answered -, the instance is stopped and the row goes back
        to `stopped`, so the stop never races the start and the slot pass finds no row left `starting`."""
        with contextlib.suppress(Exception):
            await start
        await self._back_to_stopped(vm, stop=True)
        self.deps.log(f"runner.workvm resume_cancelled workvm_id={vm.id}")

    async def _keep_stopped(self, vm: WorkVm, error: RunnerError) -> bool:
        """Whether a failed start of a stopped VM keeps it (`_start_stopped`): the VM is stopped again (`limactl stop`,
        the row back to `stopped`) and its failure counted. Shielded (`_to_the_end`, under the VM's lock the caller
        holds): a caller cancelled during the stop never leaves the row `starting`; its cancel is raised once the row
        is back."""
        if not isinstance(error, LimaError) or error.reason is None:
            return False
        count = self.resume_failures.get(vm.id, 0) + 1
        if count > RESUME_KEEPS:
            return False
        self.resume_failures[vm.id] = count
        await _to_the_end(self._back_to_stopped(vm, stop=True))
        self.deps.log(f"runner.workvm resume_kept workvm_id={vm.id} reason={error.reason} failures={count}")
        return True

    async def _drop_pooled_in(self, slot: int) -> bool:
        """Give the slot of a ready pool entry back to a stopped VM whose own slot it is."""
        for entry in await records.pool(self.deps.db):
            if entry.slot == slot and entry.state == "ready":
                await self._drop(entry)
                return True
        return False

    async def close_task(self, task_id: str) -> list[str]:
        """Every VM of a closed task goes at once (`task_closed`, ADR-080 section 5): first every implicit start of the
        task still in flight is cancelled (`_cancel_starts`), then every kept start failure of the task
        (`start_failed`, task and subagent scopes) is forgotten; returns the IDs of the VMs. A VM the hub placed here
        (`PLACED_SCOPE`) goes with its placement, which the hub ends with the task (`placed_target`)."""
        while keys := [key for key, start in self.starting.items() if start.vm.task_id == task_id]:
            await self._cancel_starts(keys)  # until none is left: no call resizing one starts it again
        for key in [key for key, failed in self.start_failed.items() if failed.vm.task_id == task_id]:
            del self.start_failed[key]
        self.forget_places(task_id)  # the task's place; its sessions' places end with the sessions
        removed: list[str] = []
        for vm in await records.every(self.deps.db):
            if vm.task_id == task_id and vm.state != "deleting" and vm.scope != PLACED_SCOPE:
                await self.delete(vm, reason="task_closed")
                removed.append(vm.id)
        return removed

    async def sweep(self) -> int:
        """Delete again the VMs whose deletion failed (rows left `deleting` and not being deleted now), and every own
        `wvm-` instance of a slot that has neither a live row nor a pool entry; returns the number deleted. Nothing
        while the volume of the slot homes is away (`volume_away`). The rows go only after one fresh look at it per
        pass, taken before the first row and outside its lock (`volume_gone`; a row is held, and the rest of the pass
        with it, once a look found the volume away since the pass began), the orphans after a look of their own."""
        if await self.volume_away():
            return 0
        swept: list[str] = []
        evidence = self.evidence()
        for vm in await records.live(self.deps.db, "deleting"):
            if self._lock(vm.id).locked():
                continue
            if await self.volume_gone("sweep", f"workvm_id={vm.id}", evidence):
                return len(swept)
            await self._step("sweep", f"workvm_id={vm.id}", self._sweep_one(vm, swept, evidence))
        return len(swept) + await self._delete_orphans("sweep")

    async def _sweep_one(self, vm: WorkVm, swept: list[str], evidence: Evidence) -> None:
        async with self._lock(vm.id):
            current = await records.get(self.deps.db, vm.id)
            if current is None or current.state != "deleting":
                return
            if await self.volume_gone("sweep", f"workvm_id={vm.id}", evidence):  # the pass looked: no look here
                return
            reason = await records.delete_reason(self.deps.db, vm.id) or "failed"
            if await self._remove(current, reason=reason):
                swept.append(vm.id)

    async def idle_pass(self) -> list[str]:
        """Delete the VMs idle for `decisions.idle.workvm_s` - no call and no running job in that time and no call in
        progress, measured in the runner, not by CPU - (`retire`, reason `idle`: the next call or request gets a new
        VM; the VM of a placement here is stopped and its disk stays for the hub), and delete every VM that is stopped
        (`idle`, ADR-5782: without a keep time); run and browser VMs belong to their run or browser session. Returns
        the IDs of both. Nothing while the volume of the slot homes is away (`volume_away`); a VM whose job list cannot
        be read is ended only after a fresh look at it, and not when a look found it away since the list was asked for
        (`volume_gone`). A stopped VM is kept while the network boundary does not hold: no session can fetch its files
        then (`guard_pass`). One a call started again or whose time of the stop the guard renewed since this pass read
        it stays too (`delete`, `claim`)."""
        if await self.volume_away():
            return []
        changed: list[str] = []
        for vm in await records.live(self.deps.db, "stopped"):
            if not self._expired(vm) or not await self._boundary_holds():
                continue
            await self._step("idle_pass", f"workvm_id={vm.id}", self._expire(vm, changed))
        for vm in await records.live(self.deps.db, "running"):
            if self._owned(vm) or self.calls[vm.id]:
                continue
            await self._step("idle_pass", f"workvm_id={vm.id}", self._idle_one(vm, changed))
        return changed

    async def _expire(self, vm: WorkVm, changed: list[str]) -> None:
        if await self.delete(vm, reason="idle", claim="age"):
            changed.append(vm.id)

    async def _idle_one(self, vm: WorkVm, changed: list[str]) -> None:
        if self.placed_processes[vm.id]:
            return  # in use: its jobs need no look (a placed VM is stopped, and `stop` looks again under its lock)
        # before the last use and the jobs are read: a call may start one meanwhile
        look = Look(self.uses[vm.id], idle=True)
        await self._settle_runs(vm, ended=None)
        last = max(vm.last_used_at, self.last_call.get(vm.id, vm.last_used_at))
        if self.deps.now() - last < timedelta(seconds=self.deps.settings.idle_seconds):
            return
        evidence = self.evidence()  # one per VM: a list asked for after an earlier VM's look needs its own look
        try:
            running = [job for job in await self._jobs(vm) if job["state"] == "running"]
        except WorkVmError:
            if await self.volume_gone("idle_pass", f"workvm_id={vm.id}", evidence):  # fails without the slot homes
                return
            again = await self._running_again(vm)
            if again is None:
                return
            running = again
        if not running and await self.retire(vm, reason="idle", look=look):
            changed.append(vm.id)

    async def give_back_pass(self) -> list[str]:
        """Delete the stopped VMs only suspended sessions could use (`session_paused`), so their disk is free before
        `decisions.idle.workvm_keep_stopped_s` passed: a VM that held nothing unsaved when it was stopped (`_unsaved`),
        while the session VMs whose workspaces hold its files are still there (after the loss of one, `vm_lost` of
        `sessions.service`, the work VM may hold the only copy), once the newest checkpoint of the sessions that work
        in it is complete and later than the last exchange of files (`Deps.checkpointed`). The next call after the
        resume gets a new VM with the workspace. The VM of a session that is not suspended stays - an idle one may wait
        for a test run or a review -, and so does a subagent's, which has no checkpoint of its own. Returns the deleted
        IDs; nothing while the volume of the slot homes is away (`volume_away`)."""
        if await self.volume_away():
            return []
        changed: list[str] = []
        for vm in await records.live(self.deps.db, "stopped"):
            if self._saved(vm):
                await self._step("give_back_pass", f"workvm_id={vm.id}", self._give_disk_back(vm, changed))
        return changed

    async def _give_disk_back(self, vm: WorkVm, changed: list[str]) -> None:
        users = await records.suspended_users(self.deps.db, vm.task_id, session_id=vm.session_id)
        baseline = self.baselines.get(vm.id)
        if not users or (baseline is not None and not baseline.held_by(users)):
            return
        if not await self.deps.checkpointed(list(users), None if baseline is None else baseline.at):
            return
        if await self.delete(vm, reason="session_paused", saved_for=users):
            changed.append(vm.id)

    async def _running_again(self, vm: WorkVm) -> list[dict[str, Any]] | None:
        """The running jobs of a VM whose job list failed before the look that found the volume in place, asked again
        after it: the volume may have been unmounted and mounted back by something else meanwhile (`volume_gone`).
        A list that fails again names no job - the VM does not answer - only when a fresh look after it finds the
        volume in place and no look found it away since it was asked (`volume_left_since`): something else may have
        unmounted the volume again after the first look. Else None (held, logged `deletion_held step=idle_pass`): the
        VM keeps running until the next round."""
        began = time.monotonic()
        try:
            return [job for job in await self._jobs(vm) if job["state"] == "running"]
        except WorkVmError:
            cause = await self.volume_left_since(began)
        if cause is None:
            return []
        self.deps.log(f"runner.workvm deletion_held step=idle_pass workvm_id={vm.id} cause={cause}")
        return None

    async def slot_pass(self) -> list[str]:
        """Reconcile the slots with the VMs that really exist (05-runner.md section 3.7): every row of a VM is compared
        with the instances of its slot's Lima home (a slot whose listing fails is left alone this time) and with the
        sessions of this device. A VM being started, stopped or deleted now is left alone. Returns the changed IDs:

        - the instance is gone: the row is deleted (`failed`, its open runs `lost`) - after the fresh look at the
          volume below, else held (`deletion_held`);
        - `starting` without a request that starts it (an interrupted start): deleted (`failed`) - the interrupted start
          of a stopped VM (`_resumed`): `stopped` again with its disk;
        - `running` or `stopping` while the instance does not run: `stopped` (`failed`; disk kept) - a run or browser
          VM is deleted, its owner gets a new one; `stopping` while the instance runs: `running` again, but
          only while the boundary holds (else the guard ends it, `_cut`);
        - `stopped` while the instance runs, or may: the instance is ended and the row stays (`_end_stopped`);
        - a task or session VM whose sessions all ended (the end was missed): deleted (`session_ended`); one held for a
          job after an end for a move (`_held_for_jobs`) once no job runs in it any more.

        It also settles what such an end left in memory: one that may not have begun (`_settle_unsure`), and a session
        that ended without a teardown (`_forget_ended`).

        While the volume of the slot homes is not in place (`Deps.volume_ok`) the pass changes nothing: Lima finds no
        slot home then, and every VM would look gone (`instance_missing`) and be deleted with its running jobs. Logged
        once: `runner.workvm slot_pass_held cause=volume_not_in_place`, then `slot_pass_resumed`. The hold reads the
        cached answer; an instance Lima does not list is taken for gone only after one fresh look per pass, taken once
        every slot is listed, only when no look found the volume away since the listing began (`volume_gone`), and only
        when its slot listed again after that look lacks it too (`instance_gone`: something else may have unmounted and
        mounted the volume back between the listing and the look) - every such slot listed again at once before the
        first deletion, then one more fresh look that holds them all when the volume went again meanwhile."""
        if await self.volume_away():
            if not self.volume_held:
                self.volume_held = True
                self.deps.log("runner.workvm slot_pass_held cause=volume_not_in_place")
            return []
        if self.volume_held:
            self.volume_held = False
            self.deps.log("runner.workvm slot_pass_resumed")
        changed: list[str] = []
        rows = [vm for vm in await records.live(self.deps.db) if vm.state != "deleting"]  # the sweep's
        evidence = self.evidence()
        listed: dict[int, dict[str, str]] = {}
        refused: list[LimaError] = []
        for slot in sorted({vm.slot for vm in rows if not self._beyond(vm)}):  # no Lima beyond the slots (HOT-57)
            try:
                instances = await blocking(self.deps.lima_for(slot).list)
            except LimaError as error:
                self.deps.log(f"runner.workvm slot_check_failed slot={slot} {failure(error)}")
                refused.append(error)
                continue
            except Exception as error:  # HOT-59: the slot is left alone this time
                self.deps.log(f"runner.workvm slot_check_failed slot={slot} {self._unexpected(error)}")
                continue
            listed[slot] = {instance.name: instance.status for instance in instances}
        if refused and not listed:  # Lima fails on every slot: the alarm of the pass (review of HOT-59)
            note(refused[-1])
        # the slots listed again at once right after the look, before any deletion of the pass (`volume_gone`)
        evidence.slots = {vm.slot for vm in rows if vm.slot in listed and vm.lima_name not in listed[vm.slot]}
        for vm in rows:
            if vm.slot in listed and not self._busy_here(vm):
                settle = self._settle_one(vm, listed[vm.slot], changed, evidence)
                await self._step("slot_pass", f"workvm_id={vm.id}", settle)
        await self._step("slot_pass", "step=unsure_ends", self._settle_unsure())
        ended = await self._ended_here()  # before the look at the VMs: each of these no longer needed its VM then
        for vm in await records.live(self.deps.db, "running", "stopped"):
            if vm.scope not in OWNED_SCOPES and vm.id not in changed:
                await self._step("slot_pass", f"workvm_id={vm.id}", self._release_unneeded(vm, changed))
        await self._step("slot_pass", "step=ended_sessions", self._forget_ended(ended))
        return changed

    async def _settle_unsure(self) -> None:
        """The ends nobody could confirm (`end_unsure`), by the row of their child now (`records.staying`): it stays, so
        its sessions may start jobs again, or it ends or ended, and they go on ending."""
        asked = dict(self.unsure)
        for child_id in sorted(set(asked.values())):
            async with records.staying(self.deps.db, None, session_id=child_id) as (_conn, stays):
                for session_id, child in asked.items():
                    if child != child_id or self.unsure.get(session_id) != child_id:
                        continue  # of another child, or another end took the session meanwhile (`end_begins`)
                    del self.unsure[session_id]
                    if stays:
                        self.ending.pop(session_id, None)

    async def _ended_here(self) -> list[str]:
        """The sessions of `ending` whose row is final or gone."""
        if not self.ending:
            return []
        asked = list(self.ending)
        states = await records.session_states(self.deps.db, asked)
        return [one for one in asked if states.get(one, "stopped") in ("stopped", "failed")]

    async def _forget_ended(self, session_ids: Collection[str]) -> None:
        """The sessions of `ending` that had ended before the pass looked at the VMs leave it: a session stopped without
        its guest (`sessions.stop`) has no teardown (`session_ended`) that would take it out, and every later end in its
        task would ask for jobs. One stays while a VM of its task, here or on another device, is neither gone nor marked
        (`end_marks`, `_delete_without_job`) and no session keeps it: its turn in the pass failed, or the last other
        session is still ending, and its teardown asks for jobs only for this hold. The next pass looks again.

        - The task VM is kept only by a session that is not ending either, whose row stays locked until the hold is
          gone (`records.staying`).
        - A session VM is kept by its own session until that ended. This needs no lock: only the answer that it ended
          holds anything here, and that one is final. A session that has not ended needs no hold of another one: when
          it ends for a move it has its own in `ending`, which this pass does not take out."""
        tasks = {self.ending[one] for one in session_ids if one in self.ending}
        if not tasks:
            return
        unmarked = [
            vm
            for vm in await records.every(self.deps.db, "starting", "running", "stopping", "stopped")
            if vm.task_id in tasks
            and vm.scope in ("task", "session")
            and await records.delete_reason(self.deps.db, vm.id) != "session_ended"
        ]
        for task_id in sorted(tasks):
            vms = [vm for vm in unmarked if vm.task_id == task_id]
            if not all([await self._needed(vm) for vm in vms if vm.session_id is not None]):
                continue
            going = [one for one in session_ids if self.ending.get(one) == task_id]
            if all(vm.session_id is not None for vm in vms):  # no task VM is left to hold
                self._forget(going)
                continue
            async with records.staying(self.deps.db, task_id) as (_conn, stays):
                if stays:
                    self._forget(going)

    def _forget(self, session_ids: Collection[str]) -> None:
        for session_id in session_ids:
            self.ending.pop(session_id, None)

    async def _settle_one(
        self, vm: WorkVm, statuses: Mapping[str, str], changed: list[str], evidence: Evidence
    ) -> None:
        if await self._settle_slot(vm, statuses.get(vm.lima_name), evidence):
            changed.append(vm.id)

    async def _release_unneeded(self, vm: WorkVm, changed: list[str]) -> None:
        if await self._needed(vm):
            # a new session of the task came; not when the last one was only ending at the look above and its teardown
            # marked the VM for its job since, nor while a session of the task ends for a move (`end_marks`)
            async with self.marking:
                if vm.task_id not in self.ending.values():
                    await records.unmark(self.deps.db, vm)
            return
        released = f"runner.workvm slot_released workvm_id={vm.id} cause=sessions_ended"
        if await self._held_for_jobs(vm):
            if not await self._delete_without_job(vm):
                return
            self.deps.log(released)
        else:
            self.deps.log(released)
            await self.delete(vm, reason="session_ended")
        changed.append(vm.id)

    async def _held_for_jobs(self, vm: WorkVm) -> bool:
        """The VM, which no session uses any more, stays while a job runs in it: a session of its task ends for a move
        (`ending`), or its row says so, also after a restart of the daemon: since that end began (`end_marks`), or
        since a deletion for it found a job (`_delete_without_job`)."""
        return vm.task_id in self.ending.values() or await records.delete_reason(self.deps.db, vm.id) == "session_ended"

    async def _delete_without_job(self, vm: WorkVm) -> bool:
        """Delete the VM of ended sessions unless a job or a call is in progress in it; False: it stays, and the slot
        pass asks again (`_release_unneeded`)."""
        try:
            return await self.delete(vm, reason="session_ended", unless_busy=True)
        except InUse:
            await records.update(
                self.deps.db,
                vm.id,
                expect=("starting", "running", "stopping", "stopped"),
                delete_reason="session_ended",
            )
            return False

    async def _settle_slot(  # noqa: PLR0911 - one return per case
        self, vm: WorkVm, status: str | None, evidence: Evidence
    ) -> bool:
        """One row against its instance's Lima status (None: no such instance) of a listing gathered as `evidence`;
        True when the row changed. An instance Lima does not list is taken for gone only after a fresh look at the
        volume, not when the volume was away since the listing began, and only when its slot listed again after that
        look lacks it too and the volume stayed in place during that second listing (`instance_gone`)."""
        if status is None and not await self.instance_gone("slot_pass", vm, evidence):
            return False
        if status is not None and vm.state == "starting" and not await self._still_starting(vm):
            return False
        if status is None or vm.state == "starting":
            cause = "instance_missing" if status is None else "start_interrupted"
            self.deps.log(f"runner.workvm slot_released workvm_id={vm.id} state={vm.state} cause={cause}")
            if status is not None and self._resumed(vm):
                await self._stopped_again(vm, stop=True)
                self._wake()
                return True
            await self.delete(vm, reason="failed")
            return True
        if vm.state == "stopped" and status != STOPPED:
            await self._end_stopped(vm)
            return False
        if vm.state not in ("running", "stopping"):
            return False
        if status == "Running":
            if vm.state == "running":
                return False
            if not await self._boundary_holds():  # the guard could not end it (`_cut`): it stays closed to calls
                return False
            self.nothing_unsaved.discard(vm.id)
            # a placed VM keeps the time of its stop until the hub counts it as running (`placed_target._counted`)
            stop: dict[str, Any] = {} if vm.scope == PLACED_SCOPE else {"stopped_at": None}
            await records.update(self.deps.db, vm.id, expect=("stopping",), state="running", **stop)
            self.deps.log(f"runner.workvm slot_settled workvm_id={vm.id} state=running")
            return True
        self.deps.log(f"runner.workvm slot_released workvm_id={vm.id} state={vm.state} cause=not_running")
        if vm.scope in OWNED_SCOPES:
            await self.delete(vm, reason="failed")
            return True
        return await self._settle_not_running(vm)

    async def _settle_not_running(self, vm: WorkVm) -> bool:
        """The `running` or `stopping` VM is not listed as running: `stopped`, once its end is confirmed. One listed
        otherwise than `Stopped` (`Broken`: one of its two processes is gone) is ended first, and while that fails it
        is `stopping`: its slot and RAM stay taken and the boundary guard sees it. The listing may be older than the
        VM's last stop and start, so only what Lima lists under the lock counts: one that runs, or that it does not
        name now, stays as it is."""
        async with self._lock(vm.id):
            current = await records.get(self.deps.db, vm.id)
            if current is None or current.state != vm.state:
                return False  # changed since the listing
            instances, _ = await self._instances(vm.slot, self.deps.lima_for(vm.slot))
            if instances is None:
                return False  # not listed now: the next pass asks again
            status = next((item.status for item in instances if item.name == vm.lima_name), None)
            if status is None or status == "Running":  # not named now: that confirms no end, the next pass asks again
                return False
            if status != STOPPED and not await self._halted(vm, flush=True):
                await records.update(self.deps.db, vm.id, expect=(vm.state,), state="stopping")
                return vm.state != "stopping"
            await self._settle_runs(vm, ended=Ended(vm.id, vm.task_id, "stopped", "instance_not_running"))
            stopped_at = current.stopped_at or self.deps.now()  # a start that failed renews no keep time
            stopped = await records.update(
                self.deps.db, vm.id, expect=(vm.state,), state="stopped", stopped_at=stopped_at
            )
        if stopped is None:
            return False
        self._wake()
        return True

    async def _end_stopped(self, vm: WorkVm) -> None:
        """The instance of a `stopped` VM still runs, or may (a listing other than `Stopped`): it ends, under the VM's
        lock, and its row stays `stopped`. It takes no other state on the way: its slot is free by its row, so another
        VM may hold it, and only one VM per slot is in any other live state (`workvm_slot_held`). While its end fails
        every pass tries again."""
        async with self._lock(vm.id):
            current = await records.get(self.deps.db, vm.id)
            if current is None or current.state != "stopped":
                return  # started again since the listing
            ended = await self._halted(vm, flush=True)
            self.nothing_unsaved.discard(vm.id)  # it ran after the look of its stop
        self.deps.log(f"runner.workvm slot_settled workvm_id={vm.id} state=stopped ended={str(ended).lower()}")

    async def _needed(self, vm: WorkVm) -> bool:
        """A session of this device may still use the VM: its own session (scope `session`), else any session of the
        task that has not ended, one that is ending included (`records.stays`). A placed VM (`PLACED_SCOPE`) is needed
        until its placement ends: `placed_target` deletes it then."""
        if vm.scope == PLACED_SCOPE:
            return True
        return await records.stays(self.deps.db, vm.task_id, session_id=vm.session_id, ending=True)

    # -- health (HOT-45) ---------------------------------------------------------------------------------------

    def heard(self, vm: WorkVm) -> None:
        """The VM answered: its silence ends (and its alarm, once logged as recovered)."""
        since = self.silent.pop(vm.id, None)
        if vm.id in self.alerted:
            self.alerted.discard(vm.id)
            silent = 0 if since is None else int((self.deps.now() - since).total_seconds())
            self.deps.log(f"runner.workvm answers_again workvm_id={vm.id} silent_s={silent}")

    async def unheard(self, vm: WorkVm) -> int:
        """The VM did not answer: the seconds of its silence; past `UNRESPONSIVE_SECONDS` the alarm is raised once
        (log line `runner.alert workvm_unresponsive`, `Deps.alert`: audit row and the metric)."""
        since = self.silent.setdefault(vm.id, self.deps.now())
        silent = int((self.deps.now() - since).total_seconds())
        if silent >= UNRESPONSIVE_SECONDS and vm.id not in self.alerted:
            self.alerted.add(vm.id)
            self.deps.log(
                f"runner.alert workvm_unresponsive workvm_id={vm.id} slot={vm.slot} scope={vm.scope} silent_s={silent}"
            )
            with contextlib.suppress(Exception):  # the alarm is best effort; the log line above keeps it
                await self.deps.alert(vm, silent)
        return silent

    def unresponsive(self) -> int:
        """The running work VMs whose alarm is raised now (`agent_runner_workvm_unresponsive`)."""
        return len(self.alerted)

    async def health_pass(self) -> None:
        """Ask every running VM's job helper at once (`list`, at most `HEALTH_TIMEOUT`): an answer ends its silence,
        none extends it (`unheard`). VMs no longer running are forgotten.

        The guest's own link to the hub (ML-06, first part), only while the hub's device state names `guest_links`
        (`Deps.guest_links`; else no guest link route is called and nothing changes): a VM whose link the hub reads
        `live` (its guest reported within the hub's bound and its job helper answered, `Deps.guest_states`) answered
        through the hub, and this pass starts no process for it - until the `own_ask_max_s` of this pass's answer
        (`GuestState.own_ask_max_s`, the hub's figure, rule E-76) after the VM last answered an ask itself, when it is
        asked as before; an answer that names no such figure spares no VM. A failed ask counts as before and the VM is
        asked at every pass until it answers (`_ask_failed`); while the guest links are on, so does a probe that raised.
        A probe that raised is logged and drops the VM's last own answer in either case, so no later pass with the links
        on spares the VM on an answer older than that failure; with the links off nothing else changes. Every other VM
        is asked as before. A cancelled pass cancels and reaps its link phase before the cancellation goes on.

        The link phase (`_link_phase`) runs beside the asks of the VMs and ends after `LINK_PHASE_SECONDS` at most: it
        reads the hub's state of the device's links once (`Deps.guest_states`), then asks the hub for the link of each
        running VM without one (`Deps.guest_link`) - never while the hub names an enrolled link of the VM (it holds
        one, also after a restart of the runner), and not in a pass whose read of the hub's state failed or did not
        answer in time. It asks one link after the other, as the hub makes a device's links one at a time, and stops at
        the first refusal or failure (a `429` while another link is made, a transport failure); what it did not reach
        is asked in the next pass, unless the refusal named a delay: then no link is asked for until it has passed
        (`_guest_link`). A VM whose link the hub has no route for (`404`) is not asked for one again while it runs
        (`no_link_route`). A code goes into an ask only when a probe took it: from then on the device asks the hub for
        no further code of the VM until the end of that code's lifetime the hub named (`code_until`), whether the ask
        answered, failed, raised or was cancelled; a code that reached no waiting probe binds nothing. The hub's state
        read decides whether a VM still holds its link: one the hub names no enrolled link of (its link ended, its guest
        could not report for 10 minutes, or it never signed in) gets a new code once no code handed to it is within its
        lifetime, also while it runs on, and its guest signs in with it, also while it keeps an older link. So one VM
        whose guest cannot sign in costs at most one code per code lifetime, and the device's bound of codes is left to
        the other VMs. Once a probe of the pass stopped waiting for its word (the pass is being cancelled), the phase
        asks the hub for no further code (`_abandoned`).

        Which VM waits for the phase: a VM that holds a link and has no answer of an own ask on record (none since the
        runner started, or its last own ask failed) is asked at once, as no state of the hub spares its ask. Only a VM
        the hub's state could spare (it holds a link and answered an own ask) or that may carry a code (no link yet)
        waits for the phase's word on it, at most until the phase ends; without a word in time it is asked the ordinary
        way. The phase asks the hub for a code only for a VM whose probe waits for its word, so no code is made that no
        ask could carry; a VM asked at once is asked for one in the next pass, when its probe waits (Review 2 of #2336
        at 245e78c6). When the hub gave a link, the VM's one ask of the pass is `jobs.link_argv` with the code on stdin
        instead of `list` (`_ask`): the VM's guest signs in and starts its reports, and the answer of its job helper is
        the answer of the ask. A work image without the guest's program answers `jobs.NO_GUEST_LINK`: the VM is asked
        with `list` in the same pass, within what is left of the ask's `HEALTH_TIMEOUT`, and handed no code while it
        runs (`no_guest_link`). The health of a VM never depends on the hub answering."""
        running = await records.live(self.deps.db, "running")
        live = {vm.id for vm in running}
        for gone in set(self.silent) - live:
            del self.silent[gone]
        self.alerted &= live
        self.placed_jobs &= live
        self.placed_browsers &= live
        for gone in set(self.asked) - live:
            del self.asked[gone]
        self._keep_running_links(live)
        linking = self._guest_links_switch() and bool(running)

        def waits(vm: WorkVm) -> bool:
            if vm.id not in self.linked and vm.id not in self.no_guest_link and vm.id not in self.no_link_route:
                return True  # it may carry a code, or the hub names its enrolled link
            return vm.id in self.asked  # only the hub's answer of this pass can tell whether its own answer is recent

        loop = asyncio.get_running_loop()
        words: dict[str, asyncio.Future[GuestWord]] = {
            vm.id: loop.create_future() for vm in running if linking and waits(vm)
        }
        phase = asyncio.create_task(self._link_phase(running, words)) if linking else None

        async def probe(vm: WorkVm) -> None:
            word = words.get(vm.id)
            found, grant = (None, None) if word is None else await word  # done at the latest when the phase ends
            asked = self.asked.get(vm.id)
            if (
                found is not None
                and found.state == "live"
                and found.own_ask_max_s is not None
                and asked is not None
                and (self.deps.now() - asked).total_seconds() < found.own_ask_max_s
            ):
                self.heard(vm)
                return
            try:
                result, carried = await self._ask(vm, grant)
            except Exception:  # `_step` logs it; with the guest links on it also counts as a failed ask (Review 2)
                self.asked.pop(vm.id, None)  # always: no later pass with the links on is spared on an older answer
                if linking:  # the silence only with the links on; off, nothing else changes
                    await self._ask_failed(vm)
                raise
            if result.returncode == 0:
                self.asked[vm.id] = self.deps.now()
                self._note_jobs(vm, result)
                if carried:  # the ask that carried the code answered: only now is it handed over
                    self.linked.add(vm.id)
                self.heard(vm)
            else:
                await self._ask_failed(vm)

        # one VM whose probe fails (the shell cannot even be started) is logged; the others are still asked (HOT-59)
        try:
            await asyncio.gather(*(self._step("health_pass", f"workvm_id={vm.id}", probe(vm)) for vm in running))
        except BaseException:  # the pass was cancelled with its probes: the phase has no one left to hand a link to
            if phase is not None:
                phase.cancel()
                await asyncio.wait({phase})  # reaped before the cancellation goes on
            raise
        if phase is not None:
            await phase  # ends within `LINK_PHASE_SECONDS`; it never raises

    def _keep_running_links(self, live: set[str]) -> None:
        """Forget what the guest links of VMs no longer running left (`health_pass`): `linked`, `no_guest_link`,
        `no_link_route` and `code_until` keep only the running VMs of `live`."""
        self.linked &= live
        self.no_guest_link &= live
        self.no_link_route &= live
        self.code_until = {vm_id: until for vm_id, until in self.code_until.items() if vm_id in live}

    async def _ask_failed(self, vm: WorkVm) -> None:
        """An ask of the pass failed (no answer, or, with the guest links on, the probe could not run): the VM's last
        own answer no longer spares an ask (`asked`) and its silence goes on (`unheard`) (Review 2 of #2235). A code the
        ask carried was never counted as handed over (`health_pass`), but it binds the VM until the end of its lifetime
        the hub named (`code_until`): the hub is asked for the VM's link again only after it, and only while the hub
        names no enrolled link of the VM (Review 2 of #2336 at 245e78c6)."""
        self.asked.pop(vm.id, None)
        await self.unheard(vm)

    async def _link_phase(self, running: Sequence[WorkVm], words: Mapping[str, asyncio.Future[GuestWord]]) -> None:
        """The hub's state of the device's links and then the links of a pass, one after the other, ending at the first
        refusal or failure and after `LINK_PHASE_SECONDS` at most (`health_pass`); every future of `words` is done when
        it ends - with the VM's state and its new link, or `(None, None)`: no word in time."""
        try:
            async with asyncio.timeout(LINK_PHASE_SECONDS):
                states = await self._guest_states()
                if states is None:  # no link in a pass whose read failed; every VM is asked the ordinary way
                    return
                self._own_ask_report(states)
                needing = self._linked_or_needing(running, states, words)
                if needing and self._link_deferred():  # the hub named a delay: they are asked the ordinary way
                    return
                for vm in needing:
                    if _abandoned(words):  # the pass is being cancelled: no code for a probe that is gone
                        return
                    answered, grant = await self._guest_link(vm)
                    _tell(words, vm, (states.get(vm.id), grant))  # it binds once a probe took it (`_ask`)
                    if not answered:  # the rest waits for the next pass
                        break
                    if grant is None:  # the hub has no route for the link (`404`): not asked for again while it runs
                        self.no_link_route.add(vm.id)
        except TimeoutError:
            self.deps.log(f"runner.workvm guest_link_phase_ended after_s={LINK_PHASE_SECONDS:g}")
        finally:
            for future in words.values():
                if not future.done():
                    future.set_result((None, None))

    def _linked_or_needing(
        self,
        running: Sequence[WorkVm],
        states: Mapping[str, GuestState],
        words: Mapping[str, asyncio.Future[GuestWord]],
    ) -> list[WorkVm]:
        """The running VMs that still need a link, in their order (`_link_phase`). The hub's state read decides (E-76):
        a VM it names an enrolled link of holds a link, one it names none of holds none, also when a link was handed to
        it before - its link ended, or the hub no longer counts it -, so it gets a new code (Review 2 of #2336 at
        96e306d8), but only once no code handed to it is within the lifetime the hub named (`_code_pending`, Review 1
        of #2336 at aa314625). Every VM that needs no code, one whose image has no guest program (`no_guest_link`), one
        whose link the hub has no route for (`no_link_route`) and one with a code still within its lifetime gets its
        word at once (the hub's state, no code). A VM whose probe does not wait for a word (`words`) needs none either
        in this pass: no ask of it could carry the code, so none is made; its probe waits in the next pass (Review 2 of
        #2336 at 245e78c6)."""
        needing: list[WorkVm] = []
        for vm in running:
            found = states.get(vm.id)
            if found is not None and found.enrolled:
                self.linked.add(vm.id)
                self.code_until.pop(vm.id, None)  # it signed in: no code of it binds any more
            else:
                self.linked.discard(vm.id)
            spared = vm.id in self.linked or vm.id in self.no_guest_link or vm.id in self.no_link_route
            if spared or vm.id not in words or self._code_pending(vm):
                _tell(words, vm, (found, None))
            else:
                needing.append(vm)
        return needing

    def _code_pending(self, vm: WorkVm) -> bool:
        """A code the device handed into an ask of `vm` is still within the lifetime the hub named for it
        (`code_until`); one whose end passed is dropped."""
        until = self.code_until.get(vm.id)
        if until is not None and self.deps.now() < until:
            return True
        self.code_until.pop(vm.id, None)
        return False

    async def _ask(self, vm: WorkVm, grant: GuestGrant | None) -> tuple[jobs.ShellResult, bool]:
        """The pass's one ask of the VM (`health_pass`): `list`, or with the hub's code the guest's `link`; and whether
        the code went to the guest's program. A code handed into the ask binds the VM until the end of its lifetime the
        hub named (`code_until`), whatever the ask's end; it is recorded before anything of the ask is prepared, so an
        ask that cannot even start binds it as well (Review 2 of #2336 at 245e78c6). An image without the program
        answers `jobs.NO_GUEST_LINK` (Review 2 of #2336 at 96e306d8): the VM is recorded once (`no_guest_link`,
        logged), handed no code while it runs, and asked with `list` in the same pass, so its health is asked as on an
        image of before ML-06. Both calls share the one `HEALTH_TIMEOUT` of the ask: the `list` gets only what the
        first call left of it, so the ask stays within the pass's time (Review 2 of #2336 at 245e78c6)."""
        if grant is not None:
            self.code_until[vm.id] = grant.expires_at  # before the ask: a cancelled or failed one binds it as well
        shell = self.deps.shell_for(vm)
        timeout = HEALTH_TIMEOUT
        if grant is not None:
            clock = asyncio.get_running_loop()
            started = clock.time()
            result = await shell(jobs.link_argv(), stdin=grant.stdin, timeout=timeout, limit=jobs.LIST_LIMIT)
            if result.returncode != jobs.NO_GUEST_LINK:
                return result, True
            self.code_until.pop(vm.id, None)  # no program took the code; `no_guest_link` holds every further one
            self.no_guest_link.add(vm.id)
            self.deps.log(f"runner.workvm guest_link_missing workvm_id={vm.id}")
            timeout = max(HEALTH_TIMEOUT - (clock.time() - started), 0.0)
        return await shell(jobs.list_argv(), stdin=None, timeout=timeout, limit=jobs.LIST_LIMIT), False

    async def _end_guest_link(self, vm: WorkVm) -> None:
        """ML-06: the VM was deleted; while the hub's device state names `guest_links`, the hub ends its guest links
        (`Deps.guest_end`), so a key copied out of the VM reports no more. The end is sent in a task of its own
        (`guest_ends`, `_send_guest_ends`), also the first time, so neither the deletion nor the health pass ever waits
        for the hub (Review 2, L1): the task reads the device state again before it sends. The hub decides any retry
        (E-76): only a refusal that names a delay (the `Retry-After` of a `429` while a sign-in of the VM holds its link
        lock, as the hub client caps it, `HubRefusal.retry_after`) is sent again after exactly that delay, in the same
        task; again once per refusal that names one, and after each wait only while the device state still names
        `guest_links`. Any other failure is logged and changes nothing of the deletion; the link then ends by its
        supersession or by the hub's age bound (`store.LINK_AGE_MAX`)."""
        self.linked.discard(vm.id)
        self.no_guest_link.discard(vm.id)
        self.no_link_route.discard(vm.id)
        self.asked.pop(vm.id, None)
        self.code_until.pop(vm.id, None)
        if not self.deps.guest_links():
            return
        task = asyncio.create_task(self._send_guest_ends(vm))
        self.guest_ends.add(task)
        task.add_done_callback(self.guest_ends.discard)

    async def _send_guest_end(self, vm: WorkVm) -> float | None:
        """One end of the VM's guest links at the hub; the delay the hub named for sending it again, else None (sent,
        or a failure without a delay, logged)."""
        try:
            await self.deps.guest_end(vm)
        except Exception as error:  # the deletion stands; the hub decides whether and when to send it again
            delay = hub_delay(error)
            if delay is not None:
                self.deps.log(f"runner.workvm guest_end_deferred workvm_id={vm.id} retry_after_s={delay}")
                return float(delay)
            self.deps.log(f"runner.workvm guest_end_unsent workvm_id={vm.id} {describe(error)}")
        return None

    async def _send_guest_ends(self, vm: WorkVm) -> None:
        """The task of one deleted VM's end (`_end_guest_link`): sent while the device state names `guest_links` when
        the task runs, then again after each delay the hub named, until it is sent or refused without one; before each
        send only while the device state still names `guest_links` (a switch turned off meanwhile ends it, no call).
        Each send is bounded by the hub client's deadline and each wait by its cap of a `Retry-After`."""
        while self.deps.guest_links():
            delay = await self._send_guest_end(vm)
            if delay is None:
                return
            await self.deps.sleep(delay)

    async def _guest_states(self) -> Mapping[str, GuestState] | None:
        """The hub's state of the device's guest links (`Deps.guest_states`); None for a read that failed, logged:
        every VM is then asked itself as before, and no link is asked for in that pass."""
        try:
            return await self.deps.guest_states()
        except Exception as error:  # the hub's state only spares asks: without it every VM is asked
            self.deps.log(f"runner.workvm guest_states_unread {describe(error)}")
            return None

    async def _guest_link(self, vm: WorkVm) -> tuple[bool, GuestGrant | None]:
        """Whether the hub answered the ask for the VM's guest link (`Deps.guest_link`) and the link it gave, logged;
        a refusal or failure - also an answer outside the contract, as one without a valid end of the code's lifetime
        (`service.HubLink.guest_link`), which hands nothing - is logged and answers `(False, None)`, so the VM is asked
        as before. The hub decides the retry (E-76), as for the end of a link (`_send_guest_end`, the same
        `hub_delay`): a refusal that names a delay (the `429` of the device's bound of links, the `Retry-After` its
        client caps) holds every new link
        of the device until that delay has passed (`link_after`, `_link_deferred`); any other refusal or failure lets
        the next pass ask again."""
        try:
            found = await self.deps.guest_link(vm)
        except Exception as error:  # without a link the VM is asked as before
            delay = hub_delay(error)
            if delay is not None:
                self.link_after = self.deps.now() + timedelta(seconds=delay)
                self.deps.log(f"runner.workvm guest_link_deferred workvm_id={vm.id} retry_after_s={delay}")
            else:
                self.deps.log(f"runner.workvm guest_link_unread workvm_id={vm.id} {describe(error)}")
            return False, None
        if found is not None:
            self.deps.log(f"runner.workvm guest_link workvm_id={vm.id}")
        return True, found

    def _link_deferred(self) -> bool:
        """The hub's delay of a refused link has not passed yet (`link_after`): the link phase asks for no new link."""
        return self.link_after is not None and self.deps.now() < self.link_after

    def _guest_links_switch(self) -> bool:
        """`Deps.guest_links` for this health pass; each change of the switch as the device applies it is logged once
        (`runner.workvm guest_links state=on|off`, a value that is no boolean as `state=unreadable
        cause=decision_missing`: the device calls no guest link route then, as when it is off, and says so; ADR-820 §4
        and §5), as `_warm_switch` reports `warm_pool`."""
        named = self.deps.guest_links()
        state = "unreadable" if self.deps.guest_links_unreadable() else "on" if named else "off"
        if state != self.guest_links_seen:
            self.guest_links_seen = state
            cause = " cause=decision_missing" if state == "unreadable" else ""
            self.deps.log(f"runner.workvm guest_links state={state}{cause}")
        return named

    def _own_ask_report(self, states: Mapping[str, GuestState]) -> None:
        """Each change of how the hub's read of the links names `own_ask_max_s` is logged once (`runner.workvm
        own_ask_max_s state=named`; a missing or unreadable figure as `state=missing|unreadable cause=decision_missing`:
        no state spares a VM its own ask then, so the device asks every VM itself, and says so; ADR-820 §4 and §5). A
        read without links names nothing to apply and changes nothing."""
        if not states:
            return
        faults = [found.own_ask_fault for found in states.values() if found.own_ask_fault is not None]
        state = faults[0] if faults else "named"
        if state != self.own_ask_seen:
            self.own_ask_seen = state
            cause = "" if state == "named" else " cause=decision_missing"
            self.deps.log(f"runner.workvm own_ask_max_s state={state}{cause}")

    async def _boundary_holds(self) -> bool:
        holds = self.deps.boundary_holds or self.deps.boundary_ok
        return await holds()

    async def guard_pass(self) -> list[str]:
        """No VM runs when the boundary no longer holds (spec 13 section 6.4; `Deps.boundary_holds`: a watcher missing
        only for a short time keeps them, HOT-57): every live VM is ended at once, all side by side. The VM of a session
        stays stopped with its disk (`_cut`) and starts again on the next call once the boundary holds
        (`_boundary_back`); a pool entry, a VM of `OWNED_SCOPES`, a new VM that never ran, and a VM of a slot this
        daemon cannot act as (`_beyond`, but none of a placement: `_left_to_the_hub`) are deleted. The time a stopped VM
        is kept (`idle_pass`) does not run meanwhile, since no session can use it: `stopped_at` moves along. Every other
        work VM that runs on the device - one whose row or pool entry could not be read or taken, one whose deletion
        failed, one without a row - ends by what Lima lists (`_guard_rest`). Returns the IDs of the VMs it ended. Once
        begun, the ending goes on to its end also when the guard is cancelled (`_to_the_end`, the daemon stops), and
        its tasks end last there (`TEARDOWN`): no VM is left running without the boundary."""
        if self.deps.settings.slots == 0 or await self._boundary_holds():
            return []
        stopped: list[str] = []
        removed: list[str] = []
        self.guarding = True
        try:
            try:
                await _to_the_end(asyncio.create_task(self._guard_all(stopped, removed), name=f"{TEARDOWN}guard"))
            finally:
                if stopped or removed:
                    self.deps.log(f"runner.workvm boundary_failed stopped={len(stopped)} deleted={len(removed)}")
            for vm in await _in_time(records.live(self.deps.db, "stopped")):
                await _in_time(records.update(self.deps.db, vm.id, expect=("stopped",), stopped_at=self.deps.now()))
        finally:
            self.guarding = False
        return stopped + removed

    async def _guard_all(self, stopped: list[str], removed: list[str]) -> None:
        """The ending of `guard_pass`, side by side. First every start of a work VM asked for so far is ended
        (`lima.end_starts`), whatever the store or Lima name of it, so none comes up later; one asked for from now on
        looks at the boundary itself (`started_since`). The pool entries are taken out before the live rows are read: an
        assignment turns an entry into a row in one transaction, so a VM assigned meanwhile is in one of the two. When
        one of the two reads fails or does not answer in time (`_in_time`), the VMs the other one named end all the
        same, the rest by what Lima lists (`_guard_rest`), then the failure goes on. A read of the live rows that is
        only slow goes on beside that, and the VMs it names then end as well (`_guard_late`): Lima may not have listed
        them. The endings are teardowns by name: the stop of the daemon gives them their time (`lifecycle`)."""
        taken: list[Pooled] = []
        live: list[WorkVm] = []
        marks = tuple({_mark(self.deps.lima_for(slot)) for slot in range(self.deps.settings.slots)})
        self.started_since = set()
        self.guard_rounds += 1
        end_starts(lambda name: name.startswith(marks))
        pooled = read = False
        reading: asyncio.Task[list[WorkVm]] | None = None
        try:
            try:
                pooled = await _in_time(self._take_pool(taken))
            finally:
                states = ("starting", "running", "stopping")
                reading = asyncio.create_task(records.live(self.deps.db, *states), name=f"{TEARDOWN}guard rows")
                await asyncio.wait({reading}, timeout=STORE_SECONDS)
                if reading.done():
                    live += reading.result()
                    read = True
        finally:
            named = {*(vm.lima_name for vm in live), *(entry.lima_name for entry in taken)}
            endings: dict[str, Coroutine[Any, Any, Any]] = {
                "ends": self._guard_ends(live, taken, stopped, removed),
                "rest": self._guard_rest(named, read=pooled and read),
            }
            if reading is not None and not reading.done():
                late = self._guard_late(reading, stopped, removed)
                endings["late"] = self._step("guard_pass", "late_rows", late)
            try:
                await asyncio.gather(
                    *(asyncio.create_task(work, name=f"{TEARDOWN}guard {name}") for name, work in endings.items())
                )
            finally:
                self.started_since = None
            if taken:
                self._wake()

    def _since(self, lima_name: str) -> bool:
        """The instance's start was asked for since the guard began (`started_since`)."""
        return self.started_since is not None and lima_name in self.started_since

    async def _guard_late(self, reading: asyncio.Task[list[WorkVm]], stopped: list[str], removed: list[str]) -> None:
        """The live rows came later than `STORE_SECONDS`: end the VMs they name as in time, for the rows that come
        within `HELD_SECONDS`; after that the next round reads them again."""
        try:
            await asyncio.wait({reading}, timeout=HELD_SECONDS)
            if not reading.done():
                raise TimeoutError
            await self._guard_ends(reading.result(), [], stopped, removed)
        finally:
            reading.cancel()

    async def _guard_rest(self, named: Collection[str], *, read: bool) -> None:
        """End every work VM Lima lists as running, or possibly running, that is not in `named`: `limactl stop -f`, its
        disk stays, and the slot pass or the sweep settles what it was. Its lock is not known here, so a start of it
        waits for the end (`_halt_ahead`), and one started since the guard began stays (`_since`). Cut off by the stop
        of the daemon, the slot's listing and ends are handed over as one call (`_end_rest`, `lima.drain`).

        `read` False: not every live row and pool entry is known, so any of these may be the VM of a session. Each
        writes its page cache first (`_flush`), and a slot Lima cannot list is asked again every `END_AGAIN_SECONDS`,
        for `HELD_SECONDS`: nothing else names its VMs."""

        async def end(slot: int, lima: Lima, name: str) -> None:
            if not read and not self._since(name):
                await self._flush(self._probe(Pooled(name, slot, "", 0, "ready", self.deps.now()), 0))
            if self._since(name):
                return
            outcome = "ended=true"
            try:
                await self._halt_ahead(lima, name)
            except LimaError as error:
                outcome = f"ended=false {failure(error)}"
            self.deps.log(f"runner.workvm boundary_rest slot={slot} instance={name} {outcome}")

        async def listed(lima: Lima) -> list[str]:
            until = time.monotonic() + HELD_SECONDS
            while True:
                try:
                    return await blocking(_rest, lima, named)
                except LimaError:
                    if read or time.monotonic() >= until:
                        raise
                await asyncio.sleep(END_AGAIN_SECONDS)

        async def slot_rest(slot: int) -> None:
            lima = self.deps.lima_for(slot)
            try:
                await asyncio.gather(*(end(slot, lima, name) for name in await listed(lima)))
            except asyncio.CancelledError:
                hand_over(_end_rest, lima, {*named, *(self.started_since or ())})
                raise

        await asyncio.gather(
            *(
                asyncio.create_task(self._step("guard_pass", f"slot={slot}", slot_rest(slot)), name=f"{TEARDOWN}{slot}")
                for slot in range(self.deps.settings.slots)
            )
        )

    async def _guard_ends(
        self, live: Sequence[WorkVm], taken: Sequence[Pooled], stopped: list[str], removed: list[str]
    ) -> None:
        """End these VMs side by side, each in a task of its own. An ending that is cut off itself (the daemon stops and
        waits no longer, `lifecycle`) hands its `limactl stop -f` over at once (`_cut_off`), unless the VM ended before
        (`_cut` takes it out of `left` then)."""
        every: list[WorkVm | Pooled] = [*live, *taken]
        left = {item.lima_name: item for item in every}

        async def end(item: WorkVm | Pooled) -> None:
            try:
                if isinstance(item, WorkVm):
                    ending = self._guard_one(item, left, stopped, removed)
                    await self._step("guard_pass", f"workvm_id={item.id}", ending)
                else:
                    await self._step("guard_pass", "pool_entry", self._guard_entry(item))
                left.pop(item.lima_name, None)
            finally:
                self._cut_off(left, item.lima_name)

        try:
            await asyncio.gather(
                *(asyncio.create_task(end(item), name=f"{TEARDOWN}{item.lima_name}") for item in every)
            )
        finally:
            for name in list(left):  # cut off before its task began
                self._cut_off(left, name)

    def _cut_off(self, left: dict[str, WorkVm | Pooled], lima_name: str) -> None:
        """The ending of a VM of `left` was cancelled with the daemon: end its processes without waiting for it
        (`lima.cut_off`, which the end of the daemon waits for). Its disk stays, its row is settled by the
        reconciliation at the next start of the daemon and a taken pool entry's instance deleted by the sweep. One
        started since the guard began stays (`_since`). Nothing is awaited here, so no cancel comes before it."""
        item = left.pop(lima_name, None)
        if item is None or self._beyond(item) or self._since(lima_name):
            return
        cut_off(self.deps.lima_for(item.slot), lima_name)
        self.deps.log(f"runner.workvm boundary_cut_off instance={lima_name}")

    async def _take_pool(self, taken: list[Pooled]) -> bool:
        """Take every entry out of the pool (`_take_out`); False when one could not be, so that no list names it."""
        entries = await records.pool(self.deps.db)
        return all([await self._step("guard_pass", "pool_entry", self._take_out(entry, taken)) for entry in entries])

    async def _take_out(self, entry: Pooled, taken: list[Pooled]) -> None:
        """Remove the entry; only the caller whose removal took the row deletes its instance (`_drop`). One started
        since the guard began, after the boundary came back, stays (`_since`)."""
        if self._since(entry.lima_name):
            return
        if await records.pool_remove(self.deps.db, entry.lima_name):
            taken.append(entry)

    async def _guard_entry(self, entry: Pooled) -> None:
        """End an entry the guard took out of the pool: deleted, or when Lima refuses that, at least stopped, and the
        sweep deletes it. Lima alone is asked, so a store that hangs since does not hold the round."""
        if not await self._delete_instance(entry, bases=False):
            await blocking(self.deps.lima_for(entry.slot).halt, entry.lima_name)

    async def _guard_one(
        self, vm: WorkVm, left: dict[str, WorkVm | Pooled], stopped: list[str], removed: list[str]
    ) -> None:
        """End one VM for the guard; counted only when it was really stopped or deleted (review of HOT-59). A VM that
        came up since its row was read (`came_up`) is no new one: a session may have written to it, so it is cut as
        every other one. The VM of a placement in a slot out of reach stays as it is (`_left_to_the_hub`): nothing here
        could end it, and its disk is the hub's to end."""
        if self._since(vm.lima_name) or self._left_to_the_hub(vm):
            return
        fresh = vm.state == "starting" and not self._resumed(vm) and vm.id not in self.came_up
        if fresh or vm.scope in OWNED_SCOPES or self._beyond(vm):
            if await self._end_and_delete(vm):
                removed.append(vm.id)
        elif await self._cut(vm, left):
            stopped.append(vm.id)

    async def _end_and_delete(self, vm: WorkVm) -> bool:
        """End a VM the guard deletes by force, then delete it; True when it was deleted. The end comes first, since the
        deletion may wait for the VM's lock or the store. An end Lima refuses is tried again beside the deletion, every
        `END_AGAIN_SECONDS`, one that was confirmed is not repeated. The round waits `HELD_SECONDS` for both together;
        an end that hangs (`_end_now`) and the deletion (`_deletion`) go on after it, and the next round takes them
        up."""
        until = time.monotonic() + HELD_SECONDS
        end = self._end_now(vm)
        await asyncio.wait({end}, timeout=HELD_SECONDS)
        deletion = self._deletion(vm)
        while not deletion.done() and (rest := until - time.monotonic()) > 0:
            if end.done() and not end.result():
                await asyncio.wait({deletion}, timeout=min(rest, END_AGAIN_SECONDS))
                end = end if deletion.done() else self._end_now(vm)
            else:
                pending = {deletion} if end.done() else {deletion, end}
                await asyncio.wait(pending, timeout=rest, return_when=asyncio.FIRST_COMPLETED)
        if deletion.done() and deletion.result():
            return True
        if end.done() and not end.result():  # the deletion failed or still waits: the VM does not run until then
            await asyncio.wait({self._end_now(vm)}, timeout=max(until - time.monotonic(), 0))
        return False

    def _end_now(self, vm: WorkVm) -> asyncio.Task[bool]:
        """The end by force of a VM the guard deletes (`_ended_ahead`) in a task of its own, or the one still under
        way: `limactl` may take minutes for it."""
        end = self.guard_ends.get(vm.id)
        if end is None or end.done():
            end = asyncio.create_task(self._ended_ahead(vm), name=f"{TEARDOWN}guard end {vm.id}")
            self.guard_ends[vm.id] = end
            end.add_done_callback(lambda _: self.guard_ends.pop(vm.id, None))
        return end

    async def _ended_ahead(self, vm: WorkVm) -> bool:
        """End the processes of a VM the guard deletes (`_halt_ahead`); False when Lima refused. A VM of a slot this
        daemon cannot act as (`_beyond`), or one started since the guard began (`_since`), is left alone."""
        if self._beyond(vm) or self._since(vm.lima_name):
            return True
        try:
            await self._halt_ahead(self.deps.lima_for(vm.slot), vm.lima_name)
        except LimaError as error:
            self.deps.log(f"runner.workvm halt_failed workvm_id={vm.id} {failure(error)}")
            return False
        return True

    def _deletion(self, vm: WorkVm) -> asyncio.Task[bool]:
        """The guard's deletion of the VM in a task of its own, or the one an earlier round began and that still waits;
        True when it deleted the VM. A failure is logged as that of a step (`_step`)."""

        async def delete() -> bool:
            gone: list[bool] = []

            async def step() -> None:
                gone.append(await self.delete(vm, reason="failed", ask=False))

            await self._step("guard_pass", f"workvm_id={vm.id}", step())
            return gone == [True]

        deletion = self.guard_deletions.get(vm.id)
        if deletion is None:
            deletion = asyncio.create_task(delete(), name=f"{TEARDOWN}guard {vm.id}")
            self.guard_deletions[vm.id] = deletion
            deletion.add_done_callback(lambda _: self.guard_deletions.pop(vm.id, None))
        return deletion

    @staticmethod
    def _resumed(vm: WorkVm) -> bool:
        """The `starting` row is the start of a stopped VM, whose disk may hold unsaved work: `stopped_at` stays set
        until it runs (`_start_stopped`). A new VM has none."""
        return vm.state == "starting" and vm.stopped_at is not None

    async def _cut(self, vm: WorkVm, left: dict[str, WorkVm | Pooled]) -> bool:
        """The network boundary fails: the VM loses its network and stops at once, its disk stays. True when it was
        stopped by this call. It is not looked through (`_unsaved`), which would keep it running for up to
        `unsaved.LOOK_SECONDS`, so whatever is in it counts as unsaved. It gets `FLUSH_SECONDS` to write its page cache
        to its disk, then its processes on the host end, and with them its network (`_halted`); from then on it is no
        longer in `left`. One that still runs then stays `stopping`, and the next round tries again. When a step before
        that fails (the store is away, or does not answer in time), its page cache is written and its processes end all
        the same, still under the VM's lock: after it the VM may have been started again. One started since the guard
        began, after a stop that held the lock, stays (`_since`)."""
        lock = self._lock(vm.id)
        flush = await self._lock_to_end(vm, lock)
        if flush is None:
            return False
        try:
            if self._since(vm.lima_name):
                return False
            try:
                if not await self._cut_down(vm, left, flush=flush):
                    return False
            except Exception:
                if vm.lima_name in left:
                    await self._halted(vm, flush=flush)
                raise
        finally:
            lock.release()
        self._wake()
        self.deps.log(f"runner.workvm stopped workvm_id={vm.id} reason=failed unsaved={unsaved.NOT_LOOKED}")
        return True

    async def _lock_to_end(self, vm: WorkVm, lock: asyncio.Lock) -> bool | None:
        """Take the VM's lock for its end: True when its page cache is still to be written, False when that was done or
        it needs none (only starting, and not up since: `came_up`). None without the lock: the VM was started again
        since the guard began (`_since`), also while this waits, or the lock stayed held for `HELD_SECONDS` more, and
        the next round goes on with it. A start or stop in progress may hold the lock for minutes, and the VM would run
        without the boundary meanwhile: it is ended by force first (`_halt_ahead`). Before that a VM that ran - also one
        in the middle of its stop, which may still look through it (`stop`) - gets `FLUSH_SECONDS`: `LOCK_SECONDS` for a
        short use of the lock to end by itself, then the write of its page cache."""
        flush = vm.state != "starting" or vm.id in self.came_up
        if lock.locked():
            if flush:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(FLUSH_SECONDS):
                        with contextlib.suppress(TimeoutError):
                            async with asyncio.timeout(LOCK_SECONDS):
                                await lock.acquire()
                                return True
                        await self._flush(vm)
                flush = False
            if not self._since(vm.lima_name):
                with contextlib.suppress(LimaError):  # tried again under the lock (`_halted`)
                    await self._halt_ahead(self.deps.lima_for(vm.slot), vm.lima_name)
        until = time.monotonic() + HELD_SECONDS
        while not self._since(vm.lima_name) and time.monotonic() < until:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(LOCK_SECONDS):
                    await lock.acquire()
                    return flush
        return None

    async def _flush(self, vm: WorkVm) -> None:
        """Let the VM write its page cache to its disk, for at most `FLUSH_SECONDS`; one that does not answer (`silent`)
        is not asked. Best effort: no failure holds up the end of the VM."""
        if vm.id in self.silent:
            return
        with contextlib.suppress(Exception):
            async with asyncio.timeout(FLUSH_SECONDS):
                await self.deps.shell_for(vm)(["sudo", "-n", "sync"], stdin=None, timeout=FLUSH_SECONDS, limit=4096)

    async def _halt_ahead(self, lima: Lima, name: str) -> None:
        """`limactl stop -f` without the VM's lock; a start of the VM from now on waits for its end
        (`_boundary_or_stopped`), so it never meets one, also when two ends of it are under way. Nothing is awaited
        between the caller's look (`_since`) and the mark."""
        ending = asyncio.Event()
        endings = self.ahead.setdefault(name, set())
        endings.add(ending)
        try:
            await settled(lima.halt, name)
        finally:
            endings.discard(ending)
            if not endings:
                del self.ahead[name]
            ending.set()

    async def _cut_down(self, vm: WorkVm, left: dict[str, WorkVm | Pooled], *, flush: bool) -> bool:
        """The steps of `_cut`, under the VM's lock; `flush`: its page cache is still to be written (`_lock_to_end`). A
        VM whose deletion failed meanwhile only loses its processes, and the sweep deletes it."""
        current = await _in_time(
            records.update(self.deps.db, vm.id, expect=("starting", "running", "stopping"), state="stopping")
        )
        if current is None:
            found = await _in_time(records.get(self.deps.db, vm.id))
            if found is not None and found.state == "deleting":
                await self._halted(vm)
            return False
        if not await self._halted(vm, flush=flush):
            return False
        left.pop(vm.lima_name, None)
        await self._settle_runs(current, ended=Ended(vm.id, vm.task_id, "stopped", "failed"), ask=False)
        self.nothing_unsaved.discard(vm.id)
        ended = await _in_time(
            records.update(self.deps.db, vm.id, expect=("stopping",), state="stopped", stopped_at=self.deps.now())
        )
        return ended is not None  # None: a start that found its row taken deleted the VM meanwhile (`_boot`)

    async def session_ended(self, session: LocalSession, *, reason: str = "session_ended") -> None:
        """Its session VM goes; the task VM goes when no other session of the task is active (decision 8); `reason`
        is `task_closed` when the session ended because its task was closed. Its test runs are cancelled by the
        observer (`testrun.TestRuns.cancel`). An implicit start of its session scope still in flight is cancelled
        (`_cancel_starts`) and a kept start failure of that scope forgotten - for the task scope too when no other
        session of the task is active - before the VMs go. While a session of the task ends for a move (`ending`), the
        task VM stays as long as a job runs in it: another session may have ended after the VM was judged to stay, so
        nobody asked it for its jobs. The slot pass ends it once none runs (`_release_unneeded`)."""
        try:
            await self._leave_own_scope(session)  # also a subagent's own scope (it has no `own_scope` entry)
            self.forget_places(session.id)
            own = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=session.id)
            if own is not None:
                await self.delete(own, reason=reason)
            if not await records.stays(self.deps.db, session.task_id, without=[session.id], ending=True):
                while ("task", session.task_id) in self.starting:
                    await self._cancel_starts([("task", session.task_id)])
                self.start_failed.pop(("task", session.task_id), None)
                self.forget_places(session.task_id)
                task_vm = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=None)
                if task_vm is not None:
                    await self._end_task_vm(task_vm, reason)
        finally:
            self.end_withdrawn([session.id])

    async def _end_task_vm(self, vm: WorkVm, reason: str) -> None:
        """The task VM goes with the last session of its task (`session_ended`)."""
        if reason != "session_ended" or not await self._held_for_jobs(vm):
            await self.delete(vm, reason=reason)
        elif not await self._delete_without_job(vm):
            self.deps.log(f"runner.workvm kept_for_job workvm_id={vm.id} task_id={vm.task_id}")

    async def ending_with(self, session: LocalSession, *below: LocalSession) -> list[WorkVm]:
        """The VMs the end of `session` and of the sessions `below` it, which end with it, deletes (`session_ended`,
        read only): their session VMs, and the task VM when no other session of the task stays. One that is `stopping`
        does not stay: it may end before the teardown of `session`, which then is the last one and deletes the task VM.
        Asked before a resting child is ended for a move of its workgroup VM (`subagents.turns.Turns.release`): a job
        running in one of them would end with the child."""
        ending = [session, *below]
        owns = [await records.for_scope(self.deps.db, task_id=one.task_id, session_id=one.id) for one in ending]
        found = [own for own in owns if own is not None]
        if not await records.stays(self.deps.db, session.task_id, without=[one.id for one in ending]):
            task_vm = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=None)
            if task_vm is not None:
                found.append(task_vm)
        return found

    def under_way(self, session_ids: Collection[str], vms: Sequence[WorkVm]) -> bool:
        """A job of this daemon runs for one of the sessions or in one of the VMs, or may start any moment: a call that
        starts one is under way for one of them (`job_calls`), or a start of its own scope or a request of it is in
        flight. Without a wait, so nothing begins between this look and the next step of the caller
        (`subagents.turns.Turns`)."""
        vm_ids = {vm.id for vm in vms}
        return (
            any(run.identity.session_id in session_ids or run.workvm_id in vm_ids for run in self.runs.values())
            or any(self.job_calls[one] or ("session", one) in self.starting for one in session_ids)
            or any(waiter.session_id in session_ids for waiter in (*self.queue, *self.hub_calls.values()))
            or self.calls_in(vms)
        )

    def end_begins(self, task_id: str, session_ids: Collection[str]) -> None:
        """The sessions of the task end for a move of their workgroup VM (`ending`), from the look that found no job
        (`under_way`) without a wait in between, until each of them ended (`session_ended`, `_forget_ended`) or stays
        after all (`end_withdrawn`)."""
        self.ending.update(dict.fromkeys(session_ids, task_id))
        for session_id in session_ids:
            self.unsure.pop(session_id, None)  # this end decides now

    async def end_marks(self, task_id: str, session_ids: Collection[str]) -> None:
        """Write the hold of an end that began (`end_begins`) on the rows of the VMs it concerns (`records.mark`),
        before anything of the end is done: a daemon that restarts meanwhile knows nothing of `ending`, and its teardown
        or slot pass asks these VMs for jobs all the same (`_held_for_jobs`). The slot pass takes the mark off once no
        end is under way and a session that stays may use the VM (`_release_unneeded`), one step at a time with this
        one (`marking`), so it never takes off the mark of an end that began since its look."""
        async with self.marking:
            await records.mark(self.deps.db, task_id, session_ids)

    def end_withdrawn(self, session_ids: Collection[str]) -> None:
        """The sessions leave `ending`: their end did not begin and they stay as they were (`end_begins`), or it is
        over (`session_ended`)."""
        for session_id in session_ids:
            self.ending.pop(session_id, None)
            self.unsure.pop(session_id, None)

    def end_unsure(self, child_id: str, session_ids: Collection[str]) -> None:
        """Nobody could read whether the end of the child began: the sessions that would end with it start no job until
        the slot pass read the child's row (`_settle_unsure`)."""
        self.unsure.update(dict.fromkeys(session_ids, child_id))

    async def _cancel_starts(
        self, keys: Sequence[tuple[str, str]], *, reason: str | None = None, given_up: bool = True
    ) -> list[Starting]:
        """Cancel the implicit starts in flight of these scopes and wait until each has ended: a cancelled start tears
        down what it left (`_end_start`, one `deleted` event, with `reason` when given, else `failed`) and keeps no
        failure (`_start_done`). Returns the starts this call cancelled - not one already being cancelled, which it only
        waits for."""
        starts = [start for key in keys if (start := self.starting.get(key)) is not None]
        cancelled = [start for start in starts if not start.task.cancelling()]
        for start in cancelled:
            start.ended = reason
            start.given_up = given_up  # False only for a start resized by `_implicit`
            start.task.cancel()
        if starts:
            await asyncio.wait([start.task for start in starts])
        return cancelled

    async def left_over(self) -> list[WorkVm]:
        """The live VMs at the start of the daemon (taken before the test-run reconciliation, `tasks.py`), taken once
        per daemon: a restart of the daemon task after a failure gets the same list again, never the VMs sessions
        started since - those are no leftover of the old daemon (HOT-59: a task restart took the `starting` rows of
        starts in flight for starts the restart cut off and deleted them while they cloned)."""
        if self.left is None:
            self.left = await records.live(self.deps.db)
        return list(self.left)

    # -- a move of the task off this device (ADR-631 sections 3 and 6, `prompts.release`) -----------------------------

    def vm_lock(self, workvm_id: str) -> asyncio.Lock:
        """The VM's lock (`_lock`): a release decision takes it only when it is free, never waiting."""
        return self._lock(workvm_id)

    async def task_vms(self, task_id: str) -> list[WorkVm]:
        """The live work VMs of the task's sessions on this device, of every scope, wherever the VMs run."""
        return [vm for vm in await records.every(self.deps.db) if vm.task_id == task_id]

    def in_flight(self, task_id: str, session_ids: Collection[str]) -> bool:
        """A start of the task in flight: a request of the task in the queue (waiting, or granted and booting), or an
        implicit start of its task scope or of the own scope of one of `session_ids`."""
        return any(waiter.task_id == task_id for waiter in (*self.queue, *self.hub_calls.values())) or any(
            key == ("task", task_id) or (key[0] == "session" and key[1] in session_ids) for key in self.starting
        )

    def waiting(self, task_id: str, session_id: str | None = None) -> list[Waiter]:
        """The requests of the task that wait in the queue for their slot (not granted yet); with `session_id` only
        those of that session - a `workvm.request`, `browser.open`, the implicit start of a call or the start of its
        stopped VM (a cut takes only the main session's own start, ADR-631 section 6)."""
        return [
            waiter
            for waiter in (*self.queue, *self.hub_calls.values())
            if waiter.task_id == task_id and not waiter.granted and session_id in (None, waiter.session_id)
        ]

    def booting(self, task_id: str) -> bool:
        """A request of the task that got its slot and clones or boots now: it no longer waits."""
        return any(waiter.task_id == task_id and waiter.granted for waiter in self.queue)

    def calls_in(self, vms: Sequence[WorkVm]) -> bool:
        """A tool call is in progress in one of the VMs (`calls`)."""
        return any(self.calls[vm.id] for vm in vms)

    async def jobs_running(self, vms: Sequence[WorkVm]) -> bool:
        """A job runs in one of the running VMs - also one started with `wait_seconds` 0 after its turn (`_busy`: an
        unreadable answer and a list that may leave a job out count as running). All VMs are asked at once: callers
        bound the whole question."""
        return any(await asyncio.gather(*(self._busy(vm) for vm in vms)))

    async def withdraw(self, task_id: str, session_ids: Collection[str]) -> list[Waiter]:
        """Take the starts of the task out of the queue for the cut of its turn (ADR-631 section 6 step 3.3), called
        without any VM lock held: every implicit start of the task scope or of the own scope of one of `session_ids` is
        cancelled - also one that left the queue meanwhile and clones or boots; `_cancel_starts` waits for its end, and
        its teardown deletes a VM row it left under that VM's lock (teardown reason `session_ended`) -, every other
        request of the task - a `workvm.request`, `browser.open` or the start of a stopped VM - ends `device_short`:
        a waiting one at its next look (`_queued`; one withdrawn while it looked gives back what it took,
        `_give_back`), one that got its slot meanwhile once its start ended (`_withdrawn_meanwhile`), so its operation
        fails with it. Their places in the admission and the queue go to the others at once, and so do the places a
        time-out of the task or of one of `session_ids` kept (`Place`, `forget_places`): the turn moves to another
        device, and a request there or a later one here starts at the back. Returns those other requests; each sets
        `left` once it is out."""
        found = [waiter for waiter in (*self.queue, *self.hub_calls.values()) if waiter.task_id == task_id]
        keys = [
            key for key in self.starting if key == ("task", task_id) or (key[0] == "session" and key[1] in session_ids)
        ]
        implicit = {self.starting[key].ticket for key in keys}
        plain = [waiter for waiter in found if waiter.ticket not in implicit]
        for waiter in plain:
            waiter.withdrawn = True
        if plain:
            self._wake()
        if plain or keys:
            self.deps.log(f"runner.workvm withdrawn task_id={task_id} requests={len(plain)} starts={len(keys)}")
        if keys:
            await self._cancel_starts(keys, reason="session_ended")
        # after the cancelled starts ended: none of them keeps its place (only a resized one does, `_resized`)
        self.forget_places(task_id, *session_ids)
        return plain

    async def _still_starting(self, vm: WorkVm) -> bool:
        """The row the slot pass read `starting` before its listing (`slot_pass`) is still `starting` now and no start
        of it is in flight here: only then was its start interrupted. Lima lists every slot in a thread, which takes
        seconds on a busy device; a start that ended meanwhile left the queue (`_leave`) with the VM `running`, so the
        snapshot alone would tear down a VM that just started - the `vm_lost` of a CI check whose job had begun, and the
        failed volume of its sibling started in the same tick (2026-12-14, ci.job audit: both checks of one head ended
        together 22 s after their start)."""
        current = await records.get(self.deps.db, vm.id)
        return current is not None and current.state == "starting" and not self._busy_here(current)

    def _busy_here(self, vm: WorkVm) -> bool:
        """This daemon works on the VM now: a start of it is in flight (`_start_in_flight`) or its lock is held."""
        return self._start_in_flight(vm) or self._lock(vm.id).locked()

    def _start_in_flight(self, vm: WorkVm) -> bool:
        """A start of the VM is in flight in this daemon: an implicit start (`starting`), a start that waits in the
        queue or boots (`queue`: an explicit `workvm.request` from its row on, a resume), a start until its caller has
        the VM (`resuming`: a resume after it left the queue, until a call counts itself or a request has the running
        VM; a call waiting in `_implicit`, until it counts itself), or an explicit `workvm.request` of the VM's scope
        that obtains a new VM, until it answered (`requesting`: also a pool VM it was handed and after it left the
        queue)."""
        return (
            any(start.vm.id == vm.id for start in self.starting.values())
            or any(waiter.workvm_id == vm.id for waiter in self.queue)
            or self.resuming[vm.id] > 0
            or self.requesting[_scope_key(vm)] > 0
        )

    @contextlib.contextmanager
    def _resuming(self, workvm_id: str) -> Iterator[None]:
        """Mark a start of the VM in flight until its caller has it (`resuming`, `_start_in_flight`) while the block
        runs."""
        self.resuming[workvm_id] += 1
        try:
            yield
        finally:
            self.resuming -= Counter({workvm_id: 1})

    @contextlib.contextmanager
    def _requesting(self, key: tuple[str, str]) -> Iterator[None]:
        """Mark an explicit `workvm.request` of the scope `key` that obtains a new VM in flight (`requesting`,
        `_start_in_flight`) while the block runs."""
        self.requesting[key] += 1
        try:
            yield
        finally:
            self.requesting -= Counter({key: 1})

    async def reconcile(self, left: Sequence[WorkVm] | None = None) -> None:
        """After a restart of the runner the work VMs of the sessions go on (HOT-42): every VM `left` over from before
        the restart (default: every live VM) is taken up again as Lima finds its instance (`_adopt`): a running one
        stays running with its jobs and files, a stopped one stays stopped with its disk, and one the hub placed here
        is stopped with its disk until the hub's list judges it (`placed_target`). Deleted (`restart`) are only
        the VMs whose owner went with the old daemon (browser and login VMs, and the VM of a test run or CI check that
        does not go on, `kept_runs`), the start of a new VM or a deletion the restart cut off (the cut start of a
        stopped VM keeps it, `_resumed`), a VM whose instance is gone, and a VM of a slot beyond the daemon's count
        (HOT-57: marked deleted without Lima when `workvm install` retired the slot, `_retired`; otherwise
        kept `deleting` with its RAM counted until a daemon that has the slot again deletes it, `_remove`; one of a
        placement is not deleted but left to the hub's word, `_out_of_reach`). A VM a session obtained while the
        test-run reconciliation kept the logs of the runs is not in `left` and stays; own `wvm-` instances without a
        live row are deleted. Requests that waited for a slot before the restart are gone with their operations' turns:
        their mirror rows are removed.

        A VM this daemon works on now (`_busy_here`: a start in flight, a held lock) is never touched, and one VM or
        instance that fails is logged with its place and the next one follows (`_step`, HOT-59). Each VM is judged by
        its row as it is now (one deleted meanwhile is skipped). When every VM was settled `reconciled` is set: a
        restart of the daemon task does not reconcile again. A VM whose step failed stays the leftover (`left`) and
        the daemon task tries it again in its next round (`tasks.run_workvm`), so a real leftover never stays.

        While the volume of the slot homes is not in place nothing is judged (`reconcile_held
        cause=volume_not_in_place`, as `slot_pass`): Lima lists no instance then, and every leftover would be deleted
        with its jobs; the leftovers stay `left` and the next round tries again. The hold reads the cached answer, so
        the slots of every leftover are listed first, and the leftovers' deletions follow one fresh look per pass and
        only when no look found the volume away since the listing began (`volume_gone`, `_take_up`); the orphans
        follow a look of their own (`_delete_orphans`)."""
        if await self.volume_away():
            self.left = list(await records.live(self.deps.db) if left is None else left)
            self.reconciled = False
            if not self.reconcile_held:
                self.reconcile_held = True
                self.deps.log("runner.workvm reconcile_held cause=volume_not_in_place")
            return
        self.reconcile_held = False
        if not self.pool_cleared:  # once: a retry never drops the pool entries this daemon made since
            if cleared := await records.wait_clear(self.deps.db, keep=[waiter.ticket for waiter in self.queue]):
                self.deps.log(f"runner.workvm waits_cleared count={cleared}")
            for entry in await records.pool(self.deps.db):
                await self._step("reconcile", "pool_entry", self._drop(entry))
            for slot in range(self.deps.settings.slots):
                await self._step("reconcile", f"templates slot={slot}", self._clear_templates(slot))
            self.pool_cleared = True
        leftovers = list(await records.live(self.deps.db) if left is None else left)
        evidence = self.evidence()  # every listing before the first deletion: one look decides for all of them
        listed: dict[int, dict[str, str] | None] = {}
        for slot in sorted({vm.slot for vm in leftovers if not self._beyond(vm)}):  # HOT-57: no Lima beyond the count
            listed[slot] = await self._statuses(slot)
        # the slots listed again at once right after the look, before any deletion of the pass (`volume_gone`)
        evidence.slots = {
            vm.slot for vm in leftovers if (found := listed.get(vm.slot)) is not None and vm.lima_name not in found
        }
        failed: list[WorkVm] = []
        for vm in leftovers:
            current = await records.get(self.deps.db, vm.id)
            if current is None or current.state == "deleted":
                continue
            if self._busy_here(current):  # this daemon works on it now: judged again in the next round
                failed.append(current)
                continue
            statuses = None if self._beyond(current) else listed.get(current.slot)  # never taken up again beyond
            take = self._take_up(current, statuses, failed, evidence)
            if not await self._step("reconcile", f"workvm_id={vm.id}", take):
                failed.append(current)
        await self._delete_orphans("reconcile")
        self.left = failed
        self.reconciled = not failed
        # an outdated work image is named at every start of the daemon (HOT-60); never the end of the reconciliation
        await self._step("reconcile", "image_check", self.image_check())

    async def _take_up(
        self, vm: WorkVm, statuses: dict[str, str] | None, held: list[WorkVm], evidence: Evidence
    ) -> None:
        """Take one leftover VM up again, or delete it: reason `restart`, or for a deletion the restart cut off the
        reason it was begun with (the sweep keeps it the same way). A VM of a slot beyond the daemon's count is never
        taken up again (HOT-57, `_remove`), and one of a placement there stays (`_out_of_reach`). A deletion follows a
        fresh look at the volume only, and only when the volume stayed in place since the listing (`evidence`) began
        (`volume_gone`, which lists the slots of `evidence.slots` again right after that look, whichever leftover asks
        first - an older run or browser VM too); a VM deleted only because the listing lacked its instance also only
        when its slot listed again after that look lacks it and the volume stayed in place during that second listing
        (`instance_gone`). Else the VM stays a leftover (`held`) for the next round."""
        if self._left_to_the_hub(vm) and self._adoptable(vm):
            await self._out_of_reach(vm)
            return
        if not self._beyond(vm) and await self._adopt(vm, statuses):
            return
        if not self._beyond(vm) and self._adoptable(vm):  # not taken up: the listing lacks its instance
            gone = await self.instance_gone("reconcile", vm, evidence)
        else:
            gone = not await self.volume_gone("reconcile", f"workvm_id={vm.id}", evidence)
        if not gone:
            held.append(vm)
            return
        reason = await records.delete_reason(self.deps.db, vm.id) if vm.state == "deleting" else None
        await self.delete(vm, reason=reason or "restart")

    async def _out_of_reach(self, vm: WorkVm) -> None:
        """A restart finds the VM of a placement in a slot it cannot act as (`_left_to_the_hub`): Lima is not asked, a
        stopped one stays `stopped`, and any other is `stopping`, since its end is not confirmed (its RAM stays counted,
        no call and no pass uses it). `placed_target` judges it with the hub's list like every other one; `deleting`
        only follows the hub's word. A daemon that has the slot again takes it up (`_adopt`) or deletes it then."""
        state = "stopped" if vm.state == "stopped" else "stopping"
        await records.update(self.deps.db, vm.id, expect=(vm.state,), state=state, **self._placed_stop(vm))
        self.placed_left = True
        self._note_unavailable(vm)

    async def _statuses(self, slot: int) -> dict[str, str] | None:
        """Lima's status of every instance of the slot; None when Lima cannot list them now."""
        try:
            instances = await blocking(self.deps.lima_for(slot).list)
        except LimaError as error:
            self.deps.log(f"runner.workvm list_failed slot={slot} {failure(error)}")
            return None
        except Exception as error:  # HOT-59: an unreadable slot, never the end of the task
            self.deps.log(f"runner.workvm list_failed slot={slot} {self._unexpected(error)}")
            return None
        return {instance.name: instance.status for instance in instances}

    async def instance_running(self, vm: WorkVm) -> bool | None:
        """Whether Lima lists the VM's instance as running; None when its slot cannot be listed now or lies beyond the
        daemon's count."""
        statuses = None if self._beyond(vm) else await self._statuses(vm.slot)
        return None if statuses is None else statuses.get(vm.lima_name) == "Running"

    def _adoptable(self, vm: WorkVm) -> bool:
        """A leftover that is taken up again while its instance exists (`_adopt`); the others go in any case. A placed
        VM is taken up only when its row names its placement: the hub may have stopped that one while this device was
        away, so only its list says whether the disk goes (`placed_target`, "After a restart"). A `starting` one only
        when it was a stopped VM before (`_resumed`): its disk may hold unsaved work. The VM of a test run or a CI
        check goes on with it (`kept_runs`)."""
        if vm.id in self.kept_runs:
            return vm.state == "running"
        if vm.scope in OWNED_SCOPES or (vm.scope == PLACED_SCOPE and vm.placement is None):
            return False
        return vm.state in ("running", "stopped", "stopping") or self._resumed(vm)

    async def _adopt(self, vm: WorkVm, statuses: dict[str, str] | None) -> bool:
        """Whether a VM left over from before a restart is taken up again (`reconcile`); a running VM whose instance
        no longer runs is taken up as stopped (disk kept), or as `stopping` while Lima names neither `Running` nor
        `Stopped` (`Broken`): the slot pass or the next use ends it first. With an unreadable slot (`None`)
        a running or stopped VM is kept as it is; the slot pass settles it once Lima answers. A placed VM that still
        runs is stopped here: what ran in it was known to the former daemon only, so nothing goes on in it. The restart
        is the last use of one that ran, which tells it from one the device had stopped before
        (`placed_target.PlacedTarget._asked`), also while its slot cannot be read. While that stop fails its row
        keeps `stopped_at`, so its keep time counts from here."""
        if not self._adoptable(vm):
            return False
        placed = self._placed_stop(vm)
        self.placed_left |= bool(placed)
        if statuses is None:
            if placed:
                await records.update(self.deps.db, vm.id, expect=(vm.state,), **placed)
            self.deps.log(f"runner.workvm adopted workvm_id={vm.id} state={vm.state} instance=unknown")
            return True
        status = statuses.get(vm.lima_name)
        if status is None:
            return False
        if vm.id in self.kept_runs and status != "Running":  # its job is gone: the VM goes, its run ends `vm_lost`
            self.kept_runs.discard(vm.id)
            return False
        state = "stopped"
        if vm.state != "stopped" and status != STOPPED:
            state = "running" if status == "Running" else "stopping"
        # the VM keeps its real last use: a VM idle before the restart gives its slot back as it would have without
        # the restart, instead of holding it for another `decisions.idle.workvm_s` while every waiting request comes
        # back at once (owner, 2026-12-03: the queue of up to six minutes after the restart of release 48)
        fields: dict[str, Any] = {"state": state}
        if placed:
            fields |= placed
        elif state == "stopped" and vm.state != "stopped":
            fields["stopped_at"] = self.deps.now()
        elif state == "running":
            fields["stopped_at"] = None  # the start of a stopped VM the restart cut off, and that ended well
        # one conditional update: a row this daemon changed since the look (a start, stop or deletion that ended in
        # between) is left as it is (review of HOT-59)
        changed = await records.update(self.deps.db, vm.id, expect=(vm.state,), **fields)
        if changed is None:
            self.deps.log(f"runner.workvm adopted workvm_id={vm.id} state=changed")
            return True
        self.deps.log(f"runner.workvm adopted workvm_id={vm.id} state={state}")
        if placed and state == "running":
            await self.stop(changed, reason="restart")
        return True

    def _placed_stop(self, vm: WorkVm) -> dict[str, Any]:
        """What a restart writes into the row of a placed VM (`_adopt`, `_out_of_reach`), nothing for any other: the
        time of its stop, and for one that ran the same time as its last use. One without a stop ran since the hub last
        named a time for its disk, so that time is over: a runner of before `kept_until` clears none at a resume. That
        no `started` was sent is known to the former daemon only: one of before `disk_proof` may have sent it since."""
        if vm.scope != PLACED_SCOPE:
            return {}
        proof = {"disk_proof": None} if vm.disk_proof == records.UNSTARTED else {}
        if vm.stopped_at is not None:
            return {"stopped_at": vm.stopped_at, **proof}
        now = self.deps.now()
        ran = {"last_used_at": now} if vm.state == "running" else {}
        return {"stopped_at": now, "kept_until": None, **proof, **ran}

    async def _instances(self, slot: int, lima: Lima) -> tuple[list[Instance] | None, LimaError | None]:
        """The slot's instances, or None (logged) when they cannot be listed, so one broken slot never stops the
        reconciliation or the sweep (and with it the daemon task, HOT-25); with Lima's own failure, if any."""
        try:
            return await blocking(lima.list), None
        except LimaError as error:
            self.deps.log(f"runner.workvm list_failed slot={slot} {failure(error)}")
            return None, error
        except Exception as error:  # the slot is left alone this time (HOT-59)
            self.deps.log(f"runner.workvm list_failed slot={slot} {self._unexpected(error)}")
            return None, None

    def _alarm_line(self, text: str) -> None:
        """A line of the passes' alarm, written through the log of the deps at the time it is raised."""
        self.deps.log(text)

    @staticmethod
    def _unexpected(error: BaseException) -> str:
        """The log text of a failure outside Lima's own that a pass caught (`failplace.describe`), noted for the alarm
        of the running pass (`failplace.note`, `PassAlarm`; HOT-59)."""
        return note(error)

    async def _step(self, step: str, subject: str, work: Awaitable[Any]) -> bool:
        """One step of a pass for one VM, pool entry or instance (HOT-59): an unexpected failure is logged with its
        place (`runner.workvm step_failed step=<pass> <subject> error= at=`, `failplace.describe`) and the pass goes
        on with the next one, so no single VM or instance ends the daemon task. Each failure is counted
        (`step_failures`): a series of them is the alarm `agent-runner-workvm-steps-failing`. False when it failed."""
        try:
            await work
        except Exception as error:
            self.step_failures += 1
            self.deps.log(f"runner.workvm step_failed step={step} {subject} {self._unexpected(error)}")
            return False
        return True

    async def _delete_orphans(self, step: str) -> int:
        """Delete every own `wvm-` instance of a slot that has neither a live row nor a pool entry; one failure is
        logged and the next instance follows. Returns the number deleted.

        The slots are listed first and the names read after: a start inserts its row (or pool entry) with its random
        name before it clones, so an instance in the listing either has its row by the time the names are read or
        never gets one - a clone in flight is never taken for an orphan (review of HOT-59: the names were read before
        the listing, and the wrapper's removal of an interrupted clone would have removed the directory a running
        `limactl clone` wrote into). The pool entries are read before the rows: an assignment turns an entry into a row
        in one transaction, so its name is in one of the two reads. No lock is held, so starts and the admission of
        workgroup VMs never wait for the listings. When Lima fails on every slot, that failure is noted for the alarm of
        the pass (`failplace.note`). The orphans go only after a fresh look at the volume of the slot homes, taken once
        there is one, and only when no look found it away since the listing began (`volume_gone`); an orphan is
        decided on a row that is absent, not on an instance, so no second listing is needed: it was listed.

        In the same listing the clone base of every work image `image build` retired (`image.base_suffix`, HOT-60) is
        deleted - `base_deleted` / `base_delete_failed` (tried again in the next pass), never counted as an orphan -
        unless a live row or pool entry still names that image, and under the slot's base lock (`_base_lock`): a start
        that inserted its row since has cloned by then, or finds no base and makes a new one (`_clone`). A base is
        decided on a retired image, not on an absent row, so it needs no look at the volume: an instance the listing
        named is deleted, and one the volume took out of sight is not listed. A listed slot without a row or pool entry
        that still has a base (a deletion that failed or was cut off) loses it as well (`_end_bases`, which looks at
        the rows again under the slot's base lock)."""
        evidence = self.evidence()
        listed: list[tuple[int, Lima, list[Instance]]] = []
        refused: list[LimaError] = []
        for slot in range(self.deps.settings.slots):
            lima = self.deps.lima_for(slot)
            instances, error = await self._instances(slot, lima)
            if instances is not None:
                listed.append((slot, lima, instances))
            elif error is not None:
                refused.append(error)
        if refused and not listed:
            note(refused[-1])
        pool = await records.pool(self.deps.db)
        live = await records.live(self.deps.db)
        known = {entry.lima_name for entry in pool} | {vm.lima_name for vm in live}
        in_use = {entry.image for entry in pool} | {vm.image for vm in live}
        bases = {image.base_suffix(name) for name in await records.retired_images(self.deps.db) if name not in in_use}
        held = {entry.slot for entry in pool} | {vm.slot for vm in live}
        orphans: list[tuple[int, Lima, str]] = []
        for slot, lima, instances in listed:
            marker = lima.prefix + "wvm-"
            # also for a slot without a VM: in self mode every slot lists the one Lima home with the VMs of all slots
            orphans += [(slot, lima, i.name) for i in instances if i.name.startswith(marker) and i.name not in known]
            if slot not in held:
                if any(instance.name.startswith(lima.prefix + image.BASE_PREFIX) for instance in instances):
                    await self._end_bases(slot)
                continue
            for instance in instances:
                if instance.name.startswith(lima.prefix) and instance.name[len(lima.prefix) :] in bases:
                    async with self._base_lock(slot):
                        await self._delete_orphan(step, slot, lima, instance.name, kind="base")
        if not orphans or await self.volume_gone(step, f"orphans={len(orphans)}", evidence):
            return 0
        deleted = 0
        for slot, lima, name in orphans:
            deleted += await self._delete_orphan(step, slot, lima, name)
        return deleted

    async def _delete_orphan(self, step: str, slot: int, lima: Lima, name: str, kind: str = "orphan") -> int:
        """Delete one instance of the slot (`kind`: `orphan`, or `base` of a retired image); 1 when it was deleted."""
        try:
            if not await settled(lima.delete, name):  # a base: under its slot's base lock
                return 0  # gone meanwhile: nothing was deleted here
        except LimaError as error:
            self.deps.log(f"runner.workvm {kind}_delete_failed slot={slot} {failure(error)}")
            return 0
        except Exception as error:
            self.step_failures += 1
            self.deps.log(f"runner.workvm step_failed step={step} slot={slot} {self._unexpected(error)}")
            return 0
        self.deps.log(f"runner.workvm {kind}_deleted slot={slot}")
        return 1

    # -- tool calls --------------------------------------------------------------------------------------------

    async def call(self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """The result of one tool call (raises `CallFailed` for a tool error). `workvm_output` and `workvm_kill` of a
        job that ended with its VM (`lost_jobs`, a job of the caller's task) answer `not_found` with why (`JOB_ENDED`)
        instead of "no work VM" or "no such job". A call that may start a job is counted for its session from here on
        (`job_calls`), and refused once the session ends for a move (`ending`)."""
        if tool == "workvm_status":
            return await self._status(session)
        if tool in IMPLICIT_TOOLS:
            if session.id in self.ending:
                raise CallFailed("unavailable", SESSION_ENDING)
            self.job_calls[session.id] += 1
            try:
                return await self._call(env, session, tool, arguments)
            finally:
                self.job_calls -= Counter({session.id: 1})  # drops the entry at zero
        if tool not in ("workvm_output", "workvm_kill"):
            return await self._call(env, session, tool, arguments)
        try:
            return await self._call(env, session, tool, arguments)
        except CallFailed as failed:
            job_id = str(arguments.get("job_id", ""))
            ended = self.lost_jobs.get(job_id)
            if failed.error != "not_found" or ended is None or ended.task_id != session.task_id:
                raise
            raise CallFailed("not_found", ended.message(job_id)) from None

    async def _call(self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        self._check_lease(session, tool)
        begun = time.monotonic()
        need, choice = await self._call_size(env, session, tool, arguments)
        previous: int | None = None
        scope: str | None = None  # of the VM replaced: its replacement keeps it (a main session's own session VM)
        while isinstance(
            found := await self._call_vm(
                session, tool, arguments, begun, choice=choice, previous=previous, scope=scope
            ),
            TooSmall,
        ):
            previous = previous or found.vm.cpus
            scope = scope or found.vm.scope
            if scope == "session" and session.parent_id is None:
                self.own_scope.add(session.id)  # also every later call of the session stays in its own scope
            assert choice is not None  # only a call with a choice finds its VM too small
            try:
                # the new VM may start before the old one goes; no wait for the volume inside the call
                await self.check_new(session, cpus=choice.cpus, wait=False)
            except OperationFailed as failed:
                raise CallFailed("unavailable", str(failed.message)) from None
            await self._replace(found.vm, choice)
        if isinstance(found, dict):
            return await self._for_guest(session, found)
        self._no_work_on_drained(session, tool, found)  # also a larger start that was in flight before the cap
        # counted before the state is read: an idle stop either sees the call or the call sees the VM stopping (`stop`)
        with self._using(found.id):
            try:
                vm = await self.ensure_running(found)
            except WorkVmError:
                raise CallFailed("unavailable", NOT_RUNNING) from None
            self._refuse_credentials(vm, session, arguments)  # before anything is opened in the VM or sent to it
            async with self._placed_call(vm, tool, arguments, begun):
                left = _budget(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
                await self._volume_for_call(vm, session.task_id, tool, left)
            self.last_call[vm.id] = self.deps.now()
            # the VM that replaced a smaller one: also when an earlier call began its start (`enlarged`); only a job
            # (`workvm_exec`) records it, another tool leaves the mark for the job, and `_exec` drops it only once
            # the job started (a failed mirror or start keeps it for the next job). One call claims it at a time: a
            # concurrent job is not the first one
            marked = self._claim(vm.id) if tool == "workvm_exec" else None
            # a job records `enlarged` only through the mark it claimed - also the job of the call that replaced the
            # smaller VM (`_implicit` and `request` put the mark on its replacement): a concurrent job may take it first
            # the declaration as `size_for` judged it on this device's class (its RAM that of the class's row)
            judged = need if choice is None else choice.need
            ran = self._ran(judged, vm, marked if tool == "workvm_exec" else previous)
            try:
                async with self._placed_call(vm, tool, arguments, begun):
                    result = await self._tool(env, vm, session, tool, arguments=arguments, begun=begun, choice=ran)
            finally:
                self._unclaim(vm.id, marked)
                await self._used(vm)
        return await self._for_guest(session, result)

    def _use_begins(self, workvm_id: str, *, within: bool = False) -> None:
        """A use of the VM begins, counted before its state is read (`ensure_running`): an idle end either sees it or
        the use sees that the VM does not run. `within` another use of it, whose entry is missing only once the VM
        went."""
        self.calls[workvm_id] += 1
        if not within or workvm_id in self.uses:
            self.uses[workvm_id] += 1

    def _use_ends(self, workvm_id: str) -> None:
        self.calls -= Counter({workvm_id: 1})  # drops the entry at zero
        if workvm_id in self.uses:  # else its VM went meanwhile
            self.uses[workvm_id] += 1

    @contextlib.contextmanager
    def _using(self, workvm_id: str) -> Iterator[None]:
        """The VM is used while the block runs: by a tool call, a request that hands it out, or an operation that reads
        its files (`pack_into`). No idle end takes it meanwhile, nor one that looked at it before (`_used_since`)."""
        self._use_begins(workvm_id)
        try:
            yield
        finally:
            self._use_ends(workvm_id)

    async def _used(self, vm: WorkVm) -> None:
        """Now is the last use of the VM. It survives a restart of the runner (`_adopt` keeps it): a VM used just before
        the restart is not idle after it, one idle before it gives its slot back as it would have without the
        restart."""
        now = self.last_call[vm.id] = self.deps.now()
        await records.update(self.deps.db, vm.id, last_used_at=now)

    @contextlib.asynccontextmanager
    async def _placed_call(
        self, vm: WorkVm, tool: str, arguments: Mapping[str, Any], begun: float
    ) -> AsyncIterator[None]:
        """The part of a tool call that reaches its VM. For a VM on another device (ML-18) the calls without a stream
        end while the guest still waits for the answer (`jobs.ANSWER_BY`), and once the hub said that the placement
        ended, the VM ends here and the tool error says so: of a command whether it ran (`CallFailed.ran`, marked from
        the moment its start is sent), of a job what `lost_jobs` keeps (`call`). A `workvm_sync` is not tied to that
        answer, as on this device: an export may outlast it and the stream's idle time, so its next call opens a stream
        again, at most `remote.ATTEMPTS` times. While a stream holds it has its own time (`SYNC_TIMEOUT`), which does
        not count while its files travel on (`placed_source.TRAVEL_SECONDS` at most in all), and it ends once the hub
        said that the placement ended."""
        placed = self.deps.placed
        if vm.remote_placement is None or placed is None:
            yield
            return
        left = _budget(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
        due = jobs.ANSWER_BY.set(None if tool == "workvm_sync" else time.monotonic() + left)
        try:
            yield
        except CallFailed as failed:
            if not await placed.lost(self, vm):
                raise
            if tool in ("workvm_output", "workvm_kill"):
                raise CallFailed("not_found", NO_VM) from None
            if tool in IMPLICIT_TOOLS:
                raise CommandLost(failed.ran, None) from None
            raise CallFailed("unavailable", f"The call has no result: {VM_ENDED} {NEW_VM}") from None
        finally:
            jobs.ANSWER_BY.reset(due)

    @contextlib.contextmanager
    def _started_there(self, vm: WorkVm, job_id: str) -> Iterator[None]:
        """After the start of a command: a failure must not read as if a command on another device had not run. A tool
        error of the session's workspace keeps its own sentence (the path of a screenshot) while the VM runs."""
        try:
            yield
        except CallFailed as failed:
            failed.ran = True
            raise
        except WorkVmError:
            if vm.remote_placement is None:
                raise
            raise CommandLost(True, job_id) from None

    async def _call_size(
        self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]
    ) -> tuple[Need | None, Choice | None]:
        """The declaration and the cores of a call of `workvm_exec` or `workvm_browse` (the tools that may start a VM):
        the call's `cpus` and the declaration of the script its command runs (ADR-390), the larger of both; a size name
        or invalid cores are the tool error `vm_size_invalid`, more cores than the device gives `params_invalid`. The
        checks of `workvm_exec` before any VM is used come first (`_full_suite_hold`, `_vault_checks`). `(None, None)`
        for the other tools."""
        if tool not in IMPLICIT_TOOLS:
            return None, None
        try:
            requested = requested_cpus(arguments)
        except OperationFailed as failed:
            raise CallFailed(TOOL_SIZE_ERROR, str(failed.message)) from None
        need: Need | None = None
        if tool == "workvm_exec":
            command, cwd = str(arguments["command"]), str(arguments.get("cwd", WORKSPACE))
            await self._full_suite_hold(session, command, cwd)
            self._test_vm_only(session, command)
            _vault_checks(arguments)
            try:
                need = await self._declared(env, session, command, cwd)
            except CallFailed as failed:
                if failed.error != vm_size.CODE:
                    raise
                raise CallFailed(TOOL_SIZE_ERROR, failed.message) from None
        try:
            return need, self.size_for(need, requested)
        except OperationFailed as failed:
            # a size the device's class does not offer is the size error of the tools, anything else (a size above
            # `decisions.workvm.max_size`) `params_invalid`; an unreadable cap of the hub (ADR-1836) `unavailable`
            code = TOOL_SIZE_ERROR if failed.code == vm_size.CODE else "params_invalid"
            if failed.code == "workvm_unavailable":
                code = "unavailable"
            raise CallFailed(code, str(failed.message)) from None

    async def _full_suite_hold(self, session: LocalSession, command: str, cwd: str) -> None:
        """A full suite before the defect-free Review 1 comment of its head is refused before any VM is used
        (`full_suite`, ADR-655)."""
        if not full_suite.is_full_suite(command):
            return
        async with self.deps.db.connection() as conn:
            held = await full_suite.refusal(conn, session.task_id, command, cwd, reviews=self.deps.review_facts)
        if held is not None:
            self.deps.log(f"runner.workvm full_suite_held session_id={session.id} tool=workvm_exec")
            raise CallFailed("params_invalid", held)

    def _test_vm_only(self, session: LocalSession, command: str) -> None:
        """A test the hub's rule names runs in a test VM of `test.run`, never in the development VM (`test_rule`,
        ADR-1594): refused before any VM is used or started, for a public repository as for a private one.
        A rule the hub names in a form the runner cannot apply is the tool error `unavailable` with
        `test_rule.MISSING` (`decision_missing test_rule`, ADR-820 §4 and §5): nothing runs, never without the check."""
        try:
            rule = self.deps.test_rule()
        except tests_rule.RuleMissing as missing:
            self.deps.log(f"runner.workvm decision_missing field=test_rule session_id={session.id} cause={missing}")
            raise CallFailed("unavailable", tests_rule.MISSING) from None
        refused = tests_rule.refusal(command, rule)
        if refused is None:
            return
        self.deps.log(f"runner.workvm test_vm_only session_id={session.id} tool=workvm_exec")
        raise CallFailed("params_invalid", refused)

    def _claim(self, workvm_id: str) -> int | None:
        """The `enlarged` mark of the VM for the job of this call, unless another call's job claimed it (`claimed`)."""
        marked = None if workvm_id in self.claimed else self.enlarged.get(workvm_id)
        if marked is not None:
            self.claimed.add(workvm_id)
        return marked

    def _unclaim(self, workvm_id: str, marked: int | None) -> None:
        """The call that claimed the mark ended: `_exec` dropped it once the job started, else the next job takes it."""
        if marked is not None:
            self.claimed.discard(workvm_id)

    async def _for_guest(self, session: LocalSession, answer: dict[str, Any]) -> dict[str, Any]:
        """The answer without `resources` for a guest before `RESOURCES` (its contracts do not know the field)."""
        if "resources" in answer and not await current_guest(self.deps.db, session.vm_id, RESOURCES):
            return {key: value for key, value in answer.items() if key != "resources"}
        return answer

    async def _tool(
        self,
        env: Any,
        vm: WorkVm,
        session: LocalSession,
        tool: str,
        *,
        arguments: Mapping[str, Any],
        begun: float,
        choice: Choice | None = None,
    ) -> dict[str, Any]:
        moving.reached()  # the call reaches its VM: it counts for the bound of a cut (ADR-631 section 6 step 2)
        try:
            if tool == "workvm_exec":
                assert choice is not None  # `call` sizes every exec
                return await self._exec(env, vm, session, arguments, begun, choice=choice)
            if tool == "workvm_browse":
                return await self._browse(env, vm, session, arguments, begun)
            if tool == "workvm_output":
                wait = _remaining(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
                view = await self._wait(vm, {**arguments, "wait_seconds": wait})
                self._record(view.job_id, view)
                return view.result()
            if tool == "workvm_kill":
                return await self._kill(vm, arguments)
            return await self._sync(env, vm, session, arguments)
        except WorkVmError as error:
            if error.code == "workvm_job_unknown":
                raise CallFailed("not_found", "There is no job with this job_id in the work VM.") from None
            raise CallFailed("unavailable", "The work VM did not answer as expected. Try again.") from None

    async def _call_vm(
        self,
        session: LocalSession,
        tool: str,
        arguments: Mapping[str, Any],
        begun: float,
        *,
        choice: Choice | None = None,
        previous: int | None = None,
        scope: str | None = None,
    ) -> WorkVm | dict[str, Any] | TooSmall:
        """The VM of a call: a stopped one is started again; `workvm_exec` and `workvm_browse` without one start it or
        join the start in flight (its `starting` answer while it goes on) - with the cores of `choice` (the call's
        `cpus` and the declaration, ADR-390; none is `vm_size_invalid`); the other tools wait for no start. A VM with
        fewer cores than `choice`, in whatever state, is
        `TooSmall` (the caller replaces it, or says it is in use) - except the implicit start in flight, which
        `_implicit` starts again larger. After a replacement (`scope`, ADR-390) only the VM of the replaced VM's scope
        counts: a main session whose own VM was replaced does not fall back to the task VM (`_own_scope`), and a new
        start of it is begun in that scope."""
        scope = self._own_scope(session, scope)
        await self.reports.save()  # after a restart: what no session heard before it (`_resume_within`)
        vm = await self._scoped_vm(session, scope)
        if vm is not None:
            # a larger VM from before the hub's cap is neither resumed nor given a job (ADR-1836)
            self._no_work_on_drained(session, tool, vm)
        if choice is not None and vm is not None and self._in_flight(session, vm) is None and choice.cpus > vm.cpus:
            return TooSmall(vm)
        try:
            vm = await self._settled(vm)
            if vm is not None and (vm.state == "stopped" or vm.id in self.resumes.running):
                if self.deps.exhausted(session.org_id):
                    raise CallFailed("unavailable", NO_CREDIT)
                if vm.remote_placement is None:
                    # the guest waits less than `VOLUME_WAIT` (`_volume_back`)
                    vm = await self._resume(vm, session.id, wait=False)
                else:
                    # the rest of the guest's budget is for its task volume (`_volume_for_call`); a call
                    # that waits shortly still gives the start half of its time
                    left = _budget(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
                    vm = await self._resume_within(vm, session, max(left - VOLUME_LEAST, left / 2))
        except OperationFailed as failed:
            raise CallFailed("unavailable", f"{RESUME_FAILED}{failed.message}") from None
        start = self._in_flight(session, vm)
        found: WorkVm | dict[str, Any] | None = vm
        if tool in IMPLICIT_TOOLS and (vm is None or start is not None):
            wait = _join_seconds(tool, arguments, begun)
            found = await self._implicit(
                session, wait, choice, previous, scope, credentials=_names_credentials(arguments)
            )
        elif start is not None:
            raise CallFailed("unavailable", NOT_RUNNING)
        if found is None:
            raise CallFailed("not_found", NO_VM)
        return found

    async def _resume_within(self, vm: WorkVm, session: LocalSession, wait: float) -> WorkVm | None:
        """`_resume` of a VM on another device for a tool call, which waits for it at most `wait` seconds: the device
        may take longer than the guest waits (`placed_source.RESUME_SECONDS`), and the guest would only say that its
        call ran out of time. The resume then goes on without the call, which answers `unavailable` (`RESUMING`)
        and starts nothing; the next call joins it. When it fails while no call waits, or the session does not get
        the failure of its call, the next call within `UNCLAIMED_SECONDS` hears why, once, before the VM is resumed
        anew, also when the runner restarted in between (`UnheardStore`, read by `_call_vm`)."""
        resumes = self.resumes
        task = resumes.running.get(vm.id)
        if task is None:
            kept = _kept(resumes.unheard, vm.id)
            if kept is not None:
                await self.reports.save()  # taken out of the store before it is told, so no restart tells it again
                raise self._resume_refused(vm.id, kept)
            task = resumes.running[vm.id] = jobs.outliving(self._resume(vm, session.id, wait=False))
            task.add_done_callback(partial(self._resume_done, vm.id))
        try:
            return await self._joined(vm.id, task, max(0.0, wait))
        except OperationFailed as failed:
            raise self._resume_refused(vm.id, _resume_failure(failed)) from None

    async def _joined(
        self, workvm_id: str, task: asyncio.Task[WorkVm | None], wait: float | None = None
    ) -> WorkVm | None:
        """The VM of a resume in flight (`_resume_within`), a start in flight for this caller until it has the VM."""
        self.resumes.waiting[workvm_id] += 1
        try:
            with self._resuming(workvm_id):
                done, _ = await asyncio.wait({task}, timeout=wait)
                if not done:
                    raise CallFailed("unavailable", RESUMING)
                if self.resumes.running.get(workvm_id) is task:  # `_resume_done` comes only after this
                    self.resumes.told.add(task)
                return task.result()
        finally:
            self.resumes.waiting -= Counter({workvm_id: 1})  # drops the entry at zero

    def _resume_done(self, workvm_id: str, task: asyncio.Task[WorkVm | None]) -> None:
        """A resume ended. A call that waits for it goes on after this and takes the failure itself; one whose time was
        up in the same moment may have gone on before (`Resumes.told`). Only a failure no call takes is kept."""
        resumes = self.resumes
        del resumes.running[workvm_id]
        told = task in resumes.told
        resumes.told.discard(task)
        if task.cancelled() or (error := task.exception()) is None or told or resumes.waiting[workvm_id]:
            return
        self.deps.log(f"runner.workvm resume_unheard workvm_id={workvm_id} error={type(error).__name__}")
        if isinstance(error, OperationFailed):
            _keep(resumes.unheard, workvm_id, _resume_failure(error))
            self.reports.soon()

    def _keep_resume(self, workvm_id: str, failure: Unheard) -> None:
        """No session got the failure of a resume: kept for the next call, unless the VM started again since."""
        if workvm_id not in self.resumes.running and not self.volumes.outdated(workvm_id, failure.failed):
            _keep(self.resumes.unheard, workvm_id, failure)

    def _resume_refused(self, workvm_id: str, failure: Unheard) -> CallFailed:
        """The tool error of a resume that failed, kept for the next call when the session does not get it
        (`_keep_resume`)."""

        def unheard() -> None:
            self._keep_resume(workvm_id, failure)
            self.reports.soon()

        refused = CallFailed("unavailable", failure.message)
        refused.unheard = unheard
        return refused

    def _no_work_on_drained(self, session: LocalSession, tool: str, vm: WorkVm) -> None:
        """`workvm_exec` and `workvm_browse` start no new work on an ordinary VM larger than the hub's cap (ADR-1836):
        the tool error `unavailable` with `work_cap.drain` - its running jobs go on, and `workvm_output`, `workvm_kill`,
        `workvm_sync` and `workvm_status` stay, so results and files are collected before `workvm.release`. A cap the
        runner cannot read refuses the new work too (`work_cap.MISSING`)."""
        if tool not in IMPLICIT_TOOLS:
            return
        try:
            drain = self.drained(vm)
        except OperationFailed as failed:
            raise CallFailed("unavailable", str(failed.message)) from None
        if drain is not None:
            self.deps.log(f"runner.workvm drained workvm_id={vm.id} cpus={vm.cpus} session_id={session.id} tool={tool}")
            raise CallFailed("unavailable", drain)

    def _check_lease(self, session: LocalSession, tool: str) -> None:
        """The tools with internet egress need the runner's lease (module docstring)."""
        if tool in IMPLICIT_TOOLS and not self.deps.hub_lease():
            self.deps.log(f"runner.workvm lease_lost tool={tool} session_id={session.id}")
            raise CallFailed("unavailable", NO_LEASE)

    async def _vm_of(self, session: LocalSession) -> WorkVm | None:
        """The VM a session works in: a subagent only in its own session VM (its workspace differs from the task's,
        and the VM's `/workspace` mirrors one workspace); a main session in its own VM, else the task VM."""
        if session.parent_id is not None:
            return await records.for_scope(self.deps.db, task_id=session.task_id, session_id=session.id)
        return await records.for_session(self.deps.db, task_id=session.task_id, session_id=session.id)

    def _own_scope(self, session: LocalSession, scope: str | None = None) -> str | None:
        """The scope a call looks in: `scope` (of a VM replaced in this call), else `session` for a main session whose
        own VM was replaced (`own_scope`, ADR-390) - also while the start of its replacement is still in flight (it has
        no row before the capacity queue grants a slot) or after it failed, answered or not -, else None (`_vm_of`)."""
        own_key = _start_key(session, "session")
        if (
            scope is None
            and session.parent_id is None
            and (session.id in self.own_scope or own_key in self.starting or own_key in self.start_failed)
        ):
            return "session"
        return scope

    async def _scoped_vm(self, session: LocalSession, scope: str | None = None) -> WorkVm | None:
        """The VM of a tool call or of `workvm_status`: `_vm_of`, or only the VM of the scope `_own_scope` names - a
        main session whose own VM was replaced never falls back to the task VM."""
        if scope is None:
            return await self._vm_of(session)
        own = session.id if scope == "session" else None
        return await records.for_scope(self.deps.db, task_id=session.task_id, session_id=own)

    def _in_flight(self, session: LocalSession, vm: WorkVm | None) -> Starting | None:
        """The implicit start of the session's scope while it runs (also a main session's own one, ADR-390), unless the
        session works in another VM."""
        start = self.starting.get(_start_key(session, "session")) or self.starting.get(_start_key(session))
        return start if start is not None and (vm is None or vm.id == start.vm.id) else None

    async def _implicit(
        self,
        session: LocalSession,
        wait: float,
        choice: Choice | None = None,
        previous: int | None = None,
        scope: str | None = None,
        *,
        credentials: bool = False,
    ) -> WorkVm | dict[str, Any] | None:
        """A VM of the cores of `choice` for a tool call without one: the start of the scope that is in flight is
        joined (also by a call without `choice`) - a start of fewer cores is cancelled first and a new one begins
        (ADR-390) -, else a new one begins (`_begin`) - unless the last start of the scope failed while no call waited
        for it: that failure is answered first, once. A new start without `choice` (neither `cpus` nor a declaration)
        gets the hub's default size (`default_cpus`, KONZEPT E-84 point 2). The call waits for the start at most `wait`
        seconds, then answers `starting` (a guest
        before `START_ANSWER` does not know that answer: it gets `NOT_RUNNING` as the tool error `unavailable`); the
        start goes on without the call. `scope` is the scope of the VM it replaces (ADR-390): a main session's own
        session VM is replaced by a session VM, and its start in flight is joined. While the call waits, and after the
        start ended until it returns the VM, the start stays in flight for it (`_resuming`, `_held_by`): a release in
        between never deletes the VM before the call counted itself in `calls` (`_call`). `credentials`: the call names
        a vault item or an SSH key, which the start it begins or joins keeps for `obtain`."""
        key = _start_key(session, scope)
        if _start_key(session, "session") in self.starting:
            key = _start_key(session, "session")
        cpus = 0 if choice is None else choice.cpus
        while (start := self.starting.get(key)) is not None and cpus > start.vm.cpus:
            self.deps.log(f"runner.workvm start_resized workvm_id={start.vm.id} cpus={start.vm.cpus} needed={cpus}")
            # a start that replaced a smaller VM hands its mark on: the larger start replaces that VM as well
            previous = previous or self.enlarged.get(start.vm.id)
            start.resized = start.resized or not start.task.cancelling()  # a start given up keeps its reason
            await self._cancel_starts([key], given_up=False)
            if start.given_up:  # its scope was given up meanwhile (release, session end, task close): no new start
                raise CallFailed("unavailable", START_CANCELLED)
        if start is None:
            start = self._new_start(session, key, choice)
        start.credentials = start.credentials or credentials
        if previous is not None:  # it replaces a smaller VM, begun here or joined: its first job records `enlarged`
            self.enlarged.setdefault(start.vm.id, previous)
        # the start stays in flight for this call (`_held_by`) after its marker in `starting` went (`_start_done`) until
        # the call has the VM: `_call` counts itself in `calls` right after the return, without a wait between
        with self._resuming(start.vm.id):
            done, _ = await asyncio.wait({start.task}, timeout=wait)
            if not done:
                if not await current_guest(self.deps.db, session.vm_id, START_ANSWER):
                    raise CallFailed("unavailable", NOT_RUNNING)
                answer = await self._starting_answer(session, start)
                if choice is not None:
                    shown = resources.on_vm(choice.need, start.vm.cpus, start.vm.memory_mib)
                    replaced = self.enlarged.get(start.vm.id)
                    answer["resources"] = (shown if replaced is None else resources.enlarged(shown, replaced)).body()
                return answer
            if start.task.cancelled():
                raise CallFailed("unavailable", START_CANCELLED)
            if start.failure is not None:
                if self.start_failed.get(key) is start:
                    del self.start_failed[key]  # a waiting call saw it: the next call starts anew
                raise CallFailed("unavailable", start.failure)
            return await self._vm_of(session)

    def _new_start(self, session: LocalSession, key: tuple[str, str], choice: Choice | None) -> Starting:
        """A new start of the scope `key` with the cores of `choice` (`_begin`) - unless the last start of the scope
        failed while no call waited for it (that failure is answered first, once); without a choice (neither `cpus` nor
        a declaration) the cores the hub names as the default (`default_cpus`, 1 core, KONZEPT E-84 point 2), for every
        guest; without the hub's value, or above the device's `decisions.workvm.max_size`, the tool error
        `params_invalid` with the sentence. No `await`: concurrent calls never start twice."""
        failed = self.start_failed.pop(key, None)
        if failed is not None:
            self._renew_place(key)  # the session learns of the time-out only now
            raise CallFailed("unavailable", str(failed.failure))
        if choice is None:
            try:
                choice = cast(Choice, self.size_for(None, self.default_cpus()))
            except OperationFailed as refused:
                raise CallFailed(TOOL_SIZE_ERROR, str(refused.message)) from None
        return self._begin(session, choice.cpus, key)

    def _begin(self, session: LocalSession, cpus: int, key: tuple[str, str] | None = None) -> Starting:
        """Remember the start of the scope `key` (default `_start_key`; a VM of `cpus` cores) and run it as its own
        task; the marker goes when the task ends, however it ends. No `await` between the lookup in `_implicit` and the
        insertion, so concurrent calls never start twice."""
        key = key or _start_key(session)
        start = Starting(self._starting(session, key[0], new_workvm_id(), cpus))
        start.task = asyncio.ensure_future(self._start(session, start))
        self.starting[key] = start
        start.task.add_done_callback(partial(self._start_done, key, start))
        return start

    def _start_done(self, key: tuple[str, str], start: Starting, task: asyncio.Task[WorkVm]) -> None:
        """Remove the marker; log a start that failed or was cancelled, and keep a failure for the next call of the
        scope (`start_failed`). It runs before any waiting call resumes (its callback was added first)."""
        del self.starting[key]
        if task.cancelled() or task.exception() is not None:
            self.enlarged.pop(start.vm.id, None)  # no VM came of it: nothing records `enlarged`
        if task.cancelled():
            error = "resized" if start.resized else "cancelled"
        else:
            failure = task.exception()
            if failure is None:
                return
            error = failure.code if isinstance(failure, OperationFailed) else type(failure).__name__
            sentence = failure.message if isinstance(failure, OperationFailed) else NOT_STARTED
            start.failure = f"No work VM could be obtained: {sentence}"
            self.start_failed[key] = start
        self.deps.log(
            f"runner.workvm implicit_start_failed workvm_id={start.vm.id} scope={start.vm.scope} error={error}"
        )

    async def _start(self, session: LocalSession, start: Starting) -> WorkVm:
        """Obtain the implicit VM (ADR-080 section 5). It keeps the session's acting user at this moment as the person
        who triggered it (ADR-083 section 2)."""
        _START.set(start)
        scope, cpus = start.vm.scope, start.vm.cpus
        async with self.deps.db.connection() as conn:
            stamp = await acting.stamp(conn, session)
        await self.check_start(session, cpus=cpus)
        try:
            return await self.obtain(
                session,
                scope=scope,
                cpus=cpus,
                implicit=True,
                workvm_id=start.vm.id,
                triggered_by=stamp,
                credentials=lambda: start.credentials,
            )
        except BaseException:  # a failure, an unexpected error or the cancellation: what it left goes, then re-raised
            reason = "resized" if start.resized else start.ended or "failed"
            await _to_the_end(
                asyncio.create_task(self._end_start(start.vm, reason=reason), name=f"{TEARDOWN}{start.vm.id}")
            )
            raise

    async def _end_start(self, shape: WorkVm, *, reason: str = "failed") -> None:
        """End a start that did not succeed (`resized`: cancelled for a larger one): a row it left (cancelled or broken
        during clone, boot or ready check) is torn down like any VM (`delete`, shielded)."""
        row = await records.get(self.deps.db, shape.id)
        if row is not None and row.state != "deleted":
            await self.delete(row, reason=reason)

    async def _starting_answer(self, session: LocalSession, start: Starting) -> dict[str, Any]:
        """The answer of `workvm_exec` and `workvm_browse` while the start goes on (`mcp/objects.json#/$defs/
        output_workvm_starting`); a start that waits names its place and the device (`_device`)."""
        position, message = self._queue_position(start), STARTING
        waiting = self._waiting_place(start)
        if start.ticket is not None and start.ticket in self.hub_calls:
            # the hub's own sentence of why the start waits (ML-16, `_hub_held`); a hub before it names none
            said = self.hub_calls[start.ticket].hub_message
            message += f" {said}" if said else " Waiting for central VM assignment."
        elif waiting is not None:
            where = await self._device(session.org_id)
            estimate, count, window = self.deps.admission.estimate_s(WORK, waiting)
            message += f" It waits at place {waiting} in the queue of {where}; " + (
                f"at the rate of the last {_minutes(window)} ({count} started) its turn comes in about"
                f" {_minutes(estimate)}."
                if estimate is not None
                else f"no work VM started in the last {_minutes(window)}, so no estimate."
            )
        return {
            "workvm_id": start.vm.id,
            "state": "starting",
            "started_at": _iso(start.vm.created_at),
            "queue_position": position,
            "message": message,
        }

    def _queue_position(self, start: Starting) -> int | None:
        """1 at the head of the capacity queue (it clones and boots there), None when it does not wait in it."""
        tickets = [waiter.ticket for waiter in self.queue]
        if start.ticket is None or start.ticket not in tickets:
            return None
        return tickets.index(start.ticket) + 1

    def _waiting_place(self, start: Starting) -> int | None:
        """The place of the start among the requests that still wait (1: next) - None when it does not wait: it got its
        slot and clones or boots, or it is not in the queue. Starts ahead that boot already do not count (as in the
        time-out answer, `_wait_text`)."""
        index = next((i for i, waiter in enumerate(self.queue) if waiter.ticket == start.ticket), None)
        if start.ticket is None or index is None or self.queue[index].granted:
            return None
        return sum(1 for waiter in self.queue[:index] if not waiter.granted) + 1

    def _starting(self, session: LocalSession, scope: str, workvm_id: str, cpus: int) -> WorkVm:
        """The shape of the VM about to start (no row exists yet)."""
        return self._row(
            session,
            scope=scope,
            cpus=cpus,
            image="",
            slot=0,
            lima_name="",
            implicit=True,
            workvm_id=workvm_id,
        )

    async def _start_job(
        self,
        vm: WorkVm,
        session: LocalSession,
        *,
        command: str,
        spec: bytes,
        cwd: str,
        timeout: int | None,
        job_id: str | None = None,
    ) -> str:
        """Start the job; on another device a failure says what is known of it (`CommandLost`): any answer but a success
        may come after the start (a time-out there, a broken channel to the VM), only `EXIT_REFUSED` proves that no
        process was started. Such a job is followed from before its start is sent, also when the call is cancelled, so
        an end of its VM names it like any other (`lost_jobs`); one that did not start is followed no longer."""
        job_id = job_id or jobs.new_job_id()
        elsewhere = vm.remote_placement is not None
        if elsewhere:
            self._started(vm, session, job_id, command).unsure_until = self.deps.now() + START_SETTLED
        started = await self.deps.shell_for(vm)(
            jobs.start_argv(job_id, cwd, timeout), stdin=spec, timeout=START_TIMEOUT, limit=jobs.HEADER_LIMIT
        )
        if started.returncode != 0:
            if not elsewhere:
                raise WorkVmError("workvm_answer_invalid")
            ran = False if started.returncode == EXIT_REFUSED else None
            if started.lost is not None:
                ran = started.lost.ran
            if ran is False:
                self.runs.pop(job_id, None)
                self.lost_jobs.pop(job_id, None)  # its VM ended meanwhile
            raise CommandLost(ran, job_id)
        if not elsewhere:
            self._started(vm, session, job_id, command)
        elif (run := self.runs.get(job_id)) is not None:  # None: its VM ended meanwhile
            run.unsure_until = None
        return job_id

    async def _exec(
        self,
        env: Any,
        vm: WorkVm,
        session: LocalSession,
        arguments: Mapping[str, Any],
        begun: float,
        *,
        choice: Choice,
    ) -> dict[str, Any]:
        synced: dict[str, int] | None = None
        # the first job on a VM that replaced a smaller one gets the workspace even with `sync: none` (ADR-390): the
        # new VM's /workspace is empty; the mirror is waited for within the guest's budget (`_push_within`, HOT-60).
        # A repetition of a call that answered `MIRRORING` starts on its mirror even when another session's job took
        # the `enlarged` mark meanwhile (review of HOT-60): its command never runs on a half-filled /workspace.
        command = str(arguments["command"])
        if (
            arguments.get("sync", "to_vm") == "to_vm"
            or choice.reason == resources.ENLARGED
            or self.mirrors.owed((vm.id, session.id), command)
        ):
            pushed = await self._push_within(
                env, vm, session, float(arguments.get("wait_seconds", 30)), begun, command=command
            )
            synced = {"files": pushed["files"], "bytes": pushed["bytes"], "deleted": pushed["deleted"]}
        body = choice.body()
        self.deps.log(
            f"runner.workvm sized workvm_id={vm.id} cpus={choice.cpus} reason={choice.reason}"
            f" declared={json.dumps(None if choice.need is None else choice.need.text())}"
        )
        placed = await self._vault(env, vm, session, arguments["vault"]) if arguments.get("vault") else []
        job_id = jobs.new_job_id()
        keys = arguments.get("ssh_keys")
        forwarding = await self._ssh(env, vm, session, keys, job_id) if keys else None
        try:
            await self._start_job(
                vm,
                session,
                command=command,
                spec=jobs.start_input(
                    command,
                    arguments.get("env", []),
                    arguments.get("stdin"),
                    [item.spec() for item in placed],
                    ssh_agent=forwarding is not None,
                ),
                cwd=str(arguments.get("cwd", WORKSPACE)),
                timeout=arguments.get("timeout_seconds"),
                job_id=job_id,
            )
        except BaseException as failed:
            # the job did not start: its agent connection ends at once. One that may run on another device keeps its
            # keys, also when the call was cancelled after its start was sent (`_start_job` follows it from then on);
            # its relay ends with it, or by itself when no job starts (`workvm-job agent`)
            may_run = job_id in self.runs or (isinstance(failed, CommandLost) and failed.ran is not False)
            if forwarding is not None and not may_run:
                await forwarding.stop("not_started")
            raise
        if placed:
            self.deps.log(f"runner.workvm vault_placed workvm_id={vm.id} job_id={job_id} items={len(placed)}")
        placed.clear()
        if choice.reason == resources.ENLARGED:
            self.enlarged.pop(vm.id, None)  # the first job on the replacement VM started: the mark is used
        wait = _remaining(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
        with self._started_there(vm, job_id):
            view = await self._wait(vm, {"job_id": job_id, "wait_seconds": wait}, command)
        self._record(job_id, view)
        result = view.result()
        if synced is not None:
            result["synced"] = synced
        result["resources"] = body
        return result

    def credentials_allowed(self, vm: WorkVm) -> bool:
        """Whether a job in `vm` may get a vault item or the use of an SSH key (rule E-62, ADR-101): the device that
        runs the VM reads what its calls carry. A VM of this device may, by the hub's answer for each item; one on
        another device only when this device's own verified logs prove an own device of the organization
        (`PlacedSource.own_target`), whatever the hub placed. Everything else counts as a platform device."""
        if vm.remote_placement is None:
            return True
        return self.deps.placed is not None and self.deps.placed.own_target(vm)

    def _refuse_credentials(self, vm: WorkVm, session: LocalSession, arguments: Mapping[str, Any]) -> None:
        """A call that names a vault item or an SSH key for a VM whose device may have none (`credentials_allowed`) is
        `forbidden` before the task volume is opened and the workspace is sent: a VM of a device without verified keys
        answers no call at all, which would read as a volume that did not open. `vault_items` and `_ssh` ask again
        right before the use."""
        if _names_credentials(arguments) and not self.credentials_allowed(vm):
            self.deps.log(f"runner.workvm credentials_refused session_id={session.id} workvm_id={vm.id}")
            raise CallFailed("forbidden", PLATFORM_DEVICE + RELEASE_IT)

    async def vault_items(
        self, context: Any, vm: WorkVm, session: LocalSession, entries: Sequence[Mapping[str, Any]], env_tool: str
    ) -> list[vault_vm.Placed]:
        """The vault items of a job in `vm` (ADR-904 stage S1c): the VM's device may read them (`credentials_allowed`)
        and its helper must place them (`OLD_HELPER`), then each is asked from the hub for the session and opened
        (`vault_vm.place`); `CheckFailed` with the reason."""
        if not self.credentials_allowed(vm):
            raise CheckFailed("rights_denied", message=PLATFORM_DEVICE + RELEASE_IT)
        await self._helper_at_least(vm, jobs.VAULT_HELPER, OLD_HELPER)
        return await vault_vm.place(context, session.id, entries, env_tool)

    async def _helper_at_least(self, vm: WorkVm, version: int, message: str) -> None:
        """The VM's job helper answers `version` with at least `version`; `CheckFailed` `unavailable` otherwise."""
        answer = await self.deps.shell_for(vm)(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        found = jobs.helper_version(answer)
        if found is None or found < version:
            raise CheckFailed("unavailable", message=message)

    async def _ssh(
        self, env: Any, vm: WorkVm, session: LocalSession, item_ids: Sequence[str], job_id: str
    ) -> sshagent.Forwarding:
        """The SSH agent connection of a `workvm_exec` job (ADR-904 stage S1d, `agent_runner.workvm.sshagent`): the
        VM's helper must relay it (`OLD_SSH_HELPER`), each key is asked from the hub and opened on this device
        (`ssh.open_keys`), and the relay is ready before the job starts; a refusal is the tool error of its code
        (`VAULT_ERRORS`) with the reason, a relay that does not answer `unavailable` (`SSH_RELAY`). Beyond
        `sshagent.MAX_PER_VM` running forwardings of the VM the call is `unavailable` (`SSH_FULL`) before the hub is
        asked. A VM whose device may not use a credential (`credentials_allowed`) gets none: that device could ask for
        signatures while the relay is open."""
        if not self.credentials_allowed(vm):
            self.deps.log(f"runner.workvm ssh_refused session_id={session.id} error=platform_device")
            raise CallFailed("forbidden", PLATFORM_DEVICE + RELEASE_IT)
        if not self.ssh_agents.room(vm):
            self.deps.log(f"runner.workvm ssh_refused session_id={session.id} error=full")
            raise CallFailed("unavailable", SSH_FULL)
        try:
            await self._helper_at_least(vm, jobs.SSH_HELPER, OLD_SSH_HELPER)
            keys = await ssh.open_keys(env.context, session.id, item_ids)
        except CheckFailed as refused:
            self.deps.log(f"runner.workvm ssh_refused session_id={session.id} error={refused.code}")
            raise CallFailed(VAULT_ERRORS.get(refused.code, "unavailable"), str(refused.message)) from None
        if any(key.session_vm_only for key in keys) and (vm.scope != "session" or vm.session_id != session.id):
            # the hub's answer (ADR-904 decision 9): a confirmed key serves only a VM of the session alone
            for key in keys:
                key.forget()
            self.deps.log(f"runner.workvm ssh_refused session_id={session.id} error=session_vm")
            raise CallFailed("forbidden", ssh.SESSION_VM)
        try:
            return await self.ssh_agents.open(context=env.context, vm=vm, session=session, job_id=job_id, keys=keys)
        except WorkVmError as failed:
            raise CallFailed("unavailable", SSH_FULL if failed.code == sshagent.FULL else SSH_RELAY) from None

    async def _vault(
        self, env: Any, vm: WorkVm, session: LocalSession, entries: Sequence[Mapping[str, Any]]
    ) -> list[vault_vm.Placed]:
        """The items of a `workvm_exec` job (`vault_items`), a refusal as its tool error (`VAULT_ERRORS`)."""
        try:
            return await self.vault_items(env.context, vm, session, entries, vault_vm.WORK_ENV)
        except CheckFailed as refused:
            self.deps.log(f"runner.workvm vault_refused session_id={session.id} error={refused.code}")
            raise CallFailed(VAULT_ERRORS.get(refused.code, "unavailable"), str(refused.message)) from None

    async def _push_within(
        self, env: Any, vm: WorkVm, session: LocalSession, requested: float, begun: float, *, command: str
    ) -> dict[str, int]:
        """The mirror of a `workvm_exec`, waited for only within the guest's budget of the call (HOT-60). Before, a
        mirror that outlasted it (the first mirror of a large workspace, a start of the VM on the way) let the guest
        answer `timeout` and the command started later all the same, unseen: a repetition ran it twice. Now the call
        answers `unavailable` (`MIRRORING`) in time and starts nothing; the mirror goes on (`background`).

        A **repetition** - the same command of the same session - starts on that mirror (reviews of HOT-60): one still
        running is waited for, and one that ended after its call answered (`unclaimed`, at most `UNCLAIMED_SECONDS`
        old) is taken as it is - never a new full export each time, which could outlast every repetition. The command
        then runs on the workspace as it was at the first call (said in `MIRRORING`). Any other command gets a mirror
        of its own (after the running one, `push` holds the mirror lock), so it never runs on an outdated copy. A mirror
        counts as a call in progress of its VM until it ends, so no idle stop tears the VM down under it."""
        key = (vm.id, session.id)
        mirrors = self.mirrors
        running = mirrors.pushing.get(key)
        if running is not None and not running.done() and mirrors.commands.get(running) == command:
            done, _ = await asyncio.wait({running}, timeout=max(0.0, _budget(requested, begun, ANSWER_RESERVE)))
            if not done:
                raise CallFailed("unavailable", MIRRORING)
            mirrors.unclaimed.pop(key, None)
            return running.result()  # a failed mirror raises here, as for a call of its own
        kept = mirrors.unclaimed.pop(key, None)
        if kept is not None and kept[2] == command and time.monotonic() - kept[1] <= UNCLAIMED_SECONDS:
            return kept[0]
        task = jobs.outliving(self.push(env, vm, session, "."))
        mirrors.commands[task] = command
        mirrors.pushing[key] = task
        mirrors.background.add(task)
        self._use_begins(vm.id, within=True)
        task.add_done_callback(partial(self._background_done, key, vm.id))
        done, _ = await asyncio.wait({task}, timeout=max(0.0, _budget(requested, begun, ANSWER_RESERVE)))
        if not done:
            self.deps.log(f"runner.workvm push_continues workvm_id={vm.id} session_id={session.id}")
            mirrors.answered.add(task)  # its call answered without it: its result waits for the repetition
            raise CallFailed("unavailable", MIRRORING)
        return task.result()

    def _background_done(self, key: tuple[str, str], workvm_id: str, task: asyncio.Task[dict[str, int]]) -> None:
        mirrors = self.mirrors
        mirrors.background.discard(task)
        latest = mirrors.pushing.get(key) is task  # no later mirror of the VM and session began meanwhile
        if latest:
            del mirrors.pushing[key]
        self._use_ends(workvm_id)
        unclaimed = task in mirrors.answered
        mirrors.answered.discard(task)
        command = mirrors.commands.pop(task, "")
        if task.cancelled():
            return
        if (error := task.exception()) is not None:
            code = error.code if isinstance(error, RunnerError) else type(error).__name__
            self.deps.log(f"runner.workvm push_failed error={code}")
        elif unclaimed and latest:
            # kept for a repetition of the very command whose call began this mirror (review 2 of HOT-60)
            mirrors.unclaimed[key] = (task.result(), time.monotonic(), command)

    async def _browse(
        self, env: Any, vm: WorkVm, session: LocalSession, arguments: Mapping[str, Any], begun: float
    ) -> dict[str, Any]:
        action = str(arguments.get("action", "read"))
        request = {key: arguments[key] for key in ("url", "selector", "text", "wait_ms") if key in arguments}
        request["action"] = action
        command = "workvm-browse " + json.dumps(request, sort_keys=True)
        job_id = await self._start_job(
            vm,
            session,
            command=command[:RUN_COMMAND_LIMIT],
            spec=jobs.start_input(BROWSE_COMMAND, [{"name": "WORKVM_BROWSE", "value": json.dumps(request)}], None),
            cwd="/",
            timeout=BROWSE_TIMEOUT,
        )
        wait = _remaining(30.0, begun, BROWSE_RESERVE)
        with self._started_there(vm, job_id):
            view = await self._wait(vm, {"job_id": job_id, "wait_seconds": wait, "limit": jobs.OUTPUT_LIMIT}, command)
            self._record(job_id, view)
            answer = _browse_answer(view)
            screenshot: str | None = None
            if action == "screenshot" and answer.get("screenshot"):
                screenshot = str(arguments.get("path", f".workvm/screenshots/{job_id}.png"))
                await self.fetch_file(env, vm, session, str(answer["screenshot"]), screenshot)
        return {
            "url": str(arguments["url"]),
            "final_url": str(answer.get("final_url", ""))[:8192],
            "status": answer.get("status")
            if type(answer.get("status")) is int and 0 <= answer["status"] <= 999
            else None,
            "title": str(answer.get("title", ""))[:1024],
            "text": str(answer.get("text", view.output if view.state != "exited" else ""))[: jobs.OUTPUT_LIMIT],
            "screenshot": screenshot,
            "job_id": job_id,
        }

    async def fetch_file(self, env: Any, vm: WorkVm, session: LocalSession, vm_path: str, target: str) -> None:
        """Bring one file of the VM into the workspace at `target` (its directory is merged, nothing else changes): a
        pack that holds anything but that one file is refused and nothing is imported."""
        directory, _, name = target.rpartition("/")
        async with bulkio.scratch_dir(self.deps.scratch, _task_of(session.task_id)) as scratch:
            packed, workspace, merged = (Path(scratch) / n for n in ("vm.tar", "ws.tar", "merged.tar"))
            await self.pack_file(vm, vm_path, name, packed)
            root = directory or "."
            await _export(env, session, root, workspace, missing_ok=True)
            if not workspace.exists():
                _empty_export(workspace)
            await bulkio.run(sync.merge_from_vm, workspace, packed, None, merged, only=name)
            await _import(env, session, root, merged)

    async def pack_file(self, vm: WorkVm, vm_path: str, name: str, out: Path) -> None:
        """Write the pack tar of the one VM file `vm_path`, named `name`, to `out` (`workvm-job packfile`); the pack is
        untrusted until it is merged (`sync.merge_from_vm`) or unpacked (`sync.unpack_single`)."""
        result = await self.deps.shell_for(vm)(
            ["sudo", "-n", jobs.HELPER, "packfile", vm_path, name], stdin=None, timeout=60.0, limit=SYNC_LIMIT, out=out
        )
        if result.returncode != 0 or result.truncated:
            raise WorkVmError("workvm_sync_failed")

    async def pack_into(self, session: LocalSession, root: str, out: Path) -> None:
        """Write the pack tar of `/workspace/ROOT` of the session's running VM to `out` (`workvm-job pack`, the format
        of `workvm_sync from_vm`) for an operation that takes files from the VM (`cloudflare.pages_deploy`,
        ADR-524); nothing reaches the workspace. `WorkVmError` `workvm_not_running` without a running VM,
        `workvm_sync_too_large` (`sync.TOO_LARGE`, name `size_exceeded`) when the helper refuses the directory for its
        entries or bytes (exit code `jobs.PACK_TOO_LARGE`) or the pack is larger than `SYNC_LIMIT`,
        `workvm_sync_failed` when the helper fails otherwise. It is a use of the VM as a tool call is (`_using`): the
        files may exist only there."""
        found = await self._scoped_vm(session, self._own_scope(session))
        if found is None or found.state != "running":
            raise WorkVmError("workvm_not_running")
        with self._using(found.id):
            try:
                vm = await self.ensure_running(found)
            except WorkVmError:
                raise WorkVmError("workvm_not_running") from None
            await self.volume_ready(vm, session.task_id)  # `workvm_volume_failed`: nothing packed from the image's disk
            shell = self.deps.shell_for(vm)
            try:
                result = await shell(
                    ["sudo", "-n", jobs.HELPER, "pack", root],
                    stdin=None,
                    timeout=SYNC_TIMEOUT,
                    limit=SYNC_LIMIT,
                    out=out,
                )
            finally:
                await self._used(vm)
        if result.truncated or result.returncode == jobs.PACK_TOO_LARGE:
            raise WorkVmError(sync.TOO_LARGE, "size_exceeded")
        if result.returncode != 0:
            raise WorkVmError("workvm_sync_failed")

    async def _wait(self, vm: WorkVm, arguments: Mapping[str, Any], command: str | None = None) -> JobView:
        """The job as its VM names it now. That settles a start whose answer was lost (`Run.unsure_until`): it ran, or
        it never did when the VM, asked once its start can take effect no more, does not know the job. The time of the
        question counts, not that of its answer, which may be older than the start."""
        job_id = str(arguments["job_id"])
        limit = int(arguments.get("limit", jobs.OUTPUT_LIMIT))
        wait = float(arguments.get("wait_seconds", 30 if command is None else 0))
        shell, asked = self.deps.shell_for(vm), self.deps.now()
        result = await shell(
            jobs.wait_argv(job_id, arguments.get("offset"), limit, wait),
            stdin=None,
            timeout=wait + CALL_MARGIN,
            limit=jobs.HEADER_LIMIT + limit + 1,
        )
        label = command if command is not None else await self._label(vm, job_id)
        run = self.runs.get(job_id)
        unsure = None if run is None else run.unsure_until
        try:
            view = jobs.parse_wait(result, job_id=job_id, command=label, limit=limit)
        except WorkVmError as error:
            if error.code == "workvm_job_unknown" and unsure is not None and asked >= unsure:
                self.runs.pop(job_id, None)
            raise
        if run is not None:
            run.unsure_until = None
        return view

    async def _label(self, vm: WorkVm, job_id: str) -> str:
        run = self.runs.get(job_id)
        if run is not None:
            return run.command
        for job in await self._jobs(vm):
            if job["job_id"] == job_id:
                return str(job["command"])
        return ""

    async def _kill(self, vm: WorkVm, arguments: Mapping[str, Any]) -> dict[str, Any]:
        job_id = str(arguments["job_id"])
        shell = self.deps.shell_for(vm)
        await shell(jobs.kill_argv(job_id, str(arguments.get("signal", "TERM"))), stdin=None, timeout=10.0, limit=4096)
        view = await self._wait(vm, {"job_id": job_id, "wait_seconds": 2})
        self._record(job_id, view)
        return view.result()

    async def _jobs(self, vm: WorkVm) -> list[dict[str, Any]]:
        shell = self.deps.shell_for(vm)
        return jobs.parse_list(await shell(jobs.list_argv(), stdin=None, timeout=LIST_SECONDS, limit=jobs.LIST_LIMIT))

    async def _status(self, session: LocalSession) -> dict[str, Any]:
        """The session's VM and its jobs; an implicit start in flight is reported `starting` before its row exists,
        with `started_at` and `queue_position` for a guest from `START_ANSWER` (an older one refuses fields its
        contracts do not know). It looks where the session's tool calls look (`_own_scope`). A task volume that does
        not open is answered as for every other tool (`_volume_for_call`), never as an empty list. The jobs of a VM on
        another device that could not be read are the tool error `unavailable` (`JOBS_UNREAD`), in time for the guest,
        and a VM that ended there ends here, as for every other tool (`_placed_call`)."""
        begun = time.monotonic()
        vm = await self._scoped_vm(session, self._own_scope(session))
        start = self._in_flight(session, vm)
        if vm is None:
            if start is None:
                return {"workvm": None, "jobs": []}
            vm = start.vm
        found: list[dict[str, Any]] = []
        if vm.state == "running":
            async with self._placed_call(vm, "workvm_status", {}, begun):
                left = _budget(30.0, begun, ANSWER_RESERVE + LIST_SECONDS)
                await self._volume_for_call(vm, session.task_id, "workvm_status", left)  # the jobs lie on it
                try:
                    found = [{**job, "started_at": _time(job["started_at"])} for job in await self._jobs(vm)]
                except WorkVmError:
                    if vm.remote_placement is not None:
                        raise CallFailed("unavailable", JOBS_UNREAD) from None
        state = vm.state if vm.state in ("starting", "running", "stopped") else "stopping"
        last = max(vm.last_used_at, self.last_call.get(vm.id, vm.last_used_at))
        workvm: dict[str, Any] = {
            "workvm_id": vm.id,
            "state": state,
            "scope": vm.scope,
            "cpus": vm.cpus,
            "memory_mib": vm.memory_mib,
            "disk_gib": vm.disk_gib,
            "created_at": _iso(vm.created_at),
            "last_used_at": _iso(last),
        }
        if start is not None and await current_guest(self.deps.db, session.vm_id, START_ANSWER):
            workvm["started_at"] = _iso(start.vm.created_at)
            workvm["queue_position"] = self._queue_position(start)
        return {"workvm": workvm, "jobs": found}

    # -- workspace mirror --------------------------------------------------------------------------------------

    async def push(self, env: Any, vm: WorkVm, session: LocalSession, root: str) -> dict[str, int]:
        """Mirror the changed files of the workspace (`root` below it) into `/workspace` (spec 11 section 3).

        Only changed files cross the guest link (FIX-02): the export names the keys of the last mirror (`known`), so
        the guest leaves out every file the VM already holds unchanged. A guest before `guest_features.KNOWN_EXPORT`
        gets no `known` and answers with every file, as before; one that refuses `known` all the same is asked again
        without it (`OLD_GUEST_REFUSALS`). The mirrors of one VM and session run one after the other, so a call the
        guest stopped waiting for and its repetition never export the workspace twice at once. An export that left
        out a file the plan needs (a mirror that does not match) is repeated without `known`. The durations go to the
        log (`runner.workvm push`)."""
        async with self.mirror_locks.setdefault((vm.id, session.id), asyncio.Lock()):
            begun = time.monotonic()
            previous = await records.mirror(self.deps.db, vm.id, session.id, root)
            new_guest = previous is not None and await guest_features.current_guest(
                self.deps.db, session.vm_id, guest_features.KNOWN_EXPORT
            )
            async with bulkio.scratch_dir(self.deps.scratch, _task_of(session.task_id)) as scratch:
                exported = Path(scratch) / "export.tar"
                await _export(env, session, root, exported, known=sync.known_keys(previous) if new_guest else None)
                exported_at = time.monotonic()
                transferred = await bulkio.run(sealfile.plain_size, exported)
                pushed = await self._mirror(vm, session, root, exported, previous)
                if pushed is None:
                    await bulkio.run(exported.unlink)
                    await _export(env, session, root, exported)
                    exported_at = time.monotonic()
                    transferred += await bulkio.run(sealfile.plain_size, exported)
                    pushed = await self._mirror(vm, session, root, exported, previous)
                    assert pushed is not None  # an export without `known` omits nothing
            done = time.monotonic()
        self.deps.log(
            f"runner.workvm push session_id={session.id} workvm_id={vm.id} files={pushed['files']}"
            f" bytes={pushed['bytes']} deleted={pushed['deleted']} transferred={transferred}"
            f" export_ms={_ms(exported_at - begun)} apply_ms={_ms(done - exported_at)} total_ms={_ms(done - begun)}"
        )
        return pushed

    async def push_export(self, vm: WorkVm, session: LocalSession, root: str, exported: Path) -> dict[str, int]:
        """Mirror a complete export (without `known`) of the workspace (`root` below it) into `/workspace`: the files
        changed since the last mirror of this VM and session (all of them into a fresh VM)."""
        previous = await records.mirror(self.deps.db, vm.id, session.id, root)
        pushed = await self._mirror(vm, session, root, exported, previous)
        if pushed is None:
            raise WorkVmError("workvm_sync_failed")
        return pushed

    async def _mirror(
        self, vm: WorkVm, session: LocalSession, root: str, exported: Path, previous: Mapping[str, str] | None
    ) -> dict[str, int] | None:
        """Push the files of `exported` that changed against `previous`; None (nothing pushed) when the export left
        out the content of one of them. The archive checks hash every member: they run in the threads of `bulkio`
        (HOT-49), as every file step of a mirror, so a large mirror never stalls the runner's other calls."""
        export = await bulkio.run(sync.read_export, exported)
        plan = sync.plan_push(previous, export)
        if plan.incomplete:
            return None
        files, size = len(plan.changed), 0
        if plan.changed or plan.deleted:
            packed = exported.with_name(exported.name + ".push")
            # names relative to ROOT: the helper applies below /workspace/ROOT (HOT-60: with `root` as the prefix too,
            # a `path` landed in /workspace/<path>/<path>/)
            files, size = await bulkio.run(sync.write_push_tar, exported, plan, packed, "")
            shell = self.deps.shell_for(vm)
            applied = await shell(
                ["sudo", "-n", jobs.HELPER, "apply", root], stdin=packed, timeout=SYNC_TIMEOUT, limit=4096
            )
            await bulkio.run(packed.unlink, missing_ok=True)
            if applied.returncode != 0:
                raise WorkVmError("workvm_sync_failed")
        await records.set_mirror(self.deps.db, vm.id, session.id, root, manifest=plan.manifest, at=self.deps.now())
        if root == ".":
            holders = {session.id: session.vm_id}
            self.baselines[vm.id] = unsaved.Baseline(session.id, self.deps.now(), holders)
        else:  # a part of the workspace: what the whole one holds is known again with its next mirror
            self.baselines.pop(vm.id, None)
        return {"files": files, "bytes": size, "deleted": len(plan.deleted)}

    async def _sync(self, env: Any, vm: WorkVm, session: LocalSession, arguments: Mapping[str, Any]) -> dict[str, Any]:
        direction = str(arguments["direction"])
        path = arguments.get("path")
        if direction == "to_vm":
            pushed = await self.push(env, vm, session, str(path) if path is not None else ".")
            return {"direction": direction, "path": path, **pushed, "skipped": 0}
        if path is None:
            raise CallFailed("params_invalid", "from_vm needs path: a directory of the workspace.")
        root = str(path)
        baseline = self.baselines.get(vm.id)  # before the pack: a mirror meanwhile begins a new one
        async with bulkio.scratch_dir(self.deps.scratch, _task_of(session.task_id)) as scratch:
            packed, workspace, merged = (Path(scratch) / name for name in ("vm.tar", "ws.tar", "merged.tar"))
            shell = self.deps.shell_for(vm)
            result = await shell(
                ["sudo", "-n", jobs.HELPER, "pack", root],
                stdin=None,
                timeout=SYNC_TIMEOUT,
                limit=SYNC_LIMIT,
                out=packed,
            )
            if result.returncode != 0 or result.truncated:
                raise WorkVmError("workvm_sync_failed")
            await _export(env, session, root, workspace, missing_ok=True)
            if not workspace.exists():
                _empty_export(workspace)
            mirrored = await records.mirror(self.deps.db, vm.id, session.id, ".")
            below = posixpath.normpath(root)  # `out/` and `./out` name what the manifest calls `out`
            prefixed = None if mirrored is None else _below(mirrored, below)
            outcome = await bulkio.run(sync.merge_from_vm, workspace, packed, prefixed, merged)
            await _import(env, session, root, merged)
            if baseline is not None:
                pack = await bulkio.run(sync.read_pack, packed)
                dropped = await bulkio.run(unsaved.deletions, pack, prefixed)
                gone = [f"{below}/{name}" for name in dropped if name not in outcome.kept]
                held = await bulkio.run(unsaved.values, pack, below)
                baseline.bring(session.id, session.vm_id, held, self.deps.now(), gone=gone)
        return {
            "direction": direction,
            "path": root,
            "files": outcome.files,
            "bytes": outcome.bytes,
            "deleted": outcome.deleted,
            "skipped": outcome.skipped,
        }


def _lima_suffix() -> str:
    return "wvm-" + secrets.token_hex(4)


def new_workvm_id() -> str:
    return "wvm-" + secrets.token_hex(4)


def _budget(requested: float, begun: float, reserve: float) -> float:
    """The seconds left until the guest stops waiting for the call (it waits `GUEST_MARGIN + requested`, at most
    `GUEST_MAX`), minus the runner's `reserve` for its answer; negative when the budget is spent."""
    return min(GUEST_MARGIN + requested, GUEST_MAX) - reserve - (time.monotonic() - begun)


def _remaining(requested: float, begun: float, reserve: float) -> float:
    """How long the job may still be waited for so the answer reaches the guest within its budget."""
    return max(0.0, min(requested, _budget(requested, begun, reserve)))


def _join_seconds(tool: str, arguments: Mapping[str, Any], begun: float) -> float:
    """How long an implicit-start call may wait for the start: at most `START_JOIN_SECONDS` within the budget of the
    call (`workvm_exec`: its `wait_seconds` and `ANSWER_RESERVE`; `workvm_browse`: 30 s and `BROWSE_RESERVE`, as for
    its page)."""
    exec_call = tool == "workvm_exec"
    requested = float(arguments.get("wait_seconds", 30)) if exec_call else 30.0
    reserve = ANSWER_RESERVE if exec_call else BROWSE_RESERVE
    return max(0.0, min(START_JOIN_SECONDS, _budget(requested, begun, reserve)))


def _minutes(seconds: float) -> str:
    """`seconds` in whole minutes for a sentence, at least one."""
    count = max(round(seconds / 60), 1)
    return "1 minute" if count == 1 else f"{count} minutes"


def _place_key(session: LocalSession, scope: str) -> tuple[str, str]:
    """Whose place a new VM of `scope` waits in (`Place`): the task for its task VM, else the session (its own VM, its
    test runs, its browser, its CI job, a login request)."""
    return (scope, session.task_id) if scope == "task" else (scope, session.id)


def _start_key(session: LocalSession, scope: str | None = None) -> tuple[str, str]:
    """The scope of a session's implicit VM, as `_vm_of` resolves it: a subagent's own session VM, and a main session's
    own one when it replaces its own session VM (`scope`, ADR-390); else the task VM."""
    own = session.parent_id is not None or scope == "session"
    return ("session", session.id) if own else ("task", session.task_id)


def _scope_key(vm: WorkVm) -> tuple[str, str]:
    """The scope of the VM as `request` names it (`requesting`): a session VM by its session, any other by its scope
    and task."""
    return ("session", str(vm.session_id)) if vm.scope == "session" else (vm.scope, vm.task_id)


def _mark(lima: Lima) -> str:
    """What the name of every work VM of the slot begins with (`_lima_suffix`)."""
    return lima.prefix + "wvm-"


def _rest(lima: Lima, named: Collection[str]) -> list[str]:
    """The slot's work VMs that are not in `named` and not listed `Stopped` (`WorkVms._guard_rest`)."""
    return [
        item.name
        for item in lima.list()
        if item.name.startswith(_mark(lima)) and item.name not in named and item.status != STOPPED
    ]


def _end_rest(lima: Lima, named: Collection[str]) -> None:
    """End them in one call, at the end of the daemon (`lima.hand_over`): no start follows it."""
    for name in _rest(lima, named):
        with contextlib.suppress(LimaError):
            lima.halt(name)


async def _to_the_end[T](coroutine: Awaitable[T]) -> T:
    """Run `coroutine` to its end even when the calling task is cancelled meanwhile (shielded, as `delete`) and return
    its value; a cancel that arrived is raised once it has ended."""
    future = asyncio.ensure_future(coroutine)
    cancelled = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return future.result()


async def _in_time[T](statement: Coroutine[Any, Any, T]) -> T:
    """The answer of the store to a step of the boundary guard, or `TimeoutError` after `STORE_SECONDS`: no VM runs on
    without the boundary because the store hangs. A step that hangs is cancelled but not waited for, since its cancel
    may hang as well."""
    task = asyncio.create_task(statement, name=f"{TEARDOWN}guard store")
    task.add_done_callback(lambda ended: ended.cancelled() or ended.exception())  # its late failure is no news
    try:
        await asyncio.wait({task}, timeout=STORE_SECONDS)
        if not task.done():
            raise TimeoutError
        return task.result()
    finally:
        task.cancel()


def _task_of(task_id: str) -> str | None:
    """The task a queued VM is for; None for the login VM (no task, `NO_ID`)."""
    return None if task_id == NO_ID else task_id


def _mark_queued(ticket: str) -> None:
    """Note the queue ticket of the implicit start the current task runs (none for any other request)."""
    start = _START.get()
    if start is not None:
        start.ticket = ticket


def _lap(phases: dict[str, float] | None, phase: str, since: float) -> float:
    """Record the seconds since `since` as `phase` (when phases are measured); returns the current monotonic time."""
    now = time.monotonic()
    if phases is not None:
        phases[phase] = now - since
    return now


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def _empty_export(path: Path) -> None:
    """A guest export of an empty directory (manifest only), for a `from_vm` path the workspace does not have yet."""
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    data = b'{"files":[],"skipped":[]}'
    with sealfile.open_write(path) as out, tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as archive:
        info = tarfile.TarInfo(sync.EXPORT_MANIFEST)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))


def _below(manifest: Mapping[str, str], root: str) -> dict[str, str]:
    prefix = root.rstrip("/") + "/"
    return {path[len(prefix) :]: sha for path, sha in manifest.items() if path.startswith(prefix)}


def _iso(value: datetime) -> str:
    """UTC with milliseconds and `Z`. Times read from the store come in the session time zone of PostgreSQL (the
    device's local zone), so the value is converted first, never formatted as it is."""
    return format_time(value)


def _time(milliseconds: int) -> str:
    from datetime import UTC  # noqa: PLC0415

    return _iso(datetime.fromtimestamp(milliseconds / 1000, UTC))


async def export_workspace(env: Any, session: LocalSession, target: Path) -> None:
    """The guest export of the whole workspace into `target` (raises `CallFailed` when it cannot be read); it stays
    on this device - a `test.run` exports into its own run VM, nothing of it goes to the hub (ADR-631 addendum of
    2026-12-12)."""
    await _export(env, session, ".", target)


async def export_directory(env: Any, session: LocalSession, root: str, target: Path) -> None:
    """The guest export of the workspace directory `root` into `target` (raises `CallFailed` when it cannot be
    read, also when it does not exist)."""
    await _export(env, session, root, target)


async def export_for_merge(env: Any, session: LocalSession, root: str, target: Path) -> None:
    """The export of `root` the files of a machine are merged into: an empty export when the workspace has no such
    directory yet (shared with the dedicated Macs, `agent_runner.mac.manager`)."""
    await _export(env, session, root, target, missing_ok=True)
    if not target.exists():
        _empty_export(target)


async def import_directory(env: Any, session: LocalSession, root: str, archive: Path) -> None:
    """Import a re-packed archive into the workspace directory `root` (replace; raises `CallFailed`)."""
    await _import(env, session, root, archive)


def remaining(requested: float, begun: float, reserve: float) -> float:
    """`_remaining` for the dedicated Macs (the same guest budget)."""
    return _remaining(requested, begun, reserve)


def iso(value: datetime) -> str:
    """A time in the contracts' form (UTC, milliseconds, `Z`); a time the store gave in its own zone is converted."""
    from datetime import UTC  # noqa: PLC0415

    return _iso(value.astimezone(UTC))


def below(manifest: Mapping[str, str], root: str) -> dict[str, str]:
    """The entries of a mirror manifest below `root`, relative to it."""
    return _below(manifest, root)


OLD_GUEST_REFUSALS = frozenset({"request_invalid", "size_exceeded"})
"""How a guest without `known` (FIX-02) refuses an export that names it: the schema refuses the field, the body limit of
1 MiB a long list."""


async def _export(
    env: Any,
    session: LocalSession,
    root: str,
    target: Path,
    *,
    missing_ok: bool = False,
    known: Sequence[str] | None = None,
    paths: Sequence[str] | None = None,
    head: int | None = None,
) -> None:
    """Export `root` of the session's workspace into `target`; `known` (FIX-02) and `head` (only the first bytes of
    each file, ADR-390) are left out again for a guest that refuses them (`OLD_GUEST_REFUSALS`)."""
    from agent_runner.github import snapshot  # noqa: PLC0415 - the github area imports the operation pipeline
    from agent_runner.guestlink.errors import GuestError, GuestRefused  # noqa: PLC0415

    try:
        guest = await snapshot.guest_for(env, session)
        async with guest, bulkio.FileSink(target) as sink:
            if paths is None:
                await guest.export_files(session.id, root, sink.write, known=known)
            else:  # only the listed files (the resource declarations, ADR-390)
                await guest.export_files(session.id, root, sink.write, paths=paths, head=head)
    except GuestRefused as error:
        target.unlink(missing_ok=True)
        if (known is not None or head is not None) and error.error in OLD_GUEST_REFUSALS:
            await _export(env, session, root, target, missing_ok=missing_ok, paths=paths)
            return
        if missing_ok and error.error == "not_found":
            return
        code = "params_invalid" if error.error == "path_invalid" else "unavailable"
        failed = ExportTooLarge if error.error == "size_exceeded" else CallFailed
        raise failed(code, _guest_text(error.error)) from None
    except (GuestError, snapshot.NoGuest):
        raise CallFailed("unavailable", "The workspace could not be read. Try again.") from None


async def _import(env: Any, session: LocalSession, root: str, archive: Path) -> None:
    from agent_runner.github import snapshot  # noqa: PLC0415
    from agent_runner.guestlink.errors import GuestError, GuestRefused  # noqa: PLC0415

    try:
        guest = await snapshot.guest_for(env, session)
        size = await bulkio.run(sealfile.plain_size, archive)  # the content of a sealed scratch file
        async with guest:
            await guest.import_files(session.id, root, bulkio.read_chunks(archive), replace=True, size=size)
    except GuestRefused as error:
        code = "params_invalid" if error.error == "path_invalid" else "unavailable"
        raise CallFailed(code, _guest_text(error.error)) from None
    except (GuestError, snapshot.NoGuest):
        raise CallFailed("unavailable", "The workspace could not be written. Try again.") from None


_ascii = resources.printable


def _guest_text(code: str) -> str:
    texts = {
        "path_invalid": "The path is not a valid directory of the workspace.",
        "size_exceeded": "The files are larger than the platform accepts (512 MiB, 100000 entries).",
        "not_found": "The directory does not exist.",
    }
    return texts.get(code, "The workspace could not be accessed. Try again.")


def sizes_fit(max_cpus: int, vm_class: str = vm_size.DEFAULT_CLASS) -> list[int]:
    """The cores a work VM of the device may have (for the harness context): the sizes of its class up to
    `decisions.workvm.max_size`."""
    return [cpus for cpus in vm_size.offered(vm_class) if cpus <= max_cpus]


def _kept_reason(kept: str, reason: str) -> str | None:
    """The `delete_reason` of a row whose deletion did not finish (`WorkVms._remove`): a row left `deleting` keeps why
    it goes (sweep, reconcile); a stopped VM left stopped keeps none, it is a stopped VM as before."""
    return reason if kept == "deleting" else None


def requested_cpus(params: Mapping[str, Any]) -> int | None:
    """The cores a request or a tool call names (`cpus`), None when it names none; a size name (`size`) or an invalid
    number is `OperationFailed` `vm_size_invalid` (`vm_size`)."""
    try:
        return vm_size.requested(params)
    except vm_size.VmSizeInvalid as error:
        raise OperationFailed(error.code, message=error.work_message) from None


def _cores(cpus: int, vm_class: str | None = None) -> int:
    """`cpus` checked as the cores of a new VM, a size of the table of the device's class (any class for None);
    `OperationFailed` `vm_size_invalid` otherwise."""
    try:
        return vm_size.cpus(cpus, vm_class)
    except vm_size.VmSizeInvalid as error:
        raise OperationFailed(error.code, message=error.message) from None
