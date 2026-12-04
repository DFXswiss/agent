# Runbook: dedicated Macs (ADR-325, 17-dedicated-mac.md)

For the operator of an execution device that controls a stock of dedicated Macs.

## 1. Cabling and network
- Connect every box only to its controller: Thunderbolt Bridge or a USB-C Ethernet adapter of the controller. Never
  plug a box into the site network and never give it the site's Wi-Fi password.
- For the erase method `restore`: a second USB-C cable from the controller to the box's DFU port (the port named by
  Apple for DFU on that model).
- The controller forwards the box's traffic only through its Cloudflare client's tunnel (pf anchor
  `com.apple/001.agent.mac`, fail-closed like the work VM anchor; installed in the live test of the first box).

## 2. The runner's key
`agent-runner mac key` creates `<home>/mac/id_ed25519` once and prints the public key. It goes into the bootstrap
package as the only key of the controller account `agentctl`.

## 3. Bootstrap package (installed after every erase)
- the account `agentctl` (administrator, SSH key login only, the key of section 2), Remote Login on the private link;
- the Xcode command line tools;
- `/usr/local/sbin/agent-mac` and `/usr/local/sbin/workvm-job` (both 0755, from `images/mac/files/`), the work image's
  `workvm-job` as `/usr/local/libexec/agent-mac/workvm-job-core`;
- at the first boot `uuidgen > /var/db/agent-mac/generation`;
- with MDM: a profile that allows Remote Management (Screen Sharing) to be switched on by `agent-mac`, and the Wi-Fi
  restriction.

## 4. Adding a box
```
agent-runner mac add --name mini-01 --host 192.0.2.2 --serial <serial> --model "Mac mini (M6)" --chip "Apple M6" \
  --cpus 10 --memory-gib 32 --disk-gib 1024 --erase mdm --ecid 0x1A2B3C4D5E6F
agent-runner mac ready mini-01      # checks host key, generation, accounts, /workspace, helper; free when it holds
agent-runner mac list
agent-runner mac devices            # the MDM's devices and the box of the stock with each serial
```
`--ecid` (the box's ECID as `cfgutil --format JSON list` shows it in DFU mode) cables the box for the emergency path.

## 5. MDM connector
`AGENT_RUNNER_MAC_MDM_COMMAND` names the connector to the MDM (one small program per product; the verbs `devices`,
`device`, `clear-activation-lock`, `erase`, `command`, `install` and their JSON answers are in 17-dedicated-mac.md §6).
At the MDM and in Apple Business Manager: the boxes assigned to the MDM server, the ADE profile of
`EnrollmentSettings.profile()` (await device configuration, the listed panes skipped, the hidden administrator
`agentctl`), the agent package `agent-mac-bootstrap` (signed `.pkg`) available for installation, Activation Lock
bypass codes escrowed. Renew the APNs MDM push certificate every year before it expires.

## 6. Emergency path: DFU restore
On the controller: Apple Configurator's `cfgutil` (`/usr/local/bin/cfgutil`) and `macvdmtool`
(`/usr/local/sbin/macvdmtool`), with the sudoers rule `<runner user> ALL=(root) NOPASSWD: /usr/local/sbin/macvdmtool dfu`.
- `agent-runner mac restore <box>`, or from any machine of a user in `AGENT_RUNNER_MAC_OPERATORS`:
  `agent-platform mac restore --device <device> --box <box> --wait`.
- A failed MDM erase of a box with an ECID is restored automatically.
- After the restore: with an MDM the box enrolls by ADE and continues by itself. Without one, set it up in Setup
  Assistant (no Apple ID, no Wi-Fi), create `agentctl`, install the bootstrap package, then `agent-runner mac ready
  <box>`. A box that fails the check stays `failed` with the reason (`agent-runner mac list`).
- A box that waits on a Setup Assistant pane after an MDM erase is `setup` with the pane's name: click it (locally or
  through the KVM), then `agent-runner mac ready <box>`.
- `agent-runner mac ready` frees a box that a task used only after an erase its source confirmed since that use (the
  MDM acknowledged `EraseDevice` and saw the box enroll again, or the restore finished with exit status 0; after a
  click in Setup Assistant `ready` asks the MDM again; while the agent package is still pending the box goes back to
  `erasing` and becomes free by itself once it is installed and verified; before the MDM sees the box enroll again it
  stays `setup` with the MDM's answer). A box whose erase never started, or failed before its source confirmed it,
  stays as it is
  with the problem "no erase confirmed by its source since the last task": run `agent-runner mac erase <box>` or
  `agent-runner mac restore <box>` first.

## 7. Taking a box out
`agent-runner mac retire <box>` (only while no task holds it). `agent-runner mac erase <box>` erases a free or failed
box on request.
