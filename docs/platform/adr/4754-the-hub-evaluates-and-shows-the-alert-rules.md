# ADR-4754: The hub evaluates and shows the platform's alert rules

Status: Accepted (2026-12-31), on the order to give the platform an operations view of its own on the monitoring it already has.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A job of the hub evaluates every alert rule at once when a device comes or goes and at least once a minute, stores the states and shows them to platform admins; it sends nothing, and a rule whose input the hub does not hold is shown without data, never as in order.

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
   `agent_hub.alerts.rules.RULES` names all 66 rules with severity, threshold and `for`.
   A test compares it with the two files, and another runs every case of the operator's rule tests for the evaluated rules through the hub's evaluation.
3. **The hub's rules read the text the hub already measures.**
   The job `storage.textfile` keeps its last text in the process, before it writes the file, so a full disk is still seen.
   The longest durations start again with each measurement: a second reader would take them from the first, so the text is measured once for both.
   Three counters have a second part, which the mirror process (ADR-4716) writes into a file beside the hub's; the hub reads it, and while that process runs the jobs and its file is missing or old, a rule about them has no data.
4. **A rule is evaluated by an equal input or not at all.**
   32 rules have one; 34 are `no_data` with their reason (`08-monitoring.md` §6.5).
   Two rules the hub could have judged by something close are among the 34: the capacity in a heartbeat counts the warm VMs of the pool as free, and the audit of a wipe names its first failure and never its end.
5. **No data is never in order.**
   An input that is missing, too old or without its past gives `no_data`.
   A row carries `stale_at`, two and a half intervals after its evaluation, and a reader shows it as unknown from then on.
   A pass that fails stores nothing, so its rows end by themselves.
6. **One row per rule and one per series that is not in order.**
   The states are written by the job alone and served as stored, in the stored order.
   A rule lists at most 20 series and says when there are more.
   A series that is in order again keeps its row outside the list.
   When a rule or a series stops firing, the trigger of `hub.row_history` keeps the period: the rule, the labels, its begin, the last evaluation it fired in and its end (E-66).
   No page shows these periods yet.
   The kept past values are working values, not a history, and end with their longest window.
7. **A frame after every evaluation.**
   `platform_alerts` names the times of the evaluation and whether the list changed.
   A frame only on a change would leave an open page unable to tell a quiet hour from a hub that stopped evaluating, or it would have to ask by an interval, which E-105 forbids.
   The page reads the list again on a change only.
8. **The device stands in the labels by its ID.**
   Its name is joined for the reader with the right; the frame, the audit and the rule texts name none.
9. **One process evaluates at a time**, held by an advisory lock of the transaction.
   A pass an event began that finds the lock taken follows 0.2 s later, because the other pass may have read before the event.
10. **An event begins an evaluation, sampled figures keep the interval** (E-105).
    The connection of a device is an event of the hub: its signal wakes the job in the same process, so no message between processes is needed and a hub process of an earlier release meets nothing it does not know.
    The end of a rule's `for` is known beforehand, so the evaluation before wakes the job for that moment.
    The other rules judge figures the hub samples once a minute; no event announces such a value, and the interval stays as an open deviation from E-105.
    Until the process has measured its figures once, an event waits for the first pass: judged without them, every rule about a figure would lose its state after each start.

## Consequences

- The page can differ from Grafana for a moment: the hub samples once a minute, Grafana's source every 15 s.
- After the deploy `agent-hub-database-growth` is `no_data` for a day, `agent-hub-mirror-process-gone` as well where no mirror process was seen yet, and each rule about a counter for one minute.
- A change of a rule in `deploy/monitoring/alerting/` needs the same change in the catalogue and its name in the texts of the page, or the test is red.
- A rule of a runner gets a state as soon as the hub is told its value; that needs a change of the runner's samples.
- Both tables are derived: no export carries them, and the job fills them again.
  The ended firing periods in `hub.row_history` are exported with it.

## Alternatives considered

- **Read the states from Grafana**: the hub would need an access to it, and the page would be blind exactly when that monitoring is.
- **Judge every runner rule by the closest figure**: the page would say "in order" for something the rule does not mean.
- **Send the alerts from the hub**: two senders for one alert, and alerts of devices in chats that do not get them today.
- **Evaluate in the request**: E-101 forbids it.
