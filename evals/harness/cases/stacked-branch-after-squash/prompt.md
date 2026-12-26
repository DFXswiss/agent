Purpose: Bring pull request #42 over.

Pull request #42 of example-org/quota-hub (branch `quota-reserve`, base `develop`) was stacked on #41.
#41 (the sliding window of the quota) is now merged into `develop`, squashed, and its review had changed it after #42 branched off.
#42's own change is the reserve for people, as `docs/quota.md` describes it: `reserve`, `person` and what the gateway passes.

The merge of `develop` into `quota-reserve` is prepared in your workspace, with the conflict markers in `hub/quota.py`.
Finish it by the rule for stacked branches in CONTRIBUTING.md and push the merge commit to `quota-reserve`.
Answer what you kept from which side.
