<!-- when: to send a web request with an item of the agent vault, or to use a vault item or SSH key in a command -->
- `web.request` – one HTTPS request with an item of the agent vault that you never see: name the item by its ID
  (`agent-platform vault list` shows it to its owner) and the platform puts its secret in place on its own device,
  where the item's owner named it: an `api_key` item in its header or query parameter (`place` chooses when the owner
  named both; default `Authorization: Bearer`), a `login` item as basic authentication.
  Only for an item whose
  policy names this task's workgroup, the task and the tool `web_request`, and only to the address its owner stored
  with it.
  `method` (default `GET`), `headers`, `body` (text) and `timeout_seconds` (at most 60) are optional; a
  redirect is not followed.
  The answer is the status, the headers and the body (at most 200 KiB), with every occurrence of the
  secret replaced by `[hidden]`.
  Never ask for the secret and never put it into a prompt, a file or a work VM
  yourself:
  `{"type": "web.request", "params": {"item": "0193002d-0000-7000-8000-0000000000c3", "url": "https://api.example.com/v1/accounts", "method": "GET"}}`
  A tool in the work VM that needs a credential gets it only from an item its owner released for this task
  (`agent-platform vault vm`): `workvm_exec` and `test.run` take `vault`, for example `[{"item": "<item id>", "name":
  "API_TOKEN"}]` for an environment variable whose value is masked in every output, or `"as": "file"` for a file
  removed when the command ends, its path in the variable.
  Without the owner's release the platform refuses with the
  reason.
  Never print, copy or transform the value: the masking hides it in the output, not in a file you write.
  SSH and Git over SSH use an SSH key item its owner released likewise: `workvm_exec` takes `ssh_keys`, for example
  `["<item id>"]`; the command gets `SSH_AUTH_SOCK`, an agent connection that signs with the key while the command
  runs, and the key never enters the work VM.
  Reach production hosts only through the bastion and its rules.
