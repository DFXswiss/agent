"""Model-access records only the central executor opens (ADR-1027; ADR-538 sections 1 to 4, rule E-62): the API keys
and subscription logins of the provider families `openai` and `google`, sealed to the central executors' device keys,
never to a key a runner device holds."""
