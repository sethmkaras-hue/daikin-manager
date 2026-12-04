#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/deployment.sh"
require_deployment

legacy_checkout=/opt/daikin/current
legacy_env=/etc/daikin/monitor.env
[[ -x $legacy_checkout/.venv/bin/python && -f $legacy_env ]] ||
  { echo 'The previous Daikin Manager installation could not be found.' >&2; exit 1; }

for unit in "${units[@]}"; do
  grep -qx "WorkingDirectory=$legacy_checkout" "/etc/systemd/system/$unit" ||
    { echo "$unit is not using the previous installation." >&2; exit 1; }
done
if [[ -e $env_file ]] && ! cmp -s "$env_file" "$legacy_env"; then
  echo "$env_file differs from the active configuration. Move it aside and retry." >&2
  exit 1
fi

create_backup migration "$legacy_env"
backup_database "$legacy_checkout" "$legacy_env"
prepare_environment "$legacy_env"
prepare_checkout

recover_migration() {
  local status=$?
  trap - EXIT
  if (( status != 0 )); then
    if restore_units; then echo 'Restarted the previous installation.' >&2
    else echo "Automatic recovery failed. Previous units are in $backup_dir/units." >&2; fi
  fi
  exit "$status"
}

trap recover_migration EXIT
activate_checkout
trap - EXIT

echo "Daikin Manager now runs from $repo. The previous installation remains in place."
