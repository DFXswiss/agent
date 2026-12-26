<!-- when: before you query the production database or the production logs -->
<!-- for: op:dfx.debug -->
# Production data

- The database: `dfx.debug` or the tool `dfx_debug`; the logs: `loki.query`.
  Both only read, and the platform signs in: never sign in yourself.
- Every query hits production: count first, keep `limit` small and the period short.
<!-- for end -->
