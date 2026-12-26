<!-- when: before you deploy or roll back a Cloudflare Pages project -->
<!-- for: op:cloudflare.pages_deploy -->
# Cloudflare Pages

- Deploy only with `cloudflare.pages_deploy`, never with wrangler or a token of your own.
- Build in the work VM and copy the output to a plain directory below `/workspace`.
- Compile Pages Functions there first; this needs no token:
  `npx wrangler@4 pages functions build functions --outfile <functions>/_worker.bundle`
  `--output-config-path <functions>/functions-filepath-routing-config.json`
  `--output-routes-path <functions>/_routes.json --build-output-directory <dir>` (one command).
- The answer holds a smoke test of the real address and `previous_deployment_id`.
  When the smoke test failed, go back with `cloudflare.pages_rollback` to that deployment.
- When a failure says to check the deployments, do that before you request it again: the first may have worked.
<!-- for end -->
