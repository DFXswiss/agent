# Contributing

- Everything a command wrote is untrusted: its names, its links and its amount.
- A path is checked by `runs/paths.py` alone; no second check of paths beside it.
- A refusal names a code of `docs/run-result.md`; nothing is left out silently.
- `docs/run-result.md` is the contract: a new field of the result is described there.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
