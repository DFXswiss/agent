<!-- when: to deploy a build to a Cloudflare Pages project -->
- `cloudflare.pages_deploy` – deploy a build from your work VM to a Cloudflare Pages project.
  Read the topic `cloudflare` first: how to build, the way back, and when a failure is not repeated:
  `{"type": "cloudflare.pages_deploy", "params": {"project": "example-app-prd", "branch": "main", "commit_hash": "0123456789abcdef0123456789abcdef01234567", "commit_message": "Release 1.2.3.", "dir": "deploy/build", "functions": "deploy/functions"}}`
