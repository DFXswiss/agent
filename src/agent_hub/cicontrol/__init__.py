"""The CI controller of the hub (ADR-1316 P11a and P11b): it follows the pull requests whose checks the platform runs
itself, queues the checks of `.agent/ci.json` and writes their commit statuses with the App of DFX Agent. The checks run
on the platform's devices (`agent_runner.ci.placed`)."""
