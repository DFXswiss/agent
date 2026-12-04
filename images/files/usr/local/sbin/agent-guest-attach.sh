#!/bin/sh
# The person's terminal on a session's tmux pane (KONZEPT E-56, ADR-544; agent_guest.attach): `hostkey`,
# `sshd SESSION ACCESS KEY` (one SSH connection on stdin and stdout) and `run SESSION ACCESS` (the forced command).
# Root only: the Lima default user reaches it through its one sudo rule for this file (sudoers.in), and sshd runs the
# forced command as root. Like the guest services, it runs the guest package from its root-owned directory.
set -eu
cd /opt/agent-guest
exec /usr/bin/python3 -E -s -m agent_guest.attach "$@"
