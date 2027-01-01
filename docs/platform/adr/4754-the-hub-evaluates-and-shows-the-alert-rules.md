# ADR-4754: The hub evaluates and shows the platform's alert rules

Status: Accepted (2026-12-31), on the order to give the platform an operations view of its own on the monitoring it already has.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A job of the hub evaluates every alert rule once a minute and the one about the connections with each change of one, stores the states and shows them to platform admins; it sends nothing, and a rule whose input the hub does not hold is shown without data, never as in order.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The alert rules of the platform stand in `deploy/monitoring/alerting/` and are evaluated by a Grafana outside the platform (`08-monitoring.md` §5).
  A platform admin sees their state there only.
- Most of their inputs are the hub's own: it writes `agent_hub.prom`, and it holds the connection of every device and the samples of every VM.
- Other inputs stand only in the textfiles of the runners and of the CI controller, which the hub does not read.

## Decision

1. **The hub evaluates and shows; it sends nothing.**
   The delivery stays with Grafana, so the recipients stay as they are and `deploy/monitoring/` does not change.
2. **The catalogue is code, and a test holds it to the files.**
   `agent_hub.alerts.rules.RULES` names all 68 rules with severity, threshold and `for`.
   (One fewer than without [ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md), which removed the rule of the open calls; the two rules of the requests and statements compare each duration with the maximum the hub writes beside it.)
   A test compares it with the two files, and another runs every case of the operator's rule tests for the evaluated rules through the hub's evaluation.
3. **The hub's rules read the text the hub already measures.**
   The job `storage.textfile` keeps its last text in the process, before it writes the file, so a full disk is still seen.
   The longest durations start again with each measurement: a second reader would take them from the first, so the text is measured once for both.
   Three counters have a second part, which the mirror process (ADR-4716) writes into a file beside the hub's; the hub reads it, and while that process runs the jobs and its file is missing or old, a rule about them has no data.
4. **A rule is evaluated by an equal input or not at all.**
   34 rules have one (one fewer by ADR-4525); 34 are `no_data` with their reason (`08-monitoring.md` §6.5).
   Two rules the hub could have judged by something close are among the 34: the capacity in a heartbeat counts the warm VMs of the pool as free, and the audit of a wipe names its first failure and never its end.
5. **No data is never in order.**
   An input that is missing, too old or without its past gives `no_data`.
   A row carries `stale_at`, two and a half intervals after its evaluation, and a reader shows it as unknown from then on.
   A pass that fails stores nothing, so its rows end by themselves.
6. **One row per rule and one per series that is not in order.**
   The states are written by the two jobs alone, `alerts.evaluate` for every rule and `alerts.connections` for the one of point 10, and served as stored, in the stored order.
   A rule lists at most 20 series and says when there are more.
   A series that is in order again keeps its row outside the list, and that row is overwritten when the series fires again.
   When a rule fired and for how long stands nowhere else in the hub, so E-66 covers it: each period in which a rule or a series fired is kept in `hub.row_history`, as the hub keeps every overwritten state.
   The other states are not kept: they say nothing the input of the rule does not, and a pending row that ends reported nothing.
   The kept periods name devices by their ID and belong to no organization, so no export carries them.
   The kept past values are working values, not a history, and end with their longest window.
7. **A frame after every evaluation.**
   `platform_alerts` names the times of the evaluation and whether the list changed.
   A frame only on a change would leave an open page unable to tell a quiet hour from a hub that stopped evaluating, or it would have to ask by an interval, which E-105 forbids.
   The page reads the list again on a change only.
   The times are those of the oldest row shown, so a pass over one rule (point 10) never claims that all were evaluated.
   A pass over one rule that finds nothing new sends no frame, and so it stores no row again either: a row ends at the same time for an open page and for a new one.
8. **The device stands in the labels by its ID.**
   Its name is joined for the reader with the right; the frame, the audit and the rule texts name none.
9. **One pass writes at a time**, held by two advisory locks of the transaction, one of which the release before this one knows.
   A pass takes its time and reads after it has them, so none stores something older over something newer, also while two releases run.
10. **A connection is judged with its event, a sampled figure with its sample.**
    The rule `agent-runner-hub-disconnected` is the one whose input changes by an event the hub sees itself: a device is certified, connects, loses its connection or leaves.
    E-105 therefore applies to it: the signal of that event wakes the job `alerts.connections`, which judges this rule alone and stores and tells the change within a second.
    Two of its passes begin at least 0.2 seconds apart, so the events of many devices at once are few passes and few frames.
    It also wakes itself at the moment a pending row has lasted the rule's `for`.
    The pass once a minute stays: it samples the figures of all other rules, and for the connections it is the safety net only.
    A device that came, left or changed its connection and that it finds 15 s or more later is one no event told, and is logged as a defect (`agent_alert_connection_missed_total`).
    Of this rule each lost device the list has no room for keeps a row too, outside the list, so a device that only moves up in a full list is known and is no such defect, and its violation goes on.
    Wakes are no queue: a device can connect and be lost again before a pass.
    So a pass notes with the row of a lost device what it saw of it, its last sign of life (`seen`), and the next one compares the note for equality: a lost device with another one was connected in between, so its violation ends and the new one begins anew.
    A comparison of times was tried first and failed: a change is stamped before its commit, so a pass may be later than the stamp and not have seen it.
    The state and the note come from one read, since two reads of one transaction may see different states, and the time of the pass is taken right before that read.
    It is the clock of the hub, which also stamps every connect, heartbeat and end; the time of a PostgreSQL statement beside them would compare two clocks.
    Where the clocks of two hub processes differ, the window of the heartbeat (`AGENT_HUB_DEVICE_ONLINE_SECONDS`) is off by that difference, as for every other reader of it; what a pass notes and what the safety net counts as a change do not depend on it.
    A table of transitions was the alternative; the note is enough for this rule.
    The first event of an empty or restored database is judged too; the other rules are then stored without data and already ended, so the evaluation is shown as unknown until its first pass, and the device with its fresh state.
    The signal and the wake stay in their process, so no message exists that a hub process of an older release could refuse; such a process leaves the rule to the pass once a minute.
    A wake of the whole evaluation was no choice: right after a start the hub holds no figures yet, so it would turn every other rule to `no_data`.

### Every order of a change and a pass

For both jobs alike: what is committed before the read of a pass belongs to it, what is committed later to the next one, whatever its stamp.
"Lost" is a pending violation since the named pass, "period kept" the end of a firing one.
`test_every_order_of_a_change_and_a_pass` runs each row with both jobs.

| Before the pass | Committed before the read | Committed after the read | This pass stores | The next pass stores |
|---|---|---|---|---|
| connected, heartbeat nearly too old | - | heartbeat | connected | connected |
| connected, heartbeat too old | - | heartbeat | lost since this pass | connected |
| connected, heartbeat too old | - | end of the silent connection | lost since this pass | the same |
| connected | end | - | lost since this pass | the same |
| connected | - | end, also stamped before the pass | connected | lost since the next pass |
| connected | end, connect | - | connected | connected |
| connected | end | connect | lost since this pass | connected |
| connected | - | end, connect | connected | connected |
| firing | connect | - | connected, period kept | connected |
| firing | - | connect, also stamped before the pass | firing as before | connected, period kept |
| firing | connect, end | - | lost since this pass, period kept | the same |
| firing | connect | end | connected, period kept | lost since the next pass |
| firing | - | connect, end, also stamped before the pass | firing as before | lost since the next pass, period kept |
| firing, silent | end of the silent connection | - | firing as before | the same |
| firing, silent | - | heartbeat | firing as before | connected, period kept |
| firing, silent | - | heartbeat, end | firing as before | lost since the next pass, period kept |
| pending, due in this pass | - | - | firing since this pass | the same |
| pending, due in this pass | connect | - | connected | connected |
| pending, due in this pass | - | connect | firing since this pass | connected, period kept |
| pending, due in this pass | connect, end | - | lost since this pass | the same |
| pending, due in this pass | connect | end | connected | lost since the next pass |
| pending, due in this pass, also of a device that never connected | - | connect, end, also stamped before the pass | firing since this pass | lost since the next pass, period kept |

A change no event told is a difference between what the last evaluation stored of a device and what this pass finds, 15 s or more after its stamp:

| The pass of `alerts.evaluate` finds | Logged |
|---|---|
| a device that is lost, back or gone and was not so at the last evaluation, in the list or outside it | yes |
| the same, committed after the read of the last evaluation with an earlier stamp | yes |
| a lost device that connected and was lost again since the last evaluation | yes |
| a lost device that only comes into the list as others leave it | no |
| a silent device whose connection has not ended yet | no, its end is the event |

## Consequences

- The page can differ from Grafana for a moment: the hub samples once a minute, Grafana's source every 15 s.
- After the deploy `agent-hub-database-growth` is `no_data` for a day, `agent-hub-mirror-process-gone` as well where no mirror process was seen yet, and each rule about a counter for one minute.
- A change of a rule in `deploy/monitoring/alerting/` needs the same change in the catalogue and its name in the texts of the page, or the test is red.
- A rule of a runner gets a state as soon as the hub is told its value; that needs a change of the runner's samples.
- Both tables are derived: no export carries them, and the job fills them again; a restored hub starts without the kept periods.

## Alternatives considered

- **Read the states from Grafana**: the hub would need an access to it, and the page would be blind exactly when that monitoring is.
- **Judge every runner rule by the closest figure**: the page would say "in order" for something the rule does not mean.
- **Send the alerts from the hub**: two senders for one alert, and alerts of devices in chats that do not get them today.
- **Evaluate in the request**: E-101 forbids it.
