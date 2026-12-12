# E-43 – Claude Code in the browser, side by side with the local terminal

Evidence for [E-43](../../KONZEPT.md#e-43) and [ADR-105](../../adr/105-claude-code-view-as-task-default.md).

## Pictures removed (E-46)

The side-by-side screenshots of the terminal and of the browser that this evidence held, and the recorded terminal
bytes they were made from, are deleted: [E-46](../../KONZEPT.md#e-46) forbids screen, terminal and video recordings
and requires existing ones to be deleted. Since E-46 the "Claude Code" tab shows the session's text protocol instead of
a terminal recording.

## Automated checks

`web/e2e/devices/claude-code.spec.ts` (desktop, Pixel 7, iPhone 15) asserts: the task's text protocol in the app's
page frame (header and navigation visible, since 2026-12-12, pull request #1014) in Claude Code's look with one input
docked at the bottom of the window, opened at its newest line and following new lines, staying put after the person
scrolled up with "Jump to the latest item" to return, "Load more" keeping the visible lines; full screen on request and
back with the button or Esc; no terminal screen and no recording (E-46), no layout, touch-target or accessibility
problem, no runtime style; Enter sends a signed prompt, Shift+Enter starts a line, Esc interrupts.
