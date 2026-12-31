# ADR-1027 – the result of a model that runs on DFX access only

Change of what `GET /v1/orgs/{org}/models` says, with one optional field (task 01a2cdfd, ADR-1027 amendment of 2026-12-31, pull request #4899).

- `model-catalog.example.json`: the platform list names a further model, `deepseek/deepseek-v4.1-flash-1214`, with its limits and list prices.
  The default of the platform access is unchanged.
- `api/org-models.response.json`: while the switch `multi_agent` is on, the result of a model of the provider family `openrouter` (`state`, `until`, `selectable`, `available`) is judged by DFX access alone.
  The caller's access preference and fallback settings no longer make it `not_preferred` or `dfx_setting`: a new task that names the model is pinned to DFX access, so naming it is the caller's choice of that access.
  The model's access `platform` is unchanged: it still carries `not_preferred` or `dfx_setting`.
  So `available` of such a model can be true while none of its access entries is available.
- Added, optional: `unpinned` of such a model, an object with `state`, `until` and `selectable`.
  It is the result for a task without a pinned combination, which is never pinned later and walks its owner's settings, judged with the preference and the fallback settings as the access entries are.
  A client shows it in place of the model's own result for such a task; an older client ignores it.
  It is absent for every other model and while the switch is off.
- `POST /v1/tasks`: a request that names only such a model is pinned to `claude-code` / `openrouter` / `platform` whatever access kind its default has; before, it was `400 request_invalid` at `/model_id` under a default of another access kind.
- While the switch is off every answer is as before.
