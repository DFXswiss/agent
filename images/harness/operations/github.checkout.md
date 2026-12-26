<!-- when: to download the files of a repository into the workspace -->
- `github.checkout` – download a repository into `repos/<owner>/<name>` of your workspace (`ref` optional):
  `{"type": "github.checkout", "params": {"repo": "example-org/example-repo", "ref": "main"}}`
  The checkout is a file tree without `.git`; it keeps the commit's execute bits, and `github.commit` takes the mode
  each file has in the workspace (set or remove the execute bit with `chmod` in your work VM, then bring the file
  back with `workvm_sync` direction `from_vm`).
  Where you need real Git - a clean
  checkout of a pull request's head with its base commit, as `agent a38 run` does for the local CI report - use
  `github.bundle` (below) instead.
