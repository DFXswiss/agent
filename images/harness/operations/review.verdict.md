<!-- when: to give your verdict on one head of a pull request -->
- `review.verdict` – give your verdict on exactly one head of a pull request; a new head needs a new verdict, unless
  the hub kept the review for it (topic `reviews`).
  Give none on a pull request stacked on another open one: topic `reviews`:
  `{"type": "review.verdict", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0", "outcome": "passed", "summary": "The change is correct and the tests pass.", "evidence": [{"kind": "test_run", "ref": "tr-0123456789ab"}]}}`
<!-- switch: pull_records -->
  A review run also gives its record in the optional parameter `record`, for example `"record": {"run": 1,
  "passes": 1, "models": ["claude-opus-5-5"], "findings": [{"class": "task_todo", "text":
  "An empty list has no test."}], "automerge_class": "bugfix"}` (topic `reviews`);
  each `task_todo` takes `text` (1-300 characters), none with `reopens`;
  run 1 is given by a session of the agent program that implemented the pull request;
  `automerge_class` only when the pull request's text declares an auto-merge class and the review
  confirms it at this head.
<!-- switch end -->
