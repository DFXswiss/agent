<!-- when: before a command or a test run needs a credential, an item of the agent vault or an SSH key -->
<!-- for: op:workvm.request -->
# Credentials in the work VM

- The work VM holds no platform credentials.
  Credentials you choose to use there are your own responsibility.
- A tool there that needs a credential gets it only from an item of the agent vault that its owner released for this
  task (`agent-platform vault vm`).
  Without the owner's release the platform refuses with the reason.
- `workvm_exec` and `test.run` take `vault`, for example `[{"item": "<item id>", "name": "API_TOKEN"}]` for an
  environment variable whose value is masked in every output.
  With `"as": "file"` it is a file, removed when the command ends, and the variable holds its path.
  Each item reaches only that job.
- SSH and Git over SSH use an SSH key item, released likewise: `workvm_exec` takes `ssh_keys`, for example
  `["<item id>"]`.
  The command gets `SSH_AUTH_SOCK`, an agent connection that signs with the key while the command runs; the key itself
  never enters the work VM.
  Reach production hosts only through the bastion and its rules.
<!-- for end -->
<!-- for: op:test.run !op:workvm.request -->
# Credentials in a test run

- A run that needs a credential gets it only from an item of the agent vault that its owner released for this task.
  Without the owner's release the platform refuses with the reason.
- `test.run` takes `vault`, for example `[{"item": "<item id>", "name": "API_TOKEN"}]` for an environment variable
  whose value is masked in every output.
  With `"as": "file"` it is a file, removed when the command ends, and the variable holds its path.
<!-- for end -->
<!-- for: op:workvm.request -->
- Never print, copy or transform the value: the masking hides it in the output, not in a file you write.
<!-- for end -->
<!-- for: op:test.run !op:workvm.request -->
- Never print, copy or transform the value: the masking hides it in the output, not in a file you write.
<!-- for end -->
