"""CI fully on agent.dfx.swiss: checks of pull requests in throw-away VMs (docs/platform/spec/16-ci-runners.md
sections 13 and 18). No GitHub Actions and no GitHub runner (decision of 2026-11-30): GitHub only keeps the code, the
pull requests and the commit statuses.

Two processes on a pool device (decision D-3 (b)):

- the **CI controller** `agent-ci` (`controller.py`), a service of its own under its own account: it holds the key of
  the GitHub App "DFX Agent" (decision D-4, `github.py`), polls the open pull requests, decides which head it checks
  (`attribution.py`), reads `.agent/ci.json` of the base branch (`definition.py`), fetches the head archive into its
  spool and writes the commit statuses;
- the **CI area** of `agent-runner` (`area.py`), reached by the controller over a local socket (`link.py`): it looks
  pull requests up in the runner's own records, runs each check in a fresh CI VM through the work VM machinery and the
  device's one admission (kind `ci`), names the size of the output (the complete output goes with the CI VM, the hub
  stores no full log, ADR-080 addendum of 2026-12-12) and writes the audit rows; the VM's runtime
  is billed by the existing meter to the session and task of the pull request (`workvm/billing_vms.py`).

A head is checked only when its pull request was created by a session of agent.dfx.swiss (decision D-12; a request
that only found the pull request already open does not count), or when a release rule of its repository names it
(extension of D-12 of 2026-12-06, `attribution.release_attribution`: checked whoever opened it, under the repository's
fixed task, without the Review 1 hold); everything else is not checked.
"""
