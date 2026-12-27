# Screens of the account area with the explanations behind the i symbol

Pictures of pull request 2821, in German: 308 files, 134 of them with an opened symbol.
They show head `324e73b96941e4ddee7f18c1e1a7c98f13289c64`.
`invite`, `invite-org`, `github-token`, `telegram`, `skills`, `new-task-company` and `new-organization` were taken at that head.
The others were taken at `c60241f2cdc4844784a981ceb61b20e7e4cdf869`, taken once more at the head and compared: they are the same except for the age of the made-up login on `org-kas`.
This branch is never merged.

- `<page>-<width>-<theme>-closed.png`: the page as it opens; phone 390 x 844, tablet 820 x 1180, desktop 1470 x 923, light and dark.
  A page is pictured in full, a form in the vault and the dialog of a new organization as large as the window.
- `<page>-<width>-<theme>-open.png`: the first symbol of the page opened.
- `<page>-<width>-light-open-<symbol>.png`: every further symbol of the page, on the phone and the desktop.
- `login`, `login-no-prf`, `recover` and `model-access` have no symbol of this change: a text there was shortened or deleted.
- `invite`, `invite-org` and `telegram` have no symbol of this change either: the sentence on who sees the name or reaches the orchestrator is visible.
- `new-task-private` shows a private organization, `new-task-company` a task with a company account chosen.
- `human-check` shows the step alone, with a drawn picture in place of a real check.

The data comes from the in-memory worlds of the UI tests, no hub was running.
Every name, address and login is made up, no recovery code was typed, and no stored value is revealed.
The account code comes from test keys and is replaced by `TEST-TEST-TEST`, the sign-in code is `TEST-0000`.
For every opened symbol the run pressed Escape and saw the text close while the page stayed, and no page was wider than its window.

`rig/` holds the files that made the pictures:

1. In `web/` of a checkout of the head: `npm ci`.
2. Copy `rig/` to a directory of its own and link the packages: `ln -s <checkout>/web/node_modules <directory>/node_modules`.
3. In `web/`: `WEB=<checkout>/web npx vite --config <directory>/vite.config.mjs`.
4. In the directory: `mkdir out && node shots.mjs`, or `node shots.mjs <page>,<page>` for some pages.

`prepared/account.json` is an earlier state and no longer needed: the pull request itself holds the data file now, `web/tests/core/explanations/account.json`.
It is the data file of this area for the guard of pull request 2818, with 444 entries and none of them open.
It was computed with the scanner and the judgement of 2818 at `d1d55166` on a merge of 2818, 2820 at `20ae7c4f` and 2821.
The later change of 2820 to the task page was put in by hand for it.
It holds no entry for `identities.task.private` and `identities.task.company`: the task page shows both until 2820 is merged.
If 2821 is merged before 2820, both need the entry `open`, and `open` is 2 until then.
