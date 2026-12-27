# The i symbol of a separate approval key

Pictures of pull request 3193, in German: a deploy request of a person without a usable approval key, before (`develop` at `e118845ce460f98d95fc98b187e48005137a2a49`) and after the change.
This branch is never merged.

- `deploy-no-key-<width>.png`: phone 390 x 844, tablet 820 x 1180, desktop 1440 x 900; each sheet holds light before, light after, dark before, dark after.
- `rig/measure.mjs` measures the button and the symbol and takes the pictures, `rig/compare.mjs` builds the sheets.
  Both run beside the files of `rig/` on the branch `web/explanations-behind-info-execution-shots`, which also says how to start them.

The data comes from the in-memory world of the UI tests, no hub was running.
