# GST-01 acceptance (guest skeleton: two processes, control socket, journal, schema validator)

- Criterion: Tests against real unix sockets and a real HTTP server in tmp
  - Evidence: `tests/platform/guest/test_control.py` (control socket, api.sock, in-process and `python3 -m agent_guest.control` subprocess), `test_apisock.py`, `test_server.py` (`127.0.0.1`, port 0)
- Criterion: macOS and Linux
  - Evidence: `make platform-ci` on macOS; the same suite (2659 tests) in the Ubuntu 24.04 `guest-ci` VM (kernel 6.8) as an unprivileged user and as root
- Criterion: Token constant-time, wrong → 401
  - Evidence: `test_wrong_or_missing_token`, `test_two_authorization_headers`, `test_token_file_is_read_per_request` (SHA-256 digests + `hmac.compare_digest`)
- Criterion: Journal long poll, ack, prune with fake clock
  - Evidence: `test_journal.py` (`test_long_poll_*`, `test_ack_and_prune`, `test_unacknowledged_records_are_kept`), `test_control.py::test_journal_long_poll`, `test_prune_loop`
- Criterion: Concurrency, API process writes only through api.sock
  - Evidence: `test_concurrent_appends_through_api_sock` (16 threads × 25 appends, gapless 1..400), `test_api_process_modules_never_load_the_journal`
- Criterion: Validator against all contract fixtures and own edge cases
  - Evidence: `test_schema.py`: every schema of `contracts/` loads under the keyword whitelist; all 1757 fixtures classified correctly; booleans never integers, `4.0` not integer, ECMA `$`, `$ref` local/relative/siblings, pointers
- Criterion: No import outside the standard library
  - Evidence: `test_server.py::test_guest_imports_only_the_standard_library`
- Criterion: Gates
  - Evidence: `tools/wp/gates.sh GST-01` green: ruff, `mypy --strict`, 100 % lines and branches (macOS + Linux combined)
