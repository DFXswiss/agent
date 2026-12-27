<!-- when: to deploy a build to a Cloudflare Pages project -->
- `cloudflare.pages_deploy` – deploy a build in your work VM to a Cloudflare Pages project with the token your task
  owner released to this workgroup, only for a project on the owner's list.
  Build in the work VM, copy the output to a plain directory below `/workspace` (`dir`, as `wrangler pages deploy <dir>` reads it) and, with Pages Functions, compile them there with `npx wrangler@4 pages functions build functions
  --outfile <functions>/_worker.bundle --output-config-path <functions>/functions-filepath-routing-config.json
  --output-routes-path <functions>/_routes.json --build-output-directory <dir>` (no token needed); name the branch, the
  commit hash and its message.
  The device uploads, waits for Cloudflare and answers the deployment ID, its URL, the
  production deployment before it (`previous_deployment_id`, the way back) and a smoke test of the real address.
  A failure that says to check the project's deployments first (a lost answer, a runner that stopped meanwhile) is not
  retried: check them before you request it again.
  Never deploy with wrangler or a token of your own:
  `{"type": "cloudflare.pages_deploy", "params": {"project": "example-app-prd", "branch": "main", "commit_hash": "0123456789abcdef0123456789abcdef01234567", "commit_message": "Release 1.2.3.", "dir": "deploy/build", "functions": "deploy/functions"}}`
