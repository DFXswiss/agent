EN:
First review with Review session 01a27476-3fa3-7a69-99dc-a9f86364b961
Ready after 1 review passes.
The change does what it says.

DE:
Erster Review mit Review session 01a27476-3fa3-7a69-99dc-a9f86364b961
Bereit nach 1 Review-Durchläufen.
Die Änderung tut, was sie sagt.

<details>
<summary>Details</summary>

Head: `4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0`
Runs: `conformity-a` with `logic-a`. Two reviews are required.

Lane `conformity-a`:
Provider: agent
Model: mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm
Model number: 01a27476-3fa3-7a69-99dc-a9f86364b961
Result: pass
Prompt:
```text
Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files. Review the complete diff for logical correctness.
```

Lane `logic-a`:
Provider: agent
Model: Review session 01a27476-3fa3-7a69-99dc-a9f86364b961
Model number: 01a27476-3fa3-7a69-99dc-a9f86364b961
Result: pass
Prompt:
```text
Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files. Review the complete diff for logical correctness.
```

Final result: `passes` 1, `defects` 0.
Set aside: none

<!-- A38-REVIEW:v1 -->
```json
{"schema":"a38-review/v2","head":"4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0","passes":1,"defects":0,"set_aside":"none","lanes":[{"id":"conformity-a","result":"pass","status":"complete","provider":"agent","model":"mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm","model_number":"01a27476-3fa3-7a69-99dc-a9f86364b961","prompt":"Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files. Review the complete diff for logical correctness."},{"id":"logic-a","result":"pass","status":"complete","provider":"agent","model":"Review session 01a27476-3fa3-7a69-99dc-a9f86364b961","model_number":"01a27476-3fa3-7a69-99dc-a9f86364b961","prompt":"Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files. Review the complete diff for logical correctness."}]}
```
<!-- /A38-REVIEW:v1 -->

</details>
