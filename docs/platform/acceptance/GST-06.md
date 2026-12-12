# GST-06 acceptance (prompt delivery in the TUI, idle, suspend/resume, interrupt/stop)

- Criterion: Fake tmux: chunking
  - Evidence: `tests/platform/guest/test_delivery.py::test_a_short_prompt_is_typed_in_chunks_and_accepted` (clear ×3, 40-character `send-keys -l` chunks 40 ms apart, 300 ms, `Enter`), `test_literal_chunks_split_and_escape_a_trailing_semicolon`, `test_a_semicolon_at_a_chunk_end_arrives_literally`, `test_typed_or_pasted`
- Criterion: Fake tmux: paste path
  - Evidence: `test_a_long_multi_line_prompt_is_pasted`, `test_a_prompt_with_a_mode_or_completion_character_is_pasted`, `test_tmux_pane_types_captures_and_pastes_through_the_root_socket` (`load-buffer -b p-<id> -` from stdin, `paste-buffer -p -d`), `test_tmux_pane_paste_failures_raise`
- Criterion: Fake tmux: verification, retries, `delivery_failed`
  - Evidence: `test_verification_by_the_pane_retries_enter`, `test_a_paste_that_stays_as_placeholder_is_refused_after_three_retries` (4 × `Enter`, input cleared, registration withdrawn, `prompt_refused delivery_failed`), `test_a_typed_prompt_that_stays_in_the_input_is_refused`, `test_an_input_box_that_disappears_is_not_verified`, `test_a_tmux_failure_refuses_the_prompt`,
    `test_control_characters_are_refused_without_touching_the_pane`, `test_lone_surrogates_are_not_deliverable`, `test_a_prompt_that_looks_like_a_command_is_refused`, `test_a_prompt_the_hook_never_accepts_is_refused`, `test_a_refusal_never_overrides_an_acceptance`
- Criterion: Order, waiting for idle, readiness
  - Evidence: `test_prompts_are_delivered_in_order_once`, `test_a_prompt_waits_while_the_session_works`, `test_a_session_that_does_not_become_ready_refuses_after_the_limit`, `test_an_ended_session_refuses`, `test_a_session_suspended_between_check_and_lock_is_waited_for_again`
- Criterion: TUI ready (`prompt_delivering`) from the pane
  - Evidence: `test_the_tui_coming_up_moves_the_session_to_prompt_delivering`, `test_no_transition_when_the_prompt_was_taken_first`, `test_an_initial_prompt_on_the_command_line_holds_the_transition_back`, `test_a_slow_tui_is_watched_until_the_session_ends`, `test_the_deferred_initial_prompt_is_delivered_when_the_tui_is_up`, `test_the_prompts_module_watches_every_start`
- Criterion: Control actions
  - Evidence: `tests/platform/guest/test_control_actions.py`: interrupt (`Escape`, `working` → `idle`, 2 s gap, 409 outside running states and without a pane), suspend (unit stopped, window closed, `suspended`, only from `idle`, re-check under the pane lock), end_turn (CHECKPOINT-CAUSE:
    `working` → `idle` without a key when the conversation ends with a final answer, was quiet for a minute and the pane shows an input box and no running turn; 409 otherwise); stop remains GST-02's (`tests/platform/guest/sessions/`)
- Criterion: State transitions in the journal
  - Evidence: journal bodies of every test above (`prompt_accepted`, `prompt_refused`, `prompt_delivering`, `idle`, `suspended`); `test_the_stop_hook_ends_the_turn` validates them against `contracts/guest/journal/`
- Criterion: Stop hook → `idle`, subagent hook for RUN-11
  - Evidence: `test_the_stop_hook_ends_the_turn`, `test_stop_failure_ends_the_turn_too`, `test_an_unreadable_stop_body_still_ends_the_turn`, `test_turn_ended_*`, `test_a_subagent_stop_runs_the_completion_hooks`, `test_main_sessions_run_no_completion_hooks`, `test_invalid_subagent_stop_registrations_are_refused`
- Criterion: Linux integration (real tmux, TUI dummy): short and long multi-line prompts arrive exactly
  - Evidence: `tests/platform/guest_linux/delivery/test_delivery_linux.py::test_prompts_arrive_exactly` (short with Unicode and `;`, semicolons at chunk ends, 1.4k-character single line, 61-line paste with tab, mode character), `test_two_prompts_in_a_row_arrive_in_order`, `test_leftover_input_is_cleared_before_typing`, `test_interrupt_is_one_escape`,
    `test_end_turn_ends_a_turn_that_waits_for_input_in_the_pane` and `test_end_turn_leaves_a_turn_the_pane_shows_running` (CHECKPOINT-CAUSE: the dummy shows Claude Code's running-turn line while a turn runs;
    `test_real_claude_code_takes_the_prompt_after_an_interrupt` checks that line in the real TUI), `test_the_ready_watcher_sees_the_input_box`, `test_a_command_like_prompt_never_reaches_the_pane`, `test_a_pane_that_is_gone_refuses_the_prompt`
- Criterion: Optional real run with Claude Code against the model double
  - Evidence: `test_real_claude_code_takes_typed_and_pasted_prompts` (guest-ci VM, Claude Code 2.1.330 in a real session unit): started without initial prompt, `prompt_delivering` 0.32 s after the start, typed prompt and 31-line pasted prompt answered by the double;
    both texts Claude Code took (transcript) match their registered hashes through `PromptRegistry.check` (stand-in for the hook), nothing refused
- Criterion: E2E-13, E2E-35
  - Evidence: specs do not exist yet on the integration branch (only `e2e-00-smoke`); they fall away for this package
- Criterion: Gates
  - Evidence: `tools/wp/gates.sh GST-06` incl. `make platform-ci-linux` on the runner device: ruff, `mypy --strict`, 100 % lines and branches (macOS + Linux combined)
