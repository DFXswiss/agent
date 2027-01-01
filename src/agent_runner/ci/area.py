"""The CI area of `agent-runner`: what the CI controller asks over the local socket (spec 16 section 18.1).

No GitHub Actions and no GitHub runner (decision of 2026-11-30): a check is a command of `.agent/ci.json` that the
runner runs itself in a fresh work VM of scope `ci`, like a `test.run` (ADR-080), on the head of a pull request.

| Operation | Body | Answer |
|---|---|---|
| `pull` | `repo`, `number`, `org_id` (optional) | `owner`: task, workgroup, organization and creating session |
| `review` | `repo`, `sha`, `number`? | `first`: the defect-free Review 1 of the head (`records`, `record`, `unread`) |
| `capacity` | `cpus`, `owner`? | `fits`: a CI VM would start (`elsewhere`: on another device); else `reason` |
| `check` | `owner`, `key`, `archive`, `check` (name, command, cwd, cpus, timeout), `head`, `fetch`? | `check_id` |
| `joined` | `key` | `check_id` of the check the runner knows under the key, else None: it never starts one |
| `result` | `check_id` | `state`; final: `exit_code`, `duration_ms`, `ready_ms`, `summary`, `log`, `reason`, VM, job |
| `cancel` | `check_id`, `reason` | the check ends `cancelled` within one poll |
| `audit` | `task_id`, `target_id` (opaque, `TARGET`), `result`, `detail` | an audit row `ci.job` through the outbox |
| `report` | `owner`, `run`, `head`, `check`, `state`, `reason`, `check_id`, `queued_at` | an event `ci.check` |
| `vms` | - | `vms`: the CI VMs that are not deleted, with their state |
| `browser` | `owner`, `tool`, `arguments` | `url`, `title`, `ok`, `error` of one platform browser action (setup) |
| `app` | `slug` | the app "DFX Agent" whose statuses the merge gate counts (`app_login`, `<slug>[bot]`) |
| `build` | `owner`, `key`, `archive`, `build` (repo, branch, sha, cpus, timeout_seconds, max_bytes) | `check_id` |
| `budgets` | `budgets`, `apps`, `owners` (ADR-1051) | the hub's shared view of the controller's GitHub budgets |
| `retry` | `org`? | `retry`: the hub's schedule (`ci_retry` of the device state) or None; `org`: the named one |
| `starts` | - | `starts`: the hub's open starts of checks (`ci.starts`; none while its switch is off), `action` |
| `start_end` | `start_id`, `outcome` (`taken`, `refused`), `reason` | `state`: the hub ended it once; `automatic` |
| `reports` | `repo`, `sha` | what the hub holds of the controller's own check runs and statuses there (`ci.reports`) |
| `release` | `owner`, `repo`, `number`, `sha` | nothing: the hub keeps the release pull request it opened (ADR-4675) |

- **cpus** (owner rule of 2026-12-14): the size of a CI VM is its number of CPU cores; the sizes and their RAM come only
  from `agent_runner.vm_size`, which reads the catalogue `contracts/vm/packages.json`: a size of the table of the
  device's class; a value outside it is refused `vm_size_invalid`. The controller of an earlier version, and the
  controller for a check of `.agent/ci.json` that still names a former size during the transition (ADR-1085 D10),
  names `size` instead: its old names are read as cores by the `legacy_names` of the device's class
  (`vm_size.from_old_name`: xlarge is 12 cores on M6, 16 on M5), so a device keeps running; any other `size` is refused
  `vm_size_invalid` (`cpus_in`).

- **retry** (contracts/changes/CI-RETRY.md, KONZEPT E-76): the field `ci_retry` of the hub's latest device state,
  handed over unchanged once its shape fits (`schedule_of`: `attempts`, `backoff_s`, `reasons` and, when sent,
  `uncounted` in its bounds), else None - also from an older hub; before the first device state after a
  start of the runner it refuses `not_ready` (not known yet). The area decides nothing about it: the hub chose the
  schedule, the controller carries it out, and without it repeats nothing. A controller whose links lead to an
  organization's page names that organization as its configuration writes it (`org`: the ID, the unique name or a former
  one), and the answer's `org` is `{org_id, unique_name}` of the organization the same device state names behind it
  (`org_names`, ADR-2813, `org_behind`), None without one - also from an older hub.

- **build** (ADR-865 section 3, spec 16 section 18.8): the image build of a branch head for a build rule of the
  controller, run like a check (steps 1, 2 and 4 below, the same end states, `result` and `cancel` with its
  `check_id`, joined by `key`) with one difference: the command is never the repository's but the platform's fixed
  command (`build.command`), its time limit the rule's `timeout_seconds`. Once the command passed, the area copies the
  OCI archive (`build.IMAGE_PATH`) out of the VM into a new file of `images` (`area.json`; owner the runner's account,
  group the controller's, the file 0640; created with `O_EXCL | O_NOFOLLOW` and written and hashed through that open
  file only, since the controller's group may write the directory) with at most `max_bytes` bytes - a larger one ends
  the build `error` (`image_too_large`), a copy that fails `error` (`image_missing`), and the partial file is removed -
  and the final
  `result` names it: `image` = `{"name", "bytes", "sha256"}` (the file's name in `images`, its size and SHA-256). The
  build gets no credential. The CI controller orders no build any more (ADR-538 section 4c point 8); the builds the
  hub orders for the central executor are ADR-538 section 4c points 3 and 4.
- **central build** (`build_head`, ADR-538 section 4c point 3, called by `agent_runner.ci.central_build.build`, not
  over the socket): the same build without a repository and without a controller - the head archive is a file of the
  device's spool (where the executor's archive channel puts it), the owner is the rule's fixed task with its
  organization, workgroup and main session as the hub's order names them, so the credit check and the credit's cancel
  of a check apply and the VM is billed to that session; the archive goes to the file the order's upload takes.

- **measuring** (`measure`, ADR-2852, called by `agent_runner.ci.measuring`, not over the socket): the VM of a
  measuring run, run like a check the hub placed here (steps 1 to 5 above), with two differences: the area asks for the
  download links once the VM is there (`Check.sources`), since they hold for some minutes only, and the VM downloads the
  commit and the repositories beside it itself, each of those into a new directory at the root; and the command is the
  platform's fixed program (`measuring_program`), written with its order into `MEASURING_DIR` before the job starts, and
  the file it leaves there is the result (`Check.report`).

- **app**: the controller reads its app's slug from GitHub (`GET /app` with the app's JWT) and names it every tick;
  the area keeps `<slug>[bot]` in memory, so after a restart of the runner the merge gate refuses until the next tick
  names it again. No device file carries it.
- **pull**: a pull request counts only when a session of the platform created it: a succeeded
  `github.create_pull_request` of `runner.operation` with that repository (case-insensitive) and number that did not
  adopt a pull request open already (`result.existing`, D-12) and names no other GitHub ID of the pull request than
  the controller's `pull_id` where both name one (a repository made anew under the name), the newest one, else - a
  session of another device - the link that session's runner registered at the hub, read and opened with the
  workgroup key (`ci.links.HubPulls`, spec 16 section 18.6; `hub_unavailable` when the hub cannot answer). The owner
  is that operation's (or link's) task, workgroup and organization, and its session bears the runtime.
- **review**: this device's record of the defect-free Review 1 comment only; the controller reads a Review 1 comment
  posted on another device from GitHub itself (`controller.Controller._by_comments`). While the hub answers that the
  review records decide for the repository (docs/platform/pull-request-records.md, switch `records_decide`), the
  answer is the hub's count of a clean Review 1 record of the head of the pull request `number` (`records` true,
  `full_suite.ReviewFacts`), false when that read failed, with the reason in `unread`, what the record is in `record`
  (`record_of`), and the controller reads no comment. With the switch off the runner answers from this device's
  record alone, without a hub call (`review_records.read` returns `COMMENTS` before any request). The hub's count is
  asked beside the runner's main loop (`ci.beside`), so a busy loop does not delay it.
- **check** answers at once; a check with the same `key` that runs or ran within `KEEP_S` is joined (a restarted
  controller asks again) unless the controller cancelled it as `superseded` (the head or the base's definition came
  back, so the check is wanted again) or `stopped` (`NOT_JOINED`), else the new check runs in its own task of the
  area:
  1. a fresh VM (`WorkVms.obtain` with scope `ci` and kind `ci`: the warm pool, else the device's queue and admission
     and a cold clone; an organization without credit gets none). Its row names the owner, so its runtime is billed
     along the pull request's chain (decision D-13). The bearer is a stand-in of the owner's session (`bearer`). A
     refusal ends the check `error` with the refusal's own code (`upstream_error`, `device_short`, `timeout`, ...; the
     task volume's `volume_failed` instead of `workvm_unavailable`), so its status names the real fault;
  2. the head archive `<spool>/<archive>` (written by the controller, `.tar.gz` of GitHub's tarball) is unpacked into
     `/workspace` (`UNPACK_SCRIPT`, the top directory of GitHub's archive stripped);
  3. the command runs with `bash -lc` as root in `/workspace/<cwd>` (the job helper of the work VMs), with the head it
     checks as its environment when the controller named it (the optional `head`: `repo`, `number`, `sha`,
     `base_ref`; `head_env`, ADR-817): `AGENT_CI_REPOSITORY`,
     `AGENT_CI_PULL_REQUEST`, `AGENT_CI_HEAD_SHA` and `AGENT_CI_BASE_REF` - names and numbers the controller read at
     GitHub, no credential - so a command can rebuild the history GitHub's archive leaves out; a check of the hub's own
     queue also finds the merge base of its head unpacked in `AGENT_CI_BASE_DIR` (`/base`), the commit in
     `AGENT_CI_BASE_SHA` (`Base`); the area follows
     it every `POLL_S` seconds until it ended, `timeout_seconds` passed on the **host clock** (`timed_out`: the job is
     killed), the credit of the organization was used up (`cancelled`, `credit_exhausted`), the controller cancelled
     it (`cancelled`, e.g. `superseded` by a newer head) or the VM stopped answering (`error`, `vm_lost`).
     **A poll that gets no answer does not end the check** (HOT-45, like a test run, `testrun.LOST_SECONDS`): under
     full load - several checks of one head start together and each fills its VM - one `limactl shell` call may take
     longer than its budget. The area asks again every `POLL_S` seconds and reports the silence to the work VMs
     (`WorkVms.unheard`: their alarm after `UNRESPONSIVE_SECONDS`); only after `LOST_S` seconds without any answer
     (log line `runner.ci unresponsive check_id= silent_s=`) does the check end `vm_lost`. It ends `vm_lost` at once
     when the VM no longer knows the job (`workvm_job_unknown`) or its row is no longer `running` (the VM was deleted
     or stopped meanwhile), `cancelled` at once on a cancel or used-up credit, and `timed_out` at its time limit;
  4. **always**: the summary counts are read from the output's tail and the log reference is taken (`{bytes, kept:
     "nowhere"}`: the complete output goes with the VM - the hub stores no full log, ADR-080 addendum of 2026-12-12;
     the commit status never carries output) and the VM is deleted - in a `finally`, shielded from cancellation. The
     state is `passed` (exit code 0), `failed`, `timed_out`, `cancelled` or `error`.
  5. **hard lifetime** (ADR-1849, `workvm.lifetime`): while the hub names `run_vm_lifetime`, it is read once per
     check or build before its VM is obtained (a value the runner cannot read ends the check `error`,
     `decision_missing`, before any VM is used), and the VM lives at most that long from its allocation (after the
     queue): unpacking, the command and a build's image copy run as one task the host cancels at
     `Lifetime.work_until`; the command's limit is its own `timeout_seconds` or what is left of the life when that is
     shorter; a check the life ended is `timed_out` with the reason `lifetime` (never retried by the hub's schedule);
     the summary and timeline take at most the hub's `finalize_seconds`; a deletion that is not confirmed is logged
     `runner.alert run_vm_cleanup_pending` and repeated by the sweep. One command per VM as before.
- **joined** (ADR-4463): what a `check` with this `key` would join, and never a new check. The controller asks it when
  the answer to the start of a check an admin released past the review rule was lost: that release allows one execution,
  so it sends `check` for the key once and only asks from then on. Where the area knows no such check - it ended longer
  than `KEEP_S` ago, or it did not outlive a restart of the runner - it answers `check_id` None and closes the key
  (`closed`): a `check` of it that arrives late is refused `key_closed`, so the answer stays true.
- **report** (ADR-691): one state of one check for the page of the head on agent.dfx.swiss - an event `ci.check` of
  the owner's workgroup, task and session with `ref` = `run` (the head as the controller follows it; `head` names its
  `repo`, `number` and `sha`), sealed and signed like every event of this device (`emit`). The controller names the
  head, the check, its state (`REPORT_STATES`: also `held` for Review 1 and `superseded`), the reason and when the head
  was queued; everything the area knows itself it takes from its own record of `check_id` - start and end, duration,
  exit code, the summary counts, the log reference and the job ID of a job with output (`job_id`) - and a `check_id`
  of another owner or check is refused. A final report of a check the area has not ended yet (it still reads the
  summary and deletes the VM) is answered `not_ready` (`NOT_READY`) and asked again. A reason off the closed list is
  `other`. No command and no environment goes into the event, and of the output only the masked failure tail of a red
  check (`tail`, at most 8 KiB, `ci.tail`; ADR-080 clarification of 2026-12-16).
- A final result stays readable for `KEEP_S` seconds.
- **A restart of the runner** (ADR-1929, amendment of 2026-12-30) ends no check of the controller. The area keeps each
  one in a sealed file (`Area.keep`, `ci.keep`), and the next runner takes it up under its ID and key before it answers
  the socket (`take_up`): a check whose job runs is followed in its VM (which `workvm.checkkeep` spares) to the deadline
  fixed when it began, one that ended keeps its result, one of which nothing ran is started, and one on another device
  is followed at the hub. The controller sees no more than a runner that does not answer for a moment. What did not
  outlive the restart - the VM went with a reboot, or no record could be written - ends `error` `runner_restarted`
  (`result` answers `not_found` for the latter, which the controller names so): the controller never repeats it silently
  but by the hub's schedule (**retry**), with a new key and a visible `pending` "retry <n>/<attempts>" status. The
  builds and the measuring runs are not kept: a restart ends them, and the hub orders them again.
- **browser** acts only for the open main session of a task that the workgroup's latest verified `settings.workgroup`
  names in `fixed_tasks` (CI-04) and that this device runs; any other `owner` is refused `owner_not_fixed`.

**A device short of room** (ML-20, spec 16 section 18.1a, `agent_runner.ci.placed`): `capacity` answers `fits` when
the admission would start a CI VM now, and otherwise what keeps it (`reason`: no ready image, no room, the
admission's reason or the disk room). While the hub names `ci_place` true in the device state (only while the switch
`ci_check_anywhere` is on; `ci_placements` alone also comes while it is off and placements here are open) and the
controller names the owner, a device without room asks the hub whether another device of the owner's workgroup has room
and answers `elsewhere`; the controller then names the head's download link (`fetch`), and `check` hands the check to
the hub (`_remote`), which places it on a device with room. That device claims the check at the hub before it obtains
the VM (`placed.carry`, D-14) and only then runs it (`placed_check`), and its CI VM
downloads the head from GitHub itself (`FETCH_SCRIPT`): the hub stores no copy of code (ADR-631, addendum of
2026-12-12), and the device's runner none either (D-2020-14). Without room anywhere,
and while the switch is off, the controller keeps the check queued here and names the reason in its status. A
controller before the reason reads only `fits`.

Every step is a log line with IDs only (`runner.ci ...`); refusals and failures never carry the request's content.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

import psycopg
from psycopg.rows import dict_row

from agent_runner import bulkio, vm_size
from agent_runner.admission import CI, REASONS
from agent_runner.ci import keep as ci_keep
from agent_runner.ci import reports as ci_reports
from agent_runner.ci import starts as ci_starts
from agent_runner.ci.build import COPY_SCRIPT, IMAGE_PATH, external_command
from agent_runner.ci.build import SHA as BUILD_SHA
from agent_runner.ci.build import command as build_command
from agent_runner.ci.definition import COMMAND_MAX, CWD, NAME, TIMEOUT_MIN
from agent_runner.ci.github import ARCHIVE_MAX, REF
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.repos import SIZE_CODE, CpusInvalid, cpus_of, old_cpus, org_name_of, repo_name
from agent_runner.ci.setup import SLUG
from agent_runner.ci.tail import TAIL_STATES, failure_tail
from agent_runner.crypto.encoding import format_time
from agent_runner.github import budgets as budget_reports
from agent_runner.github import review_records
from agent_runner.operations import creations
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sessions import records as session_records
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import full_suite, jobmemory, jobs, lifetime, records, runkeep
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import CI_SCOPE, SYNC_TIMEOUT, WORKSPACE, CallFailed, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.testrun import ANSWER_MARGIN, LOST_SECONDS, NOWHERE, TAIL_CHARS, log_reference, summarize

POLL_S = 5.0
LOST_S = LOST_SECONDS
"""A check ends `error` (`vm_lost`) only when its VM gave no answer at all for this long (HOT-45, like a test run)."""
KEEP_S = 3600.0
ORDER_TIMEOUT_MAX = 21600
"""The longest `timeout_seconds` a check or build order may carry into the area (`spec_of`, `Area.build`): the bound
from before the addendum of 2026-12-24 to ADR-1849, kept as the transport bound: a check order an older controller
placed from a `.agent/ci.json` it read with the former bound still runs, and the VM's life cuts it
(`lifetime.Lifetime.work_until`). New definitions and build rules ask for at most `definition.TIMEOUT_MAX`; the central
executor refuses a stored rule above it before it orders a build."""
NUMBER_MAX = 2**31 - 1
PULL_ID_MAX = 2**63 - 1
"""The largest GitHub ID of a pull request the op `pull` takes (`pull_id`, PostgreSQL's `bigint`)."""
PULL_ROWS = 64
"""At most this many creations of one repository name and number the op `pull` reads, newest first: each reuse of the
name after a deletion adds one, so more than a few never occur."""
UNPACK_SCRIPT = 'umask 022 && mkdir -p "$1" && exec tar -xz --no-same-owner --strip-components=1 -f - -C "$1"'
FETCH_SCRIPT = (
    'umask 077 && IFS= read -r url && t="$(mktemp)"'
    ' && curl -fsS --proto =https --max-redirs 0 --max-filesize "$2" --max-time "$3" -o "$t" -- "$url"'
    ' && [ "$(wc -c < "$t")" -le "$2" ]'
    ' && umask 022 && mkdir -p "$1" && tar -xz --no-same-owner --strip-components=1 -f "$t" -C "$1" && rm -f "$t"'
)
"""A check the hub placed on this device (ML-20, `Check.fetch`): the CI VM downloads the head's archive from the
order's short-lived codeload link itself, from inside the VM (the link on stdin, never in an argument; at most
`ARCHIVE_MAX` bytes, no redirect followed, only HTTPS), and unpacks it as `UNPACK_SCRIPT` does. The runner on the host
neither downloads it nor keeps a copy (D-2020-14)."""
FETCH_SECONDS = int(SYNC_TIMEOUT) - 30
"""The download's own bound inside the VM, below the shell call's (`SYNC_TIMEOUT`): transport
(`tests/platform/runner_decisions/not-decisions.json`)."""
MEASURING_DIR = "/var/lib/agent-measuring"
"""Where the program of a measuring run, its order and its report are in the VM: outside of the repository."""
MEASURING_PROGRAM = Path(__file__).with_name("measuring_program.py")
MEASURING_COMMAND = (
    f"exec python3 -I {MEASURING_DIR}/program.py {MEASURING_DIR}/order.json {WORKSPACE} {MEASURING_DIR}/report.json"
)
BESIDE_SCRIPT = 'umask 022 && exec mkdir -- "$1"'
"""The directory of a repository beside the measured one: a new one, so no name from the hub fills one of the VM's."""
BASE_FOLDER = "base"
BASE_DIR = f"/{BASE_FOLDER}"
"""Where a check finds the merge base of its head (`Base`): outside of `/workspace`, so no command of the repository
takes it for a part of the head."""
PUT_SCRIPT = 'umask 077 && mkdir -p "$(dirname "$1")" && exec cat > "$1"'
REPORT_MAX = 4 * 1024**2
"""The most bytes of a report: 200 rows with a line of 4 KiB each and their names."""
SECONDS_ENV = "AGENT_CI_SECONDS"
"""The time limit of the job of a measuring run, which its VM's life may have shortened: the program ends before it."""
ARCHIVE = re.compile(r"[A-Za-z0-9_-]{1,120}\.tar\.gz")
CHECK_ID = re.compile(r"ck-[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
KEY = re.compile(r"[A-Za-z0-9._/#@-]{1,400}")
"""The controller's key of a check (repository, pull request, head, digest of the definition, name): a second `check`
with it joins."""
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TARGET = re.compile(r"ci:[0-9a-f]{24}(?::[0-9a-f]{8})?")
"""The controller's opaque audit target of a head or check (`controller.target_of`); nothing else reaches the hub."""
RESTARTED = "runner_restarted"
"""The end of a check that a restart of the runner cut: the hub's retry schedule runs it again (**retry**)."""
SUPERSEDED = "superseded"
STOPPED = "stopped"
CANCEL_REASONS = frozenset({SUPERSEDED, "closed", STOPPED})
NOT_JOINED = frozenset({SUPERSEDED, STOPPED})
"""The cancel reasons after which a `check` of the same key runs anew instead of joining: the head or the base's
definition came back (`superseded`), or the controller stopped the check (`stopped`: a light check of a pull request
that became a draft without the label `ci`, or a head refused after a restart). The controller starts a stopped light
check again under a new key (`Run.attempt`), but a restarted controller that no longer knows the attempts of a check
that ended asks for the first key again (post-merge Review 1 of #895): joining would hand it the stopped check's
`cancelled` instead of a result."""
RESULTS = frozenset({"ok", "denied", "failed"})
DETAIL_KEYS = (
    "stage",
    "event",
    "basis",
    "reason",
    "result",
    "cpus",
    "duration_ms",
    "workvm_id",
    "job_id",
    "check_id",
)
"""The keys of a `ci.job` detail; `job_id` (JOB-TIMELINE) and `check_id` (the check whose `ci.check` event holds the
failure tail: the row's log reference) may be absent (a controller of an earlier version). A controller of an earlier
version names `size` instead of `cpus`: the area reads its old name as cores (`cpus_in`) and sends `cpus`, so the hub
gets the cores only."""
DETAIL_REQUIRED = tuple(key for key in DETAIL_KEYS if key not in ("job_id", "check_id"))
DETAIL_OPTIONAL = frozenset({"cpus", "job_id", "check_id"})
"""The keys of a `ci.job` detail that the hub takes absent but never null (`audit`)."""
FINAL = frozenset({"passed", "failed", "timed_out", "cancelled", "error"})
BROWSER_TOOLS = frozenset({"browser_navigate", "browser_evaluate", "browser_click", "browser_snapshot", "browser_wait"})
"""The actions `agent-ci setup` needs; never typing, uploads or downloads."""
REPORT_KIND = "ci.check"
NOT_READY = "not_ready"
"""The answer to a final report of a check the area has not ended yet (summary and log reference not taken): ask
again."""
ROOM_REASONS = frozenset({*REASONS, "image", "slot"})
"""What `capacity` names against a CI VM (`reason`): the admission's reasons and `workvm.manager.NO_IMAGE`,
`NO_SLOT` (`WorkVms.start_refusal`)."""
REPORT_STATES = frozenset({"held", "queued", "running", "superseded"}) | FINAL
"""The states of a `ci.check` event (`contracts/events/objects.json#/$defs/body_ci_check`)."""
REPORT_FINAL = REPORT_STATES - {"held", "queued", "running"}
REPORT_REASONS = frozenset(
    {
        "superseded",
        "closed",
        "stopped",
        "cancelled",
        "credit_exhausted",
        "vm_lost",
        "transfer_failed",
        "start_failed",
        "workvm_unavailable",
        "timeout",
        "limit_exceeded",
        "runner_restarted",
        "archive_missing",
        "checks_unavailable",
        "lifetime",
    }
)
"""The closed reasons of a `ci.check` event; any other code is reported as `other`."""
BUILD_NAME = "build"
"""The name of a build's spec (`Spec.name`): a build is not a check of `.agent/ci.json`."""
BUILD_MAX_BYTES = (1024**2, 64 * 1024**3)
"""The bounds of a build's `max_bytes` (those of a build rule, `buildrule.MAX_BYTES_RANGE` of the hub's format)."""
IMAGE_COPY_TIMEOUT = 1800.0
"""Seconds for copying an image archive out of its VM."""
IMAGE_TOO_LARGE, IMAGE_MISSING = "image_too_large", "image_missing"
IMAGE_FILE = re.compile(r"[0-9a-f]{24}\.tar")
"""The name of an image archive in `images` (`Area.build`)."""
REASON = re.compile(r"[a-z_]{1,40}")
SCHEDULE_REASON = re.compile(r"[a-z][a-z0-9_]{0,39}")
"""A reason of the hub's retry schedule, exactly the contract's pattern (`ci_retry.reasons` of
`contracts/api/device-state.response.json`): `schedule_of` refuses a schedule only for a reason the hub could not
have sent, never for one it may send (a digit)."""
Source = tuple[str | None, str]
"""What the VM of a measuring run downloads: a directory at the root, None for `WORKSPACE`, and the link."""
VmStep = tuple[str, list[str], bytes | Path | None]
"""A script run in the VM before the command, its arguments and its stdin."""
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
"""The contracts' time (`crypto.encoding.format_time`)."""


@dataclass(frozen=True)
class Owner:
    """The task a check runs for, its workgroup and organization, and the session that bears its runtime."""

    org_id: str
    wg_id: str
    task_id: str
    session_id: str

    def body(self) -> dict[str, str]:
        return {"org_id": self.org_id, "wg_id": self.wg_id, "task_id": self.task_id, "session_id": self.session_id}


def owner_of(value: object) -> Owner:
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    ids = [value.get(key) for key in ("org_id", "wg_id", "task_id", "session_id")]
    if not all(isinstance(ident, str) and UUID.fullmatch(ident) for ident in ids):
        raise LinkRefused("request_invalid")
    return Owner(*(str(ident) for ident in ids))


def _head_of(body: Mapping[str, Any]) -> tuple[int, str]:
    """The `number` and head `sha` of a pull request a body names; `request_invalid` for anything else."""
    number, sha = body.get("number"), body.get("sha")
    if type(number) is not int or not 0 < number <= NUMBER_MAX or type(sha) is not str or SHA.fullmatch(sha) is None:
        raise LinkRefused("request_invalid")
    return number, sha


def bearer(owner: Owner, at: datetime) -> LocalSession:
    """The stand-in session of a CI VM's owner: the work VM machinery reads its IDs (task, organization, workgroup,
    session) and nothing else of a CI VM's session."""
    return LocalSession(
        id=owner.session_id,
        task_id=owner.task_id,
        org_id=owner.org_id,
        wg_id=owner.wg_id,
        vm_id=None,
        parent_id=None,
        depth=0,
        state="working",
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=None,
        created_at=at,
        ready_at=None,
        ended_at=None,
    )


def cpus_in(value: Mapping[str, Any], vm_class: str | None = None) -> int:
    """The cores a body names (module docstring, **cpus**): `cpus`, a size of the table of the device's class (any
    class for None), else a former `size` name read by the class's `legacy_names` (an earlier controller, or a check of
    `.agent/ci.json` that still names one during the transition); `vm_size_invalid` otherwise (also for a body with
    neither, and for one with both: which one counts would be a guess)."""
    if "cpus" in value and "size" in value:
        raise LinkRefused(SIZE_CODE)
    if "cpus" in value:
        try:
            return cpus_of(value["cpus"], vm_class)
        except CpusInvalid:
            raise LinkRefused(SIZE_CODE) from None
    cpus = old_cpus(value.get("size"), vm_class or vm_size.DEFAULT_CLASS)
    if cpus is None:
        raise LinkRefused(SIZE_CODE)
    return cpus


def memory_mib(cpus: int, vm_class: str = vm_size.DEFAULT_CLASS) -> int:
    """The RAM in MiB of a CI VM of `cpus` cores on a device of the class, as the catalogue of `vm_size` gives it (the
    area asks with the class of its device, `WorkVms.deps.settings.vm_class`)."""
    return vm_size.memory_mib(cpus, vm_class)


def class_of(workvms: object) -> str | None:
    """The class of the device (`WorkVms.deps.settings.vm_class`), None without one (a test double)."""
    found = getattr(getattr(getattr(workvms, "deps", None), "settings", None), "vm_class", None)
    return found if isinstance(found, str) and found in vm_size.CLASSES else None


@dataclass(frozen=True)
class Spec:
    """One check as the controller sends it (`definition.Check`)."""

    name: str
    command: str
    cwd: str
    cpus: int
    timeout_seconds: int


def spec_of(value: object, vm_class: str | None = None) -> Spec:
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    name, command, cwd, timeout = (value.get(key) for key in ("name", "command", "cwd", "timeout_seconds"))
    cpus = cpus_in(value, vm_class)
    if (
        not isinstance(name, str)
        or NAME.fullmatch(name) is None
        or not isinstance(command, str)
        or not 0 < len(command) <= COMMAND_MAX
        or "\x00" in command
        or not isinstance(cwd, str)
        or (cwd != "." and (CWD.fullmatch(cwd) is None or cwd.startswith("/") or ".." in cwd.split("/")))
        or not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not TIMEOUT_MIN <= timeout <= ORDER_TIMEOUT_MAX
    ):
        raise LinkRefused("request_invalid")
    return Spec(name, command, cwd, cpus, timeout)


def _create_image(path: Path) -> BinaryIO:
    """The new, empty file of a build's archive, open for writing and reading (0640; in `images` it gets the group of
    the controller's account). `images` is writable by the controller's group, so the file is never opened by its name
    again: `O_EXCL | O_NOFOLLOW` here, then the copy writes and the digest reads through this file (module docstring,
    **build**)."""
    handle = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640), "w+b")
    os.fchmod(handle.fileno(), 0o640)
    return handle


def _digest_image(handle: BinaryIO) -> tuple[int, str]:
    """The size and SHA-256 of a build's archive, read in pieces from its open file."""
    digest, size = hashlib.sha256(), 0
    handle.seek(0)
    while piece := handle.read(1024 * 1024):
        digest.update(piece)
        size += len(piece)
    return size, digest.hexdigest()


ATTEMPTS_MAX = 10
"""The contract's largest `attempts` of `ci_retry` (`contracts/api/device-state.response.json`)."""
BACKOFF_MAX_S = 3600
"""The contract's largest value of `backoff_s` of `ci_retry`: no wait the hub can send is longer, so a wait the
controller's ledger keeps is never waited longer either (`Controller._resume`)."""


def _count(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def record_of(found: review_records.Reviews) -> str:
    """What the hub's answer of `review` names of the head's Review 1 record while the records decide (`record` of
    **review**): `clean` - it counts; `unread` - the hub's answer could not be read (`unread` names why); `missing` - no
    record of the head counts (none, or none any more); `not_clean` - its record names a merge blocker."""
    if found.unread is not None:
        return "unread"
    if found.review1 is None:
        return "missing"
    return "clean" if found.clean(1) else "not_clean"


def reviewed_head(body: Mapping[str, Any]) -> tuple[str, str, int | None]:
    """The repository, head and pull request number (None: not named) a `review` asks for; `request_invalid` else."""
    repo, sha, number = repo_name(body.get("repo")), body.get("sha"), body.get("number")
    if repo is None or not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise LinkRefused("request_invalid")
    if number is None:
        return repo, sha, None
    if not isinstance(number, int) or isinstance(number, bool) or not 0 < number <= NUMBER_MAX:
        raise LinkRefused("request_invalid")
    return repo, sha, number


async def recorded_review(body: Mapping[str, Any], facts: full_suite.ReviewFacts | None) -> Mapping[str, Any] | None:
    """The answer of `review` from the hub's records (`facts`), None while the comments decide. It touches no state of
    the area, so it also runs beside the main loop (`ci.beside`)."""
    repo, sha, number = reviewed_head(body)
    found = None if facts is None else await facts(repo, sha, number)  # none: a harness without a hub
    if found is None or not found.records:
        return None
    answer: dict[str, Any] = {"first": found.clean(1), "records": True, "record": record_of(found)}
    if found.unread is not None:
        answer["unread"] = review_records.unread_code(found.unread)  # the controller logs why
    return answer


def schedule_of(value: object) -> dict[str, Any] | None:
    """The hub's field `ci_retry` (`contracts/api/device-state.response.json`) when its shape fits the contract - the
    bounds are the contract's, so a field the hub could not have sent is not handed on - else None (module docstring,
    **retry**). It is passed on as it came: which reasons, how many runs and how long between them is the hub's. The
    reasons whose runs do not count (`uncounted`) are handed on only when the hub sent them; the schedule of a heavy
    check an older hub sends (`heavy`) is read past, since none runs in the CI (ADR-4552)."""
    if not isinstance(value, Mapping):
        return None
    waits = value.get("backoff_s")
    runs = _runs_of(value)
    if (
        value.get("api") != 1
        or runs is None
        or not isinstance(waits, list)
        or not 1 <= len(waits) <= ATTEMPTS_MAX - 1
        or not all(_count(wait, 0, BACKOFF_MAX_S) for wait in waits)
    ):
        return None
    found = {**runs, "backoff_s": list(waits)}
    if "uncounted" in value:
        if not _reasons(value["uncounted"]):
            return None
        found["uncounted"] = list(value["uncounted"])
    return found


def _runs_of(value: Mapping[str, Any]) -> dict[str, Any] | None:
    """`{attempts, reasons}` of a schedule (`schedule_of`) within the contract's bounds, else None."""
    runs, reasons = value.get("attempts"), value.get("reasons")
    if not _count(runs, 1, ATTEMPTS_MAX) or not isinstance(reasons, list) or not _reasons(reasons):
        return None
    return {"attempts": runs, "reasons": list(reasons)}


def _reasons(value: object) -> bool:
    """A list of reasons within the contract's bounds (`schedule_of`)."""
    return (
        isinstance(value, list)
        and 1 <= len(value) <= 32
        and all(isinstance(reason, str) and SCHEDULE_REASON.fullmatch(reason) for reason in value)
    )


def org_behind(value: object, segment: str) -> dict[str, Any] | None:
    """`{org_id, unique_name}` of the organization of the hub's field `org_names`
    (`contracts/api/device-state.response.json`) whose ID, current or former name `segment` is; None without one, also
    for an entry out of form (`repos.org_name_of`). A name belongs to one organization for ever, so at most one fits."""
    for item in value if isinstance(value, list) else []:
        found = org_name_of(item)
        if found is None:
            continue
        former = item.get("former_names")
        if segment in (found.org_id, found.unique_name) or (isinstance(former, list) and segment in former):
            return {"org_id": found.org_id, "unique_name": found.unique_name}
    return None


HEAD_KEYS = ("repo", "number", "sha", "base_ref")
"""The head a check runs on as the controller names it (`head_env`)."""


def head_env(value: object) -> tuple[tuple[str, str], ...]:
    """The environment of a check's command from the head the controller names (module docstring step 3); none when it
    names none (an older controller). Every value is checked, so nothing but a repository name, a number, a commit SHA
    and a branch name reaches the VM."""
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    repo, number, sha, base = (value.get(key) for key in HEAD_KEYS)
    # the base branch by the controller's own rule for it (`github.REF`), so every head it accepts is one this takes
    if (
        repo_name(repo) is None
        or not isinstance(number, int)
        or isinstance(number, bool)
        or not 1 <= number <= NUMBER_MAX
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(base, str)
        or REF.fullmatch(base) is None
    ):
        raise LinkRefused("request_invalid")
    return (
        ("AGENT_CI_REPOSITORY", str(repo)),
        ("AGENT_CI_PULL_REQUEST", str(number)),
        ("AGENT_CI_HEAD_SHA", sha),
        ("AGENT_CI_BASE_REF", str(base)),
    )


@dataclass(frozen=True)
class Base:
    """The merge base of a check's head with its base branch: the commit and its short-lived codeload link, which the CI
    VM downloads itself into `BASE_DIR`."""

    sha: str
    url: str

    @property
    def env(self) -> tuple[tuple[str, str], ...]:
        """What the command finds of it: the directory and the commit, never the link."""
        return (("AGENT_CI_BASE_DIR", BASE_DIR), ("AGENT_CI_BASE_SHA", self.sha))


@dataclass
class Check:
    check_id: str
    key: str
    owner: Owner
    spec: Spec
    archive: Path | None
    """The head archive in the controller's spool; None for a check the hub placed here (`fetch`)."""
    env: tuple[tuple[str, str], ...] = ()
    """The command's environment (`head_env`)."""
    state: str = "queued"
    reason: str | None = None
    exit_code: int | None = None
    duration_ms: int = 0
    ready_ms: int | None = None
    output_bytes: int = 0
    summary: dict[str, int | None] | None = None
    log: dict[str, Any] | None = None
    tail: str | None = None
    """The masked failure tail of a red check (`ci.tail.failure_tail`): only in its `ci.check` event, never in the
    controller's answer."""
    workvm_id: str | None = None
    job_id: str | None = None
    job_started_at: datetime | None = None
    """When the job started (the runner's clock), the start of its timeline's window (JOB-TIMELINE)."""
    cancel: str | None = None
    ended_at: float | None = None
    task: asyncio.Task[None] | None = None
    started: str | None = None
    """When the check's VM was ready and its command began (wall clock, `format_time`)."""
    finished: str | None = None
    """When the check ended (wall clock, `format_time`)."""
    hub_placed: bool = False
    image_max: int | None = None
    """A build (`Area.build`): the bound of its image archive; None: a check."""
    image_target: Path | None = None
    """A build: the file of `images` its archive is copied into."""
    image: dict[str, Any] | None = None
    """A build that passed: the archive's `name`, `bytes` and `sha256` (`Area.build`)."""
    url: str | None = None
    """The head's short-lived download link the controller named (ML-20): the check may run on another device."""
    placement: str | None = None
    """The hub's placement of a check that runs on another device (`agent_runner.ci.placed`); None: on this one."""
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))
    """The run nonce of this record, made when the check starts: with the key it gives the ticket of the hub's placement
    (`agent_runner.ci.placed.ticket_of`), reused only for the repeats of a request whose answer was lost (`_remote`), so
    a re-run of the same key never adopts the placement of an earlier run (Review 2 defect 2)."""
    fetch: str | None = None
    """A check the hub placed on this device (ML-20, `Area.placed_check`): the head's short-lived codeload link, which
    its CI VM downloads itself (`FETCH_SCRIPT`)."""
    base: Base | None = None
    """A check of the hub's own queue: the merge base its CI VM downloads beside the head."""
    sources: Callable[[], Awaitable[list[Source] | None]] | None = None
    """A measuring run: asks for the links the VM downloads, once it is there; None: there are none."""
    files: tuple[tuple[str, bytes], ...] = ()
    """A measuring run (`Area.measure`): the files written into `MEASURING_DIR` before the job starts."""
    report: bytes | None = None
    """A measuring run: what its program left in `report.json`; None when it left none."""
    kept: bool = False
    """The area keeps the check over a restart of the runner (`ci.keep`): a controller's check of an area with a folder
    (`Area.keep`), never a build or a measuring run, nor one whose record could not be written."""
    order: str | None = None
    """The hub's placement of a check that another device's controller ordered (`Area.placed_check`); None: this
    device's controller did."""
    begun: ci_keep.Begun | None = None
    """The job of a kept check, from right before its start on."""
    taken: bool = False
    """Taken up after a restart, and its VM has not answered for the job yet."""
    saving: asyncio.Lock = field(default_factory=asyncio.Lock)
    """Held while the record is written, so a later state never loses to an earlier one."""

    def end(self, state: str, *, reason: str | None = None, exit_code: int | None = None) -> None:
        self.state, self.reason, self.exit_code = state, reason, exit_code

    def answer(self) -> dict[str, Any]:
        final = self.state in FINAL
        answer = {
            "state": self.state,
            "exit_code": self.exit_code if final else None,
            "duration_ms": self.duration_ms,
            "ready_ms": self.ready_ms,
            "summary": self.summary if final else None,
            "log": self.log if final else None,
            "reason": self.reason if final else None,
            "workvm_id": self.workvm_id,
            "job_id": self.job_id,
            # the log reference of the controller's audit row (CI-LOGS): its `ci.job` detail takes `check_id` only
            # from an area that names it here, so a newer controller never sends this area's predecessor the key
            "check_id": self.check_id,
        }
        if self.image_max is not None:  # a build: the answer of a check stays as it is
            answer["image"] = self.image if final else None
        return answer


def assignment_of(found: Check) -> dict[str, str]:
    """What a CI VM carries for the samples (`WorkVms.ci_checks`, contracts/changes/FLEET-ASSIGNMENT.md): the check's
    `check_id` and name, and the head commit when the controller named the head (`head_env`). No repository, number,
    command or output leaves the device this way: the hub names the repository and pull request from its own records
    of the head (`hub.core_pull`, E-93), never from the device's word."""
    head = dict(found.env).get("AGENT_CI_HEAD_SHA")
    return {"check_id": found.check_id, "check": found.spec.name, **({} if head is None else {"sha": head})}


@dataclass
class Area:
    workvms: WorkVms
    enqueue_audit: Callable[[Mapping[str, Any]], Awaitable[None]]
    log: Callable[[str], None]
    spool: Path | None = None
    """The controller's spool of head archives (`area.json`); None: no checks on this device."""
    clock: Callable[[], float] = time.monotonic
    tick: Callable[[float], Awaitable[None]] = asyncio.sleep
    """How the lifetime's bound waits between two looks at `clock` (`lifetime.bounded`, ADR-1849), and `_ready` between
    two looks at the device state."""
    poll_s: float = POLL_S
    lost_s: float = LOST_S
    keep_s: float = KEEP_S
    checks: dict[str, Check] = field(default_factory=dict)
    browsers: Any = None
    """The device's platform browser (`workvm.browser.Browsers`) for `agent-ci setup`; None: not offered."""
    env: Any = None
    """The session environment the browser calls run with."""
    _keys: dict[str, tuple[asyncio.Lock, int]] = field(default_factory=dict)
    """Key -> the lock a `check` of it holds while it is decided and the number of `check` calls that hold or wait for
    it (`check`)."""
    closed: dict[str, float] = field(default_factory=dict)
    """Key -> when `joined` answered that nothing runs or ran under it (`clock`, kept `keep_s`): no `check` of it starts
    one after that answer. In memory: a restart of the runner cuts every call that could still arrive."""
    app_login: str | None = None
    """`<slug>[bot]` of the app "DFX Agent" the controller named (`app`); None until it did."""
    pulls: Any = None
    """The pull requests other devices' sessions created (`ci.links.HubPulls`, spec 16 section 18.6); None: only this
    device's records count."""
    emit: Callable[[Owner, str, Mapping[str, Any]], Awaitable[None]] | None = None
    """Writes an event `ci.check` of the owner's session with `ref` = the run (`report`); None: no reports."""
    images: Path | None = None
    """Where a build's image archive goes (`area.json`, ADR-865); None: no builds on this device."""
    budgets: Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any] | None]] | None = None
    """Sends the controller's GitHub budgets to the hub and answers its view (`github.budgets.exchange`, ADR-1051);
    None: not offered (`unknown_op`)."""
    placer: Any = None
    """The hub's placement of a check on another device with room (`agent_runner.ci.placed.Placer`, ML-20); None:
    every check runs on this device."""
    starts: Any = None
    """The hub's starts of checks (`agent_runner.ci.starts.HubStarts`); None while the device is not enrolled
    (`starts` and `start_end` are `unknown_op`)."""
    reports: Any = None
    """The hub's record of the controller's own reports (`agent_runner.ci.reports.HubReports`); None while the device is
    not enrolled (`reports` is `unknown_op`)."""
    releases: Callable[[Owner, tuple[str, int], str], Awaitable[str | None]] | None = None
    """Registers a release pull request at the hub (`release`), None once done, else why it waits; None while the device
    is not enrolled."""
    decided: Callable[[], None] | None = None
    """Starts the rounds that tell the hub who opened a pull request, when `pull` decided it
    (`operations.creations.told`); None: they learn it at their next poll."""
    keep: runkeep.Folder | None = None
    """Where the area keeps its checks over a restart of the runner (`ci.keep`, `take_up`); None: a restart ends them
    (the areas of the central builds and the measuring runs)."""

    def _anywhere(self) -> bool:
        """A check may go to another device: a placer, and the newest device state names `ci_place` true (the switch
        `ci_check_anywhere` is on and the hub knows this runner's feature). `ci_placements` alone is no such signal:
        the hub also sends it while the switch is off and placements on this device are open (Review 1 pass 10)."""
        desired = getattr(self.env, "desired", None)
        return self.placer is not None and isinstance(desired, Mapping) and desired.get("ci_place") is True

    @property
    def db(self) -> Any:
        return self.workvms.deps.db

    async def handle(self, op: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        handlers: dict[str, Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any]]]] = {
            "pull": self.pull,
            "review": self.review,
            "capacity": self.capacity,
            "check": self.check,
            "joined": self.joined,
            "result": self.result,
            "cancel": self.cancel,
            "audit": self.audit,
            "report": self.report,
            "vms": self.vms,
            "browser": self.browser,
            "app": self.app,
            "build": self.build,
            "budgets": self.github_budgets,
            "retry": self.retry,
            "starts": self.hub_starts,
            "start_end": self.start_end,
            "reports": self.hub_reports,
            "release": self.release,
        }
        handler = handlers.get(op)
        if handler is None:
            raise LinkRefused("unknown_op")
        return await handler(body)

    async def hub_starts(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The open starts of checks, the members' and the hub's own, and as `automatic` the hub's own alone
        (`ci.starts.HubStarts.open`), None from a hub that does not list them apart, and as `reruns` the members'
        reruns of ended checks, as `session_reruns` the sessions', as `past_review` the admins' starts past the
        review rule and as `poll_only` the other starts the hub refused before ADR-4463, none from a hub that
        knows none; `unknown_op` while the device is not enrolled, `hub_unavailable`
        when the hub did not answer. `action`: whether the hub
        offers the starts (its switch `ci_start_action`), from which the controller ends the comment command
        (`Controller.comments_end`); `fresh` true asks the hub also while the read rests. On an enrolled device the
        thread of the socket answers it with a reader of its own instead (`ci.beside.answers`)."""
        if self.starts is None:
            raise LinkRefused("unknown_op")
        found: Mapping[str, Any] = await self.starts.relayed(body)
        return found

    async def start_end(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """End one of the hub's starts (`ci.starts.HubStarts.end`): `start_id`, `outcome` (`taken`, `refused`) and
        `reason` (exactly with `refused`); `request_invalid` for another body. `automatic`: whether the hub ordered the
        start itself, None from a hub that does not say so yet."""
        if self.starts is None:
            raise LinkRefused("unknown_op")
        ident, outcome, reason = body.get("start_id"), body.get("outcome"), body.get("reason")
        if not isinstance(ident, str) or ci_starts.START_ID.fullmatch(ident) is None:
            raise LinkRefused("request_invalid")
        if outcome not in ci_starts.OUTCOMES or (reason is None) != (outcome == "taken"):
            raise LinkRefused("request_invalid")
        if reason is not None and reason not in ci_starts.REASONS:
            raise LinkRefused("request_invalid")
        state, automatic = await self.starts.end(ident, str(outcome), None if reason is None else str(reason))
        return {"state": state, "automatic": automatic}

    async def hub_reports(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """What the controller reported on the commit `sha` of `repo`, as the hub holds it, and the hub's decisions on
        its `creations` without an answer and on the report GitHub `refused` as a check run (`ci.reports.HubReports`),
        so the controller never reads GitHub for it (KONZEPT E-93); `age`: the seconds the controller runs. A
        controller from before them names none of these and gets the record alone. `unknown_op` while the device is not
        enrolled, `hub_unavailable` when the hub did not answer, `request_invalid` for another body."""
        if self.reports is None:
            raise LinkRefused("unknown_op")
        repo, sha = repo_name(body.get("repo")), body.get("sha")
        if repo is None or not isinstance(sha, str) or ci_reports.SHA.fullmatch(sha) is None:
            raise LinkRefused("request_invalid")
        age, creations, refused = body.get("age", 0), body.get("creations", []), body.get("refused")
        if type(age) is not int or age < 0 or not isinstance(creations, list):
            raise LinkRefused("request_invalid")
        if refused is not None and not isinstance(refused, Mapping):
            raise LinkRefused("request_invalid")
        if len(creations) > ci_reports.CREATIONS_MAX:
            raise LinkRefused("request_invalid")
        found: Mapping[str, Any] = await self.reports.read(repo.lower(), sha, age, creations, refused)
        return found

    async def release(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """Register the release pull request `number` of `repo` at `sha` the controller opened, for the repository's
        fixed task `owner` (`contexts.involvement.release`, ADR-4675); `unknown_op` while the device is not enrolled,
        `hub_unavailable` when it has to be asked again, `request_invalid` for another body."""
        if self.releases is None:
            raise LinkRefused("unknown_op")
        owner, repo, number, sha = owner_of(body.get("owner")), repo_name(body.get("repo")), *_head_of(body)
        if repo is None:
            raise LinkRefused("request_invalid")
        why = await self.releases(owner, (repo, number), sha)
        if why is not None:
            self.log(f"runner.ci release_waits number={number} {why}")
            raise LinkRefused("hub_unavailable")
        return {}

    async def github_budgets(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The controller's GitHub budgets, its App's webhook events and the open pull requests per owner to the hub
        (`github.budgets.exchange`, which raises the alarms); the hub's answer. `hub_unavailable` when the hub surely
        did not take it, `hub_unconfirmed` when it went out without an answer (`github.budgets.Unconfirmed`),
        `request_invalid` for a body without the three lists."""
        if self.budgets is None:
            raise LinkRefused("unknown_op")
        if not all(isinstance(body.get(name), list) for name in ("budgets", "apps", "owners")):
            raise LinkRefused("request_invalid")
        try:
            answer = await self.budgets({name: body[name] for name in ("budgets", "apps", "owners")})
        except budget_reports.Unconfirmed:  # it went out without an answer: the controller must not send it again
            raise LinkRefused("hub_unconfirmed") from None
        if answer is None:
            raise LinkRefused("hub_unavailable")
        return dict(answer)

    # -- lookups ---------------------------------------------------------------------------------------------------

    async def pull(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The owner of the `github.create_pull_request` operation of this device that opened the pull request; a
        request that only found it already open (`existing`, `github/pulls.py`) is not its creator and never takes it
        over (D-12). Of several that opened one, the newest counts: a repository name reused after a deletion or a
        rename numbers its pull requests anew. `pull_id`, GitHub's immutable ID of the pull request where the
        controller read one: an operation whose result names another ID opened another pull request of the same name
        and number (a repository made anew under the name) and does not count; a missing ID on either side separates
        nothing (`contexts.store.SAME_PULL`). Nor does the hub's link of such an operation's session count: a link
        names repository and number only, so that session registered it for the old pull request. A find that another
        session may have opened counts as soon as that session is excluded (`operations.creations.settle`)."""
        repo, number, org = repo_name(body.get("repo")), body.get("number"), body.get("org_id")
        pull_id = body.get("pull_id")
        if repo is None or not isinstance(number, int) or isinstance(number, bool) or not 0 < number <= NUMBER_MAX:
            raise LinkRefused("request_invalid")
        if org is not None and (not isinstance(org, str) or UUID.fullmatch(org) is None):
            raise LinkRefused("request_invalid")
        if pull_id is not None and (type(pull_id) is not int or not 0 < pull_id <= PULL_ID_MAX):
            raise LinkRefused("request_invalid")
        async with self.db.connection() as conn:
            decided = await creations.settle(conn, repo)
            cursor = conn.cursor(row_factory=dict_row)
            await cursor.execute(
                "SELECT org_id::text, wg_id::text, task_id::text, session_id::text,"
                " COALESCE(%s::bigint IS NOT NULL AND jsonb_typeof(result->'id') = 'number'"
                " AND result->'id' <> to_jsonb(%s::bigint), false) AS other FROM runner.operation"
                " WHERE type = 'github.create_pull_request' AND state = 'succeeded' AND org_id IS NOT NULL"
                " AND (result->'existing') IS DISTINCT FROM 'true'::jsonb"
                " AND jsonb_typeof(params->'repo') = 'string' AND lower(params->>'repo') = lower(%s)"
                " AND jsonb_typeof(result->'number') = 'number' AND (result->>'number')::bigint = %s"
                " ORDER BY updated_at DESC, id LIMIT %s",
                (pull_id, pull_id, repo, number, PULL_ROWS),
            )
            rows = await cursor.fetchall()
        if decided and self.decided is not None:
            self.decided()  # after the commit: the rounds that tell the hub find it
        row = next((row for row in rows if not row["other"]), None)
        if row is not None:
            return {"owner": Owner(row["org_id"], row["wg_id"], row["task_id"], row["session_id"]).body()}
        found = None if self.pulls is None else await self.pulls.find(repo, number, org)
        if found is not None and found.session_id in {row["session_id"] for row in rows}:
            # the hub's link names repository and number only: a session of this device whose creation names another
            # ID registered it for the old pull request of the number
            found = None
        return {"owner": None if found is None else found.body()}

    async def review(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """Module docstring, **review**: while the hub answers that the review records decide for the repository
        (`Deps.review_facts`, `review_records.read` of the head of the pull request `number`), `first` is the hub's
        count of a clean Review 1 record of the head with `records` true, also false when that read failed, which
        `unread` names; else this device's record of the comment. A controller before `number` names none: the hub
        answers for the one pull request whose current head it is."""
        found = await recorded_review(body, getattr(self.workvms.deps, "review_facts", None))
        return found if found is not None else await self.commented(body)

    async def commented(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The answer of `review` while the comments decide: this device's record of the Review 1 comment."""
        repo, sha, _number = reviewed_head(body)
        async with self.db.connection() as conn:
            return {"first": await full_suite.reviewed(conn, repo, sha)}

    async def capacity(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """Whether a CI VM of the cores would start now (`fits`) and, when not, what keeps it (`reason`, one of
        `ROOM_REASONS`: `WorkVms.start_refusal`). A controller before the reason reads `fits` alone."""
        cpus = cpus_in(body, class_of(self.workvms))
        reason = await self.workvms.start_refusal(cpus, kind=CI)
        named = body.get("owner")
        if reason is not None and named is not None and self._anywhere():
            # ML-20: no room here, but the controller named the owner: another device of its workgroup may take it
            owner = owner_of(named)
            if await self.placer.room(owner.session_id, cpus):
                return {"fits": True, "reason": None, "elsewhere": True}
        return {"fits": reason is None, "reason": reason}

    async def app(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        slug = body.get("slug")
        if not isinstance(slug, str) or SLUG.fullmatch(slug) is None:
            raise LinkRefused("request_invalid")
        self.app_login = f"{slug}[bot]"
        return {}

    async def retry(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The hub's retry schedule of checks as the latest device state carries it, and the organization behind the
        address the controller names (module docstring, **retry**).
        Before the first device state after a start of the runner (`desired` None) the answer is not known yet: the
        refusal `not_ready`, so the controller judges no `error` end without the hub's schedule (Review 1 of #1061)."""
        segment = body.get("org")
        if segment is not None and not isinstance(segment, str):
            raise LinkRefused("request_invalid")
        if self.env is None:
            return {"retry": None}
        desired = getattr(self.env, "desired", None)
        if desired is None:
            raise LinkRefused(NOT_READY)
        state = desired if isinstance(desired, Mapping) else {}
        answer: dict[str, Any] = {"retry": schedule_of(state.get("ci_retry"))}
        if segment is not None:
            answer["org"] = org_behind(state.get("org_names"), segment)
        return answer

    async def vms(self, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        found = [vm for vm in await records.live(self.db) if vm.scope == CI_SCOPE]
        return {"vms": [{"workvm_id": vm.id, "state": vm.state} for vm in found]}

    # -- checks ----------------------------------------------------------------------------------------------------

    async def _prune(self) -> None:
        now = self.clock()
        old = [it for it in self.checks.values() if it.ended_at is not None and now - it.ended_at >= self.keep_s]
        for found in old:
            del self.checks[found.check_id]
        self.closed = {key: at for key, at in self.closed.items() if now - at < self.keep_s}
        for found in old:
            await self.forget(found)

    # -- a restart of the runner -----------------------------------------------------------------------------------

    def _leaves(self, found: Check) -> bool:
        """Whether a check whose task is cancelled now is left to the next runner: only a runner that stops cancels a
        kept check without the controller's `cancel`."""
        return self.keep is not None and found.kept and found.cancel is None

    async def _save(self, found: Check) -> None:
        """Keep the check as it is now (`ci.keep.record`). One whose record cannot be written is kept no more: the area
        ends it when the runner stops, and no older record brings it back."""
        if self.keep is None or not found.kept:
            return
        async with found.saving:
            record = ci_keep.record(found, self.workvms.deps.now(), ended=found.state in FINAL)
            if not await self.keep.put(runkeep.CHECK, found.owner.task_id, found.check_id, record):
                await self.forget(found)

    async def forget(self, found: Check) -> None:
        """Remove the record of a check nobody asks for any more."""
        if self.keep is not None and found.kept:
            found.kept = False
            await self.keep.forget(found.owner.task_id, found.check_id, runkeep.CHECK)

    async def take_up(self, *, placed: bool = False, queued: bool = False) -> list[Check]:
        """The checks the runner before this one kept, under their IDs and keys (module docstring, **A restart of the
        runner**): those of this device's controller, with `placed` those of other controllers the hub placed here, or
        with `queued` those of the hub's own queue. Called once, before the area answers anything. A record that cannot
        be read or that names another check or task than its file is forgotten: its check is `not_found`. So is each
        but one of the records that hold the same run, VM or placement (`ci.keep.holds`, `ci.keep.rank`), of whatever
        queue: the first area that takes its checks up forgets the others, so no later one goes on with them."""
        taken: list[Check] = []
        for found in await self._kept_checks((placed, queued)):
            self.checks[found.check_id] = found
            taken.append(found)
            if found.state in FINAL:
                found.ended_at = self.clock()  # its result stays readable for `KEEP_S` from now on
            else:
                self._carry(found, functools.partial(self._resumed, found))
            self.log(f"runner.ci check_taken_up check_id={found.check_id} state={found.state}")
        return taken

    async def _kept_checks(self, wanted: tuple[bool, bool]) -> list[Check]:
        """The kept checks of the queue `wanted` (`take_up`: `placed`, `queued`), after every record that must not be
        taken up was forgotten."""
        keep = self.keep
        if keep is None:
            return []
        read: list[tuple[Check, bool]] = []
        for task_id, check_id in await keep.checks():
            kept = await keep.get(runkeep.CHECK, task_id, check_id)
            order = None if kept is None else kept.get("order")
            hubs = str(order).startswith(ci_keep.QUEUED)
            own = (order is not None and not hubs, hubs) == wanted
            try:
                if kept is None:
                    raise ValueError("unreadable")
                found = ci_keep.check_of(kept, self.spool, self.workvms.deps.now(), self.clock())
                if (found.owner.task_id, found.check_id) != (task_id, check_id):
                    raise ValueError("name")
            except (KeyError, TypeError, ValueError, LinkRefused) as error:
                if kept is None or own:  # one of another queue is that queue's to forget
                    self.log(f"runner.ci check_unreadable check_id={check_id} error={type(error).__name__}")
                    await keep.forget(task_id, check_id, runkeep.CHECK)
                continue
            read.append((found, own))
        held: set[str] = set()
        twice: list[Check] = []
        for found, _own in sorted(read, key=lambda item: ci_keep.rank(item[0])):  # of equal ones the first by name
            holds = ci_keep.holds(found)
            if held & holds:
                twice.append(found)
                self.log(f"runner.ci check_unreadable check_id={found.check_id} error=duplicate")
                await keep.forget(found.owner.task_id, found.check_id, runkeep.CHECK)
            else:
                held |= holds
        return [found for found, own in read if own and not any(found is other for other in twice)]

    async def _resumed(self, found: Check) -> None:
        """`_go_on`, and an end for a check it failed for: never one that stays `running` with nobody behind it."""
        try:
            await self._go_on(found)
        except Exception as error:
            self.log(f"runner.ci check_take_up_failed check_id={found.check_id} error={type(error).__name__}")
            if found.state not in FINAL:
                self._cut(found)

    async def _go_on(self, found: Check) -> None:
        """A check of the runner before this one, not ended: followed at the hub or in its VM, started when nothing of
        its command ran, else ended for the hub's schedule (`RESTARTED`)."""
        if found.begun is None:  # it may need a new VM
            await self._ready()
        if found.placement is not None:
            await self._remote(found, None)
        elif found.begun is not None:
            await self._follow_on(found, found.begun)
        elif found.url is not None:
            await self._asked_again(found)
        else:
            await self._here(found)

    async def _here(self, found: Check) -> None:
        """A check of which nothing ran anywhere, on this device: ended when it was cancelled or its head is gone."""
        if found.cancel is None and (found.archive is None or not await bulkio.run(found.archive.is_file)):
            self._cut(found)
            return
        found.workvm_id = found.ready_ms = found.started = None
        await self._local(found)

    async def _asked_again(self, found: Check) -> None:
        """A check handed to the hub whose placement the runner before this one did not keep: the hub may hold one, so
        the ticket is settled there (`_found`) before anything is repeated or cancelled. A placement whose target got no
        head ran nothing (an older hub placed the question itself, whose order has no link, `ci.keep.HANDED`): then the
        check runs here."""
        from agent_runner.ci import placed  # noqa: PLC0415 - the placement module imports this one

        if self.placer is None:
            self._cut(found)
            return
        ident = await self._found(found, None, self._patience(found))
        if ident is None:
            return
        found.placement = ident
        await self._remote(found, None)
        if found.placement is None or found.cancel is not None or found.reason != placed.ERROR_RESULT["reason"]:
            return  # it came back and ran here, or this is its end
        found.placement, found.ended_at, found.finished, found.job_id = None, None, None, None
        found.summary, found.log, found.tail = None, None, None
        found.duration_ms = found.output_bytes = 0
        found.end("queued")
        await self._here(found)

    def _patience(self, found: Check) -> Callable[[], bool]:
        """Whether the hub has been asked long enough about a check it may hold: past the check's own time limit and the
        silence a VM is allowed (`lost_s`), or past that silence once the controller cancelled the check."""
        over, cancelled = self.clock() + found.spec.timeout_seconds + self.lost_s, False

        def passed() -> bool:
            nonlocal over, cancelled
            if found.cancel is not None and not cancelled:
                over, cancelled = min(over, self.clock() + self.lost_s), True
            return self.clock() >= over

        return passed

    async def _found(self, found: Check, head: dict[str, Any] | None, over: Callable[[], bool]) -> str | None:
        """The placement of a check that the hub may hold although its answer was lost, to be followed; None once the
        check ended or ran here. It runs here only on the hub's answer that no device claimed it and none will
        (`placed.Placer.withdraw`); a claimed one is never withdrawn. Every other answer is inconclusive, and so is the
        time that passed: the hub is asked again until `over`, then the check ends, never with a second run."""
        while True:
            answer = await self._settle(found, head)
            ident = None if answer is None else answer.get("id")
            if answer is not None and isinstance(ident, str):
                break
            if over():
                self._unheard(found)
                return None
            await self.workvms.deps.sleep(self.poll_s)
        if answer.get("state") == "ended" and not isinstance(answer.get("result_sealed"), str):
            self.log(f"runner.ci placement_withdrawn check_id={found.check_id} placement={ident}")
            await self._here(found)
            return None
        self.log(f"runner.ci placement_found check_id={found.check_id} placement={ident}")
        return ident

    async def _settle(self, found: Check, head: dict[str, Any] | None) -> Mapping[str, Any] | None:
        """One question about the ticket of the check (`_found`); None or an answer without an ID says nothing. A hub
        that does not know the question is asked with the order again, which answers the row as it stands."""
        answer: Mapping[str, Any] | None = await self.placer.withdraw(
            found.owner.session_id, found.key, found.nonce, found.spec.cpus, found.cancel or STOPPED
        )
        if answer is None or isinstance(answer.get("id"), str):
            return answer
        return await self._ask(found, head)

    def _unheard(self, found: Check) -> None:
        """The end of a check on another device, or perhaps on one, of which the hub said nothing for too long."""
        self.log(f"runner.ci placement_unheard check_id={found.check_id} placement={found.placement}")
        self._broken(found, "vm_lost")

    def _broken(self, found: Check, reason: str) -> None:
        """The end of a check on another device without a result: `error`, or as its controller cancelled it, which the
        hub's schedule never runs again."""
        if found.cancel is not None:
            found.end("cancelled", reason=found.cancel)
        else:
            found.end("error", reason=reason)
        self._closed(found)

    async def _ready(self) -> None:
        """Wait until a runner that just started may obtain a new VM: once the VMs left over are listed and judged
        (`WorkVms.taken_up`; a VM made before counts as one of them and is deleted), and once the first device state
        named the lifetime of a CI VM (ADR-1849)."""
        await self.workvms.taken_up.wait()
        while self.env is not None and getattr(self.env, "desired", None) is None:
            await self.tick(self.poll_s)

    def _lost(self, found: Check) -> None:
        """The end of a check that did not outlive the restart: for the hub's schedule, or as its controller cancelled
        it, which nothing runs again."""
        if found.cancel is not None:
            found.end("cancelled", reason=found.cancel)
        else:
            found.end("error", reason=RESTARTED)

    def _cut(self, found: Check) -> None:
        self._lost(found)
        self._closed(found)
        self.log(f"runner.ci check_cut check_id={found.check_id}")

    async def _left_vm(self, found: Check) -> WorkVm | None:
        """The VM a check was left in, None when it is gone or is not the check's own; asked again while the store does
        not answer, for as long as a VM may be silent (`lost_s`)."""
        since = self.clock()
        while True:
            try:
                vm = await records.get(self.db, str(found.workvm_id))
                break
            except psycopg.Error as error:
                self.log(f"runner.ci check_vm_unread check_id={found.check_id} error={type(error).__name__}")
                if self.clock() - since >= self.lost_s:
                    raise
            await self.workvms.deps.sleep(self.poll_s)
        return vm if vm is not None and (vm.scope, vm.task_id) == (CI_SCOPE, found.owner.task_id) else None

    async def _follow_on(self, found: Check, begun: ci_keep.Begun) -> None:
        """Follow the job of the check in the VM it was left in, to the deadline fixed when it began."""
        vm = await self._left_vm(found)
        if vm is None or vm.state != "running":
            self._cut(found)
            return
        found.taken = True
        deadline = self.clock() + begun.left(self.workvms.deps.now())
        shell = self.workvms.deps.shell_for(vm)
        await self._in_vm(
            vm,
            found,
            begun.life,
            lambda: self._job(vm, found, shell, begun.job_id, deadline, by_life=begun.by_life),
        )

    def _check_of(self, body: Mapping[str, Any]) -> Check:
        ident = body.get("check_id")
        if not isinstance(ident, str) or CHECK_ID.fullmatch(ident) is None:
            raise LinkRefused("request_invalid")
        found = self.checks.get(ident)
        if found is None:
            raise LinkRefused("not_found")
        return found

    async def check(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        owner, archive = owner_of(body.get("owner")), body.get("archive")
        spec = spec_of(body.get("check"), class_of(self.workvms))
        head = body.get("head")
        head_env(head)  # refused before anything else; a head it takes is a dict with every key of `HEAD_KEYS`
        facts = {name: head[name] for name in HEAD_KEYS} if isinstance(head, dict) else None
        key, fetch = body.get("key"), body.get("fetch")
        url = fetch.get("url") if isinstance(fetch, dict) else None
        if (
            not isinstance(archive, str)
            or ARCHIVE.fullmatch(archive) is None
            or not isinstance(key, str)
            or KEY.fullmatch(key) is None
            or (fetch is not None and (not isinstance(url, str) or not url.startswith("https://") or len(url) > 4096))
        ):
            raise LinkRefused("request_invalid")
        if self.spool is None:
            raise LinkRefused("checks_unavailable")
        spool = self.spool
        # the key is reserved across the awaited look at the archive: a second `check` of it (a controller that asks
        # again before the first answer) waits and then joins the check, so it is never started twice
        return await self._locked(key, lambda: self._check(key, owner, spec, spool / archive, facts, url=url))

    async def joined(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The check a `check` with this key would join (module docstring, **joined**), under the key's lock: a `check`
        still being decided is waited for."""
        key = body.get("key")
        if not isinstance(key, str) or KEY.fullmatch(key) is None:
            raise LinkRefused("request_invalid")

        async def look() -> Mapping[str, Any]:
            found = self._kept(key)
            if found is None:
                self.closed[key] = self.clock()
                return {"check_id": None}
            return {"check_id": found.check_id, "cpus": found.spec.cpus}

        return await self._locked(key, look)

    def _kept(self, key: str) -> Check | None:
        """The check of the key a new call joins: one that runs or ran, but none the controller superseded or stopped
        (`NOT_JOINED`)."""
        return next((it for it in self.checks.values() if it.key == key and it.cancel not in NOT_JOINED), None)

    async def _locked(self, key: str, work: Callable[[], Awaitable[Mapping[str, Any]]]) -> Mapping[str, Any]:
        """`work` while it holds the key (`check`, `build`): a second call of the key waits and then joins."""
        lock, users = self._keys.get(key, (asyncio.Lock(), 0))
        self._keys[key] = (lock, users + 1)
        try:
            async with lock:
                return await work()
        finally:
            users = self._keys[key][1] - 1
            if users:
                self._keys[key] = (lock, users)
            else:
                del self._keys[key]

    async def build(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """An image build of a branch head (module docstring, **build**, ADR-865)."""
        owner, spec, archive, key = owner_of(body.get("owner")), body.get("build"), body.get("archive"), body.get("key")
        if not isinstance(spec, dict):
            raise LinkRefused("request_invalid")
        repo, branch, sha, timeout, limit = (
            spec.get(name) for name in ("repo", "branch", "sha", "timeout_seconds", "max_bytes")
        )
        cpus = cpus_in(spec, class_of(self.workvms))
        if (
            repo_name(repo) is None
            or not isinstance(branch, str)
            or REF.fullmatch(branch) is None
            or not isinstance(sha, str)
            or BUILD_SHA.fullmatch(sha) is None
            or not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or not TIMEOUT_MIN <= timeout <= ORDER_TIMEOUT_MAX
            or not isinstance(limit, int)
            or isinstance(limit, bool)
            or not BUILD_MAX_BYTES[0] <= limit <= BUILD_MAX_BYTES[1]
            or not isinstance(archive, str)
            or ARCHIVE.fullmatch(archive) is None
            or not isinstance(key, str)
            or KEY.fullmatch(key) is None
        ):
            raise LinkRefused("request_invalid")
        if self.spool is None or self.images is None:
            raise LinkRefused("builds_unavailable")
        spool, images = self.spool, self.images
        task = Spec(BUILD_NAME, build_command(sha), ".", cpus, timeout)
        return await self._locked(
            key, lambda: self._build(key, owner, task, path=spool / archive, images=images, limit=limit)
        )

    async def _build(
        self, key: str, owner: Owner, spec: Spec, *, path: Path, images: Path, limit: int
    ) -> Mapping[str, Any]:
        """`build` while it holds the key: a build of the key that runs or ran is joined (a restarted controller)."""
        await self._prune()
        joined = next((found for found in self.checks.values() if found.key == key), None)
        if joined is not None:
            return {"check_id": joined.check_id, "cpus": joined.spec.cpus}
        if not await bulkio.run(path.is_file):
            raise LinkRefused("archive_missing")
        found = Check(
            "ck-" + secrets.token_hex(6),
            key,
            owner,
            spec,
            path,
            image_max=limit,
            image_target=images / f"{secrets.token_hex(12)}.tar",
        )
        self.checks[found.check_id] = found
        self._start(found)
        self.log(f"runner.ci build_started check_id={found.check_id} task_id={owner.task_id}")
        # the cores the build's VM gets on this device (a former size name read by its class, ADR-1085 D4)
        return {"check_id": found.check_id, "cpus": spec.cpus}

    async def build_head(
        self,
        owner: Owner,
        sha: str,
        *,
        cpus: int,
        timeout_seconds: int,
        max_bytes: int,
        head: Path,
        image: Path,
        external: bool = False,
    ) -> Check:
        """A central image build without a repository (module docstring, **central build**; ADR-538 section 4c point
        3): the head archive `head` (a file of the device's spool) unpacked into a fresh CI VM of scope `ci` billed to
        `owner`, the platform's fixed command for `sha` with the order's cores and time limit, the OCI archive copied to
        `image` with at most `max_bytes` bytes. Runs to its end and answers the ended check. The VM is deleted on every
        path: at the build's end, and when the caller is cancelled (the hub no longer orders the build, the daemon
        stops) the build's task is cancelled and awaited, so its `_finish` deletes the VM before the cancel goes on; a
        build without its archive leaves no file at `image`. `external` (the hub's order of an external image rule) runs
        the fixed command of such a rule (`build.external_command`) instead of the root `Dockerfile`'s."""
        await bulkio.run(image.unlink, missing_ok=True)  # a former attempt's archive: the copy creates it anew
        found = Check(
            "ck-" + secrets.token_hex(6),
            "central-" + secrets.token_hex(6),
            owner,
            Spec(BUILD_NAME, (external_command if external else build_command)(sha), ".", cpus, timeout_seconds),
            head,
            hub_placed=True,
            image_max=max_bytes,
            image_target=image,
        )
        self.checks[found.check_id] = found
        self.log(f"runner.ci central_build_started check_id={found.check_id} task_id={owner.task_id}")
        return await self._to_end(found)

    async def measure(
        self,
        owner: Owner,
        sources: Callable[[], Awaitable[list[Source] | None]],
        *,
        cpus: int,
        timeout_seconds: int,
        order: bytes,
    ) -> Check:
        """A VM of a measuring run (module docstring, **measuring**): what `sources` names, downloaded by the VM itself,
        and the platform's program with `order`. Runs to its end and answers the ended check; the VM is deleted on
        every path, as for `build_head`."""
        program = await bulkio.run(MEASURING_PROGRAM.read_bytes)
        found = Check(
            "ck-" + secrets.token_hex(6),
            "measuring-" + secrets.token_hex(6),
            owner,
            Spec("measuring", MEASURING_COMMAND, ".", cpus, timeout_seconds),
            None,
            hub_placed=True,
            sources=sources,
            files=(("program.py", program), ("order.json", order)),
        )
        self.checks[found.check_id] = found
        self.log(f"runner.ci measuring_started check_id={found.check_id} task_id={owner.task_id}")
        return await self._to_end(found)

    async def _to_end(self, found: Check) -> Check:
        """Start the check and wait for its end; a cancel of the caller ends it and its VM first."""
        self._start(found)
        task = found.task
        assert task is not None  # `_start` made it
        try:
            await asyncio.wait({task})  # its end in every way, also a cancelled task (`_settled`)
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)  # `_finish` deleted the VM (shielded in `_run`)
            raise
        return found

    async def _check(
        self, key: str, owner: Owner, spec: Spec, path: Path, head: dict[str, Any] | None, *, url: str | None = None
    ) -> Mapping[str, Any]:
        """`check` while it holds the key; `head` as `check` took it (`head_env`); `url` the head's download link of a
        check that may go to another device (ML-20, `_remote`)."""
        await self._prune()
        # a restarted controller asks again for a check that runs or ran; one it superseded is wanted again (the head
        # or the base's definition came back) and runs anew, and so does one it stopped (`NOT_JOINED`)
        joined = self._kept(key)
        if joined is not None:
            return {"check_id": joined.check_id, "cpus": joined.spec.cpus}
        if key in self.closed:
            raise LinkRefused("key_closed")
        if not await bulkio.run(path.is_file):
            raise LinkRefused("archive_missing")
        found = Check("ck-" + secrets.token_hex(6), key, owner, spec, path, head_env(head), kept=self.keep is not None)
        self.checks[found.check_id] = found
        if url is not None and self._anywhere() and await self.workvms.start_refusal(spec.cpus, kind=CI) is not None:
            found.url = url  # no room here: the hub places it on a device with room (ML-20)
            self._carry(found, lambda: self._remote(found, head))
        else:
            self._start(found)
        self.log(f"runner.ci check_started check_id={found.check_id} task_id={owner.task_id}")
        await self._save(found)
        # the cores the check's VM gets on this device (a former size name read by its class, ADR-1085 D10)
        return {"check_id": found.check_id, "cpus": spec.cpus}

    def _start(self, found: Check) -> None:
        self._carry(found, lambda: self._run(found))

    def _carry(self, found: Check, work: Callable[[], Awaitable[None]]) -> None:
        """`work` in the check's own task, then its end kept. A failure nobody expected (the store does not answer, for
        example) ends the check too: only a cancelled task leaves one without an end, for the next runner."""

        async def carried() -> None:
            try:
                await work()
            except Exception as error:
                self.log(f"runner.ci check_failed check_id={found.check_id} error={type(error).__name__}")
                if found.state not in FINAL:
                    if found.cancel is not None:
                        found.end("cancelled", reason=found.cancel)
                    else:
                        nowhere = found.workvm_id is None and found.placement is None
                        found.end("error", reason="workvm_unavailable" if nowhere else "vm_lost")
            if found.state in FINAL and found.ended_at is None:  # also one whose end stood when the failure came
                self._closed(found)
            await self._save(found)

        found.task = asyncio.ensure_future(carried())
        found.task.add_done_callback(lambda task: self._settled(found, task))

    def placed_check(
        self,
        owner: Owner,
        key: str,
        spec: Spec,
        url: str,
        head: object,
        *,
        order: str | None = None,
        base: Base | None = None,
    ) -> Check:
        """A check the hub placed on this device (ML-20, `agent_runner.ci.placed.carry`), run exactly as a check of the
        controller's device (`_run`: a fresh CI VM of the owner, the same unpacking, command, environment, limits and
        end states), its VM placed by the hub - except that its CI VM downloads the head from `url` itself
        (`FETCH_SCRIPT`): nothing is downloaded or kept on this host. Answers the record at once; its task runs to the
        check's end. `order`: the hub's placement, by which a restarted runner finds the check again (`take_up`).
        `base`: the merge base of the head, which the VM downloads into `BASE_DIR`."""
        found = Check(
            "ck-" + secrets.token_hex(6),
            key,
            owner,
            spec,
            None,
            head_env(head) + (() if base is None else base.env),
            hub_placed=True,
            fetch=url,
            base=base,
            kept=self.keep is not None and order is not None,
            order=order,
        )
        self.checks[found.check_id] = found
        self._start(found)
        self.log(f"runner.ci placed_check_started check_id={found.check_id} task_id={owner.task_id}")
        return found

    async def _remote(self, found: Check, head: dict[str, Any] | None) -> None:
        """A check on another device (ML-20, `agent_runner.ci.placed`): handed to the hub and followed there; its record
        takes the placement's states and the opened result, so `result`, `cancel` and `report` answer as for a check of
        this device. The hub stores the request (`requested`) and its job places it; the area polls until the hub
        answers otherwise and keeps no deadline of its own (E-76): a request the hub could not place it ends itself
        (`gone` with `unplaced`). Without a placement (the hub refused the request, or the hub found no device with
        room), or when the placement came back before it ran (`placed.BACK`), the check runs here as before, from the
        archive the controller holds - only on that answer of the hub. A request whose answer was lost is asked again
        with the same order (the same run nonce, so the same ticket) every `poll_s` (`_hand_over`): the check never runs
        here while a placement of it may exist. A check taken up after a restart has its placement already and is only
        followed. One its controller cancelled ends `cancelled` whatever became of its placement."""
        from agent_runner.ci import placed  # noqa: PLC0415 - the placement module imports this one

        ident = found.placement or await self._hand_over(found, head)
        if ident is None:
            return
        asked, heard = False, self.clock()
        while True:
            if found.cancel is not None and not asked:
                asked = await self.placer.cancel(ident, found.cancel)
            current = await self.placer.poll(ident)
            if current is not None and current.get("state") == placed.REQUESTED and found.state == "running":
                found.state = "queued"  # claimed there, its VM refused before it existed: nothing ran
            if current is not None:
                heard = self.clock()
            elif self.clock() - heard >= self.lost_s:
                self._unheard(found)  # the hub did not answer for as long as a silent VM may be (`LOST_S`)
                return
            if current is not None and await self._followed(found, current):
                return
            await self.workvms.deps.sleep(self.poll_s)

    async def _hand_over(self, found: Check, head: dict[str, Any] | None) -> str | None:
        """Hand the check to the hub (`_remote`) and answer its placement; None when it ran here instead or ended. A
        refusal is definite only while no answer was lost: after one a placement may exist, so the ticket is settled
        first (`_found`), as it is once the controller cancelled the check or the hub was asked long enough."""
        over, unsure = self._patience(found), False
        while True:
            answer = await self._ask(found, head)
            ident = None if answer is None else answer.get("id")
            if isinstance(ident, str):
                break
            if answer is not None and not unsure:
                self.log(f"runner.ci placement_none check_id={found.check_id} state={answer.get('state')}")
                await self._local(found)
                return None
            unsure = True
            self.log(f"runner.ci placement_unsure check_id={found.check_id}")
            if answer is not None or found.cancel is not None or over():
                ident = await self._found(found, head, over)
                if ident is None:
                    return None
                break
            await self.workvms.deps.sleep(self.poll_s)
        found.placement = ident
        self.log(f"runner.ci placed check_id={found.check_id} placement={ident}")
        await self._save(found)
        return ident

    async def _ask(self, found: Check, head: dict[str, Any] | None) -> Mapping[str, Any] | None:
        """One request of a placement: the hub's answer, None when it was lost or the store did not give the workgroup
        key. The caller asks again, so its looks at a cancel and at the time are always reached."""
        order = {
            "key": found.key,
            "nonce": found.nonce,
            "owner": found.owner.body(),
            "check": {
                "name": found.spec.name,
                "command": found.spec.command,
                "cwd": found.spec.cwd,
                "cpus": found.spec.cpus,
                "timeout_seconds": found.spec.timeout_seconds,
            },
            "head": head,
            "url": found.url,
        }
        owner = found.owner
        answer: Mapping[str, Any] | None = None
        with contextlib.suppress(psycopg.Error):
            answer = await self.placer.place(owner.wg_id, owner.session_id, found.key, found.spec.cpus, order)
        return answer

    async def _followed(self, found: Check, current: Mapping[str, Any]) -> bool:
        """The placement's state at the hub on the check's record (`_remote`); True once the check ended or runs here
        after all."""
        from agent_runner.ci import placed  # noqa: PLC0415 - the placement module imports this one

        state = current.get("state")
        if state == "running" and found.state == "queued":
            found.state = "running"
        elif state == "ended":
            await self._take(found, current)
            return True
        elif state == "gone":
            reason = current.get("reason")
            if found.state in ("queued", "running") and reason in placed.BACK:
                # nothing ran anywhere (a claimed check comes back only when its VM was refused before it existed):
                # here as before, or `cancelled` when the controller cancelled meanwhile
                self.log(f"runner.ci placement_back check_id={found.check_id} reason={reason}")
                found.placement, found.state = None, "queued"
                await self._local(found)
                return True
            self._broken(found, str(reason or "vm_lost"))
            return True
        return False

    async def _local(self, found: Check) -> None:
        """A check that runs here after all: as `_start` would (a cancel that came meanwhile ends it, nothing ran); from
        now on a cancel reaches it as any check of this device (`cancel`)."""
        found.url = None
        if found.cancel is not None:
            found.end("cancelled", reason=found.cancel)
            self._closed(found)
            return
        await self._save(found)  # no placement any more: a restarted runner starts it here
        await self._run(found)

    async def _take(self, found: Check, current: Mapping[str, Any]) -> None:
        """The end of a placed check: the opened result in the check's record; a result that does not open ends it
        `error` (a check the controller cancelled before it started has none: `cancelled`). A cancelled check that ended
        `error` there (its target restarted, for example) ends `cancelled`, as `_broken` does."""
        sealed = current.get("result_sealed")
        if not isinstance(sealed, str):
            found.end("cancelled", reason=found.cancel or "stopped")
            self._closed(found)
            return
        result = await self.placer.result(found.owner.wg_id, str(found.placement), sealed)
        if result is None or result.get("state") not in FINAL:
            self._broken(found, "result_invalid")
            return
        found.end(str(result["state"]), reason=result.get("reason"), exit_code=result.get("exit_code"))
        if found.state == "error" and found.cancel is not None:
            found.state, found.reason = "cancelled", found.cancel
        for name in ("duration_ms", "output_bytes"):
            setattr(found, name, int(result.get(name) or 0))
        found.ready_ms = result.get("ready_ms")
        found.summary, found.log, found.tail = result.get("summary"), result.get("log"), result.get("tail")
        found.workvm_id, found.job_id = result.get("workvm_id"), result.get("job_id")
        found.started = result.get("started")
        self._closed(found)
        found.finished = result.get("finished") or found.finished
        self.log(f"runner.ci placed_ended check_id={found.check_id} state={found.state}")

    async def result(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._check_of(body).answer()

    async def cancel(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        found, reason = self._check_of(body), body.get("reason")
        if reason not in CANCEL_REASONS:
            raise LinkRefused("request_invalid")
        if found.state not in FINAL:
            found.cancel = found.cancel or str(reason)
            # a check handed to the hub (`url`): `_remote` passes the cancel on, or ends it before it runs here
            if found.url is None and found.workvm_id is None:
                assert found.task is not None  # every check starts its task with its record (`_start`)
                found.task.cancel()  # still waiting for its VM: nothing ran
            await self._save(found)  # a restarted runner cancels it too
        return {}

    def _closed(self, found: Check) -> None:
        """The check ended now: monotonic for `KEEP_S`, wall clock for its report."""
        found.ended_at = self.clock()
        found.finished = format_time(self.workvms.deps.now())

    def _settled(self, found: Check, task: asyncio.Task[None]) -> None:
        """A check whose task was cancelled before it began ends `cancelled` too (nothing ran); one left to the next
        runner stays as it is."""
        if task.cancelled() and found.state not in FINAL and not self._leaves(found):
            found.end("cancelled", reason=found.cancel or "stopped")
            self._closed(found)

    async def _run(self, found: Check) -> None:
        begun = self.clock()
        try:
            # read once per check: a later switch never moves its deadline; a value the runner cannot read ends the
            # check `error` before any VM is used, never with a bound of the device's own (ADR-1849, rule E-76)
            try:
                policy = self.workvms.run_lifetime()
            except lifetime.PolicyMissing:
                raise OperationFailed(
                    "workvm_unavailable", message=lifetime.MISSING, cause="decision_missing"
                ) from None
            vm = await self.workvms.obtain(
                bearer(found.owner, self.workvms.deps.now()),
                scope=CI_SCOPE,
                cpus=found.spec.cpus,
                kind=CI,
                hub_placed=found.hub_placed,
            )
        except asyncio.CancelledError:
            if self._leaves(found):
                raise  # the runner stops and nothing ran: the next one starts it
            found.end("cancelled", reason=found.cancel or "stopped")
            self._closed(found)
            return
        except OperationFailed as failed:
            # the refusal's own code (`upstream_error` of a start that failed, `device_short`, the task volume's
            # `volume_failed` behind `workvm_unavailable`), never one code for all of them: the commit status and the
            # `ci.job` audit name the real fault (the `ci.check` event reports a code off its list as `other`)
            code = failed.cause or failed.code
            found.end("error", reason=code)
            self._closed(found)
            self.log(f"runner.ci vm_refused check_id={found.check_id} code={code}")
            return
        got = self.clock()
        found.started = format_time(self.workvms.deps.now())
        found.workvm_id, found.ready_ms, found.state = vm.id, int((got - begun) * 1000), "running"
        life = lifetime.lifetime_for(policy, self.workvms.allocated_at(vm.id), now=got, wall=self.workvms.deps.now())
        self.log(f"runner.ci vm_ready check_id={found.check_id} workvm_id={vm.id} ready_ms={found.ready_ms}")

        async def work() -> None:
            await self._execute(vm, found, life)
            if found.image_max is not None and found.state == "passed":
                await self._copy_image(vm, found)
            if found.files and found.state == "passed":
                await self._read_report(vm, found)

        await self._in_vm(vm, found, life, work)

    async def _in_vm(
        self, vm: WorkVm, found: Check, life: lifetime.Lifetime | None, work: Callable[[], Awaitable[None]]
    ) -> None:
        """`work` of the check in its VM, which goes on every path but one: a runner that stops leaves the VM of a kept
        check whose job began to the next runner (`take_up`)."""
        # the check the VM carries for the samples (`WorkVms.ci_checks`); removed again in `_finish`
        self.workvms.ci_checks[vm.id] = assignment_of(found)
        left = False
        try:
            if life is None:
                await work()
            else:  # the host ends unpacking, job and image copy by `work_until`, whatever the guest does (ADR-1849)
                until = life.work_until
                if found.taken:  # time for one answer: the job may have ended while no runner was there
                    until = max(until, self.clock() + self.poll_s + ANSWER_MARGIN)
                done, _ = await lifetime.bounded(work(), until, self.clock, self.tick)
                if not done:
                    self.log(f"runner.ci lifetime_reached check_id={found.check_id} workvm_id={vm.id}")
                    if found.taken:  # it never answered this runner: lost with the restart, not out of time
                        self._lost(found)
                    elif found.state not in FINAL or (found.image_max is not None and found.image is None):
                        found.end("timed_out", reason=lifetime.REASON)
        except asyncio.CancelledError:
            left = self._leaves(found) and found.state not in FINAL
            raise
        finally:
            if not left:
                await asyncio.shield(asyncio.ensure_future(self._finish(vm, found, life)))
            elif found.begun is None:  # nothing of the command ran: the next runner starts the check in a new VM
                await asyncio.shield(asyncio.ensure_future(self.workvms.delete(vm, reason="ci_ended")))
            else:
                self.log(f"runner.ci check_left check_id={found.check_id} workvm_id={vm.id}")

    async def _filled(self, shell: jobs.Shell, found: Check) -> bool:
        """The commit unpacked in the VM, and beside it a measuring run's files and repositories or the merge base of a
        check; False ended the check. A check's two downloads begin together: GitHub ends their links after five
        minutes, and the second one would wait until a large head is unpacked."""
        sources: list[Source] | None = None
        if found.sources is not None:
            sources = await found.sources()
            if not sources:
                found.end("error", reason="no_source")
                return False
        elif found.fetch is not None:  # placed here (ML-20): the VM downloads the head itself
            sources = [(None, found.fetch)]
            if found.base is not None:
                sources.append((BASE_FOLDER, found.base.url))
        downloads: list[list[VmStep]] = []
        for folder, url in sources or ():
            to = WORKSPACE if folder is None else f"/{folder}"
            # the link on stdin
            fetch: VmStep = (FETCH_SCRIPT, [to, str(ARCHIVE_MAX), str(FETCH_SECONDS)], (url + "\n").encode("ascii"))
            downloads.append([fetch] if folder is None else [(BESIDE_SCRIPT, [to], None), fetch])
        steps: list[VmStep] = []
        if sources is None:
            steps.append((UNPACK_SCRIPT, [WORKSPACE], found.archive))
        steps += [(PUT_SCRIPT, [f"{MEASURING_DIR}/{name}"], content) for name, content in found.files]
        if found.fetch is not None:
            filled = all(await asyncio.gather(*(self._stepped(shell, each) for each in downloads)))
        else:
            filled = await self._stepped(shell, [step for each in downloads for step in each])
        if not (filled and await self._stepped(shell, steps)):
            found.end("error", reason="transfer_failed")
            return False
        return True

    async def _stepped(self, shell: jobs.Shell, steps: list[VmStep]) -> bool:
        """The steps one after the other in the VM, up to the first one that fails; whether all went through."""
        for script, values, stdin in steps:
            argv = ["sudo", "-n", "/bin/sh", "-c", script, "sh", *values]
            try:
                done = await shell(argv, stdin=stdin, timeout=SYNC_TIMEOUT, limit=4096)
            except WorkVmError:
                return False
            if done.returncode != 0:
                return False
        return True

    async def _execute(self, vm: WorkVm, found: Check, life: lifetime.Lifetime | None = None) -> None:
        shell = self.workvms.deps.shell_for(vm)
        if not await self._filled(shell, found):
            return
        cwd = WORKSPACE if found.spec.cwd == "." else f"{WORKSPACE}/{found.spec.cwd}"
        # the job's limit: the check's own, shorter when the VM's lifetime leaves less (ADR-1849)
        requested = found.spec.timeout_seconds
        timeout = requested if life is None else life.job_seconds(requested, self.clock())
        if timeout < 1:  # unpacking used up the VM's life: the command does not start
            found.end("timed_out", reason=lifetime.REASON)
            return
        by_life = timeout < requested
        if found.files:
            found.env = ((SECONDS_ENV, str(int(timeout))),)
        job_id = jobs.new_job_id()
        if self.keep is not None and found.kept:  # before the start: no job runs that the next runner does not know
            found.begun = ci_keep.Begun(job_id, self.workvms.deps.now(), timeout, by_life, life)
            await self._save(found)
        try:
            started = await shell(
                jobs.start_argv(job_id, cwd, timeout),
                stdin=jobs.start_input(
                    found.spec.command, [{"name": name, "value": value} for name, value in found.env], None
                ),
                timeout=30.0,
                limit=4096,
            )
        except WorkVmError:
            started = None
        if started is None or started.returncode != 0:
            found.end("error", reason="start_failed")
            return
        found.job_id, found.job_started_at = job_id, self.workvms.deps.now()
        await self._job(vm, found, shell, job_id, self.clock() + timeout, by_life=by_life)

    async def _job(
        self, vm: WorkVm, found: Check, shell: jobs.Shell, job_id: str, deadline: float, *, by_life: bool
    ) -> None:
        """Follow the started job to its end (`_follow`); `by_life`: its limit is what the VM's lifetime left."""
        try:
            await self._follow(vm, found, shell, job_id, deadline)
        finally:
            if by_life and found.state == "timed_out" and found.reason is None:
                found.reason = lifetime.REASON  # the lifetime, not the check's own limit, ended it

    async def _follow(self, vm: WorkVm, found: Check, shell: jobs.Shell, job_id: str, deadline: float) -> None:
        """Poll the check's job until it ends, is cancelled or `deadline` passes on the host clock."""
        heard = self.clock()
        while True:
            try:
                piece = jobs.parse_piece(
                    await shell(
                        jobs.wait_argv(job_id, None, 0, self.poll_s),
                        stdin=None,
                        timeout=self.poll_s + ANSWER_MARGIN,
                        limit=jobs.HEADER_LIMIT + 1,
                    ),
                    limit=0,
                )
            except WorkVmError as error:
                now = self.clock()
                if await self._unanswered(vm, found, error, silent=now - heard, late=now >= deadline):
                    return
                await self.workvms.deps.sleep(self.poll_s)
                continue
            heard = self.clock()
            found.taken = False
            self.workvms.heard(vm)
            found.output_bytes, found.duration_ms = piece.output_bytes, piece.duration_ms
            if piece.state != "running":
                if piece.state == "timed_out":
                    found.end("timed_out")
                elif piece.state == "exited" and piece.exit_code is not None:
                    found.end("passed" if piece.exit_code == 0 else "failed", exit_code=piece.exit_code)
                else:
                    found.end("cancelled", reason="cancelled", exit_code=piece.exit_code)
                return
            stop = found.cancel or ("credit_exhausted" if self.workvms.deps.exhausted(found.owner.org_id) else None)
            if stop is not None or self.clock() >= deadline:
                with contextlib.suppress(WorkVmError):
                    await shell(jobs.kill_argv(job_id, "KILL"), stdin=None, timeout=10.0, limit=4096)
                if stop is None:
                    found.end("timed_out")
                else:
                    found.end("cancelled", reason=stop)
                return
            await asyncio.sleep(0)  # a wait that answered at once still lets the other checks and `cancel` run

    async def _unanswered(self, vm: WorkVm, found: Check, error: WorkVmError, *, silent: float, late: bool) -> bool:
        """A poll without a usable answer; True when the check ended (module docstring step 3, HOT-45). A cancel or
        used-up credit ends it `cancelled` at once, a job the VM no longer knows or a VM whose row is no longer
        `running` `vm_lost` at once; silence only after `lost_s` (the VM may be busy: ask again and raise the alarm),
        or the time limit. A check taken up whose VM is lost, or its time over, before the VM answered this runner was
        lost with the restart (`RESTARTED`)."""
        lost = RESTARTED if found.taken else "vm_lost"
        stop = found.cancel or ("credit_exhausted" if self.workvms.deps.exhausted(found.owner.org_id) else None)
        if stop is not None:
            found.end("cancelled", reason=stop)
            return True
        current = await records.get(self.db, vm.id)
        if error.code == "workvm_job_unknown" or current is None or current.state != "running":
            found.end("error", reason=lost)
            return True
        await self.workvms.unheard(vm)
        if silent >= self.lost_s:
            self.log(f"runner.ci unresponsive check_id={found.check_id} silent_s={int(silent)}")
            found.end("error", reason=lost)
            return True
        if late:
            if found.taken:  # nobody knows how its job ended
                found.end("error", reason=lost)
            else:
                found.end("timed_out")
            return True
        return False

    async def _keep(self, vm: WorkVm, found: Check, job_id: str) -> bool:
        """The summary and the log reference of the check's job (`testrun.log_reference`, kept nowhere: the VM goes
        with the check and the hub stores no full log, ADR-080 addendum of 2026-12-12; none without output); False when
        the VM did not answer for the job (HOT-45: its timeline is not asked for then)."""
        shell = self.workvms.deps.shell_for(vm)
        answered = True
        try:
            piece = jobs.parse_piece(
                await shell(
                    jobs.wait_argv(job_id, None, TAIL_CHARS * 4, 0),
                    stdin=None,
                    timeout=30.0,
                    limit=jobs.HEADER_LIMIT + TAIL_CHARS * 4 + 1,
                ),
                limit=TAIL_CHARS * 4,
            )
        except WorkVmError:
            answered = False
        else:
            output = jobs.text(piece.body)
            found.summary = summarize(output[-TAIL_CHARS:])
            found.output_bytes = max(found.output_bytes, piece.output_bytes)
            found.duration_ms = max(found.duration_ms, piece.duration_ms)
            if found.state in TAIL_STATES:  # the failure tail of a red check, masked (owner decision of 2026-12-16)
                found.tail = failure_tail(output)
        found.log = log_reference(found.output_bytes, NOWHERE)
        return answered

    async def _remember(
        self, vm: WorkVm, found: Check, job_id: str, ended: datetime, *, silent: bool, until: float | None
    ) -> None:
        """The memory timeline of the check's job to the hub before its VM goes (JOB-TIMELINE, `jobmemory`), under
        the session that bears the check: the runner's window is the job's start and `ended` (taken before the summary
        is read); without a start time it began `duration_ms` before `ended`. A VM whose alarm
        is raised, or that did not answer for the job just before (`silent`), is not asked (HOT-45, like
        `WorkVms._remember`): the check has no timeline, and the log line says why. The disk record is
        waited for only before `until`."""
        if silent or vm.id in self.workvms.alerted:
            self.log(f"runner.workvm job_memory_missing job_id={job_id} reason=unresponsive")
            return
        started = found.job_started_at or ended - timedelta(milliseconds=found.duration_ms)
        await jobmemory.remember(
            self.workvms.deps.shell_for(vm),
            self.workvms.deps.report_memory,
            self.log,
            job_id=job_id,
            run_id=None,
            workvm_id=vm.id,
            session_id=found.owner.session_id,
            started_at=min(started, ended),
            ended_at=ended,
            with_disk=self.workvms.deps.reports_job_disk(),
            left=lambda: None if until is None else until - self.clock(),
        )

    async def _read_report(self, vm: WorkVm, found: Check) -> None:
        """The report of a measuring run's program out of the VM; without one, or with one too large, it stays None."""
        shell = self.workvms.deps.shell_for(vm)
        argv = ["sudo", "-n", "/bin/sh", "-c", COPY_SCRIPT, "sh", f"{MEASURING_DIR}/report.json"]
        try:
            copied = await shell(argv, stdin=None, timeout=30.0, limit=REPORT_MAX)
        except WorkVmError:
            return
        if copied.returncode == 0 and not copied.truncated:
            found.report = copied.stdout

    async def _copy_image(self, vm: WorkVm, found: Check) -> None:
        """A build that passed: its archive out of the VM into `image_target`, bounded by `image_max` (module docstring,
        **build**); a copy that fails ends the build `error` and `_finish` removes the partial file."""
        assert found.image_target is not None
        assert found.image_max is not None
        shell = self.workvms.deps.shell_for(vm)
        handle: BinaryIO | None = None
        try:
            try:
                handle = await bulkio.run(_create_image, found.image_target)
                copied = await shell(
                    ["sudo", "-n", "/bin/sh", "-c", COPY_SCRIPT, "sh", IMAGE_PATH],
                    stdin=None,
                    timeout=IMAGE_COPY_TIMEOUT,
                    limit=found.image_max,
                    out=handle,  # through the open file, never by its name (`_create_image`)
                )
            except (WorkVmError, OSError):
                copied = None
            if handle is None or copied is None or copied.truncated or copied.returncode != 0:
                reason = IMAGE_TOO_LARGE if copied is not None and copied.truncated else IMAGE_MISSING
                found.end("error", reason=reason)
                self.log(f"runner.ci image_refused check_id={found.check_id} reason={reason}")
                return
            size, digest = await bulkio.run(_digest_image, handle)
            found.image = {"name": found.image_target.name, "bytes": size, "sha256": digest}
        finally:
            if handle is not None:
                handle.close()

    async def _collect(
        self, vm: WorkVm, found: Check, job_id: str, ended: datetime, until: float | None = None
    ) -> None:
        """The summary, log reference and failure tail of the check's job, then its memory timeline."""
        answered = await self._keep(vm, found, job_id)
        await self._remember(vm, found, job_id, ended, silent=not answered, until=until)

    async def _finish(self, vm: WorkVm, found: Check, life: lifetime.Lifetime | None = None) -> None:
        """Take the summary and the memory timeline, delete the VM (runs on every path, module docstring step 4); a
        build without its archive leaves no file behind. With a lifetime (ADR-1849) the summary and the timeline take
        at most until `Lifetime.finalize_until` (else the check keeps only the size of its output), and a deletion that
        is not confirmed is logged `runner.alert run_vm_cleanup_pending` for the sweep."""
        if found.state not in FINAL:  # the task was cancelled while the job ran
            if found.kept and found.cancel is not None:  # the controller cancelled it, then the runner stopped
                found.end("cancelled", reason=found.cancel)
            else:
                found.end("error", reason="vm_lost")
        if found.image_target is not None and found.image is None:
            if found.state == "passed":  # cancelled while its archive was copied
                found.end("cancelled", reason=found.cancel or "stopped")
            with contextlib.suppress(OSError):
                await bulkio.run(found.image_target.unlink, missing_ok=True)
        ended = self.workvms.deps.now()  # the job's end, before the summary is read
        self.workvms.ci_checks.pop(vm.id, None)  # the check ended: the VM carries none any more
        try:
            if found.job_id is not None and life is None:
                await self._collect(vm, found, found.job_id, ended)
            elif found.job_id is not None and life is not None:
                until = life.finalize_until(self.clock())
                done, _ = await lifetime.bounded(
                    self._collect(vm, found, found.job_id, ended, until), until, self.clock, self.tick
                )
                if not done:
                    self.log(f"runner.ci finalize_cut check_id={found.check_id}")
                    found.log = log_reference(found.output_bytes, NOWHERE)
        finally:
            await self._save(found)  # the end before the VM goes: a runner cut off here leaves it to the next one
            deleted = await self.workvms.delete(vm, reason="ci_ended")
            # with a lifetime only (ADR-1849): the deletion confirmed from the VM's row; the sweep repeats it
            if life is not None and not (deleted or await self.workvms.gone(vm.id)):
                self.log(f"runner.alert run_vm_cleanup_pending check_id={found.check_id} workvm_id={vm.id}")
            self._closed(found)
            self.log(
                f"runner.ci check_ended check_id={found.check_id} workvm_id={vm.id} state={found.state}"
                f" exit_code={found.exit_code}"
            )

    # -- the platform browser for `agent-ci setup` ----------------------------------------------------------------

    async def _fixed_session(self, owner: Owner) -> LocalSession:
        """The session of `owner` when it is the open main session of a fixed task of its workgroup on this device: its
        row in `runner.session` names the same task, workgroup and organization, has no parent and has not ended, and
        the workgroup's latest verified settings name the task in `fixed_tasks` (CI-04). Anything else is refused
        `owner_not_fixed` before the browser is touched."""
        async with self.db.connection() as conn:
            found = await session_records.get(conn, owner.session_id)
            if (
                found is None
                or (found.org_id, found.wg_id, found.task_id) != (owner.org_id, owner.wg_id, owner.task_id)
                or found.parent_id is not None
                or found.state in session_records.FINAL
            ):
                raise LinkRefused("owner_not_fixed")
            current = await workgroup_settings.load(conn, self.env.storage_key, found.wg_id)
        if not current.is_fixed_task(found.task_id):
            raise LinkRefused("owner_not_fixed")
        return found

    async def browser(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """One action of the platform browser session of the fixed task `owner` (`agent-ci setup`, spec 16 section
        17.9). `owner` is taken only when `_fixed_session` finds it. It is recorded and watched like every platform
        browser session; the record masks `code` and `state` of a URL (`workvm.browser.redact_url`). The answer to the
        controller carries the page's URL, title and outcome only, and nothing of it is logged here."""
        tool, arguments, owner = body.get("tool"), body.get("arguments"), owner_of(body.get("owner"))
        if tool not in BROWSER_TOOLS or not isinstance(arguments, dict):
            raise LinkRefused("request_invalid")
        if self.browsers is None:
            raise LinkRefused("browser_unavailable")
        session = await self._fixed_session(owner)
        try:
            answer = await self.browsers.call(self.env, session, str(tool), arguments)
        except CallFailed as failed:
            raise LinkRefused(failed.error) from None
        self.log(f"runner.ci browser tool={tool} ok={str(answer.get('ok') is True).lower()}")
        return {key: answer.get(key) for key in ("url", "title", "ok", "error")}

    # -- audit -----------------------------------------------------------------------------------------------------

    async def audit(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        task, target, result, detail = (
            body.get("task_id"),
            body.get("target_id"),
            body.get("result"),
            body.get("detail"),
        )
        if isinstance(detail, dict) and "size" in detail and "cpus" not in detail:  # a controller of an earlier version
            detail = {key: value for key, value in detail.items() if key != "size"} | {
                "cpus": None if detail["size"] is None else cpus_in(detail)
            }
        if (
            not isinstance(task, str)
            or UUID.fullmatch(task) is None
            or not isinstance(target, str)
            or TARGET.fullmatch(target) is None
            or result not in RESULTS
            or not isinstance(detail, dict)
            or not set(DETAIL_REQUIRED) <= set(detail) <= set(DETAIL_KEYS)
            or not (detail.get("job_id") is None or jobs.JOB_ID_RE.fullmatch(str(detail["job_id"])))
            or not (detail.get("check_id") is None or CHECK_ID.fullmatch(str(detail["check_id"])))
            or not (detail["cpus"] is None or cpus_in(detail))
        ):
            raise LinkRefused("request_invalid")
        item = {
            "action": "ci.job",
            "result": result,
            "task_id": task,
            "target_kind": "ci_job",
            "target_id": target,
            # an optional key is left out rather than sent as null: the hub refuses a null one (`ci.job` of
            # `contracts/audit`), and a row of an accepted or refused head has no VM, so no cores and no job yet
            "detail": {
                key: detail[key]
                for key in DETAIL_KEYS
                if key in detail and not (key in DETAIL_OPTIONAL and detail[key] is None)
            },
        }
        await self.enqueue_audit(item)
        return {}

    # -- the page of a head (ADR-691) ------------------------------------------------------------------------------

    async def report(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """One state of one check as an event `ci.check` (module docstring, **report**)."""
        owner, run, head = owner_of(body.get("owner")), body.get("run"), body.get("head")
        name, state, reason = body.get("check"), body.get("state"), body.get("reason")
        check_id, queued_at = body.get("check_id"), body.get("queued_at")
        if not isinstance(head, dict):
            raise LinkRefused("request_invalid")
        repo, number, sha = repo_name(head.get("repo")), head.get("number"), head.get("sha")
        if (
            not isinstance(run, str)
            or UUID.fullmatch(run) is None
            or repo is None
            or not isinstance(number, int)
            or isinstance(number, bool)
            or not 0 < number <= NUMBER_MAX
            or not isinstance(sha, str)
            or SHA.fullmatch(sha) is None
            or not isinstance(name, str)
            or NAME.fullmatch(name) is None
            or state not in REPORT_STATES
            or (reason is not None and (not isinstance(reason, str) or REASON.fullmatch(reason) is None))
            or (check_id is not None and (not isinstance(check_id, str) or CHECK_ID.fullmatch(check_id) is None))
            or not isinstance(queued_at, str)
            or TIME.fullmatch(queued_at) is None
        ):
            raise LinkRefused("request_invalid")
        if self.emit is None:
            raise LinkRefused("checks_unavailable")
        found = None if check_id is None else self.checks.get(check_id)
        if found is not None and (found.owner != owner or found.spec.name != name):
            raise LinkRefused("request_invalid")  # a check of another task or name is never reported under this one
        final = state in REPORT_FINAL
        if final and found is not None and found.ended_at is None:
            # the area still takes the check's summary and deletes its VM: the controller asks again on its next tick
            raise LinkRefused(NOT_READY)
        ended = None
        if final:  # the area's own end when it has one, else now (a check that never ran, or ended at the controller)
            ended = found.finished if found is not None else None
            ended = ended or format_time(self.workvms.deps.now())
        event = {
            "repo": repo,
            "number": number,
            "sha": sha,
            "check": name,
            "state": state,
            "reason": None if reason is None else (reason if reason in REPORT_REASONS else "other"),
            "queued_at": queued_at,
            "ended_at": ended,
            **self._facts(found, final),
        }
        await self.emit(owner, run, event)
        self.log(f"runner.ci reported run={run} state={state} check_id={event['check_id']}")
        return {}

    def _facts(self, found: Check | None, final: bool) -> dict[str, Any]:
        """The facts of a reported check (`report`): the area's own record of it; the job ID only with a log reference
        (the job had output). An open check has no duration yet (a report is not repeated while it runs)."""
        if found is None:
            return dict.fromkeys(("check_id", "job_id", "started_at", "duration_ms", "exit_code", "summary", "log"))
        started = found.started
        if not final:
            return {"check_id": found.check_id, "started_at": started} | dict.fromkeys(
                ("job_id", "duration_ms", "exit_code", "summary", "log")
            )
        facts = {
            "check_id": found.check_id,
            "job_id": found.job_id if found.log is not None else None,
            "started_at": started,
            "duration_ms": found.duration_ms if started is not None else None,
            "exit_code": found.exit_code,
            "summary": found.summary,
            "log": found.log,
        }
        # the failure tail only where there is one (ADR-080, 2026-12-16): an event without it keeps the form a reader
        # of an earlier version takes, which refuses an unknown field
        return facts if found.tail is None else facts | {"tail": found.tail}

    async def close(self) -> None:
        """Stop the checks (daemon shutdown): a kept one is left to the next runner (`take_up`) with its VM, its job
        and its placement; every other one deletes its VM, and the rest goes with the work VM reconciliation."""
        running = [found.task for found in self.checks.values() if found.task is not None and not found.task.done()]
        placements = [
            found.placement
            for found in self.checks.values()
            if found.placement is not None and found.state not in FINAL and not self._leaves(found)
        ]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        for ident in placements:  # a check on another device that nobody goes on with: its target stops it
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.placer.cancel(ident, STOPPED), timeout=5.0)
