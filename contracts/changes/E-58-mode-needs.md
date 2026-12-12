# E-58 (working modes) – contract changes

Rule E-58 of the concept (`docs/platform/KONZEPT.md#e-58`): a business figure, state or rule is computed once, by the
hub, and served on a route; the web client and the agent tool show it.
This note covers which working modes a mode
needs (amendment of [ADR-098](../../docs/platform/adr/098-working-modes.md) of 2026-12-04).
Hub, web client and agent
tool of this repository change in the same release.

## Changed

- Contract: `modes/mode.json`
  - Change: new `$defs/listed`: every field of `$defs/mode` and the required `needs_all` (mode names, at most 64): every mode the entry needs, directly or through another, each once in dependency order (depth first, the direct needs in their order, each mode after the modes it needs: switching them on in this order and then the entry meets every need).
    `$defs/mode`, the schema of the data files, is unchanged: they never carry `needs_all`.
- Contract: `api/modes-list.response.json`
  - Change: `modes` items are `modes/mode.json#/$defs/listed` (before: `$defs/mode`), so every listed entry carries `needs_all`.

The web client no longer derives the needed modes from `needs.modes` of the catalogue; it names the modes of
`needs_all` that are not chosen.
`agent-platform modes list` prints `needs_all` (before: `needs.modes`) and the
prerequisites after `needs:`.

## Fixtures

- `api/modes-list.response/valid/test.json` carries `needs_all: []`.
- `api/modes-list.response/valid/needs-all.json` (new): three modes with a need through another mode.
  It is the one
  shared fixture of hub, web and tool: the hub test produces it from its catalogue
  (`tests/platform/hub/modes/test_routes.py`), the web renders it (`web/tests/ui/modes.test.tsx`) and the agent tool
  prints it (`tests/platform/tool/test_modes.py`).
- `api/modes-list.response/invalid/missing-needs-all.json` (new): the old form, an entry without `needs_all`, is
  refused.
