-- 20261216185925_auto_merge_declared_classes: the hub keeps why a class a pull request declares does not hold (ADR-1276 correction)
-- requires: 20261216021500_auto_merge_class_reason
--
-- The owner's correction of 2026-12-16 (ADR-1276): the hub also merges a bug fix and a feature behind a switch that
-- stays off on staging and production, which the pull request declares and the hub checks itself
-- (`agent_hub.automerge.declared`). A head whose declared class does not hold waits `not_eligible`, and
-- `class_reason` keeps why: `class_declaration`, `class_unconfirmed`, `class_paths`, `bugfix_without_test`, `switch_on`
-- or `switch_unread` besides `unread`, `no_class` and `not_asked`. The check is replaced by the wider list; no row
-- changes. Additive: the previous hub code starts on this schema and writes only reasons the wider list holds.

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_class_reason;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_class_reason
  CHECK (class_reason IS NULL OR class_reason IN ('unread', 'no_class', 'not_asked', 'class_declaration',
    'class_unconfirmed', 'class_paths', 'bugfix_without_test', 'switch_on', 'switch_unread'));
