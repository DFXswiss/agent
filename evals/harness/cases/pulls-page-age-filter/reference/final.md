The page `/pulls` has an age filter: `age=24h`, `age=3d` or `age=7d`.

- It bounds the list, its total, the figures per state and the row of each person, together with the filter of the person.
- Every link of the page keeps the chosen age, also the one back to all people.
- Another value is refused as `BadQuery("age")`, as an unknown person is.
- The lengths come from `pulls/ages.py`, so a pull request of exactly 24 hours counts here as in `/pulls/oldest`.
- `docs/addresses.md` and the tests cover it.

Decision: a person without a pull request within the age gets no row, as a person without an open one gets none today.

The pull request is a draft against `develop`.
