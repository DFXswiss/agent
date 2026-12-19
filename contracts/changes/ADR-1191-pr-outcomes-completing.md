# A completing report closes its share of tasks, the hub's job the rest – contract changes

[ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md) section 4 (accept and return), violation V9 of `docs/platform/hub-call-inventory.md`; ADR-027 section 3 (additive: every message that was valid stays valid).

## Device API

Producer of the answer: the hub; consumer: the runner.

- `api/device-pr-outcomes-post.response.json`, item:
  - `task.waiting` takes `completing` too: every step of the rule holds for the task, its outcomes are stored, and the hub's job `contexts.pulls_done` closes it (within about a minute) because the request closed only its share of the page's tasks (`agent_hub.tasks.completion.CLOSE_IN_REQUEST`, the first by task ID).
    The device's next report of the task answers `closed`.
  - A runner of this change and every older runner treat it as every other `open` answer: they keep `task_state` `open` with its `waiting` word and report the task again next round, at no cost of GitHub.
  - Fixture: `valid/completing.json`.
