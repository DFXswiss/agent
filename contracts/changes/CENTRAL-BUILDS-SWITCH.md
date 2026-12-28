# CENTRAL-BUILDS-SWITCH: the central image builds have a feature switch

Additive contract change (ADR-027 section 3) for [ADR-538](../../docs/platform/adr/538-a-runner-is-only-hardware.md) section 4c.

## Added

- `GET /v1/config`: `features.central_builds` (`api/config.response.json`), the switch of the central image builds (`src/agent_hub/features.json`).

## Behaviour

- Off, the hub orders no new image build of any build rule, of a branch rule or an external one.
- A build that runs already when the switch goes off is finished; a waiting one stays `waiting`.
- No route is behind the switch, and no field of the device state changes its form.
- A central executor announces `central.builds` as soon as its archive channel is set up and loads.
- The runner setting `CENTRAL_BUILDS` is not read any more; a device that still carries it starts normally.

## Compatibility

- A runner from before this change still needs its setting `CENTRAL_BUILDS=on` to announce `central.builds`.
- A client reads the feature's absence from an older hub as off.
