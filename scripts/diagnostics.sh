#!/usr/bin/env bash
set -euo pipefail
systemctl --no-pager status daikin-{controller,health,web}.service || true
journalctl --no-pager -n 100 -u daikin-controller -u daikin-health -u daikin-web
