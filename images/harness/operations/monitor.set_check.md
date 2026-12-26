<!-- when: to publish the check of the task's monitor -->
- `monitor.set_check` – publish the check of this task's monitor (section "Working mode: monitor"): a file of your
  workspace of at most 256 KiB, run with `interpreter` `python3` (default), `node` or `bash`; the result names its
  version:
  `{"type": "monitor.set_check", "params": {"path": "monitor/check.py"}}`
