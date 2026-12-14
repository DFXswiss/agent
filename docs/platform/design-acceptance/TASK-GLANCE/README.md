# Design acceptance of TASK-GLANCE: the task at a glance

The pictures of the head of the task page with the task at a glance
([contracts/changes/TASK-GLANCE.md](../../../../contracts/changes/TASK-GLANCE.md); the specification is
[06-web.md sections 12.3a and 12.3c](../../spec/06-web.md#123a-visual-design-dfx-work)), before and after.
A record of its time: the pictures show the web client as pull request #1175 built it and are not kept up to date
afterwards.
They were made again after the fixes of its Review 2: a pull request's identity is the line of its row on the tab
"Pull requests" (`owner/name#n` and the title), and a stage not reached says when the hub last checked it.
The "after" pictures were made once more with pull request #1245 (the Review 2 findings of the merged #1175).
The figures show no model any more, since its one place is the head of the conversation.
A card shows the state, conflict state and author of its pull request only while the tab "Pull requests" does not list it; for one the tab lists, the tab is their one place.
The pull requests of the pictures are linked to their tasks in the hub's tables only, not on the tab, so their cards show these facts.
More than ten pull requests lead to their full list through "Show all {n}" (pictures 08 and 09).
The "before" pictures are unchanged.

**How they were made.**
With Playwright (Chromium) in a work VM, against the hub test server of the web client's end-to-end suite (a real hub
with a real PostgreSQL, every feature switched on, the device double of `scripts/hub_test_director.py`), with the app
shell, for a freshly onboarded person "Sam Example" in their private organization.
Each task was started on the person's device and reported as working by the device double; the pull requests and their
stages are the rows the pull reader and the job `glance.stages` would write, seeded with the director route
`POST /tasks/<id>/glance` (`scripts/hub_test_glance.py`): the repository `dfxswiss/agent`, author `glance-e2e`, neutral
titles.
The tasks have neutral titles too, for example "Show the build time in the footer".
The question of picture 07 is a `human.question` operation of the task's session.
"Before" is the page as it is on `develop`, without a glance: the browser's read of `GET /v1/tasks/{task}/glance` was
answered with a failure, so the page keeps the head and the tab "Details" of before (the same page a hub without the
switch `task_glance` gives).
"After" is the same task with the hub's answer.
The device's colour scheme was set to light or dark, so the page follows it.
Desktop: 1280 CSS px wide.
Phone: 390 CSS px wide (the width only; the phone layout of the page and the shell's bottom bar follow from it).
Each picture is the whole page from its top, in one viewport as tall as the page (so the phone's bottom bar stands at
the bottom), on the tab "Details" that the plain link of a task opens.

**File names.**
`<number>-<screen>-<light|dark>-<desktop|phone>.png`, where the screen ends with `before` or `after`.

- Pictures: `01-no-pull-before`, `01-no-pull-after`
  - Screen: a working task without a pull request
  - What it shows: where the task belongs, title and starter, the state "Working" with its figures, "Pull requests –
    none yet"
- Pictures: `02-one-open-pull-before`, `02-one-open-pull-after`
  - Screen: a task with one open pull request
  - What it shows: Review 1 passed on its head, Review 2 not yet, CI running, a conflict
- Pictures: `03-several-pulls-before`, `03-several-pulls-after`
  - Screen: a task with three pull requests
  - What it shows: a draft, one ready to merge (CI passed, both reviews, no conflict) and a closed one
- Pictures: `04-merged-on-develop-before`, `04-merged-on-develop-after`
  - Screen: a merged pull request contained in `develop` only
  - What it shows: the stepper `develop` contained, `staging` not yet with the open release pull request, `main` not
    yet without one, each stage not reached with the time of its last check
- Pictures: `05-on-staging-before`, `05-on-staging-after`
  - Screen: a merged pull request contained in `staging`
  - What it shows: `develop` and `staging` contained (with the release), `main` not yet
- Pictures: `06-on-production-before`, `06-on-production-after`
  - Screen: a merged pull request contained in `main`
  - What it shows: all three stages contained
- Pictures: `07-waiting-question-before`, `07-waiting-question-after`
  - Screen: a task whose agent asks its owner a question
  - What it shows: the question as the most prominent part, right below the title, with the answer field; the state
    "Waiting"
- Pictures: `08-many-pulls-after`
  - Screen: a task with twelve open pull requests
  - What it shows: the newest ten and the link "Show all 12"
- Pictures: `09-all-pulls-after`
  - Screen: the full list `/o/:org/t/:task/pulls` of the same task
  - What it shows: the way back, the search, the order and all twelve cards

The badge "1" at "Home" in every picture is the waiting question of picture 07, a task of the same person.

## The head before and after: merged on develop

| | Before | After |
|---|---|---|
| Desktop, light | ![Before, light, desktop](04-merged-on-develop-before-light-desktop.png) | ![After, light, desktop](04-merged-on-develop-after-light-desktop.png) |
| Phone, dark | ![Before, dark, phone](04-merged-on-develop-before-dark-phone.png) | ![After, dark, phone](04-merged-on-develop-after-dark-phone.png) |

## The waiting question

| | Light | Dark |
|---|---|---|
| Desktop | ![Question, light, desktop](07-waiting-question-after-light-desktop.png) | ![Question, dark, desktop](07-waiting-question-after-dark-desktop.png) |
| Phone | ![Question, light, phone](07-waiting-question-after-light-phone.png) | ![Question, dark, phone](07-waiting-question-after-dark-phone.png) |
