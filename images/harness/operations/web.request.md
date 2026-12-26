<!-- when: to send a web request with an item of the agent vault -->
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
