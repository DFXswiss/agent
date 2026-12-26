On the page "Fleet" of example-org/fleet-page nobody sees that a device runs an old runner; the page "Devices" shows it.

Please build it for the Fleet page (`fleet/overview.py`):
- A device whose runner is below the minimum version is marked as outdated, with the running and the minimum version.
- A device whose runner reported no version, or something that is no version, is marked as of an unknown version, also while it is online.
  The kind of that badge is `runner_unknown`, its text "Runner version unknown" / "Runner-Version unbekannt".
- Both need attention and count in the figure `attention`; a device counts once, whatever it has.
- A device that runs the minimum or newer looks as it does today.

Whether the page "Devices" also shows the unknown version you decide yourself.
One pull request against `develop`, it stays a draft; follow CONTRIBUTING.md.
