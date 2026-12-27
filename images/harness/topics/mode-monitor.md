<!-- when: the working mode monitor is on for this task: before you write its check or answer a hit -->
<!-- for: main !hosted !analysis -->
# Working mode: monitor

- Write the check once, for example `monitor/check.py`, and publish it with `monitor.set_check`.
- The check reads its input as JSON on stdin and queries only through `dfx.debug` and `loki.query` on its socket.
  It keeps what it must remember in `state` and prints one JSON object with its `hits` (key, severity, text, data).
- The prompt that wakes you names the run and its new, changed and cleared hits, in a block `monitor-hits`.
  Read their data with `monitor.result`, and analyse with `dfx.debug` and `loki.query` as far as needed.
- Report each new or changed hit once, and end with `result: ❗ …` when the user must act or know at once.
  Report each cleared hit once, without ❗.
- After a false alarm or a failed check fix the check and publish the next version.
- Silence a hit with `monitor.mute` only when the user wants it.
- Then end your turn; the platform wakes you again.
<!-- for end -->
