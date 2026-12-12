#!/bin/sh
set -eu
root="${1:-.}"
exec python3 "$root/scripts/test_sta_dhcp_recover.py" --root "$root"
