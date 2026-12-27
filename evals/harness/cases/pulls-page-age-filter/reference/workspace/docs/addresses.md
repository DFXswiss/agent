# Addresses

## `/pulls`

- `person=<id>`: only the pull requests this person is responsible for.
  An ID that is no member is refused (`BadQuery`, `person`).
- `age=24h|3d|7d`: only the pull requests opened within this time, in the list, its total, the figures and the row of each person.
  Another value is refused (`BadQuery`, `age`); every link of the page keeps the chosen age.

## `/pulls/oldest`

- `age=24h|3d|7d`: the pull requests opened within this time.
