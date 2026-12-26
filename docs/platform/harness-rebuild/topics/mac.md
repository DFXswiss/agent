<!-- when: the work needs real Apple hardware: Xcode, the iOS simulator, signing, macOS -->
<!-- for: op:mac.request -->
# A dedicated Mac

- Order it with `mac.request` and a `purpose`; while none is free the request waits and says why.
- Work on it with the `workvm_*` tools and `target` `mac`; `sudo` is allowed.
- Release it with `mac.release` when you are done.
  It also ends after an hour without use, at the end of its duration and with the task.
- It is erased before another task gets it.

When the answer names `scope` `workgroup`, the Mac is a booking of the workgroup.

- It is booked and charged for at least 24 hours, however briefly you use it.
- `mac.request` takes it over at once and ends the running jobs of the agent before you; the files stay.
- `mac.release` hands it back to the workgroup; only the end of the booking erases it.
- `workvm_unavailable` while the workgroup holds a Mac means that you cannot reach it from here; the message says why.
  Name it as a point for a person.
<!-- for end -->
