<!-- when: before you deploy to Cloudflare Pages or roll a deployment back -->
# Cloudflare Pages

- The platform deploys with the token your task owner released to this workgroup, only to a project on that owner's
  list.
  Never deploy with wrangler or a token of your own.
- Build in the work VM and copy the output to a plain directory below `/workspace`, as `wrangler pages deploy <dir>`
  would read it: that is `dir`.
- With Pages Functions compile them there first and name their directory in `functions`; it is one command and needs no
  token:

  ```sh
  npx wrangler@4 pages functions build functions --outfile <functions>/_worker.bundle \
    --output-config-path <functions>/functions-filepath-routing-config.json \
    --output-routes-path <functions>/_routes.json --build-output-directory <dir>
  ```

- The answer holds a smoke test of the real address and `previous_deployment_id`, the way back:
  `cloudflare.pages_rollback` lets production serve that deployment again.
- A failure of either type that says to check the project's deployments first (a lost answer, a runner that stopped
  meanwhile) is not retried: check them before you request it again, because the first request may have worked.
