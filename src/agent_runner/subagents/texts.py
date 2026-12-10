"""The visible texts of a failed `subagent.instruct` or `subagent.stop` that a local child (`turns`,
`target_checks`) and a child the hub placed on another device (`remote`, ADR-631 section 7) share. One module that
imports nothing, so `remote` reuses them without importing `turns`, which imports `remote`; `turns` and
`target_checks` keep their names (`turns.NOT_CHILD`, `turns.ENDED`, `turns.REFUSED`, `target_checks.NOT_CHILD`).
"""

from __future__ import annotations

NOT_CHILD = "The session is no running subagent of this session."
ENDED = "The subagent ended before it received the instruction."
REFUSED = "The computer of the subagent refused the instruction."
