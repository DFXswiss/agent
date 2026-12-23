# Runbook: profiling a VM's control process or the runner (py-spy)

Scope: taking a CPU profile of a guest VM's `agent_guest.control` or `agent_guest.server`, or of a device's
`agent_runner run`, without a shell in the VM and without root on the device
([05 §5.6](../spec/05-runner.md#56-operator-profiles-py-spy-adr-465), ADR-465).
Only a user with the platform role
`operator` can do it, from their own `agent-platform` (an agent session cannot).

## 1. Prerequisites

Nothing in the guest VMs: no root or sudo of the Lima default user is needed for a guest target.

- The platform role `operator` (the root key's command `grant-role operator --user ID`,
  [platform-root-key.md](platform-root-key.md) §3).
- Guest VMs of a golden that has py-spy (guest 0.29.0 or newer; an older one answers `failed` `upstream_error`, log
  `result=guest_not_found`).
- For the runner itself: the device installed with `agent-runner service install --profile platform` as root
  ([runner-installation.md](runner-installation.md) §3).
  It installs the pinned py-spy, the root-owned wrapper
  `/usr/local/libexec/agent-runner-profile/profile-runner` and the sudoers rule `/etc/sudoers.d/agent-runner-profile`.
  Check: `sudo -l -U <runner account>` lists exactly that wrapper.

The command below works on every device, with or without the operator's root in the guest VMs (the hub's decision
`guest_operator_root` per device, [runner-installation.md](runner-installation.md) §3a): the capture runs in the VM's control
process, which is root, never through `sudo` of the Lima default user.
It is journaled (who, target, mode, duration,
result), bounded, one capture per process, never with local variables, and it needs no shell on the device.

Only where the setting is `on` - platform devices by default (ADR-465 section 6 and its addendum) - does the operator
also have root in every guest VM, so `limactl shell <vm> sudo /opt/agent-guest/bin/py-spy dump --pid <pid>
--nonblocking` works by hand (never add `--locals`: it copies values such as tokens into the output).
Where it is
`off` there is no sudo rule for py-spy: a rule for the pinned binary could not keep `--locals` out (a sudoers argument
pattern also matches further arguments) and could read any process of the VM, the sessions' too; use the command.

## 2. Take a profile

Name the VM by its Lima instance name (`arp-…`, as `limactl list` on the device shows it) or its VM ID (`vm-…`, in
the device's log).
Then, on your own computer:

```sh
# 30 s of the guest control process at 100 samples per second (defaults), per thread, with the GIL holder only:
agent-platform device profile --device <device_id> --target control --vm <vm_id> --threads --gil
# the guest API process, 60 s:
agent-platform device profile --device <device_id> --target server --vm <vm_id> --seconds 60
# all thread stacks of the control process once:
agent-platform device profile --device <device_id> --target control --vm <vm_id> --mode dump
# the runner and its multiprocessing children:
agent-platform device profile --device <device_id> --target runner --subprocesses --out ~/profiles
```

`--seconds` 1-300, `--rate` 1-1000, flags `--threads`, `--gil`, `--idle`, `--native`, `--subprocesses` (a dump takes
only `--native` and `--subprocesses`).
There is no option for local variables: a profile never holds a value of the
process, only function names, files and lines. py-spy reads the target `--nonblocking`: the process is not stopped.
`--native` is the exception: py-spy can unwind native stacks only by pausing each sampled thread for the moment of
its sample, so the target is paused that briefly per sample; on the runner (macOS) and where py-spy has no native
unwinding it ends as `failed`.

Captures of different processes run side by side.
A second request for the same process replaces the first request;
if the first capture is already running in the guest, the second one is refused `busy` until it ends - wait for it.

The command waits the duration plus two minutes and prints where it wrote the files (`agent-platform: flamegraph
written to …`).
When it returns `step` `waiting` (or `chunk`) with a `request_id` instead, the capture is still
running: run the same command again with `--request <request_id>` (the command's help names it under "next").
A profile whose gzip exceeds 3.75 MiB (what one answer can carry) is `too_large`: record fewer seconds or a lower
`--rate`.

## 3. Read the result

- `profile-<target>-<vm>-<time>.svg`: the flame graph.
  The width of a box is its share of the samples; the outermost
  frame is at the bottom, each thread is a box of its own above `all`.
  Open it in a browser; a box's tooltip names the
  function, file, line and samples.
- `profile-<target>-<vm>-<time>.speedscope.json`: the same samples for https://www.speedscope.app (drag the file in;
  it stays in the browser).
  "Left Heavy" merges the stacks; "Sandwich" sorts by self time.
- `top` in the command's answer: the 15 functions with the most self time (samples in which the function was the
  innermost frame; seconds of samples) over all threads, with their share in percent.
  A wait (`threading.wait`, `select`, `sleep`) at the top means
  idle threads; with `--gil` only the thread holding the GIL is sampled, so CPU work stands out.
- A dump (`.txt`): every thread with its current stack.

## 4. Faults

- Answer: `failed` `forbidden`
  - Meaning: not an operator, or the request came from an agent
  - Action: grant the role; run it yourself
- Answer: `failed` `busy`
  - Meaning: a capture of that process runs
  - Action: wait for it
- Answer: `failed` `upstream_error`
  - Meaning: see the device's log line `runner.profile capture … result=<reason>`: `vm_unknown` (not running on this device), `guest_not_found` (golden without the route), `guest_unavailable` (py-spy missing or failed in the VM:
    the line `agent-guest-control: profile … result=` in the VM's journal of `agent-guest-control.service` names why), `request_invalid`, `failed`/`timeout` (the runner's wrapper: `sudo -n` refused or py-spy failed, also `--native` on macOS), `too_large`; `result=cancelled` is a request replaced by a newer one for the same process or past its 15 minutes
  - Action: fix the cause and repeat
- Answer: `failed` `timeout`
  - Meaning: the device answered nothing within the request's 15 minutes
  - Action: check the device
