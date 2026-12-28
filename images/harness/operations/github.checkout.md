<!-- when: to download the files of a repository into the workspace -->
- `github.checkout` – download the files of a repository into `repos/<owner>/<name>` of your workspace, without `.git`;
  work that needs real Git takes `github.bundle` instead.
  Execute bits are kept, and `github.commit` takes the mode each file has in the workspace: change one with `chmod` in
  your work VM and bring the file back with `workvm_sync` direction `from_vm`:
  `{"type": "github.checkout", "params": {"repo": "example-org/example-repo", "ref": "main"}}`
