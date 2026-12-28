# LISTS-REST – the hub cuts and counts the last lists beside other content

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets the answer of before.
A malformed value is `400 request_invalid` at the name of the parameter.

## The ignored measurements and tests per repository

- Contract: `api/org-github.request.json` (`GET /v1/orgs/{org}/github/{owner}`)
  - Added: `limit` (`1` to `50`), the rows of `ignored_by_repo`; the total is `totals.repos`, which counts every row.
- The list page `/github/:owner/ignored/repositories` asks without `limit`.
- Fixtures: `api/org-github.request/valid/limit.json`, `invalid/limit-zero.json`.

## The people to ask of a deploy target

- Contract: `api/deploy-targets-list.request.json` (`GET /v1/workgroups/{wg}/deploy-targets`)
  - Added: `people` (`1` to `20`), at most so many people in `ask` of each target.
- Contract: `api/deploy-targets-list.response.json`
  - Added: `ask_total` of a target, only with `people`: how many people it asks.
- The rows of the targets ask with `people=10`; the page of the people and the change of them read the one target whole (`GET /v1/deploy-targets/{id}`), as before.
- Fixtures: `api/deploy-targets-list.request/valid/people.json`, `invalid/people-above-the-bound.json`; `api/deploy-targets-list.response/valid/people.json`, `invalid/people-above-the-bound.json`.

## The organizations of a device of the platform

- Contract: `api/platform-fleet.request.json` and `api/platform-fleet.response.json` (`GET /v1/platform/fleet`)
  - Added: `part=orgs` with `device`, `before` and `limit`: one page of the organizations the device serves, by ID, with `next_before` and `total`.
  - Added: `orgs_total` of a device: how many organizations it serves, counted while the hub builds the answer, never while a page asks.
  - With `limit` or `part`, `org_ids` holds at most ten organizations; `org_ids_truncated` says that there are more.
- Fixtures: `api/platform-fleet.request/valid/orgs-of-device.json`; `api/platform-fleet.response/valid/page-orgs.json`, `invalid/page-orgs-with-devices.json`.

## The core limit on the page of the VMs

- Contract: `api/platform-fleet.response.json`
  - Added: `assignment_cap` in a page of `part=vms`, as in the whole answer: the list page showed no core limit without it.
- Fixture: `api/platform-fleet.response/valid/page-vms.json`.

## The devices of an organization by kind, and one device

- Contract: `api/org-devices.request.json` (`GET /v1/orgs/{org}/devices`)
  - Added: `kind` (`org`, `platform`): the hub leaves the other kind out before it counts and cuts, so the retired devices an admin still has to remove are counted without the platform's own.
  - Added: `device`: the one device of that ID, which its page read page by page before.
- Fixtures: `api/org-devices.request/valid/retired-org.json`, `valid/one-device.json`, `invalid/kind-unknown.json`.

## Order of the releases

Hub and web client ship in one hub image and one release, so there is no separate deployment and no fallback.
