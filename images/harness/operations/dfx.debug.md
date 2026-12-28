<!-- when: to query the DFX production database read only -->
- `dfx.debug` – query the DFX production database (topic `production-data`), with the debug sign-in your task owner
  released to this workgroup.
  The tool `dfx_debug` takes the same query and describes its tables, operators and columns; the server's allowlist
  decides which of them you may read:
  `{"type": "dfx.debug", "params": {"table": "buy_crypto", "select": [{"kind": "aggregate", "column": "id", "aggregate": "count", "as": "n"}], "where": {"kind": "leaf", "column": "amlCheck", "op": "=", "value": "Pass"}, "limit": 1}}`
