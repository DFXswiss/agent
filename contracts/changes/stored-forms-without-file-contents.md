# Stored operations carry no file contents

Owner decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git".
The hub stores no
copy of code or of a file's content in any form, also not sealed.
Events a runner writes leave the device for the hub's
tables, so they carry the operation's metadata only (03-api.md section 10 "Stored forms"); the session still gets the
whole result with its answer from the device that ran the operation.
Events written before stay as they are (E-66), so
every changed body still accepts the old form.

- `ops/objects.json`: new `stored_digest`, `stored_command`, `stored_params_host_exec`, `stored_params_host_file`,
  `stored_params_test_run`, `stored_params_workvm_request`, `stored_params_web_request`, `stored_actions_job`, `stored_result_github_get_pull_request`,
  `stored_result_github_get_job_logs`, `stored_result_host_exec`, `stored_result_host_file`,
  `stored_result_web_request`, `stored_result_test_run` and `stored_result` (the stored forms or, for every other type
  and for older events, `result`).
  The guest's contracts (`result`, `params_*`) are unchanged.
- `events/objects.json`: `body_operation_result` takes `stored_result`; `body_operation_params` takes the stored form
  or the whole parameters for `host.exec`, `host.file`, `test.run`, `workvm.request` and `web.request`; `body_test_run.tail` and
  `body_workvm_run.output` are optional (only in events written before 2026-12-12), and `command` holds the
  `stored_command` (the command's program name only: its first word, at most 64 characters, only when it is a
  plain word; `""` in a run event, left out of the parameters otherwise); both run bodies take the optional
  `command_bytes`, `command_sha256` and `command_lines` of the whole command (absent in events written before).
- `api/device-host-request.request.json`: optional `params`, the whole parameters sealed by the session's device (kind
  `host.params`), sent with the first ask of an attempt; the hub holds it only in memory.
- `api/me-host-poll.request.json`: optional `relay: true`; `api/me-host-poll.response.json`: the request carries
  `params`.

Roll-out: update the hub first, then every runner of an organization at once, then the owner's agent tool.

- An older runner checks only the shape of an `operation.result` (`results.outcome_of`), so it keeps a newer runner's
  stored form as the original of a duplicate and answers the duplicate with it unmarked: until every runner of the
  organization is updated, a duplicate that an older runner answers for an original of an updated runner may lack its
  output, content, body, patches or excerpts without a marker.
  The same holds for a `test.run` handed to another
  device (ADR-631 section 8): an older runner whose run an updated target ran answers its session with the target's
  stored result, without `tail` and without a marker.
  The marking of ADR-111 addendum point 4 (`contentfree.answer`)
  holds only on updated runners.
  Updating all runners of an organization in one step keeps that window to the minutes
  of the update; an older runner is not changed for it.
- A runner before this change sends no `params` with a host request: the hub refuses it (`upstream_error`, nothing
  ran).
  A laptop bridge before this change polls without `relay`: the hub hands it no request and ends a waiting one
  `outdated` (nothing ran), so an older bridge never runs the stored form of a command.
- An older web client or agent tool shows a `test.run` or `workvm.run` event without `tail` or `output` as
  unreadable; the current ones show it without output.
