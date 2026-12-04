#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/deployment.sh"
require_deployment

if [[ -f /etc/daikin/monitor.env && -d /opt/daikin/current ]] &&
   grep -qs '^WorkingDirectory=/opt/daikin/current' /etc/systemd/system/daikin-web.service; then
  echo 'An existing release-based installation was found. Run sudo ./scripts/migrate.sh.' >&2
  exit 1
fi

prepare_environment "$repo/.env.example"
prepare_checkout
activate_checkout
echo "Daikin Manager is running from $repo."
