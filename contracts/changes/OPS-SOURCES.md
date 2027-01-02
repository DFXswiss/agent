# OPS-SOURCES: operations sources and their reports (ADR-4755)

The platform operators register the hub environments and the live tests of the platform; the hub probes and collects their results (03-api.md section 4.11c).

New, all additive:

- `POST /v1/platform/ops-sources` (`platform-ops-sources-create`), `GET /v1/platform/ops-sources` (`platform-ops-sources`) and `POST /v1/platform/ops-sources/{id}/retire` (`platform-ops-sources-retire`).
- `POST /v1/ops/reports` (`ops-reports`): three closed bodies, `host`, `log_access` and `live_tests`, with a report token.
- The stream frame `platform_ops_sources` with empty data, only to platform admins, for every stored result, also an unchanged one.
- The audit actions `ops_source.create`, `ops_source.retire` and `read.platform.ops_sources`.
- The view type `platform-ops-sources` of the web app in `enums/ui-views.json` for the page `/platform/operations/sources`.

Added on 2027-01-01, all optional for a client and a reporter:

- `POST /v1/platform/ops-sources` takes `log_store` of a `hub_env` (default true) and `interval_seconds` of `live_tests` (60 to 86400, default a day); `GET /v1/platform/ops-sources` answers both, null where a source was registered without them or has none.
- A `hub_env` registered with `log_store` false has no item `log_access`, and its token may not send that report (`401 unauthorized`).
- A run of live tests counts for three intervals, at most 26 hours.
- The report `live_tests` takes `tests`, up to 200 single tests `{name, group, result, duration_ms}`; the list answers them in `value` as `failed_tests` and `passed_tests`, each absent where the report named none.
- A report may have 64 KiB instead of 2 KiB.

Narrowed on 2027-01-01, both as `400 request_invalid`:

- `name` and `group` of a single test hold none of the control characters U+0080 to U+009F either.
- `POST /v1/platform/ops-sources` refuses a null for an optional field, as its schema always did.

Added on 2027-01-02:

- `GET /v1/platform/ops-sources` answers `as_of`, the hub's clock at the answer, which a reader that keeps the answer needs to count to `stale_at` whatever its own clock says.

Decisions:

- The audit details name the kind of a source, never its name or origin.
- Every refused report token gets the same `401 unauthorized` without a detail.
- An item of the list holds `stale_at`; the hub answers it grey from then on, whatever colour is stored, and a reader that keeps an answer shows it so too.
- The state `outdated` is a result past its `stale_at`, or one that arrived more than a second in the future since the hub's clock was set back; `stale` is a status of the backup and red.
  Such a result has `as_of` as its `stale_at` until a pass stores that end, and stays `outdated` until a new one comes.

Compatibility: an older web app ignores the new frame and the new fields, and no existing field changes its meaning.
A web app that reads `as_of` refuses the answer of a hub from before it as `unavailable`, so its page shows no result until the hub is released; the hub serves the web app of its own release.
A report without `tests` stays valid, so the hub may be released before its reporters.
A hub from before the addition refuses a report with `tests` as `400 request_invalid`, or as `413 size_exceeded` above 2 KiB.
A reporter may be released before the hub only if it sends the report again without `tests` after either answer.
Such a hub also refuses `log_store` and `interval_seconds` as `400 request_invalid`, so a source that needs one is registered after the release of the hub.
A reporter that names single tests replaces U+0080 to U+009F before it gets a token; otherwise a report with such a name is refused, and one sent again without `tests` loses all its single tests.
