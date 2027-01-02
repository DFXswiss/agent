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
   `agent_hub.alerts.rules.RULES` names all 70 rules with severity, threshold and `for`.
   (One fewer than without [ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md), which removed the rule of the open calls; the two rules of the requests and statements compare each duration with the maximum the hub writes beside it.)
   A test compares it with the two files, and another runs every case of the operator's rule tests for the evaluated rules through the hub's evaluation.
3. **The hub's rules read the text the hub already measures.**
   The job `storage.textfile` keeps its last text in the process, before it writes the file, so a full disk is still seen.
   The longest durations start again with each measurement: a second reader would take them from the first, so the text is measured once for both.
   Three counters have a second part, which the mirror process (ADR-4716) writes into a file beside the hub's; the hub reads it, and while that process runs the jobs and its file is missing or old, a rule about them has no data.
4. **A rule is evaluated by an equal input or not at all.**
   36 rules have one (one fewer by ADR-4525, one more by ADR-5898); 35 are `no_data` with their reason (`08-monitoring.md` §6.5).
   Two rules the hub could have judged by something close are among the 35: the capacity in a heartbeat counts the warm VMs of the pool as free, and the audit of a wipe names its first failure and never its end.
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
   A pass over one rule that changes nothing in the list sends no frame, and so it stores no row either: a row ends at the same time for an open page and for a new one.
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
    Wakes are no queue, and a change is stamped before its commit: a device can connect and be lost again between two passes, or a pass can be later than a stamp it did not see.
    Two models that worked out from the pass before whether a device came back in between, one by the times and one by a note of what that pass saw, each failed on several orders of events.
    So no pass works that out.
    Since when a device is lost is a fact of its stored times: the end of its connection or, when that is earlier, the moment its last heartbeat was too old (30 s, `AGENT_HUB_DEVICE_ONLINE_SECONDS`); never before its newest certification, which is also the begin for a device that never connected.
    The end alone would not do: `stream.presence_expire` stamps the end of a silent connection with its own time, so a late one would begin a loss anew although the device never came back.
    Every pass takes that begin anew, and the state follows from it alone: pending until the rule's `for` has passed since then, firing from then on.
    A reconnect and a loss in between move the begin by themselves, so the violation is pending again.
    A firing period ends with the pass that stores so: when the device is connected or has left, when its loss is pending again, or when the period began before the present loss could fire; then the next one begins with that pass.
    The next one begins at the time the history trigger gives the old one as its end or, when that is later, at the time of the pass.
    The trigger serves all tables and keeps the changed columns alone, so the pass ends every period that is over first, which keeps its state and its begin whatever follows, and begins a new one at the time it finds in `hub.row_history`, or at its own when that is later.
    The time a period ends at is therefore that of the pass, not that of the reconnect.
    The state comes from one read, since two reads of one transaction may see different states, and the time of the pass is taken under the locks and right before that read.
    It is PostgreSQL's clock: all hub processes share it, both jobs therefore have one time that does not go back from one process to the next, and the history dates the end of a period by it.
    Where a row the pass judges has a later time stored, its begin or its last evaluation, the pass takes the newest of these instead, so time never runs backwards for a stored alert.
    Whether a heartbeat or a figure is too old it asks the clock itself: a time stored for one device makes no other one lost.
    The clock of the hub process was the alternative: two processes could then find one loss due and not due in turn, and the end of a period came from another clock than its begin.
    The price is one limit: connects, heartbeats and ends are stamped by the hub's clock, so the begin of a loss, and with it its firing, is off by the difference between the two clocks, and a heartbeat counts as too old that much earlier or later.
    The same holds for every other time of the hub beside that of a pass: the age of a figure, and `stale_at` for a reader.
    The end of a kept period is never before its begin: a trigger of the history rows of this table takes the later of the two (migration `20270101172500_alert_period_end`).
    A hub process of the release before begins a firing period by its own clock, and that can be a little too early for the loss by its stored times; in the first pass of a new release over its rows such a period can be split once into two.
    No device and no alert is lost by it, and nobody is told twice, since the hub sends none.
    If that first pass comes before the loss is due by its stored times, the alert is pending and off the operations page until it is due, once per device.
    This happens when the loss by its stored times begins later than the release before assumed, for example after a clock was set back or after a new loss that release did not see, and it lasts until ten minutes after that begin.
    If PostgreSQL's own clock is set back, the passes stand at the newest stored time until it has caught up: an alert that fires goes on, a pending one fires later, and after 150 s by the hub's clock the evaluation counts as unknown.
    If the hub's clock, which stamps the loss, is set back by more than ten minutes, a device lost after that can fire at once, because the time of the pass does not go back with it.
    The operations page asks the age of an evaluation only to know whether it is too old: one dated up to a second after its own clock is fresh and counts as made now, and one dated later is unknown (ADR-4753 decision 3).
    So with PostgreSQL's clock ahead it notices a stopped evaluation that much later.
    After a stop of the hub for ten minutes or longer the first pass shows every device that is not back yet as firing at once: it was lost that long.
    After a crash nobody stamped the end of the connections, so a loss begins 30 s after the last heartbeat and fires up to 30 s later than after an orderly stop.
    A table of transitions was the alternative; the stored times are enough for this rule.
    The first event of an empty or restored database is judged too; the other rules are then stored without data and already ended, so the evaluation is shown as unknown until its first pass, and the device with its fresh state.
    The signal and the wake stay in their process, so no message exists that a hub process of an older release could refuse; such a process leaves the rule to the pass once a minute.
    A wake of the whole evaluation was no choice: right after a start the hub holds no figures yet, so it would turn every other rule to `no_data`.

### Every order of a change and a pass

For both jobs alike: what is committed before the read of a pass belongs to it, what is committed later to the next one, whatever its stamp.
"Lost" is a pending violation since the begin of the newest loss, "period kept" the end of a firing one.
"In order" is the device: when the last active device left, the rule itself has nothing to judge and is `no_data`.
`test_every_order_of_a_change_and_a_pass` runs each row with both jobs.
An order without a row follows from the same two facts: what the read holds and the begin of the loss it gives.

| Before the pass | Committed before the read | Committed after the read | This pass stores | The next pass stores |
|---|---|---|---|---|
| connected, heartbeat nearly too old | - | heartbeat | connected | connected |
| connected, heartbeat too old | - | heartbeat | lost since it was too old | connected |
| connected, heartbeat too old | - | end of the silent connection | lost since it was too old | the same |
| connected, heartbeat too old | - | heartbeat or connect, then end | lost since it was too old | lost since that end |
| connected, heartbeat too old | - | a later heartbeat that is too old as well | lost since it was too old | lost since the later one was too old |
| connected, heartbeat too old | heartbeat or connect | - | connected | connected |
| connected, heartbeat too old | end of the silent connection | - | lost since it was too old | the same |
| connected | the device leaves | - | in order | in order |
| connected | - | the device leaves | connected | in order |
| connected | end | - | lost since that end | the same |
| connected | - | end, also stamped before the pass | connected | lost since that end |
| connected | end, connect | - | connected | connected |
| connected | end | connect | lost since that end | connected |
| connected | - | end, connect | connected | connected |
| connected | end | connect, end | lost since the first end | lost since the second end |
| pending, not due | - | - | as before | as before |
| pending, not due | - | connect | as before | connected |
| pending, not due | - | connect, end | as before | lost since that end |
| pending, not due | connect | - | connected | connected |
| pending, not due | connect, end | - | lost since that end | the same |
| pending, not due | the device leaves | - | in order | in order |
| pending, not due | - | the device leaves | as before | in order |
| firing | connect | - | connected, period kept | connected |
| firing | - | connect, also stamped before the pass | firing as before | connected, period kept |
| firing | connect, end | - | lost since that end, period kept | the same |
| firing | connect | end | connected, period kept | lost since that end |
| firing | - | connect, end, also stamped before the pass | firing as before | lost since that end, period kept |
| firing | connect, end | connect | lost since that end, period kept | connected |
| firing | connect, end ten minutes ago, no pass since; also stamped before the period began | - | firing since this pass, period kept | the same |
| firing | the device leaves | - | in order, period kept | in order |
| firing | - | the device leaves | firing as before | in order, period kept |
| firing | the device leaves and is certified again | - | lost since that certification, period kept | the same |
| firing, silent | end of the silent connection | - | firing as before | the same |
| firing, silent | heartbeat | - | connected, period kept | connected |
| firing, silent | - | heartbeat | firing as before | connected, period kept |
| firing, silent | - | heartbeat, end | firing as before | lost since that end, period kept |
| pending, due in this pass | - | - | firing since this pass | the same |
| pending, due in this pass | connect | - | connected | connected |
| pending, due in this pass | - | connect | firing since this pass | connected, period kept |
| pending, due in this pass | connect, end | - | lost since that end | the same |
| pending, due in this pass | connect | end | connected | lost since that end |
| pending, due in this pass, also of a device that never connected | - | connect, end, also stamped before the pass | firing since this pass | lost since that end, period kept |
| never connected, certified ten minutes ago | - | - | firing since this pass | the same |
| left while lost | certified again | - | lost since that certification | the same |
| left while lost | - | certified again | in order | lost since that certification |
| connected, no pass for more than ten minutes | end, ten minutes ago or longer | - | firing since this pass | the same |

Three limits belong to it:

- A heartbeat that is stored late with an old stamp moves the begin of a loss nobody ended yet by up to the time it waited.
  A firing period goes on only when it began at the new begin plus the `for` or later.
  One that began earlier ends with that pass, and if the loss is older than the `for` by then the next one begins there.
  `stream.presence_expire` ends a silent connection within seconds, so that needs a hub whose expiry stood still for ten minutes.
- With more than 20 lost devices one outside the list has no row, so it is not shown as firing and keeps no period until it moves up; its violation then counts since it was lost.
- A silent device that is heard again before its connection is ended is told by no event; the pass once a minute finds it connected.

What the safety net logs: `agent_alert_connection_missed_total` names a device that is lost, back or gone in this pass of `alerts.evaluate` and was not so in the stored rows, 15 s or more after the event of that change.
The event path needs about a second for it: the commit after the stamp, 0.2 s between two passes and a pass it has to wait for; 15 s leave room for a slow one and prove nothing.
The count is a lower bound:

| The pass of `alerts.evaluate` finds | Logged |
|---|---|
| a device that is lost, back or gone and was not so in the stored rows, but for the two cases of a full list below | yes, 15 s or more after the event, also when it was stamped before the last evaluation |
| the same less than 15 s after the event | no, and never later: the pass stores it |
| a lost device that connected and was lost again since the last evaluation, or a connected one that was lost in between | no |
| a lost device that is new to a list that was full at the last evaluation | no: nobody knows whether it was lost before |
| a device that is back or gone and was lost outside a full list, with more than 20 lost devices | no: it had no row |
| a silent device whose connection has not ended yet, or that is heard again before | no, its end is the event |
| a change whose event is still on its way after 15 s, or was lost with a hub process that stopped | yes |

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
