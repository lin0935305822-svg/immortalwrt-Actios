#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
grep -Fqx "	option script_timeout '35'" files/etc/config/uhttpd
grep -Fqx "	option network_timeout '15'" files/etc/config/uhttpd
if grep -Eq '^[[:space:]]*(list|option)[[:space:]]+listen_http[[:space:]]' files/etc/config/uhttpd; then
    echo 'HTTP listener must remain disabled' >&2
    exit 1
fi
