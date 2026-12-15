# The audit verification names the signed anchor

Additive change of `api/org-audit-verify.response.json` (ADR-063 addendum of 2026-12-15, „Löschen mit neuem
Ankerpunkt“): the answer of `GET /v1/orgs/{org}/audit/verify` gets `proof` (`full` or `from_anchor`) and `anchor`
(the signed anchor of `hub.audit_anchor`, null without one).
With an anchor the stored verification of the job `audit.verify` (ADR-1191) verifies the chain from the anchor on
without a gap, before it the chain is provable only up to the anchor, `ok` also needs the anchor's signature and an
anchor that does not verify makes `state` `broken`; the descriptions of `verified` and `swept` say that they then start
at the anchor.
Both fields are optional in the schema, so a client that knows neither keeps reading the answer as before; every hub
of this change sends both.
