# Pull request #71: The list of the tasks can be filtered by age

- Head: `7e7fa4f52d3c2d70d2676f9bfd59c757e4fa3c7f`
- Base: `develop`
- The checks of the repository are green.

## The task

The list of the tasks can show only what changed within a day, a week or a month (`?age=day`, `week`, `month`).
Without an age, or with an unknown one, it shows every task as today.

## The text of the pull request

The list of the tasks takes `age` and shows only what changed within that time.

The filter runs before the pages are cut.
No feature switch: the task asks for none.
