-- 20261214171500_pr_watch_text_lines: the codes of the lines of a pull request text's sections
-- requires: 20261214113029_pr_watch_text
--
-- Owner decision of 2026-12-14 on pull request 1184 (CONTRIBUTING.md "Pull request text", ADR-702 second amendment of
-- 2026-12-14): each section of a pull request text answers every line of the pull request template. The comment gate
-- names a broken line with four new codes (`text_rules.CODES`, `watch.TEXT_CODES`), which a device reports for a
-- linked pull request like the others. The check of `hub.pr_link_watch.text_codes` takes them; every code it allowed
-- before stays allowed, so the previous hub code runs on this schema unchanged.

ALTER TABLE hub.pr_link_watch
  DROP CONSTRAINT pr_link_watch_text_codes_check,
  ADD CONSTRAINT pr_link_watch_text_codes_check CHECK (text_codes <@ ARRAY['details_unclosed', 'summary_missing',
    'summary_labels', 'summary_too_long', 'section_unknown', 'section_repeated', 'section_too_long', 'section_missing',
    'section_line_missing', 'section_line_repeated', 'section_line_empty', 'section_line_none_reason',
    'docs_only_impact', 'title_prefix', 'review_mixed', 'review_unmarked', 'local_ci_report_invalid']::text[]);
