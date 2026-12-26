# Contributing

- A state looks and reads the same on every page: one function builds its badge, every page uses it.
- Every text stands in `fleet/texts.py` in English and German; no page holds a text of its own.
- What a device reports is untrusted: a value in another form is shown as unknown, never as it came.
- `docs/pages.md` says what each page shows.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
