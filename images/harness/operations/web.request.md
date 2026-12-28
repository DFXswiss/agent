<!-- when: to send a web request with an item of the agent vault -->
- `web.request` – one HTTPS request with an item of the agent vault, whose secret you never see.
  The item's owner releases it for this workgroup, the task and the tool `web_request`, and stores the only address it
  goes to; name it by its ID, which `agent-platform vault list` shows to its owner.
  Never ask for the secret and never put it into a prompt, a file or a work VM yourself.
  The platform puts the secret where the item's owner named it: the header or the query parameter of an `api_key` item
  (`place` chooses when the owner named both), basic authentication for a `login` item.
  A redirect is not followed, and the answer holds at most 200 KiB of the body,
  with `[hidden]` wherever the secret stood:
  `{"type": "web.request", "params": {"item": "0193002d-0000-7000-8000-0000000000c3", "url": "https://api.example.com/v1/accounts", "method": "GET"}}`
