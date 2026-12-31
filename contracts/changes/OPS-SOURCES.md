# OPS-SOURCES: operations sources and their reports (ADR-4755)

The platform operators register the hub environments and the live tests of the platform; the hub probes and collects their results (03-api.md section 4.11c).

New, all additive:

- `POST /v1/platform/ops-sources` (`platform-ops-sources-create`), `GET /v1/platform/ops-sources` (`platform-ops-sources`) and `POST /v1/platform/ops-sources/{id}/retire` (`platform-ops-sources-retire`).
- `POST /v1/ops/reports` (`ops-reports`): three closed bodies, `host`, `log_access` and `live_tests`, with a report token.
- The stream frame `platform_ops_sources` with empty data, only to people with a platform role, for every stored result, also an unchanged one.
- The audit actions `ops_source.create`, `ops_source.retire` and `read.platform.ops_sources`.
- The view type `platform-ops-sources` of the web app in `enums/ui-views.json` for the page `/platform/operations/sources`.

Decisions:

- The audit details name the kind of a source, never its name or origin.
- Every refused report token gets the same `401 unauthorized` without a detail.
- An item of the list holds `stale_at`; the hub answers it grey from then on, whatever colour is stored, and a reader that keeps an answer shows it so too.
- The state `outdated` is a result past its `stale_at`; `stale` is a status of the backup and red.

Compatibility: an older web app ignores the new frame, and no existing answer changes.
