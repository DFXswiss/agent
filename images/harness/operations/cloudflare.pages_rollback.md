<!-- when: to let a Cloudflare Pages project serve an earlier deployment again -->
- `cloudflare.pages_rollback` – let production of a project serve an earlier deployment again, for example the
  `previous_deployment_id` of a deployment whose smoke test failed.
  A failure of this type or of `cloudflare.pages_deploy` that says to check the
  project's deployments first (a lost answer, a runner that stopped meanwhile) is not retried: check them before you
  request it again:
  `{"type": "cloudflare.pages_rollback", "params": {"project": "example-app-prd", "deployment_id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"}}`
