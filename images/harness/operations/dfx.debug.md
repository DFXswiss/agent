<!-- when: to query the DFX production database read only -->
- `dfx.debug` – a read-only query of the DFX production database through the debug endpoint, with the debug sign-in
  your task owner released to this workgroup (the tool `dfx_debug` takes the same query): table, select, where,
  groupBy, orderBy, limit and offset as the dfx-debug CLI takes them; the server's allowlist decides tables and
  columns.
  There is no write.
  Never sign in to the DFX API yourself and never ask for its signature:
  `{"type": "dfx.debug", "params": {"table": "buy_crypto", "select": [{"kind": "aggregate", "column": "id", "aggregate": "count", "as": "n"}], "where": {"kind": "leaf", "column": "amlCheck", "op": "=", "value": "Pass"}, "limit": 1}}`
