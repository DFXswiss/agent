# GST-02 acceptance (guest sessions: user, directories, harness, tmux, systemd-run, control)

- Criterion: Unit tests: render, argv, environment exactly the allow-list, request validation, `sandbox_failed`/`agent_start_failed`
  - Evidence: `tests/platform/guest/sessions/test_harness.py` (structure, restart notice, tool examples against `contracts/mcp`), `test_driver.py` (exact argv of 05 §4.1, `--resume`, `--model`, prompt after `--`, 100 KiB limit, model-env allow-list), `test_sessions.py::test_environment_is_exactly_the_allow_list`, `test_inconsistent_requests_are_invalid`, `test_routes.py` (schema, conflicts,
    error bodies against `guest/error.response.json`), `test_existing_user_name_fails_the_sandbox_and_rolls_back`, `test_incomplete_image_fails_before_anything_is_created`, `test_tmux_failure_fails_the_start`, `test_unexpected_end_fails_the_session` (126 → `sandbox_failed`, early end → `agent_start_failed`, late end → `agent_exited`)
- Criterion: Token: 32 bytes, only SHA-256 stored
  - Evidence: `test_tokens_are_32_random_bytes_b64u`, `test_the_token_is_only_stored_as_hash` (journal database files and metadata file do not contain the token; the cache resolves its hash)
- Criterion: Linux integration in `guest-ci` with a fake binary
  - Evidence: `tests/platform/guest_linux/test_sessions_linux.py::test_session_with_the_fake_agent_runs_isolated_and_stops`: `POST /v1/sessions` over the real control socket, user (UID range, own group, `nologin`), base directory root 0711, `work`/`home`/`.claude` 0700 owned by the user, harness root 0444, unit active as the session UID/GID with `NoNewPrivs`, empty bounding set,
    allow-listed environment (names and values), the token on no command line of the VM, the request's limits (other than the defaults) and `TimeoutStopSec=10s` in systemd, tmux session; `stop` → unit gone, window closed, `stopping`/`stopped`, directories kept.
    `test_an_agent_that_exits_at_once_fails_the_start`, `test_a_launcher_failure_fails_the_sandbox`, `test_suspend_and_resume_start_the_same_session_again`
- Criterion: Linux integration with real Claude Code against the model double
  - Evidence: `test_real_claude_code_answers_through_the_session`: Claude Code 2.1.330 (pinned, checksum-verified) as TUI in tmux inside the unit and the Landlock launcher; the initial prompt from the command line is answered by the model double (`hello` scenario, state `ok`) without any interaction, so no dialog blocked the start; transcript below `CLAUDE_CONFIG_DIR`;
    in the recorded run the answer was in the pane 0.3 s after `credential_provisioned` returned (bound in the test: 90 s)
- Criterion: Two sessions are invisible to each other (UID, directories, `/proc`)
  - Evidence: `test_two_sessions_cannot_see_each_other`: different UIDs, 0700 trees; a probe in session A's sandbox sees neither B's directory nor B's file nor B's harness file (`ENOENT`) nor B's process (`/proc/<pid>` `ENOENT`, not listed), neither the launch files nor the tmux socket; `/srv/sessions` and the harness directory cannot even be listed
- Criterion: Gates
  - Evidence: `tools/wp/gates.sh GST-02` green: ruff, `mypy --strict`, macOS suite and `make platform-ci-linux` on the runner device (31 Linux tests), combined coverage 100 % lines and branches
