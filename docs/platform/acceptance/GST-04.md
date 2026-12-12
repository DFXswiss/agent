# GST-04 acceptance (model gateway and MCP skeleton)

- Criterion: Real model double (DBL-01), all three access kinds, streaming and JSON
  - Evidence: `tests/platform/guest/gateway/test_gateway.py::test_streaming_request_per_access_kind`, `test_json_request_per_access_kind` (`api_key`, `platform`/OpenRouter, `subscription`; the double checks the exact credential header and `oauth-2025-04-20`; usage incl. OpenRouter `cost`/`provider`, bytes, status, context window)
- Criterion: Error paths: wrong token, route, model, budget, upstream error, abort
  - Evidence: `test_only_the_session_token_is_accepted`, `test_stopped_session_is_refused`, `test_other_routes_are_refused_and_reported`, `test_model_outside_the_allow_list_is_refused`, `test_body_without_a_model_is_refused`, `test_missing_credential_is_reported`, `test_budget_is_enforced`, `test_upstream_errors_pass_through` (529 + retry-after, SSE error), `test_unreachable_upstream_is_502`,
    `test_tls_upstream_must_present_a_valid_certificate`, `test_upstream_closing_without_answer_is_502`, `test_an_answer_the_client_stops_reading_is_metered_and_charged_to_its_end`, `test_an_upstream_that_breaks_while_the_rest_is_read_still_records_usage`, `test_an_answer_keeps_its_model_request_slot_while_its_rest_is_read`, `test_a_late_answer_of_a_timed_out_handler_is_read_to_its_end`,
    `test_an_answer_read_on_after_its_session_stopped_is_still_recorded`, `test_an_api_key_answer_the_client_stops_reading_is_closed_unread`, `test_upstream_abort_breaks_the_client_stream`, `test_units.py::test_control_unreachable`
- Criterion: Header injection (ATK-39 as unit cases)
  - Evidence: `test_session_headers_cannot_reach_the_upstream`, `test_subscription_beta_is_appended_once`, `test_api_key_access_without_betas_sends_none`, `test_response_headers_are_filtered_and_joined`, `test_units.py::test_upstream_headers_per_kind`, `test_credential_rules_beyond_the_schema`, `test_provisioning_refusals` (reserved header, CRLF), other upstream paths (`..`, `//`,
    `/v1/models`) in `test_other_routes_are_refused_and_reported`
- Criterion: Provider outside the allow-list flagged, not blocked
  - Evidence: `test_provider_outside_the_allow_list_is_flagged_not_blocked`
- Criterion: Credentials only in memory, never in journal/logs
  - Evidence: `test_streaming_request_per_access_kind` (no secret in the guest journal or the double's journal), `test_credential_repr_hides_the_secret`, hand-off tests in `test_units.py`
- Criterion: MCP methods and errors
  - Evidence: `tests/platform/guest/mcp/test_mcp.py`: `initialize` (echo, contract-valid result, `-32602`), notifications `202`, `ping`, `-32601`, `-32700`/`-32600`, `401`, `405` for `GET`/`DELETE`, `tools/list` (dereferenced schema, `-32602`), unknown tool `-32602`, `isError` bodies valid against `mcp/tool-error.json`
- Criterion: Argument abuse (ATK-37 as unit cases)
  - Evidence: `test_argument_abuse_is_refused_before_forwarding` (boolean as integer, float, range, oversized string, extra field, wrong types, conditional `task_id`), `test_get_context_takes_no_arguments`, `test_unknown_tools_are_rpc_errors`
- Criterion: Forwarding as `platform.query`, pending timeout
  - Evidence: `test_get_context_is_forwarded_and_answered` (fake runner answers through `POST /v1/pending/{id}/answer`), `test_runner_errors_and_foreign_results`, `test_pending_call_times_out`, `test_forwarding_without_control_is_unavailable`
- Criterion: Gates
  - Evidence: `tools/wp/gates.sh GST-04` green: ruff, `mypy --strict`, 100 % lines and branches (macOS + Linux combined), standard library only (`test_guest_imports_only_the_standard_library`)
