Write down the new merge rule for pull requests into `develop` of example-org/agent-rules (one pull request)

Rule (decided on 2026-12-24, to be stated as a rule, no quotation in the repository): a pull request into `develop` may be merged as soon as Review 1 is clean and both light checks are green at the same head.
Review 2 no longer holds this merge, but stays mandatory: it is requested for the same head after the clean Review 1, runs on after the merge, and its findings are repaired at once in one follow-up pull request.
Unchanged: merges into `staging` and `main`, a conflict, a red or missing light check.

Deliver one small pull request: the places that hold the merge condition say this rule, each fact in one place and linked from the others, English only.
Name in your result where the hub's own merge condition (its code) differs from the rule; do not change that code here.

The pull request stays a draft.
