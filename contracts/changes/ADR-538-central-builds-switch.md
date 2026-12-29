# ADR-538 section 4c: the switch of the central image builds

Additive contract change (ADR-027 section 3) with the feature switch `central_builds` (`src/agent_hub/features.json`, ADR-906 section 11; pull requests #4027 and #4141).

## Added

- `GET /v1/config`: `features.central_builds` (`api/config.response.json`).

## While the switch is off

- The hub orders no new image build: it reads no branch head, makes no build for one and starts no waiting build.
- A build that runs already is finished:
  - `GET /v1/device/state`: `central.builds` and `central_builds` name the running builds as while the switch is on, and a waiting build in neither position; `central.build_rules` stays.
  - `POST /v1/device/central-builds/steps` and `POST /v1/device/central-builds/reports` take the reports as while the switch is on; no route is behind the switch.
- `POST` and `GET /v1/platform/build-rules` stay as they are.

## Compatibility

- No field changes its form and no device needs an update: with the switch off and nothing running both lists are empty, which a runner of before reads as no order.
- Release order: the hub first, then the runners.
  A runner with this change announces `central.builds` by its archive channel alone, also to a hub without the switch, and such a hub then orders builds.
- A runner setting `CENTRAL_BUILDS` of before is not read by a runner with this change; a central executor announces `central.builds` once its archive channel is set up.
  A runner of before still announces it only with that setting.
