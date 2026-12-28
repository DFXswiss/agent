# ADR-1821 section 7 – contract changes (the App gives the GitHub approval of a release)

ADR-027 section 3 (additive).
Decision: [ADR-1821](../../docs/platform/adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 7, amendment of 2026-12-28.

- `github.release_review`: the request keeps its form; the central executor writes the review with the platform's GitHub App `dfx-agent` in place of the person's own account, so the final response names no `login` any more.
- `review_not_connected` now says that the executor cannot open the App's record or that the App is not installed on the repository, `review_no_access` and `review_refused` that GitHub refused the App.
- `audit/pr.release_approval.json`: new event `reviewed` (the App gave the review in the name of the person, who is the actor), and the optional fields `fingerprint` (the approval key, with `approved` and `ordered`) and `written_by` (`app` or `person`, with `ordered`, and with `reviewed` when the request wrote; without it an earlier review of the App stands for the approval).

Rollout: the hub counts the App's review for the release from its own version on; until the central executor runs this release it still writes with the person's account, whose review counts as before.
No migration, and no older client breaks: the browser seals the same request.
