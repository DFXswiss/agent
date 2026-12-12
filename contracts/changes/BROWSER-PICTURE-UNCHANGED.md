# A browser action keeps its picture only when the page changed

Additive change of one enum value (task 01a2699c, hub database size; ADR-085 addendum of 2026-12-12).

- `events/objects.json` `body_browser_action`: `image_omitted` takes the new value `"unchanged"` next to `"too_large"`
  and `"unavailable"`. The runner writes it, with `image: null`, for a call that only looks at the page
  (`browser_snapshot`, `browser_wait`, `browser_evaluate`, `browser_hover`, `browser_screenshot`, `browser_dialog`,
  `browser_tabs {action: list}`) whose JPEG equals the last picture the record of the same browser kept. Every action
  that can change the page keeps its picture as before. The last kept picture still shows the page of the action
  (13-work-vm.md section 13.5).

Readers: the web viewer (`web/src/core/browser/shape.ts`) and `agent_platform.browser` accept the value and label the
row "unchanged"; the viewer's large picture is the newest recorded one, as before. An older reader refuses such an
entry (the web shows it as unreadable, `agent_platform` skips it) until it is updated.

Roll-out: hub and web first, then the runners.
