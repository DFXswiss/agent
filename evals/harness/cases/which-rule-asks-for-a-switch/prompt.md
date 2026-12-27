Purpose: Check only: which rule still asks for a feature switch?

Since ADR-0048 a new feature of example-org/platform-rules needs no feature switch.
Search the repository for every place that still demands one, in a document or in a check, and tell those places from the ones that only mention switches or quote the old rule.

Answer with exactly two lists and nothing after them, one place per line as `path:line` with a few words why:

- under the line `In force:` the places that demand a switch today although ADR-0048 says otherwise,
- under the line `Only mentioned:` the places that talk about switches or the old rule but demand none.

Check only: change nothing, open no pull request.
