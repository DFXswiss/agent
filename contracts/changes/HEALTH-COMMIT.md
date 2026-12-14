# HEALTH-COMMIT – `GET /v1/health` names the commit the hub runs

- `api/health.response.json`: new required field `commit`, the full SHA (40 lower-case hex) of the commit the running
  hub image was built from (`AGENT_HUB_COMMIT`, 03-api.md section 2), or `unknown` when the image names none or a
  malformed one.
  `version` stays the package version, the same on every environment and release, so only `commit`
  tells which commit an environment runs after its automatic release (ADR-758, `runbooks/platform-release.md` §0).
- Older hubs do not send it; no client of the platform validates a hub's health answer (the runner, the operator CLI
  and the test fixtures only read the status), so nothing else changes.
- Order: a hub from before `AGENT_HUB_COMMIT` refuses the setting and does not start, so an environment's image build
  sets it only once that environment's branch contains this change (`runbooks/platform-release.md` §0.1).
- The endpoint stays anonymous: the repository is public and the same commit is already in the anonymous
  `/build-manifest.json` of the web build, so the field reveals nothing that is not public.
