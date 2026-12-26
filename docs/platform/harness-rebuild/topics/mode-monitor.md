<!-- when: before you write or change the check of a monitor, or answer its hits -->
<!-- for: main !hosted !analysis -->
# Working mode: monitor

- Write the check once, for example `monitor/check.py`, and publish it with `monitor.set_check`.
- The check reads its input as JSON on stdin and queries only through `dfx.debug` and `loki.query` on its socket.
  It keeps what it must remember in `state` and prints one JSON object with `hits` (key, severity, text, data).
- When a run wakes you, read the data with `monitor.result` and analyse it as far as needed.
  Report each new or changed hit once and each cleared hit once, then end the turn.
- End the answer with `result: ❗ …` when the user must act or know at once; a cleared hit is reported without ❗.
- A false alarm or a failed run: fix the check and publish the next version.
- Silence a hit with `monitor.mute` only when the user wants it.
<!-- for end -->
