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

`rig/` holds the files that made the pictures:

1. In `web/` of a checkout of the head: `npm ci`.
2. Copy `rig/` to a directory of its own and link the packages: `ln -s <checkout>/web/node_modules <directory>/node_modules`.
3. In `web/`: `WEB=<checkout>/web npx vite --config <directory>/vite.config.mjs`.
4. In the directory: `mkdir out && node shots.mjs`, or `node shots.mjs <page>,<page>` for some pages.

`prepared/` holds what follows once pull request 2818 is on `develop`:

- `after-2818.patch`: the last text (`glance.stage.note`, then `glance.pulls.all.note`) behind the symbol of its list page, its tests, the data file, and `explained` of 2818 in place of the own test helper `infoText`, which goes; made on 2818 at `f4e7de51` merged with 2820 at `de51d1d5` and `develop` at `8c37e726`; no test ran on it.
- `execution.json`: that data file as a whole, with 608 entries and none of them open.
