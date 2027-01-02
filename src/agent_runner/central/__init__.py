"""The central executor (rule E-62, ADR-538 sections 1, 2 and 6; step P2 of section 7; 05-runner.md section 10.6b).

A central executor is a principal of the platform on a host the platform operates, never a runner device. It runs this
program, enrolled and certified like a platform device, and is a central executor while a root-signed central
certificate names it (`role`: the hub sends the certificate, the device checks it against its own verified platform
log; there is no setting of the role, ADR-820 section 3). Then it provides no VM for sessions and reports no VM
capacity, and takes the credential work the hub gives it: the device requests `credential.check` and `mailbox.check`,
the measurement of every subscription's quota and the renewal of further subscriptions. A subscription's login is none
of it: it runs in a work VM of a runner device (owner decision of 2027-01-02, ADR-538 section 2a). `renewals` is the
hand-over of pending renewals from the runner devices to it.

The code of this package is the central executor's, also where it reuses handlers of other areas of
`src/agent_runner`; on a runner device it only hands over what the hub says runs centrally.
"""
