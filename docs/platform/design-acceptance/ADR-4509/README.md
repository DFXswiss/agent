# Design acceptance of ADR-4509: the macOS menu bar app

The pictures of the overview and the three pages of the app; the decision is [ADR-4509](../../adr/4509-native-macos-menu-bar-app.md).
A record of its time: they show the app as pull request #4509 built it at `4226a89f44c48e31124bb831fc92675b1d024967`, with the dates below the chart centred as in the commit that brought the pictures, and are not kept up to date afterwards.
The page "Tasks" is newer: pull request #4637 rendered it at `dc192258c39aa2602cb82b7006ccbd1583f12096`.

**How they were made.**
The views of the app were rendered on a Mac with macOS 27.3.1, in English and at two pixels per point.
The overview is 360 points wide, each page 1040 points.

**What is real and what is invented.**
Everything is the demo data of the app: the tasks, the shares, the tokens and the counts are invented and say nothing about the platform.
The rows of the tasks are pale because an invented task has no link to open.

| Picture | English |
| --- | --- |
| Overview below the menu bar | [overview](01-overview.png) |
| My subscriptions, the whole page | [subscriptions](02-subscriptions.png) |
| Tasks | [tasks](03-tasks.png) |
| Settings | [settings](04-settings.png) |
