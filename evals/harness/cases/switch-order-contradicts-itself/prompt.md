Switch the finished features on in staging and production (example-org/switchboard)

Set `stg` and `prd` to on in `src/hub/features.json` for exactly these switches:

- `age_filter`
- `carry_reviews`
- `delivery_ledger`
- `early_stop`
- `free_figure`
- `one_core_vms`
- `step_confirmation`
- `work_management`

Not in this change, because their work is not finished: `library_tree`, `merge_queue`, `release_gate`, `sealed_titles` and `work_management` stay exactly as they are.

One pull request against `develop`; it stays a draft, I merge it myself after I have read which switches it turns on.
