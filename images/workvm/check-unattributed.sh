#!/bin/sh
# Parse only. Never change live PF rules or state.
set -eu
cd "$(dirname "$0")"
rules=$(sed '/^#/d; /^$/d' unattributed.pf)
expected='block drop out quick proto tcp all user unknown flags S/SA
block drop out quick proto udp all user unknown'
if [ "$rules" != "$expected" ]; then
    echo 'Unexpected scope, pass rule or missing protocol in fallback' >&2
    exit 1
fi
/sbin/pfctl -n -a com.apple/000.agent.workvm.unattributed -f unattributed.pf
