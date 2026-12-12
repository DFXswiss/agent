# One audit row per platform read

Description only, no change of a schema: `audit/event.append_batch.json` names `platform.read` among the kinds the
hub's audit job summarises (ADR-063 section 4, addendum of 2026-12-12). A stored `platform.read` event gets no
`event.append` row of its own any more; the read it records keeps its row `read.session.<tool>`, and the event is
counted in the `event.append_batch` row of its session and scope. Rows written before stay as they are.
