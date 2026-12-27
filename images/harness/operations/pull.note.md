<!-- when: to write what you found about a pull request, your own task's or another one's -->
- `pull.note` – write what you found about a pull request, your own task's or another one's, on its page of the platform.
  `class` is `merge_blocker` (the target branch would be worse after the merge), `task_todo` (its task is not finished),
  `hint` or `measurement` (a measured figure); `text` says what is wrong, where and with which evidence, at most 4000
  characters and never file contents, a patch or a diff.
  `head_sha` names the commit you checked (without it: the head the platform keeps).
  The task responsible for the pull request gets the note as a message of the platform, and the result's `told` says
  whether there is such another task that is not closed; members of the organization read it on the pull request's page.
  A task and a member of another workgroup see its class, head and author task, but not its text.
  A note informs and holds no merge: only a merge blocker of a review record does.
  Write one note per finding, and read `pull.note_list` first so you do not repeat one.
  `not_found` means that the platform keeps no such pull request; there a comment with `github.comment` stays possible:
  `{"type": "pull.note", "params": {"repo": "example-org/example-repo", "number": 42, "class": "merge_blocker", "text": "Nine hub tests fail on this head: the migration drops a column the reader still selects.", "head_sha": "0123456789abcdef0123456789abcdef01234567"}}`
