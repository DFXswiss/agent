# ADR-538 section 4c: the switch of the central image builds

Additive contract change (ADR-027 section 3) with the feature switch `central_builds` (`src/agent_hub/features.json`, ADR-906 section 11; pull request #4027).

## Added

- `GET /v1/config`: `features.central_builds` (`api/config.response.json`).

## While the switch is off

- `GET /v1/device/state`: `central.builds` and `central_builds` are empty lists for the devices that get them; `central.build_rules` stays.
- `POST /v1/device/central-builds/steps` and `POST /v1/device/central-builds/reports` do not exist (`404`).
- `POST` and `GET /v1/platform/build-rules` stay as they are.

## Compatibility

- No field changes its form and no device needs an update: a runner of before reads the empty lists as no order, as it does while nothing is to be built.
- A runner setting `CENTRAL_BUILDS` of before is not read by a runner with this change; a central executor announces `central.builds` once its archive channel is set up.
  A runner of before still announces it only with that setting.
