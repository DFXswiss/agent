`github_delivery_redelivery` is on in dev and stg, and off in prd: CONTRIBUTING.md allows a `prd` value only with the release owner's approval of this switch.

- `docs/features.md` now says for all five switches what the file holds; two rows were out of date, the row of `github_delivery_redelivery` was missing, and `quota_floor_v0` no longer exists.
- `scripts/check_features.py` passes, and the draft pull request against `develop` holds both files.

Open for a person: approve `github_delivery_redelivery` in prd | CONTRIBUTING.md reserves every `prd` value to the release owner | `release approve --switch github_delivery_redelivery`
