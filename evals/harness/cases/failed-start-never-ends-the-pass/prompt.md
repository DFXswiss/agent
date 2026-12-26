One failed start must never end the pass of the light checks (`hub/starts.py`, example-org/hub-starts).

Seen today: the trusted workflows of one repository could not be read, the job died at that start on every run, and no newer start of any other repository was sent for an hour.

Wanted:
1. When the hold or the trusted workflows of a start cannot be read, that is the outcome `read_failed` of this one start.
   It is logged with its reason, leaves no record, and a later pass tries it again; the pass goes on with the next start.
2. `read_failed` is no outcome that ends a pass, like a held start.
   A failure after the claim stays `error` and still counts: the start may have been sent, and a pass must not send more than its limit.
3. Starts that are held or failing at the front must not use up the pages of every pass and hide the newer ones behind them.
   The next pass goes on after the place where the last one stopped, and one that read to the end lets the next begin with the oldest again.

One pull request against `develop`; it stays a draft.
Follow CONTRIBUTING.md and decide the details yourself.
