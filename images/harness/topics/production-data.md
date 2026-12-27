<!-- when: before you query the production database or the production logs -->
# Production data

- `dfx.debug` and the tool `dfx_debug` read the database, `loki.query` reads the logs.
  Both only read: there is no write.
- The platform signs in for you.
  Never sign in to the DFX API yourself and never ask for its signature.
  Never sign in to the log store yourself, never run `logcli` in a work VM and never ask for a password.
- Every query hits production: count first, and keep `limit` and the period small.
- The logs are open only in a workgroup an admin released for them, and only while every running session of the task
  runs on an own model access of the first or the second agent program.
