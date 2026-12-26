<!-- when: to read an issue, or the text and comments of a pull request -->
- `github.get_issue` – read an issue, or the text and comments of a pull request, with one page of its comments,
  oldest first (`comments_page`, `comments_per_page` and `body_offset` optional; a `note` asks for a smaller
  `comments_per_page` when comments of the page were left out; with `comments_per_page` 1 a long comment goes on with
  `comment_offset`, the `comment_next_offset` of the answer):
  `{"type": "github.get_issue", "params": {"repo": "example-org/example-repo", "number": 17}}`
