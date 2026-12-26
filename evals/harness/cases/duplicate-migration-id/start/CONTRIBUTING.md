# Contributing

## Migrations

- Each store has its own series: `stores/hub.py` and `stores/runner.py`.
  An ID is a UTC time of 14 digits and a name, and its time is used once over both series.
- `stores/released.json` lists the migrations a release has shipped.
  Databases have applied them and check their bytes: never change, rename or remove one.
- Another migration of a branch may get a new ID.
  It then still runs after everything it requires and before everything that requires it.
- Refer to a migration by its full ID, never by its time alone, and update every reference to an ID that changes.
- `python3 scripts/check_migrations.py` checks the series; it runs in every pull request.
