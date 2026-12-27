<!-- when: the work needs real Apple hardware: Xcode, the iOS simulator, signing or macOS itself -->
<!-- for: op:mac.request -->
# A dedicated Mac

- Order it with `mac.request` and a `purpose`; while none is free the request waits and its answer says why.
- Work on it with the `workvm_*` tools and `"target": "mac"`.
  Your workspace is mirrored to `/workspace` there; commands run as its administrator and may use `sudo`.
  Everything is allowed there.
- Release it with `mac.release` when you are done.
  It also ends after an hour without use, at the end of its duration and with the task.
- It is erased before another task gets it, so bring back what you need before you release it.

When the answer of `mac.request` names `scope` `workgroup`, the Mac is a booking of the workgroup and not yours:

- It is booked and charged to the organization for at least 24 hours, however briefly you use it.
- `mac.request` takes it over at once and ends the running jobs of the agent that had it.
  The files stay on it, yours as well for the next agent.
- `mac.release` hands it back to the workgroup; it neither ends the booking nor erases the Mac.
  Only the end of the booking does, at its end time or when a member ends it after the 24 hours.
- `mac.request` refused with `workvm_unavailable` while the workgroup holds a Mac names one of two reasons:
  - the booking still waits for the request that made it: ask again in a few minutes;
  - another device steers the Mac: ask again later, and name it as a point for a person if the refusal stays.
<!-- for end -->
