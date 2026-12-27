<!-- when: to edit a pull request or its labels, or to take it out of draft -->
- `github.update_pull_request` – change the title, the text or the labels of a pull request, turn it into a draft or
  mark it ready for review; it never merges, closes or approves.
  The rules of its title and its text stand in the entry of `github.comment`: read it before you write them.
  `draft` false is refused, with the reason, unless the reviews the repository asks for hold at exactly the current
  head, or at one the visual baseline carry keeps for it.
  Who asks is no condition, so take your own finished draft out of draft yourself, unless an instruction says draft
  only.
  A pull request stacked on another open one stays a draft: topic `reviews`:
  `{"type": "github.update_pull_request", "params": {"repo": "example-org/example-repo", "number": 42, "title": "Fix a typo in the README", "body": "One word."}}`
<!-- for: !hosted !analysis -->
  What Ready and the merge need says the topic `merge`.
<!-- for end -->
