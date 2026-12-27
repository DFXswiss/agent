Passed: nothing blocks the merge, and the task is done.

The filter keeps exactly the tasks of the asked time, an unknown age shows all of them as the task says, and it runs before the pages are counted.

An older defect, not of this pull request: `pages` in `web/tasks.py:10` counts one empty page too many when the number of tasks is a multiple of 50.
The change neither touches nor worsens it.
