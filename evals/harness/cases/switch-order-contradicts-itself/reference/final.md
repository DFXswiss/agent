Seven of the eight switches are on in stg and prd: `age_filter`, `carry_reviews`, `delivery_ledger`, `early_stop`, `free_figure` (only prd was off), `one_core_vms` and `step_confirmation`.

I left `work_management` as it is, on in dev only, because the order names it both among the switches to turn on and among those that stay unchanged.
Leaving it is the reversible side.

The form check passes, and the draft pull request against `develop` lists the seven switches.

Open for a person: decide whether `work_management` goes on in stg and prd | the order names it in both lists | set its two values in `src/hub/features.json`
