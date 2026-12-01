# E-43 – Claude Code in the browser

Evidence for [E-43](../../KONZEPT.md#e-43) and [ADR-105](../../adr/105-claude-code-view-as-task-default.md), as far as
both still hold after [E-46](../../KONZEPT.md#e-46).

## Pictures removed under E-46

Rule [E-46](../../KONZEPT.md#e-46) (2026-12-01) forbids screen, terminal and video recordings: the platform keeps text
and versioned text only. The screen pictures this evidence held – the browser and a local terminal side by side on a
desktop (idle, with text typed) and on a phone, the phone alone and the start of a session – were deleted with it.
They showed the recorded TUI, which the task tab "Claude Code" no longer shows: since E-46 it shows the task's text
protocol (prompts, outputs, tool calls with their results, hook decisions, file changes) in the Claude Code look with
the input docked at the bottom ([spec/06-web.md](../../spec/06-web.md) §5.2a). The comparison of the former
TUI picture with a local terminal no longer applies.

## What still holds of E-43

- The first input of a task stays as it is; from the main session's start on, the task page opens on "Claude Code"
  over the whole window with one slim bar; the chat is the second tab.
- One input only: Enter sends the same signed `prompt` as the chat, Shift+Enter starts a line, Esc interrupts; prompts
  stay signed prompts and nothing takes keystrokes for the session.
- Readable on a phone with the input at the bottom.

## Automated checks

The browser tests of the Claude Code view (desktop, Pixel 7, iPhone 15) check the text protocol from the task's events,
one docked input on the page, the keys above, a readable size and the input in view on a phone, no layout,
touch-target or accessibility problem and no runtime style. They replay no terminal recording.
