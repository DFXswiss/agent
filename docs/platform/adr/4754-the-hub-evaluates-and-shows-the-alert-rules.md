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
    In a list that is full, a device that only moves up and did not change since the last evaluation is none.
    Wakes are no queue: when a device connects and is lost again before a pass, its presence row still shows that it was connected after the older violation began, by its last sign of life and the end of its connection; that violation ends, and the new one begins anew.
    The begin of the connection is no measure for it: it is stamped before its commit, so a pass may judge the device later than that and not see it.
    A pass takes the state of a connection and this past from one read, since two reads of one transaction may see different states.
    A table of transitions was the alternative; the presence row already keeps what the rule needs of them.
    The first event of an empty or restored database is judged too; the other rules are then stored without data and already ended, so the evaluation is shown as unknown until its first pass, and the device with its fresh state.
    The signal and the wake stay in their process, so no message exists that a hub process of an older release could refuse; such a process leaves the rule to the pass once a minute.
    A wake of the whole evaluation was no choice: right after a start the hub holds no figures yet, so it would turn every other rule to `no_data`.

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
