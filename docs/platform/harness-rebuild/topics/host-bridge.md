<!-- when: before you act on the task owner's own laptop or in the owner's own Chrome -->
<!-- for: op:host.exec -->
# The task owner's laptop

`host.exec`, `host.file`, `host.applescript` and `host.browser.*` act in the owner's account on the owner's laptop.

- Use them only for what needs that laptop or the owner's own sign-ins.
  Never use them for model access or SSH to company hosts; those have their own way.
- The owner may have to confirm each operation, and may deny it.
- `host_offline` means that the laptop sleeps or its bridge is off: go on with other work, or pass `wait_seconds`.
- An operation runs at most once.
  After `timeout` or `hub_unreachable`, check its effect before you request it again.
- `no_browser` means that the owner has not opened Chrome's developer connection; name it as a point for a person.
<!-- for end -->
