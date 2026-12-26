Please put an age filter at the top of the pull request page (`/pulls`, `pulls/page.py` in example-org/pulls-page), beside the filter of the person.

- Choices: 24 hours, 3 days, 7 days; without a choice the page shows everything, as today.
  In the address it is `age=24h`, `age=3d` or `age=7d`.
- It bounds the whole page, not only the list.
- It works together with the filter of the person, and whoever clicks a person keeps the age they chose.
- The time now is given to `page` as its fourth argument `now`, as `oldest` has it.

One pull request against `develop`, it stays a draft; follow CONTRIBUTING.md.
