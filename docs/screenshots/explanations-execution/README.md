# Screens of the execution area with the explanations behind the i symbol

Pictures of pull request 2820, in German: the task page (`task`, `task-company`, `analysis-task`) at head `a358def8108e2def900619612cb7df0b05df55b2`, every other page at `20ae7c4f3127b0e1e8ab2a03cca02df2b3a73401`, which differs only on the task page.
This branch is never merged.

- `<page>-<width>-<theme>-closed.png`: the page as it opens; phone 390 x 844, tablet 820 x 1180, desktop 1470 x 923, light and dark.
  A dialog or an opened menu is pictured as large as the window, a page in full.
- `<page>-<width>-<theme>-open.png`: the first symbol of the page opened.
- `<page>-<width>-light-open-<symbol>.png`: every further symbol of the page, on the phone and the desktop.
- `browser` and `wg-settings` have no symbol of this change: a text there was shortened or deleted.
- `task` and `analysis-task` show a task of a private organization, `task-company` a task with a company account.

The data comes from the in-memory world of the UI tests, no hub was running.
For every opened symbol the run pressed Escape and saw the text close while the page stayed, and no page was wider than its window.

## Second round

36 sheets, those of the approval keys and the deploy request at head `2ffe71170492e3c33aeefa4a8ac2d9895a007b39`, the others at `5e4775cf1a90d391cc603f27b241a99f2f97279c`, named `<page>-<width>.png`: phone 390 x 844, tablet 820 x 1180, desktop 1440 x 900.
Each sheet holds four pictures: light closed, light open, dark closed, dark open.
Where a page here and one of the first round show the same thing, the sheet is the newer state.

- `pull-list`: the list of a task's pull requests.
- `task-ci`: the tab "CI" of a task, closed only, because its one explanation was deleted.
- `capture`: the form "Capture task" with the symbol of the choice how the task is handled.
- `home`: the home page with the symbol of "Optimize processes"; the subscriptions there could not be loaded, because the in-memory world does not answer that read.
- `release-keys`, `release-keys-ready`, `release-keys-further`: the dialog of the approval keys of a release: no usable key, the sign-in passkey as key with the details for an operator opened, and a separate key in addition.
- `deploy-no-key`, `deploy`: a deploy request without a usable key, and with two keys; the keys are made in the browser for the picture.
- `deploy-all-keys`: the page of all approval keys, as large as the window, because its list draws only the rows in the window.
- `session-measured`, `session-none`: a session whose work VM has measured figures, and one without a measured work VM.

The pictures of the release card, the approval keys and the deploy request of the first round are removed: `develop` changed those pages since.

They are made as below with `node shots2.mjs all` in place of `shots.mjs`, then `node sheets.mjs <directory>` for the sheets.

## How they are made

`rig/` holds the files that made the pictures:

1. In `web/` of a checkout of the head: `npm ci`.
2. Copy `rig/` to a directory of its own and link the packages: `ln -s <checkout>/web/node_modules <directory>/node_modules`.
3. In `web/`: `WEB=<checkout>/web npx vite --config <directory>/vite.config.mjs`.
4. In the directory: `mkdir out && node shots.mjs`, or `node shots.mjs <page>,<page>` for some pages.

`prepared/` holds what follows once pull request 2818 is on `develop`:

- `after-2818.patch`: the last text (`glance.stage.note`, then `glance.pulls.all.note`) behind the symbol of its list page, its tests, the data file, and `explained` of 2818 in place of the own test helper `infoText`, which goes; made on 2818 at `f4e7de51` merged with 2820 at `de51d1d5` and `develop` at `8c37e726`; no test ran on it.
- `execution.json`: that data file as a whole, with 608 entries and none of them open.
