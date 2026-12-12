"""The central model relay (rule E-62; ADR-538 sections 3 and 3a, step P3 part 2; 05-runner.md section 10.2a).

Runs only in a central executor (a device a verified central certificate names, `relay.tasks.executor_named`): the gateway of a session's guest on a platform device sends
its model requests here with the session grant it opened with its boot key; the relay injects the provider credential
of the hub's access order, streams the answer unchanged and reports what it observed to the hub. No provider
credential reaches a runner device or a VM.

- `wires` - the HTTP protocols between agent programs and providers (`anthropic-messages`; ADR-1027 adds
  `openai-responses` and `gemini`);
- `families` - the provider families (ADR-791) with their wire and the injection of each access kind;
- `grants` - the session grant: document, seal to the boot key, digest, store (04-crypto.md section 4.15c);
- `book` - the hub's list and what the relay serves now, shared with the HTTP threads;
- `resolver` - how the executor opens the credential of an order;
- `loop` - the executor's pass: end, issue and post grants, resolve, report;
- `server` - the HTTP side.
"""
