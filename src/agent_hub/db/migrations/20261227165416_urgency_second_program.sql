-- 20261227165416_urgency_second_program: the figure and the holds by urgency carry the quota of the second agent program as a variant of its own (ADR-1148 section 1)
-- requires: 20261214121724_urgency_hold
-- requires: 20261215092422_urgency_figure
--
-- One rule holds and releases the main sessions of both agent programs by the free subscription quota a session can
-- draw on (`agent_hub.urgency.rule.VARIANTS`): `general` and `fable` for a session of the first program, `openai` for
-- a session of the second one. The job `urgency.sweep` keeps one figure per organization and variant, so
-- `hub.urgency_figure` gets one more row per organization, and `hub.urgency_hold` names the same variant.
--
-- The hub does not delete (E-66): no row changes, only the two checks become wider. The previous hub code writes only
-- `general` and `fable` and reads the figure by its variant, so it runs on this schema unchanged.

ALTER TABLE hub.urgency_figure DROP CONSTRAINT urgency_figure_variant_check;
ALTER TABLE hub.urgency_figure ADD CONSTRAINT urgency_figure_variant_check
  CHECK (variant IN ('general', 'fable', 'openai'));
ALTER TABLE hub.urgency_hold DROP CONSTRAINT urgency_hold_variant_check;
ALTER TABLE hub.urgency_hold ADD CONSTRAINT urgency_hold_variant_check
  CHECK (variant IN ('general', 'fable', 'openai'));
