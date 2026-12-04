#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/deployment.sh"
require_deployment

[[ -f $env_file && -x $repo/.venv/bin/python ]] ||
  { echo 'Install or migrate Daikin Manager before updating.' >&2; exit 1; }
for unit in "${units[@]}"; do
  grep -qx "WorkingDirectory=$repo" "/etc/systemd/system/$unit" ||
    { echo "$unit is not using $repo. Run the migration first." >&2; exit 1; }
done
require_clean_checkout
[[ $(repo_git symbolic-ref --short HEAD) == main ]] ||
  { echo 'Switch to main before updating.' >&2; exit 1; }
repo_git fetch origin main
current=$(repo_git rev-parse HEAD)
target=$(repo_git rev-parse FETCH_HEAD)
repo_git merge-base --is-ancestor "$current" "$target" ||
  { echo 'Local main is ahead of or diverges from origin/main. Resolve it before updating.' >&2; exit 1; }
if [[ -n $(repo_git ls-tree "$target" -- .env .venv) ]]; then
  echo 'The incoming revision tracks .env or .venv. Deployment stopped.' >&2
  exit 1
fi
if [[ $current == "$target" ]]; then
  echo 'Daikin Manager is already up to date.'
  exit 0
fi

create_backup update "$env_file"
repo_git bundle create - HEAD > "$backup_dir/source.bundle"
git -C "$repo" -c safe.directory="$repo" bundle verify "$backup_dir/source.bundle"
cp -a "$repo/.venv" "$backup_dir/venv"
require_clean_checkout

recover_update() {
  local status=$?
  trap - EXIT
  if (( status != 0 )); then
    echo "Update failed. Recovery backup: $backup_dir" >&2
    if [[ $(repo_git rev-parse HEAD) == "$current" ]]; then
      systemctl restart "${units[@]}" || true
    else
      if systemctl stop "${units[@]}" &&
         repo_git reset --keep "$current" &&
         mv "$repo/.venv" "$backup_dir/failed-venv" &&
         cp -a "$backup_dir/venv" "$repo/.venv" &&
         restore_units; then
        echo 'Restarted the previous version. Check service status and logs.' >&2
      else
        echo "Automatic recovery failed. Use the backup and the README rollback steps." >&2
      fi
    fi
  fi
  exit "$status"
}

trap recover_update EXIT
systemctl stop "${units[@]}"
backup_database "$repo" "$env_file"
repo_git merge --ff-only --no-overwrite-ignore "$target"
prepare_checkout
activate_checkout
trap - EXIT
echo "Updated Daikin Manager to $target. Recovery backup: $backup_dir"
