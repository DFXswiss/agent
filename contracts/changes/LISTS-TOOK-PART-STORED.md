# LISTS-TOOK-PART-STORED – the order and the number of the tasks that took part are stored

Change of the values, not of the form, of `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`, `GET /v1/me/pr-involvement` and its `POST` form with a page (`LISTS-TOOK-PART.md`, `LISTS-TOOK-PART-SORT.md`).

## Changed
- `total` of a single tag, or of several of which only one has tasks, is the stored number and never null, also above 1000, and the pages reach every task.
- Of several tags with tasks at most 1000 stored pairs of a task and a tag are merged; with more `total` is null, as before.
  A task of a link is such a pair now and no longer read apart.

## Hub
- One row per tag and task with the time it last took part, and one number per tag, both written by the triggers of the involvement rows and the links at the commit of a change (KONZEPT E-101, migration `20270102011538_pr_task_part`).
- Merging several tags while the hub answers is an open deviation from KONZEPT E-101 (part D): devices already name tags that are one pull request, but no order and number per pull request is stored from that yet.

## Compatibility
- No field, parameter or error changes.
