# The audit verification names the signed anchor

Additive change of `api/org-audit-verify.response.json` (ADR-063 addendum of 2026-12-15, „Löschen mit neuem
Ankerpunkt“): the answer of `GET /v1/orgs/{org}/audit/verify` gets `proof` (`full` or `from_anchor`) and `anchor`
(the signed anchor of `hub.audit_anchor`, null without one).
With an anchor the chain is proven without a gap from the anchor on and before it only as the anchor sealed it.
Both fields are optional in the schema, so a client that knows neither keeps reading the answer as before; every hub
of this change sends both.
