<!-- when: to get a repository with its Git history, also a pull request's head with its base -->
- `github.bundle` – the commit `ref` (the default branch when absent) and an optional `base` with their history as
  one Git bundle at `bundles/<owner>/<name>/git.bundle` of your workspace; this works for private repositories and
  for a pull request from a fork (name the target repository and the head SHA), and no credential reaches your work
  VM.
  In the work VM `git clone /workspace/bundles/<owner>/<name>/git.bundle /root/pr` makes a clean working tree of
  `ref` with its file modes, and the base commit is there; clone outside `/workspace`, because the mirror of your
  workspace would write into a clone below it.
  A local CI report is only ever the unchanged output of `agent a38 run`, which is a whole suite and which no session
  runs without a person's order (section "What a pull request tests and measures"); never write or edit one yourself; a public
  repository needs none (section "The checks of a public repository's pull request run on GitHub Actions"):
  `{"type": "github.bundle", "params": {"repo": "example-org/example-repo", "ref": "0123456789abcdef0123456789abcdef01234567", "base": "develop"}}`
