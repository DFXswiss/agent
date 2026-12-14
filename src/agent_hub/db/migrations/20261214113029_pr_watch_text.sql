-- 20261214113029_pr_watch_text: the hub keeps whether a linked pull request's text keeps its repository's rule
-- requires: 20261212151132_pr_watch_bound
--
-- Owner decision of 2026-12-14 (CONTRIBUTING.md "Pull request text", ADR-702 as amended; 03-api.md section 6.1
-- `POST /v1/device/pr-watch`, `agent_hub.contexts.watch` "Pull request text"). Two columns of `hub.pr_link_watch`:
--
-- `text_codes`: the codes of the rules the pull request's title and text break under the binding rule of its
-- repository, as the watching device last judged them (`watch.TEXT_CODES`, the comment gate's `text_rules.CODES`);
-- empty when they keep the rule. `text_at`: the hub's time of the report that judged them; both null while no report
-- judged them.
--
-- Neither column is watched by the row history of the table (20261210092540_row_history): a judgement follows from the
-- pull request's text, which GitHub keeps. The previous hub code writes the same rows without the two columns, so it
-- runs on this schema unchanged.

ALTER TABLE hub.pr_link_watch
  ADD COLUMN text_codes text[] NULL CHECK (text_codes <@ ARRAY['details_unclosed', 'summary_missing', 'summary_labels',
    'summary_too_long', 'section_unknown', 'section_repeated', 'section_too_long', 'section_missing',
    'docs_only_impact', 'title_prefix', 'review_mixed', 'review_unmarked', 'local_ci_report_invalid']::text[]),
  ADD COLUMN text_at timestamptz NULL,
  ADD CONSTRAINT pr_link_watch_text_both CHECK ((text_codes IS NULL) = (text_at IS NULL));
